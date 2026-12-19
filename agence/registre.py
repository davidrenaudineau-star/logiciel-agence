"""Inscription au registre des mandats."""

from django.db import transaction
from django.utils import timezone

from .etats import changer_etat
from .models import EntreeRegistre, Mandat
from .verrous import verifier_signature_mandat


def _contenu(mandat):
    return {
        "maison": str(mandat.maison),
        "mandants": [str(p.personne) for p in mandat.maison.proprietaires.order_by("pk")],
        "prix": mandat.prix,
        "taux_honoraires": str(mandat.taux_honoraires),
        "exclusif": mandat.exclusif,
    }


@transaction.atomic
def prendre_le_numero(mandat):
    """Le mandat prend son numéro avant la signature : il se reporte sur l'exemplaire laissé au vendeur.

    La ligne du mandat est verrouillée et relue : deux envois en même temps ne donnent qu'un numéro.
    """
    frais = Mandat.objects.select_for_update().get(pk=mandat.pk)
    if frais.numero:
        mandat.numero = frais.numero
        return frais.entrees_registre.filter(nature="mandat").first()
    entree = EntreeRegistre.objects.create(nature="mandat", mandat=mandat, contenu=_contenu(mandat))
    mandat.numero = entree.numero
    mandat.save(update_fields=["numero"])
    return entree


@transaction.atomic
def signer_mandat(mandat, auteur, **levee):
    """Passe le mandat à « signé », si le verrou 1 est franchi. Le numéro est pris ici s'il ne l'a pas été avant."""
    verifier_signature_mandat(mandat, **levee)
    # Le mandat est signé quand le dernier a signé, agence comprise : les délais partent de là.
    derniere = mandat.signatures.order_by("-signe_le").first()
    moments = [m for m in (derniere.signe_le if derniere else None, mandat.agence_signe_le) if m]
    mandat.signe_le = max(moments) if moments else timezone.now()
    entree = prendre_le_numero(mandat)
    mandat.save(update_fields=["signe_le"])
    changer_etat(mandat, Mandat.Etat.SIGNE, auteur)
    return entree


@transaction.atomic
def inscrire_avenant(avenant):
    if not avenant.signe_par_tous_le:
        raise ValueError("Un avenant ne s'inscrit au registre qu'une fois signé par tous.")
    entree = EntreeRegistre.objects.create(
        nature="avenant",
        mandat=avenant.mandat,
        contenu={"objet": avenant.objet, "nouveau_prix": avenant.nouveau_prix,
                 "signe_le": avenant.signe_par_tous_le.isoformat()},
    )
    avenant.numero = entree.numero
    avenant.save(update_fields=["numero"])
    return entree
