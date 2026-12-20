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
    if tache.demande_id and tache.demande.maison_id:
        return tache.demande.maison
    contact = tache.contact
    if contact is None:
        return None
    demande = contact.demandes.filter(maison__isnull=False).select_related("maison").order_by("-recue_le").first()
    if demande:
        return demande.maison
    lien = contact.proprietes.select_related("maison").order_by("pk").first()
    return lien.maison if lien else None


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


def dernier_deplacement(tache):
    """La dernière fois que ce rendez-vous a changé de moment : (quand, de quel moment, qui l'a demandé), ou rien."""
    if not tache.pk:
        return None
    trace = Journal.objects.filter(action="rendez-vous déplacé", objet=f"Tâche {tache.pk}").order_by("-quand", "-pk").first()
    if trace is None:
        return None
    import re
    du = re.search(r"du (.+?) au ", trace.detail)
    par = "agence" if trace.detail.startswith("Par l’agence") else "client" if trace.detail.startswith("À sa demande") else ""
    return trace.quand, du.group(1) if du else "", par


def _messages_valables(tache, titre):
    """Les messages gardés qui redisent ce moment-là, écrits depuis le dernier déplacement et la dernière annulation."""
    import re
    contact = tache.contact
    if contact is None:
        return None
    dit = _dit(tache.pour_le)
    exact = re.compile(re.escape(dit) + r"(?! ?\d)")  # « à 10 h » ne vaut pas pour « à 10 h 30 »
    depuis = tache.pour_le - timedelta(days=300)  # le jour est écrit sans l'année : un message de l'an passé ne vaut pas
    deplace = dernier_deplacement(tache)
    if deplace:
        depuis = max(depuis, deplace[0])
    annule = Echange.objects.filter(personne=contact, canal="note", suite=ANNULE).order_by("-quand").first()
    if annule:
        depuis = max(depuis, annule.quand)
    for garde in Echange.objects.filter(personne=contact, canal=courriers.CANAL, texte__contains=dit, quand__gte=depuis,
                                        suite__startswith=titre).order_by("-quand")[:5]:
        if exact.search(garde.texte):
            return garde.quand
    return None


def _confirme(tache):
    """Le jour où ce moment a été confirmé par message à la personne, ou rien. Un déplacement remet tout à zéro."""
    return _messages_valables(tache, "Confirmer notre rendez-vous")


def _rappele(tache):
    return _messages_valables(tache, "Rappel de la veille")


def ou_en_est_le_message(tache, maintenant=None):
    """Ce qui a été écrit à la personne pour ce moment, et ce qu'il reste à lui écrire.

    La veille, on ne propose que le rappel : il vaut confirmation. Une personne représentée ne reçoit rien en direct.
    """
    maintenant = maintenant or timezone.now()
    contact = tache.contact
    if contact is None or tache.faite_le:
        return {}
    representant = courriers.represente_par(contact)
    if representant:
        return {"representant": representant}
    confirme_le, rappele_le = _confirme(tache), _rappele(tache)
    demain = timezone.localdate(tache.pour_le) == timezone.localdate(maintenant) + timedelta(days=1)
    return {"confirme_le": confirme_le, "rappele_le": rappele_le, "a_rappeler": demain and not rappele_le,
            "a_confirmer": not confirme_le and not rappele_le and not demain}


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
                ligne["message"] = ou_en_est_le_message(ligne["tache"], maintenant)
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
    """Le rendez-vous change de moment ou de lieu. Ce qui a été dit à la personne ne vaut plus : il faut le lui redire."""
    maintenant = maintenant or timezone.now()
    tache = Tache.objects.select_for_update().get(pk=tache.pk)
    if tache.genre != "rendez_vous" or tache.faite_le:
        raise ValidationError("Ce rendez-vous est déjà fait ou annulé : il ne se déplace plus.")
    if quand is None:
        raise ValidationError("Indiquez le jour et l’heure.")
    if lieu is not None and lieu.strip() != lieu_de(tache):
        tache.lieu = lieu.strip()[:200]
        tache.save(update_fields=["lieu"])
        Journal.objects.create(auteur=auteur, par_ia=False, action="rendez-vous : lieu changé", objet=f"Tâche {tache.pk}",
                               detail=f"{tache.titre} : {tache.lieu or 'lieu retiré'}"[:200])
    if quand == tache.pour_le:
        return tache
    if quand < maintenant:
        raise ValidationError("Ce moment est déjà passé : choisissez-en un autre.")
    if tache.contact is not None and par not in QUI:
        raise ValidationError("Indiquez qui demande ce changement : le message ne dit pas la même chose.")
    avant = tache.pour_le
    tache.pour_le = quand
    tache.save(update_fields=["pour_le"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="rendez-vous déplacé", objet=f"Tâche {tache.pk}",
                           detail=f"{QUI.get(par, 'déplacé').capitalize()} : du {_dit(avant)} au {_dit(quand)} ; "
                                  f"{tache.titre}"[:200])
    return tache


@transaction.atomic
def annuler(tache, auteur, par="", maintenant=None):
    """Le rendez-vous n'aura pas lieu : il sort de l'agenda, et l'historique de la personne garde qui l'a annulé."""
    maintenant = maintenant or timezone.now()
    tache = Tache.objects.select_for_update().get(pk=tache.pk)
    if tache.genre != "rendez_vous" or tache.faite_le:
        raise ValidationError("Ce rendez-vous est déjà fait ou annulé.")
    qui = QUI.get(par)
    if qui is None:
        raise ValidationError("Indiquez qui annule ce rendez-vous.")
    tache.faite_le = tache.annulee_le = maintenant
    tache.save(update_fields=["faite_le", "annulee_le"])
    contact = tache.contact
    if contact is not None:
        Echange.objects.create(personne=contact, maison=tache.maison, auteur=auteur, quand=maintenant, canal="note",
                               texte=f"Rendez-vous du {_dit(tache.pour_le)} annulé {qui}.", suite=ANNULE)
        if par == "agence":  # l'agence annule : c'est à elle de rappeler, et le rappel est porté par la liste
            Tache.objects.create(titre=f"Rappeler {contact} pour un nouveau rendez-vous"[:200], genre="appel",
                                 pour_le=rappel_au_plus_tard(maintenant), personne=contact, maison=tache.maison,
                                 responsable=tache.responsable or auteur)
    Journal.objects.create(auteur=auteur, par_ia=False, action="rendez-vous annulé", objet=f"Tâche {tache.pk}",
                           detail=f"{tache.titre}, {qui}"[:200])
    return tache
