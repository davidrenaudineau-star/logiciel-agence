"""L'espace du client : ce que le vendeur lit de sa vente, sur son téléphone.

Une seule règle : l'espace ne montre que ce qui a déjà été dit à la personne. Aucune nouvelle, bonne ou mauvaise,
ne s'y découvre : elle est d'abord dite ou écrite par l'agent, puis elle apparaît ici.
"""

import hashlib
import secrets
from datetime import datetime, time, timedelta

from django.utils import timezone

from . import courriers, offres, pieces, ventes
from .models import CompteRendu, Echange, Mandat, Offre, Reglage, Tache, Utilisateur, Vente

VALIDITE_JOURS = 90  # le lien d'accès se refait tous les trois mois, ou dès qu'il s'égare
MESSAGES_MONTRES = 30


# L'accès : un lien personnel, sans mot de passe à retenir

def _empreinte(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


def refus_d_ouvrir(personne):
    """Pourquoi cette personne ne peut pas avoir d'espace, ou rien."""
    if courriers.represente_par(personne):
        return f"On n’écrit pas à cette personne en direct : l’espace se propose à {courriers.represente_par(personne)}."
    if not personne.proprietes.exists():
        return "L’espace est pour l’instant réservé aux vendeurs : cette personne n’a pas de maison au dossier."
    if not (personne.courriel or personne.telephone):
        return "Il faut un téléphone ou un courriel pour lui envoyer son lien."
    return ""


def ouvrir(personne, auteur, maintenant=None):
    """Crée l'accès de la personne et rend le secret de son lien. Un nouveau lien remplace l'ancien."""
    maintenant = maintenant or timezone.now()
    if refus_d_ouvrir(personne):
        raise ValueError(refus_d_ouvrir(personne))
    compte = getattr(personne, "compte", None)
    if compte is None:
        compte = Utilisateur(username=f"client-{personne.pk}-{secrets.token_hex(4)}", role=Utilisateur.Role.CLIENT,
                             personne=personne, first_name=personne.prenom[:150], last_name=personne.nom[:150])
        compte.set_unusable_password()
    elif compte.est_de_l_agence:
        raise ValueError("Cette personne a un compte de l’agence.")
    secret = secrets.token_urlsafe(32)
    compte.jeton_espace = _empreinte(secret)
    compte.espace_jusqu_au = timezone.localdate(maintenant) + timedelta(days=VALIDITE_JOURS)
    compte.is_active = True
    compte.save()
    Echange.objects.create(personne=personne, auteur=auteur, quand=maintenant, canal="note",
                           texte="Lien d’accès à son espace créé.")
    return secret


def fermer(personne, auteur, maintenant=None):
    compte = getattr(personne, "compte", None)
    if compte is None or compte.est_de_l_agence or not compte.jeton_espace:
        return
    compte.jeton_espace, compte.espace_jusqu_au = "", None
    compte.save(update_fields=["jeton_espace", "espace_jusqu_au"])
    from django.contrib.sessions.models import Session
    for session in Session.objects.all():  # il n'y en a qu'une poignée : celles de ce compte se ferment tout de suite
        if str(session.get_decoded().get("_auth_user_id")) == str(compte.pk):
            session.delete()
    Echange.objects.create(personne=personne, auteur=auteur, quand=maintenant or timezone.now(), canal="note",
                           texte="Accès à son espace fermé.")


def compte_du_lien(secret, maintenant=None):
    """Le compte qu'ouvre ce lien, s'il est encore valable."""
    if not secret or len(secret) > 100:
        return None
    compte = Utilisateur.objects.filter(jeton_espace=_empreinte(secret), role=Utilisateur.Role.CLIENT,
                                        is_active=True).select_related("personne").first()
    if compte is None or compte.personne is None or not compte.espace_jusqu_au:
        return None
    return compte if compte.espace_jusqu_au >= timezone.localdate(maintenant) else None


def ouvert(compte, maintenant=None):
    """L'accès tient-il encore ? Un lien fermé ou échu ferme aussi la visite en cours."""
    return bool(compte.role == Utilisateur.Role.CLIENT and compte.personne_id and compte.jeton_espace
                and compte.espace_jusqu_au and compte.espace_jusqu_au >= timezone.localdate(maintenant))


def invitation(personne, lien, agent):
    """Le message qui porte le lien : il part du téléphone de l'agent, et n'est pas gardé (il contient le secret)."""
    prenom = (agent.first_name or agent.username) if agent else ""
    return (f"{courriers._salut(personne)}\n\nVoici le lien de votre espace : vous y retrouvez où en est la vente de "
            f"votre maison, vos prochains rendez-vous, les retours de visite et tout ce que je vous ai écrit.\n\n{lien}\n\n"
            f"Ce lien est personnel : il ouvre votre espace sans mot de passe, ne le transmettez pas. "
            f"Rien de nouveau ne s’y annonce sans que je vous l’aie d’abord dit.\n\n{prenom}".strip())


# Ce que le vendeur lit

def salut(personne):
    """Comme l'agent lui écrit : « Bonjour Monsieur Castellan », ou « Bonjour » tout court."""
    return courriers._salut(personne).rstrip(",")


def maisons_de(personne):
    from .models import Maison
    return Maison.objects.filter(proprietaires__personne=personne).distinct().order_by("pk")


def _moment(texte):
    """« 2027-01-12T14:30:00+01:00 » ou « 2027-01-12 » relu en instant, ou rien."""
    try:
        instant = datetime.fromisoformat(texte)
    except (TypeError, ValueError):
        return None
    return instant if timezone.is_aware(instant) else timezone.make_aware(instant)


def _vente_connue(maison):
    """La vente telle que le vendeur la connaît : la dernière, sauf s'il sait qu'elle n'a pas abouti."""
    vente = Vente.objects.filter(mandat__maison=maison).select_related("offre", "mandat").order_by("-pk").first()
    if vente is None:
        return None
    if ventes.echouee(vente) and ventes.lu(vente, "vendeur", "echec"):
        return None
    return vente


def _sait_l_accord(vente):
    offre = vente.offre
    return bool(offre.vendeur_informe_le or (offre.reponse_le and not offre.contre_montant))


def etapes(maison, vente):
    """Le chemin de la vente, avec ce qui est fait et ce que le vendeur en sait."""
    mandat = (maison.mandats.filter(numero__isnull=False, signe_le__isnull=False)
              .exclude(etat=Mandat.Etat.RETRACTE).order_by("-pk").first())
    estimation = maison.estimations.filter(remise_le__isnull=False).order_by("-remise_le").first()
    annonce = getattr(mandat, "annonce", None) if mandat else None
    en_ligne = bool(annonce and (annonce.etat in ("en_ligne", "avant_premiere") or vente is not None))
    accord = bool(vente and _sait_l_accord(vente))
    signe = bool(vente and ventes.lu(vente, "vendeur", "signe") and vente.compromis_le)
    acte = bool(vente and vente.etat == Vente.Etat.ACTE)
    lignes = [
        ("Estimation remise", bool(estimation or mandat), estimation.remise_le if estimation else None),
        ("Mandat signé", bool(mandat), timezone.localdate(mandat.signe_le) if mandat else None),
        ("Annonce en ligne", en_ligne, None),
        ("Offre acceptée", accord, None),
        ("Compromis signé", signe, vente.compromis_le if signe else None),
        ("Vente signée chez le notaire", acte, vente.acte_le if acte else None),
    ]
    faites = [fait for _, fait, _ in lignes]
    dernier = max((i for i, fait in enumerate(faites) if fait), default=-1)
    return [{"nom": nom, "fait": i <= dernier and fait, "en_cours": i == dernier + 1, "quand": quand}
            for i, (nom, fait, quand) in enumerate(lignes)], dernier, mandat


PHRASES = (
    "Votre demande est reçue. Nous préparons l’estimation de votre maison.",
    "Votre estimation vous a été remise. La suite, si vous le souhaitez : le mandat.",
    "Votre mandat est signé. Nous préparons la mise en vente : pièces, diagnostics, photos, annonce.",
    "Votre maison est en vente. Les visites et leurs retours s’inscrivent ici.",
    "Vous avez accepté une offre. Prochaine étape : la signature du compromis chez le notaire.",
    "Le compromis est signé. Prochaine étape : la signature de la vente chez le notaire.",
    "Votre maison est vendue. Merci de votre confiance.",
)


def _rendez_vous(personne, maison, vente, maintenant):
    """Les moments à venir, tels que le vendeur les connaît."""
    lignes = []
    for visite in maison.visites.filter(annulee_le__isnull=True, connu_vendeur__isnull=False):
        if visite.connu_vendeur >= maintenant:
            lignes.append({"quand": visite.connu_vendeur, "nom": "Visite de votre maison", "lieu": "",
                           "detail": f"Environ {visite.duree} minutes"})
    for tache in Tache.objects.filter(personne=personne, genre="rendez_vous", faite_le__isnull=True,
                                      annulee_le__isnull=True, confirme_le__isnull=False, vente__isnull=True):
        quand = tache.su_pour or tache.pour_le
        if quand >= maintenant:
            lignes.append({"quand": quand, "nom": tache.titre, "detail": "",
                           "lieu": (tache.su_lieu if tache.su_pour else tache.lieu) or "Chez vous"})
    if vente is not None and not ventes.echouee(vente):
        su = ventes.lu(vente, "vendeur", "compromis").split("|")
        quand = _moment(su[0]) if su[0] else None
        if quand and quand >= maintenant and not vente.compromis_le:
            lignes.append({"quand": quand, "nom": "Signature du compromis", "detail": "",
                           "lieu": su[1] if len(su) > 1 else ""})
        su = ventes.lu(vente, "vendeur", "acte_date").split("|")
        if len(su) == 3 and su[0] and su[1] and vente.etat != Vente.Etat.ACTE:
            try:
                quand = timezone.make_aware(datetime.combine(datetime.fromisoformat(su[0]).date(),
                                                             time.fromisoformat(su[1])))
            except ValueError:
                quand = None
            if quand and quand >= maintenant:
                lignes.append({"quand": quand, "nom": "Signature de la vente", "detail": "", "lieu": su[2]})
    return sorted(lignes, key=lambda l: l["quand"])


def _pieces(maison):
    """Les papiers que le vendeur fournit lui-même : ceux qu'on lui a demandés, et ceux qu'on a reçus."""
    lignes = []
    for l in pieces.lignes(maison):
        if l["ligne"].par == "vendeur" and l["etat"] in ("demandee", "recue", "bientot"):
            lignes.append({"nom": l["ligne"].nom, "recue": l["etat"] != "demandee"})
    return sorted(lignes, key=lambda l: l["recue"])


FINANCEMENTS = {"comptant": "Sans prêt", "pret": "Avec un prêt", "pret_relais": "Avec un prêt relais",
                "vente_prealable": "Dépend de la vente de leur bien"}


def _etat_offre(offre, maintenant):
    """Où en est l'offre, pour le vendeur : ce qu'il a fait lui-même, ou ce qu'on lui a dit."""
    sait = bool(offre.vendeur_informe_le)
    if offre.etat == "acceptee" and (sait or not offre.contre_montant):
        return "Acceptée", "fait"
    if offre.etat == "refusee" and (sait or not offre.contre_montant):
        return "Refusée", "clos"
    if offre.etat in ("retiree", "expiree") and sait:
        return "Retirée par l’acheteur" if offre.etat == "retiree" else "Arrivée à son terme", "clos"
    if offre.contre_montant:
        return f"Vous avez proposé {offres._euros(offre.contre_montant)}", "attente"
    if offre.close_le and sait:
        return "Close", "clos"
    return "Elle attend votre réponse", "attente"


def _offres(maison, maintenant):
    lignes = []
    for offre in Offre.objects.filter(maison=maison, transmise_au_vendeur_le__isnull=False).order_by("-recue_le"):
        mandat = offres.mandat_des_chiffres(maison)
        etat, ton = _etat_offre(offre, maintenant)
        lignes.append({
            "montant": offre.montant, "net": offres.net_vendeur(offre.montant, mandat) if mandat else None,
            "nom": offre.au_nom_de, "financement": FINANCEMENTS.get(offre.financement, ""),
            "jusqu_au": offre.valable_jusqu_au if ton == "attente" and not offre.contre_montant else None,
            "transmise_le": offre.transmise_au_vendeur_le, "etat": etat, "ton": ton})
    return lignes


def carnet(personne, maison, maintenant=None):
    """Tout l'écran du vendeur pour une maison."""
    maintenant = maintenant or timezone.now()
    vente = _vente_connue(maison)
    chemin, dernier, mandat = etapes(maison, vente)
    faites = [v for v in maison.visites.filter(annulee_le__isnull=True, creneau__lt=maintenant).order_by("-creneau")]
    retours = [{"quand": v.creneau, "texte": v.retour} for v in faites if v.vendeur_informe_le and v.retour]
    points = list(CompteRendu.objects.filter(mandat__maison=maison, envoye_le__isnull=False).order_by("-semaine_du")[:12])
    ecrits = list(Echange.objects.filter(personne=personne, canal="message").filter(maison__in=[maison])
                  .order_by("-quand")[:MESSAGES_MONTRES])
    ecrits += [e for e in Echange.objects.filter(personne=personne, canal="message", maison__isnull=True)
               .order_by("-quand")[:MESSAGES_MONTRES]]
    ecrits = sorted(ecrits, key=lambda e: e.quand, reverse=True)[:MESSAGES_MONTRES]
    agent = maison.responsable or (mandat.responsable if mandat else None)
    return {
        "maison": maison, "salut": salut(personne), "etapes": chemin, "phrase": PHRASES[dernier + 1],
        "rendez_vous": _rendez_vous(personne, maison, vente, maintenant),
        "pieces": _pieces(maison), "a_fournir": 0,
        "visites_faites": len(faites), "retours": retours, "points": points,
        "offres": _offres(maison, maintenant), "ecrits": ecrits,
        "agent": agent, "agent_nom": (agent.get_full_name() or agent.username) if agent else "",
        "agence": Reglage.valeur_de("agence_nom", "") or "Votre agence",
        "mandat": mandat, "vendue": dernier == 5,
    }
