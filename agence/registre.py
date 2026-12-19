"""Inscription au registre des mandats."""

from django.db import transaction
from django.utils import timezone

from .etats import changer_etat
from .models import EntreeRegistre, Mandat
from .verrous import verifier_signature_mandat


@transaction.atomic
def signer_mandat(mandat, auteur, **levee):
    """Passe le mandat à « signé » et l'inscrit au registre, si le verrou 1 est franchi."""
    verifier_signature_mandat(mandat, **levee)
    derniere = mandat.signatures.order_by("-signe_le").first()
    mandat.signe_le = derniere.signe_le if derniere else timezone.now()
    entree = EntreeRegistre.objects.create(
        nature="mandat",
        mandat=mandat,
        contenu={
            "maison": str(mandat.maison),
            "mandants": [str(p.personne) for p in mandat.maison.proprietaires.filter(doit_signer=True)],
            "prix": mandat.prix,
            "taux_honoraires": str(mandat.taux_honoraires),
            "exclusif": mandat.exclusif,
            "signe_le": mandat.signe_le.isoformat(),
        },
    )
    mandat.numero = entree.numero
    mandat.exemplaire_remis_le = mandat.exemplaire_remis_le or timezone.now()
    mandat.save(update_fields=["signe_le", "numero", "exemplaire_remis_le"])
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
