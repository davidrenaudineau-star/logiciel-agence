"""Le seul point de passage vers l'IA.

Aucun autre fichier du logiciel n'appelle un fournisseur d'IA. Tout passe par `demander`, qui applique dans l'ordre :
l'interrupteur général et celui de l'usage, le plafond du mois, le masquage des coordonnées, l'appel, le contrôle de
la réponse, le journal. Quand une étape dit non, `demander` rend le texte de repli : le logiciel continue sans IA.

Aujourd'hui aucun fournisseur n'est branché : rien ne part, rien ne coûte. Brancher un fournisseur est une dépense,
donc une décision du fondateur.
"""

import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils import timezone

from .models import AppelIA, Journal, Reglage


@dataclass(frozen=True)
class Usage:
    cle: str
    nom: str
    quoi: str  # ce que l'IA fait, dit à l'agent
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

ETEINTE, USAGE_ETEINT, PLAFOND, SANS_FOURNISSEUR, INTERDIT, PANNE, REFUSEE, FAIT = (
    "eteinte", "usage_eteint", "plafond", "sans_fournisseur", "interdit", "panne", "refusee", "fait")
ISSUES = {
    FAIT: "Réponse de l’IA", ETEINTE: "IA éteinte", USAGE_ETEINT: "Usage éteint", PLAFOND: "Plafond du mois atteint",
    SANS_FOURNISSEUR: "Aucun fournisseur branché", INTERDIT: "Pièce qui ne part jamais vers l’IA",
    PANNE: "Le fournisseur n’a pas répondu", REFUSEE: "Réponse écartée : un chiffre ou une date qui ne venait pas du dossier",
}

_fournisseur = None  # une fonction (consigne, texte) -> (réponse, jetons lus, jetons écrits), ou rien


def brancher(fonction):
    """Branche le fournisseur. N'est appelée nulle part dans le logiciel tant que la dépense n'est pas décidée."""
    global _fournisseur
    _fournisseur = fonction


def branchee():
    return _fournisseur is not None


@dataclass(frozen=True)
class Reponse:
    texte: str
    par_ia: bool
    issue: str

    @property
    def pourquoi(self):
        return ISSUES[self.issue]


# --- Réglages -------------------------------------------------------------------------------------------------------

def _vrai(cle):
    return Reglage.valeur_de(cle) == "oui"


def allumee():
    return _vrai("ia_allumee")


def usage_allume(cle):
    return cle in USAGES and _vrai(f"ia_usage_{cle}")


def plafond():
    try:
        return Decimal(Reglage.valeur_de("ia_plafond", str(PLAFOND_DEPART)))
    except InvalidOperation:
        return PLAFOND_DEPART


def _debut_du_mois(maintenant=None):
    jour = timezone.localtime(maintenant or timezone.now())
    return jour.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def depense_du_mois(maintenant=None):
    total = AppelIA.objects.filter(quand__gte=_debut_du_mois(maintenant)).aggregate(t=Sum("cout"))["t"]
    return total or Decimal("0")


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
    nouveau = nouveau.quantize(Decimal("0.01"))
    avant = etat()
    voulu = {"ia_allumee": saisie.get("allumee") == "oui", "ia_plafond": nouveau}
    voulu.update({f"ia_usage_{cle}": saisie.get(f"usage_{cle}") == "oui" for cle in USAGES})
    for cle, valeur in voulu.items():
        Reglage.objects.update_or_create(cle=cle, defaults={
            "valeur": str(valeur) if cle == "ia_plafond" else ("oui" if valeur else "non"), "explication": "Pilotage de l’IA"})
    apres = etat()
    changements = []
    if avant["allumee"] != apres["allumee"]:
        changements.append("IA allumée" if apres["allumee"] else "IA éteinte")
    if avant["plafond"] != apres["plafond"]:
        changements.append(f"plafond {avant['plafond']:.2f} € → {apres['plafond']:.2f} €")
    for a, b in zip(avant["usages"], apres["usages"]):
        if a["allume"] != b["allume"]:
            changements.append(f"« {b['usage'].nom} » {'allumé' if b['allume'] else 'éteint'}")
    if changements:
        Journal.objects.create(auteur=auteur, par_ia=False, action="pilotage de l'IA réglé", objet="Agence",
                               detail=" ; ".join(changements))
    return changements


def etat(maintenant=None):
    """Tout ce que l'écran de pilotage montre."""
    depense, limite = depense_du_mois(maintenant), plafond()
    return {
        "allumee": allumee(), "branchee": branchee(), "plafond": limite, "depense": depense,
        "reste": max(limite - depense, Decimal("0")), "atteint": depense >= limite,
        "usages": [{"usage": u, "allume": usage_allume(u.cle)} for u in USAGES.values()],
        "appels": AppelIA.objects.filter(quand__gte=_debut_du_mois(maintenant)).count(),
    }


# --- Masquage -------------------------------------------------------------------------------------------------------

_MASQUES = (
    ("COURRIEL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?:[ \u00a0]?[A-Z0-9]{4}){3,7}(?:[ \u00a0]?[A-Z0-9]{1,3})?\b")),
    ("TELEPHONE", re.compile(r"(?<![\w+])(?:\+33[ \u00a0.]?|0)[1-9](?:[ \u00a0.-]?\d{2}){4}(?!\d)")),
)


def masquer(texte, connus=()):
    """Remplace les courriels, téléphones, IBAN et les noms donnés par des jetons. Rend le texte et la table pour
    remettre les vraies valeurs dans la réponse : le fournisseur ne voit jamais les coordonnées d'un client."""
    table = {}

    def jeton(sorte, valeur):
        for cle, connue in table.items():
            if connue == valeur and cle.startswith(f"[{sorte} "):
                return cle
        cle = f"[{sorte} {sum(1 for k in table if k.startswith(f'[{sorte} ')) + 1}]"
        table[cle] = valeur
        return cle

    for sorte, motif in _MASQUES:
        texte = motif.sub(lambda m, s=sorte: jeton(s, m.group(0)), texte)
    for nom in sorted({n.strip() for n in connus if n and len(n.strip()) >= 3}, key=len, reverse=True):
        texte = re.sub(rf"(?<!\w){re.escape(nom)}(?!\w)", lambda m: jeton("PERSONNE", nom), texte, flags=re.IGNORECASE)
    return texte, table


def demasquer(texte, table):
    for cle, valeur in table.items():
        texte = texte.replace(cle, valeur)
    return texte


# --- Contrôle de la réponse -----------------------------------------------------------------------------------------

_NOMBRE = re.compile(r"\d+(?:[.,\u202f\u00a0 ]\d+)*")


def _nombres(texte):
    return {re.sub(r"[.,\u202f\u00a0 ]", "", n) for n in _NOMBRE.findall(re.sub(r"\[[A-Z]+ \d+\]", "", texte))}


def chiffres_inventes(reponse, source):
    """Les nombres de la réponse qui ne sont pas dans ce qui a été fourni. L'IA n'écrit ni date, ni montant, ni prix
    de son cru : une réponse qui en contient est écartée."""
    return sorted(_nombres(reponse) - _nombres(source))


# --- Le point de passage --------------------------------------------------------------------------------------------

def _noter(usage, issue, auteur, objet, debut, lus=0, ecrits=0, masques=0):
    cout = (Decimal(lus) * TARIF_ENTREE + Decimal(ecrits) * TARIF_SORTIE) / Decimal(1_000_000)
    return AppelIA.objects.create(usage=usage, issue=issue, auteur=auteur, objet=objet[:120], jetons_lus=lus,
                                  jetons_ecrits=ecrits, cout=cout.quantize(Decimal("0.0001")), masques=masques,
                                  duree_ms=int((time.monotonic() - debut) * 1000))


def demander(usage, consigne, texte, repli, auteur=None, objet="", connus=(), piece=False):
    """Demande un texte à l'IA pour un usage du registre. Rend toujours une réponse utilisable : celle de l'IA si tout
    est permis, sinon `repli`, avec la raison. `connus` : les noms à masquer. `piece=True` : le texte vient d'une
    pièce d'identité ou d'un justificatif de fonds, il ne part jamais.

    Ce qui est gardé au journal : l'usage, l'issue, les tailles et le coût estimé. Jamais le texte."""
    if usage not in USAGES:
        raise ValueError(f"Usage d'IA inconnu : {usage}")
    debut = time.monotonic()

    def non(issue, **details):
        _noter(usage, issue, auteur, objet, debut, **details)
        return Reponse(repli, False, issue)

    if piece:
        return non(INTERDIT)
    if not allumee():
        return non(ETEINTE)
    if not usage_allume(usage):
        return non(USAGE_ETEINT)
    if depense_du_mois() >= plafond():
        return non(PLAFOND)
    if not branchee():
        return non(SANS_FOURNISSEUR)
    masque, table = masquer(texte[:TEXTE_MAXIMUM], connus)
    try:
        reponse, lus, ecrits = _fournisseur(consigne, masque)
        lus, ecrits = max(int(lus), 0), max(int(ecrits), 0)
        if not isinstance(reponse, str) or not reponse.strip():
            raise ValueError("réponse vide")
    except Exception:  # une panne du fournisseur ne doit jamais arrêter le travail de l'agent
        return non(PANNE, masques=len(table))
    if chiffres_inventes(reponse, consigne + "\n" + masque):
        return non(REFUSEE, lus=lus, ecrits=ecrits, masques=len(table))
    _noter(usage, FAIT, auteur, objet, debut, lus=lus, ecrits=ecrits, masques=len(table))
    return Reponse(demasquer(reponse.strip(), table), True, FAIT)


def journal(nombre=30):
    return [{"appel": a, "usage": USAGES[a.usage].nom if a.usage in USAGES else a.usage, "issue": ISSUES.get(a.issue, a.issue)}
            for a in AppelIA.objects.select_related("auteur")[:nombre]]
