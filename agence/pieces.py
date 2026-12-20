"""Les pièces et les diagnostics d'une maison : ce qu'il faut réunir, pour quand, et ce qui est encore valable.

La liste dépend de la maison (année de construction, gaz, fosse, piscine…) : quelques questions suffisent.
Deux échéances : ce qu'il faut avant de publier l'annonce, puis ce qu'il faut avant le compromis.
Les durées de validité sont celles des textes au 20 décembre 2026 ; elles sont réunies ici pour être relues
d'un seul regard quand la règle change. Les diagnostics se commandent et se reçoivent en une fois, comme
dans la vraie vie : un cabinet, un passage, un rapport.
"""

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone
from django.utils.formats import date_format

from . import horaires
from .models import Feuille, Journal, Maison, Mandat, Piece, Proprietaire, Reglage, Tache

TAILLE_MAXIMUM = 15 * 1024 * 1024
FEUILLES_MAXIMUM = 30
SIGNATURES = {b"%PDF": "pdf", b"\xff\xd8\xff": "jpg", b"\x89PNG": "png"}
TYPES = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}
DPE_NOUVEAU = date(2021, 7, 1)  # un diagnostic de performance énergétique fait avant ce jour n'est plus valable
AMIANTE_NOUVEAU = date(2013, 4, 1)  # un repérage d'amiante fait avant ce jour est à refaire pour vendre
BIENTOT = 45  # jours : en dessous, la ligne prévient que le document va périmer
LETTRES = "ABCDEFG"
RESULTATS = {
    "amiante": {"absence": "Pas d’amiante repéré", "presence": "Amiante repéré"},
    "plomb": {"absence": "Pas de plomb au-dessus du seuil", "presence": "Plomb au-dessus du seuil"},
    "termites": {"absence": "Pas de termites", "presence": "Termites repérés"},
    "electricite": {"absence": "Sans anomalie", "presence": "Avec anomalies"},
    "gaz": {"absence": "Sans anomalie", "presence": "Avec anomalies"},
    "assainissement": {"absence": "Conforme", "presence": "Non conforme"},
    "raccordement": {"absence": "Conforme", "presence": "Non conforme"},
}
# (champ de la maison, question, qui répond)
QUESTIONS = (
    ("electricite_ancienne", "L’installation électrique a plus de quinze ans (une rénovation partielle ne compte pas)", "vendeur"),
    ("gaz_ancien", "Il y a du gaz, installé depuis plus de quinze ans", "vendeur"),
    ("assainissement_individuel", "La maison a une fosse (pas de tout-à-l’égout)", "vendeur"),
    ("piscine", "Il y a une piscine enterrée", "vendeur"),
    ("lotissement", "La maison est dans un lotissement", "vendeur"),
    ("copropriete", "La maison est en copropriété (parties communes, charges)", "vendeur"),
    ("travaux_recents", "De gros travaux ont moins de dix ans (extension, toiture, piscine)", "vendeur"),
    ("panneaux_solaires", "Il y a des panneaux solaires", "vendeur"),
    ("forage", "Il y a un forage ou un puits", "vendeur"),
    ("cuve", "Il y a une cuve à fioul ou une citerne de gaz", "vendeur"),
    ("zone_termites", "La commune est en zone à termites (arrêté du préfet)", "agence"),
)


@dataclass(frozen=True)
class Ligne:
    cle: str
    nom: str
    groupe: str  # diagnostics, papiers
    quand: str  # annonce, compromis, utile
    par: str  # diagnostiqueur, vendeur, agence
    aide: str
    vendeur: str = ""  # la demande telle qu'elle est écrite au vendeur, avec où trouver le papier


CATALOGUE = (
    Ligne("dpe", "Performance énergétique (DPE)", "diagnostics", "annonce", "diagnostiqueur",
          "Valable dix ans. Ses deux lettres, ses chiffres et la dépense d’énergie vont sur l’annonce."),
    Ligne("audit", "Audit énergétique", "diagnostics", "annonce", "diagnostiqueur",
          "Dû pour une maison classée E, F ou G, sauf en copropriété. Valable cinq ans. Il se remet à "
          "l’acheteur dès la première visite."),
    Ligne("erp", "État des risques", "diagnostics", "annonce", "diagnostiqueur",
          "Valable six mois : il est souvent à refaire avant l’acte. Il couvre aussi le bruit des aérodromes "
          "et l’obligation de débroussailler. Il se remet à l’acheteur dès la première visite."),
    Ligne("amiante", "Amiante", "diagnostics", "compromis", "diagnostiqueur",
          "Pour un permis de construire d’avant juillet 1997. Sans limite de durée s’il n’y a pas d’amiante ; "
          "un repérage d’avant avril 2013 est à refaire."),
    Ligne("plomb", "Plomb", "diagnostics", "compromis", "diagnostiqueur",
          "Pour une maison d’avant 1949. Sans limite de durée s’il n’y a pas de plomb, un an sinon."),
    Ligne("electricite", "Électricité", "diagnostics", "compromis", "diagnostiqueur",
          "Pour une installation de plus de quinze ans. Valable trois ans."),
    Ligne("gaz", "Gaz", "diagnostics", "compromis", "diagnostiqueur",
          "Pour une installation de plus de quinze ans. Valable trois ans."),
    Ligne("termites", "Termites", "diagnostics", "compromis", "diagnostiqueur",
          "Dans les communes visées par un arrêté du préfet. Valable six mois."),
    Ligne("assainissement", "Contrôle de la fosse", "diagnostics", "compromis", "agence",
          "Contrôle du service des eaux, pour une maison sans tout-à-l’égout. Valable trois ans. L’agence "
          "prépare la demande, le vendeur la signe."),
    Ligne("raccordement", "Raccordement au tout-à-l’égout", "diagnostics", "compromis", "agence",
          "Certaines communes imposent un contrôle du raccordement avant la vente, et les notaires le "
          "demandent : à vérifier auprès du service des eaux."),
    Ligne("titre", "Titre de propriété", "papiers", "compromis", "vendeur",
          "La copie complète : le notaire en a besoin pour préparer le compromis. Si le vendeur ne l’a plus, "
          "son notaire en garde une copie.",
          "Votre titre de propriété (l’acte reçu du notaire à l’achat). Le plus simple : donnez-moi le nom de "
          "votre notaire, je le lui demande. Si vous l’avez sous la main, une photo de chaque page convient aussi."),
    Ligne("taxe", "Dernier avis de taxe foncière", "papiers", "compromis", "vendeur",
          "Son montant est demandé par presque tous les acheteurs.",
          "Votre dernier avis de taxe foncière : reçu à l’automne, ou sur impots.gouv.fr, rubrique Documents."),
    Ligne("etat_civil", "Livret de famille, contrat de mariage", "papiers", "compromis", "vendeur",
          "Le notaire en a besoin pour chaque vendeur : livret de famille, contrat de mariage ou de PACS, "
          "jugement de divorce.",
          "Votre livret de famille et, s’il y en a un, votre contrat de mariage ou de PACS (ou le jugement de "
          "divorce) : le notaire les demande à chaque vendeur."),
    Ligne("lotissement", "Papiers du lotissement", "papiers", "compromis", "vendeur",
          "Règlement, cahier des charges, statuts et dernières charges de l’association.",
          "Les papiers du lotissement : règlement, cahier des charges, et le dernier appel de charges de "
          "l’association."),
    Ligne("copropriete", "Dossier de copropriété", "papiers", "compromis", "vendeur",
          "Règlement, trois derniers procès-verbaux d’assemblée, charges, carnet d’entretien, fiche "
          "synthétique, surface « Carrez » du lot.",
          "Les papiers de la copropriété : règlement, les trois derniers comptes rendus d’assemblée et vos "
          "derniers appels de charges. Le syndic peut vous les renvoyer."),
    Ligne("dommages", "Assurances des travaux récents", "papiers", "compromis", "vendeur",
          "Pour de gros travaux de moins de dix ans : assurance dommages-ouvrage, attestations décennales des "
          "entreprises.",
          "Pour vos travaux de moins de dix ans : les attestations d’assurance des entreprises (« décennale ») "
          "et, si vous en aviez pris une, l’assurance dommages-ouvrage."),
    Ligne("solaire", "Panneaux solaires", "papiers", "compromis", "vendeur",
          "Facture, contrat de rachat de l’électricité, attestation de conformité.",
          "Pour les panneaux solaires : la facture d’installation et le contrat de rachat de l’électricité."),
    Ligne("forage", "Forage ou puits", "papiers", "compromis", "vendeur",
          "La déclaration en mairie.",
          "Pour le forage ou le puits : le récépissé de la déclaration en mairie, si vous l’avez."),
    Ligne("cuve", "Cuve ou citerne", "papiers", "compromis", "vendeur",
          "Contrat de la citerne de gaz ; certificat de neutralisation d’une cuve à fioul qui ne sert plus.",
          "Pour la cuve ou la citerne : le contrat du fournisseur de gaz, ou le certificat de neutralisation "
          "de la cuve à fioul si elle ne sert plus."),
    Ligne("travaux", "Permis et factures de travaux", "papiers", "utile", "vendeur",
          "Extension, piscine, toiture : autorisations de la mairie, conformité, factures.",
          "Pour vos travaux (extension, toiture, piscine) : les autorisations de la mairie et les factures."),
    Ligne("piscine", "Sécurité de la piscine", "papiers", "utile", "vendeur",
          "L’attestation du dispositif : barrière, alarme, couverture ou abri.",
          "Pour la piscine : la notice ou la facture de l’alarme, de la barrière, du volet ou de l’abri."),
    Ligne("plans", "Plans de la maison", "papiers", "utile", "vendeur", "Même anciens : ils servent à l’annonce.",
          "Les plans de la maison, même anciens."),
    Ligne("entretien", "Entretien du chauffage", "papiers", "utile", "vendeur",
          "Dernière attestation d’entretien de la chaudière ou de ramonage.",
          "La dernière attestation d’entretien de la chaudière, de la pompe à chaleur ou de ramonage."),
)
PAR_CLE = {ligne.cle: ligne for ligne in CATALOGUE}
QUAND = {"annonce": "Avant l’annonce", "compromis": "Avant le compromis", "utile": "Utile"}
# Ce qui dépend d'une réponse : (champ, la réponse qui rend la pièce due, le motif quand elle ne l'est pas).
CONDITIONS = {
    "electricite": ("electricite_ancienne", True, "Installation de moins de quinze ans"),
    "gaz": ("gaz_ancien", True, "Pas de gaz, ou installation récente"),
    "assainissement": ("assainissement_individuel", True, "Tout-à-l’égout"),
    "raccordement": ("assainissement_individuel", False, "Maison avec une fosse"),
    "termites": ("zone_termites", True, "Commune hors zone"),
    "piscine": ("piscine", True, "Pas de piscine"),
    "lotissement": ("lotissement", True, "Pas de lotissement"),
    "copropriete": ("copropriete", True, "Pas de copropriété"),
    "dommages": ("travaux_recents", True, "Pas de gros travaux récents"),
    "solaire": ("panneaux_solaires", True, "Pas de panneaux"),
    "forage": ("forage", True, "Ni forage ni puits"),
    "cuve": ("cuve", True, "Ni cuve ni citerne"),
}
JAMAIS_ECARTEES = ("titre", "taxe", "etat_civil")


def _plus(jour, annees=0, mois=0):
    """La même date quelques années ou mois plus tard (un 29 février ou un 31 retombe sur la fin du mois)."""
    from calendar import monthrange
    total = jour.month - 1 + mois
    annee, mois = jour.year + annees + total // 12, total % 12 + 1
    return date(annee, mois, min(jour.day, monthrange(annee, mois)[1]))


def fin_de_validite(cle, fait_le, resultat=""):
    """Le dernier jour où le document vaut encore. None : pas de limite."""
    if not fait_le:
        return None
    if cle == "dpe":
        return _plus(fait_le, annees=10)
    if cle == "audit":
        return _plus(fait_le, annees=5)
    if cle in ("electricite", "gaz", "assainissement"):
        return _plus(fait_le, annees=3)
    if cle in ("erp", "termites"):
        return _plus(fait_le, mois=6)
    if cle == "plomb" and resultat == "presence":
        return _plus(fait_le, annees=1)
    if cle == "amiante" and fait_le < AMIANTE_NOUVEAU:
        return AMIANTE_NOUVEAU - timedelta(days=1)
    return None


def concernee(ligne, maison):
    """La maison doit-elle cette pièce ? (oui ou non, pourquoi). None : il manque une réponse."""
    cle, annee = ligne.cle, maison.annee_construction
    if cle == "audit":
        if maison.copropriete:
            return False, "Maison en copropriété"
        if not maison.classe_energie:
            return None, "Dépend de la lettre du DPE"
        return maison.audit_energetique_requis, f"Maison classée {maison.classe_energie.upper()}"
    if cle == "amiante":
        if not annee:
            return None, "Année de construction à préciser"
        if 1997 <= annee <= 1999:
            return True, "Permis peut-être d’avant juillet 1997"
        return annee < 1997, f"Construite en {annee}"
    if cle == "plomb":
        if not annee:
            return None, "Année de construction à préciser"
        if 1949 <= annee <= 1950:  # l'année est donnée « à peu près » : même prudence que pour l'amiante
            return True, "Permis peut-être d’avant 1949"
        return annee < 1949, f"Construite en {annee}"
    if cle in CONDITIONS:
        champ, attendu, motif = CONDITIONS[cle]
        reponse = getattr(maison, champ)
        if cle == "termites" and zone_termites_connue(maison):  # le réglage du titulaire l'emporte sur un ancien « non »
            return True, "Zone classée (réglage de l’agence)"
        if reponse is None:
            qui = next(q for c, _, q in QUESTIONS if c == champ)
            return None, "À vérifier par l’agence" if qui == "agence" else "Question à poser au vendeur"
        return reponse is attendu, "" if reponse is attendu else motif
    return True, ""


def zones_termites():
    return ", ".join(z.strip() for z in (Reglage.valeur_de("zones_termites", "") or "").split(",") if z.strip())


def zone_termites_connue(maison):
    """Le titulaire note une fois les zones classées (débuts de codes postaux, séparés par des virgules)."""
    zones = zones_termites().split(", ") if zones_termites() else []
    return bool(maison.code_postal) and any(maison.code_postal.startswith(z) for z in zones)


@transaction.atomic
def regler_les_zones_termites(auteur, texte):
    """Des débuts de codes postaux (13 : tout le département ; 13510 : une commune). Le changement reste au journal."""
    zones = [z.strip() for z in texte.replace(";", ",").replace(" ", ",").split(",") if z.strip()]
    zones = [z.strip() for z in texte.replace(";", ",").split(",") if z.strip()]
    if any(not (z.isascii() and z.isdigit() and len(z) in (2, 5)) for z in zones):
        raise ValidationError("Écrivez des débuts de codes postaux, séparés par des virgules : 13 (le département), ou 13510, 13090.")
    valeur = ", ".join(dict.fromkeys(zones))
    if len(valeur) > 120:
        raise ValidationError("C’est trop long : notez le département (13) plutôt que chaque commune.")
    Reglage.objects.update_or_create(cle="zones_termites", defaults={
        "valeur": valeur, "explication": "Débuts de codes postaux classés en zone à termites par arrêté du préfet"})
    Journal.objects.create(auteur=auteur, par_ia=False, action="zones à termites réglées", objet="Agence",
                           detail=valeur or "aucune")


def quand(ligne, maison):
    """L'échéance d'une ligne. Les papiers de travaux deviennent nécessaires quand les travaux sont récents."""
    return "compromis" if ligne.cle == "travaux" and maison.travaux_recents else ligne.quand


def ecartable(ligne, maison):
    """Ce qu'on peut écarter à la main : les papiers que le vendeur n'a pas, et deux diagnostics au cas par cas."""
    if ligne.cle == "raccordement":
        return True
    if ligne.cle == "amiante":
        return bool(maison.annee_construction) and 1997 <= maison.annee_construction <= 1999
    if ligne.cle == "plomb":
        return bool(maison.annee_construction) and 1949 <= maison.annee_construction <= 1950
    return ligne.groupe == "papiers" and ligne.cle not in JAMAIS_ECARTEES


def questions_sans_reponse(maison):
    manque = [nom for champ, nom, _ in QUESTIONS if getattr(maison, champ) is None
              and not (champ == "zone_termites" and zone_termites_connue(maison))]
    return (["Année de construction"] if not maison.annee_construction else []) + manque


def _minuscule(texte):
    return texte[0].lower() + texte[1:] if texte else texte


def lignes(maison, aujourd_hui=None):
    """Toute la liste, ligne par ligne : où en est chaque pièce, et ce qu'elle bloque."""
    aujourd_hui = aujourd_hui or timezone.localdate()
    pieces = {p.cle: p for p in maison.pieces.exclude(cle="")}
    sans_mandat = bool(peut_commander(maison))
    resultat = []
    for ligne in CATALOGUE:
        piece = pieces.get(ligne.cle)
        due, motif = concernee(ligne, maison)
        fin = piece.valable_jusqu_au if piece else None
        if piece and piece.etat == Piece.Etat.SANS_OBJET and ecartable(ligne, maison):
            due, motif = False, piece.note or ""
        recue = piece and piece.etat == Piece.Etat.RECUE  # un document rangé reste visible, même s'il n'est plus dû
        if due is False and not recue:
            etat, detail = "sans_objet", f"Sans objet\u00a0· {_minuscule(motif)}" if motif else "Sans objet"
        elif recue:
            if fin and fin < aujourd_hui:
                etat, detail = "perimee", f"Périmé depuis le {_jour(fin)} : à refaire"
            elif fin and fin <= aujourd_hui + timedelta(days=BIENTOT):
                etat, detail = "bientot", f"Expire le {_jour(fin)}"
            else:
                etat = "recue"
                detail = f"Valable\u00a0jusqu’au\u00a0{_jour(fin)}" if fin else f"Reçu le {_jour(piece.recue_le)}"
            if ligne.cle == "dpe" and etat != "perimee":
                detail = f"Énergie {maison.classe_energie}\u00a0· climat {maison.classe_climat}\u00a0· {_minuscule(detail)}"
            elif piece.resultat and ligne.cle in RESULTATS and etat != "perimee":
                detail = f"{RESULTATS[ligne.cle][piece.resultat]}\u00a0· {_minuscule(detail)}"
        elif due is None:
            etat, detail = "a_preciser", motif
        elif piece and piece.etat == Piece.Etat.DEMANDEE:
            etat = "demandee"
            if ligne.par == "vendeur":
                detail = f"Demandé au vendeur le {_jour(piece.demandee_le)}"
            else:
                detail = ("Commandé le " if ligne.par == "diagnostiqueur" else "Demandé le ") + _jour(piece.demandee_le)
                if piece.visite_le:
                    detail += f"\u00a0· passage\u00a0le\u00a0{_jour(piece.visite_le)}"
        else:
            etat = "a_demander"
            detail = {"vendeur": "À demander au vendeur", "agence": "À demander au service des eaux"}.get(
                ligne.par, "Le vendeur l’a-t-il déjà ?" if sans_mandat else "À commander")
            if motif:
                detail += f"\u00a0· {_minuscule(motif)}"
        echeance = quand(ligne, maison)
        if echeance == "utile" and etat in ("a_demander", "demandee"):
            detail = f"Facultatif\u00a0· {_minuscule(detail)}"
        # L'audit attend la lettre du DPE : tant qu'on ne la connaît pas, il ne compte pas comme un manque.
        manque = etat in ("a_demander", "demandee", "perimee", "a_preciser") and not (
            ligne.cle == "audit" and etat == "a_preciser")
        resultat.append({"ligne": ligne, "piece": piece, "etat": etat, "detail": detail, "fait": etat in ("recue", "bientot"),
                         "quand": echeance, "manque": manque and echeance != "utile", "alerte": etat in ("perimee", "bientot"),
                         "cours": etat == "demandee", "ecartable": ecartable(ligne, maison)})
    return resultat


def _jour(jour):
    from .estimer import MOIS_COURTS
    return f"{jour.day}\u00a0{MOIS_COURTS[jour.month - 1]}\u00a0{jour.year}" if jour else ""


def _jour_long(jour):
    texte = date_format(jour, "l j F")
    return texte.replace(" 1 ", " 1er ", 1)


def manques(maison, echeance):
    """Ce qui manque encore pour cette échéance : les noms, prêts à être affichés."""
    return [l["ligne"].nom for l in lignes(maison) if l["manque"] and l["quand"] == echeance]


def resume(maison):
    """En une ligne pour la fiche de la maison. Rien tant que le dossier n'a pas commencé."""
    toutes = lignes(maison)
    if not maison.pieces.exclude(cle="").exists() and questions_sans_reponse(maison):
        return "À commencer : quelques questions sur la maison"
    dues = [l for l in toutes if l["etat"] != "sans_objet" and l["quand"] != "utile"]
    recues = len([l for l in dues if l["fait"]])
    perimees = len([l for l in toutes if l["etat"] == "perimee"])
    avant = len([l for l in dues if l["manque"] and l["quand"] == "annonce"])
    suite = (f"{perimees} à refaire" if perimees else
             f"{avant} manque{'nt' if avant > 1 else ''} pour l’annonce" if avant else
             "prêt pour l’annonce" if recues < len(dues) else "dossier complet")
    return f"{recues} sur {len(dues)} · {suite}"


def repondre(maison, annee, reponses):
    """Les réponses sur la maison : elles disent quels diagnostics et quels papiers sont dus."""
    if annee is not None:
        if not 1500 <= annee <= timezone.localdate().year:
            raise ValidationError("L’année de construction n’est pas possible.")
        maison.annee_construction = annee
    for champ, _, _ in QUESTIONS:
        if champ in reponses:
            setattr(maison, champ, reponses[champ])
    maison.save()


def _ligne(cle):
    if cle not in PAR_CLE:
        raise ValidationError("Cette pièce n’est pas dans la liste.")
    return PAR_CLE[cle]


def _piece(maison, ligne):
    piece = maison.pieces.filter(cle=ligne.cle).first()
    if piece is None:
        visible = Piece.Visibilite.VENDEUR if ligne.groupe == "diagnostics" else Piece.Visibilite.AGENCE
        piece = Piece(maison=maison, cle=ligne.cle, type=ligne.nom[:60], etat=Piece.Etat.A_DEMANDER, visibilite=visible)
    return piece


def _verrouiller(maison):
    """Deux envois en même temps pour la même maison passent l'un après l'autre."""
    Maison.objects.select_for_update().filter(pk=maison.pk).first()


def peut_commander(maison, maintenant=None):
    """L'agence ne commande rien sans mandat signé, ni pendant le délai de rétractation sans demande écrite."""
    mandat = maison.mandats.order_by("-pk").first()
    if mandat is None or mandat.etat != Mandat.Etat.SIGNE:
        return "Le mandat n’est pas signé : l’agence ne commande rien pour l’instant. Notez seulement ce que le " \
               "vendeur a déjà."
    if mandat.en_retractation(maintenant) and not mandat.demande_expresse_le:
        dernier = mandat.dernier_jour_retractation
        return f"Délai de rétractation en cours jusqu’au {_jour(dernier)} inclus : ne commandez rien avant, sauf " \
               "si le vendeur l’a demandé par écrit (à noter sur le mandat)."
    return ""


def _demander(maison, ligne, maintenant, cabinet="", visite_le=None, visite_heure=None):
    piece = _piece(maison, ligne)
    piece.etat, piece.demandee_le = Piece.Etat.DEMANDEE, timezone.localdate(maintenant)
    piece.cabinet, piece.visite_le, piece.visite_heure = cabinet[:80], visite_le, visite_heure if visite_le else None
    piece.vendeur_prevenu_le = None
    piece.save()
    return piece


@transaction.atomic
def demander(maison, cle, auteur, maintenant=None):
    """Une pièce est demandée, ou un diagnostic commandé : on garde le jour."""
    ligne = _ligne(cle)
    _verrouiller(maison)
    etat = next(l for l in lignes(maison) if l["ligne"].cle == cle)["etat"]
    if etat in ("sans_objet", "a_preciser"):
        raise ValidationError("Cette pièce n’est pas due pour cette maison, ou une réponse manque encore.")
    if etat == "demandee":  # un second appui, ou un onglet resté ouvert : la commande garde son cabinet et son jour
        return _piece(maison, ligne)
    if etat in ("recue", "bientot"):
        raise ValidationError("Cette pièce est déjà reçue.")
    if ligne.par == "diagnostiqueur":
        refus = peut_commander(maison, maintenant)
        if refus:
            raise ValidationError(refus)
    return _demander(maison, ligne, maintenant)


def a_commander(maison):
    """Les diagnostics que le cabinet doit encore faire."""
    return [l for l in lignes(maison) if l["ligne"].par == "diagnostiqueur" and l["etat"] in ("a_demander", "perimee")]


def attendus_du_cabinet(maison):
    """Les diagnostics qui peuvent se trouver dans le rapport qu'on reçoit."""
    return [l for l in lignes(maison) if l["ligne"].par == "diagnostiqueur"
            and l["etat"] in ("a_demander", "demandee", "perimee", "a_preciser")]


def questions_avant_commande(maison):
    """Ce qu'il faut savoir avant d'appeler le cabinet, pour qu'il ne revienne pas une seconde fois."""
    return [l["ligne"].nom for l in lignes(maison) if l["ligne"].par == "diagnostiqueur" and l["etat"] == "a_preciser"
            and l["ligne"].cle != "audit"]


@transaction.atomic
def commander(maison, auteur, cabinet="", visite_le=None, visite_heure=None, maintenant=None):
    """Tous les diagnostics dus se commandent en une fois : un cabinet, un passage. Le jour se change ensuite."""
    refus = peut_commander(maison, maintenant)
    if refus:
        raise ValidationError(refus)
    aujourd_hui = timezone.localdate(maintenant)
    if visite_le and not aujourd_hui <= visite_le <= aujourd_hui + timedelta(days=366):
        raise ValidationError("Le jour de passage n’est pas possible : il est passé, ou dans plus d’un an.")
    _verrouiller(maison)
    en_suspens = questions_avant_commande(maison)
    if en_suspens:
        raise ValidationError("Avant de commander, répondez aux questions sur la maison : il reste à trancher "
                              + ", ".join(_minuscule(nom) for nom in en_suspens) + ". Sinon le cabinet devra revenir.")
    cabinet = cabinet.replace("\x00", "").strip()[:80]
    visite_heure = visite_heure if visite_le else None
    faits = [_demander(maison, l["ligne"], maintenant, cabinet, visite_le, visite_heure) for l in a_commander(maison)]
    deja = [l["piece"] for l in lignes(maison) if l["ligne"].par == "diagnostiqueur" and l["etat"] == "demandee"
            and l["piece"] not in faits]
    if not faits and not (deja and (cabinet or visite_le)):
        raise ValidationError("Il n’y a rien de nouveau à commander.")
    for piece in deja:  # le jour de passage arrive souvent après la commande, et il peut changer
        change = (piece.visite_le, piece.visite_heure) != (visite_le, visite_heure)
        piece.cabinet, piece.visite_le, piece.visite_heure = cabinet or piece.cabinet, visite_le, visite_heure
        if change:
            piece.vendeur_prevenu_le = None
        piece.save()
    Journal.objects.create(auteur=auteur, par_ia=False, action="diagnostics commandés", objet=f"Maison {maison.pk}",
                           detail=", ".join(p.type for p in faits + deja)[:500])
    return faits + deja


@transaction.atomic
def demander_au_vendeur(maison, auteur, maintenant=None):
    """Le message est parti : tout ce qui manque côté vendeur passe à « demandé », et une relance se programme."""
    maintenant = maintenant or timezone.now()
    _verrouiller(maison)
    faites = [_demander(maison, l["ligne"], maintenant) for l in lignes(maison)
              if l["ligne"].par == "vendeur" and l["etat"] in ("a_demander", "perimee")]
    if not faites:
        raise ValidationError("Il n’y a rien de nouveau à demander au vendeur.")
    _relance(maison, auteur, maintenant, creer=True)
    return faites


def _relance(maison, auteur, maintenant, creer=False):
    """Une seule relance, le lendemain ouvré du jour annoncé au vendeur ; elle disparaît quand plus rien n'est
    attendu de lui. Elle ne naît qu'avec une demande : une relance déjà faite ne revient pas à chaque réception."""
    ouvertes = maison.taches.filter(faite_le__isnull=True, titre__startswith="Relancer ", titre__endswith=" pour les pièces")
    attendues = [l for l in lignes(maison) if l["ligne"].par == "vendeur" and l["etat"] == "demandee"
                 and l["quand"] != "utile"]
    if not attendues:
        ouvertes.delete()
        return
    if ouvertes.exists() or not creer:
        return
    a_qui = vendeurs(maison)  # jamais une personne protégée ni une société : son représentant
    lien = None if a_qui else maison.proprietaires.exclude(represente_par="").order_by("pk").first()
    nom = str(a_qui[0]) if a_qui else (lien.represente_par if lien else "le vendeur")
    jour = _jour_ouvre(_echeance(maison, maintenant) + timedelta(days=1))
    quand = timezone.make_aware(datetime.combine(jour, time(10, 0)))
    Tache.objects.create(
        titre=f"Relancer {nom[:150]} pour les pièces", genre="appel" if a_qui else "", maison=maison,
        personne=a_qui[0] if a_qui else None, responsable=maison.responsable or auteur, pour_le=quand)


# Les fichiers

def _verifier(fichier):
    """Sa taille, et ce qu'il est vraiment (les premiers octets, pas le nom)."""
    if fichier.size > TAILLE_MAXIMUM:
        raise ValidationError("Ce fichier dépasse 15 Mo. Scannez-le en qualité plus basse, ou en plusieurs fois.")
    fichier.seek(0)
    debut = fichier.read(8)
    genre = next((g for signature, g in SIGNATURES.items() if debut.startswith(signature)), None)
    if genre is None:
        raise ValidationError("Seuls un PDF ou une photo (JPEG, PNG) sont acceptés.")
    fichier.seek(0)
    empreinte = hashlib.sha256()
    for morceau in fichier.chunks():
        empreinte.update(morceau)
    fichier.seek(0)
    return genre, empreinte.hexdigest()


def _ranger(maison, cle, fichiers):
    """Vérifie tout avant de ranger quoi que ce soit, puis range chaque fichier une seule fois."""
    vus, a_ranger = set(), []
    for fichier in fichiers:
        genre, empreinte = _verifier(fichier)
        if empreinte not in vus:
            vus.add(empreinte)
            a_ranger.append((fichier, genre, empreinte))
    ranges = []
    try:
        for fichier, genre, empreinte in a_ranger:
            chemin = default_storage.save(f"pieces/{maison.pk}/{cle}-{uuid4().hex[:12]}.{genre}", fichier)
            ranges.append((chemin, (getattr(fichier, "name", "") or "").replace("\x00", "")[-120:], empreinte))
    except Exception:
        _effacer([chemin for chemin, _, _ in ranges])
        raise
    return ranges


def _effacer(chemins):
    """Ne retire du stockage que ce qu'aucune pièce ne montre plus (un rapport sert à plusieurs lignes)."""
    for chemin in set(chemins):
        if not Feuille.objects.filter(fichier=chemin).exists():
            default_storage.delete(chemin)


def _effacer_apres(chemins):
    chemins = list(chemins)
    if chemins:
        transaction.on_commit(lambda: _effacer(chemins))


def _nombre(texte, nom, maximum, minimum=1):
    brut = "".join((texte or "").split()).replace("\u202f", "").replace("€", "")
    if not (brut.isascii() and brut.isdigit() and len(brut) <= 7 and minimum <= int(brut) <= maximum):
        raise ValidationError(f"{nom} : écrivez un nombre entier.")
    return int(brut)


def _lire_le_dpe(dpe, fait_le):
    """Ce que le DPE doit donner pour que l'annonce soit complète."""
    if fait_le < DPE_NOUVEAU:
        raise ValidationError("Un DPE fait avant le 1er juillet 2021 n’est plus valable : il faut le refaire.")
    energie, climat = (dpe.get("energie") or "").strip().upper(), (dpe.get("climat") or "").strip().upper()
    if len(energie) != 1 or energie not in LETTRES or len(climat) != 1 or climat not in LETTRES:
        raise ValidationError("Indiquez les deux lettres du DPE : énergie et climat.")
    if not (dpe.get("depense_min") or "").strip() or not (dpe.get("depense_max") or "").strip():
        raise ValidationError("Indiquez la dépense d’énergie estimée par le DPE, de tant à tant : elle doit figurer "
                              "sur l’annonce.")
    bas = _nombre(dpe.get("depense_min"), "Dépense d’énergie", 99_999)
    haut = _nombre(dpe.get("depense_max"), "Dépense d’énergie", 99_999)
    if bas > haut:
        bas, haut = haut, bas
    annee = _nombre(dpe.get("annee_prix"), "Année des prix de l’énergie", timezone.localdate().year)
    if annee < 2021:
        raise ValidationError("L’année des prix de l’énergie est écrite sous la dépense estimée : 2021 ou après.")
    numero = "".join((dpe.get("numero") or "").split()).upper()
    if numero and not (numero.isascii() and numero.isalnum() and len(numero) <= 20):
        raise ValidationError("Le numéro du DPE se compose de chiffres et de lettres : 2613E0123456A.")
    return {"classe_energie": energie, "classe_climat": climat,
            "dpe_consommation": _nombre(dpe.get("consommation"), "Consommation (kWh par m² et par an)", 2000),
            "dpe_emissions": _nombre(dpe.get("emissions"), "Émissions (kg de CO₂ par m² et par an)", 500, 0),
            "dpe_depense_min": bas, "dpe_depense_max": haut, "dpe_annee_prix": annee, "dpe_numero": numero}


def depense_affichee(maison):
    from .estimer import _milliers
    if not maison.dpe_depense_min:
        return maison.depenses_energie
    return (f"entre {_milliers(maison.dpe_depense_min)} et {_milliers(maison.dpe_depense_max)} € par an "
            f"(prix de l’énergie de {maison.dpe_annee_prix})")


def _controler(ligne, piece, fait_le, resultat, note, avec_fichier, aujourd_hui, dpe, empreintes=()):
    """Tout ce qui peut faire refuser une réception, avant d'écrire quoi que ce soit."""
    cle = ligne.cle
    if ligne.groupe == "diagnostics" and not fait_le:
        raise ValidationError(f"{ligne.nom} : indiquez la date du diagnostic, elle est sur sa première page.")
    if fait_le and (fait_le > aujourd_hui or fait_le.year < 1900):
        raise ValidationError("La date du document n’est pas possible.")
    valeurs = _lire_le_dpe(dpe or {}, fait_le) if cle == "dpe" else {}
    if cle in RESULTATS and resultat not in RESULTATS[cle]:
        raise ValidationError(f"{ligne.nom} : indiquez la conclusion du diagnostic.")
    deja = bool(piece.pk and piece.feuilles.exists())
    if not avec_fichier and not deja and not note.strip():
        raise ValidationError("Ajoutez le fichier, ou notez où se trouve la pièce (« vue sur papier chez le vendeur »).")
    nouveau = bool(deja and ligne.groupe == "diagnostics" and piece.date_document and fait_le != piece.date_document)
    if nouveau and not avec_fichier:
        raise ValidationError("La date change : c’est un nouveau document. Ajoutez son fichier, il remplacera l’ancien.")
    if nouveau and empreintes and set(empreintes) <= set(piece.feuilles.values_list("empreinte", flat=True)):
        raise ValidationError(f"{ligne.nom} : la date change mais le fichier est le même qu’avant. Ajoutez le "
                              "nouveau document.")
    return valeurs, nouveau


def _inscrire(maison, ligne, piece, auteur, ranges, fait_le, resultat, note, valeurs, nouveau, aujourd_hui):
    cle = ligne.cle
    anciens = []
    if nouveau:
        anciens = list(piece.feuilles.values_list("fichier", flat=True))
        piece.feuilles.all().delete()
        piece.fichier = piece.nom_fichier = ""
    deja = set(piece.feuilles.values_list("empreinte", flat=True)) if piece.pk else set()
    ranges = [r for r in ranges if r[2] not in deja]
    if len(deja) + len(ranges) > FEUILLES_MAXIMUM:
        raise ValidationError(f"Une pièce tient en {FEUILLES_MAXIMUM} fichiers au plus : regroupez les pages dans un PDF.")
    if ranges and not piece.fichier:
        piece.fichier, piece.nom_fichier = ranges[0][0], ranges[0][1]
    if piece.etat != Piece.Etat.RECUE or nouveau or not piece.recue_le:
        piece.recue_le, piece.vendeur_prevenu_le = aujourd_hui, None
    piece.etat, piece.visite_le, piece.visite_heure = Piece.Etat.RECUE, None, None
    piece.date_document, piece.resultat = fait_le, resultat if cle in RESULTATS else ""
    piece.note, piece.ajoutee_par = note.replace("\x00", "").strip()[:200], auteur
    piece.valable_jusqu_au = fin_de_validite(cle, fait_le, piece.resultat)
    piece.save()
    for chemin, nom, empreinte in ranges:
        Feuille.objects.create(piece=piece, fichier=chemin, nom=nom, empreinte=empreinte)
    if cle == "dpe":
        for champ, valeur in valeurs.items():
            setattr(maison, champ, valeur)
        maison.depenses_energie = depense_affichee(maison)[:80]
        maison.save()
    elif cle == "audit":
        Maison.objects.filter(pk=maison.pk).update(audit_energetique_fourni=True)
    elif cle == "erp":
        Maison.objects.filter(pk=maison.pk).update(risques_renseignes=True)
    Journal.objects.create(auteur=auteur, par_ia=False, action="pièce reçue", objet=f"Maison {maison.pk}",
                           detail=ligne.nom)
    _effacer_apres(anciens)
    _prevenir_l_annonce(maison, auteur)
    return piece


def _prevenir_l_annonce(maison, auteur):
    """Un diagnostic qui change, ce sont des mentions de l'annonce qui changent : le vendeur la revoit."""
    from . import annonces  # ici pour éviter un import en rond
    annonces._l_annonce_a_change(maison, auteur, "pièce du dossier")


def recevoir(maison, cle, auteur, fichier=None, fait_le=None, resultat="", note="", dpe=None, maintenant=None):
    """La pièce est là : fichiers, date du document, conclusion. Le DPE remplit les chiffres de la maison."""
    ligne = _ligne(cle)
    fichiers = [f for f in (fichier if isinstance(fichier, (list, tuple)) else [fichier]) if f]
    aujourd_hui = timezone.localdate(maintenant)
    empreintes = [_verifier(f)[1] for f in fichiers]
    ranges = []
    try:
        with transaction.atomic():
            _verrouiller(maison)
            piece = _piece(maison, ligne)
            valeurs, nouveau = _controler(ligne, piece, fait_le, resultat, note, bool(fichiers), aujourd_hui, dpe,
                                          empreintes)
            ranges = _ranger(maison, cle, fichiers)
            piece = _inscrire(maison, ligne, piece, auteur, ranges, fait_le, resultat, note, valeurs, nouveau,
                              aujourd_hui)
            _relance(maison, auteur, maintenant or timezone.now())
    except Exception:
        _effacer([chemin for chemin, _, _ in ranges])
        raise
    _effacer([chemin for chemin, _, _ in ranges])  # un fichier déjà rangé pour cette pièce n'est pas gardé deux fois
    return piece


def recevoir_le_rapport(maison, auteur, fichiers, fait_le, contenus, dpe=None, cabinet="", maintenant=None,
                        dates=None):
    """Le rapport du cabinet arrive en un seul document : il vaut pour tous les diagnostics qu'il contient.

    contenus : {clé du diagnostic: sa conclusion (ou "")}, pour les seuls diagnostics présents dans le rapport.
    dates : {clé: date} pour un diagnostic du lot refait à part (l'état des risques, le plus souvent).
    """
    dates = dates or {}
    fichiers = [f for f in (fichiers or []) if f]
    aujourd_hui = timezone.localdate(maintenant)
    attendus = {l["ligne"].cle for l in attendus_du_cabinet(maison)}
    if not contenus:
        raise ValidationError("Cochez au moins un diagnostic présent dans le rapport.")
    if not fichiers:
        raise ValidationError("Ajoutez le rapport : un PDF, ou une photo par page.")
    cabinet = cabinet.replace("\x00", "").strip()
    note = f"Rapport {cabinet}"[:200] if cabinet else "Rapport du cabinet"
    empreintes = [_verifier(f)[1] for f in fichiers]
    ranges, prets = [], []
    try:
        with transaction.atomic():
            _verrouiller(maison)
            for cle, resultat in contenus.items():
                ligne = _ligne(cle)
                if cle not in attendus:
                    raise ValidationError(f"{ligne.nom} : ce diagnostic n’est pas attendu pour cette maison.")
                piece = _piece(maison, ligne)
                jour = dates.get(cle) or fait_le
                valeurs, nouveau = _controler(ligne, piece, jour, resultat, note, True, aujourd_hui, dpe, empreintes)
                prets.append((ligne, piece, resultat, valeurs, nouveau, jour))
            ranges = _ranger(maison, "rapport", fichiers)
            for ligne, piece, resultat, valeurs, nouveau, jour in prets:
                _inscrire(maison, ligne, piece, auteur, ranges, jour, resultat, note, valeurs, nouveau, aujourd_hui)
    except Exception:
        _effacer([chemin for chemin, _, _ in ranges])
        raise
    _effacer([chemin for chemin, _, _ in ranges])
    return [ligne.nom for ligne, *_ in prets]


def _vider(maison, cle):
    if cle == "dpe":
        maison.classe_energie = maison.classe_climat = maison.depenses_energie = maison.dpe_numero = ""
        maison.dpe_consommation = maison.dpe_emissions = maison.dpe_annee_prix = None
        maison.dpe_depense_min = maison.dpe_depense_max = None
        maison.save()
    elif cle == "audit":
        Maison.objects.filter(pk=maison.pk).update(audit_energetique_fourni=False)
    elif cle == "erp":
        Maison.objects.filter(pk=maison.pk).update(risques_renseignes=False)


@transaction.atomic
def retirer(maison, cle, auteur):
    """Mauvais fichier, mauvaise maison : la pièce repart de zéro. Le retrait reste au journal."""
    ligne = _ligne(cle)
    piece = maison.pieces.filter(cle=cle).first()
    if piece is None:
        return
    chemins = list(piece.feuilles.values_list("fichier", flat=True))
    piece.delete()
    _vider(maison, cle)
    Journal.objects.create(auteur=auteur, par_ia=False, action="pièce retirée", objet=f"Maison {maison.pk}",
                           detail=ligne.nom)
    _effacer_apres(chemins)
    _relance(maison, auteur, timezone.now())
    _prevenir_l_annonce(maison, auteur)


@transaction.atomic
def retirer_une_feuille(maison, cle, feuille, auteur):
    """Une page en trop, ou une photo floue : on l'enlève. Sans plus aucun fichier ni note, la pièce repart de zéro."""
    ligne = _ligne(cle)
    piece = maison.pieces.filter(cle=cle).first()
    trouvee = piece.feuilles.filter(pk=feuille).first() if piece else None
    if trouvee is None:
        raise ValidationError("Ce fichier a déjà été retiré.")
    chemin = trouvee.fichier
    trouvee.delete()
    _effacer_apres([chemin])
    premiere = piece.feuilles.first()
    note_de_l_agent = piece.note and not piece.note.startswith("Rapport ")
    if premiere is None and not note_de_l_agent and piece.etat == Piece.Etat.RECUE:
        retirer(maison, cle, auteur)
        return
    piece.fichier, piece.nom_fichier = (premiere.fichier, premiere.nom) if premiere else ("", "")
    piece.save()
    Journal.objects.create(auteur=auteur, par_ia=False, action="fichier retiré", objet=f"Maison {maison.pk}",
                           detail=ligne.nom)


@transaction.atomic
def noter_sans_objet(maison, cle, oui, motif=""):
    """Le vendeur n'a pas ce papier, ou la commune ne demande pas ce contrôle : la ligne s'écarte, et se rétablit."""
    ligne = _ligne(cle)
    if oui and not ecartable(ligne, maison):
        raise ValidationError("Cette pièce ne peut pas être écartée : elle dépend des réponses sur la maison.")
    _verrouiller(maison)
    piece = _piece(maison, ligne)
    if oui:
        if piece.pk and piece.feuilles.exists():
            raise ValidationError("Un fichier est déjà rangé ici : retirez-le d’abord.")
        piece.etat, piece.note = Piece.Etat.SANS_OBJET, motif.replace("\x00", "").strip()[:200]
        piece.save()
        _relance(maison, None, timezone.now())
    elif piece.pk and piece.etat == Piece.Etat.SANS_OBJET:
        piece.delete()


# Ce que le vendeur reçoit

SANS_SALUT = (Proprietaire.Titre.PROTEGE, Proprietaire.Titre.CURATELLE, Proprietaire.Titre.SOCIETE)


def vendeurs(maison):
    """Ceux à qui l'on écrit : les propriétaires ; avant le mandat, la personne qui a fait la demande."""
    liens = list(maison.proprietaires.select_related("personne").order_by("pk"))
    personnes = [lien.personne for lien in liens if lien.titre not in SANS_SALUT]
    if not liens:
        demande = maison.demandes.select_related("personne").order_by("pk").first()
        personnes = [demande.personne] if demande else []
    return personnes


def _salut(maison):
    a_qui = vendeurs(maison)
    civils = [f"{v.civilite} {v.nom}" for v in a_qui if v.civilite in ("Monsieur", "Madame")]
    prenoms = [v.prenom for v in a_qui if v.prenom]
    for noms in (civils, prenoms):
        if a_qui and len(noms) == len(a_qui) <= 3:
            return "Bonjour " + (", ".join(noms[:-1]) + " et " if len(noms) > 1 else "") + noms[-1] + ","
    return "Bonjour,"


def _signature(agent, courte=False):
    """Le nom de la personne, puis l'agence et le numéro où la joindre."""
    nom = (agent.get_full_name() if agent else "") or ""
    agence = Reglage.valeur_de("agence_nom", "")
    telephone = ((getattr(agent, "telephone", "") or "") or Reglage.valeur_de("agence_telephone", "")).replace(" ", "\u00a0")
    suite = " · ".join(morceau for morceau in (agence, telephone) if morceau)
    if courte:
        return ", ".join(morceau for morceau in (nom, agence, telephone) if morceau)
    return "\n".join(morceau for morceau in ("Bien cordialement,", nom, suite) if morceau)


def _jour_ouvre(jour):
    """On ne donne pas rendez-vous au client un week-end, un jour férié ou une veille de fête."""
    while jour.weekday() >= 5 or horaires.est_ferie(jour) or (jour.month, jour.day) in ((12, 24), (12, 31)):
        jour += timedelta(days=1)
    return jour


def _echeance(maison, maintenant=None):
    """Le jour jusqu'où le vendeur a pour répondre : une semaine après la demande la plus récente."""
    demandes = [p.demandee_le for p in maison.pieces.filter(etat=Piece.Etat.DEMANDEE) if p.demandee_le
                and PAR_CLE.get(p.cle) and PAR_CLE[p.cle].par == "vendeur"]
    aujourd_hui = timezone.localdate(maintenant)
    return _jour_ouvre(max((max(demandes) if demandes else aujourd_hui) + timedelta(days=7),
                           aujourd_hui + timedelta(days=2)))


def _heure(heure):
    return f" à {heure.hour} h" + (f" {heure.minute:02d}" if heure.minute else "") if heure else ""


def _mot_des_diagnostics(maison, toutes, maintenant=None):
    diagnostics = [l for l in toutes if l["ligne"].par == "diagnostiqueur"]
    a_faire = [l for l in diagnostics if l["etat"] in ("a_demander", "perimee", "a_preciser")
               and not (l["ligne"].cle == "audit" and l["etat"] == "a_preciser")]
    commandes = [l["piece"] for l in diagnostics if l["etat"] == "demandee"]
    passage = next((p for p in commandes if p.visite_le), None)
    if passage:
        qui = f" ({passage.cabinet})" if passage.cabinet else ""
        if passage.visite_le < timezone.localdate(maintenant):
            return (f"Pour les diagnostics : le diagnostiqueur{qui} est passé le {_jour_long(passage.visite_le)}. "
                    "Je vous écris dès que j’ai ses rapports.")
        return (f"Pour les diagnostics : le diagnostiqueur{qui} passe le {_jour_long(passage.visite_le)}"
                f"{_heure(passage.visite_heure)}. Comptez environ deux heures.")
    if commandes:
        return "Pour les diagnostics : ils sont commandés, je vous propose le jour de passage dès que je l’ai."
    if not a_faire:
        return ""
    deja = ("Si vous avez déjà des diagnostics (performance énergétique, amiante, électricité…), envoyez-les-moi "
            "aussi : nous ne referons que ce qui est nécessaire.")
    mandat = maison.mandats.order_by("-pk").first()
    if mandat is None or mandat.etat != Mandat.Etat.SIGNE:
        return deja
    # Décision de David (20/12/2026) : les diagnostics sont payés par le vendeur, qui doit les fournir.
    debut = ("Pour les diagnostics obligatoires, je m’occupe de tout : je vous transmets le devis du diagnostiqueur, "
             "puis je commande et j’organise son passage, environ deux heures chez vous. Ils sont à votre charge : "
             "il vous adresse sa facture directement.")
    if mandat.en_retractation(maintenant) and not mandat.demande_expresse_le:
        return (f"{debut} J’attends pour cela la fin de votre délai de rétractation, le "
                f"{_jour_long(mandat.dernier_jour_retractation)} ; si vous préférez gagner du temps, il suffit de me "
                f"le demander par écrit. {deja}")
    return f"{debut} Rien n’est commandé sans votre accord sur le devis et sur le jour. {deja}"


def _attendues_du_vendeur(toutes):
    return [l for l in toutes if l["ligne"].par == "vendeur" and l["etat"] in ("a_demander", "demandee", "perimee")]


TRAVAUX_RECENTS = ("Pour vos travaux de moins de dix ans (extension, toiture, piscine) : les autorisations de la "
                   "mairie, les factures, les attestations d’assurance des entreprises (« décennale ») et, si vous "
                   "en aviez pris une, l’assurance dommages-ouvrage.")


def message_au_vendeur(maison, agent=None, maintenant=None):
    """La demande de documents : ce qu'il faut, pourquoi, où le trouver, pour quand, et ce que fait l'agence."""
    toutes = lignes(maison)
    attendues = _attendues_du_vendeur(toutes)
    if not attendues:
        return ""
    cles = {l["ligne"].cle for l in attendues}
    indispensables, utiles = [], []
    for l in attendues:
        texte = l["ligne"].vendeur
        if {"dommages", "travaux"} <= cles:  # les mêmes travaux : une seule demande
            if l["ligne"].cle == "travaux":
                continue
            if l["ligne"].cle == "dommages":
                texte = TRAVAUX_RECENTS
        (utiles if l["quand"] == "utile" else indispensables).append(texte)
    rappel = not any(l["etat"] in ("a_demander", "perimee") for l in attendues)  # tout a déjà été demandé une fois
    blocs = [_salut(maison)]
    if indispensables:
        blocs.append(("Petit rappel pour le dossier du notaire. Il me manque encore :\n" if rappel else
                      "Pour préparer le compromis, le notaire aura besoin de quelques documents. Ceux qu’il me faut :\n")
                     + "\n".join(f"• {texte}" for texte in indispensables))
    if utiles:
        blocs.append(("Si vous les avez, ils rassurent les acheteurs :\n" if indispensables else
                      "Si vous les avez, ces documents rassurent les acheteurs :\n")
                     + "\n".join(f"• {texte}" for texte in utiles))
    blocs.append(f"Une photo nette de chaque page, envoyée en réponse à ce message, suffit ; si possible avant le "
                 f"{_jour_long(_echeance(maison, maintenant))}. Si un document vous manque, dites-le-moi simplement : "
                 "je m’en occupe ou je vous dis comment l’obtenir. Je vous confirme chaque réception.")
    mot = _mot_des_diagnostics(maison, toutes, maintenant)
    if mot:
        blocs.append(mot)
    if not rappel:
        blocs.append("Vos papiers personnels (titre, avis de taxe foncière, livret de famille) ne sont vus que par "
                     "l’agence et le notaire ; seul le montant de la taxe foncière est indiqué aux acheteurs. Les "
                     "justificatifs de travaux ne leur sont montrés qu’avec votre accord.")
    blocs.append(_signature(agent))
    return "\n\n".join(blocs)


def _a_confirmer(maison, par="vendeur"):
    """Ce qui est arrivé et que le vendeur ne sait pas encore. Un rapport trop ancien ne s'annonce pas comme bon."""
    bonnes = {l["ligne"].cle for l in lignes(maison) if l["etat"] in ("recue", "bientot")}
    return [p for p in maison.pieces.filter(etat=Piece.Etat.RECUE, vendeur_prevenu_le__isnull=True).order_by("pk")
            if PAR_CLE.get(p.cle) and PAR_CLE[p.cle].par == par and p.cle in bonnes]


DANS_L_ACCUSE = {  # ce qui manque encore, dit comme on l'écrirait
    "titre": "votre titre de propriété", "taxe": "votre dernier avis de taxe foncière",
    "etat_civil": "votre livret de famille", "lotissement": "les papiers du lotissement",
    "copropriete": "les papiers de la copropriété", "dommages": "les assurances de vos travaux",
    "travaux": "les autorisations et les factures de vos travaux", "solaire": "les papiers des panneaux solaires",
    "forage": "la déclaration du forage ou du puits, si vous l’avez", "cuve": "les papiers de la cuve ou de la citerne",
    "plans": "les plans de la maison", "entretien": "l’attestation d’entretien du chauffage",
    "piscine": "les papiers de la piscine",
}


def _liste(mots):
    return (", ".join(mots[:-1]) + " et " if len(mots) > 1 else "") + mots[-1]


def accuse_de_reception(maison, agent=None, maintenant=None):
    """« Bien reçu » : ce qui est arrivé, et ce qui manque encore. Vide s'il n'y a rien à confirmer."""
    recues = _a_confirmer(maison)
    if not recues:
        return ""
    toutes = lignes(maison)
    manquent = [l["ligne"].cle for l in _attendues_du_vendeur(toutes) if l["quand"] != "utile"]
    if {"dommages", "travaux"} <= set(manquent):  # les mêmes travaux : dits une seule fois
        manquent = [cle for cle in manquent if cle != "travaux"]
        reste = ["les papiers de vos travaux (autorisations, factures, assurances)" if cle == "dommages"
                 else DANS_L_ACCUSE.get(cle, _minuscule(PAR_CLE[cle].nom)) for cle in manquent]
    else:
        reste = [DANS_L_ACCUSE.get(cle, _minuscule(PAR_CLE[cle].nom)) for cle in manquent]
    reste.sort(key=lambda mot: "si vous l’avez" in mot)  # ce qui est facultatif se dit en dernier
    en_suspens = any(l["ligne"].par == "vendeur" and l["etat"] == "a_preciser" for l in toutes)
    blocs = [_salut(maison), "J’ai bien reçu " + _liste([DANS_L_ACCUSE.get(p.cle, _minuscule(PAR_CLE[p.cle].nom))
                                                        .replace(", si vous l’avez", "") for p in recues])
             + ". Merci."]
    if reste:
        blocs.append("Il me manque encore " + _liste(reste) + ". Si possible avant le "
                     f"{_jour_long(_echeance(maison, maintenant))} ; si vous n’avez pas l’un de ces documents, "
                     "dites-le-moi simplement : je m’en occupe ou je vous dis comment l’obtenir.")
    elif not en_suspens:
        blocs.append("De votre côté, tout ce qu’il fallait est là : vous n’avez plus rien à chercher.")
    blocs.append(_signature(agent))
    return "\n\n".join(blocs)


def _passages_a_annoncer(maison):
    return [p for p in maison.pieces.filter(etat=Piece.Etat.DEMANDEE, visite_le__gte=timezone.localdate(),
                                            vendeur_prevenu_le__isnull=True).order_by("pk")
            if PAR_CLE.get(p.cle) and PAR_CLE[p.cle].par == "diagnostiqueur"]


def message_du_passage(maison, agent=None):
    """Le jour où le diagnostiqueur vient : le vendeur le sait par écrit, avec ce qu'il doit prévoir."""
    pieces = _passages_a_annoncer(maison)
    if not pieces:
        return ""
    qui = pieces[0].cabinet or "Le diagnostiqueur"
    return "\n\n".join([
        _salut(maison),
        f"Pour les diagnostics de votre maison : {qui} passera le {_jour_long(pieces[0].visite_le)}"
        f"{_heure(pieces[0].visite_heure)} ; comptez environ deux heures.",
        "Il lui faut l’accès à toutes les pièces, aux combles, au garage, au tableau électrique et à la chaudière. "
        "Votre présence n’est pas indispensable si quelqu’un peut lui ouvrir. Si ce jour ne vous convient pas, "
        "dites-le-moi : je déplace le rendez-vous, ou vous me confiez une clé.",
        "Si vous les avez, sortez les factures d’isolation, de fenêtres et de chauffage : elles l’aident à établir "
        "la performance énergétique.",
        "Il vous adresse ensuite sa facture, au montant du devis que vous avez accepté. Je vous écris dès que "
        "j’ai les rapports, pour vous dire ce qu’ils contiennent.",
        _signature(agent)])


EN_CLAIR = {  # la conclusion d'un diagnostic, dite au vendeur
    ("amiante", "absence"): "pas d’amiante repéré", ("amiante", "presence"): "de l’amiante a été repéré",
    ("plomb", "absence"): "pas de plomb au-dessus du seuil", ("plomb", "presence"): "du plomb a été relevé",
    ("termites", "absence"): "pas de termites", ("termites", "presence"): "des termites ont été repérés",
    ("electricite", "absence"): "électricité sans anomalie", ("electricite", "presence"): "l’électricité présente des anomalies",
    ("gaz", "absence"): "gaz sans anomalie", ("gaz", "presence"): "le gaz présente des anomalies",
}


COURANT = ("electricite", "gaz")  # des anomalies y sont banales dans une maison qui a vécu


def message_des_rapports(maison, agent=None, par_courriel=True):
    """Les rapports sont arrivés : le vendeur sait ce qu'ils disent, sans jargon, et quand on l'appelle s'il y a un point."""
    pieces = _a_confirmer(maison, "diagnostiqueur")
    if not pieces:
        return ""
    points = []
    for piece in pieces:
        if piece.cle == "dpe" and maison.classe_energie:
            points.append(f"performance énergétique : classe {maison.classe_energie}")
        elif (piece.cle, piece.resultat) in EN_CLAIR:
            points.append(EN_CLAIR[(piece.cle, piece.resultat)])
    blocs = [_salut(maison), "J’ai reçu les rapports des diagnostics de votre maison."]
    if points:
        blocs.append("En résumé :\n" + "\n".join(f"• {point[0].upper()}{point[1:]}." for point in points))
    releves = [piece.cle for piece in pieces if piece.resultat == "presence"]
    if releves:
        debut = ("C’est courant dans une maison qui a vécu, et cela n’empêche pas la vente"
                 if all(cle in COURANT for cle in releves) else "Cela n’empêche pas la vente")
        blocs.append(f"{debut} : les acheteurs en sont simplement informés." if not vendeurs(maison) else
                     f"{debut} : les acheteurs en sont simplement informés. Je vous appelle au plus tard "
                     f"{_jour_long(_jour_ouvre(timezone.localdate() + timedelta(days=1)))} pour vous l’expliquer de "
                     "vive voix.")
    blocs.append("Vous trouverez les rapports en pièce jointe." if par_courriel else
                 "Donnez-moi une adresse de courriel et je vous les envoie.")
    blocs.append(_signature(agent))
    return "\n\n".join(blocs)


def version_courte(maison, objet, agent=None):
    """Pour un SMS : une ligne qui renvoie au courriel, plutôt que dix messages à la suite."""
    return f"{_salut(maison)} je vous envoie par courriel {objet}. {_signature(agent, courte=True)}".strip()


def noter_le_vendeur_prevenu(maison, quoi, maintenant=None):
    """L'accusé de réception, l'annonce du passage ou des rapports est parti : on ne le repropose plus."""
    pieces = {"accuse": lambda: _a_confirmer(maison), "passage": lambda: _passages_a_annoncer(maison),
              "rapports": lambda: _a_confirmer(maison, "diagnostiqueur")}[quoi]()
    if not pieces:
        raise ValidationError("Il n’y a rien de nouveau à confirmer au vendeur.")
    Piece.objects.filter(pk__in=[p.pk for p in pieces]).update(vendeur_prevenu_le=timezone.localdate(maintenant))
    a_qui = vendeurs(maison)
    if quoi == "rapports" and any(p.resultat == "presence" for p in pieces) and a_qui:
        # le message promet un appel : il entre dans la liste du jour, pour être tenu
        jour = _jour_ouvre(timezone.localdate(maintenant) + timedelta(days=1))
        titre = f"Appeler {a_qui[0]} : expliquer les diagnostics"[:200]
        if not maison.taches.filter(faite_le__isnull=True, titre=titre).exists():
            Tache.objects.create(titre=titre, genre="appel", maison=maison, personne=a_qui[0],
                                 responsable=maison.responsable, pour_le=timezone.make_aware(datetime.combine(jour, time(17, 0))))


# Ce que l'agence transmet

POUR = {"notaire": None, "visiteur": ("dpe", "audit", "erp")}


def dossier_a_transmettre(maison, pour="notaire"):
    """Toutes les pièces reçues en un seul fichier à joindre : pour le notaire, ou les trois documents du visiteur."""
    import io
    import zipfile
    voulues = POUR[pour]
    tampon, vus, rang = io.BytesIO(), {}, 0
    with zipfile.ZipFile(tampon, "w", zipfile.ZIP_DEFLATED) as archive:
        for l in lignes(maison):
            piece = l["piece"]
            if not l["fait"] or not piece or (voulues and l["ligne"].cle not in voulues):
                continue
            for feuille in piece.feuilles.all():
                if feuille.fichier in vus:  # un rapport commun n'est joint qu'une fois
                    continue
                partage = Feuille.objects.filter(fichier=feuille.fichier, piece__maison=maison).count() > 1
                nom = "Rapport des diagnostics" if partage else l["ligne"].nom
                extension = feuille.fichier.rsplit(".", 1)[-1].lower()
                vus[feuille.fichier] = f"{rang + 1:02d} {nom}.{extension}".replace("/", "-")
                try:
                    with default_storage.open(feuille.fichier, "rb") as contenu:
                        archive.writestr(vus[feuille.fichier], contenu.read())
                except FileNotFoundError:
                    continue
                rang += 1
    return tampon.getvalue() if rang else b""


def ouvrir(piece, numero=1):
    """Un fichier d'une pièce et son type, pour la vue qui le sert après avoir vérifié les droits."""
    feuilles = list(piece.feuilles.all())
    if not 1 <= numero <= len(feuilles):
        raise FileNotFoundError
    chemin = feuilles[numero - 1].fichier
    genre = chemin.rsplit(".", 1)[-1].lower()
    return default_storage.open(chemin, "rb"), genre, TYPES.get(genre, "application/octet-stream")
