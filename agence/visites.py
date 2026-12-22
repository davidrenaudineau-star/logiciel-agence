"""Acheteurs et visites : qui prévenir pour une maison, programmer une visite, et ce qui se dit à chacun.

Règles tenues ici :
- une maison ne se visite que si son mandat est signé et son annonce diffusée (avant-première ou en ligne) ;
- pas deux visites qui se chevauchent, ni dans la même maison, ni pour le même agent ;
- l'accord du vendeur vient avant tout message au visiteur, et la règle le tient, pas seulement l'écran ;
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
from .models import Accord, Annonce, Echange, Journal, Maison, Personne, Rapprochement, Recherche, Reglage, Visite
from .templatetags.affichage import heure as _heure

DUREES = {45: "trois quarts d’heure", 60: "une heure", 90: "une heure et demie"}
ALERTES = "alertes"
TEXTE_ACCEPTE = ("J’accepte de recevoir par SMS et par courriel les maisons de l’agence qui correspondent à ma "
                 "recherche. Je peux arrêter à tout moment en répondant STOP.")
MOTIFS_ECART = ["Déjà vue ailleurs", "Trop chère", "Pas le bon secteur", "Trop de travaux", "A trouvé ailleurs",
                "Ne cherche plus"]
MOTIFS_ANNULATION = ["Empêchement", "A trouvé ailleurs", "N’est pas venu", "Maison indisponible", "Erreur de saisie"]
# Chaque motif n'a de sens que pour celui qui annule : c'est ce couple qui choisit les phrases écrites à chacun.
MOTIFS_PAR = {"visiteur": ["Empêchement", "A trouvé ailleurs", "N’est pas venu"],
              "vendeur": ["Empêchement", "Maison indisponible"],
              "agence": ["Empêchement", "Maison indisponible", "Erreur de saisie"]}
QUI_DEPLACE = {"visiteur": "Le visiteur", "vendeur": "Le vendeur", "agence": "L’agence"}
MOTIFS_DEROGATION = ["Attestation promise sous quelques jours", "Achat sans prêt, fonds déclarés",
                     "Acheteur déjà connu de l’agence"]
FREINS = {"prix": "le prix", "travaux": "les travaux", "bruit": "la route ou le bruit", "vis_a_vis": "le vis-à-vis",
          "terrain": "le terrain", "distribution": "l’agencement des pièces", "secteur": "le secteur"}
FREINS_COURTS = {"prix": "Prix", "travaux": "Travaux", "bruit": "Route ou bruit", "vis_a_vis": "Vis-à-vis",
                 "terrain": "Terrain", "distribution": "Agencement", "secteur": "Secteur"}
# Des noms de famille qui sont aussi des mots de tous les jours : écrits en minuscules, ils ne nomment personne.
MOTS_COURANTS = {"petit", "grand", "blanc", "noir", "brun", "roux", "long", "court", "maison", "jardin", "pierre",
                 "bois", "roche", "fontaine", "moulin", "chemin", "riviere", "marchand", "boulanger", "meunier",
                 "berger", "vieux", "jeune", "doux", "fort", "leger", "haut", "bas", "joli", "beau", "neuf", "rose",
                 "olive", "jean", "aime", "clement", "constant", "parfait", "prix", "toit", "mur", "cour", "pre",
                 "champ", "mas", "lac", "pont", "port", "rue", "place", "ville", "village", "terrain", "route",
                 "lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche", "janvier", "fevrier", "mars",
                 "avril", "mai", "juin", "juillet", "aout", "septembre", "octobre", "novembre", "decembre", "visite",
                 "point", "semaine", "annonce", "retour", "vente", "offre", "travaux", "cuisine", "salon", "chambre"}
PAS_DES_NOMS = {"son", "sa", "ses", "leur", "leurs", "avec", "monsieur", "madame", "mademoiselle", "mme", "mlle",
                "et", "un", "une", "le", "la", "les", "de", "du", "des", "deux", "trois", "quatre", "maitre", "dr",
                "docteur", "ou", "puis", "famille", "enfants", "parents", "artisan", "architecte", "macon"}

SUITES = {"seconde_visite": "Seconde visite", "relance": "À rappeler", "offre": "Veut faire une offre",
          "sans_suite": "Pas de suite"}


def _bloc(duree):
    """Le temps gardé pour une visite : elle-même et le trajet, une heure au moins."""
    return timedelta(minutes=max(60, (duree or 45) + 15))


def _duree(visite):
    return DUREES.get(visite.duree, DUREES[45])


def jour_ouvre_suivant(moment):
    """Le soir (18 h) du prochain jour où l'agence travaille : ni dimanche, ni férié."""
    from .horaires import est_ferie
    jour = timezone.localtime(moment)
    while True:
        jour += timedelta(days=1)
        if jour.weekday() != 6 and not est_ferie(jour.date()):
            return jour.replace(hour=18, minute=0, second=0, microsecond=0)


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


def _mots(texte):
    return annonces._mots(texte or "")


def _gene(quand, duree, autres):
    """La première visite de cette liste qui empiète sur celle-ci, chacune avec son temps de trajet."""
    for autre in autres.filter(creneau__range=(quand - timedelta(hours=3), quand + timedelta(hours=3))).order_by("creneau"):
        if autre.creneau < quand + _bloc(duree) and quand < autre.creneau + _bloc(autre.duree):
            return autre
    return None


def refus_de_programmer(maison, personne, quand, auteur, sauf=None, maintenant=None, derogation="", duree=45):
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
    elif not (8 <= local.hour < 20 or (local.hour, local.minute) == (20, 0)):
        refus.append("Une visite commence entre 8 h et 20 h.")
    if duree not in DUREES:
        refus.append("Choisissez la durée : trois quarts d’heure, une heure ou une heure et demie.")
        return refus
    autres = Visite.objects.filter(annulee_le__isnull=True)
    if sauf is not None:
        autres = autres.exclude(pk=sauf.pk)
    dans_la_maison = _gene(quand, duree, autres.filter(maison=maison))
    if dans_la_maison:
        refus.append(f"Une autre visite de cette maison est déjà prévue à {_heure(dans_la_maison.creneau)} : "
                     "laissez une heure entre deux visites, davantage après une visite longue.")
    else:
        responsable = (sauf.responsable if sauf is not None else None) or maison.responsable or auteur
        ailleurs = _gene(quand, duree, autres.filter(responsable=responsable).select_related("maison"))
        if ailleurs:
            qui = "Vous avez" if responsable == auteur else f"{responsable.get_full_name() or 'Le responsable de cette maison'} a"
            refus.append(f"{qui} déjà une visite à {_heure(ailleurs.creneau)} à {ailleurs.maison.commune} : "
                         "laissez une heure entre deux visites, davantage après une visite longue.")
    if personne.pk and not refus:
        ailleurs = _gene(quand, duree, autres.filter(visiteurs=personne).exclude(maison=maison))
        if ailleurs:
            refus.append(f"{personne} a déjà une visite à ce moment-là : proposez-lui une autre heure.")
    deja = _tenues(personne, maison) if personne.pk else Visite.objects.none()
    if sauf is not None:
        deja = deja.exclude(pk=sauf.pk)
    if deja.filter(creneau__gte=maintenant).exists():
        refus.append(f"{personne} a déjà une visite prévue dans cette maison : déplacez-la plutôt.")
    elif deja.exists() and sauf is None:
        financement = financement_de(personne)
        if not (financement and financement.verifie_le) and derogation not in MOTIFS_DEROGATION:
            refus.append(f"Avant une seconde visite, le justificatif de financement doit avoir été vu : "
                         f"notez-le sur la fiche de {personne}, ou choisissez pourquoi vous passez outre.")
    return refus


@transaction.atomic
def programmer(maison, personne, quand, auteur, demande=None, maintenant=None, accompagne="", derogation="",
               duree=None):
    """Crée la visite. Refuse avec une phrase claire si une règle n'est pas tenue."""
    maintenant = maintenant or timezone.now()
    Maison.objects.select_for_update().get(pk=maison.pk)  # deux appuis en même temps ne créent pas deux visites
    from .parcours import prendre_en_charge
    prendre_en_charge(personne, auteur)
    if maison.responsable_id is None:  # une maison sans responsable revient, elle aussi, à l'agent qui la fait visiter
        maison.responsable = auteur
        maison.save(update_fields=["responsable"])
    seconde = _tenues(personne, maison).exists()
    duree = duree or (90 if seconde else 45)
    refus = refus_de_programmer(maison, personne, quand, auteur, maintenant=maintenant, derogation=derogation,
                                duree=duree)
    if refus:
        raise ValidationError(refus)
    financement = financement_de(personne)
    outre = derogation if seconde and not (financement and financement.verifie_le) else ""
    visite = Visite.objects.create(maison=maison, creneau=quand, responsable=maison.responsable or auteur, duree=duree,
                                   accompagne=accompagne.strip()[:160], derogation=outre)
    if outre:
        Journal.objects.create(auteur=auteur, par_ia=False, action="seconde visite sans justificatif vu",
                               objet=f"Personne {personne.pk}", detail=outre)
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
    if nom.lower().startswith("agence "):
        return f"l’{nom[0].lower()}{nom[1:]}"
    return f"l’agence {nom}" if nom else "l’agence"


def _de(nom):
    """« d’Éguilles », « de Ventabren », « du Tholonet », « des Milles »."""
    if nom[:3].lower() == "le ":
        return "du " + nom[3:]
    if nom[:4].lower() == "les ":
        return "des " + nom[4:]
    return ("d’" if annonces._sans_accent(nom[:1]).lower() in "aeiouyh" else "de ") + nom


def _annonce(maison):
    return Annonce.objects.filter(mandat__maison=maison).order_by("-pk").first()


def _reference(maison):
    annonce = _annonce(maison)
    return annonces.reference(annonce) if annonce else ""


def _visiteur(visite):
    return visite.visiteurs.order_by("pk").first()


def _adresse(maison):
    return ", ".join(morceau for morceau in (maison.adresse, f"{maison.code_postal} {maison.commune}".strip()) if morceau)


def _passee(visite, maintenant=None):
    return visite.creneau <= (maintenant or timezone.now())


def _ancien(visite, qui):
    """Le moment que cette personne croit encore bon, s'il n'est plus le bon. None sinon."""
    connu = getattr(visite, f"connu_{qui}")
    return connu if connu and connu != visite.creneau else None


def diagnostics_prets(maison):
    """Vrai si la performance énergétique, l'état des risques et, s'il est dû, l'audit énergétique sont reçus :
    le dossier peut partir. État des risques et audit sont dus au visiteur dès la première visite."""
    return not diagnostics_manquants(maison)


def diagnostics_manquants(maison):
    """Les noms des diagnostics dus au visiteur et pas encore reçus."""
    lignes = {l["ligne"].cle: l for l in pieces.lignes(maison)}
    dus = ["dpe", "erp"] + (["audit"] if "audit" in lignes and lignes["audit"].get("etat") != "sans_objet" else [])
    return [lignes[cle]["ligne"].nom if cle in lignes else cle for cle in dus
            if not (cle in lignes and lignes[cle]["fait"] and lignes[cle]["piece"])]


def _diagnostics_remis(visite):
    """Vrai si l'agent a noté que le dossier des diagnostics est parti ou a été remis : pour cette visite, ou une d'avant."""
    if visite.diagnostics_remis_le:
        return True
    visiteur = _visiteur(visite)
    return bool(visiteur and _tenues(visiteur, visite.maison).filter(
        diagnostics_remis_le__isnull=False, creneau__lt=visite.creneau).exists())


def diagnostics_a_remettre(visite):
    """Vrai s'il y a un dossier prêt que ce visiteur n'a pas encore reçu."""
    return bool(_visiteur(visite)) and bool(diagnostics_prets(visite.maison)) and not _diagnostics_remis(visite)


def _de_moment(quand, maintenant=None):
    """« de demain mardi 22 décembre à 11 h », « d’aujourd’hui… »."""
    moment = _moment(quand, maintenant)
    return ("d’" if moment.startswith("aujourd") else "de ") + moment


DIT_AU_VENDEUR = ("Je travaille pour le vendeur : après la visite, je lui résume en quelques lignes vos remarques sur la "
                  "maison, votre intérêt, votre avis sur le prix, ce qui vous fait hésiter et si vous pensez donner "
                  "suite, sans votre nom ni votre budget. Ce que vous préférez garder pour vous, dites-le-moi, je le "
                  "note et je ne le transmets pas.")
VERIFIER_DIAGNOSTICS = (" Elle dit que vous avez reçu les diagnostics de la maison : vérifiez que vous les avez bien "
                        "avant d’approuver.")
TITRE_DU_BON = "Reconnaissance de visite"


def _a_approuver(texte, report=False):
    """Le dernier bloc du message : ce que la réponse « Lu et approuvé » couvre, et rien d'autre."""
    debut = ("Pour confirmer, répondez « Lu et approuvé » à la reconnaissance de visite ci-dessous : c’est la même, "
             "avec le nouveau jour." if report else
             "Pour confirmer votre venue, répondez « Lu et approuvé » à la reconnaissance de visite ci-dessous. Elle "
             "prouve que c’est l’agence qui vous a présenté cette maison : si vous achetez cette maison, ce sera par "
             "notre intermédiaire. Elle ne vous coûte rien et ne vous oblige pas à acheter.")
    if report and PHRASE_DIAGNOSTICS in texte:
        debut += VERIFIER_DIAGNOSTICS
    return (f"{debut} Votre réponse ne porte que sur ce texte. Une question ? Appelez-moi.\n\nVous pouvez aussi me "
            f"répondre simplement que vous venez, et l’approuver sur place, avant d’entrer.\n\n{TITRE_DU_BON}\n{texte}")


def message_au_visiteur(visite, agent=None, maintenant=None):
    """Un seul message : le rendez-vous et la reconnaissance de visite à approuver. Ou le report, ou l'annulation."""
    visiteur, maison = _visiteur(visite), visite.maison
    if visiteur is None:
        return ""
    quoi = f"la maison {_de(maison.commune)}" + (f" (référence {_reference(maison)})" if _reference(maison) else "")
    if visite.annulee_le:
        if visite.annulee_par == "visiteur":
            return ""
        connu = visite.connu_visiteur or visite.creneau
        verbe = "n’a pas pu avoir lieu" if _passee(visite, visite.annulee_le) else "ne peut pas avoir lieu"
        suite = ""
        if visite.motif_annulation == "Erreur de saisie":
            cause = ", à cause d’une erreur de ma part"
        elif visite.motif_annulation == "Maison indisponible":
            cause = ", car la maison n’est plus proposée à la visite pour le moment"
        elif visite.annulee_par == "vendeur":
            cause = ", car la maison n’est pas disponible ce jour-là"
            suite = " Je reviens vers vous dès que j’ai un nouveau moment à vous proposer."
        else:
            cause = ", de mon fait"
        corps = f"Toutes mes excuses : la visite de {quoi} prévue {_moment(connu, maintenant)} {verbe}{cause}.{suite}"
        if visite.rappel_le:
            corps += (f" Je vous rappelle d’ici {_rappel(visite)} au soir pour vous proposer un autre moment, "
                      "ou écrivez-moi celui qui vous arrange.")
        return "\n\n".join([_salut(visiteur), corps, pieces._signature(agent)])
    premiere = rang(visite) == 1
    approuver = "" if visite.bon_de_visite_signe_le else texte_du_bon(visite)
    ancien = _ancien(visite, "visiteur")
    if ancien:
        debut = {"visiteur": f"Comme vous me l’avez demandé, je déplace la visite de {quoi} prévue {_moment(ancien, maintenant)}.",
                 "vendeur": f"Pardon pour ce changement : la maison n’est pas disponible {_moment(ancien, maintenant)}, "
                            f"et la visite de {quoi} doit être déplacée."}.get(
            visite.deplacee_par, f"Pardon pour ce changement : je dois déplacer la visite de {quoi} prévue "
                                 f"{_moment(ancien, maintenant)}.")
        corps = (f"{debut} Je vous propose {_moment(visite.creneau, maintenant)}. Ce moment vous "
                 f"convient-il ? Sinon, proposez-moi un autre créneau.\n\nL’adresse ne change pas : {_adresse(maison)}.")
        if approuver:
            corps += "\n\n" + _a_approuver(approuver, report=True)
        return "\n\n".join([_salut(visiteur), corps, pieces._signature(agent)])
    debut = (f"Je vous confirme la visite de {quoi}, {_moment(visite.creneau, maintenant)}." if premiere else
             f"Je vous confirme votre nouvelle visite de {quoi}, {_moment(visite.creneau, maintenant)}.")
    corps = f"{debut} Comptez environ {_duree(visite)}. Rendez-vous sur place : {_adresse(maison)}."
    if premiere:
        if not diagnostics_prets(maison):
            corps += ("\n\nLes diagnostics de la maison ne sont pas encore tous disponibles : je vous dirai sur place "
                      "où ils en sont.")
        elif _diagnostics_remis(visite):
            corps += ("\n\nJe vous ai envoyé par courriel les diagnostics de la maison : vérifiez que vous les avez "
                      "bien reçus avant d’approuver le texte ci-dessous." if approuver else
                      "\n\nJe vous ai envoyé par courriel les diagnostics de la maison.")
        else:
            corps += "\n\nJe vous remets les diagnostics de la maison sur place, avant la visite."
        corps += "\n\n" + DIT_AU_VENDEUR
    corps += "\n\nEn cas d’empêchement, un simple message suffit."
    if premiere:
        corps += (" Vos coordonnées ne servent qu’à cette visite et aux propositions de maisons que vous avez acceptées "
                  "(répondez STOP pour les arrêter) ; je les efface sur simple demande."
                  if accepte_les_messages(visiteur) else
                  " Vos coordonnées ne servent qu’à cette visite et à sa suite ; je les efface sur simple demande.")
    if approuver:
        corps += "\n\n" + _a_approuver(approuver)
    else:
        corps += "\n\nMerci de me confirmer votre venue d’un mot."
    return "\n\n".join([_salut(visiteur), corps, pieces._signature(agent)])


def _deja_recu(visite):
    """Vrai si ce vendeur a déjà lu, pour une autre visite, comment une visite se passe."""
    return Visite.objects.filter(maison=visite.maison, connu_vendeur__isnull=False).exclude(pk=visite.pk).exists()


def _retour_promis(visite):
    """Le soir où le vendeur aura le retour : le prochain jour où l'agence travaille, écrit en toutes lettres."""
    return f"au plus tard {pieces._jour_long(timezone.localdate(jour_ouvre_suivant(visite.creneau)))} au soir"


def _acces(visite, suivante=False, report=False):
    """Les consignes de clé du vendeur, redites pour qu'il sache qu'elles sont notées ; ou la question, si rien n'est noté."""
    consignes = (visite.maison.consignes_visite or "").strip()
    if consignes:
        return (f"Pour l’accès, je garde vos consignes : « {consignes} ». Dites-moi si elles changent"
                + (" pour ce jour-là." if report else "."))
    if report:
        return "Si vous vous absentez ce jour-là, dites-moi comment me laisser la clé."
    if suivante:
        return "Si vous vous absentez cette fois, dites-moi comment me laisser la clé."
    return ("Si vous vous absentez, dites-moi comment me laisser la clé, et s’il y a une consigne "
            "(portail, alarme, chien, pièce à ne pas ouvrir).")


def message_au_vendeur(visite, agent=None, maintenant=None):
    """Le vendeur apprend le jour et l'heure, jamais le nom de qui vient, et dit si le moment lui convient."""
    maison = visite.maison
    if not pieces.vendeurs(maison):
        return ""
    if visite.annulee_le:
        connu = visite.connu_vendeur or visite.creneau
        passee = _passee(visite, visite.annulee_le)
        prevue = f"La visite prévue {_moment(connu, maintenant)}"
        pas_lieu = f"{prevue} n’a pas eu lieu" if passee else f"{prevue} n’aura pas lieu"
        promesse = f"d’ici {_rappel(visite)} au soir" if visite.rappel_le else ""
        previens = " Je préviens les visiteurs." if visite.connu_visiteur and not passee else ""
        if visite.annulee_par == "vendeur":
            corps = f"C’est noté : la visite prévue {_moment(connu, maintenant)} est annulée."
            plus = visite.motif_annulation == "Maison indisponible"
            if visite.connu_visiteur:
                corps += (" Je préviens les visiteurs que la maison n’est plus proposée à la visite pour le moment, "
                          "sans autre détail." if plus else
                          " Je préviens les visiteurs que la maison n’est pas disponible ce jour-là, sans autre détail.")
            if not plus:
                corps += " Dites-moi quand elle pourra de nouveau se visiter : je ne propose aucune date aux visiteurs avant."
        elif visite.motif_annulation == "Erreur de saisie":
            corps = f"{pas_lieu} : c’est une erreur de ma part, et je vous prie de m’en excuser."
        elif visite.motif_annulation == "Maison indisponible":
            corps = f"{pas_lieu} : votre maison n’est plus proposée à la visite pour le moment.{previens}"
        elif visite.annulee_par == "visiteur":
            if visite.motif_annulation == "A trouvé ailleurs":
                corps = (f"{pas_lieu} : les visiteurs y renoncent, ils ont trouvé une autre maison. "
                         "Je regrette ce contretemps. Cela ne change rien pour les autres visites.")
            elif passee:
                corps = (f"{pas_lieu} : les visiteurs ne sont pas venus, et je regrette de vous avoir "
                         "dérangé pour rien." + (f" Je les rappelle : s’ils veulent revenir, je vous propose le moment "
                                                 f"avant de le leur confirmer. Je vous écris {promesse}, quelle que soit "
                                                 "leur réponse." if promesse else ""))
            else:
                cause = "ont un empêchement" if visite.motif_annulation == "Empêchement" else "ont annulé"
                corps = (f"{pas_lieu} : les visiteurs {cause}, et je regrette ce contretemps."
                         + (f" Je vois avec eux quand ils peuvent revenir et je vous propose le moment avant de le leur "
                            f"confirmer. Je vous écris {promesse}, qu’ils reviennent ou non." if promesse else ""))
        elif passee:
            corps = (f"{pas_lieu} : je n’ai pas pu l’assurer et je vous prie de m’en excuser."
                     + (f" Je vous propose une nouvelle date {promesse}." if promesse else ""))
        else:
            corps = (f"{pas_lieu} : je dois l’annuler et je vous prie de m’en excuser."
                     + (f" Je vous propose une nouvelle date {promesse}." if promesse else ""))
        return "\n\n".join([pieces._salut(maison), corps, pieces._signature(agent)])
    sinon = ("Ce moment vous convient-il ? Sinon, dites-moi celui qui vous arrange : je ne confirme rien aux visiteurs "
             "avant votre accord.")
    ancien = _ancien(visite, "vendeur")
    if ancien:
        avant, apres = _moment(ancien, maintenant), _moment(visite.creneau, maintenant)
        if visite.deplacee_par == "vendeur":
            corps = (f"Comme vous me l’avez demandé, je déplace la visite prévue {avant}. Je propose aux visiteurs "
                     f"{apres} : dites-moi si ce moment vous convient toujours, je ne leur confirme rien avant.")
        elif visite.deplacee_par == "visiteur":
            corps = f"Les visiteurs me demandent de déplacer la visite prévue {avant}. Je vous propose {apres}. {sinon}"
        else:
            corps = (f"Pardon pour ce changement : je dois déplacer la visite prévue {avant}. "
                     f"Je vous propose {apres}. {sinon}")
        corps += (f"\n\nLa visite durera environ {_duree(visite)} et je la conduis du début à la fin. Je vous écris leur "
                  f"retour {_retour_promis(visite)}. {_acces(visite, suivante=True, report=True)}")
        return "\n\n".join([pieces._salut(maison), corps, pieces._signature(agent)])
    qui = "Des acheteurs qui ont déjà vu votre maison souhaitent revenir" if rang(visite) > 1 else \
        "Des acheteurs souhaitent visiter votre maison"
    corps = f"{qui}. Je vous propose {_moment(visite.creneau, maintenant)}. {sinon}"
    if _deja_recu(visite):
        corps += (f"\n\nComme les autres fois, je conduis la visite (environ {_duree(visite)}), je referme tout "
                  f"derrière moi et je vous écris leur retour {_retour_promis(visite)}. {_acces(visite, suivante=True)}")
    else:
        corps += (f"\n\nLa visite dure environ {_duree(visite)} et je la conduis du début à la fin : je ne laisse jamais "
                  "les visiteurs seuls et je referme tout derrière moi. Le plus simple est de me laisser la maison ce "
                  f"temps-là : les acheteurs parlent plus librement. Si vous préférez rester, c’est très bien aussi. "
                  f"{_acces(visite)} Rien de particulier à préparer : les volets ouverts et les pièces éclairées suffisent."
                  f"\n\nJe vous écris leur retour {_retour_promis(visite)}.")
    return "\n\n".join([pieces._salut(maison), corps, pieces._signature(agent)])


def message_de_confirmation(visite, agent=None, maintenant=None):
    """Au vendeur, une fois que les visiteurs ont confirmé : il sait que la visite a bien lieu."""
    if not pieces.vendeurs(visite.maison) or visite.annulee_le or not visite.confirmee_le:
        return ""
    consignes = (visite.maison.consignes_visite or "").strip()
    acces = (f"Pour l’accès, j’ai bien noté : « {consignes} ». Je referme tout en partant." if consignes else
             "Serez-vous présent ? Sinon, dites-moi comment me laisser la clé.")
    corps = (f"Merci pour votre accord. Les visiteurs ont confirmé : je serai chez vous "
             f"{_moment(visite.creneau, maintenant)}, pour environ {_duree(visite)}. {acces}")
    return "\n\n".join([pieces._salut(visite.maison), corps, pieces._signature(agent)])


def rappel_a_faire(visite, maintenant=None):
    """La veille (ou le jour même) d'une visite confirmée un jour d'avant : un mot à chacun évite les oublis."""
    maintenant = maintenant or timezone.now()
    if visite.annulee_le or visite.rappele_le or not visite.confirmee_le or visite.creneau <= maintenant:
        return False
    aujourd_hui = timezone.localdate(maintenant)
    return (timezone.localdate(visite.creneau) - aujourd_hui).days <= 1 and timezone.localdate(visite.confirmee_le) < aujourd_hui


def messages_de_rappel(visite, agent=None, maintenant=None):
    """Les deux mots de la veille : au vendeur (avec ses consignes de clé), au visiteur."""
    visiteur, quand = _visiteur(visite), _moment(visite.creneau, maintenant)
    consignes = (visite.maison.consignes_visite or "").strip()
    acces = (f" Pour l’accès, je fais comme prévu : « {consignes} »." if consignes else
             " Si vous n’êtes pas là, dites-moi comment me laisser la clé.")
    au_vendeur = "\n\n".join([pieces._salut(visite.maison),
                              f"Un mot pour vous rappeler la visite {_de_moment(visite.creneau, maintenant)}, comme "
                              f"convenu.{acces}", pieces._signature(agent)]) if pieces.vendeurs(visite.maison) else ""
    au_visiteur = "\n\n".join([_salut(visiteur),
                               f"Je vous attends {quand} : {_adresse(visite.maison)}. En cas d’empêchement, un simple "
                               "message suffit.", pieces._signature(agent)]) if visiteur else ""
    return au_vendeur, au_visiteur


PHRASE_DIAGNOSTICS = "J’ai reçu les diagnostics de la maison, dont l’état des risques. "


def texte_du_bon(visite, diagnostics=None):
    """La reconnaissance de visite, à faire approuver par écrit avant d'entrer. Projet de texte : à relire par l'avocat."""
    visiteur, maison = _visiteur(visite), visite.maison
    if visiteur is None:
        return ""
    annonce, reference = _annonce(maison), _reference(maison)
    qui = {"Madame": "Je soussignée", "Monsieur": "Je soussigné"}.get(visiteur.civilite, "Je soussigné(e)")
    avec = f", accompagné{'e' if visiteur.civilite == 'Madame' else ''} de {visite.accompagne}" if visite.accompagne else ""
    jour = timezone.localdate(visite.creneau)
    mandat = (f" (mandat de vente n° {annonce.mandat.numero} confié par le propriétaire)"
              if annonce and annonce.mandat.numero else "")
    prix = f", présentée au prix de {annonces._milliers(annonce.prix_affiche)} €" if annonce and annonce.prix_affiche else ""
    verbe = "reconnais avoir visité" if _passee(visite) else "reconnais visiter"
    return (f"{qui} {visiteur}{avec}, {verbe} le {pieces._jour_long(jour)} {jour.year}, avec {_agence()}{mandat}, "
            f"la maison située {_adresse(maison)}" + (f" (référence {reference})" if reference else "") + prix + ". "
            + (PHRASE_DIAGNOSTICS if (_diagnostics_remis(visite) if diagnostics is None else diagnostics) else "")
            + "Cette visite ne m’engage pas à acheter. Mon nom n’est communiqué au vendeur que si je fais une offre, "
            "ou si l’agence doit prouver qu’elle m’a présenté cette maison.")


def message_du_bon(visite, agent=None):
    """La reconnaissance seule : pour un visiteur qui a confirmé de vive voix, ou pour la rattraper après coup."""
    visiteur = _visiteur(visite)
    if visiteur is None or visite.annulee_le:
        return ""
    # Une fois partie, c'est le texte gardé qui se relit ; sinon, celui du jour.
    garde = visite.bon_texte and (visite.bon_de_visite_signe_le or (visite.bon_envoye_le and not bon_a_renvoyer(visite)))
    le_texte = visite.bon_texte if garde else texte_du_bon(visite)
    return "\n\n".join([
        _salut(visiteur),
        "Voici la reconnaissance de visite. Elle prouve que c’est l’agence qui vous a présenté cette maison : "
        "si vous achetez cette maison, ce sera par notre intermédiaire. Elle ne vous coûte rien et ne vous oblige pas à "
        "acheter. Si vous êtes d’accord, répondez « Lu et approuvé » : votre réponse ne porte que sur ce texte."
        + (VERIFIER_DIAGNOSTICS if PHRASE_DIAGNOSTICS in le_texte else "") + " Une question avant d’approuver ? Appelez-moi.",
        TITRE_DU_BON + "\n" + le_texte,
        pieces._signature(agent)])


def bon_a_renvoyer(visite):
    """Vrai si la fiche a changé depuis l'envoi (nom, accompagnant, prix) : ce que le visiteur a lu n'est plus le texte du jour.

    La phrase sur les diagnostics ne compte pas : remis après l'envoi, ils ne changent pas ce qu'il a déjà lu.
    """
    if not (visite.bon_envoye_le and not visite.bon_de_visite_signe_le and visite.bon_texte):
        return False
    du_jour = texte_du_bon(visite, diagnostics=PHRASE_DIAGNOSTICS in visite.bon_texte)
    # Avant ou après la visite, seul le temps du verbe change : ce n'est pas un changement de la fiche.
    meme = lambda texte: texte.replace("reconnais avoir visité", "reconnais visiter")
    return meme(visite.bon_texte) != meme(du_jour)


def _rappel(visite):
    return f"{pieces._jour_long(timezone.localdate(visite.rappel_le))}" if visite.rappel_le else ""


def freins_dits(visite):
    return [FREINS[cle] for cle in (visite.freins or "").split(",") if cle in FREINS]


def _lettres(texte):
    return annonces._sans_accent(texte or "").lower()


def a_taire_dit(visite, texte):
    """Ce que le visiteur a demandé de taire ne s'écrit pas au vendeur, même repris mot pour mot par mégarde."""
    serre = annonces._mots(visite.a_taire)  # sans ponctuation ni apostrophes : « l'appartement » ou « l’appartement »
    if len(serre) >= 5 and f" {serre} " in f" {annonces._mots(texte)} ":
        return f"Les visiteurs ont demandé de ne pas transmettre « {visite.a_taire.strip()} » : retirez-le de ce texte."
    return ""


def alerte_du_retour(visite, texte, connus=frozenset()):
    """Ce que le vendeur lira ne doit nommer ni le visiteur ni ceux qui l'accompagnent : nom, prénom, téléphone, courriel.

    Un nom est reconnu avec ou sans accents, en majuscules, au pluriel. Un prénom, un nom très court ou un nom qui est
    aussi un mot courant (« Petit », « Pierre ») n'est arrêté que s'il est écrit avec sa majuscule.
    """
    import re
    visiteur = _visiteur(visite)
    if visiteur is None:
        return ""
    partout, en_majuscule = set(), set()

    def ajouter(mot, sur=False):
        mot = _lettres(mot)
        if len(mot) < 2 or mot in PAS_DES_NOMS:
            return
        (partout if sur and len(mot) >= 4 and mot not in MOTS_COURANTS else en_majuscule).add(mot)

    mots_du_nom = re.findall(r"[^\W\d_]+", visiteur.nom or "")
    for mot in mots_du_nom:
        ajouter(mot, sur=len(mots_du_nom) == 1)
    if len(mots_du_nom) > 1:  # « de la Tour » écrit « Delatour »
        ajouter("".join(mots_du_nom), sur=True)
        en_majuscule.discard("de"), en_majuscule.discard("la"), en_majuscule.discard("le")
    for mot in re.findall(r"[^\W\d_]+", visiteur.prenom or ""):
        ajouter(mot)
    for source in (visite.accompagne, visiteur.conjoint):
        for mot in re.findall(r"[^\W\d_]+", source or ""):
            if mot[:1].isupper():
                ajouter(mot, sur=len(mot) >= 5)
    for trouve in re.finditer(r"[^\W\d_]+", texte):
        mot = trouve.group(0)
        formes = {_lettres(mot)}
        formes |= {forme[:-1] for forme in formes if len(forme) > 2 and forme[-1] in "sx"}
        if formes & connus:  # un mot que le logiciel écrit lui-même : arrêté seulement avec une majuscule en pleine phrase
            avant = texte[:trouve.start()].rstrip(" \t")
            debut = (not avant or avant[-1] in "!?…\n" or (
                avant[-1] == "." and not re.search(r"(?<![^\W\d_])(M|MM|Mr|Me|Mme|Mlle|Dr|Pr)\.$", avant)))
            if not mot[:1].isupper() or debut:
                continue
        if formes & partout or (mot[:1].isupper() and formes & en_majuscule):
            return (f"Le vendeur ne doit pas lire le nom du visiteur ni de ceux qui l’accompagnent : retirez « {mot} » "
                    "de ce texte, ou tournez la phrase autrement.")
    chiffres = "".join(c for c in texte if c.isdigit())
    for numero in (visiteur.telephone, getattr(visiteur, "telephone_2", "")):
        fin = "".join(c for c in (numero or "") if c.isdigit())[-9:]
        if len(fin) >= 9 and fin in chiffres:
            return "Le vendeur ne doit pas lire le téléphone du visiteur : retirez-le de ce texte."
    recherche = visiteur.recherches.order_by("-pk").first()
    if recherche and recherche.budget_max:
        budget = int(recherche.budget_max)
        ecrits = [str(budget) in chiffres]
        if budget % 1000 == 0:  # « 950 k€ », « 950 mille », « 0,95 M€ »
            ecrits.append(re.search(rf"(?<!\d){budget // 1000}\s?(k\b|k€|mille)", texte, re.I))
            million = f"{budget / 1_000_000:.3f}".rstrip("0").rstrip(".")
            ecrits.append(re.search(rf"(?<!\d){million.replace('.', '[.,]')}\s?(m\b|m€|million)", texte, re.I))
        if any(ecrits):
            return "Le vendeur ne doit pas lire le budget du visiteur : retirez-le de ce texte."
    serre = "".join(texte.lower().split())
    if visiteur.courriel and "".join(visiteur.courriel.lower().split()) in serre:
        return "Le vendeur ne doit pas lire le courriel du visiteur : retirez-le de ce texte."
    return ""


def retour_en_retard(visite, maintenant=None):
    """Le retour est promis au vendeur pour le lendemain ouvré : au-delà, c'est un retard."""
    return (maintenant or timezone.now()) > jour_ouvre_suivant(visite.creneau).replace(hour=23, minute=59)


def message_du_retour(visite, agent=None):
    """Le retour de la visite, pour le vendeur : ce que l'agent a écrit pour lui, l'intérêt, le prix, les freins, la suite."""
    if not visite.retour_saisi_le or visite.annulee_le or not pieces.vendeurs(visite.maison):
        return ""
    jour = pieces._jour_long(timezone.localdate(visite.creneau))
    quoi = "La seconde visite" if rang(visite) == 2 else ("La nouvelle visite" if rang(visite) > 2 else "La visite")
    corps = f"{quoi} de {jour} a eu lieu. Voici ce que j’en retiens :\n{visite.retour}"
    avis = [morceau for morceau in (
        {"fort": "sont très intéressés", "moyen": "sont moyennement intéressés",
         "faible": "sont peu intéressés"}.get(visite.interet, ""),
        {"correct": "trouvent le prix correct", "cher": "trouvent le prix élevé",
         "bas": "trouvent le prix bas"}.get(visite.avis_prix, "")) if morceau]
    interet = f"Ils {' et '.join(avis)}." if avis else ""
    prix = ""
    freins = freins_dits(visite)
    frein = (f"Ce qui les {'a arrêtés' if visite.suite == 'sans_suite' else 'fait hésiter'} : {pieces._liste(freins)}."
             if freins else "")
    quand = _rappel(visite)
    suite = {"seconde_visite": f"Ils souhaitent revenir : je les rappelle {quand} pour voir quand ils peuvent, et je vous "
                               "propose le moment avant de le leur confirmer.",
             "relance": f"Je les rappelle {quand} et je vous écris ensuite, quelle que soit leur réponse.",
             "offre": f"Ils réfléchissent à une offre : je les appelle {quand} et je vous appelle aussitôt après.",
             "sans_suite": "Ils ne donnent pas suite. Cela ne change rien pour les autres visites."}.get(visite.suite, "")
    fin = " ".join(morceau for morceau in (interet, prix, frein, suite) if morceau)
    if fin:
        corps += "\n\n" + fin
    return "\n\n".join([pieces._salut(visite.maison), corps, pieces._signature(agent)])


def message_de_merci(visite, agent=None):
    """Après la visite, pour le visiteur : merci, ce qui est dit au vendeur, et ce qui a été convenu."""
    visiteur = _visiteur(visite)
    if visiteur is None or not visite.retour_saisi_le or visite.annulee_le:
        return ""
    transmis = ("vos remarques sur la maison, votre avis sur le prix et ce qui vous a fait renoncer"
                if visite.suite == "sans_suite" else
                "un résumé de vos remarques, votre intérêt, votre avis sur le prix, ce qui vous fait hésiter et la suite "
                "que vous envisagez")
    corps = (f"Merci pour votre visite de la maison {_de(visite.maison.commune)}. Je transmets au vendeur {transmis}, "
             "sans votre nom ni votre budget.")
    if not visite.vendeur_informe_le:  # tant que rien n'est parti chez le vendeur, un point peut encore rester ici
        corps += " Si vous préférez que je garde un point pour moi, dites-le-moi : je ne le transmettrai pas."
    financement, quand = financement_de(visiteur), _rappel(visite)
    rappel = f"Je vous rappelle {quand}" if quand else "Je vous rappelle"
    libre = " ; si vous préférez m’écrire, ou que je ne rappelle pas, dites-le-moi d’un mot."
    if visite.suite == "seconde_visite":
        suite = f"{rappel} pour fixer votre prochaine visite{libre}"
        if not (financement and financement.verifie_le):
            suite += ("\n\nAvant une seconde visite, l’agence demande à voir une attestation de votre banque ou de votre "
                      "courtier (une simple lettre, sans montant détaillé). Vous me la montrez, je n’en garde pas de "
                      "copie. Si cela vous pose une difficulté, parlons-en.")
    elif visite.suite == "relance":
        suite = f"Prenez le temps d’en parler. {rappel}, comme convenu{libre}"
    elif visite.suite == "offre":
        suite = (f"Vous envisagez une offre : je vous appelle {quand} pour vous expliquer comment la présenter au "
                 "vendeur ; si vous préférez m’écrire, dites-le-moi d’un mot. Rien ne vous engage d’ici là.")
    elif visite.suite == "sans_suite":
        suite = "J’ai bien noté que cette maison ne vous convient pas." + (
            " Je vous préviens dès qu’une maison plus proche de votre recherche entre chez nous ; répondez STOP si "
            "vous préférez que j’arrête."
            if accepte_les_messages(visiteur) else " Rappelez-moi quand vous voulez si votre recherche évolue.")
    else:
        suite = "Si vous avez une question, ou si vous souhaitez la revoir, répondez simplement à ce message."
    return "\n\n".join([_salut(visiteur), corps + "\n\n" + suite, pieces._signature(agent)])


def dossier_du_visiteur(maison, cle="dpe"):
    """Vrai si ce diagnostic est reçu (par défaut la performance énergétique) : il y a quelque chose à joindre."""
    return any(l["fait"] and l["piece"] and l["ligne"].cle == cle for l in pieces.lignes(maison))


# Noter ce qui est parti

def _ouverte(visite, maintenant, a_venir=True):
    if visite.annulee_le:
        raise ValidationError("Cette visite est annulée.")
    if visite.retour_saisi_le:
        raise ValidationError("Le retour de cette visite est déjà saisi.")
    if a_venir and _passee(visite, maintenant):
        raise ValidationError("Le moment de cette visite est passé : saisissez son retour, ou notez qu’elle n’a pas eu lieu.")
    if a_venir:
        raison = annonce_visitable(visite.maison)[1]
        if raison:
            raise ValidationError(f"{raison} Prévenez ceux qui savaient, puis annulez cette visite.")


def _accord_d_abord(visite):
    if not visite.vendeur_d_accord_le:
        raise ValidationError("Attendez l’accord du vendeur : rien ne part au visiteur avant son oui.")


@transaction.atomic
def empreinte(visite):
    """La signature courte du texte de la reconnaissance tel qu'il s'affiche : pour garder ce qui est parti, pas ce qui a changé depuis."""
    import hashlib
    return hashlib.sha256(texte_du_bon(visite).encode()).hexdigest()[:16]


@transaction.atomic
def noter(visite, auteur, quoi, comment="", reponse="", maintenant=None, vu=None):
    """Un geste de l'agent : « c'est envoyé au vendeur », « le vendeur est d'accord », « il a répondu Lu et approuvé »…

    « vu » est l'empreinte du texte que l'écran affichait quand l'agent l'a envoyé : s'il a changé entre-temps
    (diagnostics notés, prix, accompagnant), le geste est refusé, pour que le texte gardé soit bien celui qui est parti.
    """
    maintenant = maintenant or timezone.now()
    visite = Visite.objects.select_for_update().get(pk=visite.pk)
    if quoi in ("visiteur", "bon_envoye") and vu is not None and not visite.bon_de_visite_signe_le and vu != empreinte(visite):
        raise ValidationError("Le texte a changé depuis l’affichage : relisez le message ci-dessous, renvoyez-le, "
                              "puis notez l’envoi.")
    if quoi == "vendeur":
        _ouverte(visite, maintenant)
        visite.vendeur_prevenu_le, visite.connu_vendeur = maintenant, visite.creneau
    elif quoi == "accord":
        _ouverte(visite, maintenant)
        if not visite.vendeur_prevenu_le:
            visite.vendeur_prevenu_le = maintenant  # il a dit oui de vive voix : il connaît donc le moment
        visite.vendeur_d_accord_le, visite.connu_vendeur = maintenant, visite.creneau
    elif quoi == "visiteur":
        _ouverte(visite, maintenant)
        _accord_d_abord(visite)
        visite.visiteur_prevenu_le, visite.connu_visiteur = maintenant, visite.creneau
        visite.adresse_ecrite_le = visite.adresse_ecrite_le or maintenant  # son message porte l'adresse
        if not visite.bon_de_visite_signe_le:
            # Le texte est gardé tel qu'il est parti : c'est lui qui sera approuvé, pas une version d'après.
            visite.bon_envoye_le, visite.bon_texte = maintenant, texte_du_bon(visite)
    elif quoi == "confirmer":
        _ouverte(visite, maintenant)
        _accord_d_abord(visite)
        if not visite.visiteur_prevenu_le:
            visite.visiteur_prevenu_le = maintenant  # il a confirmé de vive voix : il connaît donc le rendez-vous
        visite.confirmee_le, visite.connu_visiteur = maintenant, visite.creneau
    elif quoi == "bon_envoye":
        if visite.annulee_le:
            raise ValidationError("Cette visite est annulée.")
        a_venir = not _passee(visite, maintenant)
        if a_venir:
            _ouverte(visite, maintenant)
            _accord_d_abord(visite)
        if _visiteur(visite) is None:
            raise ValidationError("Cette visite n’a pas de visiteur.")
        if not visite.bon_de_visite_signe_le:
            visite.bon_envoye_le, visite.bon_texte = maintenant, texte_du_bon(visite)
        if a_venir:  # le texte porte le jour : celui qui le reçoit connaît donc le rendez-vous
            visite.visiteur_prevenu_le = visite.visiteur_prevenu_le or maintenant
            visite.connu_visiteur = visite.creneau
    elif quoi == "diagnostics":
        if visite.annulee_le:
            raise ValidationError("Cette visite est annulée.")
        if not _passee(visite, maintenant):  # c'est un envoi au visiteur : après le oui du vendeur, maison visitable
            _ouverte(visite, maintenant)
            _accord_d_abord(visite)
        if _visiteur(visite) is None:
            raise ValidationError("Cette visite n’a pas de visiteur.")
        if not diagnostics_prets(visite.maison):
            raise ValidationError("Il n’y a pas encore de dossier à remettre. Il manque : "
                                  + ", ".join(n[0].lower() + n[1:] for n in diagnostics_manquants(visite.maison)) + ".")
        visite.diagnostics_remis_le = visite.diagnostics_remis_le or maintenant
    elif quoi == "bon":
        if visite.annulee_le:
            raise ValidationError("Cette visite est annulée.")
        if _visiteur(visite) is None:
            raise ValidationError("Cette visite n’a pas de visiteur.")
        if visite.bon_de_visite_signe_le:
            raise ValidationError("La reconnaissance de visite est déjà approuvée : elle ne se remplace pas.")
        if comment not in ("par SMS", "par courriel", "sur place"):
            raise ValidationError("Indiquez comment le visiteur a approuvé : par SMS, par courriel ou sur place.")
        if not reponse.strip():
            raise ValidationError("Recopiez sa réponse, mot pour mot.")
        a_venir = not _passee(visite, maintenant)
        if a_venir:
            _ouverte(visite, maintenant)
            _accord_d_abord(visite)
        if comment == "sur place":
            if timezone.localdate(visite.creneau) > timezone.localdate(maintenant):
                raise ValidationError("« Sur place » se note le jour de la visite, pas avant.")
            visite.bon_texte = texte_du_bon(visite)  # lu sur le téléphone de l'agent : c'est le texte du jour
        elif not (visite.bon_envoye_le and visite.bon_texte):
            # Ce qui est approuvé, c'est le texte parti : sans envoi noté, on ne sait pas ce qu'il a lu.
            raise ValidationError("Notez d’abord que la reconnaissance de visite est partie : c’est le texte envoyé "
                                  "qui est approuvé.")
        elif bon_a_renvoyer(visite):
            raise ValidationError("La fiche a changé depuis l’envoi (nom, accompagnant ou prix) : renvoyez le message "
                                  "au visiteur, puis notez sa nouvelle réponse.")
        visite.bon_envoye_le = visite.bon_envoye_le or maintenant
        visite.bon_de_visite_signe_le, visite.bon_comment = maintenant, comment
        visite.bon_reponse = reponse.strip()[:200]
        if a_venir and not visite.confirmee_le:  # « Lu et approuvé » vaut confirmation de sa venue
            visite.visiteur_prevenu_le = visite.visiteur_prevenu_le or maintenant
            visite.confirmee_le, visite.connu_visiteur = maintenant, visite.creneau
    elif quoi == "vendeur_confirme":
        _ouverte(visite, maintenant)
        if not visite.confirmee_le:
            raise ValidationError("Le visiteur n’a pas encore confirmé.")
        visite.vendeur_confirme_le = visite.vendeur_confirme_le or maintenant
    elif quoi == "rappel":
        _ouverte(visite, maintenant)
        if not visite.confirmee_le:
            raise ValidationError("Le visiteur n’a pas encore confirmé.")
        visite.rappele_le = visite.rappele_le or maintenant
    elif quoi == "annulation":
        if not visite.annulee_le:
            raise ValidationError("Cette visite n’est pas annulée.")
        visite.annulation_dite_le = visite.annulation_dite_le or maintenant
    elif quoi == "retour":
        if not visite.retour_saisi_le:
            raise ValidationError("Saisissez d’abord le retour de la visite.")
        refus = alerte_du_retour(visite, visite.retour)  # la fiche a pu être corrigée depuis la saisie
        if refus and not visite.vendeur_informe_le:
            raise ValidationError(refus + " Corrigez le retour avant de l’envoyer.")
        visite.vendeur_informe_le = visite.vendeur_informe_le or maintenant
    elif quoi == "merci":
        if not visite.retour_saisi_le:
            raise ValidationError("Saisissez d’abord le retour de la visite.")
        visite.visiteur_remercie_le = visite.visiteur_remercie_le or maintenant
    else:
        return None
    visite.save()
    Journal.objects.create(auteur=auteur, par_ia=False, action=f"visite : {quoi} noté", objet=f"Visite {visite.pk}",
                           detail=str(visite.maison))
    return visite


@transaction.atomic
def noter_le_financement(personne, auteur, type_, apport="", justificatif=""):
    """Sur place, en trois champs : comment il finance, son apport, et le justificatif vu (jamais gardé)."""
    from . import estimer
    from .models import Financement
    if type_ not in Financement.Type.values:
        raise ValidationError("Choisissez comment l’achat est financé.")
    montant = estimer.somme(apport, "L’apport")
    from .parcours import prendre_en_charge
    prendre_en_charge(personne, auteur)
    financement = financement_de(personne)
    if financement is None or financement.type != type_:
        financement = Financement(personne=personne, type=type_)
    financement.apport = montant
    justificatif = justificatif.strip()[:80]
    if justificatif and justificatif != financement.piece_type:
        financement.piece_type, financement.piece_date = justificatif, timezone.localdate()
        financement.verifie_par, financement.verifie_le = auteur, timezone.now()
    financement.save()
    recherche = personne.recherches.order_by("-pk").first()
    if recherche and recherche.etat == Recherche.Etat.NOUVEAU:
        recherche.etat = Recherche.Etat.DECLARE
        recherche.save(update_fields=["etat"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="financement noté", objet=f"Personne {personne.pk}",
                           detail=financement.get_type_display() + (" · justificatif vu" if financement.verifie_le else ""))
    return financement


@transaction.atomic
def deplacer(visite, auteur, quand, par="", duree=None, maintenant=None):
    """Nouveau créneau : mêmes règles de moment qu'à la création, et tout est à redire à ceux qui savaient."""
    maintenant = maintenant or timezone.now()
    visite = Visite.objects.select_for_update().get(pk=visite.pk)
    _ouverte(visite, maintenant)
    if par not in QUI_DEPLACE:
        raise ValidationError("Indiquez qui demande ce report : le visiteur, le vendeur ou l’agence.")
    duree = duree or visite.duree
    refus = refus_de_programmer(visite.maison, _visiteur(visite) or Personne(), quand, auteur, sauf=visite,
                                maintenant=maintenant, duree=duree)
    if refus:
        raise ValidationError(refus)
    if quand == visite.creneau and duree == visite.duree:
        raise ValidationError("C’est déjà le moment prévu.")
    if quand == visite.creneau and visite.connu_vendeur:
        raise ValidationError("Le vendeur a déjà reçu la durée de cette visite : pour la changer, déplacez aussi la "
                              "visite, même de peu. Il recevra le nouveau moment et la nouvelle durée.")
    if par != visite.deplacee_par and visite.deplacee_par and (_ancien(visite, "vendeur") or _ancien(visite, "visiteur")):
        par = "agence"  # un report pas encore redit, demandé par un autre : on n'attribue le changement à personne
    autre_jour = timezone.localdate(quand) != timezone.localdate(visite.creneau)
    autre_moment = quand != visite.creneau
    visite.duree = duree
    if autre_moment:
        # Chacun garde en mémoire le dernier moment qu'on lui a réellement dit : c'est celui-là qu'il lira « déplacé ».
        visite.creneau, visite.deplacee_par = quand, par
        visite.confirmee_le = visite.vendeur_prevenu_le = visite.vendeur_d_accord_le = visite.visiteur_prevenu_le = None
        visite.vendeur_confirme_le = visite.rappele_le = None
    # La reconnaissance de visite porte le jour : un autre jour, et elle est à refaire approuver.
    if autre_moment and (autre_jour or not visite.bon_de_visite_signe_le):
        if visite.bon_de_visite_signe_le:
            Journal.objects.create(auteur=auteur, par_ia=False, action="reconnaissance de visite à refaire",
                                   objet=f"Visite {visite.pk}",
                                   detail=f"approuvée {visite.bon_comment} : « {visite.bon_reponse} » ; le jour change")
        visite.bon_envoye_le = visite.bon_de_visite_signe_le = None
        visite.bon_comment = visite.bon_texte = visite.bon_reponse = ""
    visite.save()
    Journal.objects.create(auteur=auteur, par_ia=False, action="visite déplacée" if autre_moment else "durée de visite changée",
                           objet=f"Visite {visite.pk}", detail=str(visite.maison))
    return visite


def _savait(visite):
    """Qui a entendu parler de cette visite, à son moment actuel ou à un ancien."""
    return {"vendeur": bool(visite.connu_vendeur), "visiteur": bool(visite.connu_visiteur)}


@transaction.atomic
def annuler(visite, auteur, par="", motif="", maintenant=None):
    from .models import Tache
    from .parcours import QUI_ANNULE
    maintenant = maintenant or timezone.now()
    visite = Visite.objects.select_for_update().get(pk=visite.pk)
    _ouverte(visite, maintenant, a_venir=False)
    if par not in QUI_ANNULE:
        raise ValidationError("Indiquez qui annule : le visiteur, le vendeur ou l’agence.")
    passee = _passee(visite, maintenant)
    visitable = not annonce_visitable(visite.maison)[1]
    if motif not in MOTIFS_ANNULATION:
        motif = ""  # une liste fermée : rien de personnel n'est gardé
    if motif and motif not in MOTIFS_PAR[par]:
        raise ValidationError(f"« {motif} » ne va pas avec une annulation {QUI_ANNULE[par]} : choisissez un autre "
                              "motif, ou « Sans précision ».")
    if motif == "N’est pas venu" and not passee:
        raise ValidationError("« N’est pas venu » se note une fois l’heure de la visite passée.")
    if not visitable and par != "visiteur" and motif != "Erreur de saisie":
        motif = "Maison indisponible"  # ce qui sera écrit à chacun doit être vrai : la maison ne se visite plus
    visite.annulee_le, visite.annulee_par, visite.motif_annulation = maintenant, par, motif
    # Rien à redire à quelqu'un qui n'a jamais su qu'il y avait une visite.
    a_dire = [qui for qui, su in _savait(visite).items() if su and qui != par]
    visite.annulation_dite_le = None if a_dire else maintenant
    # Une nouvelle date n'est promise que si elle peut être tenue : la maison se visite, et personne n'a renoncé.
    # Quand c'est le vendeur qui annule, rien n'est promis au visiteur avant qu'il ait redit quand.
    promesse = (bool(a_dire) and visitable and par != "vendeur"
                and motif in ("", "Empêchement", "N’est pas venu"))
    visite.rappel_le = jour_ouvre_suivant(maintenant) if promesse else None
    visite.save()
    visiteur = _visiteur(visite)
    if promesse:
        qui = f"redonner une date à {visiteur}" if visiteur else "redonner une date"
        Tache.objects.create(titre=f"Visite annulée : {qui} et l’écrire au vendeur"[:200], pour_le=visite.rappel_le,
                             maison=visite.maison, personne=visiteur, genre="appel",
                             responsable=visite.responsable or auteur)
    elif par == "vendeur" and visitable and motif != "Maison indisponible" and visiteur and visite.connu_visiteur:
        Tache.objects.create(titre=f"Visite annulée par le vendeur : lui redemander quand, puis rappeler {visiteur}"[:200],
                             pour_le=jour_ouvre_suivant(maintenant), maison=visite.maison, personne=visiteur,
                             responsable=visite.responsable or auteur)
    Journal.objects.create(auteur=auteur, par_ia=False, action="visite annulée", objet=f"Visite {visite.pk}",
                           detail=f"{visite.maison} · {QUI_ANNULE[par]}")
    return visite


def annulation_a_dire(visite):
    """À qui il reste à dire que la visite n'a pas lieu : « vendeur », « visiteur », ou les deux."""
    if not visite.annulee_le or visite.annulation_dite_le:
        return []
    return [qui for qui, su in _savait(visite).items() if su and visite.annulee_par != qui]


def points(visite, maintenant=None):
    """Où en est la visite, point par point : ce qui est fait, ce qui reste, dans l'ordre où on le fait."""
    maintenant = maintenant or timezone.now()
    visiteur = _visiteur(visite)
    financement = financement_de(visiteur) if visiteur else None
    jour = lambda quand: pieces._jour_long(timezone.localdate(quand))
    liste = [
        {"cle": "vendeur", "nom": "Vendeur d’accord", "fait": bool(visite.vendeur_d_accord_le),
         "detail": f"Accord donné {jour(visite.vendeur_d_accord_le)}" if visite.vendeur_d_accord_le
         else ("Message parti, réponse attendue" if visite.vendeur_prevenu_le
               else ("Le nouveau moment est à lui proposer" if _ancien(visite, "vendeur")
                     else "Le moment lui est proposé, sans le nom du visiteur"))},
        {"cle": "visiteur", "nom": "Visiteur confirmé", "fait": bool(visite.confirmee_le),
         "detail": f"Confirmation reçue {jour(visite.confirmee_le)}" if visite.confirmee_le
         else ("Message parti, réponse attendue" if visite.visiteur_prevenu_le
               else ("Après le nouvel accord du vendeur" if _ancien(visite, "visiteur")
                     else "Après l’accord du vendeur : un seul message, à approuver"))},
        {"cle": "bon", "nom": "Reconnaissance de visite approuvée", "fait": bool(visite.bon_de_visite_signe_le),
         "detail": f"Approuvée {visite.bon_comment}, {jour(visite.bon_de_visite_signe_le)}" if visite.bon_de_visite_signe_le
         else ("Envoyée, réponse attendue avant d’entrer" if visite.bon_envoye_le
               else "Dans le même message : il répond « Lu et approuvé »")},
    ]
    if rang(visite) == 1:
        liste.append({"cle": "financement", "nom": "Financement déclaré", "fait": bool(financement),
                      "detail": (financement.get_type_display() + (" · justificatif vu" if financement.verifie_le else ""))
                      if financement else "À proposer sur place, sans obligation"})
    else:
        vu = bool(financement and financement.verifie_le)
        liste.append({"cle": "financement", "nom": "Justificatif de financement vu", "fait": vu,
                      "detail": f"{financement.piece_type}, vu {jour(financement.verifie_le)}" if vu
                      else (f"Passé outre : {visite.derogation}" if visite.derogation else "À voir avant cette visite")})
    return liste


def a_preparer(utilisateur, maintenant=None):
    """Pour la liste du jour : ce qui reste à dire avant chaque visite à venir, et les annulations à dire."""
    from .parcours import a_lui
    maintenant = maintenant or timezone.now()
    les_siennes = a_lui(Visite.objects.all(), utilisateur).select_related("maison").prefetch_related("visiteurs")
    demain_soir = timezone.localtime(maintenant).replace(hour=23, minute=59) + timedelta(days=1)
    hier = maintenant - timedelta(days=1)  # sans réponse depuis un jour : on relance
    lignes, visitables = [], {}
    for visite in les_siennes.filter(annulee_le__isnull=True, creneau__gt=maintenant).order_by("creneau"):
        proche = visite.creneau <= demain_soir
        if timezone.localdate(visite.creneau) == timezone.localdate(maintenant):
            continue  # le jour même, la visite est déjà dans « Dans la journée », avec son état : une seule ligne
        if visite.maison_id not in visitables:
            visitables[visite.maison_id] = not annonce_visitable(visite.maison)[1]
        if not visitables[visite.maison_id]:
            quoi = "À annuler : la maison ne se visite plus"
        elif not visite.vendeur_prevenu_le:
            quoi = "Vendeur à prévenir"
        elif not visite.vendeur_d_accord_le:
            quoi = "Accord du vendeur à obtenir" if proche or visite.vendeur_prevenu_le <= hier else ""
        elif not visite.visiteur_prevenu_le:
            quoi = "Visiteur à prévenir"
        elif not visite.confirmee_le:
            quoi = "Visiteur à faire confirmer" if proche or visite.visiteur_prevenu_le <= hier else ""
        elif not visite.vendeur_confirme_le:
            quoi = "Confirmation à dire au vendeur"
        elif rappel_a_faire(visite, maintenant):
            quoi = "Rappel de la veille"
        elif not visite.bon_de_visite_signe_le and proche:
            quoi = "Reconnaissance à faire approuver"
        else:
            quoi = ""
        if quoi:
            lignes.append({"visite": visite, "quoi": quoi})
    for visite in les_siennes.filter(annulee_le__isnull=False, annulation_dite_le__isnull=True).order_by("creneau"):
        qui = annulation_a_dire(visite)
        if qui:
            lignes.append({"visite": visite, "quoi": f"Annulée : {pieces._liste(qui)} à prévenir"})
    return lignes


def suites_a_dire(utilisateur, maintenant=None):
    """Les visites faites dont le vendeur n'a pas encore reçu le retour."""
    from .parcours import a_lui
    les_visites = list(a_lui(Visite.objects.filter(retour_saisi_le__isnull=False, vendeur_informe_le__isnull=True,
                                                   annulee_le__isnull=True, suite__gt=""), utilisateur)
                       .select_related("maison").prefetch_related("visiteurs").order_by("creneau"))
    for visite in les_visites:
        visite.en_retard = retour_en_retard(visite, maintenant)
    return les_visites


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
        elif Visite.objects.filter(maison=maison, visiteurs=personne, annulee_le__isnull=False).exists():
            etat, detail = "prevenu", "Visite annulée : à relancer"
        elif lien:
            etat, detail = "prevenu", f"Prévenu le {pieces._jour_long(timezone.localdate(lien.propose_le))}"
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
    compo = annonces.composition(maison)
    corps += f"\n\n{annonce.titre or 'Maison à ' + maison.commune}" + (f"\n{compo.capitalize()}." if compo else "")
    corps += "\n" + annonces.mentions_du_bien(annonce)[0]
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
    prix = annonce_visitable(maison)[0].prix_affiche
    if maison.proprietaires.filter(personne=recherche.personne).exists() or _correspond(recherche, maison, prix):
        raise ValidationError("Cette maison ne correspond pas à la recherche de cette personne.")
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
    if motif not in MOTIFS_ECART:  # une liste fermée : aucune remarque libre sur une personne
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


# Les autres rendez-vous de l'agent : une visite ne se programme pas à l'aveugle

def rendez_vous_genants(maison, auteur, quand, duree=45, responsable=None):
    """Les rendez-vous à heure fixe de l'agent (estimation, signature…) trop proches de ce moment.

    On compte une heure et demie pour chacun, plus le trajet. Ce n'est qu'un avertissement : l'agent sait mieux.
    """
    from .models import Tache
    if quand is None:
        return []
    from . import agenda
    responsable = responsable or maison.responsable or auteur
    fin, proches = quand + timedelta(minutes=duree or 45), []
    for tache in Tache.objects.filter(responsable=responsable, genre="rendez_vous", faite_le__isnull=True,
                                      pour_le__gt=quand - agenda.RENDEZ_VOUS, pour_le__lt=fin + timedelta(minutes=30)
                                      ).select_related("maison", "demande__maison", "personne").order_by("pour_le"):
        # le trajet : un quart d'heure dans la même commune, une demi-heure sinon ou quand le lieu n'est pas connu
        marge = agenda.trajet(maison.commune, agenda.commune_de(tache))
        if tache.pour_le < fin + marge and quand < tache.pour_le + agenda.SUR_PLACE + marge:
            proches.append(tache)
    return proches


def avertissement_d_agenda(genants):
    from . import agenda
    if not genants:
        return ""
    lignes = [f"« {tache.titre} » à {_heure(tache.pour_le)}" + (f" à {agenda.commune_de(tache)}" if agenda.commune_de(tache) else "")
              for tache in genants]
    return (f"Il y a déjà {pieces._liste(lignes)} : cette visite tombe trop près. Changez l’heure, ou appuyez de "
            "nouveau pour la garder.")


def deja_prevu(utilisateur, maintenant=None, sauf=None, nombre=8, sauf_rendez_vous=None):
    """Les prochaines visites et les prochains rendez-vous à heure fixe de l'agent, dans l'ordre : pour choisir un moment libre."""
    from .models import Tache
    from .parcours import a_lui
    maintenant = maintenant or timezone.now()
    lignes = []
    les_visites = a_lui(Visite.objects.filter(annulee_le__isnull=True, creneau__gte=maintenant), utilisateur)
    if sauf is not None:
        les_visites = les_visites.exclude(pk=sauf.pk)
    for visite in les_visites.select_related("maison").prefetch_related("visiteurs").order_by("creneau")[:nombre]:
        qui = " et ".join(str(p) for p in visite.visiteurs.all())
        lignes.append({"quand": visite.creneau, "quoi": f"Visite · {visite.maison.commune}", "qui": qui})
    from . import agenda
    les_rendez_vous = a_lui(Tache.objects.filter(genre="rendez_vous", faite_le__isnull=True, pour_le__gte=maintenant),
                            utilisateur)
    if sauf_rendez_vous is not None:  # celui qu'on déplace n'est pas « déjà prévu »
        les_rendez_vous = les_rendez_vous.exclude(pk=sauf_rendez_vous.pk)
    for tache in les_rendez_vous.select_related("maison", "demande__maison", "personne").order_by("pour_le")[:nombre]:
        lignes.append({"quand": tache.pour_le, "quoi": tache.titre, "qui": agenda.commune_de(tache)})
    return sorted(lignes, key=lambda ligne: ligne["quand"])[:nombre]
