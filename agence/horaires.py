"""Les heures ouvrées de l'agence : du lundi au samedi, de 9 h à 19 h."""

from datetime import datetime, time, timedelta

from django.utils import timezone

OUVERTURE, FERMETURE = time(9, 0), time(19, 0)
JOURS_OUVRES = {0, 1, 2, 3, 4, 5}  # lundi = 0 ; le dimanche est fermé


def _ouverture_suivante(instant):
    jour = instant.date()
    if instant.time() >= FERMETURE or jour.weekday() not in JOURS_OUVRES:
        jour += timedelta(days=1)
    while jour.weekday() not in JOURS_OUVRES:
        jour += timedelta(days=1)
    return timezone.make_aware(datetime.combine(jour, OUVERTURE), instant.tzinfo)


def ajouter_heures_ouvrees(debut, heures):
    """L'instant atteint après ce nombre d'heures ouvrées, à partir de `debut`."""
    instant = timezone.localtime(debut)
    reste = timedelta(hours=heures)
    while True:
        ouvert = instant.weekday() in JOURS_OUVRES and OUVERTURE <= instant.time() < FERMETURE
        if not ouvert:
            instant = _ouverture_suivante(instant)
        fermeture = timezone.make_aware(datetime.combine(instant.date(), FERMETURE), instant.tzinfo)
        if instant + reste <= fermeture:
            return instant + reste
        reste -= fermeture - instant
        instant = fermeture
