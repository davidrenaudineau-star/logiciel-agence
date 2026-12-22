"""L'annonce d'une maison : photos, texte, mentions obligatoires, accord du vendeur, mise en ligne.

La première version met en ligne à la main : le logiciel prépare tout (texte complet, photos en un fichier), vérifie
que rien d'obligatoire ne manque, garde l'accord du vendeur sur ce qu'il a vu, et note où l'annonce est parue.
"""

import hashlib
import io
import re
import unicodedata
import zipfile
from datetime import datetime, time, timedelta
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageOps

from . import etats, pieces, verrous
from .models import Annonce, Journal, Mandat, Parution, Photo, Recherche, Reglage, Tache

PHOTOS_MINIMUM = 5  # en dessous, l'annonce ne part pas
PHOTOS_CONSEILLEES = 12
PHOTOS_MAXIMUM = 40
TEXTE_MINIMUM = 300  # caractères
AVANT_PREMIERE_JOURS = 3
ETATS = (("neuf", "Neuve ou récente"), ("renovee", "Rénovée"), ("bon", "En bon état"),
         ("rafraichir", "À rafraîchir"), ("travaux", "Travaux à prévoir"))
ETAT_EN_CLAIR = {"neuf": "maison récente", "renovee": "maison rénovée", "bon": "en bon état",
                 "rafraichir": "à rafraîchir", "travaux": "travaux à prévoir"}
GEORISQUES = ("Les informations sur les risques auxquels ce bien est exposé sont disponibles sur le site "
              "Géorisques : www.georisques.gouv.fr")
# Ce qu'un texte d'annonce ne doit pas contenir : un moyen de contact (les sites le refusent), ou un mot qui
# choisit l'acheteur à sa place.
CONTACT = re.compile(r"(?:\+\s*33|0033|0)[^\dA-Za-z]{0,3}[1-9](?:[^\dA-Za-z]{0,3}\d){8}|@|\(at\)|\barobase\b|https?://|www\."
                     r"|\b[\w-]+\.(fr|com|net|org|immo|eu)\b", re.I)
# Ce qui choisit l'acheteur (interdit : c'est une discrimination) ; puis ce qui sonne faux (déconseillé).
# Comparés sans accents, sans majuscules, sans ponctuation.
MOTS_INTERDITS = ("etrangers s abstenir", "etranger s abstenir", "pas d etranger", "pas d etrangers", "francais de souche",
                  "famille francaise", "de nationalite", "chretien", "chretiens", "musulman", "musulmans", "juif", "juifs",
                  "sans enfant", "sans enfants", "pas d enfant", "pas d enfants", "celibataire", "celibataires",
                  "couple marie", "s abstenir")
MOTS_A_EVITER = ("idéal jeune couple", "idéal pour jeune couple", "idéal retraités", "quartier sûr",
                 "sans vis-à-vis garanti", "affaire à saisir", "à saisir", "rare", "coup de cœur", "urgent")
MOTS_DE_VOIE = {"rue", "chemin", "avenue", "impasse", "route", "allee", "boulevard", "place", "traverse", "cours", "montee",
                "lotissement", "residence", "quartier", "lieu", "dit", "ch", "av", "bd", "rte", "imp", "des", "de", "du",
                "la", "le", "les", "aux", "au", "bis", "ter", "village", "centre", "bourg", "ville", "saint", "sainte"}
PHOTO_PIXELS = 60_000_000  # au-delà, ce n'est pas une photo de téléphone
PHOTO_COTE = 2400  # pixels : assez pour un site d'annonces, assez léger pour un courriel


def _milliers(nombre):
    return f"{nombre:,}".replace(",", "\u202f")


def mandat_de(maison):
    return maison.mandats.filter(etat=Mandat.Etat.SIGNE).order_by("-pk").first()


def annonce_de(maison, auteur=None, creer=True):
    """L'annonce du mandat signé. Elle naît au prix du mandat, honoraires à la charge du vendeur.

    Si le mandat a cessé alors que l'annonce a paru, elle reste ouverte le temps de l'enlever des sites.
    """
    mandat = mandat_de(maison)
    if mandat is None:
        reste = parutions_a_enlever(maison).select_related("annonce").last()
        return reste.annonce if reste else None
    annonce = Annonce.objects.filter(mandat=mandat).first()
    if annonce is None and creer:
        annonce, _ = Annonce.objects.get_or_create(mandat=mandat, defaults={
            "prix_affiche": mandat.prix, "honoraires_a_la_charge_de": "vendeur",
            "responsable": maison.responsable or auteur})
    return annonce


def mandat_en_cours(annonce):
    return annonce.mandat.etat == Mandat.Etat.SIGNE


def diffusee(annonce):
    return annonce.etat in (Annonce.Etat.AVANT_PREMIERE, Annonce.Etat.EN_LIGNE)


# Les photos

def _ranger_une_photo(maison, fichier):
    """Vérifie la photo, puis la refait : redressée, réduite, sans rien d'autre que l'image (ni lieu, ni appareil)."""
    genre, empreinte = pieces._verifier(fichier)
    if genre == "pdf":
        raise ValidationError("Une photo est attendue (JPEG ou PNG), pas un PDF.")
    try:
        fichier.seek(0)
        image = Image.open(fichier)
        if image.width * image.height > PHOTO_PIXELS:
            raise ValueError("trop grande")
        image = ImageOps.exif_transpose(image)
        if image.mode.startswith("I"):  # PNG 16 bits
            image = image.point(lambda valeur: valeur / 256).convert("L")
        if image.mode in ("RGBA", "LA", "P", "PA"):
            image = image.convert("RGBA")
            fond = Image.new("RGB", image.size, "white")
            fond.paste(image, mask=image.getchannel("A"))
            image = fond
        image = image.convert("RGB")
        image.thumbnail((PHOTO_COTE, PHOTO_COTE))
        propre = Image.new("RGB", image.size)
        propre.paste(image)  # une image neuve : aucun commentaire ni profil de l'ancienne ne suit
        tampon = io.BytesIO()
        propre.save(tampon, "JPEG", quality=86)
    except Exception:
        raise ValidationError("Cette photo ne s’ouvre pas, ou elle est trop grande : reprenez-la, ou choisissez-en une autre.")
    return ContentFile(tampon.getvalue()), empreinte


@transaction.atomic
def ajouter_des_photos(maison, auteur, fichiers):
    """Plusieurs photos d'un coup. Une photo déjà là n'est pas ajoutée deux fois."""
    fichiers = [f for f in fichiers if f]
    if not fichiers:
        raise ValidationError("Choisissez au moins une photo.")
    if len(fichiers) > 20:
        raise ValidationError("Pas plus de 20 photos à la fois : envoyez-les en deux fois.")
    pieces._verrouiller(maison)
    connues = set(maison.photos.values_list("empreinte", flat=True))
    if len(connues) + len(fichiers) > PHOTOS_MAXIMUM:
        raise ValidationError(f"Pas plus de {PHOTOS_MAXIMUM} photos : gardez les meilleures.")
    annonce = annonce_de(maison, auteur, creer=False)
    if annonce is not None:
        _modifiable(annonce)
    verifiees = [(fichier, *_ranger_une_photo(maison, fichier)) for fichier in fichiers]
    rang = (maison.photos.order_by("-ordre").values_list("ordre", flat=True).first() or 0) + 1
    ajoutees, chemins = [], []
    try:
        for fichier, propre, empreinte in verifiees:
            if empreinte in connues:
                continue
            connues.add(empreinte)
            chemin = default_storage.save(f"photos/{maison.pk}/{uuid4().hex[:12]}.jpg", propre)
            chemins.append(chemin)
            ajoutees.append(Photo.objects.create(
                maison=maison, fichier=chemin, empreinte=empreinte, ordre=rang,
                nom=(getattr(fichier, "name", "") or "").replace("\x00", "")[-120:]))
            rang += 1
    except Exception:
        for chemin in chemins:
            default_storage.delete(chemin)
        raise
    if ajoutees:
        _l_annonce_a_change(maison, auteur, "photos ajoutées")
    return ajoutees


@transaction.atomic
def retirer_la_photo(maison, auteur, photo_pk):
    pieces._verrouiller(maison)
    photo = maison.photos.filter(pk=photo_pk).first()
    if photo is None:
        raise ValidationError("Cette photo a déjà été retirée.")
    annonce = annonce_de(maison, auteur, creer=False)
    if annonce is not None:
        _modifiable(annonce)
        if (diffusee(annonce) or _sites(annonce)) and maison.photos.count() <= PHOTOS_MINIMUM:
            raise ValidationError(f"L’annonce est diffusée : elle garde au moins {PHOTOS_MINIMUM} photos. "
                                  "Ajoutez d’abord celle qui la remplace.")
    chemin = photo.fichier
    photo.delete()
    transaction.on_commit(lambda: default_storage.delete(chemin))
    _l_annonce_a_change(maison, auteur, "photo retirée")


def _deplacer(maison, auteur, photo_pk, vers):
    pieces._verrouiller(maison)
    rangees = list(maison.photos.order_by("ordre", "pk"))
    place = next((i for i, photo in enumerate(rangees) if photo.pk == photo_pk), None)
    if place is None:
        raise ValidationError("Cette photo a été retirée.")
    annonce = annonce_de(maison, auteur, creer=False)
    if annonce is not None:
        _modifiable(annonce)
    cible = 0 if vers == "premiere" else max(place - 1, 0)
    if cible == place:
        return
    rangees.insert(cible, rangees.pop(place))
    for rang, photo in enumerate(rangees, start=1):
        if photo.ordre != rang:
            photo.ordre = rang
            photo.save(update_fields=["ordre"])
    _l_annonce_a_change(maison, auteur, "ordre des photos")


@transaction.atomic
def mettre_en_premier(maison, auteur, photo_pk):
    """La photo principale : celle que l'acheteur voit dans la liste."""
    _deplacer(maison, auteur, photo_pk, "premiere")


@transaction.atomic
def avancer_la_photo(maison, auteur, photo_pk):
    """Une place plus tôt : pour ranger les photos dans l'ordre de la visite."""
    _deplacer(maison, auteur, photo_pk, "avant")


def ouvrir_la_photo(maison, numero):
    photos = list(maison.photos.all())
    if not 1 <= numero <= len(photos):
        raise FileNotFoundError
    chemin = photos[numero - 1].fichier
    genre = chemin.rsplit(".", 1)[-1].lower()
    return default_storage.open(chemin, "rb"), genre, pieces.TYPES.get(genre, "application/octet-stream")


def photos_a_joindre(maison):
    """Toutes les photos dans l'ordre, en un fichier : pour les déposer sur un site d'annonces."""
    tampon, rang = io.BytesIO(), 0
    with zipfile.ZipFile(tampon, "w", zipfile.ZIP_STORED) as archive:
        for photo in maison.photos.all():
            try:
                with default_storage.open(photo.fichier, "rb") as contenu:
                    archive.writestr(f"{rang + 1:02d}.{photo.fichier.rsplit('.', 1)[-1].lower()}", contenu.read())
            except FileNotFoundError:
                continue
            rang += 1
    return tampon.getvalue() if rang else b""


# La maison en chiffres, le titre et le texte

def _entier(texte, nom, maximum, obligatoire=True):
    brut = "".join((texte or "").split()).replace("\u202f", "").replace("€", "").replace("m²", "")
    if not brut and not obligatoire:
        return None
    if not (brut.isascii() and brut.isdigit() and len(brut) <= 7 and 0 < int(brut) <= maximum):
        raise ValidationError(f"{nom} : écrivez un nombre entier.")
    return int(brut)


@transaction.atomic
def noter_les_chiffres(maison, auteur, surface, terrain, nombre_pieces, chambres, etat, debroussaillement=None,
                       copro=None):
    """Ce que l'annonce doit dire du bien : surface, composition, état. Et l'obligation de débroussailler."""
    pieces._verrouiller(maison)
    annonce = annonce_de(maison, auteur)
    if annonce is None:
        raise ValidationError("L’annonce se prépare une fois le mandat signé.")
    _modifiable(annonce)
    maison.surface_m2 = _entier(surface, "Surface habitable", 2000)
    maison.terrain_m2 = _entier(terrain, "Terrain", 2_000_000, obligatoire=False)
    maison.nombre_pieces = _entier(nombre_pieces, "Nombre de pièces", 40)
    maison.chambres = _entier(chambres, "Chambres", 30, obligatoire=False)
    if maison.chambres and maison.chambres >= maison.nombre_pieces:
        raise ValidationError("Il y a plus de chambres que de pièces : vérifiez les deux nombres.")
    if etat not in dict(ETATS):
        raise ValidationError("Choisissez l’état de la maison.")
    maison.etat_general = etat
    if debroussaillement is not None:
        maison.debroussaillement = debroussaillement
    maison.save()
    if maison.copropriete:
        lots, charges, procedure = copro or ("", "", None)
        annonce.copro_lots = _entier(lots, "Nombre de lots", 5000)
        annonce.copro_charges = _entier(charges, "Charges par an", 500_000)
        if procedure is None:
            raise ValidationError("Dites s’il y a une procédure en cours dans la copropriété.")
        annonce.copro_procedure = procedure
        annonce.save()
    _l_annonce_a_change(maison, auteur, "chiffres de la maison")


def proposer_un_texte(maison):
    """Un point de départ tiré de la fiche : des faits, dans l'ordre où un acheteur les cherche.

    Ce n'est pas un texte rédigé : la personne qui a visité la maison y met la lumière, la vue, le quartier.
    """
    faits = []
    debut = f"À {maison.commune}, maison" if maison.commune else "Maison"
    if maison.surface_m2:
        debut += f" de {maison.surface_m2} m²"
    if maison.terrain_m2:
        debut += f" sur un terrain de {_milliers(maison.terrain_m2)} m²"
    faits.append(debut + ".")
    if maison.nombre_pieces:
        compo = f"{maison.nombre_pieces} pièces"
        if maison.chambres:
            compo += f", dont {maison.chambres} chambre{'s' if maison.chambres > 1 else ''}"
        faits.append(compo.capitalize() + ".")
    plus = [nom for champ, nom in (("piscine", "piscine"), ("panneaux_solaires", "panneaux solaires"),
                                   ("forage", "forage")) if getattr(maison, champ)]
    if plus:
        faits.append("Avec " + pieces._liste(plus) + ".")
    if maison.annee_construction:
        faits.append(f"Construite en {maison.annee_construction}"
                     + (f", {ETAT_EN_CLAIR[maison.etat_general]}." if maison.etat_general in ETAT_EN_CLAIR else "."))
    elif maison.etat_general in ETAT_EN_CLAIR:
        faits.append(ETAT_EN_CLAIR[maison.etat_general].capitalize() + ".")
    faits.append("[À écrire avec vos mots, en trois ou quatre phrases : la lumière, les volumes, le jardin, la vue ; le "
                 "chauffage, le stationnement ; ce qui est à refaire, dit simplement ; le quartier et ce qui est à pied, "
                 "avec des distances vraies.]")
    return " ".join(faits[:2]) + "\n\n" + " ".join(faits[2:-1]) + ("\n\n" if len(faits) > 3 else "") + faits[-1]


def titre_propose(maison):
    morceaux = ["Maison"]
    if maison.nombre_pieces:
        morceaux.append(f"{maison.nombre_pieces} pièces")
    if maison.surface_m2:
        morceaux.append(f"de {maison.surface_m2} m²")
    plus = "avec piscine" if maison.piscine else f"sur {_milliers(maison.terrain_m2)} m² de terrain" if maison.terrain_m2 else ""
    return " ".join(morceaux + ([plus] if plus else [])) + (f" à {maison.commune}" if maison.commune else "")


def _sans_accent(texte):
    return "".join(c for c in unicodedata.normalize("NFD", texte.lower()) if unicodedata.category(c) != "Mn")


def _mots(texte):
    """Sans accents, sans majuscules, sans ponctuation : pour comparer ce qui s'écrit de dix façons."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", _sans_accent(texte)).split())


def _mots_de_l_adresse(maison):
    """Ce qui, dans l'adresse, désigne la voie : ni le numéro, ni « chemin des », ni la commune."""
    commune = set(_mots(maison.commune or "").split())
    return [mot for mot in _mots(maison.adresse or "").split()
            if len(mot) >= 4 and not mot.isdigit() and mot not in MOTS_DE_VOIE and mot not in commune]


def alertes_du_texte(titre, texte, maison=None):
    """Ce qui ferait refuser l'annonce par un site, ou qui choisit l'acheteur à sa place. Les quatre premières bloquent."""
    alertes, tout = [], f"{titre}\n{texte}"
    bas, mots = tout.lower().replace("'", "’"), f" {_mots(tout)} "
    if "[" in tout or "]" in tout:
        alertes.append("Il reste un passage entre crochets à écrire.")
    if CONTACT.search(tout):
        alertes.append("Retirez le téléphone, l’adresse de courriel ou le lien : les sites d’annonces les refusent.")
    if maison is not None and any(f" {mot} " in mots for mot in _mots_de_l_adresse(maison)):
        alertes.append("Retirez le nom de la rue : l’annonce ne donne que la commune, le vendeur y tient.")
    interdits = [mot for mot in MOTS_INTERDITS if f" {mot} " in mots]
    if interdits:
        alertes.append("Retirez « " + " », « ".join(interdits[:2]) + " » : une annonce décrit la maison, elle ne choisit "
                       "pas l’acheteur (c’est interdit).")
    trouves = [mot for mot in MOTS_A_EVITER if re.search(r"(?<!\w)" + re.escape(mot) + r"(?!\w)", bas)]
    if trouves:
        alertes.append("À éviter : « " + " », « ".join(trouves) + " ». Décrivez la maison, pas l’acheteur ni l’urgence.")
    lettres = [c for c in texte if c.isalpha()]
    if lettres and sum(c.isupper() for c in lettres) > len(lettres) * 0.3:
        alertes.append("Trop de majuscules : écrivez en phrases.")
    return alertes


@transaction.atomic
def ecrire(maison, auteur, titre, texte):
    pieces._verrouiller(maison)
    annonce = annonce_de(maison, auteur)
    if annonce is None:
        raise ValidationError("L’annonce se prépare une fois le mandat signé.")
    _modifiable(annonce)
    titre = " ".join(titre.replace("\x00", "").split())
    texte = texte.replace("\x00", "").replace("\r\n", "\n").strip()
    if not titre:
        raise ValidationError("Donnez un titre à l’annonce.")
    if len(titre) > 90:
        raise ValidationError("Le titre est trop long : 90 caractères au plus.")
    if len(texte) < TEXTE_MINIMUM:
        raise ValidationError(f"Le texte est trop court ({len(texte)} caractères) : visez au moins {TEXTE_MINIMUM}, "
                              "c’est ce qui donne envie de visiter.")
    if len(texte) > 4000:
        raise ValidationError("Le texte est trop long : 4 000 caractères au plus.")
    bloquantes = [a for a in alertes_du_texte(titre, texte, maison) if a.startswith(("Il reste", "Retirez"))]
    if bloquantes:
        raise ValidationError(bloquantes[0])
    annonce.titre, annonce.texte = titre, texte
    annonce.save(update_fields=["titre", "texte"])
    _l_annonce_a_change(maison, auteur, "texte de l’annonce")
    return annonce


# Les mentions que la loi demande, composées à partir du dossier

def composition(maison):
    """Surface, pièces, terrain : en une ligne, pour le vendeur comme pour les sites."""
    morceaux = []
    if maison.surface_m2:
        morceaux.append(f"{maison.surface_m2} m² habitables")
    if maison.nombre_pieces:
        morceaux.append(f"{maison.nombre_pieces} pièces" + (
            f" dont {maison.chambres} chambre{'s' if maison.chambres > 1 else ''}" if maison.chambres else ""))
    if maison.terrain_m2:
        morceaux.append(f"terrain de {_milliers(maison.terrain_m2)} m²")
    return ", ".join(morceaux)


def reference(annonce):
    return f"M{annonce.mandat.numero}" if annonce.mandat.numero else f"A{annonce.pk}"


def mentions_du_bien(annonce):
    """Les lignes ajoutées d'office sous le texte. Rien n'est tapé à la main : tout vient du mandat et des pièces."""
    maison = annonce.mandat.maison
    lignes = []
    if annonce.prix_affiche:
        lignes.append(f"Prix : {_milliers(annonce.prix_affiche)} €. Honoraires à la charge du vendeur.")
    if composition(maison):
        compo = composition(maison)
        lignes.append(compo[0].upper() + compo[1:] + ".")
    if maison.copropriete and annonce.copro_lots:
        lignes.append(
            f"Bien en copropriété : {annonce.copro_lots} lots. Montant moyen annuel de la quote-part du budget "
            f"prévisionnel à la charge du vendeur : {_milliers(annonce.copro_charges or 0)} €. "
            + ("Le syndicat des copropriétaires fait l’objet d’une procédure (plan de sauvegarde, administration "
               "provisoire ou carence)." if annonce.copro_procedure else
               "Le syndicat des copropriétaires ne fait l’objet d’aucune procédure."))
    if maison.classe_energie and maison.classe_climat:
        energie = f"Classe énergie {maison.classe_energie}"
        if maison.dpe_consommation:
            energie += f" ({maison.dpe_consommation} kWh/m²/an)"
        climat = f"classe climat {maison.classe_climat}"
        if maison.dpe_emissions is not None:
            climat += f" ({maison.dpe_emissions} kg CO₂/m²/an)"
        lignes.append(f"{energie}, {climat}.")
        if maison.classe_energie.upper() in ("F", "G"):
            lignes.append(f"Logement à consommation énergétique excessive : classe {maison.classe_energie.upper()}.")
    if maison.dpe_depense_min and maison.dpe_depense_max:
        lignes.append(
            "Montant estimé des dépenses annuelles d’énergie pour un usage standard : entre "
            f"{_milliers(maison.dpe_depense_min)} € et {_milliers(maison.dpe_depense_max)} € par an. Prix moyens des "
            f"énergies indexés sur l’année {maison.dpe_annee_prix} (abonnements compris).")
    elif maison.depenses_energie:
        lignes.append(f"Dépenses annuelles d’énergie estimées : {maison.depenses_energie}.")
    if maison.debroussaillement:
        lignes.append("Ce bien est soumis à une obligation légale de débroussaillement.")
    lignes.append(GEORISQUES + ".")
    return lignes


def mentions(annonce):
    """Les mentions du bien, puis qui publie l'annonce et comment la retrouver."""
    lignes = mentions_du_bien(annonce)
    from . import mentions as de_l_agence
    agence = [Reglage.valeur_de("agence_nom", ""), Reglage.valeur_de("agence_siren", ""), de_l_agence.carte()]
    if agence[0]:
        lignes.append(agence[0] + (f", SIREN {agence[1]}" if agence[1] else "")
                      + (f", {agence[2][0].lower()}{agence[2][1:]}" if agence[2] else "") + ".")
    bareme = Reglage.valeur_de("agence_bareme", "")
    if bareme:
        lignes.append(f"Barème des honoraires : {bareme}")
    lignes.append(f"Référence {reference(annonce)}. Pour visiter, contactez l’agence en citant cette référence.")
    return lignes


def texte_seul(annonce):
    """Le champ « description » d'un site : le texte, puis les mentions."""
    return "\n\n".join(morceau for morceau in (annonce.texte, "\n".join(mentions(annonce))) if morceau)


def texte_complet(annonce):
    """Tout en un bloc : le titre, le texte, puis les mentions."""
    return "\n\n".join(morceau for morceau in (annonce.titre, texte_seul(annonce)) if morceau)


# L'accord du vendeur

def empreinte(annonce):
    """Ce que le vendeur valide : tout ce qui paraît. Titre, texte, prix, photos et leur ordre, chiffres, mentions."""
    maison = annonce.mandat.maison
    contenu = "\x1f".join([annonce.titre, annonce.texte, str(annonce.prix_affiche or ""),
                           *maison.photos.values_list("empreinte", flat=True), "\x1e", *mentions_du_bien(annonce)])
    return hashlib.sha256(contenu.encode()).hexdigest()


def accord_valable(annonce):
    return bool(annonce.validee_par_le_vendeur_le) and annonce.empreinte_validee == empreinte(annonce)


def _modifiable(annonce):
    if annonce.etat == Annonce.Etat.RETIREE:
        raise ValidationError("Cette annonce est retirée : elle ne se modifie plus.")
    if not mandat_en_cours(annonce):
        raise ValidationError("Le mandat n’est plus en cours : l’annonce ne se modifie plus, elle se retire.")


A_REVOIR = "Annonce modifiée : redemander l’accord du vendeur"
A_REPORTER = "Annonce validée de nouveau : reporter la nouvelle version sur les sites"
A_ENLEVER = "Enlever l’annonce des sites où elle est parue"
A_METTRE_EN_LIGNE = "Mettre l’annonce en ligne"


def _tache(annonce, auteur, titre, quand=None):
    maison = annonce.mandat.maison
    if not maison.taches.filter(faite_le__isnull=True, titre=titre).exists():
        Tache.objects.create(titre=titre, maison=maison, responsable=maison.responsable or auteur,
                             pour_le=quand or timezone.now())


def _fermer(annonce, titre, maintenant=None):
    annonce.mandat.maison.taches.filter(faite_le__isnull=True, titre=titre).update(faite_le=maintenant or timezone.now())


def _l_annonce_a_change(maison, auteur, quoi):
    """Tout changement de ce que le vendeur a vu fait tomber son accord : il revoit l'annonce avant qu'elle parte.

    Si l'annonce est déjà diffusée, les sites gardent la version validée tant qu'il n'a pas redit oui : la tâche
    entre dans la liste du jour.
    """
    annonce = Annonce.objects.filter(mandat__maison=maison).exclude(etat=Annonce.Etat.RETIREE).order_by("-pk").first()
    if annonce is None:
        return
    actuelle = empreinte(annonce)
    if annonce.envoyee_au_vendeur_le and not annonce.validee_par_le_vendeur_le and annonce.empreinte_envoyee != actuelle:
        # envoyée, pas encore validée, puis modifiée : ce qu'il a reçu n'est plus l'annonce, il faut la lui renvoyer
        annonce.envoyee_au_vendeur_le, annonce.empreinte_envoyee = None, ""
        annonce.save(update_fields=["envoyee_au_vendeur_le", "empreinte_envoyee"])
    if annonce.validee_par_le_vendeur_le and annonce.empreinte_validee != actuelle:
        annonce.validee_par_le_vendeur_le, annonce.empreinte_validee, annonce.accord_comment = None, "", ""
        annonce.envoyee_au_vendeur_le, annonce.empreinte_envoyee = None, ""
        annonce.save(update_fields=["validee_par_le_vendeur_le", "empreinte_validee", "accord_comment",
                                    "envoyee_au_vendeur_le", "empreinte_envoyee"])
        Journal.objects.create(auteur=auteur, par_ia=False, action="accord du vendeur à redemander",
                               objet=f"Annonce {annonce.pk}", detail=quoi[:200])
        if annonce.etat != Annonce.Etat.PREPARATION:
            _tache(annonce, auteur, A_REVOIR)


def a_revoir(annonce):
    """Diffusée, mais plus conforme à ce que le vendeur a validé."""
    return annonce.etat != Annonce.Etat.PREPARATION and annonce.etat != Annonce.Etat.RETIREE and not accord_valable(annonce)


def avant_l_accord(annonce):
    """Ce qui doit être prêt avant de montrer l'annonce au vendeur."""
    maison = annonce.mandat.maison
    manques = []
    nombre = maison.photos.count()
    if nombre < PHOTOS_MINIMUM:
        manques.append(f"au moins {PHOTOS_MINIMUM} photos ({nombre} pour l’instant)")
    if not (maison.surface_m2 and maison.nombre_pieces and maison.etat_general):
        manques.append("la maison en chiffres")
    if maison.debroussaillement is None:
        manques.append("la réponse sur le débroussaillement")
    if maison.copropriete and (annonce.copro_lots is None or annonce.copro_procedure is None):
        manques.append("les mentions de copropriété")
    if not annonce.titre or not annonce.texte:
        manques.append("le texte de l’annonce")
    du_dossier = pieces.manques(maison, "annonce")
    if du_dossier or not (maison.classe_energie and maison.classe_climat and pieces.depense_affichee(maison)):
        manques.append("les diagnostics de l’annonce (" + pieces._liste(
            [nom[0].lower() + nom[1:] for nom in du_dossier] or ["les chiffres du DPE"]) + ")")
    return manques


def suite_avec_avant_premiere(annonce):
    """Ce que le vendeur a lu. Si rien n'a été gardé (annonce d'avant ce suivi), les acheteurs inscrits décident."""
    if annonce.avec_avant_premiere is not None:
        return annonce.avec_avant_premiere
    return bool(acheteurs_en_avant_premiere(annonce))


def suite_annoncee(annonce):
    """Ce qui est dit au vendeur de la suite : une avant-première s'il y a des acheteurs inscrits pour cette maison,
    sinon la mise en ligne directe. Une fois le message envoyé, ce qu'il a lu est gardé, et le logiciel le tient."""
    avec = annonce.avec_avant_premiere if annonce.envoyee_au_vendeur_le and annonce.avec_avant_premiere is not None \
        else bool(acheteurs_en_avant_premiere(annonce))
    if avec:
        return (f"Ensuite : pendant {AVANT_PREMIERE_JOURS} jours ouvrés, je présente l’annonce d’abord aux acheteurs déjà "
                "inscrits chez nous dont la recherche correspond. Elle est ensuite mise en ligne. Je vous écris à "
                "chaque étape, avec la date.")
    return "Ensuite : dès votre accord, je mets l’annonce en ligne et je vous envoie les liens."


def message_d_accord(annonce, agent=None, maintenant=None):
    """Ce que le vendeur reçoit : son annonce telle qu'elle paraîtra, et ce qui se passe ensuite."""
    maison = annonce.mandat.maison
    if avant_l_accord(annonce) or accord_valable(annonce) or not mandat_en_cours(annonce):
        return ""
    nombre = maison.photos.count()
    dites = []
    if maison.classe_energie and maison.classe_climat:
        dites.append(f"classe énergie {maison.classe_energie}, classe climat {maison.classe_climat}")
    if maison.dpe_depense_min and maison.dpe_depense_max:
        dites.append(f"dépense d’énergie estimée entre {_milliers(maison.dpe_depense_min)} € et "
                     f"{_milliers(maison.dpe_depense_max)} € par an")
    if maison.debroussaillement:
        dites.append("obligation de débroussaillement")
    dites.append("renvoi au site public des risques (Géorisques)")
    if annonce.etat == Annonce.Etat.PREPARATION:
        debut = "Voici l’annonce de votre maison, telle qu’elle paraîtra. Rien n’est diffusé sans votre accord."
    elif _sites(annonce):
        debut = ("J’ai modifié l’annonce de votre maison. Voici la nouvelle version : les sites gardent l’ancienne tant "
                 "que vous ne m’avez pas donné votre accord (seules les mentions légales sont mises à jour sans attendre).")
    else:
        fin = fin_de_l_avant_premiere(annonce)
        debut = ("J’ai modifié l’annonce de votre maison. Voici la nouvelle version. Elle n’est visible sur aucun site : "
                 + (f"la mise en ligne reste prévue le {pieces._jour_long(fin)}, une fois votre accord donné."
                    if annonce.etat == Annonce.Etat.AVANT_PREMIERE and fin > timezone.localdate(maintenant or timezone.now())
                    else "elle ne repartira qu’une fois votre accord donné."))
    return "\n\n".join(morceau for morceau in [
        pieces._salut(maison), debut,
        f"{annonce.titre}\n{_milliers(annonce.prix_affiche)} € (honoraires à la charge du vendeur, compris dans ce prix)\n"
        + composition(maison)[0].upper() + composition(maison)[1:] + ".",
        annonce.texte,
        f"Avec {nombre} photos, que je vous envoie en pièce jointe (un dossier à ouvrir), dans l’ordre où elles paraîtront.",
        "Sous le texte figurent les mentions obligatoires, tirées de vos diagnostics : " + pieces._liste(dites) + ".",
        f"Le texte ne donne ni votre rue ni votre numéro : l’annonce indique seulement « {maison.commune} »."
        if maison.commune else "",
        "Si tout vous convient, répondez simplement « d’accord » à ce message. Sinon, dites-moi ce qu’il faut "
        "changer : un mot, une photo à retirer, un détail à ne pas montrer. Rien ne part tant que vous n’avez pas "
        "répondu, et vous pourrez toujours me demander une correction ensuite.",
        suite_annoncee(annonce) if annonce.etat == Annonce.Etat.PREPARATION else "",
        pieces._signature(agent)] if morceau)


@transaction.atomic
def noter_l_envoi(annonce, auteur, maintenant=None):
    """Le message est parti : on garde quelle version, et ce qu'il dit de la suite. Un second appui ne réécrit rien."""
    pieces._verrouiller(annonce.mandat.maison)
    annonce.refresh_from_db()
    _modifiable(annonce)
    if avant_l_accord(annonce):
        raise ValidationError("L’annonce n’est pas prête à être montrée au vendeur.")
    actuelle = empreinte(annonce)
    if annonce.envoyee_au_vendeur_le and annonce.empreinte_envoyee == actuelle:
        raise ValidationError("L’envoi de cette version est déjà noté.")
    if accord_valable(annonce):
        raise ValidationError("Le vendeur a déjà donné son accord sur cette version.")
    annonce.envoyee_au_vendeur_le, annonce.empreinte_envoyee = maintenant or timezone.now(), actuelle
    if annonce.etat == Annonce.Etat.PREPARATION:
        annonce.avec_avant_premiere = bool(acheteurs_en_avant_premiere(annonce))  # ce qu'il vient de lire
    annonce.save(update_fields=["envoyee_au_vendeur_le", "empreinte_envoyee", "avec_avant_premiere"])


@transaction.atomic
def noter_l_accord(annonce, auteur, comment, maintenant=None):
    """Le vendeur a dit oui, par écrit : on garde quand, comment, et sur quelle version exactement."""
    pieces._verrouiller(annonce.mandat.maison)
    annonce.refresh_from_db()
    _modifiable(annonce)
    manques = avant_l_accord(annonce)
    if manques:
        raise ValidationError("Avant l’accord du vendeur, il manque : " + pieces._liste(manques) + ".")
    comment = " ".join(comment.replace("\x00", "").split())[:120]
    if not comment:
        raise ValidationError("Notez comment le vendeur a donné son accord : « par SMS », « par courriel »…")
    maintenant = maintenant or timezone.now()
    if accord_valable(annonce):
        raise ValidationError("Le vendeur a déjà donné son accord sur cette version.")
    if not annonce.envoyee_au_vendeur_le or annonce.empreinte_envoyee != empreinte(annonce):
        annonce.envoyee_au_vendeur_le = None
        noter_l_envoi(annonce, auteur, maintenant)
        annonce.refresh_from_db()
    annonce.validee_par_le_vendeur_le, annonce.accord_comment = maintenant, comment
    annonce.empreinte_validee = empreinte(annonce)
    annonce.save(update_fields=["validee_par_le_vendeur_le", "accord_comment", "empreinte_validee"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="annonce validée par le vendeur",
                           objet=f"Annonce {annonce.pk}", detail=comment)
    _fermer(annonce, A_REVOIR, maintenant)
    if annonce.etat != Annonce.Etat.PREPARATION and annonce.parutions.filter(retiree_le__isnull=True).exists():
        _tache(annonce, auteur, A_REPORTER, maintenant)


# Où en est l'annonce

def points(annonce):
    """Les cinq points de la préparation, dans l'ordre, avec ce qui manque à chacun."""
    maison = annonce.mandat.maison
    nombre = maison.photos.count()
    chiffres = bool(maison.surface_m2 and maison.nombre_pieces and maison.etat_general
                    and maison.debroussaillement is not None
                    and (not maison.copropriete or (annonce.copro_lots is not None and annonce.copro_procedure is not None)))
    du_dossier = pieces.manques(maison, "annonce")
    energie = bool(maison.classe_energie and maison.classe_climat and pieces.depense_affichee(maison))
    accord = accord_valable(annonce)
    detail_chiffres = " · ".join(morceau for morceau in (
        f"{maison.surface_m2} m²" if maison.surface_m2 else "", f"{maison.nombre_pieces} pièces" if maison.nombre_pieces else "",
        dict(ETATS).get(maison.etat_general, "").lower()) if morceau)
    return [
        {"cle": "photos", "nom": "Photos", "fait": nombre >= PHOTOS_MINIMUM,
         "detail": ("Aucune photo" if not nombre else f"{nombre} photo{'s' if nombre > 1 else ''}")
         + ("" if nombre >= PHOTOS_CONSEILLEES else f" · {PHOTOS_CONSEILLEES} conseillées" if nombre >= PHOTOS_MINIMUM
            else f" · {PHOTOS_MINIMUM} au moins")},
        {"cle": "chiffres", "nom": "La maison en chiffres", "fait": chiffres,
         "detail": detail_chiffres if chiffres else "Surface, pièces, état : à remplir"},
        {"cle": "texte", "nom": "Titre et texte", "fait": bool(annonce.titre and annonce.texte),
         "detail": annonce.titre or "À écrire"},
        {"cle": "mentions", "nom": "Mentions obligatoires", "fait": not du_dossier and energie,
         "detail": "Ajoutées d’office sous le texte" if not du_dossier and energie else
         "Il manque : " + pieces._liste([nom[0].lower() + nom[1:] for nom in du_dossier] or ["les chiffres du DPE"])},
        {"cle": "accord", "nom": "Accord du vendeur", "fait": accord,
         "detail": f"Donné {annonce.accord_comment} le {pieces._jour(timezone.localdate(annonce.validee_par_le_vendeur_le))}"
         if accord else "Envoyée le " + pieces._jour(timezone.localdate(annonce.envoyee_au_vendeur_le)) + " · réponse attendue"
         if annonce.envoyee_au_vendeur_le else "À demander maintenant : l’annonce est prête" if not avant_l_accord(annonce)
         else "À demander quand le reste est prêt"},
    ]


def _communes(texte):
    """Les communes d'une recherche, une par une, écrites comme on les compare (« St » vaut « Saint »)."""
    propres = []
    for morceau in re.split(r"[,;/\n]| et | ou ", texte or ""):
        mots = [{"st": "saint", "ste": "sainte"}.get(mot, mot) for mot in _mots(morceau).split()]
        if mots and mots[0] not in ("pas", "sauf", "hors"):
            propres.append(" ".join(mots))
    return propres


def _cherche_ici(recherche, commune):
    voulues = _communes(recherche.communes)
    return not voulues or any(commune == voulue or commune.startswith(voulue + " ") for voulue in voulues)


def acheteurs_en_avant_premiere(annonce, utilisateur=None):
    """Les acheteurs déjà inscrits pour qui cette maison est possible : budget connu et suffisant, commune cherchée.

    Sans utilisateur : toute l'agence (pour savoir s'il y a une avant-première à faire). Avec : ceux qu'il suit.
    """
    from .parcours import a_lui
    prix, commune = annonce.prix_affiche or 0, " ".join(_communes(annonce.mandat.maison.commune or ""))
    actifs = Recherche.objects.exclude(etat__in=(Recherche.Etat.A_ACHETE, Recherche.Etat.DESINSCRIT)).filter(
        budget_max__gte=prix * 0.95, budget_max__lte=prix * 1.5).select_related("personne")
    if utilisateur is not None:
        actifs = a_lui(actifs, utilisateur, "personne__responsable")
    return [r for r in actifs if commune and _cherche_ici(r, commune)]


def fin_de_l_avant_premiere(annonce):
    """Le jour annoncé au vendeur pour la mise en ligne : trois jours ouvrés pleins après le départ."""
    if not annonce.avant_premiere_le:
        return None
    jour = pieces._jour_ouvre(timezone.localdate(annonce.avant_premiere_le))  # lancée un dimanche : compte du lundi
    for _ in range(AVANT_PREMIERE_JOURS):
        jour = pieces._jour_ouvre(jour + timedelta(days=1))
    return jour


def _verrou(annonce, maintenant):
    if not mandat_en_cours(annonce):
        raise ValidationError("L’annonce ne peut pas partir : le mandat n’est plus en cours.")
    if not accord_valable(annonce):
        raise ValidationError("L’annonce ne peut pas partir : elle a changé depuis l’accord du vendeur, il doit la revoir."
                              if annonce.envoyee_au_vendeur_le or annonce.etat != Annonce.Etat.PREPARATION else
                              "L’annonce ne peut pas partir sans l’accord écrit du vendeur.")
    try:
        verrous.verifier_mise_en_ligne(annonce, maintenant=maintenant)
    except verrous.Verrou as refus:
        raise ValidationError("L’annonce ne peut pas partir : " + " ; ".join(refus.raisons) + ".")
    if annonce.mandat.maison.photos.count() < PHOTOS_MINIMUM:
        raise ValidationError(f"Il faut au moins {PHOTOS_MINIMUM} photos.")


@transaction.atomic
def lancer_l_avant_premiere(annonce, auteur, maintenant=None):
    """Trois jours pour les acheteurs déjà inscrits ; la mise en ligne entre dans la liste du jour."""
    maintenant = maintenant or timezone.now()
    pieces._verrouiller(annonce.mandat.maison)
    annonce.refresh_from_db()
    if annonce.etat != Annonce.Etat.PREPARATION:
        raise ValidationError("L’avant-première est déjà lancée.")
    _verrou(annonce, maintenant)
    if not suite_avec_avant_premiere(annonce):
        raise ValidationError("Le vendeur a lu que l’annonce partait directement en ligne : mettez-la en ligne.")
    etats.changer_etat(annonce, Annonce.Etat.AVANT_PREMIERE, auteur)
    annonce.avant_premiere_le = maintenant
    annonce.save(update_fields=["avant_premiere_le"])
    _tache(annonce, auteur, A_METTRE_EN_LIGNE,
           timezone.make_aware(datetime.combine(fin_de_l_avant_premiere(annonce), time(9, 0))))
    return annonce


@transaction.atomic
def mettre_en_ligne(annonce, auteur, maintenant=None):
    """La mise en ligne tient ce qui a été dit au vendeur : pas avant la fin de l'avant-première, et pas sans
    avant-première quand des acheteurs inscrits attendent une maison comme celle-ci."""
    maintenant = maintenant or timezone.now()
    pieces._verrouiller(annonce.mandat.maison)
    annonce.refresh_from_db()
    if annonce.etat == Annonce.Etat.EN_LIGNE:
        raise ValidationError("L’annonce est déjà en ligne.")
    if annonce.etat == Annonce.Etat.RETIREE:
        raise ValidationError("Cette annonce est retirée.")
    _verrou(annonce, maintenant)
    if annonce.etat == Annonce.Etat.PREPARATION and suite_avec_avant_premiere(annonce):
        raise ValidationError("Le vendeur a lu que l’annonce était d’abord présentée aux acheteurs inscrits : "
                              "lancez l’avant-première.")
    fin = fin_de_l_avant_premiere(annonce)
    if fin and not annonce.en_ligne_le and timezone.localdate(maintenant) < fin:
        raise ValidationError(f"L’avant-première dure jusqu’au {pieces._jour_long(fin)} : c’est la date donnée au vendeur.")
    etats.changer_etat(annonce, Annonce.Etat.EN_LIGNE, auteur)
    if not annonce.en_ligne_le:
        annonce.en_ligne_le = maintenant
        annonce.save(update_fields=["en_ligne_le"])
    _fermer(annonce, A_METTRE_EN_LIGNE, maintenant)
    if not parutions_a_enlever(annonce.mandat.maison).exists():
        _fermer(annonce, A_ENLEVER, maintenant)  # remise en ligne : il n'y a plus rien à enlever
    return annonce


def _sites(annonce):
    return [parution.site for parution in annonce.parutions.filter(retiree_le__isnull=True).order_by("pk")]


def parutions_a_enlever(maison):
    """Les sites où une annonce de cette maison se lit encore alors qu'elle est suspendue ou retirée."""
    return Parution.objects.filter(
        annonce__mandat__maison=maison, retiree_le__isnull=True,
        annonce__etat__in=(Annonce.Etat.SUSPENDUE, Annonce.Etat.RETIREE)).order_by("pk")


@transaction.atomic
def suspendre(annonce, auteur, motif):
    pieces._verrouiller(annonce.mandat.maison)
    annonce.refresh_from_db()
    if not diffusee(annonce):
        raise ValidationError("Cette annonce n’est pas diffusée.")
    etats.changer_etat(annonce, Annonce.Etat.SUSPENDUE, auteur, motif.replace("\x00", "")[:200])
    if _sites(annonce):
        _tache(annonce, auteur, A_ENLEVER)


@transaction.atomic
def retirer(annonce, auteur, motif):
    """L'annonce s'arrête. Chaque site où elle est parue reste noté tant qu'elle n'en a pas été enlevée."""
    pieces._verrouiller(annonce.mandat.maison)
    annonce.refresh_from_db()
    if annonce.etat == Annonce.Etat.PREPARATION:
        raise ValidationError("Cette annonce n’a pas été diffusée : il n’y a rien à retirer.")
    if annonce.etat == Annonce.Etat.RETIREE:
        raise ValidationError("Cette annonce est déjà retirée.")
    etats.changer_etat(annonce, Annonce.Etat.RETIREE, auteur, motif.replace("\x00", "")[:200])
    for titre in (A_METTRE_EN_LIGNE, A_REVOIR, A_REPORTER):
        _fermer(annonce, titre)
    if _sites(annonce):
        _tache(annonce, auteur, A_ENLEVER)


@transaction.atomic
def rouvrir(annonce, auteur):
    """Retirée par erreur, ou le vendeur revient sur sa décision pendant le mandat : l'annonce se prépare de nouveau.
    Tout est à revalider par lui."""
    pieces._verrouiller(annonce.mandat.maison)
    annonce.refresh_from_db()
    if annonce.etat != Annonce.Etat.RETIREE:
        raise ValidationError("Cette annonce n’est pas retirée.")
    if not mandat_en_cours(annonce):
        raise ValidationError("Le mandat n’est plus en cours : il faut un nouveau mandat pour une nouvelle annonce.")
    if _sites(annonce):
        raise ValidationError("L’annonce est encore sur un site : enlevez-la d’abord, puis notez-le ici.")
    etats.changer_etat(annonce, Annonce.Etat.PREPARATION, auteur)
    annonce.validee_par_le_vendeur_le = annonce.envoyee_au_vendeur_le = None
    annonce.avant_premiere_le = annonce.en_ligne_le = annonce.avec_avant_premiere = None
    annonce.empreinte_validee = annonce.accord_comment = annonce.empreinte_envoyee = ""
    annonce.save()


def quand_le_mandat_cesse(mandat, auteur):
    """Rétractation, fin sans vente, vente : plus de mandat, plus d'annonce. Ce qui a paru est à enlever des sites."""
    annonce = Annonce.objects.filter(mandat=mandat).first()
    if annonce is None or annonce.etat == Annonce.Etat.RETIREE:
        return
    etats.changer_etat(annonce, Annonce.Etat.RETIREE, auteur, f"Mandat : {mandat.get_etat_display().lower()}"[:200])
    for titre in (A_METTRE_EN_LIGNE, A_REVOIR, A_REPORTER):
        _fermer(annonce, titre)
    if _sites(annonce):
        _tache(annonce, auteur, A_ENLEVER)


def _lien_propre(lien):
    lien = lien.replace("\x00", "").strip()
    if not lien:
        return ""
    if not re.fullmatch(r"https://[a-z0-9][a-z0-9.\-]*\.[a-z]{2,}(/[^\s]*)?", lien, re.I) or len(lien) > 200:
        raise ValidationError("Le lien doit commencer par https:// (copiez-le depuis la page de l’annonce).")
    return lien


@transaction.atomic
def noter_une_parution(annonce, auteur, site, lien="", maintenant=None):
    """Mise en ligne à la main : on note où l'annonce est parue, quand, à quel prix, avec son lien."""
    pieces._verrouiller(annonce.mandat.maison)
    annonce.refresh_from_db()
    if annonce.etat != Annonce.Etat.EN_LIGNE:
        raise ValidationError("Notez une parution une fois l’annonce en ligne.")
    if not accord_valable(annonce):
        raise ValidationError("L’annonce a changé depuis l’accord du vendeur : il la revoit avant toute nouvelle parution.")
    _verrou(annonce, maintenant or timezone.now())
    site = " ".join(site.replace("\x00", "").split())[:60]
    lien = _lien_propre(lien)
    if not site:
        raise ValidationError("Sur quel site l’annonce est-elle parue ?")
    cle = lambda nom: re.sub(r"[\W_]+", "", _sans_accent(nom))
    if any(cle(nom) == cle(site) for nom in _sites(annonce)):
        raise ValidationError("Cette parution est déjà notée.")
    return Parution.objects.create(annonce=annonce, site=site, lien=lien, parue_le=timezone.localdate(maintenant),
                                   prix_affiche=annonce.prix_affiche)


def retirer_une_parution(annonce, parution_pk, maintenant=None):
    """L'annonce n'est plus sur ce site. Vaut aussi pour une ancienne annonce de la même maison."""
    maison = annonce.mandat.maison
    trouvee = Parution.objects.filter(pk=parution_pk, annonce__mandat__maison=maison, retiree_le__isnull=True).first()
    if trouvee is None:
        raise ValidationError("Cette parution est déjà retirée.")
    trouvee.retiree_le = timezone.localdate(maintenant)
    trouvee.save(update_fields=["retiree_le"])
    if not parutions_a_enlever(maison).exists():
        maison.taches.filter(faite_le__isnull=True, titre=A_ENLEVER).update(faite_le=maintenant or timezone.now())


def message_en_ligne(annonce, agent=None):
    """Le vendeur apprend où en est son annonce : la date de l'avant-première, puis les liens une fois en ligne.

    Rien n'est proposé tant que ce serait faux : accord tombé, ou aucune parution encore notée.
    """
    if not diffusee(annonce) or not accord_valable(annonce):
        return ""
    maison = annonce.mandat.maison
    if annonce.etat == Annonce.Etat.AVANT_PREMIERE:
        fin = pieces._jour_long(fin_de_l_avant_premiere(annonce))
        corps = (f"Votre annonce est prête. D’ici le {fin}, je la présente d’abord aux acheteurs déjà inscrits chez nous "
                 "dont la recherche correspond : elle n’est encore visible sur aucun site. Elle sera mise en ligne le "
                 f"{fin}, et je vous envoie les liens ce jour-là.")
    else:
        parutions = list(annonce.parutions.filter(retiree_le__isnull=True).order_by("pk"))
        if not parutions:
            return ""
        liens = [f"• {p.site}" + (f" : {p.lien}" if p.lien else " (lien à venir)")
                 for p in parutions]
        corps = "Votre annonce est en ligne.\n" + "\n".join(liens)
        corps += ("\n\nRegardez-la : si un mot ou une photo vous gêne, répondez à ce message et je corrige. "
                  "Chaque demande de visite passe par moi, et vous recevrez un compte rendu chaque semaine.")
    return "\n\n".join([pieces._salut(maison), corps, pieces._signature(agent)])


def resume(maison):
    """Une ligne pour la fiche de la maison."""
    annonce = annonce_de(maison, creer=False)
    if annonce is None:
        return "À préparer"
    if annonce.etat == Annonce.Etat.PREPARATION:
        reste = [p["nom"].lower() for p in points(annonce) if not p["fait"]]
        return "Prête à partir" if not reste else "En préparation · reste : " + pieces._liste(reste)
    if annonce.etat == Annonce.Etat.EN_LIGNE:
        nombre = annonce.parutions.filter(retiree_le__isnull=True).count()
        return "En ligne" + (f" · {nombre} parution{'s' if nombre > 1 else ''}" if nombre else " · parutions à noter")
    return annonce.get_etat_display()
