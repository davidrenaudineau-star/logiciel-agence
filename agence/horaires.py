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


def _paques(annee):
    """Le dimanche de Pâques (calcul de Meeus)."""
    a, b, c = annee % 19, annee // 100, annee % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    mois, jour = divmod(h + m - 7 * n + 114, 31)
    return datetime(annee, mois, jour + 1).date()


def est_ferie(jour):
    """Les onze jours fériés de la France métropolitaine."""
    if (jour.day, jour.month) in {(1, 1), (1, 5), (8, 5), (14, 7), (15, 8), (1, 11), (11, 11), (25, 12)}:
        return True
    paques = _paques(jour.year)
    return jour in {paques + timedelta(days=1), paques + timedelta(days=39), paques + timedelta(days=50)}
