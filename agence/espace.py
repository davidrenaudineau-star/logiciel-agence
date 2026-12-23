"""L'espace du client : ce que le vendeur lit de sa vente, sur son téléphone.

Une seule règle : l'espace ne montre que ce qui a déjà été dit à la personne. Aucune nouvelle, bonne ou mauvaise,
ne s'y découvre : elle est d'abord dite ou écrite par l'agent, puis elle apparaît ici.
"""

import hashlib
import secrets
from datetime import datetime, time, timedelta

from django.db.models import Max
from django.utils import timezone

from . import courriers, offres, pieces, ventes
from .models import CompteRendu, Echange, Mandat, Offre, Reglage, Tache, Utilisateur, Vente

VALIDITE_JOURS = 90  # le lien d'accès se refait tous les trois mois, ou dès qu'il s'égare
APRES_L_ACTE_JOURS = 30  # une fois la maison vendue, l'espace reste lisible un mois
MESSAGES_OUVERTS = 3
MESSAGES_MONTRES = 30


# L'accès : un lien personnel, sans mot de passe à retenir

def _empreinte(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


def refus_d_ouvrir(personne):
    """Pourquoi cette personne ne peut pas avoir d'espace, ou rien."""
    compte = getattr(personne, "compte", None)
    if compte is not None and compte.est_de_l_agence:
        return "Cette personne a un compte de l’agence : elle n’a pas d’espace de client."
    if personne.proprietes.exists() and courriers.represente_par(personne):
        return f"On n’écrit pas à cette personne en direct : l’espace se propose à {courriers.represente_par(personne)}."
    from . import espace_acheteur
    if not personne.proprietes.exists() and not espace_acheteur.suivi(personne):
        return "Cette personne n’a ni maison ni projet d’achat au dossier : il n’y a encore rien à lui montrer."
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
    secret = secrets.token_urlsafe(32)
    compte.jeton_espace = _empreinte(secret)
    compte.espace_jusqu_au = timezone.localdate(maintenant) + timedelta(days=VALIDITE_JOURS)
    compte.is_active = True
    compte.save()
    _fermer_les_visites(compte)  # un lien refait ferme aussi l'espace resté ouvert avec l'ancien
    Echange.objects.create(personne=personne, auteur=auteur, quand=maintenant, canal="note",
                           texte="Lien d’accès à son espace créé.")
    return secret


def _fermer_les_visites(compte):
    from django.contrib.sessions.models import Session
    for session in Session.objects.all():  # il n'y en a qu'une poignée : celles de ce compte se ferment tout de suite
        if str(session.get_decoded().get("_auth_user_id")) == str(compte.pk):
            session.delete()


def termine(personne, maintenant=None):
    """Toutes ses maisons sont vendues depuis plus de trente jours : l'espace se referme de lui-même."""
    from . import espace_acheteur
    return not maisons_ouvertes(personne, maintenant) and not espace_acheteur.suivi(personne, maintenant)


def maisons_ouvertes(personne, maintenant=None):
    """Ses maisons encore lisibles : chacune se referme un mois après son acte, même si une autre est encore en vente."""
    jour, ouvertes = timezone.localdate(maintenant), []
    for maison in maisons_de(personne):
        acte = (Vente.objects.filter(mandat__maison=maison, etat=Vente.Etat.ACTE, acte_le__isnull=False)
                .aggregate(dernier=Max("acte_le"))["dernier"])
        if acte is None or acte + timedelta(days=APRES_L_ACTE_JOURS) >= jour:
            ouvertes.append(maison)
    return ouvertes


def tenu_par_une_vente(personne, maintenant=None):
    """Du compromis signé à un mois après l'acte, le lien ne tombe pas de lui-même : ce n'est pas le moment de le refaire."""
    compte = getattr(personne, "compte", None)
    if compte is None or not compte.espace_jusqu_au:
        return False
    # Seul un lien encore valable le jour du compromis est tenu : un lien déjà échu ne se rouvre jamais seul.
    from . import espace_acheteur
    siennes = Vente.objects.filter(mandat__maison__in=maisons_ouvertes(personne, maintenant))
    if espace_acheteur.suivi(personne, maintenant):
        siennes = siennes | Vente.objects.filter(offre__acheteur=personne)
    jour = timezone.localdate(maintenant)
    def echec_su(vente):
        # Une vente tombée dont on ne lui a encore rien dit tient toujours son lien : il ne l'apprend pas par une porte fermée.
        role = "acheteur" if vente.offre.acheteur_id == personne.pk else "vendeur"
        return ventes.echouee(vente) and bool(ventes.lu(vente, role, "echec"))

    return any(vente.compromis_le and vente.compromis_le <= compte.espace_jusqu_au and not echec_su(vente)
               and not (vente.etat == Vente.Etat.ACTE and vente.acte_le
                        and vente.acte_le + timedelta(days=APRES_L_ACTE_JOURS) < jour)
               for vente in siennes.distinct())


def fermer(personne, auteur, maintenant=None):
    compte = getattr(personne, "compte", None)
    if compte is None or compte.est_de_l_agence or not compte.jeton_espace:
        return
    compte.jeton_espace, compte.espace_jusqu_au = "", None
    compte.save(update_fields=["jeton_espace", "espace_jusqu_au"])
    _fermer_les_visites(compte)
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
    return compte if ouvert(compte, maintenant) else None


def ouvert(compte, maintenant=None):
    """L'accès tient-il encore ? Un lien fermé ou échu ferme aussi la visite en cours."""
    if not (compte.role == Utilisateur.Role.CLIENT and compte.is_active and compte.personne_id and compte.jeton_espace
            and compte.espace_jusqu_au):
        return False
    if compte.espace_jusqu_au < timezone.localdate(maintenant) and not tenu_par_une_vente(compte.personne, maintenant):
        return False
    # Ce qui interdit d'ouvrir un espace le referme aussi : mise sous protection, maison retirée, vente finie.
    return not refus_d_ouvrir(compte.personne) and not termine(compte.personne, maintenant)


def invitation(personne, lien, agent):
    """Le message qui porte le lien : il part du téléphone de l'agent, et n'est pas gardé (il contient le secret)."""
    prenom = (agent.first_name or agent.username) if agent else ""
    quoi = ("où en est la vente de votre maison, vos prochains rendez-vous, les retours de visite"
            if personne.proprietes.exists() else "vos visites, votre offre et les étapes de votre achat")
    return (f"{courriers._salut(personne)}\n\nVoici le lien de votre espace : vous y retrouvez {quoi} "
            f"et tout ce que je vous ai écrit.\n\n{lien}\n\n"
            f"Ce lien est personnel : il ouvre votre espace sans mot de passe, ne le transmettez pas. "
            f"Je vous annonce toujours les nouvelles moi-même avant qu’elles n’y apparaissent.\n\n{prenom}".strip())


# Ce que le vendeur lit

def salut(personne):
    """Comme l'agent lui écrit : « Bonjour Monsieur Castellan », ou « Bonjour » tout court."""
    return courriers._salut(personne).rstrip(",")


def maisons_de(personne):
    from .models import Maison
    return Maison.objects.filter(proprietaires__personne=personne).distinct().order_by("pk")


def _lu(vente, sujet):
    """Ce que le vendeur a lu sur ce sujet, en texte ; rien si la note est absente ou abîmée."""
    dits = vente.dits if isinstance(vente.dits, dict) else {}
    valeur = dits.get(f"vendeur:{sujet}", "")
    return valeur if isinstance(valeur, str) else ""


def _moment(texte):
    """« 2027-01-12T14:30:00+01:00 » ou « 2027-01-12 » relu en instant, ou rien."""
    try:
        instant = datetime.fromisoformat(texte)
    except (TypeError, ValueError):
        return None
    return instant if timezone.is_aware(instant) else timezone.make_aware(instant)


def _jour(texte):
    try:
        return datetime.fromisoformat(texte).date()
    except (TypeError, ValueError):
        return None


def _vente_connue(maison):
    """La vente telle que le vendeur la connaît : la dernière, sauf s'il sait qu'elle n'a pas abouti."""
    vente = Vente.objects.filter(mandat__maison=maison).select_related("offre", "mandat").order_by("-pk").first()
    if vente is None or (ventes.echouee(vente) and _lu(vente, "echec")):
        return None
    return vente


def _sait_l_accord(vente):
    offre = vente.offre
    return bool(offre.vendeur_informe_le or (offre.reponse_le and not offre.contre_montant))


def _acte_su(vente):
    """Le jour, l'heure et le lieu de l'acte tels qu'ils ont été dits au vendeur."""
    su = _lu(vente, "acte_date").split("|")
    if len(su) != 3 or not su[0] or not su[1]:
        return None, ""
    try:
        return timezone.make_aware(datetime.combine(datetime.fromisoformat(su[0]).date(), time.fromisoformat(su[1]))), su[2]
    except ValueError:
        return None, ""


def etapes(maison, vente):
    """Le chemin de la vente : ce qui est fait, tel que le vendeur le sait, puis ce qui vient."""
    mandat = (maison.mandats.filter(numero__isnull=False, signe_le__isnull=False)
              .exclude(etat=Mandat.Etat.RETRACTE).order_by("-pk").first())
    estimation = maison.estimations.filter(remise_le__isnull=False).order_by("-remise_le").first()
    annonce = getattr(mandat, "annonce", None) if mandat else None
    en_ligne = bool(annonce and (annonce.etat in ("en_ligne", "avant_premiere") or vente is not None))
    accord = bool(vente and _sait_l_accord(vente))
    su = _lu(vente, "signe").split("|") if vente else [""]
    signe = bool(vente and su[0] and vente.compromis_le)
    delai = bool(signe and _lu(vente, "retractation"))
    pret = bool(signe and _lu(vente, "pret"))
    acte = bool(vente and vente.etat == Vente.Etat.ACTE)
    lignes = []
    if estimation:
        lignes.append(("Estimation remise", True, estimation.remise_le))
    lignes += [
        ("Mandat signé", bool(mandat), timezone.localdate(mandat.signe_le) if mandat else None),
        ("Annonce en ligne", en_ligne, timezone.localdate(annonce.validee_par_le_vendeur_le)
         if en_ligne and annonce.validee_par_le_vendeur_le else None),
        ("Offre acceptée", accord, timezone.localdate(vente.offre.suite_le or vente.offre.reponse_le)
         if accord and (vente.offre.suite_le or vente.offre.reponse_le) else None),
        ("Compromis signé", signe, vente.compromis_le if signe else None),
    ]
    if signe:  # ce qui se passe entre le compromis et l'acte ne s'affiche qu'une fois le compromis signé
        lignes.append(("Délai de rétractation de l’acheteur passé", delai,
                       _jour(_lu(vente, "retractation")) if delai else None))
    if signe and ventes.a_un_pret(vente):
        lignes.append(("Prêt de l’acheteur accordé", pret, _jour(_lu(vente, "pret")) if pret else None))
    if signe and ventes.vend_son_bien(vente):
        bien = bool(_lu(vente, "condition"))
        lignes.append(("Bien de l’acheteur vendu", bien, _jour(_lu(vente, "condition")) if bien else None))
    lignes.append(("Vente signée chez le notaire", acte, vente.acte_le if acte else None))
    # Une étape n'est « faite » que si celles d'avant le sont, sauf le délai et le prêt, qui arrivent dans le désordre.
    libres = ("Délai de rétractation de l’acheteur passé", "Prêt de l’acheteur accordé", "Bien de l’acheteur vendu")
    resultat, coupe = [], False
    for nom, fait, quand in lignes:
        fait = fait and (not coupe or nom in libres)
        if not fait and nom not in libres:
            coupe = True
        resultat.append({"nom": nom, "fait": fait, "quand": quand if fait else None, "en_cours": False, "prevu": None,
                         "note": ""})
    suivante = next((e for e in resultat if not e["fait"]), None)
    if suivante:
        suivante["en_cours"] = True
    if vente and not acte:
        prevu, _ = _acte_su(vente)
        resultat[-1]["prevu"] = prevu
    faites = [e for e in resultat if e["fait"]]
    return resultat, faites, mandat


def phrase(maison, vente, chemin, agent_prenom, maintenant, attendent=(), manquent=0, termine_sans_vente=False):
    """En deux phrases : où l'on en est, et ce qu'on attend maintenant (de lui d'abord, s'il a une réponse à donner)."""
    from .templatetags.affichage import jour_long
    faites = {e["nom"] for e in chemin if e["fait"]}
    qui = agent_prenom or "Votre agent"
    if "Vente signée chez le notaire" in faites:
        return "Votre maison est vendue. Merci de votre confiance."
    if "Compromis signé" in faites:
        debut = "Le compromis est signé."
        su = _lu(vente, "signe").split("|")
        prevu, lieu = _acte_su(vente)
        if "Délai de rétractation de l’acheteur passé" not in faites:
            return (f"{debut} L’acheteur a dix jours pour se rétracter, à compter de la notification du compromis : "
                    f"{qui} vous confirmera la fin de ce délai.")
        if ventes.a_un_pret(vente) and "Prêt de l’acheteur accordé" not in faites:
            limite = _jour(su[2]) if len(su) > 2 else None
            jusqu = f" L’acheteur a jusqu’au {jour_long(limite)} pour obtenir son prêt." if limite else ""
            return f"{debut}{jusqu} {qui} vous appellera dès la réponse de la banque."
        if ventes.vend_son_bien(vente) and "Bien de l’acheteur vendu" not in faites:
            return (f"{debut} La vente dépend encore de celle du bien de l’acheteur : {qui} vous préviendra dès "
                    "qu’elle sera faite.")
        if prevu and prevu < maintenant:
            return f"{debut} {qui} vous confirme la signature de la vente."
        if prevu:
            reste = (f" Il nous manque encore {manquent} papier{'s' if manquent > 1 else ''}." if manquent else "")
            return f"La vente se signe {jour_long(prevu)} chez le notaire.{reste}"
        return f"{debut} Prochaine étape : la date de signature de la vente, que le notaire fixe avec {qui}."
    if "Offre acceptée" in faites:
        return "L’offre est acceptée. Prochaine étape : la signature du compromis chez le notaire."
    if attendent:  # ce qui attend sa réponse passe avant tout le reste
        offre = next((o for o in attendent if o["contre"]), attendent[0])
        if len(attendent) > 1 and not offre["contre"]:
            return f"Vous avez reçu {len(attendent)} offres. Elles attendent votre réponse."
        if offre["contre"]:
            return (f"Vous avez proposé {offres._euros(offre['contre'])} à l’acheteur. "
                    f"{qui} vous dira sa réponse dès qu’elle arrive.")
        jusqu = f" jusqu’au {jour_long(offre['jusqu_au'])}" if offre["jusqu_au"] else ""
        return f"Vous avez reçu une offre à {offres._euros(offre['montant'])}. Elle attend votre réponse{jusqu}."
    if "Annonce en ligne" in faites and not termine_sans_vente:
        return "Votre maison est en vente. Vos rendez-vous de visite et leurs retours s’inscrivent ici."
    if termine_sans_vente:
        return f"Votre mandat est arrivé à son terme. Pour la suite, parlez-en avec {qui}."
    if "Mandat signé" in faites:
        return "Votre mandat est signé. Nous préparons la mise en vente : papiers, diagnostics, photos, annonce."
    if "Estimation remise" in faites:
        return "Votre estimation vous a été remise. La suite, si vous le souhaitez : le mandat."
    return "Votre demande est reçue. Nous préparons l’estimation de votre maison."


def _rendez_vous(personne, maison, vente, maintenant, agent_prenom=""):
    """Les moments à venir, tels que le vendeur les connaît : un changement non redit n'apparaît pas encore."""
    lignes = []
    for visite in maison.visites.filter(connu_vendeur__isnull=False):
        # Une visite annulée reste affichée tant que personne ne le lui a dit : c'est à l'agent de l'appeler.
        if visite.connu_vendeur >= maintenant and (visite.annulee_le is None or visite.annulation_dite_le is None):
            lignes.append({"quand": visite.connu_vendeur, "nom": "Visite de votre maison", "lieu": "",
                           "detail": f"Environ {visite.duree} minutes"
                           + (f", avec {agent_prenom}" if agent_prenom else "")})
    for tache in (Tache.objects.filter(personne=personne, genre="rendez_vous", faite_le__isnull=True,
                                       annulee_le__isnull=True, confirme_le__isnull=False, vente__isnull=True)
                  .filter(maison__in=[maison]) | Tache.objects.filter(
                      personne=personne, genre="rendez_vous", faite_le__isnull=True, annulee_le__isnull=True,
                      confirme_le__isnull=False, vente__isnull=True, maison__isnull=True)):
        quand = tache.su_pour or tache.pour_le
        if quand >= maintenant:
            # Le titre est écrit pour l'agent (« Rendez-vous avec Bernard Castellan ») : ici, il se retourne.
            # jamais repris : seuls les objets que les messages de confirmation citent se disent.
            titre = tache.titre.lower()
            remise = "estimation" in titre and any(mot in titre for mot in ("remise", "restitution", "présentation"))
            nom = ("Remise de votre estimation" if remise else "Rendez-vous d’estimation" if "estimation" in titre
                   else "Signature du mandat" if "mandat" in titre else f"Rendez-vous avec {agent_prenom or 'votre agent'}")
            lignes.append({"quand": quand, "nom": nom, "detail": "",
                           "lieu": (tache.su_lieu if tache.su_pour else tache.lieu)
                           or ("Chez vous" if tache.maison_id else "")})
    if vente is not None:  # « vente » est celle qu'il connaît : un arrêt non encore dit ne retire rien ici
        su = _lu(vente, "compromis").split("|")
        quand = _moment(su[0]) if su[0] else None
        if quand and quand >= maintenant and not _lu(vente, "signe"):
            lignes.append({"quand": quand, "nom": "Signature du compromis",
                           "detail": "À apporter : votre pièce d’identité.",
                           "lieu": su[1] if len(su) > 1 else ""})
        quand, lieu = _acte_su(vente)
        if quand and quand >= maintenant and vente.etat != Vente.Etat.ACTE:
            lignes.append({"quand": quand, "nom": "Signature de la vente", "lieu": lieu, "detail":
                           "À apporter : votre pièce d’identité, un RIB, toutes les clés et le relevé des compteurs."})
    return sorted(lignes, key=lambda l: l["quand"])


def _pieces(maison):
    """Les papiers que le vendeur fournit lui-même : ceux qu'on lui a demandés, et ceux qu'on a reçus."""
    demandes, recus = [], []
    for l in pieces.lignes(maison):
        if l["ligne"].par == "vendeur" and l["etat"] in ("demandee", "recue", "bientot"):
            (demandes if l["etat"] == "demandee" else recus).append(l["ligne"].nom)
    return demandes, recus


FINANCEMENTS = {"comptant": "sans prêt", "pret": "avec un prêt", "pret_relais": "avec un prêt relais",
                "vente_prealable": "sous réserve de la vente de leur bien"}


def _date_lue(offre):
    """La date de validité qu'il a lue : celle d'avant, tant qu'une prolongation ne lui a pas été redite."""
    return offre.date_dite or (None if offre.date_a_redire else offre.valable_jusqu_au)


def _remplacee(offre):
    """Le même acheteur a refait son offre, et la nouvelle lui a été transmise : l'ancienne ne court plus pour lui."""
    suivantes, vues = list(Offre.objects.filter(remplace=offre)), set()
    while suivantes:
        suivante = suivantes.pop()
        if suivante.pk in vues:
            continue
        vues.add(suivante.pk)
        if suivante.transmise_au_vendeur_le:
            return "Remplacée par une nouvelle offre"
        if suivante.vendeur_informe_le:  # refaite sans lui être transmise, puis retirée : on le lui a dit
            return "Retirée par l’acheteur"
        suivantes += list(Offre.objects.filter(remplace=suivante))
    return ""


def _etat_offre(offre, jour):
    """Où en est l'offre, pour le vendeur : ce qu'il a fait lui-même, ou ce qu'on lui a dit."""
    sait = bool(offre.vendeur_informe_le)
    # La vente née de cette offre n'a pas abouti, et il le sait : l'offre n'est plus « acceptée ».
    if any(ventes.echouee(v) and _lu(v, "echec") for v in Vente.objects.filter(offre=offre)):
        return "Sans suite", "clos"
    if _remplacee(offre):
        return _remplacee(offre), "clos"
    if offre.etat == "acceptee" and (sait or not offre.contre_montant):
        return "Acceptée", "fait"
    # Close parce qu'une autre est acceptée : il n'a rien refusé, elle suit le sort de l'accord qu'il connaît.
    par_une_autre = offre.motif.startswith("Une autre offre")
    if offre.etat == "refusee" and (sait or not offre.contre_montant) and not par_une_autre:
        return "Refusée", "clos"
    if offre.etat == "retiree" and sait:
        return "Retirée par l’acheteur", "clos"
    if offre.contre_montant and offre.contre_jusqu_au and offre.contre_jusqu_au < jour:
        return "Votre proposition est arrivée à son terme", "clos"  # il n'est plus tenu par ce prix
    if offre.contre_montant:
        return f"Vous avez proposé {offres._euros(offre.contre_montant)}", "attente"
    # La date de validité qu'il a lue : passée, l'offre ne peut plus être acceptée, tant qu'une prolongation ne lui est pas redite.
    lue = _date_lue(offre)
    if lue and lue < jour:
        return "Arrivée à son terme", "clos"
    return "Elle attend votre réponse", "attente"


def _offres(maison, maintenant):
    jour, lignes = timezone.localdate(maintenant), []
    mandat = offres.mandat_des_chiffres(maison)
    for offre in Offre.objects.filter(maison=maison, transmise_au_vendeur_le__isnull=False).order_by("-recue_le"):
        etat, ton = _etat_offre(offre, jour)
        prix = (offre.prix_convenu or offre.montant) if ton == "fait" else offre.montant
        lignes.append({
            "montant": prix, "net": offres.net_vendeur(prix, mandat) if mandat and ton != "clos" else None,
            "nom": offre.au_nom_de if ton != "clos" else "",  # une offre close ne garde pas le nom de son auteur ici
            "financement": FINANCEMENTS.get(offre.financement, "") if ton != "clos" else "",
            "jusqu_au": _date_lue(offre) if etat == "Elle attend votre réponse" else None,
            "contre": offre.contre_montant if etat.startswith("Vous avez proposé") else None,
            "accord_le": offre.suite_le or offre.reponse_le,
            "transmise_le": offre.transmise_au_vendeur_le, "etat": etat, "ton": ton})
    accords = [l["accord_le"] for l in lignes if l["ton"] == "fait" and l["accord_le"]]
    if any(l["ton"] == "fait" for l in lignes):  # son accord donné, les autres offres n'attendent plus rien de lui
        for l in lignes:  # sauf celle qu'on lui a transmise après cet accord : elle lui a été annoncée pour ce qu'elle est
            if l["ton"] == "attente" and not (accords and l["transmise_le"] > max(accords)):
                l.update(etat="Sans suite", ton="clos", nom="", financement="", net=None, jusqu_au=None)
    ordre = {"fait": 0, "attente": 1, "clos": 2}
    return sorted(lignes, key=lambda l: ordre[l["ton"]])


def _retours(maison, maintenant):
    """Les visites dont il a su le moment, et les retours qui lui ont été donnés."""
    from . import visites as regles
    faites = [v for v in maison.visites.filter(annulee_le__isnull=True, connu_vendeur__isnull=False,
                                               creneau__lt=maintenant).order_by("-creneau")]
    donnes = []
    for v in faites:
        if not (v.vendeur_informe_le and v.retour):
            continue
        # Ce que le visiteur a demandé de taire, ou son nom, ne se lit jamais ici, même noté après coup.
        if (v.a_taire and regles.a_taire_dit(v, v.retour)) or regles.alerte_du_retour(v, v.retour):
            continue
        donnes.append({"quand": v.creneau, "texte": v.retour})
    return len(faites), donnes, sum(1 for v in faites if not v.vendeur_informe_le)


def objet_lisible(titre):
    """Le titre d'un message est écrit pour l'agent : ni le canal, ni « remis à », ni un titre qui parle de lui à la
    troisième personne (« Où en est sa recherche ») ne se lisent chez le client."""
    import re
    objet = titre or "Message"
    for canal in courriers.CANAUX.values():
        objet = objet.removesuffix(f", {canal}")
    objet = objet.split(", remis à ")[0]
    return "Message" if re.search(r"\b(sa|son|ses|lui|leur|leurs)\b", objet.lower()) else objet


def sans_salut(personne, texte):
    corps, salut_ = texte.strip(), courriers._salut(personne)
    if corps.startswith(salut_):
        corps = corps[len(salut_):].strip()
    elif corps.startswith("Bonjour") and "\n" in corps:
        corps = corps.split("\n", 1)[-1].strip()
    return " ".join(corps.split())


def _ecrits(personne, maison):
    ecrits = list(Echange.objects.filter(personne=personne, canal="message", maison=maison).exclude(suite="")
                  .order_by("-quand")[:MESSAGES_MONTRES])
    if maisons_de(personne).count() == 1:  # un message sans maison ne s'affiche que s'il n'y a pas de doute
        ecrits += list(Echange.objects.filter(personne=personne, canal="message", maison__isnull=True)
                       .order_by("-quand")[:MESSAGES_MONTRES])
    ecrits = sorted(ecrits, key=lambda e: e.quand, reverse=True)[:MESSAGES_MONTRES]
    salut_ = courriers._salut(personne)
    for e in ecrits:
        corps = e.texte.strip()
        if corps.startswith(salut_):
            corps = corps[len(salut_):].strip()
        elif corps.startswith("Bonjour"):
            corps = corps.split("\n", 1)[-1].strip() if "\n" in corps else corps
        e.objet, e.apercu = objet_lisible(e.suite), " ".join(corps.split())
        e.ia = e.objet.startswith("Compte rendu") and CompteRendu.objects.filter(
            mandat__maison=maison, envoye_le=e.quand, ecrit_par_ia=True).exists()
    return ecrits


def _sites(maison):
    """Les vues et les demandes des sites d'annonces, telles que le dernier point envoyé les lui a données."""
    from .comptes_rendus import _chiffres_des_sites, _jour as jour_ecrit
    dernier = CompteRendu.objects.filter(mandat__maison=maison, envoye_le__isnull=False).order_by("-semaine_du").first()
    dit = _chiffres_des_sites(dernier) if dernier else ""
    return dit.replace("la même semaine", f"la semaine du {jour_ecrit(dernier.semaine_du).split(' ', 1)[1]}") if dit else ""


def _constat(personne, maison):
    """Le constat de la maison, s'il lui a été remis : à relire, ou déjà dit exact."""
    from . import constats
    fiche = constats.du_vendeur(personne, maison)
    if fiche is None:
        return None
    reponse = constats.reponse_de(fiche, personne)
    remarques = reponse["remarques"]
    return {"fiche": fiche, "exact": reponse["exact"], "remarque": bool(remarques),
            "repondu": bool(remarques and remarques[-1].lu_le)}


def carnet(personne, maison, maintenant=None):
    """Tout l'écran du vendeur pour une maison."""
    maintenant = maintenant or timezone.now()
    vente = _vente_connue(maison)
    chemin, faites, mandat = etapes(maison, vente)
    agent = maison.responsable or (mandat.responsable if mandat else None)
    prenom = (agent.first_name or agent.get_full_name()) if agent else ""
    nombre, retours, attendus = _retours(maison, maintenant)
    demandes, recus = _pieces(maison)
    ecrits = _ecrits(personne, maison)
    les_offres = _offres(maison, maintenant)
    apres_compromis = any(e["nom"] == "Compromis signé" and e["fait"] for e in chemin)
    accord = any(e["nom"] == "Offre acceptée" and e["fait"] for e in chemin)
    attendent = [] if accord else [o for o in les_offres if o["ton"] == "attente"]
    # Tenu par le prix qu'il a proposé, il n'a de réponse à donner à personne d'autre pour l'instant.
    a_repondre = [] if any(o["contre"] for o in attendent) else attendent
    for etape in chemin:
        if etape["nom"] == "Offre acceptée" and etape["en_cours"] and attendent:
            etape["nom"] = "Offre reçue" if len(attendent) == 1 else f"{len(attendent)} offres reçues"
            etape["note"] = ("Votre prix est proposé" if not a_repondre else "Elle attend votre réponse"
                             if len(attendent) == 1 else "Elles attendent votre réponse")
    termine_sans_vente = bool(mandat and mandat.etat == Mandat.Etat.TERMINE and vente is None)
    from . import mentions as de_l_agence
    mentions = de_l_agence.lignes()
    return {
        "maison": maison, "salut": salut(personne), "etapes": chemin,
        "passees": faites[:-1] if len(faites) > 3 else [], "montrees": [e for e in chemin if len(faites) <= 3
                                                                    or e not in faites[:-1]],
        "phrase": phrase(maison, vente, chemin, prenom, maintenant, attendent, len(demandes), termine_sans_vente),
        "rendez_vous": _rendez_vous(personne, maison, vente, maintenant, prenom),
        "a_fournir": demandes, "recus": recus,
        "visites_faites": nombre, "retours": retours, "retours_attendus": attendus, "sites": _sites(maison),
        "offres": [o for o in les_offres if o["ton"] != "clos"], "offres_closes": [o for o in les_offres if o["ton"] == "clos"],
        "a_repondre": bool(a_repondre), "accord": accord, "plusieurs": offres.signataires(maison) > 1,
        "sujet_offre": (f"Réponse à l’offre de {offres._euros(a_repondre[0]['montant'])}" if len(a_repondre) == 1
                        else "Réponse aux offres reçues"),
        "sujet_papiers": f"Papiers, {maison.adresse}",
        "ecrits": ecrits[:MESSAGES_OUVERTS], "ecrits_avant": ecrits[MESSAGES_OUVERTS:],
        "agent": agent, "agent_nom": (agent.get_full_name() or agent.username) if agent else "",
        "agent_prenom": prenom or "votre agent",
        "agence": Reglage.valeur_de("agence_nom", "") or "Votre agence", "mentions": [m for m in mentions if m],
        "mandat": mandat, "apres_compromis": apres_compromis, "constat": _constat(personne, maison),
    }
