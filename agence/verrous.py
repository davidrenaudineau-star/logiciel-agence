"""Les six verrous.

Le logiciel empêche ces six actions tant que leurs conditions ne sont pas réunies.
L'agent peut lever un verrou, mais seulement avec un motif écrit, qui reste au journal.
"""

from django.utils import timezone

from .models import Accord, Controle, Journal


class Verrou(Exception):
    def __init__(self, raisons):
        self.raisons = list(raisons)
        super().__init__(" ; ".join(self.raisons))


def _verifier(nom, raisons, objet, levee_par=None, motif=""):
    if not raisons:
        return
    if levee_par is not None and levee_par.est_de_l_agence and motif.strip():
        Journal.objects.create(
            auteur=levee_par, action=f"verrou levé : {nom}", objet=objet,
            detail=f"Motif : {motif}. Conditions manquantes : {' ; '.join(raisons)}",
        )
        return
    raise Verrou(raisons)


def _controle_valide(personne, maison):
    return any(c.valide for c in Controle.objects.filter(personne=personne, maison=maison))


def verifier_signature_mandat(mandat, **levee):
    """Verrou 1 : pas de mandat signé sans contrôle, sans tous les signataires, sans preuve de remise."""
    raisons = []
    proprietaires = list(mandat.maison.proprietaires.all())  # représentés compris : une société, un majeur protégé
    if not proprietaires:
        raisons.append("aucun propriétaire signataire n'est saisi")
    for p in proprietaires:
        if not _controle_valide(p.personne, mandat.maison):
            raisons.append(f"contrôle non validé pour {p.personne}")
        if not p.justificatif_vu_le:
            raisons.append(f"droit de vendre non justifié pour {p.personne}")
    for p in mandat.signataires_manquants():
        raisons.append(f"signature manquante : {p.personne}")
    if not mandat.fiche_information_remise_le or not mandat.bareme_remis_le:
        raisons.append("fiche d'information et barème non remis avant la signature")
    _verifier("signature du mandat", raisons, f"Mandat {mandat.pk}", **levee)


def verifier_preparation(mandat, maintenant=None, **levee):
    """Verrou 2 : pas de préparation pendant les quatorze jours sans demande écrite du vendeur."""
    raisons = []
    if mandat.en_retractation(maintenant) and not mandat.demande_expresse_le:
        raisons.append(
            f"délai de rétractation en cours jusqu'au {mandat.dernier_jour_retractation:%d/%m/%Y} inclus, "
            "sans demande écrite du vendeur de commencer"
        )
    _verifier("préparation de la mise en vente", raisons, f"Mandat {mandat.pk}", **levee)


def verifier_mise_en_ligne(annonce, maintenant=None, **levee):
    """Verrou 3 : pas d'annonce incomplète en ligne, ni avant la fin du délai sans demande écrite."""
    mandat = annonce.mandat
    raisons = [f"il manque : {m}" for m in annonce.mentions_manquantes()]
    if mandat.etat != mandat.Etat.SIGNE:
        raisons.append("le mandat n'est pas signé")
    if mandat.en_retractation(maintenant) and not mandat.demande_expresse_le:
        raisons.append("délai de rétractation en cours, sans demande écrite du vendeur")
    _verifier("mise en ligne", raisons, f"Annonce {annonce.pk}", **levee)


def verifier_changement_de_prix(annonce, nouveau_prix, **levee):
    """Verrou 4 : pas de changement de prix sans avenant signé par tous et inscrit au registre."""
    raisons = []
    avenant = annonce.mandat.avenants.filter(nouveau_prix=nouveau_prix).order_by("-pk").first()
    if not avenant or not avenant.signe_par_tous_le:
        raisons.append("aucun avenant signé par tous les propriétaires pour ce prix")
    elif not avenant.numero:
        raisons.append("l'avenant n'est pas inscrit au registre")
    _verifier("changement de prix", raisons, f"Annonce {annonce.pk}", **levee)


def verifier_envoi_au_notaire(vente, **levee):
    """Verrou 5 : pas de dossier chez le notaire sans contrôle de l'acheteur validé."""
    raisons = []
    if not _controle_valide(vente.offre.acheteur, vente.mandat.maison):
        raisons.append(f"contrôle non validé pour l'acheteur {vente.offre.acheteur}")
    _verifier("envoi du dossier au notaire", raisons, f"Vente {vente.pk}", **levee)


def verifier_envoi_message(personne, canal, finalite, de_service=False, maintenant=None):
    """Verrou 6 : pas de message sans accord pour ce canal. Ce verrou ne se lève pas.

    Un message de service (accusé de réception, confirmation ou rappel d'un rendez-vous
    que la personne a demandé) n'a pas besoin d'accord.
    """
    if de_service:
        return
    maintenant = maintenant or timezone.now()
    accord = Accord.objects.filter(
        personne=personne, canal=canal, finalite=finalite, donne_le__lte=maintenant, retire_le__isnull=True
    ).exists()
    if not accord:
        raise Verrou([f"{personne} n'a pas donné son accord pour « {finalite} » par {canal}"])
