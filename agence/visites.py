"""Acheteurs et visites : qui prévenir pour une maison, programmer une visite, et ce qui se dit à chacun.

Règles tenues ici :
- une maison ne se visite que si son mandat est signé et son annonce diffusée (avant-première ou en ligne) ;
- pas deux visites qui se chevauchent, ni dans la même maison, ni pour le même agent ;
- le financement se déclare à la première visite ; avant une seconde, le justificatif a été vu ;
- le vendeur et le visiteur sont prévenus par écrit, et l'agent note ce qui est parti : rien n'est supposé ;
- le vendeur ne lit jamais le nom du visiteur, le visiteur ne lit jamais celui du vendeur ;
- une maison ne se propose par message qu'à un acheteur qui a dit oui aux messages ; sinon, on l'appelle.
"""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import annonces, pieces
from .models import Accord, Annonce, Echange, Journal, Maison, Rapprochement, Recherche, Reglage, Visite
from .templatetags.affichage import heure as _heure

DUREE = timedelta(hours=1)  # une visite et le trajet : rien d'autre dans l'heure
ALERTES = "alertes"
TEXTE_ACCEPTE = ("J’accepte de recevoir par SMS et par courriel les maisons de l’agence qui correspondent à ma "
                 "recherche. Je peux arrêter à tout moment en répondant STOP.")
MOTIFS_ECART = ["Déjà vue ailleurs", "Trop chère", "Pas le bon secteur", "Trop de travaux", "A trouvé ailleurs"]
SUITES = {"seconde_visite": "Seconde visite", "relance": "À rappeler", "offre": "Veut faire une offre",
          "sans_suite": "Pas de suite"}


# Ce qui se visite, et qui visite

def annonce_visitable(maison):
    """L'annonce diffusée de la maison, ou la raison pour laquelle elle ne se visite pas encore."""
    mandat = annonces.mandat_de(maison)
    if mandat is None:
        return None, "Cette maison ne se visite pas : son mandat n’est pas signé, ou n’est plus en cours."
    annonce = Annonce.objects.filter(mandat=mandat).first()
    if annonce is None or annonce.etat == Annonce.Etat.PREPARATION:
        return None, "Cette maison ne se visite pas encore : son annonce n’est pas partie, le vendeur ne l’a pas validée."
    if annonce.etat == Annonce.Etat.SUSPENDUE:
        return None, "L’annonce est suspendue : pas de nouvelle visite tant qu’elle n’est pas remise en ligne."
    if not annonces.diffusee(annonce):
        return None, "L’annonce est retirée : cette maison ne se visite plus."
    return annonce, ""


def maisons_visitables(utilisateur):
    from .parcours import a_lui
    return [m for m in a_lui(Maison.objects.all(), utilisateur).order_by("commune", "adresse")
            if annonce_visitable(m)[0]]


def financement_de(personne):
    return personne.financements.order_by("-pk").first()


def _tenues(personne, maison):
    return Visite.objects.filter(maison=maison, visiteurs=personne, annulee_le__isnull=True)


def rang(visite):
    """1 pour une première visite de cette maison par cette personne, 2 pour la suivante…"""
    premier = visite.visiteurs.order_by("pk").first()
    if premier is None:
        return 1
    return _tenues(premier, visite.maison).filter(creneau__lt=visite.creneau).count() + 1


def _autour(quand):
    return (quand - DUREE + timedelta(minutes=1), quand + DUREE - timedelta(minutes=1))


def refus_de_programmer(maison, personne, quand, auteur, sauf=None, maintenant=None):
    """Tout ce qui empêche cette visite, dit simplement. Liste vide : elle peut se programmer.

    Avec « sauf » (une visite qu'on déplace) : la maison et le financement ne sont pas rejugés, seul le moment l'est.
    """
    maintenant = maintenant or timezone.now()
    refus = []
    _, raison = annonce_visitable(maison)
    if raison and sauf is None:
        refus.append(raison)
    if personne.pk and maison.proprietaires.filter(personne=personne).exists():
        refus.append(f"{personne} est propriétaire de cette maison.")
    if sauf is None and not (personne.telephone or personne.courriel):
        refus.append(f"Notez d’abord un téléphone ou un courriel pour {personne} : sans cela, impossible de lui confirmer.")
    if quand is None:
        refus.append("Indiquez le jour et l’heure.")
        return refus
    local = timezone.localtime(quand)
    if quand <= maintenant:
        refus.append("Ce moment est déjà passé.")
    elif not 8 <= local.hour < 21:
        refus.append("Une visite se tient entre 8 h et 21 h.")
    autres = Visite.objects.filter(annulee_le__isnull=True, creneau__range=_autour(quand))
    if sauf is not None:
        autres = autres.exclude(pk=sauf.pk)
    dans_la_maison = autres.filter(maison=maison).first()
    if dans_la_maison:
        refus.append(f"Une autre visite de cette maison est déjà prévue à {_heure(dans_la_maison.creneau)} : "
                     "laissez une heure entre deux visites.")
    else:
        ailleurs = autres.filter(responsable=maison.responsable or auteur).select_related("maison").first()
        if ailleurs:
            refus.append(f"Vous avez déjà une visite à {_heure(ailleurs.creneau)} à {ailleurs.maison.commune} : "
                         "laissez une heure entre deux visites.")
    deja = _tenues(personne, maison) if personne.pk else Visite.objects.none()
    if sauf is not None:
        deja = deja.exclude(pk=sauf.pk)
    if deja.filter(creneau__gte=maintenant).exists():
        refus.append(f"{personne} a déjà une visite prévue dans cette maison : déplacez-la plutôt.")
    elif deja.exists() and sauf is None:
        financement = financement_de(personne)
        if not (financement and financement.verifie_le):
            refus.append(f"Avant une seconde visite, le justificatif de financement doit avoir été vu : "
                         f"notez-le sur la fiche de {personne}.")
    return refus


@transaction.atomic
def programmer(maison, personne, quand, auteur, demande=None, maintenant=None):
    """Crée la visite. Refuse avec une phrase claire si une règle n'est pas tenue."""
    maintenant = maintenant or timezone.now()
    Maison.objects.select_for_update().get(pk=maison.pk)  # deux appuis en même temps ne créent pas deux visites
    refus = refus_de_programmer(maison, personne, quand, auteur, maintenant=maintenant)
    if refus:
        raise ValidationError(refus)
    visite = Visite.objects.create(maison=maison, creneau=quand, responsable=maison.responsable or auteur)
    visite.visiteurs.set([personne])
    # La demande de visite a sa réponse : son rappel se ferme avec elle.
    demandes = [demande] if demande else list(
        personne.demandes.filter(objet="visite", maison=maison, traitee_le__isnull=True))
    for d in demandes:
        d.traitee_le = maintenant
        d.save(update_fields=["traitee_le"])
        d.taches.filter(faite_le__isnull=True).update(faite_le=maintenant)
    recherche = personne.recherches.order_by("-pk").first()
    if recherche and recherche.etat in (Recherche.Etat.NOUVEAU, Recherche.Etat.DECLARE, Recherche.Etat.VERIFIE):
        recherche.etat = Recherche.Etat.EN_VISITES
        recherche.save(update_fields=["etat"])
    if recherche:
        Rapprochement.objects.update_or_create(recherche=recherche, maison=maison,
                                               defaults={"etat": "vue", "motif": ""})
    Journal.objects.create(auteur=auteur, par_ia=False, action="visite programmée", objet=f"Visite {visite.pk}",
                           detail=str(maison))
    return visite


# Les messages. Le vendeur ne lit pas le nom du visiteur ; le visiteur ne lit pas celui du vendeur.

def _salut(personne):
    if personne.civilite in ("Monsieur", "Madame") and personne.nom:
        return f"Bonjour {personne.civilite} {personne.nom},"
    return f"Bonjour {personne.prenom}," if personne.prenom else "Bonjour,"


def _moment(quand, maintenant=None):
    """« demain mardi 22 décembre à 14 h 30 » : le jour toujours écrit en entier, pour qu'on ne se trompe pas."""
    maintenant = maintenant or timezone.now()
    jour, aujourd_hui = timezone.localdate(quand), timezone.localdate(maintenant)
    debut = {0: "aujourd’hui ", 1: "demain "}.get((jour - aujourd_hui).days, "")
    return f"{debut}{pieces._jour_long(jour)} à {_heure(quand)}".replace("\u00a0", " ")


def _agence():
    nom = Reglage.valeur_de("agence_nom", "")
    return f"l’agence {nom}" if nom else "l’agence"


def _de(nom):
    """« d’Éguilles », « de Ventabren », « du Tholonet », « des Milles »."""
    if nom[:3].lower() == "le ":
        return "du " + nom[3:]
    if nom[:4].lower() == "les ":
        return "des " + nom[4:]
    return ("d’" if annonces._sans_accent(nom[:1]).lower() in "aeiouyh" else "de ") + nom


def _reference(maison):
    annonce = Annonce.objects.filter(mandat__maison=maison).order_by("-pk").first()
    return annonces.reference(annonce) if annonce else ""


def _visiteur(visite):
    return visite.visiteurs.order_by("pk").first()


def message_au_visiteur(visite, agent=None, maintenant=None):
    """La confirmation : le jour, l'heure, l'adresse. Ou le report, ou l'annulation, selon où en est la visite."""
    visiteur, maison = _visiteur(visite), visite.maison
    if visiteur is None:
        return ""
    quoi = f"la maison {_de(maison.commune)}" + (f" (référence {_reference(maison)})" if _reference(maison) else "")
    if visite.annulee_le:
        if visite.annulee_par == "visiteur":
            return ""
        corps = (f"Toutes mes excuses : la visite de {quoi} prévue {_moment(visite.creneau, maintenant)} "
                 "ne peut pas avoir lieu. "
                 "Je vous rappelle très vite pour vous proposer un autre moment.")
    else:
        adresse = f"{maison.adresse}, {maison.code_postal} {maison.commune}".replace(" ,", ",")
        if visite.deplacee_du:
            debut = (f"La visite de {quoi} prévue {_moment(visite.deplacee_du, maintenant)} est déplacée : "
                     f"elle aura lieu {_moment(visite.creneau, maintenant)}.")
        elif rang(visite) > 1:
            debut = f"Je vous confirme votre nouvelle visite de {quoi}, {_moment(visite.creneau, maintenant)}."
        else:
            debut = f"Je vous confirme la visite de {quoi}, {_moment(visite.creneau, maintenant)}."
        corps = (f"{debut}\n\nRendez-vous sur place : {adresse}. Je vous y attends ; comptez environ trois quarts d’heure.")
        if rang(visite) == 1 and not financement_de(visiteur):
            corps += ("\n\nPour vous répondre utilement sur place, dites-moi simplement comment vous envisagez de "
                      "financer votre achat : prêt, apport, vente d’un autre bien.")
        corps += ("\n\nMerci de me confirmer votre venue en répondant à ce message. En cas d’empêchement, "
                  "prévenez-moi dès que possible : la maison est préparée pour vous.")
    return "\n\n".join([_salut(visiteur), corps, pieces._signature(agent)])


def message_au_vendeur(visite, agent=None, maintenant=None):
    """Le vendeur apprend le jour et l'heure, jamais le nom de qui vient. Ou le report, ou l'annulation."""
    maison = visite.maison
    if not pieces.vendeurs(maison):
        return ""
    if visite.annulee_le:
        if visite.annulee_par == "vendeur":
            return ""
        cause = "les visiteurs ont un empêchement" if visite.annulee_par == "visiteur" else "j’ai dû l’annuler"
        corps = (f"La visite prévue {_moment(visite.creneau, maintenant)} n’aura pas lieu : {cause}. "
                 "Je vous préviens dès qu’une nouvelle date est fixée.")
    elif visite.deplacee_du:
        corps = (f"La visite prévue {_moment(visite.deplacee_du, maintenant)} est déplacée : elle aura lieu "
                 f"{_moment(visite.creneau, maintenant)}. Si ce moment ne vous convient pas, dites-le-moi et je change.")
    else:
        seconde = rang(visite) > 1
        corps = (f"Une {'seconde visite' if seconde else 'visite'} de votre maison est prévue "
                 f"{_moment(visite.creneau, maintenant)}."
                 + (" Ce sont des acheteurs qui l’ont déjà vue et qui souhaitent revenir." if seconde else "")
                 + " Je serai sur place du début à la fin."
                 "\n\nRien de particulier à préparer : les volets ouverts et les pièces éclairées suffisent. "
                 "Si ce moment ne vous convient pas, dites-le-moi et je le déplace."
                 "\n\nJe vous donne le retour des visiteurs dans la journée qui suit.")
    return "\n\n".join([pieces._salut(maison), corps, pieces._signature(agent)])


def texte_du_bon(visite):
    """La reconnaissance de visite, à faire approuver par écrit. Projet de texte : à relire par l'avocat."""
    visiteur, maison = _visiteur(visite), visite.maison
    reference = _reference(maison)
    qui = {"Madame": f"Je soussignée {visiteur}", "Monsieur": f"Je soussigné {visiteur}"}.get(
        visiteur.civilite, f"Je, {visiteur},")
    jour = timezone.localdate(visite.creneau)
    return (f"{qui}, reconnais avoir visité le {pieces._jour_long(jour)} {jour.year}, par l’intermédiaire de "
            f"{_agence()}, la maison située {maison.adresse}, {maison.code_postal} {maison.commune}"
            + (f" (référence {reference})" if reference else "")
            + ". Cette maison m’a été présentée par cette agence, à qui je m’adresserai pour toute suite.")


def message_du_bon(visite, agent=None):
    visiteur = _visiteur(visite)
    if visiteur is None or visite.annulee_le:
        return ""
    return "\n\n".join([
        _salut(visiteur),
        "Merci pour votre visite. Comme convenu, voici la reconnaissance de visite : il suffit de me répondre "
        "« Lu et approuvé ».",
        texte_du_bon(visite),
        pieces._signature(agent)])


def message_du_retour(visite, agent=None):
    """Le retour de la visite, pour le vendeur : ce que l'agent a écrit pour lui, et la suite. Sans nom."""
    if not visite.retour_saisi_le or not visite.retour or not pieces.vendeurs(visite.maison):
        return ""
    from .parcours import AVIS_PRIX
    jour = pieces._jour_long(timezone.localdate(visite.creneau))
    corps = f"La visite de {jour} a eu lieu. Voici le retour des visiteurs :\n« {visite.retour} »"
    prix = {"correct": "Ils trouvent le prix correct.", "cher": "Ils trouvent le prix élevé.",
            "bas": "Ils trouvent le prix bas."}.get(visite.avis_prix if visite.avis_prix in AVIS_PRIX else "", "")
    suite = {"seconde_visite": "Ils souhaitent revenir : je vous propose une date dès qu’elle est fixée.",
             "relance": "Je les rappelle dans les prochains jours et je vous tiens au courant.",
             "offre": "Ils réfléchissent à une offre : je vous appelle pour vous en parler.",
             "sans_suite": "Ils ne donnent pas suite."}.get(visite.suite, "")
    fin = " ".join(morceau for morceau in (prix, suite) if morceau)
    if fin:
        corps += "\n\n" + fin
    corps += "\n\nVous retrouverez toutes les visites de la semaine dans votre compte rendu."
    return "\n\n".join([pieces._salut(visite.maison), corps, pieces._signature(agent)])


def message_de_merci(visite, agent=None):
    """Après la visite, pour le visiteur : merci, les diagnostics à joindre, et ce qui a été convenu."""
    visiteur = _visiteur(visite)
    if visiteur is None or not visite.retour_saisi_le or visite.annulee_le:
        return ""
    corps = f"Merci pour votre visite de la maison {_de(visite.maison.commune)}."
    if dossier_du_visiteur(visite.maison):
        corps += (" Je vous joins les diagnostics de la maison (performance énergétique et état des risques), "
                  "pour que vous ayez tout sous la main.")
    corps += "\n\n" + {
        "seconde_visite": "Comme convenu, je vous rappelle pour fixer la seconde visite. Avant celle-ci, je vous "
                          "demanderai un justificatif de financement (accord de principe de votre banque ou relevé) : "
                          "je le regarde, je ne le garde pas.",
        "relance": "Prenez le temps d’en parler : je vous rappelle comme convenu.",
        "offre": "Vous souhaitez faire une offre : je vous appelle pour vous expliquer comment la présenter au vendeur.",
        "sans_suite": "J’ai bien noté que cette maison ne vous convient pas. Je vous préviens dès qu’une maison "
                      "plus proche de votre recherche entre chez nous.",
    }.get(visite.suite, "Si vous avez une question, ou si vous souhaitez la revoir, répondez simplement à ce message.")
    return "\n\n".join([_salut(visiteur), corps, pieces._signature(agent)])


def dossier_du_visiteur(maison):
    """Vrai si le diagnostic de performance énergétique est reçu : il y a quelque chose à joindre."""
    return any(l["fait"] and l["piece"] and l["ligne"].cle == "dpe" for l in pieces.lignes(maison))


# Noter ce qui est parti

def _a_venir(visite, maintenant):
    if visite.annulee_le:
        raise ValidationError("Cette visite est annulée.")
    if visite.retour_saisi_le:
        raise ValidationError("Le retour de cette visite est déjà saisi.")


@transaction.atomic
def noter(visite, auteur, quoi, comment="", maintenant=None):
    """Un geste de l'agent : « c'est envoyé au vendeur », « le visiteur a confirmé », « le bon est approuvé »…"""
    maintenant = maintenant or timezone.now()
    visite = Visite.objects.select_for_update().get(pk=visite.pk)
    if quoi == "vendeur":
        _a_venir(visite, maintenant)
        visite.vendeur_prevenu_le = maintenant
    elif quoi == "visiteur":
        _a_venir(visite, maintenant)
        visite.visiteur_prevenu_le = maintenant
    elif quoi == "confirmer":
        _a_venir(visite, maintenant)
        if not visite.visiteur_prevenu_le:
            visite.visiteur_prevenu_le = maintenant  # il a confirmé de vive voix : il connaît donc le rendez-vous
        visite.confirmee_le = maintenant
    elif quoi == "annulation":
        if not visite.annulee_le:
            raise ValidationError("Cette visite n’est pas annulée.")
        visite.annulation_dite_le = maintenant
    elif quoi == "bon_envoye":
        if visite.annulee_le or visite.creneau > maintenant:
            raise ValidationError("La reconnaissance de visite s’envoie une fois la visite faite.")
        visite.bon_envoye_le = maintenant
    elif quoi == "bon":
        if visite.annulee_le or visite.creneau > maintenant:
            raise ValidationError("La reconnaissance de visite se note une fois la visite faite.")
        if not comment.strip():
            raise ValidationError("Indiquez comment le visiteur a approuvé : par SMS, par courriel.")
        visite.bon_de_visite_signe_le, visite.bon_comment = maintenant, comment.strip()[:40]
    elif quoi == "retour":
        if not visite.retour_saisi_le:
            raise ValidationError("Saisissez d’abord le retour de la visite.")
        visite.vendeur_informe_le = maintenant
    elif quoi == "merci":
        if not visite.retour_saisi_le:
            raise ValidationError("Saisissez d’abord le retour de la visite.")
        visite.visiteur_remercie_le = maintenant
    else:
        return None
    if quoi in ("vendeur", "visiteur") and visite.vendeur_prevenu_le and visite.visiteur_prevenu_le:
        visite.deplacee_du = None  # le report est dit aux deux : les messages redeviennent ceux d'une visite ordinaire
    visite.save()
    Journal.objects.create(auteur=auteur, par_ia=False, action=f"visite : {quoi} noté", objet=f"Visite {visite.pk}",
                           detail=str(visite.maison))
    return visite


@transaction.atomic
def deplacer(visite, auteur, quand, maintenant=None):
    """Nouveau créneau : mêmes règles qu'à la création, et tout est à redire aux deux."""
    maintenant = maintenant or timezone.now()
    visite = Visite.objects.select_for_update().get(pk=visite.pk)
    _a_venir(visite, maintenant)
    visiteur = _visiteur(visite)
    refus = refus_de_programmer(visite.maison, visiteur, quand, auteur, sauf=visite, maintenant=maintenant) \
        if visiteur else []
    if refus:
        raise ValidationError(refus)
    if quand == visite.creneau:
        raise ValidationError("C’est déjà le moment prévu.")
    if visite.vendeur_prevenu_le or visite.visiteur_prevenu_le:
        visite.deplacee_du = visite.deplacee_du or visite.creneau
    visite.creneau = quand
    visite.confirmee_le = visite.vendeur_prevenu_le = visite.visiteur_prevenu_le = None
    visite.save()
    Journal.objects.create(auteur=auteur, par_ia=False, action="visite déplacée", objet=f"Visite {visite.pk}",
                           detail=str(visite.maison))
    return visite


@transaction.atomic
def annuler(visite, auteur, par="", motif="", maintenant=None):
    from .parcours import QUI_ANNULE
    maintenant = maintenant or timezone.now()
    visite = Visite.objects.select_for_update().get(pk=visite.pk)
    _a_venir(visite, maintenant)
    if par not in QUI_ANNULE:
        raise ValidationError("Indiquez qui annule : le visiteur, le vendeur ou l’agence.")
    visite.annulee_le, visite.annulee_par, visite.motif_annulation = maintenant, par, motif.strip()[:160]
    # Rien à redire à quelqu'un qui n'a jamais su qu'il y avait une visite.
    a_prevenir = (par != "vendeur" and visite.vendeur_prevenu_le) or (par != "visiteur" and visite.visiteur_prevenu_le)
    visite.annulation_dite_le = None if a_prevenir else maintenant
    visite.save()
    Journal.objects.create(auteur=auteur, par_ia=False, action="visite annulée", objet=f"Visite {visite.pk}",
                           detail=f"{visite.maison} · {QUI_ANNULE[par]}")
    return visite


def annulation_a_dire(visite):
    """À qui il reste à dire que la visite n'a pas lieu : « vendeur », « visiteur », ou les deux."""
    if not visite.annulee_le or visite.annulation_dite_le:
        return []
    return [qui for qui, su in (("vendeur", visite.vendeur_prevenu_le), ("visiteur", visite.visiteur_prevenu_le))
            if su and visite.annulee_par != qui]


def points(visite, maintenant=None):
    """Où en est la visite, point par point : ce qui est fait, ce qui reste, dans l'ordre où on le fait."""
    maintenant = maintenant or timezone.now()
    visiteur = _visiteur(visite)
    financement = financement_de(visiteur) if visiteur else None
    jour = lambda quand: pieces._jour_long(timezone.localdate(quand))
    liste = [
        {"cle": "vendeur", "nom": "Vendeur prévenu", "fait": bool(visite.vendeur_prevenu_le),
         "detail": f"Message parti {jour(visite.vendeur_prevenu_le)}" if visite.vendeur_prevenu_le
         else ("Le nouveau moment est à lui redire" if visite.deplacee_du else "Le jour et l’heure, sans le nom du visiteur")},
        {"cle": "visiteur", "nom": "Visiteur confirmé", "fait": bool(visite.confirmee_le),
         "detail": f"Il a confirmé {jour(visite.confirmee_le)}" if visite.confirmee_le
         else ("Message parti, réponse attendue" if visite.visiteur_prevenu_le
               else ("Le nouveau moment est à lui redire" if visite.deplacee_du else "Jour, heure et adresse à lui envoyer"))},
    ]
    if rang(visite) == 1:
        liste.append({"cle": "financement", "nom": "Financement déclaré", "fait": bool(financement),
                      "detail": (financement.get_type_display() + (" · justificatif vu" if financement.verifie_le else ""))
                      if financement else "À lui demander sur place, au plus tard"})
    else:
        liste.append({"cle": "financement", "nom": "Justificatif de financement vu",
                      "fait": bool(financement and financement.verifie_le),
                      "detail": f"{financement.piece_type}, vu {jour(financement.verifie_le)}"
                      if financement and financement.verifie_le else "À voir avant cette seconde visite"})
    return liste


def a_preparer(utilisateur, maintenant=None):
    """Pour la liste du jour : les visites à venir où quelqu'un n'est pas prévenu, et les annulations à dire."""
    from .parcours import a_lui
    maintenant = maintenant or timezone.now()
    les_siennes = a_lui(Visite.objects.all(), utilisateur).select_related("maison").prefetch_related("visiteurs")
    demain_soir = timezone.localtime(maintenant).replace(hour=23, minute=59) + timedelta(days=1)
    lignes = []
    for visite in les_siennes.filter(annulee_le__isnull=True, creneau__gt=maintenant).order_by("creneau"):
        manque = []
        if not visite.vendeur_prevenu_le:
            manque.append("vendeur à prévenir")
        if not visite.visiteur_prevenu_le:
            manque.append("visiteur à prévenir")
        elif not visite.confirmee_le and visite.creneau <= demain_soir:
            manque.append("visiteur à faire confirmer")
        if manque:
            lignes.append({"visite": visite, "quoi": pieces._liste(manque).capitalize()})
    for visite in les_siennes.filter(annulee_le__isnull=False, annulation_dite_le__isnull=True).order_by("creneau"):
        qui = annulation_a_dire(visite)
        if qui:
            lignes.append({"visite": visite, "quoi": "Annulée : " + pieces._liste([f"{q} à prévenir" for q in qui])})
    return lignes


def suites_a_dire(utilisateur, maintenant=None):
    """Les visites faites dont le vendeur n'a pas encore reçu le retour."""
    from .parcours import a_lui
    return list(a_lui(Visite.objects.filter(retour_saisi_le__isnull=False, vendeur_informe_le__isnull=True,
                                            annulee_le__isnull=True, suite__gt=""), utilisateur)
                .select_related("maison").prefetch_related("visiteurs").order_by("creneau"))


# Les acheteurs d'une maison, les maisons d'un acheteur

def accepte_les_messages(personne, maintenant=None):
    """Les canaux où cette personne a dit oui aux propositions de maisons."""
    maintenant = maintenant or timezone.now()
    return set(Accord.objects.filter(personne=personne, finalite=ALERTES, donne_le__lte=maintenant,
                                     retire_le__isnull=True).values_list("canal", flat=True))


@transaction.atomic
def noter_l_accord(personne, auteur, oui, maintenant=None):
    """L'acheteur dit oui, ou non, aux propositions par SMS et courriel. Un retrait garde la trace du oui passé."""
    maintenant = maintenant or timezone.now()
    actuels = accepte_les_messages(personne, maintenant)
    if oui:
        for canal in (Accord.Canal.SMS, Accord.Canal.COURRIEL):
            if canal not in actuels:
                Accord.objects.create(personne=personne, finalite=ALERTES, canal=canal, donne_le=maintenant,
                                      source=f"dit à {auteur.get_full_name() or auteur.username}"[:80],
                                      texte_accepte=TEXTE_ACCEPTE)
    elif actuels:
        Accord.objects.filter(personne=personne, finalite=ALERTES, retire_le__isnull=True).update(retire_le=maintenant)
    if bool(actuels) != bool(oui):
        Journal.objects.create(auteur=auteur, par_ia=False, objet=f"Personne {personne.pk}",
                               action="propositions par message : " + ("accord donné" if oui else "accord retiré"))


def _correspond(recherche, maison, prix):
    """Les écarts entre une recherche et une maison. Liste vide : elle correspond."""
    ecarts = []
    commune = " ".join(annonces._communes(maison.commune or ""))
    if not recherche.budget_max:
        ecarts.append("budget inconnu")
    elif prix and recherche.budget_max < prix * 0.95:
        ecarts.append("budget trop court")
    elif prix and recherche.budget_max > prix * 1.5:
        ecarts.append("cherche plus grand")
    if not commune or not annonces._cherche_ici(recherche, commune):
        ecarts.append("autre secteur")
    criteres = recherche.criteres or {}
    if criteres.get("chambres") and maison.chambres and maison.chambres < criteres["chambres"]:
        ecarts.append(f"veut {criteres['chambres']} chambres")
    if criteres.get("surface") and maison.surface_m2 and maison.surface_m2 < criteres["surface"]:
        ecarts.append(f"veut {criteres['surface']} m²")
    return ecarts


def acheteurs_pour(maison, utilisateur, maintenant=None):
    """Les acheteurs suivis par cet agent pour qui la maison est possible, et où on en est avec chacun."""
    from .parcours import a_lui
    maintenant = maintenant or timezone.now()
    annonce, _ = annonce_visitable(maison)
    prix = annonce.prix_affiche if annonce else (annonces.mandat_de(maison).prix if annonces.mandat_de(maison) else 0)
    actifs = a_lui(Recherche.objects.exclude(etat__in=(Recherche.Etat.A_ACHETE, Recherche.Etat.DESINSCRIT)),
                   utilisateur, "personne__responsable").select_related("personne").order_by("personne__nom")
    deja = {r.recherche_id: r for r in Rapprochement.objects.filter(maison=maison)}
    lignes = []
    for recherche in actifs:
        personne = recherche.personne
        if maison.proprietaires.filter(personne=personne).exists() or _correspond(recherche, maison, prix):
            continue
        visites = list(_tenues(personne, maison).order_by("creneau"))
        prevue = next((v for v in visites if v.creneau > maintenant), None)
        faite = next((v for v in reversed(visites) if v.creneau <= maintenant), None)
        lien = deja.get(recherche.pk)
        if lien and lien.etat == "ecartee":
            etat, detail = "ecartee", lien.motif or "Écartée"
        elif prevue:
            etat, detail = "prevue", f"Visite {_moment(prevue.creneau, maintenant)}"
        elif faite:
            etat, detail = "visitee", "A visité" + (f" · intérêt {faite.interet}" if faite.interet else "")
        elif lien:
            etat, detail = "prevenu", f"Prévenu le {pieces._jour_long(timezone.localdate(lien.propose_le))}"
        elif Visite.objects.filter(maison=maison, visiteurs=personne, annulee_le__isnull=False).exists():
            etat, detail = "prevenu", "Visite annulée : à relancer"
        else:
            etat, detail = "a_prevenir", "À prévenir"
        lignes.append({"recherche": recherche, "personne": personne, "etat": etat, "detail": detail,
                       "visite": prevue or faite, "messages": accepte_les_messages(personne, maintenant)})
    ordre = {"a_prevenir": 0, "prevenu": 1, "prevue": 2, "visitee": 3, "ecartee": 4}
    return sorted(lignes, key=lambda l: ordre[l["etat"]])


def maisons_pour(personne, utilisateur, maintenant=None):
    """Les maisons en vente de cet agent qui correspondent à la recherche de la personne."""
    recherche = personne.recherches.exclude(
        etat__in=(Recherche.Etat.A_ACHETE, Recherche.Etat.DESINSCRIT)).order_by("-pk").first()
    if recherche is None:
        return []
    lignes = []
    for maison in maisons_visitables(utilisateur):
        annonce, _ = annonce_visitable(maison)
        if maison.proprietaires.filter(personne=personne).exists() or _correspond(recherche, maison, annonce.prix_affiche):
            continue
        lien = Rapprochement.objects.filter(recherche=recherche, maison=maison).first()
        if lien and lien.etat == "ecartee":
            continue
        visitee = _tenues(personne, maison).exists()
        lignes.append({"maison": maison, "annonce": annonce, "visitee": visitee,
                       "detail": "Déjà visitée" if visitee else ("Déjà proposée" if lien else "Pas encore proposée")})
    return lignes


def message_de_proposition(maison, personne, agent=None):
    """La maison proposée à un acheteur : ce qui est public dans l'annonce, rien de plus. Jamais l'adresse."""
    annonce, _ = annonce_visitable(maison)
    if annonce is None:
        return ""
    avant = annonce.etat == Annonce.Etat.AVANT_PREMIERE
    lien = annonce.parutions.filter(retiree_le__isnull=True).exclude(lien="").order_by("pk").first()
    corps = ("Une maison qui correspond à votre recherche vient d’entrer chez nous. Elle n’est pas encore en ligne : "
             "je vous en parle avant tout le monde." if avant else
             "Une maison en vente chez nous correspond à votre recherche.")
    corps += f"\n\n{annonce.titre or 'Maison à ' + maison.commune}\n{annonces.composition(maison).capitalize()}."
    corps += f"\nPrix : {annonces._milliers(annonce.prix_affiche)} €, honoraires à la charge du vendeur."
    if lien and not avant:
        corps += f"\nL’annonce et les photos : {lien.lien}"
    corps += (f"\n\nSouhaitez-vous la visiter ? Répondez à ce message ou appelez-moi (référence "
              f"{annonces.reference(annonce)}).")
    corps += "\n\nPour ne plus recevoir ces propositions, répondez STOP."
    return "\n\n".join([_salut(personne), corps, pieces._signature(agent)])


@transaction.atomic
def noter_la_proposition(maison, recherche, auteur, canal="message", maintenant=None):
    """« C'est envoyé » ou « Je l'ai appelé » : la proposition est notée, on ne la refera pas deux fois."""
    maintenant = maintenant or timezone.now()
    if annonce_visitable(maison)[0] is None:
        raise ValidationError(annonce_visitable(maison)[1])
    if canal == "message" and not accepte_les_messages(recherche.personne, maintenant):
        raise ValidationError(f"{recherche.personne} n’a pas dit oui aux messages : appelez-le.")
    lien, cree = Rapprochement.objects.get_or_create(recherche=recherche, maison=maison,
                                                     defaults={"propose_le": maintenant})
    if not cree and lien.etat == "ecartee":
        lien.etat, lien.motif, lien.propose_le = "proposee", "", maintenant
        lien.save()
    if cree:
        Echange.objects.create(personne=recherche.personne, maison=maison, auteur=auteur, quand=maintenant,
                               canal="téléphone" if canal == "appel" else "message",
                               texte=f"Maison proposée : {maison.commune}, référence {_reference(maison)}.")
    return lien


@transaction.atomic
def ecarter(maison, recherche, auteur, motif, maintenant=None):
    """Cette maison n'est pas pour lui : on garde pourquoi, et on ne la lui propose plus."""
    if not motif.strip():
        raise ValidationError("Indiquez pourquoi : cela servira au compte rendu du vendeur.")
    lien, _ = Rapprochement.objects.get_or_create(recherche=recherche, maison=maison)
    lien.etat, lien.motif = "ecartee", motif.strip()[:200]
    lien.save()
    return lien


def resume(maison, utilisateur):
    """Une ligne pour la fiche de la maison."""
    lignes = acheteurs_pour(maison, utilisateur)
    if not lignes:
        return "Aucun acheteur inscrit ne correspond"
    a_prevenir = sum(1 for l in lignes if l["etat"] == "a_prevenir")
    suivis = len(lignes) - a_prevenir - sum(1 for l in lignes if l["etat"] == "ecartee")
    morceaux = []
    if a_prevenir:
        morceaux.append(f"{a_prevenir} à prévenir")
    if suivis:
        morceaux.append(f"{suivis} en cours")
    return " · ".join(morceaux) or "Tous écartés"
