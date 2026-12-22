"""Petites mises en forme à la française pour les écrans."""

import re

from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils import timezone

register = template.Library()

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
        "novembre", "décembre"]


def _locale(moment):
    return timezone.localtime(moment) if timezone.is_aware(moment) else moment


@register.filter
def heure(moment):
    """11 h 30, ou 11 h quand l'heure est ronde."""
    m = _locale(moment)
    # espaces insécables : l'heure ne se coupe jamais en fin de ligne
    return f"{m.hour}\u00a0h\u00a0{m.minute:02d}" if m.minute else f"{m.hour}\u00a0h"


@register.filter
def jour_long(moment):
    """samedi 19 décembre"""
    m = _locale(moment) if hasattr(moment, "hour") else moment
    quantieme = "1er" if m.day == 1 else str(m.day)
    return f"{JOURS[m.weekday()]} {quantieme} {MOIS[m.month - 1]}"


@register.filter
def soude(texte):
    """« Rendez-vous » ne se coupe pas au trait d'union en bout de ligne."""
    import re
    from django.utils.html import conditional_escape
    from django.utils.safestring import mark_safe
    return mark_safe(re.sub(r"(\w+(?:-\w+)+)", r'<i class="soude">\1</i>', str(conditional_escape(texte or ""))))


@register.filter
def adresse_liee(lieu):
    """« 14 chemin des Restanques » ne se coupe pas juste après le numéro."""
    import re
    return re.sub(r"^(\d+(?: ?(?:bis|ter))?) ", "\\1\u00a0", lieu or "")


@register.filter
def echeance(moment, maintenant=None):
    """Pour une tâche à venir : « 9 h » si c'est aujourd'hui, sinon « mar. 5 janv., 9 h »."""
    from django.utils import timezone
    m, n = _locale(moment), _locale(maintenant or timezone.now())
    if m.date() == n.date():
        return heure(m)
    mois = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc.")
    return f"{JOURS[m.weekday()][:3]}. {m.day}\u00a0{mois[m.month - 1]}, {heure(m)}"


@register.filter
def depuis(moment, maintenant):
    """Pour un retard : « depuis 9 h 40 », « depuis hier », « depuis jeudi »."""
    m, n = _locale(moment), _locale(maintenant)
    ecart = (n.date() - m.date()).days
    if ecart <= 0:
        return f"depuis {heure(m)}"
    if ecart == 1:
        return "depuis hier"
    if ecart < 7:
        return f"depuis {JOURS[m.weekday()]}"
    return f"depuis le {m.day} {MOIS[m.month - 1]}"


@register.filter
def initiales(personne):
    lettres = [mot[0] for mot in f"{personne.prenom} {personne.nom}".split() if mot]
    return "".join(lettres[:2]).upper()


@register.filter
def milliers(nombre):
    """685 000, avec des espaces insécables."""
    if nombre in ("", None):
        return ""
    return f"{int(nombre):,}".replace(",", "\u202f")


@register.filter
def jour_mois(jour):
    """1er mars, 12 janv. : le jour et le mois abrégé, sans coupure entre les deux."""
    from django.utils import dateformat
    if not jour:
        return ""
    return f"{'1er' if jour.day == 1 else jour.day}\u00a0{dateformat.format(jour, 'N').lower()}"


@register.filter
def montant(nombre):
    """Comme « milliers », avec une espace qui se voit encore en petit corps."""
    return milliers(nombre).replace("\u202f", "\u00a0")


@register.filter
def mois_an(jour):
    """« mars 2025 »"""
    if isinstance(jour, str):
        from datetime import date
        jour = date.fromisoformat(jour)
    return f"{MOIS[jour.month - 1]} {jour.year}"


@register.filter
def quand_passe(moment, maintenant):
    """« de ce matin à 9 h », « d'hier », « de samedi »"""
    m, n = _locale(moment), _locale(maintenant)
    ecart = (n.date() - m.date()).days
    if ecart <= 0:
        return f"de {heure(m)}"
    if ecart == 1:
        return "d’hier"
    if ecart < 7:
        return f"de {JOURS[m.weekday()]}"
    return f"du {m.day} {MOIS[m.month - 1]}"


PETITS_MOTS = {"de", "des", "du", "la", "le", "les", "l", "d", "et", "en", "aux", "au", "sur", "sous"}


# Le fichier public écrit sans accents : on rend les plus courants, pour un document qui se lit.
ACCENTS = {"allee": "allée", "genets": "genêts", "cypres": "cyprès", "eglise": "église", "ecole": "école",
           "chateau": "château", "republique": "république", "liberation": "libération", "general": "général",
           "marechal": "maréchal", "pres": "prés", "foret": "forêt", "chenes": "chênes", "chene": "chêne",
           "bergere": "bergère", "riviere": "rivière", "carriere": "carrière", "ecoles": "écoles", "frere": "frère",
           "freres": "frères", "cote": "côte", "coteau": "coteau", "pre": "pré", "peres": "pères",
           "hopital": "hôpital", "theatre": "théâtre", "college": "collège", "lycee": "lycée", "cedres": "cèdres",
           "cedre": "cèdre", "genevriers": "genévriers", "lievre": "lièvre", "chevre": "chèvre", "sante": "santé"}


@register.filter
def voie(nom):
    """« CHEMIN DE L ERMITAGE » (fichier public) devient « Chemin de l’Ermitage »."""
    mots = (nom or "").lower().split()
    sortie = ""
    for rang, mot in enumerate(mots):
        mot = ACCENTS.get(mot, mot)
        if mot in ("l", "d") and rang < len(mots) - 1:
            sortie += mot + "’"
            continue
        sortie += (mot if rang and mot in PETITS_MOTS else mot.capitalize()) + " "
    return sortie.strip()


@register.filter
def ecart(nombre):
    """Un écart en pour cent, sans signe, à la française : 2,5 ; 3."""
    valeur = abs(float(nombre))
    return (f"{valeur:.1f}".rstrip("0").rstrip(".")).replace(".", ",")


@register.filter
def courriels(texte):
    """Garde chaque adresse de courriel d'un seul tenant : on ne la coupe pas en bout de ligne."""
    return mark_safe(re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", lambda m: f'<span class="e-insecable">{m.group(0)}</span>',
                            re.sub(r" ([:;?€%])", "\u00a0\\1", escape(texte))))
