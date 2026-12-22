import re
"""De l'offre acceptée à l'acte : notaires, compromis, délai de rétractation, prêt, acte, et ce que chacun lit.

Une vente avance d'un geste à la fois. Chaque date dite à quelqu'un est retenue telle qu'il l'a lue : si elle change,
le message est à redire. Rien n'est écrit qui ne soit enregistré ; chaque promesse écrite a sa tâche.
"""

from datetime import datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import courriers, etats, horaires, mandats, offres, pieces, verrous, visites
from .models import Controle, Journal, Offre, Recherche, Tache, Utilisateur, Vente

V = Vente.Etat
ECHECS = {"offre_abandonnee": "L’un des deux renonce avant le compromis", "retractation": "Une rétractation est arrivée",
          "pret_refuse": "Prêt refusé : le notaire confirme que la vente prend fin", "preemption": "Préemption : le notaire confirme qu’elle est définitive",
          "refus_agence": "L’agence se retire de cette vente (après votre contrôle)",
          "annulee": "Autre cas : la vente s’arrête, le notaire le confirme"}
QUESTIONS = dict(mandats.QUESTIONS, fonds="Achète sans prêt et n’explique pas d’où vient l’argent")
SUJETS = ("compromis", "signe", "retractation", "pret", "condition", "acte_date", "acte", "echec")
_euros, _jour = offres._euros, offres._jour


def _heure(moment):
    local = timezone.localtime(moment) if isinstance(moment, datetime) else moment
    return f"{local.hour} h" + (f" {local.minute:02d}" if local.minute else "")


def _moment(moment):
    return f"{_jour(timezone.localdate(moment))} à {_heure(moment)}"


def de_la_maison(maison):
    """La vente en cours de la maison, sinon la dernière."""
    ventes = Vente.objects.filter(mandat__maison=maison).select_related("offre", "mandat")
    return ventes.exclude(etat__in=etats.VENTE_ECHOUEE).order_by("-pk").first() or ventes.order_by("-pk").first()


def echouee(vente):
    return vente.etat in etats.VENTE_ECHOUEE


def a_un_pret(vente):
    return vente.offre.financement in ("pret", "pret_relais")


def prix(vente):
    return vente.offre.prix_convenu or vente.offre.montant


def fin_retractation(notifie_le):
    """Dix jours à compter du lendemain de la remise ; un dernier jour samedi, dimanche ou férié reporte au jour ouvrable suivant."""
    if notifie_le is None:
        return None
    dernier = notifie_le + timedelta(days=10)
    while dernier.weekday() >= 5 or horaires.est_ferie(dernier):
        dernier += timedelta(days=1)
    return dernier


def vend_son_bien(vente):
    """L'offre dépend de la vente du bien de l'acheteur : une condition de plus, à lever avant l'acte."""
    return vente.offre.financement == "vente_prealable"


def controle_de_l_offre(offre):
    return Controle.objects.filter(personne=offre.acheteur, maison=offre.maison).order_by("-pk").first()


def controle_de(vente):
    return controle_de_l_offre(vente.offre)


def controle_valide(vente):
    """Seul le dernier contrôle compte : un refus après une validation bloque de nouveau."""
    dernier = controle_de(vente)
    return bool(dernier and dernier.valide and not dernier.refuse)


def manques_au_notaire(maison):
    """Les pièces dues pour le compromis qui ne sont pas encore reçues."""
    return [l["ligne"].nom for l in pieces.lignes(maison)
            if l["ligne"].quand in ("annonce", "compromis") and not l["fait"] and l["etat"] != "sans_objet"]


def perimes_le(maison, jour):
    """Les diagnostics reçus qui ne seront plus valables ce jour-là."""
    if jour is None:
        return []
    return [l["ligne"].nom for l in pieces.lignes(maison, jour) if l["etat"] == "perimee"]


def jour_de_signature(vente):
    """Le prochain jour de signature connu : compromis, puis acte."""
    if vente.etat == V.OFFRE_ACCEPTEE:
        return timezone.localdate(vente.compromis_prevu_le) if vente.compromis_prevu_le else None
    return vente.acte_prevu_le if vente.etat == V.COMPROMIS and vente.acte_heure else None


def tel_du_notaire(vente, a_qui):
    return vente.notaire_vendeur_tel if a_qui == "vendeur" or vente.meme_notaire else vente.notaire_acheteur_tel


# Ce que chacun a lu

def valeur(vente, sujet):
    """Le fait tel qu'il est aujourd'hui ; comparé à ce que la personne a lu, il dit s'il faut redire."""
    if sujet == "compromis":
        return f"{vente.compromis_prevu_le.isoformat()}|{vente.compromis_lieu}" if vente.compromis_prevu_le else ""
    if sujet == "signe":
        return "|".join(str(x or "") for x in (vente.compromis_le, vente.fin_retractation_acheteur, vente.pret_avant,
                                               vente.acte_prevu_le)) if vente.compromis_notifie_le else ""
    if sujet == "retractation":
        return str(vente.fin_retractation_acheteur) if vente.retractation_passee_le else ""
    if sujet == "pret":
        return str(vente.pret_obtenu_le or "")
    if sujet == "condition":
        return str(vente.condition_levee_le or "")
    if sujet == "acte_date":
        return f"{vente.acte_prevu_le}|{vente.acte_heure}|{vente.acte_lieu}" if vente.acte_heure else ""
    if sujet == "acte":
        return str(vente.acte_le or "")
    if sujet == "echec":
        return vente.etat if echouee(vente) else ""
    return ""


def lu(vente, a_qui, sujet):
    dits = vente.dits if isinstance(vente.dits, dict) else {}
    valeur_lue = dits.get(f"{a_qui}:{sujet}", "")
    return valeur_lue if isinstance(valeur_lue, str) else ""


def a_dire(vente, a_qui, sujet):
    vrai, su = valeur(vente, sujet), lu(vente, a_qui, sujet)
    if sujet == "signe" and vente.acte_heure and su:  # la date de l'acte est fixée : elle se dit par son propre message
        vrai, su = vrai.rsplit("|", 1)[0], (su.rsplit("|", 1)[0] if su.count("|") == 3 else su)
    return bool(vrai) and su != vrai


def _premier_a_dire(vente, sujet, ordre=("acheteur", "vendeur")):
    return next((f"{sujet}:{qui}" for qui in ordre if a_dire(vente, qui, sujet)), "")


# Où en est la vente

def etape(vente, maintenant=None):
    """Le prochain geste. « sujet:à qui » pour un message à envoyer ; un mot seul pour une saisie ou une attente."""
    if vente.close_le:
        return ""
    maintenant = maintenant or timezone.now()
    jour = timezone.localdate(maintenant)
    if echouee(vente):
        return _premier_a_dire(vente, "echec", ("vendeur", "acheteur"))
    if vente.etat == V.ACTE:
        return _premier_a_dire(vente, "acte", ("vendeur", "acheteur"))
    if vente.etat == V.OFFRE_ACCEPTEE:
        if offres.etape(vente.offre, maintenant):
            return "offre"  # l'accord lui-même n'est pas encore dit aux deux
        if not vente.notaire_vendeur or not (vente.meme_notaire or vente.notaire_acheteur):
            return "notaires"
        if not controle_valide(vente):
            return "controle"
        if not vente.dossier_notaire_envoye_le:
            return "dossier"
        if not vente.compromis_prevu_le:
            return "date_compromis"
        if vente.compromis_prevu_le <= maintenant:
            return "signer"  # l'heure est passée : on note la signature, ou on déplace le rendez-vous
        return _premier_a_dire(vente, "compromis") or "signer"
    # Sous compromis
    if not vente.compromis_notifie_le:
        return "remise"
    geste = _premier_a_dire(vente, "signe")
    if geste:
        return geste
    if not vente.retractation_passee_le:
        return "retractation" if jour > vente.fin_retractation_acheteur else "delai"
    geste = _premier_a_dire(vente, "retractation", ("vendeur", "acheteur"))
    if geste:
        return geste
    if a_un_pret(vente):
        if not vente.pret_obtenu_le:
            return "pret"
        geste = _premier_a_dire(vente, "pret")
        if geste:
            return geste
    if vend_son_bien(vente):
        if not vente.condition_levee_le:
            return "condition"
        if a_dire(vente, "vendeur", "condition"):
            return "condition:vendeur"
    if not vente.acte_heure:
        return "date_acte"
    if _acte_a(vente) <= maintenant:
        return "acter"
    return _premier_a_dire(vente, "acte_date") or "acter"


ATTENTES = ("signer", "delai", "pret", "condition", "acter")
GESTES = {"offre": "Accord à confirmer aux deux", "notaires": "Notaires à noter", "controle": "Identité à vérifier",
          "dossier": "Dossier à envoyer au notaire", "date_compromis": "Date du compromis à fixer",
          "compromis": "Date du compromis à dire", "signer": "Compromis à signer", "remise": "Remise du compromis à noter",
          "signe": "Compromis signé à confirmer", "delai": "Délai de rétractation en cours",
          "retractation": "Fin du délai à confirmer", "pret": "Prêt attendu", "condition": "Vente de son bien attendue",
          "date_acte": "Date de l’acte à fixer", "acte_date": "Date de l’acte à dire", "acter": "Acte à signer",
          "acte": "Vente faite, à confirmer", "echec": "Vente arrêtée, à dire"}


def a_faire(vente, maintenant=None):
    geste = etape(vente, maintenant)
    return bool(geste) and geste not in ATTENTES


def pret_en_retard(vente, maintenant=None):
    return (vente.etat == V.COMPROMIS and a_un_pret(vente) and not vente.pret_obtenu_le and bool(vente.pret_avant)
            and timezone.localdate(maintenant) > vente.pret_avant)


def en_retard(vente, maintenant=None):
    maintenant = maintenant or timezone.now()
    geste = etape(vente, maintenant)
    if pret_en_retard(vente, maintenant):
        return True
    if geste in ("signer", "acter"):
        prevu = vente.compromis_prevu_le if geste == "signer" else _acte_a(vente)
        return bool(prevu and maintenant > prevu + timedelta(days=1))
    return bool(geste) and geste != "delai" and Tache.objects.filter(
        vente=vente, faite_le__isnull=True, genre="", pour_le__lt=maintenant).exists()


def statut(vente, maintenant=None):
    """(mot, presse) pour la pastille."""
    geste = etape(vente, maintenant)
    if not geste:
        return ("Vendue" if vente.etat == V.ACTE else "Vente arrêtée" if echouee(vente) else vente.get_etat_display()), False
    if geste == "pret" and pret_en_retard(vente, maintenant):
        return "Délai du prêt dépassé", True
    return GESTES[geste.split(":")[0]], en_retard(vente, maintenant)


def _acte_a(vente):
    if not (vente.acte_prevu_le and vente.acte_heure):
        return None
    return timezone.make_aware(datetime.combine(vente.acte_prevu_le, vente.acte_heure))


def _insecable(texte):
    return texte.replace(" h", "\u00a0h").replace("h ", "h\u00a0")


def points(vente, maintenant=None):
    """Le fil de la vente : ce qui est fait, ce qui attend."""
    geste = etape(vente, maintenant).split(":")[0]

    def ligne(cles, nom, fait, detail=""):
        cles = cles if isinstance(cles, tuple) else (cles,)
        detail = re.sub(r"(\d|1er) (?=[a-zéû]+\b)", "\\1\u00a0", detail or "")  # le jour reste avec son mois
        return {"cle": cles[0], "nom": nom, "fait": bool(fait), "detail": detail, "cours": geste in cles}

    notaires = vente.notaire_vendeur if vente.meme_notaire else " · ".join(
        n for n in (vente.notaire_vendeur, vente.notaire_acheteur) if n)
    lignes = [
        ligne(("offre", "notaires"), "Notaires", vente.notaire_vendeur and (vente.meme_notaire or vente.notaire_acheteur),
              notaires or "celui du vendeur, celui de l’acheteur"),
        ligne("controle", "Identité vérifiée", controle_valide(vente), "pièce vue, registre des gels consulté"),
        ligne("dossier", "Dossier envoyé au notaire", vente.dossier_notaire_envoye_le,
              f"le {_jour(timezone.localdate(vente.dossier_notaire_envoye_le))}" if vente.dossier_notaire_envoye_le else
              "pièces de la maison, prix et coordonnées"),
        ligne(("date_compromis", "compromis", "signer", "remise", "signe"), "Compromis signé", vente.compromis_le,
              f"le {_jour(vente.compromis_le)}" if vente.compromis_le else
              (_insecable(f"rendez-vous {_moment(vente.compromis_prevu_le)}") if vente.compromis_prevu_le
               else "date à fixer avec les notaires")),
    ]
    if vente.etat != V.OFFRE_ACCEPTEE or vente.compromis_le:
        fin = vente.fin_retractation_acheteur
        lignes.append(ligne(("delai", "retractation"), "Délai de rétractation passé", vente.retractation_passee_le,
                            (f"jusqu’au {_jour(fin)} inclus" if fin else "dix jours après la remise du compromis")
                            + (", confirmé par le notaire" if vente.retractation_passee_le else "")))
        if a_un_pret(vente):
            lignes.append(ligne("pret", "Prêt accordé", vente.pret_obtenu_le,
                                f"offre de prêt reçue le {_jour(vente.pret_obtenu_le)}" if vente.pret_obtenu_le else
                                (f"attendu au plus tard le {_jour(vente.pret_avant)}" if vente.pret_avant else "")))
        if vend_son_bien(vente):
            lignes.append(ligne("condition", "Bien de l’acheteur vendu", vente.condition_levee_le,
                                f"le {_jour(vente.condition_levee_le)}" if vente.condition_levee_le else
                                "condition écrite au compromis"))
        acte = _acte_a(vente)
        lignes.append(ligne(("date_acte", "acte_date", "acter", "acte"), "Acte signé", vente.acte_le,
                            f"le {_jour(vente.acte_le)}" if vente.acte_le else
                            (_insecable(f"rendez-vous {_moment(acte)}") if acte else
                             (f"prévu au plus tard le {_jour(vente.acte_prevu_le)}" if vente.acte_prevu_le else ""))))
    if echouee(vente):
        lignes = [l for l in lignes if l["fait"]]
        lignes.append(ligne("echec", ECHECS[vente.etat].split(" : ")[-1].capitalize() if vente.etat == V.ANNULEE
                            else vente.get_etat_display(), not etape(vente, maintenant), vente.motif_etat))
    return lignes


# Les dates promises

def _matin(jour):
    """Dix heures, le premier jour travaillé à partir de ce jour."""
    while jour.weekday() == 6 or horaires.est_ferie(jour):
        jour += timedelta(days=1)
    return timezone.make_aware(datetime.combine(jour, time(10, 0)))


def _ouvre(quand):
    """Aucune tâche un dimanche ni un jour férié : elle glisse au matin du premier jour travaillé."""
    jour = timezone.localdate(quand)
    return quand if jour.weekday() != 6 and not horaires.est_ferie(jour) else _matin(jour)


def _demain(maintenant):
    return timezone.localdate(visites.jour_ouvre_suivant(maintenant))


def _avant(cible, jours, maintenant):
    """« jours » avant la cible, un jour travaillé ; au plus tôt le prochain jour travaillé ; rien s'il est trop tard."""
    quand = max(offres._jour_travaille(cible - timedelta(days=jours)), _demain(maintenant))
    return quand if quand < cible else None


def point_pret(vente, maintenant):
    return _avant(vente.pret_avant, 10, maintenant) if vente.pret_avant else None


def point_visite(vente, maintenant):
    return _avant(vente.acte_prevu_le, 7, maintenant) if vente.acte_prevu_le else None


def confirmation_du_delai(vente):
    """Trois jours travaillés après la fin du délai : une lettre postée le dernier jour a le temps d'arriver."""
    jour = vente.fin_retractation_acheteur
    if jour is None:
        return None
    for _ in range(3):
        jour = timezone.localdate(_matin(jour + timedelta(days=1)))
    return _matin(jour)


def _appel_dit(personne, maintenant):
    """« Je vous appelle aujourd'hui » si c'est tenable : un téléphone, et un jour où l'agence appelle."""
    if personne is None or not personne.telephone:
        return "Écrivez-moi ou appelez-moi quand vous voulez en parler."
    if _trop_tard(maintenant):
        return f"Je vous appelle {_jour(_demain(maintenant))} pour en parler."
    return "Je vous appelle aujourd’hui pour en parler."


def _trop_tard(maintenant):
    """Un appel « aujourd'hui » ne se promet ni un dimanche, ni un jour férié, ni à moins de deux heures de la fermeture."""
    local = timezone.localtime(maintenant)
    return (local.weekday() == 6 or horaires.est_ferie(local.date())
            or (local + timedelta(hours=2)).time() > horaires.FERMETURE or local.hour >= 22)


# Les messages

def _acheteurs(vente, seul, plusieurs):
    return plusieurs if offres.a_plusieurs(vente.offre) else seul


def message(vente, geste=None, agent=None, maintenant=None):
    """(à qui, titre, objet, texte) du message que demande le geste « sujet:à qui », ou None."""
    maintenant = maintenant or timezone.now()
    geste = geste if geste is not None else etape(vente, maintenant)
    if ":" not in geste:
        return None
    sujet, a_qui = geste.split(":")
    offre, maison = vente.offre, vente.mandat.maison
    vendeurs = pieces.vendeurs(maison)
    if a_qui == "vendeur" and not vendeurs:
        return None
    plusieurs_vendeurs = offres.signataires(maison) > 1
    jour = timezone.localdate(maintenant)

    def v(seul, plusieurs):
        return plusieurs if plusieurs_vendeurs else seul

    def a(seul, plusieurs):
        return _acheteurs(vente, seul, plusieurs)

    nom = offres.nom_de(offre)
    la_maison = offres._maison_pour_l_acheteur(maison)
    bonjour = offres._bonjour(offre) if a_qui == "acheteur" else pieces._salut(maison)
    signature = pieces._signature(agent)
    pret, bien = a_un_pret(vente), vend_son_bien(vente)
    connu = lu(vente, a_qui, sujet)
    lui = offre.acheteur if a_qui == "acheteur" else vendeurs[0]
    appel = _appel_dit(lui, maintenant)
    les_acheteurs, l_acheteur = a("l’acheteur", "les acheteurs"), a("L’acheteur", "Les acheteurs")
    de_l_acheteur = a("de l’acheteur", "des acheteurs")
    a_l_acheteur_ = a("À l’acheteur", "Aux acheteurs")

    def rendu(titre, objet, *paragraphes):
        texte = "\n\n".join([bonjour, *[p for p in paragraphes if p], signature]).replace(" ; ", "\u00a0; ").replace(
            " : ", "\u00a0: ")
        return a_qui, titre, objet, texte

    def virement():
        etude = (vente.notaire_vendeur if vente.meme_notaire else vente.notaire_acheteur).split(",")[0].strip()
        return ("avant tout virement, appelez votre notaire" + (f", {etude}," if etude else "")
                + " pour faire confirmer de vive voix le bon relevé d’identité bancaire, quelle que soit l’étude qui reçoit "
                "le virement, à un numéro que vous trouvez vous-même (annuaire des notaires, plaque de l’étude) : de faux "
                "relevés circulent par courriel")

    if sujet == "compromis":
        quand, lieu = _moment(vente.compromis_prevu_le), vente.compromis_lieu
        ou = f", {lieu}" if lieu else ""
        debut = (f"La signature du compromis pour {la_maison} est fixée au {quand}{ou}." if a_qui == "acheteur" else
                 f"La signature du compromis avec {nom} est fixée au {quand}{ou}.")
        if connu:  # un autre moment ou un autre lieu lui a déjà été dit
            avant = datetime.fromisoformat(connu.split("|")[0])
            if avant == vente.compromis_prevu_le:
                debut = f"Le lieu de la signature du compromis change : elle aura lieu le {quand}{ou}."
            else:
                debut = (f"La signature du compromis, que je vous avais annoncée pour le {_moment(avant)}, est déplacée : "
                         f"elle aura lieu le {quand}{ou}.")
        projet = ("Le notaire envoie en général le projet de compromis quelques jours avant : lisez-le, et appelez-moi "
                  "pour toute question. Je serai à la signature avec vous.")
        if a_qui == "acheteur":
            return rendu(f"{a_l_acheteur_} : la\u00a0date du compromis", "Signature du compromis", debut,
                         f"Apportez {a('une pièce d’identité', 'chacun une pièce d’identité')}. Le notaire vous indiquera "
                         f"le montant du dépôt de garantie (souvent 5 à 10 % du prix), à quelle étude le virer et pour quel jour ; "
                         f"{virement()}. " + projet,
                         ("Avant la signature, le notaire vous demandera le prêt que vous comptez demander : montant, durée "
                          "et taux maximum. Voyez votre banque ou votre courtier dès maintenant : ces chiffres seront écrits "
                          "dans le compromis, et c’est ce prêt-là, pas un autre, qu’il faudra demander pour garder le droit "
                          "de récupérer votre dépôt en cas de refus.") if pret else "",
                         "Vous aurez dix jours pour vous rétracter, sans avoir à dire pourquoi : ils se comptent à partir du "
                         "lendemain du jour où le compromis signé vous est remis ou notifié.")
        manque = manques_au_notaire(maison)
        limite = _avant(timezone.localdate(vente.compromis_prevu_le), 3, maintenant)
        conditions = pieces._liste(["ce délai passé"] + (["le prêt obtenu"] if pret else [])
                                   + ([f"{a('son', 'leur')} bien vendu"] if bien else []))
        return rendu(f"{v('Au vendeur', 'Aux vendeurs')} : la\u00a0date du compromis", "Signature du compromis", debut,
                     f"Apportez {v('une pièce d’identité', 'chacun une pièce d’identité')}. " + projet,
                     ("Pour que le notaire ait un dossier complet, il me faut encore : "
                      + pieces._liste([m[0].lower() + m[1:] for m in manque])
                      + ". Envoyez-moi ce que vous avez déjà"
                      + (f" d’ici le {_jour(limite)}" if limite else "")
                      + ", et dites-moi ce qui vous pose une difficulté ou ce que vous ne reconnaissez pas dans cette liste : "
                      "je vous explique chaque pièce et je vous aide à l’obtenir. Ce qui manquerait le jour de la "
                      "signature ne la bloque pas forcément : le notaire nous le dira.") if manque else "",
                     f"Une fois le compromis signé et remis, {a('l’acheteur a', 'les acheteurs ont')} dix jours pour se "
                     f"rétracter : la vente ne sera sûre qu’une fois {conditions}. De votre côté, vous êtes {v('engagé', 'engagés')} dès la "
                     "signature : le vendeur n’a pas de délai de rétractation.")
    if sujet == "signe":
        fin, acte = vente.fin_retractation_acheteur, vente.acte_prevu_le
        court = fin >= jour
        corrige = "Je corrige les dates que je vous ai écrites : voici celles qui comptent. " if connu else ""
        point = point_pret(vente, maintenant)
        mairie = ("Selon l’endroit, le notaire interroge aussi la mairie, parfois la SAFER, qui peuvent avoir le droit "
                  "d’acheter à " + ("votre place" if a_qui == "acheteur" else f"la place {de_l_acheteur}")
                  + " : c’est rare, et il nous prévient si cela arrive.")
        confirme = bool(vente.retractation_passee_le)
        if a_qui == "acheteur":
            delai = (f"{corrige}Le compromis pour {la_maison} est signé depuis le {_jour(vente.compromis_le)}. Il vous a été "
                     f"remis le {_jour(vente.compromis_notifie_le)} : ")
            if court:
                delai += (f"vous pouvez vous rétracter jusqu’au {_jour(fin)} inclus, sans avoir à donner de raison, par "
                          "lettre recommandée avec avis de réception à l’adresse écrite dans le compromis ; c’est la date "
                          "d’envoi qui compte. Passé ce jour, l’achat vous engage, aux conditions écrites dans le compromis.")
            elif confirme:
                delai += (f"votre délai de rétractation a pris fin le {_jour(fin)} au soir, et le notaire a confirmé qu’il "
                          "n’a rien reçu. L’achat vous engage désormais, aux conditions écrites dans le compromis.")
            else:
                delai += (f"vous pouviez vous rétracter jusqu’au {_jour(fin)} inclus (c’est la date d’envoi de la lettre "
                          "qui compte). Je vous écris dès que le notaire me confirme qu’il n’a rien reçu.")
            suite = ""
            if pret and not vente.pret_obtenu_le:
                suite = ("Pour votre prêt, déposez vos demandes sans attendre : le compromis vous demande d’avoir une offre "
                         f"de prêt au plus tard le {_jour(vente.pret_avant)}. Envoyez-m’en une copie dès que vous l’avez. "
                         "Si une banque refuse, prévenez-moi tout de suite par écrit, avec sa lettre, et prévenez le notaire "
                         "comme le compromis le prévoit : vous pouvez encore solliciter une autre banque jusqu’à cette date. "
                         "Un refus qui porte sur le prêt décrit au compromis (montant, durée, taux maximum) vous libère, et "
                         "votre dépôt de garantie vous est rendu ; si vous demandez un autre prêt que celui-là, ou trop "
                         "tard, vous pouvez le perdre : relisez ces chiffres dans le compromis avant de déposer vos demandes. " + (f"Je fais le point avec vous le {_jour(point)}. " if point else "")
                         + "Au vendeur, je dis seulement si le prêt est accordé, refusé pour de bon ou encore à l’étude, jamais le "
                         "détail de votre dossier ; le refus d’une seule banque, tant que vous en sollicitez une autre, reste "
                         "« à l’étude ».")
            elif bien and not vente.condition_levee_le:
                suite = ("Le compromis dépend de la vente de votre bien : tenez-moi au courant de chaque étape, et "
                         "écrivez-moi dès qu’elle est signée.")
            return rendu(f"{a_l_acheteur_} : après le compromis", "Compromis signé : la suite", delai, suite,
                         f"La signature de l’acte est prévue au plus tard le {_jour(acte)} ; je vous écris dès que la date "
                         "exacte est fixée avec les notaires. " + mairie)
        if confirme:
            delai = "Le délai de rétractation est passé, et le notaire a confirmé qu’il n’a rien reçu."
        elif court:
            delai = (f"{l_acheteur} {a('peut', 'peuvent')} se rétracter jusqu’au {_jour(fin)} inclus : je vous écris dès que "
                     "le notaire me confirme que ce délai est passé.")
        else:
            delai = (f"{l_acheteur} {a('pouvait', 'pouvaient')} se rétracter jusqu’au {_jour(fin)} inclus : je vous écris "
                     "dès que le notaire me confirme qu’il n’a rien reçu.")
        if pret and not vente.pret_obtenu_le:
            delai += (f" {a('Son', 'Leur')} prêt doit être accordé au plus tard le {_jour(vente.pret_avant)} : "
                      + (f"je fais le point avec {a('lui', 'eux')} le {_jour(point)} et je vous écris ce jour-là pour vous dire s’il est "
                         "accordé, refusé ou encore à l’étude." if point else "je vous écris dès qu’il est accordé."))
        if bien and not vente.condition_levee_le:
            delai += f" La vente dépend aussi de celle de {a('son', 'leur')} bien : je vous écris dès qu’elle est faite."
        return rendu(f"{v('Au vendeur', 'Aux vendeurs')} : après le compromis", "Compromis signé : la suite",
                     f"{corrige}Le compromis avec {nom} est signé depuis le {_jour(vente.compromis_le)}. " + delai,
                     f"L’acte est prévu au plus tard le {_jour(acte)}. D’ici là, la maison reste la vôtre : gardez-la assurée "
                     "et entretenue, et ne résiliez aucun contrat avant la signature de l’acte. " + mairie)
    if sujet == "retractation":
        fin = _jour(vente.fin_retractation_acheteur)
        if a_qui == "acheteur":
            return rendu(f"{a_l_acheteur_} : délai de rétractation passé", "Votre délai de rétractation est passé",
                         f"Votre délai de rétractation a pris fin le {fin} au soir, et le notaire me confirme qu’il n’a rien "
                         "reçu : l’achat vous engage désormais, aux conditions écrites dans le compromis."
                         + (f" Pensez à votre prêt : l’offre est attendue au plus tard le {_jour(vente.pret_avant)}."
                            if pret and not vente.pret_obtenu_le and vente.pret_avant >= jour else ""))
        restes = ([f"{a('son', 'leur')} prêt, attendu au plus tard le {_jour(vente.pret_avant)}"]
                  if pret and not vente.pret_obtenu_le and vente.pret_avant >= jour else
                  [f"{a('son', 'leur')} prêt"] if pret and not vente.pret_obtenu_le else [])
        restes += [f"la vente de {a('son', 'leur')} bien"] if bien and not vente.condition_levee_le else []
        reste = (f"Reste encore : {pieces._liste(restes)}. Je vous écris dès que c’est fait." if restes else
                 "Prochaine étape : la date de l’acte, que je fixe avec les notaires. Je vous l’écris dès qu’elle est arrêtée.")
        return rendu(f"{v('Au vendeur', 'Aux vendeurs')} : délai de rétractation passé", "Le délai de rétractation est passé",
                     f"Le délai de rétractation de {nom} a pris fin le {fin} au soir, et le notaire me confirme qu’il n’a "
                     f"reçu aucune rétractation. {reste}")
    if sujet == "pret":
        if a_qui == "acheteur":
            return rendu(f"{a_l_acheteur_} : offre de prêt bien reçue", "Votre offre de prêt",
                         f"J’ai bien reçu la copie de votre offre de prêt, que vous avez reçue le {_jour(vente.pret_obtenu_le)} : "
                         "la condition de prêt du compromis est remplie, et je le dis au vendeur, sans autre détail. La loi "
                         "vous laisse dix jours de réflexion : vous ne pouvez accepter l’offre qu’à partir du onzième jour "
                         f"après l’avoir reçue, soit le {_jour(vente.pret_obtenu_le + timedelta(days=11))}. Elle reste valable au moins trente jours : notez la date limite "
                         "d’acceptation qui y figure, puis envoyez votre acceptation à la banque et prévenez le notaire.",
                         "Prochaine étape : la date de l’acte, que je fixe avec les notaires. Je vous l’écris dès qu’elle "
                         "est arrêtée.")
        suite = (f"Reste la vente de {a('son', 'leur')} bien : je vous écris dès qu’elle est faite."
                 if bien and not vente.condition_levee_le else
                 "Prochaine étape : la date de l’acte, que je fixe avec les notaires. Je vous l’écris dès qu’elle est arrêtée.")
        return rendu(f"{v('Au vendeur', 'Aux vendeurs')} : le prêt est accordé", f"Le prêt {de_l_acheteur} est accordé",
                     f"{nom} {a('a', 'ont')} reçu {a('son', 'leur')} offre de prêt : la condition de prêt du compromis est "
                     f"remplie. {suite}")
    if sujet == "condition":
        return rendu(f"{v('Au vendeur', 'Aux vendeurs')} : le bien {de_l_acheteur} est vendu",
                     f"Le bien {de_l_acheteur} est vendu",
                     f"{nom} {a('a', 'ont')} vendu {a('son', 'leur')} bien : cette condition du compromis est remplie. "
                     "Prochaine étape : la date de l’acte, que je fixe avec les notaires. Je vous l’écris dès qu’elle est "
                     "arrêtée.")
    if sujet == "acte_date":
        quand = _moment(_acte_a(vente))
        ou = f", {vente.acte_lieu}" if vente.acte_lieu else ""
        debut = (f"L’acte de vente de {la_maison} sera signé le {quand}{ou}." if a_qui == "acheteur" else
                 f"L’acte de vente de votre maison sera signé le {quand}{ou}.")
        if connu and connu.split("|")[1] not in ("None", ""):
            jour_dit, heure_dit = connu.split("|")[0], connu.split("|")[1]
            avant = timezone.make_aware(datetime.combine(datetime.fromisoformat(jour_dit).date(),
                                                         time.fromisoformat(heure_dit)))
            if avant == _acte_a(vente):
                debut = f"Le lieu de la signature de l’acte change : elle aura lieu le {quand}{ou}."
            else:
                debut = (f"La signature de l’acte, que je vous avais annoncée pour le {_moment(avant)}, est déplacée : elle "
                         f"aura lieu le {quand}{ou}.")
        visite = point_visite(vente, maintenant)
        le_jour = _jour(vente.acte_prevu_le)
        mandat = vente.mandat
        decompte = (f"Le notaire vous vire le prix dans les jours qui suivent la signature : {_euros(prix(vente))}, moins les "
                    f"honoraires de l’agence ({_euros(offres.honoraires(prix(vente), mandat))}) et ce que son décompte prévoit "
                    "(un prêt en cours, par exemple). Demandez-lui ce décompte avant la signature.")
        if a_qui == "acheteur":
            return rendu(f"{a_l_acheteur_} : la\u00a0date de l’acte", "Signature de l’acte", debut,
                         f"D’ici là :\n• le notaire vous dira la somme à lui verser et pour quand ; {virement()} ;\n"
                         + ("• prévenez votre banque de cette date, pour le versement des fonds ;\n" if pret else "")
                         + f"• assurez la maison à partir du {le_jour}, et envoyez l’attestation au notaire ;\n"
                         f"• apportez {a('une pièce d’identité', 'chacun une pièce d’identité')}.",
                         "Vous pouvez revoir la maison juste avant de signer, la veille ou le matin même : je vous appelle "
                         f"le {_jour(visite)} pour convenir du moment." if lui.telephone and visite else
                         "Vous pouvez revoir la maison juste avant de signer, la veille ou le matin même : dites-moi ce "
                         "que vous préférez.")
        return rendu(f"{v('Au vendeur', 'Aux vendeurs')} : la\u00a0date de l’acte", "Signature de l’acte", debut,
                     "Pour ce jour-là :\n• la maison vide et propre, sauf ce que le compromis prévoit de laisser ;\n"
                     "• les compteurs relevés (eau, électricité, gaz) ;\n• toutes les clés, télécommandes et notices ;\n"
                     f"• {v('une pièce d’identité', 'chacun une pièce d’identité')}.",
                     f"Ne résiliez l’assurance et les abonnements qu’après la signature. {a('L’acheteur voudra', 'Les acheteurs voudront')} "
                     "sans doute revoir la maison la veille ou le matin de la signature : je vous appelle"
                     + (f" d’ici le {_jour(visite)}" if visite else " très vite") + " pour convenir du moment.", decompte)
    if sujet == "acte":
        if a_qui == "vendeur":
            return rendu(f"{v('Au vendeur', 'Aux vendeurs')} : la vente est faite", "Votre maison est vendue",
                         f"L’acte est signé depuis le {_jour(vente.acte_le)} : votre maison est vendue. Merci de votre "
                         "confiance.",
                         "Le notaire vous vire le prix sous quelques jours, selon le décompte qu’il vous a remis, avec une "
                         "attestation de vente. Vous pouvez maintenant résilier l’assurance et les abonnements de la "
                         "maison, à la date de l’acte.",
                         "Je reste joignable si une question se pose après la vente.")
        return rendu(f"{a_l_acheteur_} : la vente est faite", "Bienvenue chez vous",
                     f"L’acte est signé depuis le {_jour(vente.acte_le)} : vous êtes chez vous. Merci de votre confiance.",
                     "Pensez à mettre l’eau, l’électricité et le gaz à votre nom. Le notaire vous enverra votre titre de "
                     "propriété dans quelques mois ; d’ici là, l’attestation qu’il vous a remise en tient lieu.",
                     "Si une question se pose sur la maison, écrivez-moi : je fais le lien avec " + v("le vendeur", "les vendeurs") + ".")
    if sujet == "echec":
        en_vente = mandats_en_cours(vente)
        suite_vendeur = ("Votre maison est de nouveau à vendre : je reprends les visites et je rappelle les personnes qui "
                         f"s’y étaient intéressées. {appel}" if en_vente else appel)
        recherche = "Je reste à votre disposition si vous reprenez votre recherche."
        # Le rendez-vous de signature que la personne a lu est annulé : c'est écrit, avec sa date.
        avant_compromis = not vente.compromis_le
        su = lu(vente, a_qui, "compromis" if avant_compromis else "acte_date")
        annule = ""
        if su:
            try:
                if avant_compromis:
                    quand = timezone.localdate(datetime.fromisoformat(su.split("|")[0]))
                else:
                    quand = datetime.strptime(su.split("|")[0], "%Y-%m-%d").date()
                annule = (f" Le rendez-vous de signature du {_jour(quand)} chez le notaire est annulé." if quand >= jour
                          else "")
            except ValueError:
                annule = " Le rendez-vous de signature chez le notaire est annulé."

        def fin(titre, objet, debut, *suite):
            return rendu(titre, objet, debut + annule, *suite)

        au_vendeur, a_l_acheteur = v("Au vendeur", "Aux vendeurs"), a_l_acheteur_
        if vente.etat == V.RETRACTATION:
            if a_qui == "vendeur":
                return fin(f"{au_vendeur} : rétractation {de_l_acheteur}", f"Rétractation {de_l_acheteur}",
                           f"Une rétractation écrite est arrivée de la part de {nom}, dans le délai de dix jours que la loi "
                           f"{a('lui', 'leur')} donne : la vente n’aura pas lieu, et la loi ne {a('lui', 'leur')} demande "
                           f"aucune raison. Vous ne devez rien ; {a('son', 'leur')} dépôt de garantie {a('lui', 'leur')} "
                           "est rendu.", suite_vendeur)
            return fin(f"{a_l_acheteur} : rétractation notée", "Votre rétractation",
                       f"Je note votre rétractation pour {la_maison} : la vente n’aura pas lieu et vous n’avez rien à "
                       "justifier. Le notaire vous rend votre dépôt de garantie ; la loi lui donne vingt et un jours pour "
                       "le faire.", recherche)
        if vente.etat == V.PRET_REFUSE:
            if a_qui == "vendeur":
                return fin(f"{au_vendeur} : le prêt n’est pas accordé", f"Le prêt {de_l_acheteur} n’est pas accordé",
                           f"{nom} {a('n’a', 'n’ont')} pas obtenu {a('son', 'leur')} prêt, et le notaire confirme que ce refus "
                           "correspond au prêt prévu au compromis : la vente prend fin. Vous ne devez rien, et le dépôt de "
                           f"garantie {a('lui', 'leur')} est rendu.", suite_vendeur)
            return fin(f"{a_l_acheteur} : la vente prend fin", "Votre prêt et la vente",
                       f"Le notaire confirme que le refus de votre banque correspond au prêt prévu au compromis : la vente de "
                       f"{la_maison} prend fin, sans frais pour vous, et il vous rend votre dépôt de garantie.", appel)
        if vente.etat == V.PREEMPTION:
            if a_qui == "vendeur":
                return fin(f"{au_vendeur} : la maison est préemptée", "Préemption de votre maison",
                           "Le notaire me confirme que le titulaire du droit de préemption (la mairie ou la SAFER) achète "
                           f"votre maison à la place de {nom} : la vente à {nom} prend fin. Le notaire vous explique "
                           "lui-même la suite, le prix et le calendrier. D’ici là, rien ne change pour la maison : "
                           "gardez-la assurée et entretenue.", appel)
            return fin(f"{a_l_acheteur} : la maison est préemptée", "Préemption de la maison",
                       "Le notaire me confirme que le titulaire du droit de préemption (la mairie ou la SAFER) achète "
                       f"{la_maison} à votre place : le compromis prend fin, sans frais pour vous, et le notaire vous rend "
                       "votre dépôt de garantie. Voyez avec lui et avec votre banque ce que devient votre offre de prêt.",
                       appel)
        if vente.etat == V.ANNULEE and not vente.compromis_le:
            return fin(f"{au_vendeur if a_qui == 'vendeur' else a_l_acheteur} : la vente ne se fera pas",
                       "Notre intervention dans la vente",
                       "L’agence met fin à son intervention dans la vente " + (f"à {nom}" if a_qui == "vendeur" else
                                                                             f"de {la_maison}")
                       + " : elle ne peut pas la mener à son terme. Le compromis n’était pas signé, et vous ne devez rien "
                       "à l’agence. Le notaire vous dira la suite.", appel)
        if vente.etat == V.ANNULEE:
            debut = ("Le notaire me confirme que la vente " + (f"à {nom}" if a_qui == "vendeur" else f"de {la_maison}")
                     + " s’arrête. Il vous en explique lui-même les raisons et les suites, pour le dépôt de garantie "
                     "notamment.")
            return fin(f"{au_vendeur if a_qui == 'vendeur' else a_l_acheteur} : la vente s’arrête", "La vente s’arrête",
                       debut, appel)
        par_l_acheteur = vente.motif_etat.startswith("Acheteur")
        if a_qui == "vendeur":
            if par_l_acheteur:
                return fin(f"{au_vendeur} : la vente ne se fera pas", "La vente ne se fera pas",
                           f"{nom} {a('renonce', 'renoncent')} par écrit à acheter votre maison. Le compromis n’était pas "
                           "signé : la vente ne se fera pas.", suite_vendeur)
            return fin(f"{au_vendeur} : votre renoncement est noté", "Votre renoncement",
                       f"Je note votre écrit : vous renoncez à vendre à {nom}. Le compromis n’était pas signé ; je "
                       f"{a('le', 'les')} préviens.", appel)
        if par_l_acheteur:
            return fin(f"{a_l_acheteur} : votre renoncement est noté", "Votre renoncement",
                       f"Je note votre écrit : vous renoncez à acheter {la_maison}. Le compromis n’était pas signé ; "
                       f"{v('le vendeur est prévenu', 'les vendeurs sont prévenus')}.", recherche)
        return fin(f"{a_l_acheteur} : le vendeur renonce", "La vente de la maison",
                   f"{v('Le vendeur', 'Les vendeurs')} de {la_maison} {v('renonce', 'renoncent')} par écrit à la vente, "
                   "avant la signature du compromis. Vous ne devez rien.", appel)
    return None


def court(vente, geste, agent=None, maintenant=None):
    """La version brève pour un SMS, quand le message entier part par courriel."""
    if ":" not in (geste or ""):
        return ""
    sujet, a_qui = geste.split(":")
    vendeurs = pieces.vendeurs(vente.mandat.maison)
    courriel = vente.offre.acheteur.courriel if a_qui == "acheteur" else any(p.courriel for p in vendeurs)
    prevu = message(vente, geste, agent, maintenant)
    if not courriel or prevu is None or sujet == "echec":  # une mauvaise nouvelle ne part pas par SMS : on appelle
        return ""
    nom = (agent.get_full_name() if agent is not None else "") or ""
    if sujet == "compromis":
        debut = f"Signature du compromis : {_moment(vente.compromis_prevu_le)}" + (f", {vente.compromis_lieu}" if vente.compromis_lieu else "")
    elif sujet == "acte_date":
        debut = f"Signature de l’acte : {_moment(_acte_a(vente))}" + (f", {vente.acte_lieu}" if vente.acte_lieu else "")
    else:
        debut = prevu[2]
    return f"{debut}. Le détail est dans mon courriel de ce jour." + (f" {nom}" if nom else "")


def au_notaire(vente, geste, agent=None):
    """(courriels, objet, texte) d'une question courte à l'étude, pour l'étape en cours ; rien si elle n'en demande pas."""
    mels = ",".join(m for m in (vente.notaire_vendeur_mel, "" if vente.meme_notaire else vente.notaire_acheteur_mel) if m)
    maison, nom = vente.mandat.maison, offres.nom_de(vente.offre)
    if not mels or geste not in ("remise", "retractation"):
        return None
    if geste == "remise":
        corps = (f"Le compromis de la vente {maison.adresse} à {nom} est signé. Pouvez-vous me donner la date à laquelle il a "
                 "été remis ou notifié au dernier des acheteurs ? C’est d’elle que part le délai de rétractation.")
    else:
        corps = (f"Vente {maison.adresse} à {nom} : le délai de rétractation prenait fin le "
                 f"{_jour(vente.fin_retractation_acheteur)}. Pouvez-vous me confirmer par retour qu’aucune rétractation n’est "
                 "arrivée à l’étude ?")
    return mels, f"Vente {maison.adresse}", "\n\n".join(["Maître,", corps, pieces._signature(agent)])


def pour_le_notaire(vente, agent=None):
    """(courriels, objet, texte) du message qui accompagne le dossier : tout ce que l'étude demande, en une fois."""
    offre, maison, mandat = vente.offre, vente.mandat.maison, vente.mandat
    acheteur, vendeurs = offre.acheteur, pieces.vendeurs(maison)
    montant = prix(vente)

    def fiche(personne, nom=None):
        return " · ".join(x for x in (nom or str(personne), personne.telephone, personne.courriel) if x)

    financement = {"comptant": "sans prêt", "pret": "avec un prêt", "pret_relais": "avec un prêt relais",
                   "vente_prealable": "sous condition de la vente de son bien"}.get(offre.financement, "")
    if a_un_pret(vente) and offre.apport:
        financement += (f" (apport annoncé : {_euros(offre.apport)} ; montant, durée et taux maximaux du prêt à faire "
                        "préciser par l’acheteur, frais d’acte compris)")
    manque = manques_au_notaire(maison)
    conditions = (offre.contre_conditions or offre.conditions or "").strip()
    lignes = [
        "Maître,",
        f"Voici le dossier de la vente de la maison située {maison.adresse}, {maison.code_postal} {maison.commune}.".replace("  ", " "),
        "Vendeur : " + (" ; ".join(fiche(p) for p in vendeurs) or "voir le mandat joint") + (
            f"\nNotaire du vendeur : {vente.notaire_vendeur}" if vente.notaire_vendeur else ""),
        "Acheteur : " + fiche(acheteur, offres.nom_de(offre)) + (
            "\nMême notaire" if vente.meme_notaire else f"\nNotaire de l’acheteur : {vente.notaire_acheteur}"),
        f"Prix : {_euros(montant)}, honoraires de l’agence inclus. Honoraires : {_euros(offres.honoraires(montant, mandat))} "
        f"toutes taxes comprises, à la charge du vendeur (mandat n° {mandat.numero})." if getattr(mandat, "numero", None) else
        f"Prix : {_euros(montant)}, honoraires de l’agence inclus, à la charge du vendeur : "
        f"{_euros(offres.honoraires(montant, mandat))} toutes taxes comprises.",
        f"Financement : {financement}." if financement else "",
        f"Conditions de l’offre : {conditions}" if conditions else "",
        "Dépôt de garantie : à convenir entre les parties ; dites-moi ce que vous proposez.",
        "Merci de faire figurer nos honoraires dans le compromis et dans la déclaration d’intention d’aliéner.",
        "Pièces jointes : l’offre acceptée, le mandat, les pièces et diagnostics de la maison."
        + (f"\nPièces à venir : {pieces._liste([m[0].lower() + m[1:] for m in manque])}." if manque else ""),
        "Pouvez-vous me proposer une date de signature du compromis, la date limite du prêt et la date de l’acte, "
        "et me dire ce qu’il vous manque ?",
        pieces._signature(agent),
    ]
    mels = ",".join(m for m in (vente.notaire_vendeur_mel, "" if vente.meme_notaire else vente.notaire_acheteur_mel) if m)
    return mels, f"Vente {maison.adresse} : dossier pour le compromis", "\n\n".join(l for l in lignes if l)


def mandats_en_cours(vente):
    return offres.mandat_de(vente.mandat.maison) is not None


empreinte = offres.empreinte


# Les tâches

def _tache(vente, auteur, maintenant):
    """Ferme la tâche du geste fait, et pose celle du geste suivant, à son heure."""
    Tache.objects.filter(vente=vente, faite_le__isnull=True, genre="").update(faite_le=maintenant)
    geste = etape(vente, maintenant)
    if not geste or geste == "offre":
        return
    sujet = geste.split(":")[0]
    nom, vite = offres.nom_de(vente.offre), maintenant + timedelta(hours=2)
    a_qui = "au vendeur" if geste.endswith(":vendeur") else f"à {nom}"
    dans_deux_jours = _matin(timezone.localdate(maintenant) + timedelta(days=2))
    titres = {
        "notaires": ("Vente : noter les notaires", vite),
        "controle": (f"Vente : vérifier l’identité de {nom}", vite),
        "dossier": ("Vente : envoyer le dossier au notaire", vite),
        "date_compromis": ("Vente : fixer la date du compromis", dans_deux_jours),
        "compromis": (f"Vente : dire la date du compromis {a_qui}", vite),
        "signer": ("Vente : noter le compromis signé", (vente.compromis_prevu_le or maintenant) + timedelta(hours=3)),
        "remise": ("Vente : noter le jour où le compromis est remis à l’acheteur",
                   _matin(timezone.localdate(maintenant) + timedelta(days=1))),
        "signe": (f"Vente : confirmer le compromis {a_qui}", vite),
        "delai": ("Vente : faire confirmer par le notaire la fin du délai de rétractation",
                  confirmation_du_delai(vente) if vente.fin_retractation_acheteur else vite),
        "retractation": ("Vente : faire confirmer par le notaire la fin du délai de rétractation",
                         max(confirmation_du_delai(vente) or vite, vite)),
        "pret": (f"Vente : noter le prêt de {nom}, attendu le {_jour(vente.pret_avant)}" if vente.pret_avant else
                 f"Vente : noter le prêt de {nom}", _matin(vente.pret_avant) if vente.pret_avant else vite),
        "condition": (f"Vente : savoir où en est la vente du bien de {nom}",
                      _matin(timezone.localdate(maintenant) + timedelta(days=14))),
        "date_acte": ("Vente : fixer la date de l’acte", dans_deux_jours),
        "acte_date": (f"Vente : dire la date de l’acte {a_qui}", vite),
        "acter": ("Vente : noter l’acte signé", (_acte_a(vente) or maintenant) + timedelta(hours=3)),
        "acte": (f"Vente faite : l’écrire {a_qui}", vite),
        "echec": (f"Vente arrêtée : l’écrire {a_qui}"
                  + (", et prévenir le notaire" if vente.dossier_notaire_envoye_le and vente.etat not in (
                      V.PREEMPTION, V.ANNULEE) else ""), vite),
    }
    if ":" in geste and sujet in ("retractation", "pret", "condition"):
        titres[sujet] = ({"retractation": f"Vente : écrire {a_qui} que le délai est passé",
                          "pret": f"Vente : écrire {a_qui} pour le prêt accordé",
                          "condition": "Vente : écrire au vendeur que le bien de l’acheteur est vendu"}[sujet], vite)
    titre, quand = titres[sujet]
    Tache.objects.create(titre=titre[:200], pour_le=_ouvre(quand), maison=vente.mandat.maison, vente=vente,
                         responsable=vente.responsable or auteur)


def _suivi(vente, auteur, titre, jour, maintenant):
    """Une promesse à date, ou une chose à ne pas oublier : sa tâche vit à côté du fil, et se coche à la main."""
    quand = _matin(max(jour, timezone.localdate(maintenant)))
    if Tache.objects.filter(vente=vente, genre="suivi", titre=titre[:200], faite_le__isnull=True).update(pour_le=quand):
        return
    Tache.objects.create(titre=titre[:200], genre="suivi", pour_le=_matin(max(jour, timezone.localdate(maintenant))),
                         maison=vente.mandat.maison, vente=vente, responsable=vente.responsable or auteur)


def demarrer(offre, auteur, maintenant):
    """L'accord sur le prix est dit aux deux : la première tâche de la vente se pose, une seule fois."""
    vente = Vente.objects.filter(offre=offre).first()
    if vente and not vente.close_le and not Tache.objects.filter(vente=vente, faite_le__isnull=True, genre="").exists():
        _tache(vente, auteur, maintenant)


def _appel(vente, auteur, personne, maintenant, pourquoi):
    """« Je vous appelle » : la tâche qui le porte, le jour dit."""
    if personne is None or not personne.telephone:
        return
    quand = _matin(_demain(maintenant)) if _trop_tard(maintenant) else maintenant + timedelta(hours=2)
    Tache.objects.create(titre=f"Appeler {personne} : {pourquoi}"[:200], genre="appel", pour_le=quand, vente=vente,
                         maison=vente.mandat.maison, personne=personne, responsable=vente.responsable or auteur)


def _rendez_vous(vente, auteur, titre, quand, lieu, maintenant):
    """La signature est dans l'agenda (et sur le téléphone) ; elle se déplace depuis la vente."""
    tache = Tache.objects.filter(vente=vente, genre="rendez_vous", titre__startswith=titre, faite_le__isnull=True).first()
    if tache is None:
        Tache.objects.create(titre=f"{titre} : {vente.mandat.maison.adresse}"[:200], genre="rendez_vous", pour_le=quand,
                             lieu=lieu[:200], vente=vente, maison=vente.mandat.maison,
                             responsable=vente.responsable or auteur)
    else:
        tache.pour_le, tache.lieu = quand, lieu[:200]
        tache.save(update_fields=["pour_le", "lieu"])


def _fin_des_rendez_vous(vente, maintenant, titre="", annule=False):
    taches = Tache.objects.filter(vente=vente, genre="rendez_vous", faite_le__isnull=True)
    if titre:
        taches = taches.filter(titre__startswith=titre)
    taches.update(faite_le=maintenant, **({"annulee_le": maintenant} if annule else {}))


def _diagnostics(vente, auteur, jour, maintenant):
    """Un diagnostic périmé le jour de la signature : une tâche pour le faire refaire à temps."""
    perimes = perimes_le(vente.mandat.maison, jour)
    if perimes:
        _suivi(vente, auteur, "Faire refaire avant la signature : " + pieces._liste([p[0].lower() + p[1:] for p in perimes]),
               _demain(maintenant), maintenant)


# Les gestes

def _futur(quand, maintenant, quoi):
    if quand is None:
        raise ValidationError(f"Indiquez le jour et l’heure {quoi}.")
    if quand < maintenant:
        raise ValidationError("Ce moment est passé : notez un rendez-vous à venir.")
    if quand > maintenant + timedelta(days=365):
        raise ValidationError("Cette date est trop lointaine : vérifiez l’année.")
    jour = timezone.localdate(quand)
    if jour.weekday() == 6 or horaires.est_ferie(jour):
        raise ValidationError("Ce jour est un dimanche ou un jour férié : vérifiez la date avec le notaire.")
    return quand.replace(second=0, microsecond=0)


def _dates_du_compromis(vente, jour, signe_le, notifie_le, pret_avant, acte_avant, remise=True):
    """Les dates écrites dans le compromis, vérifiées entre elles. Rien de passé n'est noté comme à venir."""
    if signe_le is None or signe_le > jour or (signe_le != vente.compromis_le and signe_le < jour - timedelta(days=90)):
        raise ValidationError("Notez le jour où le compromis a été signé : aujourd’hui ou avant.")
    accord = timezone.localdate(vente.offre.reponse_le) if vente.offre.reponse_le else signe_le
    if signe_le < accord or (notifie_le and notifie_le < accord):
        raise ValidationError(f"Le compromis ne peut pas dater d’avant l’accord sur le prix ({_jour(accord)}) : vérifiez "
                              "le mois.")
    if signe_le.weekday() == 6 or horaires.est_ferie(signe_le):
        raise ValidationError("Ce jour est un dimanche ou un jour férié : vérifiez la date avec le notaire.")
    if vente.pret_obtenu_le and signe_le > vente.pret_obtenu_le:
        raise ValidationError("Le compromis ne peut pas être signé après l’offre de prêt déjà notée.")
    if remise and (notifie_le is None or notifie_le < signe_le or notifie_le > jour):
        raise ValidationError("Notez le jour où le compromis signé a été remis au dernier des acheteurs (ou la lettre "
                              "présentée) : c’est de là que partent les dix jours.")
    if a_un_pret(vente) and not vente.pret_obtenu_le:
        if pret_avant is None or pret_avant <= signe_le:
            raise ValidationError("Notez la date limite du prêt écrite dans le compromis.")
        if pret_avant < jour:
            raise ValidationError("La date limite du prêt est déjà passée : voyez avec le notaire s’il faut un avenant, "
                                  "et notez la nouvelle date.")
    fin = fin_retractation(notifie_le) if remise else signe_le + timedelta(days=10)
    if acte_avant is None or acte_avant <= fin or (a_un_pret(vente) and pret_avant and acte_avant < pret_avant):
        raise ValidationError("La date prévue pour l’acte doit venir après le délai de rétractation"
                              + (f" (qui court jusqu’au {_jour(fin)})" if remise else "")
                              + ", et après le prêt : notez celle que le compromis prévoit.")
    if acte_avant < jour:
        raise ValidationError("La date prévue pour l’acte est déjà passée : notez celle qui est convenue désormais.")
    if acte_avant > signe_le + timedelta(days=540):
        raise ValidationError("Cette date d’acte est trop lointaine : vérifiez l’année.")
    return fin


@transaction.atomic
def noter(vente, auteur, quoi, maintenant=None, vu=None, **dit):
    """Un geste de l'agent sur la vente. « vu » est l'empreinte du texte affiché : on ne garde que ce qui est parti."""
    maintenant = maintenant or timezone.now()
    vente = Vente.objects.select_for_update().select_related("offre", "mandat").get(pk=vente.pk)
    geste, jour = etape(vente, maintenant), timezone.localdate(maintenant)
    maison, acheteur = vente.mandat.maison, vente.offre.acheteur
    vendeurs = pieces.vendeurs(maison)
    nom = offres.nom_de(vente.offre)
    if vente.close_le:
        if quoi == "dire":
            return vente  # second appui sur le dernier message
        raise ValidationError("Cette vente est terminée : plus rien ne se note ici.")

    if quoi == "dire":
        if ":" not in geste:
            return vente  # second appui : le message est déjà noté
        sujet, a_qui = geste.split(":")
        prevu = message(vente, geste, auteur, maintenant)
        if prevu is None:
            if vu != empreinte(geste):
                return vente  # second appui, ou écran d'une autre étape : rien n'est noté
            Journal.objects.create(auteur=auteur, action="dit au représentant", objet=f"Vente {vente.pk}",
                                   detail=GESTES[sujet])
        else:
            if vu is not None and vu != empreinte(prevu[3]):
                raise ValidationError("Le texte a changé depuis l’affichage : relisez le message ci-dessous, renvoyez-le, "
                                      "puis notez l’envoi.")
            lui = acheteur if a_qui == "acheteur" else (vendeurs[0] if vendeurs else None)
            courriers.garder([acheteur] if a_qui == "acheteur" else vendeurs, maison, auteur,
                             prevu[1].split(" : ", 1)[-1].capitalize(), prevu[3], maintenant)
            if "Je vous appelle" in prevu[3] and sujet == "echec":
                _appel(vente, auteur, lui, maintenant, "la vente s’arrête")
            if sujet == "signe" and "je fais le point avec" in prevu[3].lower() and point_pret(vente, maintenant):
                _suivi(vente, auteur, f"Faire le point sur le prêt avec {nom}, et l’écrire au vendeur",
                       point_pret(vente, maintenant), maintenant)
            if sujet == "acte_date" and point_visite(vente, maintenant):
                _suivi(vente, auteur, "Organiser la visite avant l’acte, avec l’acheteur et le vendeur",
                       point_visite(vente, maintenant), maintenant)
        vente.dits = dict(vente.dits or {}, **{f"{a_qui}:{sujet}": valeur(vente, sujet)})
    elif echouee(vente) or vente.etat == V.ACTE:
        raise ValidationError("Cette vente ne change plus : il reste seulement à l’écrire aux deux.")
    elif quoi == "notaires":
        if vente.etat != V.OFFRE_ACCEPTEE and not (dit.get("vendeur") or "").strip():
            raise ValidationError("Notez le notaire du vendeur : son nom et sa ville.")
        du_vendeur, de_l_acheteur = (dit.get("vendeur") or "").strip()[:120], (dit.get("acheteur") or "").strip()[:120]
        meme = bool(dit.get("meme"))
        if not du_vendeur:
            raise ValidationError("Notez le notaire du vendeur : son nom et sa ville.")
        if not meme and not de_l_acheteur:
            raise ValidationError("Notez le notaire de l’acheteur, ou cochez qu’il prend celui du vendeur.")
        for cle in ("vendeur_mel", "acheteur_mel"):
            mel = (dit.get(cle) or "").strip()
            if mel and ("@" not in mel or " " in mel or len(mel) > 120):
                raise ValidationError("Vérifiez le courriel de l’étude.")
        vente.notaire_vendeur, vente.meme_notaire = du_vendeur, meme
        vente.notaire_acheteur = "" if meme else de_l_acheteur
        vente.notaire_vendeur_tel = (dit.get("vendeur_tel") or "").strip()[:30]
        vente.notaire_vendeur_mel = (dit.get("vendeur_mel") or "").strip()
        vente.notaire_acheteur_tel = "" if meme else (dit.get("acheteur_tel") or "").strip()[:30]
        vente.notaire_acheteur_mel = "" if meme else (dit.get("acheteur_mel") or "").strip()
    elif quoi == "controle":
        if geste != "controle" and dit.get("accepte", True):
            return vente  # second appui : le contrôle est déjà validé
        if vente.etat != V.OFFRE_ACCEPTEE:
            raise ValidationError("Le compromis est signé : un doute se traite avec le titulaire de la carte et le notaire. "
                                  "Appelez-les.")
        _controler(vente, auteur, maintenant, **dit)
    elif quoi == "dossier":
        if geste != "dossier":
            return vente
        if not controle_valide(vente):
            raise ValidationError("Le contrôle d’identité de l’acheteur n’est pas validé.")
        verrous.verifier_envoi_au_notaire(vente)
        vente.dossier_notaire_envoye_le = maintenant
        Journal.objects.create(auteur=auteur, action="dossier envoyé au notaire", objet=f"Vente {vente.pk}",
                               detail=vente.notaire_vendeur[:150])
    elif quoi == "date_compromis":
        if vente.etat != V.OFFRE_ACCEPTEE:
            raise ValidationError("Le compromis est déjà signé.")
        if geste in ("offre", "notaires", "controle", "dossier"):
            raise ValidationError("Chaque chose en son temps : terminez d’abord l’étape en cours.")
        quand = _futur(dit.get("quand"), maintenant, "de la signature")
        lieu = (dit.get("lieu") or "").strip()[:200]
        if not lieu:
            raise ValidationError("Indiquez où l’on signe : l’étude du notaire, et sa ville.")
        vente.compromis_prevu_le, vente.compromis_lieu = quand, lieu
        _rendez_vous(vente, auteur, "Signature du compromis", quand, lieu, maintenant)
        _diagnostics(vente, auteur, timezone.localdate(quand), maintenant)
    elif quoi == "signer":
        if geste != "signer":
            if vente.etat == V.COMPROMIS:
                return vente  # second appui
            raise ValidationError("Dites d’abord la date du compromis aux deux : le message est prêt ci-dessous.")
        signe_le, pret_avant, acte_avant = dit.get("signe_le"), dit.get("pret_avant"), dit.get("acte_avant")
        if signe_le and maintenant < vente.compromis_prevu_le and signe_le >= timezone.localdate(vente.compromis_prevu_le):
            raise ValidationError(f"La signature est prévue le {_moment(vente.compromis_prevu_le)} : notez-la après le "
                                  "rendez-vous.")
        _dates_du_compromis(vente, jour, signe_le, None, pret_avant, acte_avant, remise=False)
        vente.compromis_le, vente.acte_prevu_le = signe_le, acte_avant
        vente.pret_avant = pret_avant if a_un_pret(vente) else None
        vente.save()
        if not vente.vendeur_avise_le and not Tache.objects.filter(vente=vente, titre=AVIS_TACHE).exists():
            _suivi(vente, auteur, AVIS_TACHE, signe_le + timedelta(days=1), maintenant)
        etats.changer_etat(vente, V.COMPROMIS, auteur)
        _fin_des_rendez_vous(vente, maintenant, "Signature du compromis")
        Recherche.objects.filter(personne=acheteur).exclude(etat__in=("a_achete", "desinscrit")).update(etat="compromis")
    elif quoi in ("remise", "corriger"):
        if vente.etat != V.COMPROMIS:
            raise ValidationError("Le compromis n’est pas encore noté signé.")
        if quoi == "remise" and geste != "remise":
            return vente
        signe_le = dit.get("signe_le") or vente.compromis_le
        notifie_le = dit.get("notifie_le") or vente.compromis_notifie_le
        pret_avant = dit.get("pret_avant") or vente.pret_avant
        acte_avant = dit.get("acte_avant") or (vente.acte_prevu_le if not vente.acte_heure else None)
        if quoi == "corriger":
            if vente.compromis_notifie_le is None:
                raise ValidationError("Notez d’abord le jour où le compromis a été remis à l’acheteur.")
            if vente.retractation_passee_le and (signe_le, notifie_le) != (vente.compromis_le, vente.compromis_notifie_le):
                raise ValidationError("Le notaire a confirmé la fin du délai : ces dates ne se corrigent plus ici.")
            if vente.acte_heure:
                acte_avant = vente.acte_prevu_le  # la date de l'acte est fixée : elle se déplace par son propre geste
        fin = _dates_du_compromis(vente, jour, signe_le, notifie_le, pret_avant,
                                  acte_avant if not vente.acte_heure else max(acte_avant, jour + timedelta(days=1)))
        vente.compromis_le, vente.compromis_notifie_le, vente.fin_retractation_acheteur = signe_le, notifie_le, fin
        if a_un_pret(vente) and not vente.pret_obtenu_le:
            vente.pret_avant = pret_avant
        if not vente.acte_heure:
            vente.acte_prevu_le = acte_avant
        if not vente.vendeur_avise_le and not Tache.objects.filter(vente=vente, titre=AVIS_TACHE).exists():
            _suivi(vente, auteur, AVIS_TACHE, signe_le + timedelta(days=1), maintenant)
        if quoi == "remise":
            _suivi(vente, auteur, "Vérifier avec le notaire que le dépôt de garantie est versé",
                   timezone.localdate(_matin(notifie_le + timedelta(days=7))), maintenant)
            if a_un_pret(vente):
                _suivi(vente, auteur, f"Demander à {nom} la preuve du dépôt des demandes de prêt",
                       timezone.localdate(_matin(signe_le + timedelta(days=15))), maintenant)
        else:
            Journal.objects.create(auteur=auteur, action="dates du compromis corrigées", objet=f"Vente {vente.pk}",
                                   detail=valeur(vente, "signe"))
    elif quoi == "retractation":
        if geste != "retractation":
            if vente.retractation_passee_le:
                return vente
            raise ValidationError("Le délai de rétractation n’est pas encore passé." if geste == "delai" else
                                  "Ce n’est pas l’étape en cours.")
        vente.retractation_passee_le = maintenant
    elif quoi == "pret":
        if vente.etat != V.COMPROMIS or not a_un_pret(vente):
            raise ValidationError("Cette vente n’attend pas de prêt.")
        if vente.pret_obtenu_le:
            return vente
        if vente.compromis_notifie_le is None:
            raise ValidationError("Notez d’abord le jour où le compromis a été remis à l’acheteur.")
        obtenu = dit.get("obtenu_le")
        offres._ecrit(dit.get("comment", ""))
        if obtenu is None or obtenu > jour or obtenu < vente.compromis_le:
            raise ValidationError("Notez le jour où l’acheteur a reçu son offre de prêt : entre le compromis et aujourd’hui.")
        vente.pret_obtenu_le = obtenu
        Tache.objects.filter(vente=vente, genre="suivi", titre__contains="prêt",
                             faite_le__isnull=True).update(faite_le=maintenant)
    elif quoi == "condition":
        if geste != "condition":
            if vente.condition_levee_le:
                return vente
            raise ValidationError("Ce n’est pas l’étape en cours.")
        offres._ecrit(dit.get("comment", ""))
        vente.condition_levee_le = jour
    elif quoi == "date_acte":
        if vente.etat != V.COMPROMIS or geste.split(":")[0] not in ("date_acte", "acte_date", "acter"):
            raise ValidationError("La date de l’acte se fixe une fois le délai de rétractation passé et les conditions "
                                  "du compromis remplies.")
        quand = _futur(dit.get("quand"), maintenant, "de l’acte")
        lieu = (dit.get("lieu") or "").strip()[:200]
        if not lieu:
            raise ValidationError("Indiquez où l’on signe : l’étude du notaire, et sa ville.")
        local = timezone.localtime(quand)
        if vente.pret_obtenu_le and local.date() < vente.pret_obtenu_le + timedelta(days=11):
            raise ValidationError("L’acheteur ne peut accepter son offre de prêt qu’à partir du onzième jour : l’acte ne peut "
                                  f"pas être signé avant le {_jour(vente.pret_obtenu_le + timedelta(days=11))}.")
        premiere = not vente.acte_heure
        vente.acte_prevu_le, vente.acte_heure, vente.acte_lieu = local.date(), local.time().replace(second=0, microsecond=0), lieu
        _rendez_vous(vente, auteur, "Signature de l’acte", quand, lieu, maintenant)
        _diagnostics(vente, auteur, local.date(), maintenant)
        if premiere or Tache.objects.filter(vente=vente, faite_le__isnull=True, titre__startswith="Envoyer la facture").exists():
            _suivi(vente, auteur, "Envoyer la facture d’honoraires au notaire",
                   _avant(local.date(), 10, maintenant) or _demain(maintenant), maintenant)
    elif quoi == "acter":
        if geste != "acter":
            raise ValidationError("Ce n’est pas encore l’étape de l’acte.")
        acte_le = dit.get("acte_le")
        if acte_le is None or acte_le > jour:
            raise ValidationError("Notez le jour où l’acte a été signé : aujourd’hui ou avant.")
        if acte_le >= vente.acte_prevu_le and maintenant < _acte_a(vente):
            raise ValidationError(f"L’acte est prévu le {_moment(_acte_a(vente))} : notez-le après le rendez-vous.")
        if acte_le.weekday() == 6 or horaires.est_ferie(acte_le):
            raise ValidationError("Ce jour est un dimanche ou un jour férié : vérifiez la date avec le notaire.")
        if acte_le <= vente.fin_retractation_acheteur or (
                vente.pret_obtenu_le and acte_le < vente.pret_obtenu_le + timedelta(days=11)):
            raise ValidationError("L’acte ne peut pas dater d’avant la fin du délai de rétractation, ni d’avant le onzième "
                                  "jour après l’offre de prêt : vérifiez la date.")
        if acte_le < vente.acte_prevu_le:  # signé plus tôt que prévu : la date du rendez-vous suit
            vente.acte_prevu_le = acte_le
            for a_qui in ("acheteur", "vendeur"):
                vente.dits[f"{a_qui}:acte_date"] = valeur(vente, "acte_date")
        vente.acte_le = acte_le
        vente.save()
        etats.changer_etat(vente, V.ACTE, auteur)
        if vente.mandat.etat in (vente.mandat.Etat.SIGNE, vente.mandat.Etat.TERMINE):
            etats.changer_etat(vente.mandat, vente.mandat.Etat.VENDU, auteur)
        _fin_des_rendez_vous(vente, maintenant)
        # La lettre due après le compromis ne se ferme que par sa preuve, même une fois l'acte signé.
        Tache.objects.filter(vente=vente, genre="suivi", faite_le__isnull=True).exclude(
            titre__contains="honoraires").exclude(titre=AVIS_TACHE).update(faite_le=maintenant)
        Recherche.objects.filter(personne=acheteur).exclude(etat="desinscrit").update(etat="a_achete")
        _suivi(vente, auteur, "Vérifier que les honoraires sont encaissés", acte_le + timedelta(days=10), maintenant)
        _suivi(vente, auteur, AVIS_TACHE_ACTE, acte_le + timedelta(days=1), maintenant)
    elif quoi == "echouer":
        _echouer(vente, auteur, maintenant, **dit)
    else:
        raise ValidationError("Ce geste n’existe pas.")
    if (echouee(vente) or vente.etat == V.ACTE) and not etape(vente, maintenant):
        vente.close_le = maintenant
    vente.save()
    _tache(vente, auteur, maintenant)
    return vente


def _controler(vente, auteur, maintenant, **dit):
    controler_acheteur(vente.offre, auteur, maintenant, **dit)


def controler_acheteur(offre, auteur, maintenant=None, piece="", ne_le=None, ne_a="", reponses=None, risque="", gel=False,
                       decision="", accepte=True, second=False, **_):
    """Le contrôle contre le blanchiment de l'acheteur. Il se fait dès son offre, et avant tout compromis.
    La décision est celle de l'agent."""
    maintenant = maintenant or timezone.now()
    vente = getattr(offre, "vente", None)
    acheteur, reponses = offre.acheteur, {cle: bool(valeur_) for cle, valeur_ in (reponses or {}).items()}
    deux = offres.a_plusieurs(offre)
    if (vente is None and (offre.etat not in offres.EN_COURS or offre.close_le)) or (vente is not None and echouee(vente)):
        raise ValidationError("Cette offre ne court plus : il n’y a plus de contrôle à faire ici.")
    if not accepte:
        if not decision.strip():
            raise ValidationError("Écrivez en une phrase pourquoi vous refusez.")
    else:
        mandats._identite(piece, ne_le, ne_a)
        if risque not in mandats.RISQUES:
            raise ValidationError("Indiquez le niveau de risque.")
        if any(reponses.values()) and risque == "faible":
            raise ValidationError("Vous avez coché un signal : le risque ne peut pas être « faible ».")
        if not gel:
            raise ValidationError("Consultez d’abord le registre des gels d’avoirs, puis cochez la case.")
        if deux and not second:
            raise ValidationError("Ils sont deux à acheter : vérifiez aussi la pièce de l’autre acheteur et cherchez son "
                                  "nom au registre, puis cochez la case.")
        refus = Controle.objects.filter(personne=acheteur, refuse=True).exists()
        delicat = ("Risque élevé" if risque == "eleve" else "Personne exposée" if reponses.get("expose")
                   else "Un refus a déjà été noté pour cette personne" if refus else "")
        if delicat and not decision.strip():
            raise ValidationError(f"{delicat} : écrivez votre décision et ce qui la motive.")
        if delicat and auteur.role != Utilisateur.Role.TITULAIRE:
            raise ValidationError(f"{delicat} : seul le titulaire de la carte peut accepter ce dossier. "
                                  "Appelez-le avant d’aller plus loin.")
        acheteur.ne_le, acheteur.ne_a = ne_le, ne_a.strip()[:80]
        acheteur.save(update_fields=["ne_le", "ne_a"])
    Controle.objects.create(
        personne=acheteur, maison=offre.maison, piece_type=piece if piece in mandats.PIECES else "",
        niveau_risque=risque if accepte else "", questions=reponses, refuse=not accepte, decision=decision.strip()[:200],
        gel_avoirs_verifie_le=timezone.localdate(maintenant) if accepte else None,
        valide_par=auteur if accepte else None, valide_le=maintenant if accepte else None)
    Journal.objects.create(auteur=auteur, action="contrôle de l'acheteur",
                           objet=f"Vente {vente.pk}" if vente is not None else f"Offre {offre.pk}",
                           detail=("validé" + (", les deux acheteurs vus" if deux else "")) if accepte
                           else f"refusé : {decision.strip()[:150]}")


AVIS = {"recommande": "Lettre recommandée avec avis de réception",
        "recommande_electronique": "Lettre recommandée électronique, avec son accord préalable",
        "remis": "Écrit remis contre récépissé ou émargement"}
AVIS_JOURS = 8
AVIS_TACHE = "Informer le vendeur de la vente conclue, par un écrit avec preuve de remise (huit jours au plus)"


AVIS_TACHE_ACTE = "Informer le vendeur que l’acte est signé, par un écrit avec preuve de remise (huit jours au plus)"
AVIS_TEMPS = {"compromis": ("vendeur_avise", AVIS_TACHE), "acte": ("vendeur_avise_acte", AVIS_TACHE_ACTE)}


def avis_note(vente, temps="compromis"):
    """(date, mode, numéro) de l'information déjà notée pour ce temps de la vente, ou None."""
    champ = AVIS_TEMPS[temps][0]
    le = getattr(vente, f"{champ}_le")
    return (le, getattr(vente, f"{champ}_comment"), getattr(vente, f"{champ}_reference")) if le else None


def avis_au_vendeur(vente, temps="compromis"):
    """La date limite pour informer le vendeur, avec preuve de remise : huit jours après le compromis, puis de nouveau
    huit jours après l'acte. None si c'est fait ou sans objet (vente non aboutie). Aucune des deux ne s'efface avec
    le temps : une lettre oubliée reste à noter, même après l'acte, même dossier clos."""
    if avis_note(vente, temps) or echouee(vente):
        return None
    if temps == "acte":  # le dossier se clôt le jour où chacun sait que l'acte est signé : cette lettre reste due
        return vente.acte_le + timedelta(days=AVIS_JOURS) if vente.acte_le else None
    return vente.compromis_le + timedelta(days=AVIS_JOURS) if vente.compromis_le else None


def lettre_d_avis(vente, temps="compromis", auteur=None):
    """Le texte à coller dans la lettre : un projet, à faire relire avant le premier usage."""
    from .models import Reglage
    maison, offre = vente.mandat.maison, vente.offre
    prix = offres._euros(offre.prix_convenu or offre.montant)
    mandat = vente.mandat
    du_mandat = f"au mandat n° {mandat.numero}" if mandat.numero else "au mandat"
    objet = "acte de vente signé" if temps == "acte" else "compromis de vente signé"
    lignes = [f"Objet : {objet}, {maison.adresse}", "", "Madame, Monsieur,", ""]
    if temps == "acte":
        chez = f"chez {vente.notaire_vendeur}" if vente.notaire_vendeur else "chez le notaire"
        lignes.append(f"Conformément {du_mandat} que vous nous avez confié, nous vous informons que l’acte de vente de votre "
                      f"bien situé {maison.adresse} a été signé le {vente.acte_le.strftime('%d/%m/%Y')} {chez}, "
                      f"avec {offres.nom_de(offre)}, au prix de {prix}. La vente est conclue.")
        if mandat.taux_honoraires:
            du = offres.honoraires(offre.prix_convenu or offre.montant, mandat)
            lignes.append(f"Les honoraires de l’agence, prévus par le mandat, s’élèvent à {offres._euros(du)} toutes taxes "
                          "comprises.")
    else:
        lignes.append(f"Conformément {du_mandat} que vous nous avez confié, nous vous informons que le compromis de vente de "
                      f"votre bien situé {maison.adresse} a été signé le {vente.compromis_le.strftime('%d/%m/%Y')} avec "
                      f"{offres.nom_de(offre)}, au prix de {prix}.")
        if vente.acte_prevu_le and not vente.acte_le:
            lignes.append("La signature de l’acte chez le notaire est prévue au plus tard le "
                          f"{vente.acte_prevu_le.strftime('%d/%m/%Y')}.")
    signataire = auteur.get_full_name() if auteur else ""
    lignes += ["", "Nous restons à votre disposition.", "", f"Le {timezone.localdate().strftime('%d/%m/%Y')}"]
    lignes += [ligne for ligne in (signataire, Reglage.valeur_de("agence_nom", "") or "L’agence") if ligne]
    return "\n".join(lignes)


def noter_l_avis(vente, auteur, comment, le=None, reference="", corriger=False, maintenant=None, temps="compromis"):
    maintenant = maintenant or timezone.now()
    if temps not in AVIS_TEMPS:
        raise ValidationError("Cette information n’existe pas.")
    champ, tache = AVIS_TEMPS[temps]
    depuis = vente.acte_le if temps == "acte" else vente.compromis_le
    if not depuis:
        raise ValidationError("L’acte n’est pas encore signé." if temps == "acte"
                              else "Le compromis n’est pas encore signé.")
    if echouee(vente):
        raise ValidationError("Cette vente n’a pas abouti : il n’y a plus d’information à noter.")
    if avis_note(vente, temps) and not corriger:
        raise ValidationError("C’est déjà noté. Pour changer la date ou le numéro, utilisez « Corriger ».")
    if corriger and not avis_note(vente, temps):
        raise ValidationError("Rien n’est encore noté : il n’y a rien à corriger.")
    if comment not in AVIS:
        raise ValidationError("Indiquez comment le vendeur a été informé : il faut une preuve de remise.")
    reference = " ".join((reference or "").split())[:60]
    if comment != "remis" and not reference:
        raise ValidationError("Recopiez le numéro du recommandé : c’est lui qui prouve l’envoi.")
    jour = le or timezone.localdate(maintenant)
    if jour < depuis or jour > timezone.localdate(maintenant):
        raise ValidationError("La date d’envoi est entre la signature " + ("de l’acte" if temps == "acte" else "du compromis")
                              + " et aujourd’hui.")
    setattr(vente, f"{champ}_le", jour)
    setattr(vente, f"{champ}_comment", comment)
    setattr(vente, f"{champ}_reference", reference)
    vente.save(update_fields=[f"{champ}_le", f"{champ}_comment", f"{champ}_reference"])
    Tache.objects.filter(vente=vente, genre="suivi", titre=tache, faite_le__isnull=True).update(faite_le=maintenant)
    Journal.objects.create(auteur=auteur, action=("vendeur informé de l’acte signé" if temps == "acte"
                                                  else "vendeur informé de la vente conclue")
                           + (" (corrigé)" if corriger else ""),
                           objet=f"Vente {vente.pk}", detail=f"{AVIS[comment]}, le {jour.strftime('%d/%m/%Y')}"
                           + (f", n° {reference}" if reference else ""))
    return vente


def avis_blocs(vente, auteur=None):
    """Les blocs de l'écran de la vente : l'information après le compromis, puis après l'acte."""
    blocs = []
    for temps, ancre, titre, fait in (
            ("compromis", "avis", "Informer le vendeur que le compromis est signé", "Vendeur informé du compromis le"),
            ("acte", "avis-acte", "Informer le vendeur que l’acte est signé", "Vendeur informé de l’acte le")):
        avant, note = avis_au_vendeur(vente, temps), avis_note(vente, temps)
        if not avant and not (note and not echouee(vente)):
            continue
        blocs.append({"temps": temps, "ancre": ancre, "titre": titre, "fait_titre": fait, "avant": avant,
                      "note": note, "mode": AVIS.get(note[1], "") if note else "",
                      "lettre": lettre_d_avis(vente, temps, auteur)})
    return blocs


def echecs_possibles(vente):
    if vente.etat == V.OFFRE_ACCEPTEE:
        dernier = controle_de(vente)
        return ["offre_abandonnee"] + (["refus_agence"] if dernier and dernier.refuse else [])
    if vente.etat != V.COMPROMIS:
        return []
    possibles = []
    if not vente.retractation_passee_le:
        possibles.append("retractation")
    if a_un_pret(vente) and not vente.pret_obtenu_le:
        possibles.append("pret_refuse")
    return possibles + ["preemption", "annulee"]


def _echouer(vente, auteur, maintenant, pourquoi="", par="", comment="", tous=False, motif="", **_):
    """La vente n'aboutit pas : un écrit, un motif, et la maison se remet en vente."""
    if pourquoi not in echecs_possibles(vente):
        raise ValidationError("Indiquez pourquoi la vente n’aboutit pas.")
    if "refus_agence" in echecs_possibles(vente) and auteur.role != Utilisateur.Role.TITULAIRE:
        raise ValidationError("Le contrôle de l’acheteur est refusé : seul le titulaire de la carte décide de la suite. "
                              "Appelez-le.")
    if pourquoi == "refus_agence":
        if auteur.role != Utilisateur.Role.TITULAIRE:
            raise ValidationError("Seul le titulaire de la carte peut arrêter la vente après un contrôle : appelez-le.")
        pourquoi, motif = "annulee", "Arrêt après le contrôle de l’acheteur"
        comment = "décision du titulaire"
    else:
        offres._ecrit(comment)
    jour = timezone.localdate(maintenant)
    plusieurs = False
    if pourquoi == "offre_abandonnee":
        if par not in ("acheteur", "vendeur"):
            raise ValidationError("Indiquez qui renonce : l’acheteur ou le vendeur.")
        plusieurs = offres.a_plusieurs(vente.offre) if par == "acheteur" else offres.signataires(vente.mandat.maison) > 1
        texte = ("Acheteur" if par == "acheteur" else "Vendeur") + f" : renonce avant le compromis, {comment}"
    elif pourquoi == "annulee":
        if auteur.role != Utilisateur.Role.TITULAIRE:
            raise ValidationError("Seul le titulaire de la carte peut noter ce cas : appelez-le.")
        if len(motif.strip()) < 10:
            raise ValidationError("Écrivez en une phrase ce qui arrête la vente : cette note reste à l’agence.")
        texte = f"{motif.strip()[:150]} ({comment})"
    else:
        texte = {"retractation": f"Rétractation reçue {comment}", "pret_refuse": f"Refus de prêt reçu {comment}",
                 "preemption": f"Préemption annoncée par le notaire, {comment}"}[pourquoi]
    if pourquoi == "retractation" and vente.fin_retractation_acheteur and (
            jour > vente.fin_retractation_acheteur + timedelta(days=7)):
        raise ValidationError("Le délai de rétractation est passé depuis plus d’une semaine : une rétractation tardive se "
                              "traite avec le notaire (« Autre cas »).")
    if plusieurs and not tous:
        raise ValidationError("Ils sont plusieurs : il faut l’écrit de chacun.")
    vente.save()
    etats.changer_etat(vente, pourquoi, auteur, texte[:200])
    _fin_des_rendez_vous(vente, maintenant, annule=True)
    Tache.objects.filter(vente=vente, faite_le__isnull=True).update(faite_le=maintenant)
    Tache.objects.filter(offre=vente.offre, faite_le__isnull=True).update(faite_le=maintenant)
    offres.vente_non_aboutie(vente, maintenant)
    Recherche.objects.filter(personne=vente.offre.acheteur, etat__in=("offre", "compromis")).update(etat="en_visites")
    if pourquoi != "preemption" and mandats_en_cours(vente):
        # ceux qui avaient fait une offre apprennent que la maison est de nouveau à vendre
        for autre in Offre.objects.filter(maison=vente.mandat.maison, motif__startswith="Une autre offre").exclude(
                pk=vente.offre_id).select_related("acheteur"):
            Tache.objects.create(titre=f"Rappeler {autre.acheteur} : la maison est de nouveau à vendre"[:200], genre="appel",
                                 pour_le=visites.jour_ouvre_suivant(maintenant), maison=vente.mandat.maison,
                                 personne=autre.acheteur, responsable=vente.responsable or auteur)


def resume(maison):
    """Une ligne pour la fiche de la maison ; vide s'il n'y a pas de vente."""
    vente = de_la_maison(maison)
    if vente is None:
        return ""
    mot = statut(vente)[0]
    if vente.etat == V.ACTE:
        return f"Vendue le {_jour(vente.acte_le)}" + ("" if vente.close_le else f" · {mot[0].lower()}{mot[1:]}")
    return mot
