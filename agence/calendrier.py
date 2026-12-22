"""L'agenda de l'agent, lu par le calendrier de son téléphone : c'est le téléphone qui sonne, pas le logiciel.

Le téléphone s'abonne à une adresse secrète, propre à l'agent, et la relit de lui-même. Chaque visite et chaque
rendez-vous y porte deux alarmes : la veille et une heure avant. Rien n'y figure des coordonnées ni des notes.
"""
import secrets
from datetime import timedelta, timezone as fuseau

from django.utils import timezone

from . import agenda
from .models import Tache, Utilisateur, Visite

AVANT, APRES = timedelta(days=30), timedelta(days=agenda.LOIN)


def adresse_secrete(utilisateur, nouvelle=False):
    """Le jeton de l'agent, créé à la demande. « nouvelle » le change : l'ancienne adresse ne répond plus."""
    if nouvelle or not utilisateur.jeton_agenda:
        utilisateur.jeton_agenda = secrets.token_urlsafe(32)
        utilisateur.save(update_fields=["jeton_agenda"])
    return utilisateur.jeton_agenda


def agent_du_jeton(jeton):
    if not jeton or len(jeton) < 20:
        return None
    agent = Utilisateur.objects.filter(jeton_agenda=jeton, is_active=True).first()
    if agent is None or not agent.est_de_l_agence or not secrets.compare_digest(agent.jeton_agenda, jeton):
        return None
    return agent


def _texte(valeur):
    """Les caractères réservés du format, et rien qui casse une ligne."""
    propre = "".join(c for c in (valeur or "") if c == "\n" or ord(c) >= 32)
    return propre.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _pliee(ligne):
    """Une ligne ne dépasse pas 75 octets : la suite commence par une espace."""
    morceaux, courant = [], ""
    for caractere in ligne:
        if len((courant + caractere).encode()) > (74 if morceaux else 75):
            morceaux.append(courant)
            courant = ""
        courant += caractere
    return "\r\n ".join(morceaux + [courant])


def _instant(moment):
    return moment.astimezone(fuseau.utc).strftime("%Y%m%dT%H%M%SZ")


def _evenement(cle, debut, fin, titre, lieu, maintenant):
    lignes = ["BEGIN:VEVENT", f"UID:{cle}@logiciel-agence", f"DTSTAMP:{_instant(maintenant)}",
              f"DTSTART:{_instant(debut)}", f"DTEND:{_instant(fin)}", f"SUMMARY:{_texte(titre)}"]
    if lieu:
        lignes.append(f"LOCATION:{_texte(lieu)}")
    for avant, mot in (("-P1D", "Demain"), ("-PT1H", "Dans une heure")):
        lignes += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_texte(mot + ' : ' + titre)}", f"TRIGGER:{avant}",
                   "END:VALARM"]
    return lignes + ["END:VEVENT"]


def flux(agent, maintenant=None):
    """Le calendrier de l'agent : ses visites et ses rendez-vous à lui, d'il y a un mois à dans deux ans."""
    maintenant = maintenant or timezone.now()
    debut, fin = maintenant - AVANT, maintenant + APRES
    lignes = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//logiciel-agence//agenda//FR", "CALSCALE:GREGORIAN",
              "METHOD:PUBLISH", "X-WR-CALNAME:Agence", "X-WR-TIMEZONE:Europe/Paris",
              "REFRESH-INTERVAL;VALUE=DURATION:PT1H", "X-PUBLISHED-TTL:PT1H"]
    for visite in Visite.objects.filter(responsable=agent, annulee_le__isnull=True, creneau__gte=debut,
                                        creneau__lt=fin).select_related("maison").prefetch_related("visiteurs"):
        qui = " et ".join(str(p) for p in visite.visiteurs.all())
        lignes += _evenement(f"visite-{visite.pk}", visite.creneau, visite.creneau + timedelta(minutes=visite.duree or 45),
                             f"Visite avec {qui}" if qui else "Visite", visite.maison.lieu, maintenant)
    for tache in Tache.objects.filter(responsable=agent, genre="rendez_vous", annulee_le__isnull=True,
                                      pour_le__gte=debut, pour_le__lt=fin).select_related(
                                          "maison", "demande__maison", "personne"):
        lignes += _evenement(f"rendez-vous-{tache.pk}", tache.pour_le, tache.pour_le + agenda.SUR_PLACE, tache.titre,
                             agenda.lieu_de(tache), maintenant)
    lignes.append("END:VCALENDAR")
    return "\r\n".join(_pliee(ligne) for ligne in lignes) + "\r\n"
