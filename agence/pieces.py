"""Les pièces et les diagnostics d'une maison : ce qu'il faut réunir, pour quand, et ce qui est encore valable.

La liste dépend de la maison (année de construction, gaz, fosse, piscine…) : quelques questions suffisent.
Deux échéances : ce qu'il faut avant de publier l'annonce, puis ce qu'il faut avant le compromis.
Les durées de validité sont celles des textes au 20 décembre 2026 ; elles sont réunies ici pour être relues
d'un seul regard quand la règle change.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone

from .models import Feuille, Journal, Maison, Mandat, Piece, Tache

TAILLE_MAXIMUM = 15 * 1024 * 1024
FEUILLES_MAXIMUM = 30
SIGNATURES = {b"%PDF": "pdf", b"\xff\xd8\xff": "jpg", b"\x89PNG": "png"}
TYPES = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}
DPE_NOUVEAU = date(2021, 7, 1)  # un diagnostic de performance énergétique fait avant ce jour n'est plus valable
LETTRES = "ABCDEFG"
RESULTATS = {
    "amiante": {"absence": "Pas d’amiante repéré", "presence": "Amiante repéré"},
    "plomb": {"absence": "Pas de plomb au-dessus du seuil", "presence": "Plomb au-dessus du seuil"},
    "termites": {"absence": "Pas de termites", "presence": "Termites repérés"},
    "electricite": {"absence": "Sans anomalie", "presence": "Avec anomalies"},
    "gaz": {"absence": "Sans anomalie", "presence": "Avec anomalies"},
    "assainissement": {"absence": "Conforme", "presence": "Non conforme"},
}
QUESTIONS = (
    ("electricite_ancienne", "L’installation électrique a plus de quinze ans"),
    ("gaz_ancien", "Il y a une installation de gaz de plus de quinze ans"),
    ("assainissement_individuel", "La maison a une fosse (pas de tout-à-l’égout)"),
    ("zone_termites", "La commune est en zone à termites (arrêté du préfet)"),
    ("piscine", "Il y a une piscine enterrée"),
    ("lotissement", "La maison est dans un lotissement ou une copropriété"),
)


@dataclass(frozen=True)
class Ligne:
    cle: str
    nom: str
    groupe: str  # diagnostics, papiers
    quand: str  # annonce, compromis, utile
    par: str  # diagnostiqueur, vendeur
    aide: str


CATALOGUE = (
    Ligne("dpe", "Performance énergétique (DPE)", "diagnostics", "annonce", "diagnostiqueur",
          "Valable dix ans. Ses deux lettres et la dépense d’énergie vont sur l’annonce."),
    Ligne("audit", "Audit énergétique", "diagnostics", "annonce", "diagnostiqueur",
          "Dû pour une maison classée E, F ou G. Valable cinq ans. Il se remet à l’acheteur dès la première visite."),
    Ligne("erp", "État des risques", "diagnostics", "annonce", "diagnostiqueur",
          "Valable six mois. Il se remet à l’acheteur dès la première visite ; l’annonce renvoie vers Géorisques."),
    Ligne("amiante", "Amiante", "diagnostics", "compromis", "diagnostiqueur",
          "Pour un permis de construire d’avant juillet 1997. Sans limite de durée s’il n’y a pas d’amiante."),
    Ligne("plomb", "Plomb", "diagnostics", "compromis", "diagnostiqueur",
          "Pour une maison d’avant 1949. Sans limite de durée s’il n’y a pas de plomb, un an sinon."),
    Ligne("electricite", "Électricité", "diagnostics", "compromis", "diagnostiqueur",
          "Pour une installation de plus de quinze ans. Valable trois ans."),
    Ligne("gaz", "Gaz", "diagnostics", "compromis", "diagnostiqueur",
          "Pour une installation de plus de quinze ans. Valable trois ans."),
    Ligne("termites", "Termites", "diagnostics", "compromis", "diagnostiqueur",
          "Dans les communes visées par un arrêté du préfet. Valable six mois."),
    Ligne("assainissement", "Assainissement (fosse)", "diagnostics", "compromis", "vendeur",
          "Contrôle du service des eaux, pour une maison sans tout-à-l’égout. Valable trois ans."),
    Ligne("titre", "Titre de propriété", "papiers", "compromis", "vendeur",
          "La copie complète : le notaire en a besoin pour préparer le compromis."),
    Ligne("taxe", "Dernier avis de taxe foncière", "papiers", "compromis", "vendeur",
          "Son montant est demandé par presque tous les acheteurs."),
    Ligne("lotissement", "Règlement et charges du lotissement", "papiers", "compromis", "vendeur",
          "Règlement, cahier des charges, dernières charges de l’association."),
    Ligne("piscine", "Sécurité de la piscine", "papiers", "compromis", "vendeur",
          "L’attestation du dispositif : barrière, alarme, couverture ou abri."),
    Ligne("travaux", "Permis, déclarations et factures de travaux", "papiers", "utile", "vendeur",
          "Extension, piscine, toiture : autorisations, conformité, factures et assurances de moins de dix ans."),
    Ligne("plans", "Plans de la maison", "papiers", "utile", "vendeur", "Même anciens : ils servent à l’annonce."),
    Ligne("entretien", "Entretien du chauffage", "papiers", "utile", "vendeur",
          "Dernière attestation d’entretien de la chaudière ou de ramonage."),
)
PAR_CLE = {ligne.cle: ligne for ligne in CATALOGUE}
QUAND = {"annonce": "Avant l’annonce", "compromis": "Avant le compromis", "utile": "Utile"}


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
    return None


def concernee(ligne, maison):
    """La maison doit-elle cette pièce ? (oui ou non, pourquoi). None : il manque une réponse."""
    cle, annee = ligne.cle, maison.annee_construction
    if cle == "audit":
        if not maison.classe_energie:
            return None, "Dépend de la lettre du DPE"
        return maison.audit_energetique_requis, f"Maison classée {maison.classe_energie.upper()}"
    if cle == "amiante":
        return (None, "Année de construction à préciser") if not annee else (
            annee <= 1997, f"Construite en {annee}")
    if cle == "plomb":
        return (None, "Année de construction à préciser") if not annee else (annee < 1949, f"Construite en {annee}")
    champ = {"electricite": "electricite_ancienne", "gaz": "gaz_ancien", "assainissement": "assainissement_individuel",
             "termites": "zone_termites", "piscine": "piscine", "lotissement": "lotissement"}.get(cle)
    if champ:
        reponse = getattr(maison, champ)
        motifs = {"electricite": "Installation de moins de quinze ans", "gaz": "Pas de gaz, ou installation récente",
                  "assainissement": "Tout-à-l’égout", "termites": "Commune hors zone", "piscine": "Pas de piscine",
                  "lotissement": "Ni lotissement ni copropriété"}
        return (None, "Question à poser au vendeur") if reponse is None else (reponse, "" if reponse else motifs[cle])
    return True, ""


def questions_sans_reponse(maison):
    manque = [nom for champ, nom in QUESTIONS if getattr(maison, champ) is None]
    return (["Année de construction"] if not maison.annee_construction else []) + manque


def lignes(maison, aujourd_hui=None):
    """Toute la liste, ligne par ligne : où en est chaque pièce, et ce qu'elle bloque."""
    aujourd_hui = aujourd_hui or timezone.localdate()
    pieces = {p.cle: p for p in maison.pieces.exclude(cle="")}
    resultat = []
    for ligne in CATALOGUE:
        piece = pieces.get(ligne.cle)
        due, motif = concernee(ligne, maison)
        fin = piece.valable_jusqu_au if piece else None
        if piece and piece.etat == Piece.Etat.SANS_OBJET:
            due, motif = False, piece.note or "Sans objet"
        if due is False:
            etat, detail = "sans_objet", f"Sans objet · {motif[0].lower() + motif[1:]}" if motif else "Sans objet"
        elif piece and piece.etat == Piece.Etat.RECUE:
            if fin and fin < aujourd_hui:
                etat, detail = "perimee", f"Périmé depuis le {_jour(fin)} : à refaire"
            elif fin and fin <= aujourd_hui + timedelta(days=45):
                etat, detail = "bientot", f"Valable jusqu’au {_jour(fin)} seulement"
            else:
                etat = "recue"
                detail = f"Valable jusqu’au {_jour(fin)}" if fin else f"Reçu le {_jour(piece.recue_le)}"
            if ligne.cle == "dpe" and etat != "perimee":
                detail = f"Énergie {maison.classe_energie} · climat {maison.classe_climat} · " + detail[0].lower() + detail[1:]
            elif piece.resultat and ligne.cle in RESULTATS and etat != "perimee":
                detail = RESULTATS[ligne.cle][piece.resultat] + " · " + detail[0].lower() + detail[1:]
        elif due is None:
            etat, detail = "a_preciser", motif
        elif piece and piece.etat == Piece.Etat.DEMANDEE:
            etat = "demandee"
            detail = ("Commandé le " if ligne.par == "diagnostiqueur" else "Demandé au vendeur le ") + _jour(piece.demandee_le)
        else:
            etat, detail = "a_demander", ("À commander" if ligne.par == "diagnostiqueur" else "À demander au vendeur")
        manque = etat in ("a_demander", "demandee", "perimee", "a_preciser")
        resultat.append({"ligne": ligne, "piece": piece, "etat": etat, "detail": detail, "fait": etat in ("recue", "bientot"),
                         "manque": manque and ligne.quand != "utile", "alerte": etat in ("perimee", "bientot")})
    return resultat


def _jour(jour):
    from .estimer import MOIS_COURTS
    return f"{jour.day}\u00a0{MOIS_COURTS[jour.month - 1]} {jour.year}" if jour else ""


def manques(maison, quand):
    """Ce qui manque encore pour cette échéance : les noms, prêts à être affichés."""
    return [l["ligne"].nom for l in lignes(maison) if l["manque"] and l["ligne"].quand == quand]


def resume(maison):
    """En une ligne pour la fiche de la maison. Rien tant que le dossier n'a pas commencé."""
    toutes = lignes(maison)
    if not maison.pieces.exclude(cle="").exists() and questions_sans_reponse(maison):
        return "À commencer : quelques questions sur la maison"
    dues = [l for l in toutes if l["etat"] != "sans_objet" and l["ligne"].quand != "utile"]
    recues = len([l for l in dues if l["fait"]])
    perimees = len([l for l in toutes if l["etat"] == "perimee"])
    avant = len([l for l in dues if l["manque"] and l["ligne"].quand == "annonce"])
    suite = (f"{perimees} à refaire" if perimees else
             f"{avant} manque{'nt' if avant > 1 else ''} pour l’annonce" if avant else
             "prêt pour l’annonce" if recues < len(dues) else "dossier complet")
    return f"{recues} sur {len(dues)} · {suite}"


def repondre(maison, annee, reponses):
    """Les réponses du vendeur sur sa maison : elles disent quels diagnostics sont dus."""
    if annee is not None:
        if not 1500 <= annee <= timezone.localdate().year:
            raise ValidationError("L’année de construction n’est pas possible.")
        maison.annee_construction = annee
    for champ, _ in QUESTIONS:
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


def demander(maison, cle, auteur, maintenant=None):
    """La pièce est demandée au vendeur, ou le diagnostic commandé : on garde le jour."""
    ligne = _ligne(cle)
    if ligne.par == "diagnostiqueur":
        refus = peut_commander(maison, maintenant)
        if refus:
            raise ValidationError(refus)
    piece = _piece(maison, ligne)
    if piece.etat == Piece.Etat.RECUE and not (piece.valable_jusqu_au and piece.valable_jusqu_au < timezone.localdate()):
        raise ValidationError("Cette pièce est déjà reçue.")
    piece.etat, piece.demandee_le = Piece.Etat.DEMANDEE, timezone.localdate(maintenant)
    piece.save()
    return piece


@transaction.atomic
def demander_au_vendeur(maison, auteur, maintenant=None):
    """Le message est parti : tout ce qui manque côté vendeur passe à « demandé », et une relance se programme."""
    maintenant = maintenant or timezone.now()
    faites = []
    for l in lignes(maison):
        if l["ligne"].par == "vendeur" and l["etat"] in ("a_demander", "perimee"):
            faites.append(demander(maison, l["ligne"].cle, auteur, maintenant))
    if not faites:
        raise ValidationError("Il n’y a rien de nouveau à demander au vendeur.")
    _relance(maison, auteur, maintenant)
    return faites


def _relance(maison, auteur, maintenant):
    """Une seule relance à la fois, une semaine plus tard ; elle disparaît quand le vendeur a tout donné."""
    maison.taches.filter(faite_le__isnull=True, titre__endswith="pour les pièces").delete()
    attendues = [l for l in lignes(maison) if l["ligne"].par == "vendeur" and l["etat"] == "demandee"]
    if not attendues:
        return
    premier = maison.proprietaires.select_related("personne").order_by("pk").first()
    quand = timezone.localtime(maintenant) + timedelta(days=7)
    Tache.objects.create(
        titre=(f"Relancer {premier.personne} pour les pièces" if premier else "Relancer le vendeur pour les pièces")[:200],
        genre="appel" if premier else "", maison=maison, personne=premier.personne if premier else None,
        responsable=maison.responsable or auteur, pour_le=quand.replace(hour=10, minute=0, second=0, microsecond=0))


def _deposer(maison, cle, fichier):
    """Range le fichier dans le stockage, après avoir vérifié sa taille et ce qu'il est vraiment."""
    if fichier.size > TAILLE_MAXIMUM:
        raise ValidationError("Ce fichier dépasse 15 Mo. Scannez-le en qualité plus basse, ou en plusieurs fois.")
    debut = fichier.read(8)
    fichier.seek(0)
    genre = next((g for signature, g in SIGNATURES.items() if debut.startswith(signature)), None)
    if genre is None:
        raise ValidationError("Seuls un PDF ou une photo (JPEG, PNG) sont acceptés.")
    return default_storage.save(f"pieces/{maison.pk}/{cle}-{uuid4().hex[:12]}.{genre}", fichier), genre


@transaction.atomic
def recevoir(maison, cle, auteur, fichier=None, fait_le=None, resultat="", note="", energie="", climat="",
             depenses="", maintenant=None):
    """La pièce est là : fichier, date du document, résultat. Le DPE remplit les lettres de la maison."""
    ligne = _ligne(cle)
    aujourd_hui = timezone.localdate(maintenant)
    piece = _piece(maison, ligne)
    diagnostic = ligne.groupe == "diagnostics"
    if diagnostic and not fait_le:
        raise ValidationError("Indiquez la date du diagnostic : elle est sur sa première page.")
    if fait_le and (fait_le > aujourd_hui or fait_le.year < 1900):
        raise ValidationError("La date du document n’est pas possible.")
    if cle == "dpe":
        energie, climat = energie.strip().upper(), climat.strip().upper()
        if fait_le < DPE_NOUVEAU:
            raise ValidationError("Un DPE fait avant le 1er juillet 2021 n’est plus valable : il faut le refaire.")
        if len(energie) != 1 or energie not in LETTRES or len(climat) != 1 or climat not in LETTRES:
            raise ValidationError("Indiquez les deux lettres du DPE : énergie et climat.")
        if not depenses.strip():
            raise ValidationError("Indiquez la dépense d’énergie estimée par le DPE : elle doit figurer sur l’annonce.")
    if cle in RESULTATS and resultat not in RESULTATS[cle]:
        raise ValidationError("Indiquez la conclusion du diagnostic.")
    fichiers = [f for f in (fichier if isinstance(fichier, (list, tuple)) else [fichier]) if f]
    if not fichiers and not piece.fichier and not note.strip():
        raise ValidationError("Ajoutez le fichier, ou notez où se trouve la pièce (« vue sur papier chez le vendeur »).")
    deja = piece.feuilles.count() if piece.pk else 0
    if deja + len(fichiers) > FEUILLES_MAXIMUM:
        raise ValidationError(f"Une pièce tient en {FEUILLES_MAXIMUM} fichiers au plus : regroupez les pages dans un PDF.")
    deposes = [(_deposer(maison, cle, f)[0], (getattr(f, "name", "") or "").replace("\x00", "")[-120:])
               for f in fichiers]
    if deposes and not piece.fichier:
        piece.fichier, piece.nom_fichier = deposes[0]
    piece.etat, piece.recue_le = Piece.Etat.RECUE, piece.recue_le or aujourd_hui
    piece.date_document, piece.resultat = fait_le, resultat if cle in RESULTATS else ""
    piece.note, piece.ajoutee_par = note.replace("\x00", "").strip()[:200], auteur
    piece.valable_jusqu_au = fin_de_validite(cle, fait_le, piece.resultat)
    piece.save()
    for chemin, nom in deposes:
        Feuille.objects.create(piece=piece, fichier=chemin, nom=nom)
    if cle == "dpe":
        maison.classe_energie, maison.classe_climat = energie, climat
        maison.depenses_energie = depenses.replace("\x00", "").strip()[:80]
        maison.save()
    elif cle == "audit":
        Maison.objects.filter(pk=maison.pk).update(audit_energetique_fourni=True)
    elif cle == "erp":
        Maison.objects.filter(pk=maison.pk).update(risques_renseignes=True)
    Journal.objects.create(auteur=auteur, par_ia=False, action="pièce reçue", objet=f"Maison {maison.pk}",
                           detail=ligne.nom)
    _relance(maison, auteur, maintenant or timezone.now())
    return piece


@transaction.atomic
def retirer(maison, cle, auteur):
    """Mauvais fichier, mauvaise maison : la pièce repart de zéro. Le retrait reste au journal."""
    ligne = _ligne(cle)
    piece = maison.pieces.filter(cle=cle).first()
    if piece is None:
        return
    chemins = list(piece.feuilles.values_list("fichier", flat=True))
    piece.delete()
    if cle == "dpe":
        maison.classe_energie = maison.classe_climat = maison.depenses_energie = ""
        maison.save()
    elif cle == "audit":
        Maison.objects.filter(pk=maison.pk).update(audit_energetique_fourni=False)
    elif cle == "erp":
        Maison.objects.filter(pk=maison.pk).update(risques_renseignes=False)
    for chemin in chemins:
        default_storage.delete(chemin)
    Journal.objects.create(auteur=auteur, par_ia=False, action="pièce retirée", objet=f"Maison {maison.pk}",
                           detail=ligne.nom)


def noter_sans_objet(maison, cle, oui, motif=""):
    """Pour les papiers seulement (pas de travaux, pas de plans) : les diagnostics, eux, suivent les réponses."""
    ligne = _ligne(cle)
    if ligne.groupe != "papiers" or ligne.cle in ("titre", "taxe"):
        raise ValidationError("Cette pièce ne peut pas être écartée ici.")
    piece = _piece(maison, ligne)
    if piece.etat == Piece.Etat.RECUE:
        raise ValidationError("Cette pièce est déjà reçue.")
    if oui:
        piece.etat, piece.note = Piece.Etat.SANS_OBJET, motif.replace("\x00", "").strip()[:200]
        piece.save()
    elif piece.pk:
        piece.delete()


def message_au_vendeur(maison, agent=""):
    """Le texte à envoyer au vendeur : ce qu'il doit retrouver chez lui, sans jargon."""
    attendues = [l["ligne"] for l in lignes(maison)
                 if l["ligne"].par == "vendeur" and l["etat"] in ("a_demander", "demandee", "perimee")]
    if not attendues:
        return ""
    corps = "\n".join(f"- {ligne.nom}" for ligne in attendues)
    return ("Bonjour,\n\nPour préparer la vente de votre maison, pourriez-vous retrouver ces documents ? "
            "Une photo nette de chaque page suffit.\n\n" + corps + "\n\nMerci, et à très vite."
            + (f"\n{agent}" if agent else ""))


def retirer_une_feuille(maison, cle, numero, auteur):
    """Une page en trop, ou une photo floue : on l'enlève sans toucher au reste de la pièce."""
    ligne = _ligne(cle)
    piece = maison.pieces.filter(cle=cle).first()
    feuilles = list(piece.feuilles.all()) if piece else []
    if not 1 <= numero <= len(feuilles):
        raise ValidationError("Ce fichier n’existe plus.")
    feuille = feuilles.pop(numero - 1)
    chemin = feuille.fichier
    with transaction.atomic():
        feuille.delete()
        piece.fichier, piece.nom_fichier = (feuilles[0].fichier, feuilles[0].nom) if feuilles else ("", "")
        piece.save()
        Journal.objects.create(auteur=auteur, par_ia=False, action="fichier retiré", objet=f"Maison {maison.pk}",
                               detail=ligne.nom)
    default_storage.delete(chemin)


def ouvrir(piece, numero=1):
    """Un fichier d'une pièce et son type, pour la vue qui le sert après avoir vérifié les droits."""
    feuilles = list(piece.feuilles.all())
    if not 1 <= numero <= len(feuilles):
        raise FileNotFoundError
    chemin = feuilles[numero - 1].fichier
    genre = chemin.rsplit(".", 1)[-1].lower()
    return default_storage.open(chemin, "rb"), genre, TYPES.get(genre, "application/octet-stream")
