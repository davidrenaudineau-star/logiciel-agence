"""De l'offre acceptée à l'acte : notaires, compromis, délai de rétractation, prêt, acte, et ce que chacun lit.

Une vente avance d'un geste à la fois. Chaque date dite à quelqu'un est retenue telle qu'il l'a lue : si elle change,
le message est à redire. Rien n'est écrit qui ne soit enregistré ; chaque promesse écrite a sa tâche.
"""

from datetime import datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import courriers, etats, horaires, mandats, offres, pieces, verrous, visites
from .models import Controle, Journal, Offre, Recherche, Tache, Vente

V = Vente.Etat
ECHECS = {"offre_abandonnee": "L’un des deux renonce avant le compromis", "retractation": "L’acheteur se rétracte",
          "pret_refuse": "Le prêt est refusé", "preemption": "La maison est préemptée"}
QUESTIONS = dict(mandats.QUESTIONS, fonds="Achète sans prêt et n’explique pas d’où vient l’argent")
SUJETS = ("compromis", "signe", "retractation", "pret", "acte_date", "acte", "echec")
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


def controle_de(vente):
    return Controle.objects.filter(personne=vente.offre.acheteur, maison=vente.mandat.maison).order_by("-pk").first()


def controle_valide(vente):
    return verrous._controle_valide(vente.offre.acheteur, vente.mandat.maison)


def manques_au_notaire(maison):
    """Les pièces dues pour le compromis qui ne sont pas encore reçues."""
    return [l["ligne"].nom for l in pieces.lignes(maison)
            if l["ligne"].quand in ("annonce", "compromis") and not l["fait"] and l["etat"] != "sans_objet"]


# Ce que chacun a lu

def valeur(vente, sujet):
    """Le fait tel qu'il est aujourd'hui ; comparé à ce que la personne a lu, il dit s'il faut redire."""
    if sujet == "compromis":
        return f"{vente.compromis_prevu_le.isoformat()}|{vente.compromis_lieu}" if vente.compromis_prevu_le else ""
    if sujet == "signe":
        return "|".join(str(x or "") for x in (vente.compromis_le, vente.fin_retractation_acheteur,
                                               vente.pret_avant)) if vente.compromis_le else ""
    if sujet == "retractation":
        return str(vente.fin_retractation_acheteur) if vente.retractation_passee_le else ""
    if sujet == "pret":
        return str(vente.pret_obtenu_le or "")
    if sujet == "acte_date":
        return f"{vente.acte_prevu_le}|{vente.acte_heure}|{vente.acte_lieu}" if vente.acte_heure else ""
    if sujet == "acte":
        return str(vente.acte_le or "")
    if sujet == "echec":
        return vente.etat if echouee(vente) else ""
    return ""


def lu(vente, a_qui, sujet):
    return (vente.dits or {}).get(f"{a_qui}:{sujet}", "")


def a_dire(vente, a_qui, sujet):
    return bool(valeur(vente, sujet)) and lu(vente, a_qui, sujet) != valeur(vente, sujet)


def _premier_a_dire(vente, sujet, ordre=("acheteur", "vendeur")):
    return next((f"{sujet}:{qui}" for qui in ordre if a_dire(vente, qui, sujet)), "")


# Où en est la vente

def etape(vente, maintenant=None):
    """Le prochain geste. « sujet:à qui » pour un message à envoyer ; un mot seul pour une saisie ou une attente."""
    if vente.close_le:
        return ""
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
        return _premier_a_dire(vente, "compromis") or "signer"
    # Sous compromis
    geste = _premier_a_dire(vente, "signe")
    if geste:
        return geste
    if not vente.retractation_passee_le:
        return "retractation" if vente.fin_retractation_acheteur and jour > vente.fin_retractation_acheteur else "delai"
    if a_dire(vente, "vendeur", "retractation"):
        return "retractation:vendeur"
    if a_un_pret(vente) and not vente.pret_obtenu_le:
        return "pret"
    if a_dire(vente, "vendeur", "pret"):
        return "pret:vendeur"
    if not vente.acte_heure:
        return "date_acte"
    return _premier_a_dire(vente, "acte_date") or "acter"


ATTENTES = ("signer", "delai", "pret", "acter")
GESTES = {"offre": "Accord à confirmer aux deux", "notaires": "Notaires à noter", "controle": "Identité de l’acheteur à vérifier",
          "dossier": "Dossier à envoyer au notaire", "date_compromis": "Date du compromis à fixer",
          "compromis": "Date du compromis à dire", "signer": "Compromis à signer", "signe": "Compromis signé à confirmer",
          "delai": "Délai de rétractation en cours", "retractation": "Fin du délai à faire confirmer",
          "pret": "Prêt de l’acheteur attendu", "date_acte": "Date de l’acte à fixer", "acte_date": "Date de l’acte à dire",
          "acter": "Acte à signer", "acte": "Vente faite, à confirmer", "echec": "Vente non aboutie, à dire"}


def a_faire(vente, maintenant=None):
    geste = etape(vente, maintenant)
    return bool(geste) and geste not in ATTENTES


def en_retard(vente, maintenant=None):
    maintenant = maintenant or timezone.now()
    jour, geste = timezone.localdate(maintenant), etape(vente, maintenant)
    if geste == "pret" and vente.pret_avant and jour > vente.pret_avant:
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
        return ("Vendue" if vente.etat == V.ACTE else "Vente non aboutie" if echouee(vente) else vente.get_etat_display()), False
    return GESTES[geste.split(":")[0]], en_retard(vente, maintenant)


def _acte_a(vente):
    if not (vente.acte_prevu_le and vente.acte_heure):
        return None
    return timezone.make_aware(datetime.combine(vente.acte_prevu_le, vente.acte_heure))


def points(vente, maintenant=None):
    """Le fil de la vente : ce qui est fait, ce qui attend."""
    geste = etape(vente, maintenant).split(":")[0]
    pret = a_un_pret(vente)

    def ligne(cles, nom, fait, detail=""):
        cles = cles if isinstance(cles, tuple) else (cles,)
        return {"cle": cles[0], "nom": nom, "fait": bool(fait), "detail": detail, "cours": geste in cles}

    notaires = vente.notaire_vendeur if vente.meme_notaire else " · ".join(
        n for n in (vente.notaire_vendeur, vente.notaire_acheteur) if n)
    lignes = [
        ligne(("offre", "notaires"), "Notaires", vente.notaire_vendeur and (vente.meme_notaire or vente.notaire_acheteur),
              notaires or "celui du vendeur, celui de l’acheteur"),
        ligne("controle", "Identité de l’acheteur vérifiée", controle_valide(vente), "pièce vue, registre des gels consulté"),
        ligne("dossier", "Dossier envoyé au notaire", vente.dossier_notaire_envoye_le,
              f"le {_jour(timezone.localdate(vente.dossier_notaire_envoye_le))}" if vente.dossier_notaire_envoye_le else
              "pièces de la maison et coordonnées des deux"),
        ligne(("date_compromis", "compromis", "signer", "signe"), "Compromis signé", vente.compromis_le,
              f"le {_jour(vente.compromis_le)}" if vente.compromis_le else
              (f"rendez-vous le {_moment(vente.compromis_prevu_le)}".replace(" h", "\u00a0h").replace("h ", "h\u00a0") if vente.compromis_prevu_le else "date à fixer avec les notaires")),
    ]
    if vente.etat != V.OFFRE_ACCEPTEE or vente.compromis_le:
        fin = vente.fin_retractation_acheteur
        lignes.append(ligne(("delai", "retractation"), "Délai de rétractation passé", vente.retractation_passee_le,
                            (f"jusqu’au {_jour(fin)} inclus" if fin else "")
                            + (", confirmé par le notaire" if vente.retractation_passee_le else "")))
        if pret:
            lignes.append(ligne("pret", "Prêt accordé", vente.pret_obtenu_le,
                                f"offre de prêt reçue le {_jour(vente.pret_obtenu_le)}" if vente.pret_obtenu_le else
                                (f"attendu au plus tard le {_jour(vente.pret_avant)}" if vente.pret_avant else "")))
        acte = _acte_a(vente)
        lignes.append(ligne(("date_acte", "acte_date", "acter", "acte"), "Acte signé", vente.acte_le,
                            f"le {_jour(vente.acte_le)}" if vente.acte_le else
                            (f"rendez-vous le {_moment(acte)}".replace(" h", "\u00a0h").replace("h ", "h\u00a0") if acte else
                             (f"prévu au plus tard le {_jour(vente.acte_prevu_le)}" if vente.acte_prevu_le else ""))))
    if echouee(vente):
        lignes = [l for l in lignes if l["fait"]]
        lignes.append(ligne("echec", vente.get_etat_display(), not etape(vente, maintenant), vente.motif_etat))
    return lignes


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
    if a_qui == "vendeur" and not pieces.vendeurs(maison):
        return None
    plusieurs_vendeurs = len(pieces.vendeurs(maison)) > 1

    def v(seul, plusieurs):
        return plusieurs if plusieurs_vendeurs else seul

    def a(seul, plusieurs):
        return _acheteurs(vente, seul, plusieurs)

    nom = offres.nom_de(offre)
    la_maison = offres._maison_pour_l_acheteur(maison)
    bonjour = offres._bonjour(offre) if a_qui == "acheteur" else pieces._salut(maison)
    signature = pieces._signature(agent)
    pret = a_un_pret(vente)
    connu = lu(vente, a_qui, sujet)

    def rendu(titre, objet, *paragraphes):
        texte = "\n\n".join([bonjour, *[p for p in paragraphes if p], signature]).replace(" ; ", "\u00a0; ")
        return a_qui, titre, objet, texte

    if sujet == "compromis":
        quand, lieu = _moment(vente.compromis_prevu_le), vente.compromis_lieu
        ou = f", {lieu}" if lieu else ""
        debut = (f"La signature du compromis pour {la_maison} est fixée au {quand}{ou}." if a_qui == "acheteur" else
                 f"La signature du compromis avec {nom} est fixée au {quand}{ou}.")
        if connu:  # un autre moment lui a déjà été dit
            avant = datetime.fromisoformat(connu.split("|")[0])
            debut = (f"La signature du compromis, que je vous avais annoncée pour le {_moment(avant)}, est déplacée : "
                     f"elle aura lieu le {quand}{ou}.")
        projet = ("Le notaire envoie en général le projet de compromis quelques jours avant : lisez-le, et appelez-moi "
                  "pour toute question. Je serai à la signature avec vous.")
        if a_qui == "acheteur":
            return rendu("À l’acheteur : la date du compromis", "Signature du compromis", debut,
                         f"Apportez {a('une pièce d’identité', 'chacun une pièce d’identité')}. Le notaire vous indiquera "
                         "le montant du dépôt et la façon de le verser : avant tout virement, appelez son étude au numéro "
                         "que vous connaissez, jamais à celui d’un courriel. " + projet,
                         "Après la signature, vous aurez dix jours pour vous rétracter, sans avoir à dire pourquoi.")
        manque = manques_au_notaire(maison)
        return rendu("Au vendeur : la date du compromis", "Signature du compromis", debut,
                     f"Apportez {v('une pièce d’identité', 'chacun une pièce d’identité')}. " + projet
                     + (" Il manque encore au dossier : " + pieces._liste([m[0].lower() + m[1:] for m in manque])
                        + " ; je reviens vers vous à ce sujet." if manque else ""),
                     f"Après la signature, {a('l’acheteur a', 'les acheteurs ont')} dix jours pour se rétracter : la vente "
                     "ne sera sûre qu’une fois ce délai passé" + (", et le prêt obtenu." if pret else "."))
    if sujet == "signe":
        fin, acte = vente.fin_retractation_acheteur, vente.acte_prevu_le
        if a_qui == "acheteur":
            delai = (f"Le compromis pour {la_maison} est signé depuis le {_jour(vente.compromis_le)}. Il vous a été remis "
                     f"le {_jour(vente.compromis_notifie_le)} : vous pouvez vous rétracter jusqu’au {_jour(fin)} inclus, sans "
                     "avoir à donner de raison. Le compromis dit comment le faire, en général par lettre recommandée avec "
                     "avis de réception ; c’est la date d’envoi qui compte.")
            suite = ""
            if pret:
                suite = ("Pour votre prêt, déposez vos demandes sans attendre : le compromis vous demande d’avoir une offre "
                         f"de prêt au plus tard le {_jour(vente.pret_avant)}. Envoyez-m’en une copie dès que vous l’avez. Si "
                         "une banque refuse, prévenez-moi tout de suite par écrit, avec sa lettre. Je fais le point avec vous "
                         "dix jours avant cette date.")
            return rendu("À l’acheteur : après le compromis", "Compromis signé : la suite", delai, suite,
                         f"La signature de l’acte est prévue au plus tard le {_jour(acte)} ; je vous écris dès que la date "
                         "exacte est fixée avec les notaires.")
        return rendu("Au vendeur : après le compromis", "Compromis signé : la suite",
                     f"Le compromis avec {nom} est signé depuis le {_jour(vente.compromis_le)}. "
                     f"{a('L’acheteur peut', 'Les acheteurs peuvent')} se rétracter jusqu’au {_jour(fin)} inclus : je vous "
                     "écris dès que le notaire me confirme que ce délai est passé."
                     + (f" {a('Son', 'Leur')} prêt doit être accordé au plus tard le {_jour(vente.pret_avant)} : je suis le "
                        "dossier et je vous tiens au courant." if pret else ""),
                     f"L’acte est prévu au plus tard le {_jour(acte)}. D’ici là, la maison reste la vôtre : gardez-la assurée "
                     "et entretenue, et ne résiliez aucun contrat avant la signature de l’acte.")
    if sujet == "retractation":
        reste = (f"Il reste une condition : {a('son', 'leur')} prêt, attendu au plus tard le {_jour(vente.pret_avant)}. "
                 "Je vous écris dès qu’il est accordé." if pret and not vente.pret_obtenu_le else
                 "Prochaine étape : la date de l’acte, que je fixe avec les notaires. Je vous l’écris dès qu’elle est arrêtée.")
        return rendu("Au vendeur : délai de rétractation passé", "Le délai de rétractation est passé",
                     f"Le délai de rétractation de {nom} a pris fin le {_jour(vente.fin_retractation_acheteur)} au soir, et le "
                     f"notaire me confirme qu’il n’a reçu aucune rétractation. {reste}")
    if sujet == "pret":
        return rendu("Au vendeur : le prêt est accordé", "Le prêt de l’acheteur est accordé",
                     f"{nom} {a('a', 'ont')} reçu {a('son', 'leur')} offre de prêt le {_jour(vente.pret_obtenu_le)} : la "
                     "condition du prêt est remplie. Prochaine étape : la date de l’acte, que je fixe avec les notaires. "
                     "Je vous l’écris dès qu’elle est arrêtée.")
    if sujet == "acte_date":
        quand = _moment(_acte_a(vente))
        ou = f", {vente.acte_lieu}" if vente.acte_lieu else ""
        debut = (f"L’acte de vente de {la_maison} sera signé le {quand}{ou}." if a_qui == "acheteur" else
                 f"L’acte de vente de votre maison sera signé le {quand}{ou}.")
        if connu and connu.split("|")[1] not in ("None", ""):
            jour_dit, heure_dit = connu.split("|")[0], connu.split("|")[1]
            avant = timezone.make_aware(datetime.combine(datetime.fromisoformat(jour_dit).date(),
                                                         time.fromisoformat(heure_dit)))
            debut = (f"La signature de l’acte, que je vous avais annoncée pour le {_moment(avant)}, est déplacée : elle aura "
                     f"lieu le {quand}{ou}.")
        if a_qui == "acheteur":
            return rendu("À l’acheteur : la date de l’acte", "Signature de l’acte", debut,
                         "D’ici là :\n• le notaire vous dira la somme à lui verser et pour quand ; avant tout virement, "
                         "appelez son étude au numéro que vous connaissez ;\n• assurez la maison à compter de ce jour ;\n"
                         f"• apportez {a('une pièce d’identité', 'chacun une pièce d’identité')}.",
                         "Vous pouvez revoir la maison juste avant de signer : dites-moi si vous préférez la veille ou le "
                         "matin même, je l’organise avec " + v("le vendeur", "les vendeurs") + ".")
        return rendu("Au vendeur : la date de l’acte", "Signature de l’acte", debut,
                     "Pour ce jour-là :\n• la maison vide et propre, sauf ce que le compromis prévoit de laisser ;\n"
                     "• les compteurs relevés (eau, électricité, gaz) ;\n• toutes les clés, télécommandes et notices ;\n"
                     f"• {v('une pièce d’identité', 'chacun une pièce d’identité')}.",
                     f"Ne résiliez l’assurance et les abonnements qu’après la signature. {a('L’acheteur voudra', 'Les acheteurs voudront')} "
                     "sans doute revoir la maison juste avant : je vous propose un moment dès que je connais leur choix.")
    if sujet == "acte":
        if a_qui == "vendeur":
            return rendu("Au vendeur : la vente est faite", "Votre maison est vendue",
                         f"L’acte est signé depuis le {_jour(vente.acte_le)} : votre maison est vendue. Merci de votre "
                         "confiance pendant ces semaines.",
                         "Le notaire vous verse le prix et vous remet une attestation de vente. Vous pouvez maintenant "
                         "résilier l’assurance et les abonnements de la maison, à la date de l’acte.",
                         "Je reste joignable si une question se pose après la vente.")
        return rendu("À l’acheteur : la vente est faite", "Bienvenue chez vous",
                     f"L’acte est signé depuis le {_jour(vente.acte_le)} : vous êtes chez vous. Merci de votre confiance.",
                     "Le notaire vous enverra votre titre de propriété dans quelques mois ; d’ici là, l’attestation qu’il "
                     "vous a remise en tient lieu.",
                     "Si une question se pose sur la maison, écrivez-moi : je fais le lien avec " + v("le vendeur", "les vendeurs") + ".")
    if sujet == "echec":
        en_vente = mandats_en_cours(vente)
        suite_vendeur = ("Votre maison est de nouveau à vendre : je reprends les visites et je rappelle les personnes qui "
                         "s’y étaient intéressées. Je vous appelle aujourd’hui pour en parler." if en_vente else
                         "Je vous appelle aujourd’hui pour en parler.")
        suite_acheteur = ("Si vous cherchez toujours, dites-le-moi d’un mot : je reprends votre recherche. Je vous appelle "
                          "aujourd’hui pour en parler.")
        # Le rendez-vous de signature que la personne a lu est annulé : c'est écrit, avec sa date.
        su = lu(vente, a_qui, "acte_date" if vente.etat != V.OFFRE_ABANDONNEE else "compromis")
        annule = ""
        if su:
            try:
                if vente.etat == V.OFFRE_ABANDONNEE:
                    quand = _jour(timezone.localdate(datetime.fromisoformat(su.split("|")[0])))
                else:
                    quand = _jour(datetime.strptime(su.split("|")[0], "%Y-%m-%d").date())
                annule = f" Le rendez-vous de signature du {quand} chez le notaire est annulé."
            except ValueError:
                annule = " Le rendez-vous de signature chez le notaire est annulé."
        rendu_ = rendu

        def rendu(titre, objet, debut, *suite):  # noqa: F811
            return rendu_(titre, objet, debut + annule, *suite)

        if vente.etat == V.RETRACTATION:
            if a_qui == "vendeur":
                return rendu("Au vendeur : l’acheteur se rétracte", "L’acheteur s’est rétracté",
                             f"{nom} {a('s’est rétracté', 'se sont rétractés')} par écrit, dans le délai de dix jours que la "
                             f"loi {a('lui', 'leur')} donne : la vente n’aura pas lieu, et la loi ne {a('lui', 'leur')} "
                             f"demande aucune raison. {a('Son', 'Leur')} dépôt {a('lui', 'leur')} est rendu.", suite_vendeur)
            return rendu("À l’acheteur : rétractation notée", "Votre rétractation",
                         f"Je note votre rétractation pour {la_maison} : la vente n’aura pas lieu et vous n’avez rien à "
                         "justifier. Le notaire vous rend votre dépôt ; la loi lui donne vingt et un jours pour le faire.",
                         suite_acheteur)
        if vente.etat == V.PRET_REFUSE:
            if a_qui == "vendeur":
                return rendu("Au vendeur : le prêt est refusé", "Le prêt de l’acheteur est refusé",
                             f"La banque a refusé le prêt de {nom}. La condition prévue au compromis n’est pas remplie : la "
                             "vente ne peut pas se faire, et le notaire en prend acte.", suite_vendeur)
            return rendu("À l’acheteur : prêt refusé", "Le refus de votre prêt",
                         f"J’ai bien reçu le refus de votre banque pour {la_maison}. La condition prévue au compromis n’est "
                         "pas remplie : la vente ne se fait pas. Gardez la lettre de refus : le notaire vous la demandera "
                         "pour vous rendre votre dépôt.", suite_acheteur)
        if vente.etat == V.PREEMPTION:
            if a_qui == "vendeur":
                return rendu("Au vendeur : la maison est préemptée", "Préemption de votre maison",
                             f"Le notaire m’informe que votre maison est préemptée : la collectivité qui en a le droit "
                             f"l’achète à la place de {nom}. Le notaire vous explique la suite et le prix.",
                             "Je vous appelle aujourd’hui pour en parler.")
            return rendu("À l’acheteur : la maison est préemptée", "Préemption de la maison",
                         f"Le notaire m’informe que {la_maison} est préemptée : la collectivité qui en a le droit l’achète à "
                         "votre place. Le compromis prend fin sans frais pour vous, et le notaire vous rend votre dépôt.",
                         suite_acheteur)
        par_l_acheteur = vente.motif_etat.startswith("Acheteur")
        if a_qui == "vendeur":
            debut = (f"{nom} {a('m’a écrit qu’il renonce', 'm’ont écrit qu’ils renoncent')} à acheter votre maison. Le "
                     "compromis n’était pas signé : la vente ne se fera pas." if par_l_acheteur else
                     f"Je note votre écrit : vous renoncez à vendre à {nom}. Le compromis n’était pas signé ; je "
                     f"{a('le', 'les')} préviens aujourd’hui.")
            return rendu("Au vendeur : la vente ne se fera pas", "La vente ne se fera pas", debut,
                         suite_vendeur if par_l_acheteur else "Je vous appelle aujourd’hui pour voir la suite avec vous.")
        debut = (f"Je note votre écrit : vous renoncez à acheter {la_maison}. Le compromis n’était pas signé ; je préviens "
                 f"{v('le vendeur', 'les vendeurs')} aujourd’hui." if par_l_acheteur else
                 f"{v('Le vendeur', 'Les vendeurs')} de {la_maison} {v('m’a écrit qu’il renonce', 'm’ont écrit qu’ils renoncent')} "
                 "à la vente. Le compromis n’était pas signé : la vente ne se fera pas.")
        return rendu("À l’acheteur : la vente ne se fera pas", "La vente ne se fera pas", debut, suite_acheteur)
    return None


def mandats_en_cours(vente):
    return offres.mandat_de(vente.mandat.maison) is not None


empreinte = offres.empreinte


# Les tâches

def _matin(jour):
    while jour.weekday() == 6 or horaires.est_ferie(jour):
        jour += timedelta(days=1)
    return timezone.make_aware(datetime.combine(jour, time(10, 0)))


def _tache(vente, auteur, maintenant):
    """Ferme la tâche du geste fait, et pose celle du geste suivant, à son heure."""
    Tache.objects.filter(vente=vente, faite_le__isnull=True, genre="").update(faite_le=maintenant)
    geste = etape(vente, maintenant)
    if not geste or geste == "offre":
        return
    sujet = geste.split(":")[0]
    nom, vite = offres.nom_de(vente.offre), maintenant + timedelta(hours=2)
    a_qui = "au vendeur" if geste.endswith(":vendeur") else f"à {nom}"
    titres = {
        "notaires": ("Vente : noter les notaires", vite),
        "controle": (f"Vente : vérifier l’identité de {nom}", vite),
        "dossier": ("Vente : envoyer le dossier au notaire", vite),
        "date_compromis": ("Vente : fixer la date du compromis", maintenant + timedelta(days=2)),
        "compromis": (f"Vente : dire la date du compromis {a_qui}", vite),
        "signer": ("Vente : noter le compromis signé", (vente.compromis_prevu_le or maintenant) + timedelta(hours=3)),
        "signe": (f"Vente : confirmer le compromis {a_qui}", vite),
        "delai": ("Vente : faire confirmer par le notaire la fin du délai de rétractation",
                  _matin(vente.fin_retractation_acheteur + timedelta(days=1)) if vente.fin_retractation_acheteur else vite),
        "retractation": ("Vente : faire confirmer par le notaire la fin du délai de rétractation", vite),
        "pret": (f"Vente : point sur le prêt de {nom}",
                 max(_matin(vente.pret_avant - timedelta(days=10)), vite) if vente.pret_avant else vite),
        "date_acte": ("Vente : fixer la date de l’acte", maintenant + timedelta(days=2)),
        "acte_date": (f"Vente : dire la date de l’acte {a_qui}", vite),
        "acter": ("Vente : noter l’acte signé", (_acte_a(vente) or maintenant) + timedelta(hours=3)),
        "acte": (f"Vente faite : l’écrire {a_qui}", vite),
        "echec": (f"Vente non aboutie : l’écrire {a_qui}"
                  + (", et prévenir le notaire" if vente.dossier_notaire_envoye_le and vente.etat != V.PREEMPTION else ""), vite),
    }
    if geste in ("retractation:vendeur", "pret:vendeur"):
        titres[sujet] = ({"retractation": "Vente : écrire au vendeur que le délai est passé",
                          "pret": "Vente : écrire au vendeur que le prêt est accordé"}[sujet], vite)
    titre, quand = titres[sujet]
    Tache.objects.create(titre=titre[:200], pour_le=quand, maison=vente.mandat.maison, vente=vente,
                         responsable=vente.responsable or auteur)


def demarrer(offre, auteur, maintenant):
    """L'accord sur le prix est dit aux deux : la première tâche de la vente se pose, une seule fois."""
    vente = Vente.objects.filter(offre=offre).first()
    if vente and not vente.close_le and not Tache.objects.filter(vente=vente, faite_le__isnull=True, genre="").exists():
        _tache(vente, auteur, maintenant)


def _appel(vente, auteur, personne, maintenant, pourquoi):
    """« Je vous appelle aujourd'hui » : la tâche qui le porte."""
    if personne is None:
        return
    soir = timezone.localtime(maintenant).replace(hour=23, minute=59, second=0, microsecond=0)
    Tache.objects.create(titre=f"Appeler {personne} : {pourquoi}"[:200], genre="appel",
                         pour_le=min(maintenant + timedelta(hours=2), soir), vente=vente, maison=vente.mandat.maison,
                         personne=personne, responsable=vente.responsable or auteur)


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


# Les gestes

def _futur(quand, maintenant, quoi):
    if quand is None:
        raise ValidationError(f"Indiquez le jour et l’heure {quoi}.")
    if quand < maintenant - timedelta(hours=1):
        raise ValidationError("Ce moment est passé : notez un rendez-vous à venir.")
    if quand > maintenant + timedelta(days=365):
        raise ValidationError("Cette date est trop lointaine : vérifiez l’année.")
    return quand


@transaction.atomic
def noter(vente, auteur, quoi, maintenant=None, vu=None, **dit):
    """Un geste de l'agent sur la vente. « vu » est l'empreinte du texte affiché : on ne garde que ce qui est parti."""
    maintenant = maintenant or timezone.now()
    vente = Vente.objects.select_for_update().select_related("offre", "mandat").get(pk=vente.pk)
    geste, jour = etape(vente, maintenant), timezone.localdate(maintenant)
    maison, acheteur = vente.mandat.maison, vente.offre.acheteur
    vendeurs = pieces.vendeurs(maison)
    if vente.close_le:
        raise ValidationError("Cette vente est terminée : plus rien ne se note ici.")

    if quoi == "dire":
        if ":" not in geste:
            return vente  # second appui : le message est déjà noté
        sujet, a_qui = geste.split(":")
        prevu = message(vente, geste, auteur, maintenant)
        if prevu is not None:
            if vu is not None and vu != empreinte(prevu[3]):
                raise ValidationError("Le texte a changé depuis l’affichage : relisez le message ci-dessous, renvoyez-le, "
                                      "puis notez l’envoi.")
            courriers.garder([acheteur] if a_qui == "acheteur" else vendeurs, maison, auteur,
                             prevu[1].split(" : ", 1)[-1].capitalize(), prevu[3], maintenant)
            if "Je vous appelle aujourd’hui" in prevu[3]:
                _appel(vente, auteur, acheteur if a_qui == "acheteur" else (vendeurs[0] if vendeurs else None), maintenant,
                       "la vente n’aboutit pas")
        vente.dits = dict(vente.dits or {}, **{f"{a_qui}:{sujet}": valeur(vente, sujet)})
    elif echouee(vente) or vente.etat == V.ACTE:
        raise ValidationError("Cette vente ne change plus : il reste seulement à l’écrire aux deux.")
    elif quoi == "notaires":
        du_vendeur, de_l_acheteur = (dit.get("vendeur") or "").strip()[:120], (dit.get("acheteur") or "").strip()[:120]
        meme = bool(dit.get("meme"))
        if not du_vendeur:
            raise ValidationError("Notez le notaire du vendeur : son nom et sa ville.")
        if not meme and not de_l_acheteur:
            raise ValidationError("Notez le notaire de l’acheteur, ou cochez qu’il prend celui du vendeur.")
        vente.notaire_vendeur, vente.meme_notaire = du_vendeur, meme
        vente.notaire_acheteur = "" if meme else de_l_acheteur
    elif quoi == "controle":
        _controler(vente, auteur, maintenant, **dit)
    elif quoi == "dossier":
        if geste != "dossier":
            return vente
        verrous.verifier_envoi_au_notaire(vente)
        vente.dossier_notaire_envoye_le = maintenant
    elif quoi == "date_compromis":
        if vente.etat != V.OFFRE_ACCEPTEE:
            raise ValidationError("Le compromis est déjà signé.")
        if geste in ("offre", "notaires", "controle", "dossier"):
            raise ValidationError("Chaque chose en son temps : terminez d’abord l’étape en cours.")
        vente.compromis_prevu_le = _futur(dit.get("quand"), maintenant, "de la signature")
        vente.compromis_lieu = (dit.get("lieu") or "").strip()[:200]
        if not vente.compromis_lieu:
            raise ValidationError("Indiquez où l’on signe : l’étude du notaire, et sa ville.")
        _rendez_vous(vente, auteur, "Signature du compromis", vente.compromis_prevu_le, vente.compromis_lieu, maintenant)
    elif quoi == "signer":
        if geste != "signer":
            raise ValidationError("Dites d’abord la date du compromis aux deux : le message est prêt ci-dessous.")
        signe_le, notifie_le = dit.get("signe_le"), dit.get("notifie_le")
        pret_avant, acte_avant = dit.get("pret_avant"), dit.get("acte_avant")
        if signe_le is None or signe_le > jour or signe_le < jour - timedelta(days=60):
            raise ValidationError("Notez le jour où le compromis a été signé : aujourd’hui ou avant.")
        if notifie_le is None or notifie_le < signe_le or notifie_le > jour:
            raise ValidationError("Notez le jour où le compromis signé a été remis à l’acheteur (ou la lettre présentée) : "
                                  "c’est de là que partent ses dix jours.")
        fin = fin_retractation(notifie_le)
        if a_un_pret(vente) and (pret_avant is None or pret_avant <= signe_le):
            raise ValidationError("Notez la date limite du prêt écrite dans le compromis.")
        if acte_avant is None or acte_avant <= fin or (a_un_pret(vente) and acte_avant < pret_avant):
            raise ValidationError("Notez la date prévue pour l’acte : après le délai de rétractation, et après le prêt.")
        if acte_avant > signe_le + timedelta(days=540):
            raise ValidationError("Cette date d’acte est trop lointaine : vérifiez l’année.")
        vente.compromis_le, vente.compromis_notifie_le, vente.fin_retractation_acheteur = signe_le, notifie_le, fin
        vente.pret_avant = pret_avant if a_un_pret(vente) else None
        vente.acte_prevu_le = acte_avant
        vente.save()
        etats.changer_etat(vente, V.COMPROMIS, auteur)
        _fin_des_rendez_vous(vente, maintenant, "Signature du compromis")
        Recherche.objects.filter(personne=acheteur).exclude(etat__in=("a_achete", "desinscrit")).update(etat="compromis")
    elif quoi == "retractation":
        if geste != "retractation":
            raise ValidationError("Le délai de rétractation n’est pas encore passé." if geste == "delai" else
                                  "Ce n’est pas l’étape en cours.")
        vente.retractation_passee_le = maintenant
    elif quoi == "pret":
        if vente.etat != V.COMPROMIS or not a_un_pret(vente) or vente.pret_obtenu_le:
            raise ValidationError("Cette vente n’attend pas de prêt.")
        obtenu = dit.get("obtenu_le")
        offres._ecrit(dit.get("comment", ""))
        if obtenu is None or obtenu > jour or obtenu < vente.compromis_le:
            raise ValidationError("Notez la date de l’offre de prêt : entre le compromis et aujourd’hui.")
        vente.pret_obtenu_le = obtenu
    elif quoi == "date_acte":
        if vente.etat != V.COMPROMIS or geste in ("signe:acheteur", "signe:vendeur", "delai", "retractation",
                                                  "retractation:vendeur", "pret", "pret:vendeur"):
            raise ValidationError("La date de l’acte se fixe une fois le délai de rétractation passé et le prêt accordé.")
        quand = _futur(dit.get("quand"), maintenant, "de l’acte")
        lieu = (dit.get("lieu") or "").strip()[:200]
        if not lieu:
            raise ValidationError("Indiquez où l’on signe : l’étude du notaire, et sa ville.")
        local = timezone.localtime(quand)
        vente.acte_prevu_le, vente.acte_heure, vente.acte_lieu = local.date(), local.time().replace(second=0, microsecond=0), lieu
        _rendez_vous(vente, auteur, "Signature de l’acte", quand, lieu, maintenant)
    elif quoi == "acter":
        if geste != "acter":
            raise ValidationError("Ce n’est pas encore l’étape de l’acte.")
        acte_le = dit.get("acte_le")
        if acte_le is None or acte_le > jour or acte_le < vente.fin_retractation_acheteur:
            raise ValidationError("Notez le jour où l’acte a été signé : aujourd’hui ou avant.")
        vente.acte_le = acte_le
        vente.save()
        etats.changer_etat(vente, V.ACTE, auteur)
        if vente.mandat.etat == vente.mandat.Etat.SIGNE:
            etats.changer_etat(vente.mandat, vente.mandat.Etat.VENDU, auteur)
        _fin_des_rendez_vous(vente, maintenant)
        Recherche.objects.filter(personne=acheteur).exclude(etat="desinscrit").update(etat="a_achete")
    elif quoi == "echouer":
        _echouer(vente, auteur, maintenant, **dit)
    else:
        raise ValidationError("Ce geste n’existe pas.")
    if (echouee(vente) or vente.etat == V.ACTE) and not etape(vente, maintenant):
        vente.close_le = maintenant
    vente.save()
    _tache(vente, auteur, maintenant)
    return vente


def _controler(vente, auteur, maintenant, piece="", ne_le=None, ne_a="", reponses=None, risque="", gel=False,
               decision="", accepte=True, **_):
    """Le contrôle contre le blanchiment de l'acheteur, avant tout envoi au notaire. La décision est celle de l'agent."""
    acheteur, reponses = vente.offre.acheteur, {cle: bool(valeur_) for cle, valeur_ in (reponses or {}).items()}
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
        ancien = controle_de(vente)
        delicat = ("Risque élevé" if risque == "eleve" else "Personne exposée" if reponses.get("expose")
                   else "Un refus a été noté" if ancien and ancien.refuse else "")
        if delicat and not decision.strip():
            raise ValidationError(f"{delicat} : écrivez votre décision et ce qui la motive.")
        if delicat and auteur.role != auteur.Role.TITULAIRE:
            raise ValidationError(f"{delicat} : seul le titulaire de la carte peut accepter ce dossier. "
                                  "Appelez-le avant d’aller plus loin.")
        acheteur.ne_le, acheteur.ne_a = ne_le, ne_a.strip()[:80]
        acheteur.save(update_fields=["ne_le", "ne_a"])
    Controle.objects.create(
        personne=acheteur, maison=vente.mandat.maison, piece_type=piece if piece in mandats.PIECES else "",
        niveau_risque=risque if accepte else "", questions=reponses, refuse=not accepte, decision=decision.strip()[:200],
        gel_avoirs_verifie_le=timezone.localdate(maintenant) if accepte else None,
        valide_par=auteur if accepte else None, valide_le=maintenant if accepte else None)
    Journal.objects.create(auteur=auteur, action="contrôle de l'acheteur", objet=f"Vente {vente.pk}",
                           detail="validé" if accepte else f"refusé : {decision.strip()[:150]}")


def _echouer(vente, auteur, maintenant, pourquoi="", par="", comment="", tous=False, **_):
    """La vente n'aboutit pas : un écrit, un motif, et la maison se remet en vente."""
    permis = {V.OFFRE_ACCEPTEE: ("offre_abandonnee",), V.COMPROMIS: ("retractation", "pret_refuse", "preemption")}
    if pourquoi not in permis.get(vente.etat, ()):
        raise ValidationError("Indiquez pourquoi la vente n’aboutit pas.")
    offres._ecrit(comment)
    jour = timezone.localdate(maintenant)
    if pourquoi == "offre_abandonnee":
        if par not in ("acheteur", "vendeur"):
            raise ValidationError("Indiquez qui renonce : l’acheteur ou le vendeur.")
        plusieurs = offres.a_plusieurs(vente.offre) if par == "acheteur" else offres.signataires(vente.mandat.maison) > 1
        motif = ("Acheteur" if par == "acheteur" else "Vendeur") + f" : renonce avant le compromis, {comment}"
    else:
        plusieurs = False
        motif = {"retractation": f"Rétractation reçue {comment}", "pret_refuse": f"Refus de prêt reçu {comment}",
                 "preemption": f"Préemption annoncée par le notaire, {comment}"}[pourquoi]
    if pourquoi == "retractation" and (vente.retractation_passee_le or (
            vente.fin_retractation_acheteur and jour > vente.fin_retractation_acheteur + timedelta(days=7))):
        raise ValidationError("Le délai de rétractation est passé : une rétractation tardive se traite avec le notaire, "
                              "pas ici.")
    if pourquoi == "pret_refuse" and (not a_un_pret(vente) or vente.pret_obtenu_le):
        raise ValidationError("Cette vente n’attend pas de prêt.")
    if plusieurs and not tous:
        raise ValidationError("Ils sont plusieurs : il faut l’écrit de chacun.")
    vente.save()
    etats.changer_etat(vente, pourquoi, auteur, motif)
    _fin_des_rendez_vous(vente, maintenant, annule=True)
    Tache.objects.filter(vente=vente, faite_le__isnull=True).update(faite_le=maintenant)
    Tache.objects.filter(offre=vente.offre, faite_le__isnull=True).update(faite_le=maintenant)
    offres.vente_non_aboutie(vente, maintenant)
    Recherche.objects.filter(personne=vente.offre.acheteur, etat__in=("offre", "compromis")).update(etat="en_visites")
    if mandats_en_cours(vente):  # ceux qui avaient fait une offre apprennent que la maison est de nouveau à vendre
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
