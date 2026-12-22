"""Le constat de la maison, à la prise de mandat : ce que l'agent a vu, daté, zone par zone.

Une liste de prises de vue guide l'agent dans la maison ; chaque photo ou vidéo est gardée avec son empreinte et sa
date de dépôt (et la date de l'appareil quand il en donne une). La liste de ce qui reste ou part évite la dispute du
jour de l'acte. Une fois scellé, le constat ne change plus. Ce n'est pas un état des lieux contradictoire : le vendeur
ne le signe pas ; sa valeur en cas de désaccord est une question pour le juriste.
"""

import hashlib
import io
from datetime import datetime
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageFilter, ImageOps, ImageStat

from . import annonces, pieces
from .models import Constat, Journal, ObjetConstat, VueConstat

VUES_MAXIMUM = 150
VIDEOS_MAXIMUM = 8
VIDEO_TAILLE = 80 * 1024 * 1024
OBJETS_MAXIMUM = 60
PETITE = 1200  # pixels du grand côté : en dessous, on ne lit plus un détail
SOMBRE = 45  # luminosité moyenne sur 255
FLOUE = 4.0  # netteté des contours sur une vignette : en dessous, la photo a sans doute bougé
ALERTES = {"sombre": "sombre", "petite": "trop petite", "floue": "peut-être floue"}

# clé, nom, ce qu'il faut prendre, et la question qui dit si la maison a cette zone (None : toujours)
ZONES = (
    ("facade", "Façades et accès", "Les quatre façades, le portail, l’allée, la toiture vue du sol.", None),
    ("entree", "Entrée et circulations", "L’entrée, les couloirs, l’escalier.", None),
    ("sejour", "Séjour et salle à manger", "Deux angles opposés par pièce, puis les sols et les fenêtres.", None),
    ("cuisine", "Cuisine", "Vue d’ensemble, puis chaque appareil qui reste, ouvert et fermé.", None),
    ("chambres", "Chambres et bureau", "Deux angles par chambre, les placards ouverts.", None),
    ("eau", "Salles d’eau et WC", "Chaque pièce d’eau, les joints, le bas des murs.", None),
    ("annexes", "Garage, cave, combles, dépendances", "Chaque local, même encombré.", "annexes"),
    ("jardin", "Jardin, terrasses et clôtures", "Le terrain depuis ses quatre coins, les terrasses, les clôtures.", "jardin"),
    ("piscine", "Piscine et local technique", "Le bassin, la sécurité (barrière, alarme ou volet), le local technique.",
     "piscine"),
    ("technique", "Chauffage, tableau électrique, compteurs",
     "La chaudière ou la pompe à chaleur, le tableau, chaque compteur avec son relevé lisible.", None),
    ("defauts", "Défauts visibles", "Fissures, traces d’humidité, vitres fêlées, sols abîmés : de près, puis de loin.",
     None),
)
NOMS = {cle: nom for cle, nom, _, _ in ZONES}
FACULTATIVES = {cle for cle, _, _, question in ZONES if question} | {"defauts"}


def courant(maison):
    """Le constat en cours de la maison, ou le dernier scellé."""
    return maison.constats.first()


def _ouvert(constat):
    if constat.scelle_le:
        raise ValidationError("Ce constat est scellé : il ne change plus. Ouvrez-en un nouveau si la maison a changé.")


@transaction.atomic
def commencer(maison, auteur):
    pieces._verrouiller(maison)
    dernier = courant(maison)
    if dernier and not dernier.scelle_le:
        return dernier
    constat = Constat.objects.create(maison=maison, commence_par=auteur)
    if maison.piscine is False:
        constat.sans_objet = "piscine"
        constat.save(update_fields=["sans_objet"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="constat de la maison commencé", objet=f"Maison {maison.pk}")
    return constat


def absentes(constat):
    return {cle for cle in constat.sans_objet.split(",") if cle in FACULTATIVES}


def _date_de_l_appareil(image):
    """La date que l'appareil a écrite dans la photo, si elle se lit et qu'elle n'est pas dans le futur."""
    try:
        brut = image.getexif().get_ifd(0x8769).get(0x9003) or image.getexif().get(0x0132)
        quand = timezone.make_aware(datetime.strptime(str(brut)[:19], "%Y:%m:%d %H:%M:%S"))
    except Exception:
        return None
    return quand if quand <= timezone.now() else None


def _juger(image):
    """Ce qui fait douter d'une photo, sans jamais la refuser : l'agent décide de la refaire."""
    alertes = []
    if max(image.size) < PETITE:
        alertes.append("petite")
    vignette = image.convert("L")
    vignette.thumbnail((320, 320))
    if ImageStat.Stat(vignette).mean[0] < SOMBRE:
        alertes.append("sombre")
    elif ImageStat.Stat(vignette.filter(ImageFilter.FIND_EDGES)).mean[0] < FLOUE:
        alertes.append("floue")
    return ",".join(alertes)


def _photo(fichier):
    """La photo allégée, sans son lieu de prise de vue, avec ce qu'on a lu d'elle avant de l'alléger."""
    try:
        fichier.seek(0)
        image = Image.open(fichier)
        if image.width * image.height > annonces.PHOTO_PIXELS:
            raise ValueError("trop grande")
        prise_le = _date_de_l_appareil(image)
        image = ImageOps.exif_transpose(image)
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGBA")
            fond = Image.new("RGB", image.size, "white")
            fond.paste(image, mask=image.getchannel("A"))
            image = fond
        image = image.convert("RGB")
        alertes = _juger(image)
        image.thumbnail((annonces.PHOTO_COTE, annonces.PHOTO_COTE))
        propre = Image.new("RGB", image.size)
        propre.paste(image)
        tampon = io.BytesIO()
        propre.save(tampon, "JPEG", quality=86)
    except Exception:
        raise ValidationError("Une photo ne s’ouvre pas, ou elle est trop grande : reprenez-la.")
    return ContentFile(tampon.getvalue()), prise_le, alertes


def _genre(fichier):
    """photo ou vidéo, d'après les premiers octets, et l'empreinte du fichier déposé."""
    fichier.seek(0)
    debut = fichier.read(12)
    fichier.seek(0)
    if debut[4:8] == b"ftyp":  # MP4 ou MOV : ce que filme un téléphone
        if fichier.size > VIDEO_TAILLE:
            raise ValidationError("Cette vidéo dépasse 80 Mo : filmez une pièce à la fois, une minute au plus.")
        empreinte = hashlib.sha256()
        for morceau in fichier.chunks():
            empreinte.update(morceau)
        fichier.seek(0)
        return "video", empreinte.hexdigest()
    genre, empreinte = pieces._verifier(fichier)
    if genre == "pdf":
        raise ValidationError("Une photo ou une vidéo est attendue, pas un PDF.")
    return "photo", empreinte


@transaction.atomic
def ajouter(constat, auteur, zone, fichiers, maintenant=None):
    """Des photos ou des vidéos d'une zone. Tout est vérifié avant que rien ne soit rangé ; un doublon est ignoré."""
    _ouvert(constat)
    if zone not in NOMS:
        raise ValidationError("Choisissez la zone de la maison.")
    fichiers = [f for f in fichiers if f]
    if not fichiers:
        raise ValidationError("Choisissez au moins une photo ou une vidéo.")
    if len(fichiers) > 20:
        raise ValidationError("Pas plus de 20 fichiers à la fois : envoyez-les en deux fois.")
    pieces._verrouiller(constat.maison)
    connues = set(constat.vues.values_list("empreinte", flat=True))
    if len(connues) + len(fichiers) > VUES_MAXIMUM:
        raise ValidationError(f"Pas plus de {VUES_MAXIMUM} vues dans un constat.")
    prets = []
    videos = constat.vues.filter(genre="video").count()
    for fichier in fichiers:
        genre, empreinte = _genre(fichier)
        if empreinte in connues:
            continue
        connues.add(empreinte)
        if genre == "video":
            videos += 1
            if videos > VIDEOS_MAXIMUM:
                raise ValidationError(f"Pas plus de {VIDEOS_MAXIMUM} vidéos : gardez-les pour les pièces principales.")
            prets.append((fichier, genre, empreinte, fichier, None, "", "mp4"))
        else:
            propre, prise_le, alertes = _photo(fichier)
            prets.append((fichier, genre, empreinte, propre, prise_le, alertes, "jpg"))
    maintenant = maintenant or timezone.now()
    ajoutees, chemins = [], []
    try:
        for fichier, genre, empreinte, contenu, prise_le, alertes, extension in prets:
            chemin = default_storage.save(f"constats/{constat.maison_id}/{constat.pk}-{uuid4().hex[:12]}.{extension}", contenu)
            chemins.append(chemin)
            ajoutees.append(VueConstat.objects.create(
                constat=constat, zone=zone, genre=genre, fichier=chemin, empreinte=empreinte, prise_le=prise_le,
                alertes=alertes, deposee_le=maintenant,
                nom=(getattr(fichier, "name", "") or "").replace("\x00", "")[-120:]))
    except Exception:
        for chemin in chemins:
            default_storage.delete(chemin)
        raise
    if zone in absentes(constat) and ajoutees:  # une vue dans une zone dite absente : elle existe donc
        marquer(constat, zone, absente=False)
    return ajoutees


@transaction.atomic
def retirer(constat, auteur, vue_pk):
    _ouvert(constat)
    vue = constat.vues.filter(pk=vue_pk).first()
    if vue is None:
        raise ValidationError("Cette vue n’est plus dans le constat.")
    chemin = vue.fichier
    vue.delete()
    transaction.on_commit(lambda: default_storage.delete(chemin))


def marquer(constat, zone, absente=True):
    """« La maison n'a pas cette zone » : elle ne manque plus au constat."""
    _ouvert(constat)
    if zone not in FACULTATIVES:
        raise ValidationError("Cette zone existe dans toute maison : prenez-la en photo.")
    if absente and constat.vues.filter(zone=zone).exists():
        raise ValidationError("Cette zone a déjà des vues : retirez-les d’abord.")
    cles = absentes(constat)
    cles.add(zone) if absente else cles.discard(zone)
    constat.sans_objet = ",".join(cle for cle in NOMS if cle in cles)
    constat.save(update_fields=["sans_objet"])


def noter(constat, compteurs, remarques):
    _ouvert(constat)
    constat.compteurs = " ".join((compteurs or "").split())[:200]
    constat.remarques = (remarques or "").strip()[:2000]
    constat.save(update_fields=["compteurs", "remarques"])


def ajouter_un_objet(constat, nom, sort):
    _ouvert(constat)
    nom = " ".join((nom or "").split())[:80]
    if not nom:
        raise ValidationError("Écrivez ce dont il s’agit : la cuisinière, les rideaux du séjour…")
    if sort not in ObjetConstat.Sort.values:
        raise ValidationError("Dites s’il reste, s’il part, ou si c’est à décider.")
    if constat.objets.count() >= OBJETS_MAXIMUM:
        raise ValidationError(f"Pas plus de {OBJETS_MAXIMUM} lignes : regroupez par pièce.")
    return ObjetConstat.objects.create(constat=constat, nom=nom, sort=sort)


def changer_un_objet(constat, objet_pk, sort=None, retirer=False):
    _ouvert(constat)
    objet = constat.objets.filter(pk=objet_pk).first()
    if objet is None:
        raise ValidationError("Cette ligne n’est plus dans le constat.")
    if retirer:
        objet.delete()
        return
    if sort not in ObjetConstat.Sort.values:
        raise ValidationError("Dites s’il reste, s’il part, ou si c’est à décider.")
    objet.sort = sort
    objet.save(update_fields=["sort"])


def zones(constat):
    """La liste de prises de vue, zone par zone : ses vues, et si elle manque encore."""
    vues, hors = {}, absentes(constat)
    for vue in constat.vues.all():
        vues.setdefault(vue.zone, []).append(vue)
    lignes = []
    for cle, nom, quoi, _ in ZONES:
        siennes = vues.get(cle, [])
        for vue in siennes:
            vue.doutes = [ALERTES[a] for a in vue.alertes.split(",") if a in ALERTES]
        lignes.append({"cle": cle, "nom": nom, "quoi": quoi, "vues": siennes, "absente": cle in hors,
                       "facultative": cle in FACULTATIVES, "manque": not siennes and cle not in hors,
                       "a_refaire": sum(1 for vue in siennes if vue.alertes)})
    return lignes


def manques(constat):
    """Ce qui empêche de sceller : une zone sans vue, un objet « à décider »."""
    lignes = [f"{z['nom']} : aucune vue" for z in zones(constat) if z["manque"]]
    indecis = constat.objets.filter(sort="a_voir").count()
    if indecis:
        lignes.append(f"{indecis} ligne{'s' if indecis > 1 else ''} « à décider » dans ce qui reste ou part")
    return lignes


def _empreinte(constat):
    """Une seule empreinte pour tout le constat : changer une vue, une ligne ou un mot la changerait."""
    total = hashlib.sha256()
    for morceau in ([f"maison {constat.maison_id}", constat.compteurs, constat.remarques, constat.sans_objet]
                    + [f"{v.zone}|{v.empreinte}" for v in constat.vues.order_by("empreinte")]
                    + [f"{o.nom}|{o.sort}" for o in constat.objets.order_by("pk")]):
        total.update(morceau.encode() + b"\x00")
    return total.hexdigest()


@transaction.atomic
def sceller(constat, auteur, maintenant=None):
    _ouvert(constat)
    pieces._verrouiller(constat.maison)
    reste = manques(constat)
    if reste:
        raise ValidationError("Il manque encore : " + " ; ".join(reste) + ".")
    constat.scelle_le, constat.scelle_par = maintenant or timezone.now(), auteur
    constat.empreinte = _empreinte(constat)
    constat.save(update_fields=["scelle_le", "scelle_par", "empreinte"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="constat de la maison scellé",
                           objet=f"Maison {constat.maison_id}", detail=constat.empreinte[:16])
    return constat


def intact(constat):
    """Vrai si le constat scellé est tel qu'au jour du scellé."""
    return bool(constat.scelle_le) and constat.empreinte == _empreinte(constat)


def ouvrir(constat, vue_pk):
    vue = constat.vues.filter(pk=vue_pk).first()
    if vue is None or not default_storage.exists(vue.fichier):
        raise FileNotFoundError
    return default_storage.open(vue.fichier), vue


@transaction.atomic
def vers_l_annonce(constat, auteur, vue_pk):
    """Une photo du constat, reprise dans l'annonce : on ne la reprend pas deux fois dans la maison."""
    vue = constat.vues.filter(pk=vue_pk, genre="photo").first()
    if vue is None:
        raise ValidationError("Cette photo n’est plus dans le constat.")
    with default_storage.open(vue.fichier) as contenu:
        fichier = ContentFile(contenu.read(), name=vue.nom or "constat.jpg")
    if not annonces.ajouter_des_photos(constat.maison, auteur, [fichier]):
        raise ValidationError("Cette photo est déjà dans l’annonce.")


def resume(maison):
    constat = courant(maison)
    if constat is None:
        return "À faire le jour du mandat : photos datées, zone par zone"
    nombre = constat.vues.count()
    if constat.scelle_le:
        jour = timezone.localdate(constat.scelle_le)
        return f"Scellé le {jour.day:02d}/{jour.month:02d}/{jour.year} · {nombre} vue{'s' if nombre > 1 else ''}"
    reste = len([z for z in zones(constat) if z["manque"]])
    return f"En cours · {nombre} vue{'s' if nombre > 1 else ''}" + (f" · {reste} zone{'s' if reste > 1 else ''} à faire" if reste else " · prêt à sceller")
