"""Le seul point de passage vers l'IA.

Aucun autre fichier du logiciel n'appelle un service d'IA. Tout passe par `demander`, qui applique dans l'ordre :
l'interrupteur général et celui de l'usage, le masquage des coordonnées, le plafond du mois (la dépense est réservée
avant l'appel), l'appel, le contrôle de la réponse, le journal. Quand une étape dit non, `demander` rend le texte de
repli : le logiciel continue sans IA.

Aujourd'hui aucun service n'est relié : rien ne part, rien ne coûte. En relier un est une dépense, donc une décision
du fondateur.
"""

import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_UP, Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from .models import AppelIA, Journal, Reglage


@dataclass(frozen=True)
class Usage:
    cle: str
    nom: str
    quoi: str  # ce que l'IA fait, dit au dirigeant
    garde: str  # ce que l'humain garde


# Les usages que le logiciel sait confier à l'IA. Tous éteints au départ ; un usage absent d'ici n'existe pas.
USAGES = {u.cle: u for u in (
    Usage("point_du_lundi", "Point du lundi au vendeur", "Elle rédige le point de la semaine à partir des visites et des retours enregistrés.",
          "L’agent le relit, ajoute son avis et l’envoie lui-même."),
    Usage("annonce", "Texte de l’annonce", "Elle propose un texte à partir de la fiche de la maison.",
          "L’agent le corrige et le valide avant toute mise en ligne."),
    Usage("message", "Messages aux clients", "Elle propose une première version d’un message à un vendeur ou à un acheteur.",
          "L’agent le relit et l’envoie lui-même."),
    Usage("resume", "Résumé d’un dossier", "Elle résume l’historique d’un dossier pour l’agent qui le reprend.",
          "Le résumé reste interne : il ne part chez aucun client."),
)}

PLAFOND_DEPART = Decimal("30")  # euros par mois
PLAFOND_MAXIMUM = Decimal("500")
TARIF_ENTREE = Decimal("2.2")  # euros par million de jetons, traitement en Europe compris : une estimation, pas une facture
TARIF_SORTIE = Decimal("11")
TEXTE_MAXIMUM = 60_000  # caractères envoyés au plus par demande
CONSIGNE_MAXIMUM = 4_000
REPONSE_MAXIMUM = 40_000  # caractères de réponse lus au plus
SORTIE_MAXIMUM = 4_000  # jetons que le service a le droit d'écrire par demande
JETONS_MAXIMUM = 10_000_000  # au-delà, le compte rendu du service est tenu pour faux
DEMANDE_PLEINE = ((Decimal(TEXTE_MAXIMUM + CONSIGNE_MAXIMUM) / 3) * TARIF_ENTREE + SORTIE_MAXIMUM * TARIF_SORTIE) / 1_000_000

REPERE = Decimal("0.10")  # ce que l'écran annonce : « un texte coûte au plus 10 centimes environ »
assert DEMANDE_PLEINE <= REPERE

ETEINTE, USAGE_ETEINT, PLAFOND, SANS_SERVICE, INTERDIT, PANNE, REFUSEE, FAIT, EN_COURS = (
    "eteinte", "usage_eteint", "plafond", "sans_service", "interdit", "panne", "refusee", "fait", "en_cours")
ISSUES = {
    FAIT: "Réponse de l’IA", ETEINTE: "IA arrêtée", USAGE_ETEINT: "Usage éteint", PLAFOND: "Plafond du mois atteint",
    SANS_SERVICE: "Aucun service d’IA relié", INTERDIT: "Pièce jamais envoyée",
    PANNE: "Le service d’IA n’a pas répondu", EN_COURS: "Demande interrompue",
    REFUSEE: "Réponse écartée",
}
PARTIES = (FAIT, REFUSEE, PANNE, EN_COURS)  # les demandes qui ont quitté le logiciel

_service = None  # une fonction (consigne, texte, sortie_maximum) -> (réponse, jetons lus, jetons écrits), ou rien


def brancher(fonction):
    """Relie le service d'IA. N'est appelée nulle part dans le logiciel tant que la dépense n'est pas décidée."""
    global _service
    _service = fonction


def branchee():
    return _service is not None


@dataclass(frozen=True)
class Reponse:
    texte: str
    par_ia: bool
    issue: str

    @property
    def pourquoi(self):
        return ISSUES[self.issue]


# --- Réglages -------------------------------------------------------------------------------------------------------

def _reglages():
    return dict(Reglage.objects.filter(cle__startswith="ia_").values_list("cle", "valeur"))


def _plafond(reglages):
    try:
        valeur = Decimal(reglages.get("ia_plafond", str(PLAFOND_DEPART)))
    except InvalidOperation:
        return PLAFOND_DEPART
    if not valeur.is_finite() or not 0 <= valeur <= PLAFOND_MAXIMUM:  # une valeur tordue en base ne lève jamais le plafond
        return PLAFOND_DEPART
    return valeur


def allumee():
    return _reglages().get("ia_allumee") == "oui"


def usage_allume(cle):
    return cle in USAGES and _reglages().get(f"ia_usage_{cle}") == "oui"


def plafond():
    return _plafond(_reglages())


def _debut_du_mois(maintenant=None):
    jour = timezone.localtime(maintenant or timezone.now())
    return jour.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def depense_du_mois(maintenant=None):
    total = AppelIA.objects.filter(quand__gte=_debut_du_mois(maintenant)).aggregate(t=Sum("cout"))["t"]
    return total or Decimal("0")


def euros(montant):
    return f"{montant:.2f}".replace(".", ",") + " €"


@transaction.atomic
def regler(auteur, saisie):
    """Le titulaire de la carte allume, éteint et plafonne. Chaque changement est écrit au journal."""
    if auteur.role != auteur.Role.TITULAIRE:
        raise ValidationError("Seul le titulaire de la carte règle l’IA.")
    brut = (saisie.get("plafond") or "").replace("\u202f", "").replace("\xa0", "").replace(" ", "").replace(",", ".").rstrip("€")
    try:
        nouveau = Decimal(brut)
    except InvalidOperation:
        raise ValidationError("Le plafond est un montant en euros, par exemple 30.")
    if not nouveau.is_finite() or nouveau < 0 or nouveau > PLAFOND_MAXIMUM:
        raise ValidationError(f"Le plafond va de 0 à {PLAFOND_MAXIMUM:.0f} € par mois.")
    nouveau = abs(nouveau.quantize(Decimal("0.01")))
    avant = etat()
    voulu = {"ia_allumee": saisie.get("allumee") == "oui", "ia_plafond": nouveau}
    voulu.update({f"ia_usage_{cle}": saisie.get(f"usage_{cle}") == "oui" for cle in USAGES})
    return _enregistrer(auteur, avant, voulu)


@transaction.atomic
def eteindre(auteur):
    """Le geste d'urgence : tout s'arrête tout de suite, les autres réglages restent."""
    if auteur.role != auteur.Role.TITULAIRE:
        raise ValidationError("Seul le titulaire de la carte règle l’IA.")
    return _enregistrer(auteur, etat(), {"ia_allumee": False})


def _enregistrer(auteur, avant, voulu):
    for cle, valeur in voulu.items():
        Reglage.objects.update_or_create(cle=cle, defaults={
            "valeur": str(valeur) if cle == "ia_plafond" else ("oui" if valeur else "non"), "explication": "Pilotage de l’IA"})
    apres = etat()
    changements = []
    if avant["allumee"] != apres["allumee"]:
        changements.append("IA autorisée" if apres["allumee"] else "IA arrêtée")
    if avant["plafond"] != apres["plafond"]:
        changements.append(f"plafond passé de {euros(avant['plafond'])} à {euros(apres['plafond'])}")
    for a, b in zip(avant["usages"], apres["usages"]):
        if a["allume"] != b["allume"]:
            changements.append(f"« {b['usage'].nom} » {'autorisé' if b['allume'] else 'arrêté'}")
    if changements:
        Journal.objects.create(auteur=auteur, par_ia=False, action=ACTION_REGLAGE, objet="Agence",
                               detail=" ; ".join(changements))
    return changements


ACTION_REGLAGE = "pilotage de l'IA réglé"


def etat(maintenant=None):
    """Tout ce que l'écran de pilotage montre."""
    reglages = _reglages()
    depuis = _debut_du_mois(maintenant)
    mois = AppelIA.objects.filter(quand__gte=depuis)
    depense, limite = mois.aggregate(t=Sum("cout"))["t"] or Decimal("0"), _plafond(reglages)
    par_usage = {l["usage"]: l for l in mois.filter(issue__in=PARTIES).values("usage").annotate(
        nombre=Count("pk"), cout=Sum("cout"), ecartees=Count("pk", filter=Q(issue=REFUSEE)))}
    parties = sum(l["nombre"] for l in par_usage.values())
    moyenne = (depense / parties).quantize(Decimal("0.01"), rounding=ROUND_UP) if parties and depense else None
    return {
        "allumee": reglages.get("ia_allumee") == "oui", "branchee": branchee(), "plafond": limite, "depense": depense,
        "reste": max(limite - depense, Decimal("0")), "atteint": depense + DEMANDE_PLEINE > limite,
        "au_plus": REPERE,
        "usages": [{"usage": u, "allume": reglages.get(f"ia_usage_{u.cle}") == "oui", "mois": par_usage.get(u.cle)}
                   for u in USAGES.values()],
        "appels": parties, "ecartees": sum(l["ecartees"] for l in par_usage.values()),
        "par_texte": moyenne or REPERE, "mesure": bool(moyenne),
        "textes": f"{_arrondi(int(limite / (moyenne or REPERE))):,}".replace(",", "\u00a0") if limite else "0",
    }


def _arrondi(nombre):
    """Un ordre de grandeur, pas un compte : 329 se lit 320."""
    return nombre if nombre < 100 else nombre // 10 * 10


def resume():
    """La ligne de l'écran du jour, pour le titulaire."""
    reglages = _reglages()
    if reglages.get("ia_allumee") != "oui":
        return "Arrêtée"
    if not branchee():
        return "Autorisée, en attente : aucun service relié"
    depense, limite = depense_du_mois(), _plafond(reglages)
    if depense + DEMANDE_PLEINE > limite:
        return "Plafond du mois atteint, ou presque"
    return f"Autorisée · {euros(depense)} sur {euros(limite)} ce mois"


# --- Masquage -------------------------------------------------------------------------------------------------------

_ESPACES = r"[ \t\u00a0\u202f]"
_MASQUES = (
    ("COURRIEL", re.compile(r"(?<![\w.+-])[\w.+-]{1,64}(?:@|" + _ESPACES + r"?\(at\)" + _ESPACES + r"?)[\w-]{1,63}(?:\.[\w-]{1,63})*", re.I)),
    ("IBAN", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2}\d{2}(?:[ \u00a0\u202f-]?[A-Za-z0-9]{4}){2,7}(?:[ \u00a0\u202f-]?[A-Za-z0-9]{1,3})?(?![A-Za-z0-9])")),
    # Toute suite de neuf chiffres ou plus, quels que soient les séparateurs : téléphone de tout pays, RIB, numéro de pièce.
    ("NUMERO", re.compile(r"(?<![\w])(?!\d{1,2}/\d{1,2}/\d{2,4}(?![\d/]))(?:\+|\(\+?(?=\d{1,4}\)))?\d(?:[ \u00a0\u202f.\-/()]{0,3}\d){8,33}(?!\d)")),
)
_OUVRE, _FERME = "\u27e6", "\u27e7"  # des crochets que personne ne tape : un jeton ne se confond pas avec le texte
_JETON_RESTANT = re.compile(r"[\[\u27e6]\s*(?:PERSONNE|COURRIEL|IBAN|NUMERO)\s*\d+\s*[\]\u27e7]", re.I)
_CIVILITES = {"m", "mme", "mlle", "monsieur", "madame", "mademoiselle", "me", "dr", "et", "de", "du", "la", "le", "des", "d",
              "les", "un", "une", "au", "aux", "en", "sci", "sarl", "sas", "indivision", "consorts", "époux", "epoux"}


def _sans_accents(texte):
    """Même longueur que le texte : chaque lettre accentuée devient sa lettre nue."""
    return "".join(unicodedata.normalize("NFD", c)[0] if unicodedata.normalize("NFD", c)[0].isalpha() else c for c in texte)


def _apostrophes(texte):
    """Même longueur : toutes les apostrophes et tous les traits d'union deviennent les plus simples."""
    return texte.translate({0x2019: "'", 0x2018: "'", 0x02BC: "'", 0x2010: "-", 0x2011: "-"})


def _formes(noms):
    """Les façons dont un nom donné peut s'écrire dans un texte : entier, puis chaque mot seul."""
    entiers, seuls = set(), set()
    for nom in noms:
        mots = [m for m in re.split(r"[\s.,]+", _apostrophes(unicodedata.normalize("NFC", str(nom)))) if m]
        utiles = [m.strip("-'") for m in mots if m.lower().strip("'") not in _CIVILITES]
        utiles = [m for m in utiles if len(m) >= 2 and any(c.isalnum() for c in m)]
        if len(utiles) >= 2:
            entiers.add(tuple(utiles))
        seuls.update(utiles)
        # « Vidal-Roux » s'écrit aussi « Mme Vidal » ; « Jean-Pierre », « Jean Pierre » ; « N'Diaye », « Diaye ».
        seuls.update(p for m in utiles for p in re.split(r"[-']", m) if len(p) >= 3 and p.lower() not in _CIVILITES)
    return entiers, seuls


def _souple(mot):
    """Le motif d'un mot de nom : sans accents ; un trait d'union ou une apostrophe peuvent s'écrire espace ou rien."""
    return r"[\s\-']?".join(re.escape(p) for p in re.split(r"[-']", _sans_accents(mot)) if p)


def masquer(texte, connus=(), table=None):
    """Remplace les courriels, les IBAN, toute longue suite de chiffres et les noms donnés par des jetons. Rend le
    texte et la table qui remettra les vraies valeurs dans la réponse : le service ne voit pas les coordonnées."""
    if isinstance(connus, (str, bytes)):
        raise TypeError("connus est une liste de noms, pas un texte")
    table = {} if table is None else table
    connus = list(connus.values() if isinstance(connus, dict) else connus or ())
    texte = unicodedata.normalize("NFC", texte).replace(_OUVRE, "[").replace(_FERME, "]")

    def jeton(sorte, valeur):
        for cle, connue in table.items():
            if connue == valeur and cle.startswith(f"{_OUVRE}{sorte} "):
                return cle
        cle = f"{_OUVRE}{sorte} {sum(1 for k in table if k.startswith(f'{_OUVRE}{sorte} ')) + 1}{_FERME}"
        table[cle] = valeur
        return cle

    def remplace(trouve, sorte):
        if sorte == "IBAN" and sum(c.isdigit() for c in trouve.group(0)) < 10:  # « Parcelle BK45 avec bois » n'en est pas un
            return trouve.group(0)
        return jeton(sorte, trouve.group(0))

    for sorte, motif in _MASQUES:
        texte = motif.sub(lambda m, s=sorte: remplace(m, s), texte)
    entiers, seuls = _formes(connus)
    motifs = [(r"(?<!\w)" + r"[\s.\-]+".join(_souple(m) for m in mots) + r"(?!\w)", False)
              for mots in sorted(entiers, key=lambda t: -sum(map(len, t)))]
    motifs += [(r"(?<!\w)" + _souple(m) + r"(?!\w)", True) for m in sorted(seuls, key=len, reverse=True)]
    for motif, majuscule in motifs:
        nu, morceaux, fin = _apostrophes(_sans_accents(texte)), [], 0
        for trouve in re.finditer(motif, nu, flags=re.I):
            debut = trouve.start()
            if trouve.end() == debut or debut < fin or (majuscule and not texte[debut].isupper()):  # « mur blanc » n'est pas M. Blanc
                continue
            if _OUVRE in texte[max(0, debut - 14):debut] and _FERME not in texte[max(0, debut - 14):debut]:
                continue  # déjà dans un jeton
            morceaux.append(texte[fin:debut] + jeton("PERSONNE", texte[debut:trouve.end()]))
            fin = trouve.end()
        texte = "".join(morceaux) + texte[fin:]
    return texte, table


def demasquer(texte, table):
    for cle, valeur in sorted(table.items(), key=lambda paire: -len(paire[0])):
        texte = texte.replace(cle, valeur).replace("[" + cle[1:-1] + "]", valeur)
    return texte


# --- Contrôle de la réponse -----------------------------------------------------------------------------------------

_NOMBRE = re.compile(r"(?<![^\W_])(?<!\u27e6)(\d{1,3}(?:[ \u00a0\u202f.]\d{3})+|\d+)(?:,(\d+))?\s*(€|euros?\b|eur\b|%|m²|m2\b|mètres? carrés?\b|km\b|minutes?\b|min\b|mn\b|mètres?\b|m\b|hectares?\b|ha\b)?", re.I)
_M = r"(?:\s?(?:m|mètres?)\b)"
_PAIRE = re.compile(rf"(?<![^\W_])(\d{{1,3}}(?:,\d{{1,2}})?)(?:{_M}?\s?[x×]\s?|{_M}\s(?:sur|par)\s|\s(?:sur|par)\s(?=\d+(?:,\d+)?{_M}))"
                    rf"(\d{{1,3}}(?:,\d{{1,2}})?){_M}?(?!,?\d|\s?[€%])", re.I)  # « piscine de 10 x 5 m »
_TOURNURE = re.compile(r"\b(?:deux|trois|quatre|cinq)\s+((?:(?:grandes?|autres|bonnes|seules)\s+)?(?:options?|pistes?|"
                       r"points?(?=\s+à\s+(?:retenir|noter|voir|traiter|régler)|\s*:)|"
                       r"possibilités?|solutions?|étapes?|choix|scénarios?|raisons?|questions?|axes?|remarques?)\b)", re.I)
_POINT = re.compile(r"(?<![\d.,])(\d+)\.(\d{1,2})(?![\d.])")  # « 1.5 % » est une décimale
_ABREGE = re.compile(r"(?<![\w,.])(\d+)(?:,(\d{1,3}))?\s?(k|K|M)\s?(?:€|euros?\b|eur\b)", re.I)
_DATE = re.compile(r"(?<![\d/])(?<!\d\.)(?:(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})|(\d{1,2})\.(\d{1,2})\.(\d{4}))(?![\d/])(?!\.\d)")
_LISTE = re.compile(r"(?m)^\s*\d{1,2}[.)]\s")
_EN_LETTRES = {"deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf", "dix", "onze", "douze", "treize", "quatorze",
               "quinze", "seize", "vingt", "vingts", "trente", "quarante", "cinquante", "soixante", "cent", "cents", "mille",
               "million", "millions", "milliard", "milliards", "dizaine", "dizaines", "vingtaine", "trentaine", "centaine",
               "centaines", "moitié", "tiers", "quart", "triple", "huitaine", "quinzaine"}
_CHIFFRE_DE = {"deux": "2", "trois": "3", "quatre": "4", "cinq": "5", "six": "6", "sept": "7", "huit": "8", "neuf": "9",
               "dix": "10", "onze": "11", "douze": "12", "treize": "13", "quatorze": "14", "quinze": "15", "seize": "16"}
_BLANC = r"[ \t\u00a0\u202f]+"
_RANG = re.compile(r"\b(" + "|".join(_CHIFFRE_DE) + r"|\d{1,2})(" + _BLANC + r"(?:premi|derni)(?:ers?|[eè]res?)\b)(?:" + _BLANC + r"([a-zà-öø-ÿœ]{3,}))?", re.I)
_JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_MOIS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre")
_CALENDRIER = {"lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche", "janvier", "février", "mars", "avril",
               "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre", "demain", "après-demain",
               "hier", "avant-hier", "week-end"}
_DROIT = re.compile(r"\b(?:lois?|légal\w*|illégal\w*|décrets?|jurisprudence|code civil|code de la consommation|"
                    r"rétractation|obligatoires?|obligation légale|réglementaires?|réglementation|juridiques?|"
                    r"délai de réflexion)\b|\barticle [LRD]?\.? ?\d", re.I)


_J = "|".join(_JOURS)
_UN_JOUR = rf"(?:(?:{_J})\s+)?(?:1er|\d{{1,2}})"
_DATE_ECRITE = re.compile(rf"(?<![\w/,.])({_UN_JOUR}(?:\s*(?:,|\bet\b|\bau\b)\s*{_UN_JOUR}){{0,10}})\s+({'|'.join(_MOIS)})\b(?:\s+(\d{{4}})\b)?", re.I)
_DATE_COURTE = re.compile(r"(?<![\w/,.])(\d{1,2})/(\d{1,2})(?![\d/])")
_JOUR_NUMERO = re.compile(rf"\b({_J})\s+(1er|\d{{1,2}})\b(?!\s*(?:h\b|[/€%]|\d|[a-zà-öø-ÿœ]{{3,}}))", re.I)
_HEURE = re.compile(r"(?<![\w,.:])(\d{1,2})(?:\s?(?:heures?|h)\s?(\d{2})?|:(\d{2}))(?![\w:])(?!\s*[€%])", re.I)
_LE_JOUR = re.compile(r"\b(le|du|au|les)\s+(1er|\d{1,2})\b(?=\s*(?:[,.;:!?)]|$|(?:et|puis|à|au|ou)\b|\u00a7D\u00a7))", re.I | re.M)
_ICI = "\u00a7D\u00a7"
_REPERE = rf"(?:{_J}|{'|'.join(_MOIS)}|semaines?|mois|années?|ans?|week-ends?|trimestres?)"
_PROCHAIN = re.compile(rf"\b{_REPERE}\s+prochaine?s?\b|\bprochaine?s?\s+{_REPERE}\b", re.I)  # « samedi prochain » est une date
_SIECLE = re.compile(r"\b([XVI]{2,6})(?:e|ème|eme)\b")
_COMPTE = re.compile(r"(?<![\w,.\u27e6])(\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+|" + "|".join(_CHIFFRE_DE) + r")" + _BLANC + r"([a-zà-öø-ÿœ]{3,})(?=(?:" + _BLANC + r"([a-zà-öø-ÿœ]{3,}))?)", re.I)
_COMPOSITION = {"garage", "parking", "place", "terrasse", "cheminée", "dépendance", "étage", "niveau", "pièce", "suite",
                "cave", "bureau", "chambre", "salle", "piscine", "balcon", "cellier", "dressing", "véranda", "studio",
                "annexe", "grenier", "jardin", "lot", "box", "toilette", "sanitaire", "appartement", "logement", "gîte"}
_DPE = re.compile(r"\b(?:DPE|GES|classe(?:ment)?(?: énergie| climat| énergétique)?|class[ée]e?|étiquette(?: énergie| climat)?)"
                  r"[ \t\u00a0]{0,3}(?::[ \t\u00a0]{0,3})?(?:en[ \t\u00a0]{1,3})?([A-G])\b(?!['’])")
_LIBELLE = re.compile(r"(?<![a-zà-öø-ÿœ])([a-zà-öø-ÿœ]{3,})[ \t\u00a0]*:[ \t\u00a0]*(\d+)(?![\d \u00a0\u202f.,/]*[\d€%])", re.I)
_DONT = re.compile(r"(?:\bdont" + _BLANC + r"|\()(?=(\d+|" + "|".join(_CHIFFRE_DE) + r")\b)", re.I)
_PAS_UN_NOM = {"des", "sur", "pour", "est", "ont", "qui", "que", "par", "dans", "avec", "sont", "ans", "fois", "les", "aux",
               "depuis", "avant", "après", "mais", "puis", "dont", "ainsi", "chez", "entre", "vers", "sous", "ont", "été",
               "euro", "euros", "eur"}
_ADJECTIFS = {"premier", "premiers", "première", "premières", "dernier", "derniers", "dernière", "dernières", "autres",
              "nouveaux", "nouvelles", "nouvelle", "nouveau", "belles", "grandes", "grands", "petites", "petits", "seules",
              "bonnes", "vraies"}


def _unite(brute):
    brute = (brute or "").lower()
    if brute.startswith(("€", "eur")):
        return "€"
    if brute in ("m²", "m2") or "carré" in brute:
        return "m²"
    if brute.startswith(("min", "mn")):
        return "min"
    if brute.startswith(("h")):
        return "ha"
    return "m" if brute.startswith("m") else brute


def _en_entier(trouve):
    """« 890 k€ » et « 1,25 M€ » se comparent au montant écrit en entier."""
    entier, decimales, taille = trouve.group(1), trouve.group(2) or "", trouve.group(3)
    zeros = 6 if taille == "M" else 3
    return f" {(entier + decimales.ljust(zeros, '0')[:zeros]).lstrip('0')[:40] or '0'} € "


def _jours_cites(suite):
    return [(jour.lower() or None, 1 if numero.lower() == "1er" else int(numero))
            for jour, numero in re.findall(rf"(?:({_J})\s+)?(1er|\d{{1,2}})", suite, flags=re.I)]


def _calendrier(texte, connues=None):
    """Retire du texte les dates et les heures écrites comme on les écrit (« samedi 19 décembre », « 19/12 », « 14 h 30 »).
    Rend le texte, les dates (jour, mois, année ou None), les heures, et, quand `connues` est donné (les dates et les
    heures du dossier, ses mots), celles que le dossier ne porte pas : jour, mois et jour de semaine d'une même date."""
    dates, heures, fausses, ecrites_ainsi = set(), set(), [], set()
    dates_connues, heures_connues, ecrites_connues = connues or (set(), set(), set())

    def tient(jour, mois, annee=None, semaine=None):
        for j, m, a in dates_connues:
            if (j, m) != (jour, mois) or (annee and (a is None or annee % 100 != a % 100)):
                continue  # une année que le dossier ne donne pas est une année inventée
            if not semaine:
                return True
            try:
                if (semaine, j, m) in ecrites_connues or (a is not None and _JOURS[date(2000 + a, m, j).weekday()] == semaine):
                    return True
            except ValueError:
                pass
        return False

    def heure(trouve):
        quand = (int(trouve.group(1)), int(trouve.group(2) or trouve.group(3) or 0))
        if quand[0] > 23 or quand[1] > 59:  # « sous 48 heures » est une durée
            return trouve.group(0)
        heures.add(quand)
        if connues is not None and quand not in heures_connues:
            fausses.append(f"{quand[0]} h {quand[1]:02d}" if quand[1] else f"{quand[0]} h")
        return " "

    def ecrite(trouve):
        if trouve.group(2).lower() not in _MOIS:
            return trouve.group(0)
        mois, annee = _MOIS.index(trouve.group(2).lower()) + 1, int(trouve.group(3)) if trouve.group(3) else None
        for semaine, jour in _jours_cites(trouve.group(1)):
            dates.add((jour, mois, annee % 100 if annee else None))
            if semaine:
                ecrites_ainsi.add((semaine, jour, mois))
            if connues is not None and not tient(jour, mois, annee, semaine):
                fausses.append(" ".join(filter(None, [semaine, str(jour), trouve.group(2).lower(), trouve.group(3)])))
        return f" {_ICI} "

    def courte(trouve):
        jour, mois = int(trouve.group(1)), int(trouve.group(2))
        dates.add((jour, mois, None))
        if connues is not None and not tient(jour, mois):
            fausses.append(f"{jour}/{mois}")
        return f" {_ICI} "

    def numero(trouve):
        semaine, jour = trouve.group(1).lower(), 1 if trouve.group(2).lower() == "1er" else int(trouve.group(2))
        if connues is not None and not any(tient(j, m, None, semaine) for j, m, _ in dates_connues if j == jour):
            fausses.append(f"{semaine} {jour}")
        return f" {_ICI} "

    texte = _HEURE.sub(heure, texte)
    texte = _DATE_ECRITE.sub(ecrite, texte)
    texte = _DATE_COURTE.sub(courte, texte)
    texte = _JOUR_NUMERO.sub(numero, texte)
    if connues is not None:  # « le 15 et le 17 décembre », « visite du 17 : sans suite »
        jours = {j for j, _, _ in dates_connues}
        texte = _LE_JOUR.sub(lambda m: f" {_ICI} " if (1 if m.group(2).lower() == "1er" else int(m.group(2))) in jours
                             else m.group(0), texte)
    return texte, dates, heures, fausses, ecrites_ainsi


def _comptes(texte, dossier=False):
    """« 3 visites », « trois offres » : le nombre placé devant un nom, rangé par nom. Pour le dossier, aussi
    « Visites : 3 », et le nombre donné plus loin pour le même nom : « 6 chambres dont 2 en rez-de-jardin »."""
    comptes = {}

    def chiffre(nombre):
        return _CHIFFRE_DE.get(nombre, re.sub(r"\D", "", nombre).lstrip("0") or "0")

    for phrase in re.split(r"[.!?;\n]+", texte.lower()):
        dernier = None
        for trouve in re.finditer(_COMPTE.pattern + "|" + _DONT.pattern + "|" + _LIBELLE.pattern, phrase, flags=re.I):
            nombre, nom, suivant, plus_loin, libelle, valeur = trouve.groups()
            if plus_loin:
                if dossier and dernier:
                    comptes[dernier].add(chiffre(plus_loin))
                continue
            if libelle:
                if dossier and libelle not in _PAS_UN_NOM:
                    dernier = libelle.rstrip("sx")
                    comptes.setdefault(dernier, set()).add(chiffre(valeur))
                continue
            if nom in _ADJECTIFS:  # « les deux premières visites »
                nom = suivant
            if not nom or nom in _ADJECTIFS or nom in _PAS_UN_NOM or nom in _CHIFFRE_DE or nom in _EN_LETTRES:
                continue
            dernier = nom.rstrip("sx")
            comptes.setdefault(dernier, set()).add(chiffre(nombre))
    return comptes


def _mesures(texte):
    """Les nombres d'un texte, chacun avec son unité, et les dates écrites en chiffres."""
    texte = _JETON_RESTANT.sub(" ", re.sub(r"\u27e6[^\u27e7]*\u27e7", " ", texte))
    dates = {(int(j or j2), int(m or m2), int(a or a2) % 100) for j, m, a, j2, m2, a2 in _DATE.findall(texte)}
    texte = _ABREGE.sub(_en_entier, _POINT.sub(r"\1,\2", _DATE.sub(f" {_ICI} ", texte)))
    nombres = {(" x ".join(sorted((a, b))), "m") for a, b in _PAIRE.findall(texte)}  # deux dimensions vont ensemble
    texte = _PAIRE.sub(" ", texte)
    for entier, decimales, unite in _NOMBRE.findall(texte):
        valeur = re.sub(r"\D", "", entier).lstrip("0") or "0"
        decimales = (decimales or "").rstrip("0")
        nombres.add((valeur + ("," + decimales if decimales else ""), _unite(unite)))
    return nombres, dates


def _mots(texte):
    return set(re.findall(r"[a-zàâäçéèêëîïôöùûüœ]+(?:-[a-zàâäçéèêëîïôöùûüœ]+)*", texte.lower()))


def _lisible(valeur):
    entier, _, decimales = valeur.partition(",")
    if not entier.isdigit():
        return valeur
    if len(entier) > 15:
        return entier[:15] + "…"
    return f"{int(entier):,}".replace(",", "\u00a0") + ("," + decimales if decimales else "")


def inventions(reponse, source):
    """Ce que la réponse contient et que le dossier ne contient pas : un nombre (avec son unité), une date, un nombre
    en lettres, un jour ou un mois, une règle de droit. L'IA n'en écrit pas de son cru : la réponse est écartée.
    « Trois visites » passe quand le dossier dit « 3 visites » ; « mardi » et « décembre », quand il porte la date."""
    reponse = _apostrophes(reponse[:REPONSE_MAXIMUM])
    # Les dates d'abord, chacune comparée à une même date du dossier : son jour, son mois, son jour de semaine.
    _, dates_dossier = _mesures(source)
    source_nue, ecrites, heures_dossier, _, ecrites_ainsi = _calendrier(_DATE.sub(" ", _apostrophes(source)))
    toutes = dates_dossier | ecrites
    _, dates = _mesures(reponse)
    trouve = [f"{j}/{m}/{a}" for j, m, a in sorted(dates - dates_dossier)]
    reponse, _, _, fausses, _ = _calendrier(_DATE.sub(f" {_ICI} ", reponse), (toutes, heures_dossier, ecrites_ainsi))
    trouve += fausses
    reponse = reponse.replace(_ICI, " ")
    dits = {" ".join(m.group(0).lower().split()) for m in _PROCHAIN.finditer(_apostrophes(source))}
    trouve += sorted({" ".join(m.group(0).lower().split()) for m in _PROCHAIN.finditer(reponse)} - dits)
    reponse = re.sub(r"\b\d{1,3}(?:er|re|e|ème|eme|nde?|d)\b|\bà neuf\b|\bmille mercis\b", " ", reponse, flags=re.I)
    reponse = _LISTE.sub("", _TOURNURE.sub(r"\1", reponse))  # « trois options s'offrent à vous » n'est pas un chiffre du dossier
    nombres, _ = _mesures(reponse)
    connus, _ = _mesures(source_nue)
    nus = {valeur for valeur, _ in connus}
    # « Les deux premières visites » quand le dossier en compte trois : un rang, pas un chiffre nouveau.
    plus_grand = max((int(v) for v, u in connus if not u and v.isdigit() and len(v) <= 2 and int(v) <= 16), default=0)

    au_dossier = _comptes(source_nue, dossier=True)

    def rang(m):
        valeur, nom = int(_CHIFFRE_DE.get(m.group(1).lower(), m.group(1))), (m.group(3) or "").lower().rstrip("sx")
        if nom in _ADJECTIFS or nom in _PAS_UN_NOM:
            nom = ""
        limite = max((int(n) for n in au_dossier[nom] if len(n) <= 3), default=0) if nom in au_dossier else plus_grand
        return m.group(0)[len(m.group(1)):] if valeur <= limite else m.group(0)

    reponse = _RANG.sub(rang, reponse)
    nombres, _ = _mesures(reponse)
    # Un nombre juste collé au mauvais mot : « 14 visites » quand le dossier dit « 3 visites, 14 contacts ».
    for nom, cites in sorted(_comptes(reponse).items()):
        if nom in _COMPOSITION and nom not in au_dossier:  # « 2 garages » : le dossier ne compte aucun garage
            trouve += [f"{_lisible(n)} {nom}" for n in sorted(cites)]
        if nom in au_dossier:
            plafond = max((int(n) for n in au_dossier[nom] if len(n) <= 15), default=0)  # moins que le dossier : une partie
            trouve += [f"{_lisible(n)} {nom}" for n in sorted(cites - au_dossier[nom]) if len(n) > 15 or int(n) > plafond]
    nus |= {str(2000 + a) for _, _, a in toutes if a is not None}  # « en décembre 2026 »
    nus.add("1")  # « 1 visite » se dit comme « une visite »
    trouve += [f"{_lisible(v)} {u}".strip() for v, u in sorted(nombres) if ((v, u) not in connus if u else v not in nus)]
    mots, mots_connus = _mots(reponse), _mots(source)
    morceaux = {p for mot in mots for p in mot.split("-")} | mots
    permis = {p for mot in mots_connus for p in mot.split("-")} | mots_connus
    permis |= {mot for mot, chiffre in _CHIFFRE_DE.items() if chiffre in nus}
    for jour, mois, annee in toutes:  # la date du dossier donne droit à son jour de semaine et à son mois
        try:
            permis |= {_MOIS[mois - 1]} | ({_JOURS[date(2000 + annee, mois, jour).weekday()]} if annee is not None else set())
        except (ValueError, IndexError):
            pass
    trouve += sorted((morceaux & (_EN_LETTRES | _CALENDRIER)) - permis)
    trouve += sorted(set(_SIECLE.findall(reponse)) - set(_SIECLE.findall(source)))
    lettres = {m.group(1) for m in re.finditer(_DPE.pattern, source, flags=re.I)}  # la classe d'énergie est celle du dossier
    trouve += [f"classe {lettre}" for lettre in sorted({m.group(1).upper() for m in re.finditer(_DPE.pattern, reponse, flags=re.I)
                                                        if m.group(1).isupper()} - {x.upper() for x in lettres})]
    droit = {m.group(0).lower() for m in _DROIT.finditer(reponse)} - {m.group(0).lower() for m in _DROIT.finditer(source)}
    return list(dict.fromkeys(trouve)) + sorted(droit)


# --- Le point de passage --------------------------------------------------------------------------------------------

def _cout(lus, ecrits):
    return ((Decimal(lus) * TARIF_ENTREE + Decimal(ecrits) * TARIF_SORTIE) / Decimal(1_000_000)).quantize(Decimal("0.0001"))


def _borne(jetons):
    """Le compte de jetons rendu par le service, ou rien s'il est illisible : l'estimation restera comptée."""
    try:
        return min(max(int(jetons), 0), JETONS_MAXIMUM)
    except (TypeError, ValueError, OverflowError):
        return None


def _reserver(usage, auteur, objet, estimation):
    """Sous verrou, vérifie qu'il reste de quoi payer cette demande et réserve son coût estimé : deux demandes
    simultanées ne passent pas toutes les deux sous un plafond qui n'en permet qu'une."""
    with transaction.atomic():
        Reglage.objects.get_or_create(cle="ia_plafond", defaults={"valeur": str(PLAFOND_DEPART), "explication": "Pilotage de l’IA"})
        limite = _plafond({"ia_plafond": Reglage.objects.select_for_update().get(cle="ia_plafond").valeur})
        if depense_du_mois() + estimation > limite:
            return None
        return AppelIA.objects.create(usage=usage, issue=EN_COURS, auteur=auteur, objet=objet, cout=estimation)


def demander(usage, consigne, texte, repli, auteur=None, objet="", connus=(), piece=False):
    """Demande un texte à l'IA pour un usage du registre. Rend toujours une réponse utilisable : celle de l'IA si tout
    est permis, sinon `repli`, avec la raison. `connus` : la liste des noms à masquer. `piece=True` : le texte vient
    d'une pièce d'identité ou d'un justificatif de fonds, il ne part jamais. `objet` : « Mandat 12 », jamais un nom.

    Ce qui est gardé au journal : l'usage, l'issue, les tailles, le coût estimé et, pour une réponse écartée, les
    seuls mots qui l'ont fait écarter. Jamais le texte. Une demande qui n'est pas partie parce que l'IA est arrêtée
    n'y laisse rien. À ne jamais appeler dans une transaction : si elle était annulée, la dépense disparaîtrait."""
    if usage not in USAGES:
        raise ValueError(f"Usage d'IA inconnu : {usage}")
    if isinstance(connus, (str, bytes)):
        raise TypeError("connus est une liste de noms, pas un texte")
    objet = str(objet or "")[:120]
    debut = time.monotonic()

    def non(issue, noter=False):
        if noter:
            try:
                AppelIA.objects.create(usage=usage, issue=issue, auteur=auteur, objet=objet)
            except Exception:  # le journal ne doit jamais empêcher l'agent de travailler
                pass
        return Reponse(repli, False, issue)

    if piece:
        return non(INTERDIT, noter=True)
    reglages = _reglages()
    if reglages.get("ia_allumee") != "oui":
        return non(ETEINTE)
    if reglages.get(f"ia_usage_{usage}") != "oui":
        return non(USAGE_ETEINT)
    if not branchee():
        return non(SANS_SERVICE)
    table = {}
    try:
        if not isinstance(connus, (str, bytes)):  # un itérateur ne sert qu'une fois
            connus = list(connus.values() if isinstance(connus, dict) else connus or ())
        consigne_masquee, _ = masquer(str(consigne)[:2 * CONSIGNE_MAXIMUM], connus, table)
        masque, _ = masquer(str(texte)[:2 * TEXTE_MAXIMUM], connus, table)
    except Exception:  # un texte qui ne se masque pas ne part pas
        return non(PANNE)
    consigne_masquee, masque = consigne_masquee[:CONSIGNE_MAXIMUM], masque[:TEXTE_MAXIMUM]
    estimation = _cout((len(consigne_masquee) + len(masque)) // 3 + 1, SORTIE_MAXIMUM)
    try:
        appel = _reserver(usage, auteur, objet, estimation)
    except Exception:  # la base occupée ne doit pas arrêter l'agent : rien n'est parti
        return non(PANNE)
    if appel is None:
        # Une seule ligne par jour au journal : un plafond atteint ne le remplit pas.
        deja = AppelIA.objects.filter(issue=PLAFOND, quand__date=timezone.localdate()).exists()
        return non(PLAFOND, noter=not deja)

    def clore(issue, lus=None, ecrits=None, ecarts=""):
        """Sans compte lisible du service, la réservation reste comptée : jamais moins que le vrai."""
        try:
            appel.issue, appel.masques, appel.ecarts = issue, len(table), ecarts[:200]
            appel.duree_ms = int((time.monotonic() - debut) * 1000)
            if lus is not None and ecrits is not None:
                appel.jetons_lus, appel.jetons_ecrits, appel.cout = lus, ecrits, _cout(lus, ecrits)
            appel.save()
        except Exception:
            pass

    try:
        reponse, lus, ecrits = _service(consigne_masquee, masque, SORTIE_MAXIMUM)
    except Exception:  # une panne du service ne doit jamais arrêter le travail de l'agent ; elle a pu être facturée
        clore(PANNE)
        return Reponse(repli, False, PANNE)
    lus, ecrits = _borne(lus), _borne(ecrits)
    if isinstance(reponse, str) and reponse.strip() and not ecrits:  # une réponse sans jeton écrit : compte faux
        lus = ecrits = None
    if not isinstance(reponse, str) or not reponse.strip():
        clore(PANNE, lus, ecrits)
        return Reponse(repli, False, PANNE)
    reponse = reponse.strip()[:REPONSE_MAXIMUM]
    claire = demasquer(reponse, table)
    try:
        ecarts = inventions(reponse, masque)
    except Exception:  # un contrôle qui ne peut pas se faire écarte la réponse
        ecarts = ["contrôle impossible"]
    if not ecarts and (_JETON_RESTANT.search(claire) or _OUVRE in claire or _FERME in claire):
        ecarts = ["un nom ou une coordonnée mal remis"]
    if ecarts:
        clore(REFUSEE, lus, ecrits, ", ".join(ecarts[:5]) + (", …" if len(ecarts) > 5 else ""))
        return Reponse(repli, False, REFUSEE)
    clore(FAIT, lus, ecrits)
    return Reponse(claire, True, FAIT)


def journal(nombre=30):
    return [{"appel": a, "usage": USAGES[a.usage].nom if a.usage in USAGES else a.usage, "issue": ISSUES.get(a.issue, a.issue),
             "qui": (a.auteur.first_name or a.auteur.username) if a.auteur_id else ""}
            for a in AppelIA.objects.select_related("auteur")[:nombre]]


def reglages_recents(nombre=3):
    return list(Journal.objects.filter(action=ACTION_REGLAGE).select_related("auteur").order_by("-quand")[:nombre])
