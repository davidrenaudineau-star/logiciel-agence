"""L'agenda de l'agent : ses visites, ses rendez-vous à heure fixe et ce qu'il a à faire, semaine par semaine.

Rien n'est saisi deux fois : l'agenda relit les visites et les tâches du logiciel. Quand on pose un rendez-vous,
il dit ce qui est déjà prévu ce jour-là et prévient d'un moment trop proche, sans jamais bloquer : l'agent sait mieux.
"""
from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import courriers, pieces
from .horaires import est_ferie
from .models import Echange, Journal, Tache, Visite

SUR_PLACE = timedelta(minutes=90)  # un rendez-vous d'estimation ou de signature
RENDEZ_VOUS = SUR_PLACE + timedelta(minutes=30)  # avec le trajet le plus long compté
ANNULE = "Rendez-vous annulé"


def trajet(une, autre):
    """Le temps gardé entre deux lieux : un quart d'heure dans la même commune, une demi-heure sinon ou si l'on ne sait pas."""
    meme = une and autre and une.strip().casefold() == autre.strip().casefold()
    return timedelta(minutes=15 if meme else 30)


def maison_de(tache):
    """La maison où se tient le rendez-vous, quand le dossier ou la demande de la personne la donne."""
    if tache.maison_id:
        return tache.maison
    if tache.demande_id and tache.demande.maison_id and tache.demande.objet == "estimation":
        return tache.demande.maison
    contact = tache.contact
    if contact is None:
        return None
    # Sa maison à elle : celle dont elle est propriétaire, ou qu'elle a demandé à faire estimer. Jamais la maison
    # d'un autre qu'elle a seulement demandé à visiter : son adresse ne lui est pas donnée par un message de rendez-vous.
    lien = contact.proprietes.select_related("maison").order_by("pk").first()
    if lien:
        return lien.maison
    demande = contact.demandes.filter(maison__isnull=False, objet="estimation").select_related("maison").order_by(
        "recue_le", "pk").first()
    return demande.maison if demande else None


def lieu_de(tache):
    """Où se tient le rendez-vous : ce qui a été écrit, sinon l'adresse de la maison concernée."""
    if tache.lieu:
        return tache.lieu
    maison = maison_de(tache)
    return maison.lieu if maison else ""


def commune_de(tache):
    maison = maison_de(tache)
    if maison is None or (tache.lieu and tache.lieu != maison.lieu):
        return ""
    return maison.commune


def chez_la_personne(tache):
    """Vrai si le rendez-vous se tient chez la personne rencontrée : le message lui dit « chez vous »."""
    contact, maison = tache.contact, maison_de(tache)
    if contact is None or maison is None or (tache.lieu and tache.lieu != maison.lieu):
        return False
    return (maison.proprietaires.filter(personne=contact).exists()
            or maison.demandes.filter(personne=contact, objet="estimation").exists())


def lieu_ecrit(tache):
    """L'adresse telle que le message l'écrit à la personne, ou rien si le message ne la donne pas.

    L'adresse d'un dossier n'est écrite que si c'est chez elle, ou si l'agent a saisi le lieu lui-même.
    """
    if chez_la_personne(tache):
        maison = maison_de(tache)
        return f"{maison.adresse} à {maison.commune}" if maison.adresse and maison.commune else ""
    return tache.lieu


LOIN = 730  # jours : au-delà, l'agenda ne montre plus la semaine, donc on ne pose rien


def trop_loin(quand, maintenant=None):
    return quand is not None and quand > (maintenant or timezone.now()) + timedelta(days=LOIN)


def lieu_propose(personne=None, maison=None):
    """L'adresse proposée quand on pose un rendez-vous : celle du dossier, ou de la maison de la personne."""
    if maison is not None:
        return maison.lieu
    if personne is None:
        return ""
    return lieu_de(Tache(personne=personne))


def lundi_de(jour):
    return jour - timedelta(days=jour.weekday())


def _bornes(jour, jours=1):
    debut = timezone.make_aware(datetime(jour.year, jour.month, jour.day))
    return debut, debut + timedelta(days=jours)


def _les_visites(utilisateur):
    from .parcours import a_lui
    return a_lui(Visite.objects.filter(annulee_le__isnull=True), utilisateur).select_related(
        "maison", "responsable").prefetch_related("visiteurs")


def _les_taches(utilisateur):
    from .parcours import a_lui
    return a_lui(Tache.objects.select_related("demande__personne", "personne", "maison", "responsable"), utilisateur)


def _a(utilisateur, responsable):
    """Le prénom de celui qui y va, quand ce n'est pas celui qui regarde (le titulaire voit l'agenda de tous)."""
    if responsable is None or responsable.pk == utilisateur.pk:
        return ""
    return responsable.first_name or responsable.get_username()


def _de_la_visite(visite, utilisateur):
    qui = " et ".join(str(p) for p in visite.visiteurs.all())
    return {"genre": "visite", "quand": visite.creneau, "fin": visite.creneau + timedelta(minutes=visite.duree or 45),
            "commune": visite.maison.commune, "titre": f"Visite avec {qui}" if qui else "Visite",
            "lieu": visite.maison.lieu, "visite": visite, "a": _a(utilisateur, visite.responsable), "cle": f"v{visite.pk}"}


def _du_rendez_vous(tache, utilisateur):
    contact = tache.contact
    return {"genre": "rendez_vous", "quand": tache.pour_le, "fin": tache.pour_le + SUR_PLACE,
            "commune": commune_de(tache), "titre": tache.titre, "lieu": lieu_de(tache), "tache": tache,
            "personne": contact, "fait": bool(tache.faite_le), "annule": bool(tache.annulee_le),
            "a": _a(utilisateur, tache.responsable), "cle": f"t{tache.pk}"}


def _a_heure_fixe(utilisateur, debut, fin):
    """Les visites et les rendez-vous entre ces deux moments, dans l'ordre."""
    lignes = [_de_la_visite(v, utilisateur) for v in _les_visites(utilisateur).filter(creneau__gte=debut, creneau__lt=fin)]
    lignes += [_du_rendez_vous(t, utilisateur) for t in _les_taches(utilisateur).filter(
        genre="rendez_vous", pour_le__gte=debut, pour_le__lt=fin)]
    return sorted(lignes, key=lambda ligne: (ligne["quand"], ligne["cle"]))


def _meme_agent(une, autre):
    def agent(ligne):
        return (ligne.get("visite") or ligne.get("tache")).responsable_id
    return agent(une) == agent(autre)


def _serres(lignes):
    """Marque les moments trop proches l'un de l'autre pour le même agent : chacun dit avec quoi il se touche."""
    for rang, ligne in enumerate(lignes):
        if ligne.get("fait"):
            continue
        for autre in lignes[rang + 1:]:
            if autre.get("fait") or not _meme_agent(ligne, autre):
                continue
            if autre["quand"] < ligne["fin"] + trajet(ligne["commune"], autre["commune"]):
                ligne.setdefault("serre", f"Trop près de {_heure(autre['quand'])} : {autre['titre']}")
                autre.setdefault("serre", f"Trop près de {_heure(ligne['quand'])} : {ligne['titre']}")
    return lignes


def _heure(moment):
    local = timezone.localtime(moment)
    return f"{local.hour} h" + (f" {local.minute:02d}" if local.minute else "")


def _dit(moment):
    return f"{pieces._jour_long(timezone.localdate(moment))} à {_heure(moment)}"


def moment_connu(tache):
    """Le moment que la personne a lu ou entendu en dernier : l'actuel, sauf changement pas encore redit."""
    return tache.su_pour or tache.pour_le


def a_redire(tache):
    """Vrai si le moment ou le lieu a changé depuis ce que la personne sait : il faut le lui redire."""
    return tache.su_pour is not None


def _confirme(tache):
    """Le jour où le moment actuel a été écrit à la personne, ou rien. Tout changement non redit l'efface."""
    tache.refresh_from_db()
    return None if a_redire(tache) else tache.confirme_le


def _rappele(tache):
    tache.refresh_from_db()
    veille = timezone.localdate(tache.pour_le) - timedelta(days=1)
    if a_redire(tache) or not tache.rappele_le or timezone.localdate(tache.rappele_le) != veille:
        return None
    return tache.rappele_le


@transaction.atomic
def message_parti(personne, auteur, texte, cle, maintenant=None):
    """Un message de rendez-vous est parti : s'il cite bien le moment actuel, la personne le connaît désormais."""
    import re
    maintenant = maintenant or timezone.now()
    tache = courriers._rendez_vous(personne, auteur, maintenant)
    if tache is None:
        return None
    lu = (texte or "").replace("\u00a0", " ").replace("\u202f", " ")
    # « à 10 h » ne vaut pas pour « à 10 h 30 », et l'ancien moment cité (« notre rendez-vous du… ») ne confirme rien.
    if not re.search(r"(?<!rendez-vous du )" + re.escape(_dit(tache.pour_le)) + r"(?!\s*\d)", lu):
        return None
    ecrit = lieu_ecrit(tache)
    if ecrit and ecrit not in lu:  # un texte préparé avant un changement de lieu ne dit pas le bon endroit
        return None
    tache.su_pour, tache.su_lieu, tache.a_excuser = None, "", False
    if cle == "rendez_vous_veille":
        tache.rappele_le = maintenant
    else:
        tache.confirme_le = maintenant
    tache.save(update_fields=["su_pour", "su_lieu", "a_excuser", "confirme_le", "rappele_le"])
    return tache


def ou_en_est_le_message(tache, maintenant=None, utilisateur=None):
    """Ce qui a été écrit à la personne pour ce moment, et ce qu'il reste à lui écrire.

    Un changement se redit avant tout. La veille, un rendez-vous déjà confirmé se rappelle ; sinon il se confirme.
    Une personne représentée ne reçoit rien en direct ; on n'écrit qu'aux personnes qu'on suit, et qu'on peut joindre.
    """
    from .models import Personne
    from .parcours import a_lui
    maintenant = maintenant or timezone.now()
    contact = tache.contact
    if contact is None or tache.faite_le:
        return {}
    representant = courriers.represente_par(contact)
    if representant:
        return {"representant": representant}
    if utilisateur is not None and not a_lui(Personne.objects.filter(pk=contact.pk), utilisateur).exists():
        return {"suivie_par": (contact.responsable.first_name or contact.responsable.get_username())
                if contact.responsable_id else "un collègue"}
    if not (contact.telephone or contact.courriel):
        return {"sans_coordonnees": True}
    redire = a_redire(tache)
    confirme_le = None if redire else tache.confirme_le
    veille = timezone.localdate(tache.pour_le) - timedelta(days=1)
    rappele_le = tache.rappele_le if (not redire and tache.rappele_le
                                      and timezone.localdate(tache.rappele_le) == veille) else None
    demain = veille == timezone.localdate(maintenant)
    deja = confirme_le and timezone.localdate(confirme_le) < timezone.localdate(maintenant)
    return {"ecrire": True, "a_redire": redire, "confirme_le": confirme_le, "rappele_le": rappele_le,
            "a_rappeler": bool(demain and deja and not rappele_le),
            "a_confirmer": not confirme_le and not rappele_le}


def proche(tache, maintenant=None):
    """Vrai si le rendez-vous est aujourd'hui ou demain : un message peut ne pas être lu à temps, on appelle d'abord."""
    return timezone.localdate(tache.pour_le) <= timezone.localdate(maintenant or timezone.now()) + timedelta(days=1)


def semaine(utilisateur, lundi, maintenant=None):
    """Les sept jours de la semaine : pour chacun, ce qui est à heure fixe, puis ce qu'il y a à faire ce jour-là."""
    maintenant = maintenant or timezone.now()
    aujourd_hui = timezone.localdate(maintenant)
    debut, fin = _bornes(lundi, 7)
    fixes = _serres(_a_heure_fixe(utilisateur, debut, fin))
    a_faire = list(_les_taches(utilisateur).filter(faite_le__isnull=True, pour_le__gte=debut, pour_le__lt=fin)
                   .exclude(genre="rendez_vous").order_by("pour_le"))
    jours = []
    for rang in range(7):
        jour = lundi + timedelta(days=rang)
        lignes = [ligne for ligne in fixes if timezone.localdate(ligne["quand"]) == jour]
        for ligne in lignes:
            ligne["passe"] = ligne["fin"] < maintenant
            if ligne["genre"] == "rendez_vous" and not ligne["fait"] and not ligne["passe"] and ligne["personne"]:
                ligne["message"] = ou_en_est_le_message(ligne["tache"], maintenant, utilisateur)
            if ligne["genre"] == "visite":
                from .vues_visites import statut
                ligne["statut"] = statut(ligne["visite"], maintenant)
        jours.append({"jour": jour, "lignes": lignes, "ferie": est_ferie(jour), "aujourd_hui": jour == aujourd_hui,
                      "passe": jour < aujourd_hui, "repos": jour.weekday() == 6 or est_ferie(jour),
                      "taches": [t for t in a_faire if timezone.localdate(t.pour_le) == jour]})
    return jours


def deja_prevu(utilisateur, jour, sauf=None):
    """Ce qui est à heure fixe ce jour-là, pour choisir un moment libre. « sauf » : le rendez-vous qu'on déplace."""
    debut, fin = _bornes(jour)
    return [ligne for ligne in _a_heure_fixe(utilisateur, debut, fin)
            if not ligne.get("fait") and not (sauf is not None and ligne.get("tache") is not None
                                              and ligne["tache"].pk == sauf.pk)]


def genants(responsable, quand, sauf=None, commune=""):
    """Les visites et les rendez-vous du même agent trop proches de ce moment pour un rendez-vous d'une heure et demie."""
    if quand is None or responsable is None:
        return []
    fin, proches = quand + SUR_PLACE, []
    for visite in Visite.objects.filter(responsable=responsable, annulee_le__isnull=True,
                                        creneau__gt=quand - timedelta(hours=4), creneau__lt=fin + timedelta(minutes=30)
                                        ).select_related("maison").order_by("creneau"):
        marge = trajet(commune, visite.maison.commune)
        if visite.creneau < fin + marge and quand < visite.creneau + timedelta(minutes=visite.duree or 45) + marge:
            proches.append(f"une visite à {_heure(visite.creneau)} ({visite.maison.commune})")
    autres = Tache.objects.filter(responsable=responsable, genre="rendez_vous", faite_le__isnull=True,
                                  pour_le__gt=quand - RENDEZ_VOUS, pour_le__lt=quand + RENDEZ_VOUS
                                  ).select_related("maison", "demande__maison", "personne")
    if sauf is not None:
        autres = autres.exclude(pk=sauf.pk)
    for tache in autres.order_by("pour_le"):
        marge = trajet(commune, commune_de(tache))
        if tache.pour_le < fin + marge and quand < tache.pour_le + SUR_PLACE + marge:
            proches.append(f"« {tache.titre} » à {_heure(tache.pour_le)}")
    return proches


def avertissement(proches, hors=""):
    """Ce qui fait hésiter sur ce moment : un autre trop proche, un dimanche, un jour férié, une heure inhabituelle."""
    if not proches and not hors:
        return ""
    if not proches:
        return f"{hors} Si c’est bien voulu, appuyez de nouveau pour le garder."
    return (f"{hors} " if hors else "") + (
        f"Ce jour-là, il y a déjà {pieces._liste(proches)} : ce rendez-vous tombe trop près. Changez l’heure, ou "
        "appuyez de nouveau pour le garder.")


def hors_horaires(quand):
    """Un mot si le moment tombe un dimanche, un jour férié, tôt ou tard : pour éviter une erreur de saisie."""
    if quand is None:
        return ""
    local = timezone.localtime(quand)
    if est_ferie(local.date()):
        return "C’est un jour férié."
    if local.weekday() == 6:
        return "C’est un dimanche."
    if local.hour < 8 or local.hour >= 21:
        return f"C’est à {_heure(quand)}, hors des heures habituelles."
    return ""


QUI = {"client": "à sa demande", "agence": "par l’agence"}


def rappel_au_plus_tard(maintenant):
    """Le moment promis pour rappeler après une annulation : huit heures ouvrées plus tard, jamais un jour férié."""
    from .horaires import ajouter_heures_ouvrees
    instant = ajouter_heures_ouvrees(maintenant, 8)
    while est_ferie(timezone.localdate(instant)) or timezone.localtime(instant).weekday() == 6:
        instant += timedelta(days=1)
    return instant


@transaction.atomic
def deplacer(tache, auteur, quand, maintenant=None, par="", lieu=None):
    """Le rendez-vous change de moment ou de lieu. Ce que la personne sait ne vaut plus : il faut le lui redire."""
    maintenant = maintenant or timezone.now()
    tache = Tache.objects.select_for_update().get(pk=tache.pk)
    if tache.vente_id:
        raise ValidationError("Cette signature se déplace ou s’annule depuis l’écran de la vente : les deux y sont prévenus.")
    if tache.genre != "rendez_vous" or tache.faite_le:
        raise ValidationError("Ce rendez-vous est déjà fait ou annulé : il ne se déplace plus.")
    if quand is None:
        raise ValidationError("Indiquez le jour et l’heure.")
    su_pour, su_lieu = moment_connu(tache), (tache.su_lieu if a_redire(tache) else lieu_de(tache))
    change = False
    if lieu is not None and lieu.strip()[:200] != lieu_de(tache):
        tache.lieu, change = lieu.strip()[:200], True
        Journal.objects.create(auteur=auteur, par_ia=False, action="rendez-vous : lieu changé", objet=f"Tâche {tache.pk}",
                               detail=f"{tache.titre} : {tache.lieu or 'lieu retiré'}"[:200])
    if quand != tache.pour_le:
        if quand < maintenant:
            raise ValidationError("Ce moment est déjà passé : choisissez-en un autre.")
        if trop_loin(quand, maintenant):
            raise ValidationError("C’est dans plus de deux ans : vérifiez l’année.")
        if tache.contact is not None and par not in QUI:
            raise ValidationError("Indiquez qui demande ce changement : le message ne dit pas la même chose.")
        avant, tache.pour_le, change = tache.pour_le, quand, True
        tache.a_excuser = tache.a_excuser or par == "agence"
        Journal.objects.create(auteur=auteur, par_ia=False, action="rendez-vous déplacé", objet=f"Tâche {tache.pk}",
                               detail=f"{QUI.get(par, 'déplacé').capitalize()} : du {_dit(avant)} au {_dit(quand)} ; "
                                      f"{tache.titre}"[:200])
    if not change:
        return tache
    if tache.pour_le == su_pour and lieu_de(tache) == su_lieu:  # revenu à ce que la personne sait : rien à redire
        tache.su_pour, tache.su_lieu, tache.a_excuser = None, "", False
    else:
        tache.su_pour, tache.su_lieu = su_pour, su_lieu
    tache.save(update_fields=["pour_le", "lieu", "su_pour", "su_lieu", "a_excuser"])
    return tache


@transaction.atomic
def annuler(tache, auteur, par="", maintenant=None):
    """Le rendez-vous n'aura pas lieu : l'historique de la personne garde qui l'a annulé, pour le moment qu'elle connaît."""
    maintenant = maintenant or timezone.now()
    tache = Tache.objects.select_for_update().get(pk=tache.pk)
    if tache.vente_id:
        raise ValidationError("Cette signature se déplace ou s’annule depuis l’écran de la vente : les deux y sont prévenus.")
    if tache.genre != "rendez_vous" or tache.faite_le:
        raise ValidationError("Ce rendez-vous est déjà fait ou annulé.")
    qui = QUI.get(par)
    if qui is None:
        raise ValidationError("Indiquez qui annule ce rendez-vous.")
    passe = min(tache.pour_le, moment_connu(tache)) < maintenant
    tache.faite_le = tache.annulee_le = maintenant
    tache.save(update_fields=["faite_le", "annulee_le"])
    contact = tache.contact
    if contact is not None:
        # Un rendez-vous déjà passé qu'on note comme non tenu n'appelle ni excuse ni rappel promis.
        Echange.objects.create(personne=contact, maison=tache.maison, auteur=auteur, quand=maintenant, canal="note",
                               texte=f"Rendez-vous du {_dit(moment_connu(tache))} annulé {qui}.",
                               suite="Rendez-vous non tenu" if passe else ANNULE)
        rappel = Tache.objects.filter(personne=contact, genre="appel", faite_le__isnull=True,
                                      titre__endswith="pour un nouveau rendez-vous")
        if par == "agence" and not passe and not rappel.exists():
            # l'agence annule : c'est à elle de rappeler, et le rappel est porté par la liste (un seul par personne)
            Tache.objects.create(titre=f"Rappeler {contact} pour un nouveau rendez-vous"[:200], genre="appel",
                                 pour_le=rappel_au_plus_tard(maintenant), personne=contact, maison=tache.maison,
                                 responsable=tache.responsable or auteur)
    Journal.objects.create(auteur=auteur, par_ia=False, action="rendez-vous annulé", objet=f"Tâche {tache.pk}",
                           detail=f"{tache.titre}, {qui}"[:200])
    return tache
