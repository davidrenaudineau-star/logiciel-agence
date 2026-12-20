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

RENDEZ_VOUS = timedelta(minutes=105)  # une heure et demie sur place, un quart d'heure de trajet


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
    from .visites import _bloc
    qui = " et ".join(str(p) for p in visite.visiteurs.all())
    return {"genre": "visite", "quand": visite.creneau, "fin": visite.creneau + timedelta(minutes=visite.duree or 45),
            "bloc": visite.creneau + _bloc(visite.duree), "titre": f"Visite avec {qui}" if qui else "Visite",
            "lieu": visite.maison.lieu, "visite": visite, "a": _a(utilisateur, visite.responsable), "cle": f"v{visite.pk}"}


def _du_rendez_vous(tache, utilisateur):
    contact = tache.contact
    lieu = tache.maison.lieu if tache.maison_id else ""
    return {"genre": "rendez_vous", "quand": tache.pour_le, "fin": tache.pour_le + timedelta(minutes=90),
            "bloc": tache.pour_le + RENDEZ_VOUS, "titre": tache.titre, "lieu": lieu, "tache": tache,
            "personne": contact, "fait": bool(tache.faite_le), "a": _a(utilisateur, tache.responsable),
            "cle": f"t{tache.pk}"}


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
            if autre["quand"] < ligne["bloc"]:
                ligne.setdefault("serre", f"Trop près de {_heure(autre['quand'])} : {autre['titre']}")
                autre.setdefault("serre", f"Trop près de {_heure(ligne['quand'])} : {ligne['titre']}")
    return lignes


def _heure(moment):
    local = timezone.localtime(moment)
    return f"{local.hour} h" + (f" {local.minute:02d}" if local.minute else "")


def _confirme(tache):
    """Le jour où le rendez-vous a été confirmé par message à la personne, pour ce moment-là, ou rien."""
    contact = tache.contact
    if contact is None:
        return None
    import re
    dit = f"{pieces._jour_long(timezone.localdate(tache.pour_le))} à {_heure(tache.pour_le)}"
    exact = re.compile(re.escape(dit) + r"(?! ?\d)")  # « à 10 h » ne vaut pas pour « à 10 h 30 »
    for garde in Echange.objects.filter(personne=contact, canal=courriers.CANAL, texte__contains=dit,
                                        suite__startswith="Confirmer notre rendez-vous").order_by("-quand")[:5]:
        if exact.search(garde.texte):
            return garde.quand
    return None


def _veille(tache, maintenant):
    """Vrai si le rendez-vous est demain et que le rappel de la veille n'est pas encore parti."""
    contact = tache.contact
    if contact is None or timezone.localdate(tache.pour_le) != timezone.localdate(maintenant) + timedelta(days=1):
        return False
    return not Echange.objects.filter(personne=contact, canal=courriers.CANAL, suite__startswith="Rappel de la veille",
                                      quand__gte=maintenant - timedelta(days=1)).exists()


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
                ligne["confirme_le"] = _confirme(ligne["tache"])
                ligne["veille"] = _veille(ligne["tache"], maintenant)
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


def genants(responsable, quand, sauf=None):
    """Les visites et les rendez-vous du même agent trop proches de ce moment pour un rendez-vous d'une heure et demie."""
    if quand is None or responsable is None:
        return []
    from .visites import _bloc
    proches = []
    for visite in Visite.objects.filter(responsable=responsable, annulee_le__isnull=True,
                                        creneau__gt=quand - timedelta(hours=3), creneau__lt=quand + RENDEZ_VOUS
                                        ).select_related("maison").order_by("creneau"):
        if quand < visite.creneau + _bloc(visite.duree):
            proches.append(f"une visite à {_heure(visite.creneau)} ({visite.maison.commune})")
    autres = Tache.objects.filter(responsable=responsable, genre="rendez_vous", faite_le__isnull=True,
                                  pour_le__gt=quand - RENDEZ_VOUS, pour_le__lt=quand + RENDEZ_VOUS)
    if sauf is not None:
        autres = autres.exclude(pk=sauf.pk)
    proches += [f"« {tache.titre} » à {_heure(tache.pour_le)}" for tache in autres.order_by("pour_le")]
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


@transaction.atomic
def deplacer(tache, auteur, quand, maintenant=None):
    """Le rendez-vous change de moment. Ce qui a été dit à la personne ne vaut plus : il faut le lui redire."""
    maintenant = maintenant or timezone.now()
    tache = Tache.objects.select_for_update().get(pk=tache.pk)
    if tache.genre != "rendez_vous" or tache.faite_le:
        raise ValidationError("Ce rendez-vous est déjà fait ou annulé : il ne se déplace plus.")
    if quand is None:
        raise ValidationError("Indiquez le jour et l’heure.")
    if quand < maintenant:
        raise ValidationError("Ce moment est déjà passé : choisissez-en un autre.")
    if quand == tache.pour_le:
        return tache
    avant = tache.pour_le
    tache.pour_le = quand
    tache.save(update_fields=["pour_le"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="rendez-vous déplacé", objet=f"Tâche {tache.pk}",
                           detail=f"{tache.titre} : du {pieces._jour_long(timezone.localdate(avant))} à {_heure(avant)} "
                                  f"au {pieces._jour_long(timezone.localdate(quand))} à {_heure(quand)}"[:200])
    return tache


@transaction.atomic
def annuler(tache, auteur, par="", maintenant=None):
    """Le rendez-vous n'aura pas lieu : il sort de l'agenda, et l'historique de la personne garde qui l'a annulé."""
    maintenant = maintenant or timezone.now()
    tache = Tache.objects.select_for_update().get(pk=tache.pk)
    if tache.genre != "rendez_vous" or tache.faite_le:
        raise ValidationError("Ce rendez-vous est déjà fait ou annulé.")
    qui = {"client": "à sa demande", "agence": "par l’agence"}.get(par)
    if qui is None:
        raise ValidationError("Indiquez qui annule ce rendez-vous.")
    tache.faite_le = maintenant
    tache.save(update_fields=["faite_le"])
    contact = tache.contact
    if contact is not None:
        Echange.objects.create(personne=contact, maison=tache.maison, auteur=auteur, quand=maintenant, canal="note",
                               texte=f"Rendez-vous du {pieces._jour_long(timezone.localdate(tache.pour_le))} à "
                                     f"{_heure(tache.pour_le)} annulé {qui}.", suite="Rendez-vous annulé")
        if par == "agence":  # l'agence annule : c'est à elle de rappeler, et le rappel est porté par la liste
            from .horaires import ajouter_heures_ouvrees
            Tache.objects.create(titre=f"Rappeler {contact} pour un nouveau rendez-vous"[:200], genre="appel",
                                 pour_le=ajouter_heures_ouvrees(maintenant, 8), personne=contact, maison=tache.maison,
                                 responsable=tache.responsable or auteur)
    Journal.objects.create(auteur=auteur, par_ia=False, action="rendez-vous annulé", objet=f"Tâche {tache.pk}",
                           detail=f"{tache.titre}, {qui}"[:200])
    return tache
