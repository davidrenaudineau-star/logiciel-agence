"""Le constat de la maison, à la prise de mandat : ce que l'agent a vu, daté, zone par zone.

Une liste de prises de vue guide l'agent dans la maison ; chaque photo ou vidéo est gardée avec son empreinte et sa
date de dépôt (et la date de l'appareil quand il en donne une). La liste de ce qui reste ou part évite la dispute du
jour de l'acte. Une fois scellé, le constat ne change plus ; si la maison change, un constat suivant ne reprend que
ce qui a changé. Ce n'est pas un état des lieux contradictoire : le vendeur ne le signe pas ; sa valeur en cas de
désaccord est une question pour le juriste, et l'écran n'en dit rien.
"""

import hashlib
import io
import json
import struct
import tempfile
from datetime import datetime, timezone as fuseaux
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files import File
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
PIXELS = 50_000_000  # au-delà, ce n'est pas une photo de téléphone
PETITE = 1200  # pixels du grand côté : en dessous, on ne lit plus un détail
SOMBRE = 45  # luminosité moyenne sur 255
FLOUE = 4.0  # netteté des contours sur une vignette : en dessous, la photo a sans doute bougé
ALERTES = {"sombre": "sombre", "petite": "trop petite", "floue": "peut-être floue"}
VIDEOS = {b"isom": "mp4", b"iso2": "mp4", b"iso4": "mp4", b"iso5": "mp4", b"iso6": "mp4", b"mp41": "mp4",
          b"mp42": "mp4", b"avc1": "mp4", b"M4V ": "mp4", b"3gp4": "mp4", b"3gp5": "mp4", b"qt  ": "mov"}
TYPES = {"mp4": "video/mp4", "mov": "video/quicktime", "jpg": "image/jpeg"}

# clé, nom, ce qu'il faut prendre, facultative (toute maison ne l'a pas), publiable (une photo peut aller à l'annonce)
ZONES = (
    ("facade", "Façades et toiture", "Les quatre façades, la toiture vue du sol, l’allée.", False, True),
    ("menuiseries", "Fenêtres, volets, portail", "Une fenêtre et un volet par façade, la porte d’entrée, le portail "
     "et son moteur.", False, False),
    ("entree", "Entrée et circulations", "L’entrée, les couloirs, l’escalier.", False, True),
    ("sejour", "Séjour et salle à manger", "Deux angles opposés par pièce, puis les sols et les fenêtres.", False, True),
    ("cuisine", "Cuisine", "Vue d’ensemble, puis chaque appareil qui reste, ouvert et fermé.", False, True),
    ("chambres", "Chambres et bureau", "Deux angles par chambre, les placards ouverts.", False, True),
    ("eau", "Salles d’eau et WC", "Chaque pièce d’eau, les joints, le bas des murs.", False, True),
    ("annexes", "Garage, cave, combles, dépendances", "Chaque local, même encombré. En combles : le dessous de la "
     "toiture.", True, False),
    ("jardin", "Jardin, terrasses et clôtures", "Le terrain depuis ses quatre coins, les terrasses, les clôtures.",
     True, True),
    ("piscine", "Piscine", "Le bassin, les margelles, le liner, la sécurité (barrière, alarme ou volet), le local et "
     "la pompe à chaleur.", True, True),
    ("technique", "Chauffage, tableau électrique, eau chaude", "La chaudière ou la pompe à chaleur avec sa plaque, le "
     "tableau électrique, le chauffe-eau.", False, False),
    ("assainissement", "Assainissement, forage, arrosage", "La fosse et ses regards, le puits ou le forage, le "
     "programmateur d’arrosage.", True, False),
    ("confort", "Climatisation, solaire, alarme", "Chaque unité de climatisation, les panneaux, l’onduleur, la "
     "centrale d’alarme.", True, False),
    ("defauts", "Défauts visibles", "Fissures, traces d’humidité, vitres fêlées, sols abîmés : de près, puis de loin. "
     "Dites où se trouve chacun.", True, False),
)
NOMS = {zone[0]: zone[1] for zone in ZONES}
FACULTATIVES = {zone[0] for zone in ZONES if zone[3]}
LOCALISEES = {"defauts", "chambres"}  # chaque vue peut dire où elle a été prise ; pour un défaut, elle le doit

# Ce qu'un vendeur laisse ou emporte le plus souvent : proposé d'un toucher, pour ne rien taper sur place.
PROPOSES = ("Four", "Plaque de cuisson", "Hotte", "Lave-vaisselle", "Réfrigérateur", "Poêle ou insert", "Luminaires",
            "Rideaux et tringles", "Meubles et miroirs de salle de bains", "Dressings et placards aménagés",
            "Climatiseurs", "Alarme", "Moteur du portail et télécommandes", "Abri de jardin",
            "Robot et bâche de la piscine", "Bois ou fioul restant")


def courant(maison):
    """Le constat en cours de la maison, ou le dernier scellé."""
    return maison.constats.first()


def anciens(maison):
    """Les constats d'avant celui qu'on regarde d'abord : scellés, gardés tels quels, toujours consultables."""
    return list(maison.constats.all()[1:])


def _prendre(constat):
    """Le constat relu sous verrou : deux gestes en même temps passent l'un après l'autre, et rien ne touche à un
    constat qu'un autre vient de sceller."""
    frais = Constat.objects.select_for_update().get(pk=constat.pk)
    if frais.scelle_le:
        raise ValidationError("Ce constat est scellé : il ne change plus. Ouvrez-en un nouveau si la maison a changé.")
    return frais


@transaction.atomic
def commencer(maison, auteur):
    """Le premier constat, ou le suivant : il part de ce que le précédent disait de la maison."""
    pieces._verrouiller(maison)
    dernier = courant(maison)
    if dernier and not dernier.scelle_le:
        return dernier
    constat = Constat.objects.create(maison=maison, commence_par=auteur, suite_de=dernier,
                                     sans_objet=dernier.sans_objet if dernier else
                                     ("piscine" if maison.piscine is False else ""),
                                     cles=dernier.cles if dernier else "")
    if dernier:
        ObjetConstat.objects.bulk_create([ObjetConstat(constat=constat, nom=o.nom, sort=o.sort)
                                          for o in dernier.objets.all()])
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
        if image.width * image.height > PIXELS:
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


def _boites(fichier, debut, fin):
    """Les boîtes d'un fichier MP4 ou MOV entre deux positions : (type, début, début du contenu, fin)."""
    position = debut
    while position + 8 <= fin:
        fichier.seek(position)
        taille, genre = struct.unpack(">I4s", fichier.read(8))
        contenu = position + 8
        if taille == 1:
            taille = struct.unpack(">Q", fichier.read(8))[0]
            contenu += 8
        elif taille == 0:
            taille = fin - position
        if taille < contenu - position or position + taille > fin:
            raise ValueError("boîte incohérente")
        yield genre, position, contenu, position + taille
        position += taille


def _video(fichier):
    """Une vraie vidéo de téléphone, recopiée sans le lieu de prise de vue que l'appareil y écrit.

    Les boîtes qui portent le lieu (« udta » et « meta », dans le film et dans chaque piste) sont rebaptisées
    « free » : le lecteur les saute, et rien ne se décale dans le fichier."""
    if fichier.size > VIDEO_TAILLE:
        raise ValidationError("Cette vidéo dépasse 80 Mo : filmez une pièce à la fois, une minute au plus.")
    fichier.seek(0)
    marque = fichier.read(12)[8:12]
    if marque in (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"avif"):
        raise ValidationError("Cette photo est au format HEIC, que le constat ne lit pas : dans les réglages de "
                              "l’appareil photo, choisissez « le plus compatible », puis reprenez-la.")
    if marque not in VIDEOS:
        raise ValidationError("Cette vidéo n’est pas lue : filmez-la avec l’appareil photo du téléphone (MP4 ou MOV).")
    copie = tempfile.TemporaryFile()
    fichier.seek(0)
    for morceau in fichier.chunks():
        copie.write(morceau)
    try:
        film = [b for b in _boites(copie, 0, fichier.size) if b[0] == b"moov"]
        if not film:
            raise ValueError("pas de film")
        a_taire = []
        for genre, position, contenu, fin in _boites(copie, film[0][2], film[0][3]):
            if genre in (b"udta", b"meta"):
                a_taire.append(position)
            elif genre == b"trak":
                a_taire += [p for g, p, _, _ in _boites(copie, contenu, fin) if g in (b"udta", b"meta")]
        for position in a_taire:
            copie.seek(position + 4)
            copie.write(b"free")
    except (ValueError, struct.error):
        copie.close()
        raise ValidationError("Cette vidéo est abîmée ou incomplète : filmez-la de nouveau.")
    copie.seek(0)
    return File(copie), VIDEOS[marque]


def _somme(contenu):
    empreinte = hashlib.sha256()
    contenu.seek(0)
    for morceau in iter(lambda: contenu.read(1024 * 1024), b""):
        empreinte.update(morceau)
    contenu.seek(0)
    return empreinte.hexdigest()


def _genre(fichier):
    """photo ou vidéo, d'après les premiers octets, et l'empreinte du fichier déposé."""
    fichier.seek(0)
    debut = fichier.read(12)
    fichier.seek(0)
    if debut[4:8] == b"ftyp":  # MP4 ou MOV : ce que filme un téléphone
        return "video", _somme(fichier)
    if fichier.size > pieces.TAILLE_MAXIMUM:
        raise ValidationError("Cette photo dépasse 15 Mo : reprenez-la en qualité normale.")
    try:
        genre, empreinte = pieces._verifier(fichier)
    except ValidationError:
        raise ValidationError("Seules une photo (JPEG, PNG) ou une vidéo du téléphone (MP4, MOV) sont acceptées.")
    if genre == "pdf":
        raise ValidationError("Une photo ou une vidéo est attendue, pas un PDF.")
    return "photo", empreinte


@transaction.atomic
def ajouter(constat, auteur, zone, fichiers, maintenant=None):
    """Des photos ou des vidéos d'une zone. Tout est vérifié avant que rien ne soit rangé ; un doublon est ignoré."""
    constat = _prendre(constat)
    if zone not in NOMS:
        raise ValidationError("Choisissez la zone de la maison.")
    fichiers = [f for f in fichiers if f]
    if not fichiers:
        raise ValidationError("Choisissez au moins une photo ou une vidéo.")
    if len(fichiers) > 20:
        raise ValidationError("Pas plus de 20 fichiers à la fois : envoyez-les en deux fois.")
    connues = set(constat.vues.values_list("empreinte", flat=True))
    if len(connues) + len(fichiers) > VUES_MAXIMUM:
        raise ValidationError(f"Pas plus de {VUES_MAXIMUM} vues dans un constat.")
    prets, ouverts = [], []
    videos = constat.vues.filter(genre="video").count()
    maintenant = maintenant or timezone.now()
    ajoutees, chemins = [], []
    try:
        for fichier in fichiers:
            genre, empreinte = _genre(fichier)
            if empreinte in connues:
                continue
            connues.add(empreinte)
            if genre == "video":
                videos += 1
                if videos > VIDEOS_MAXIMUM:
                    raise ValidationError(f"Pas plus de {VIDEOS_MAXIMUM} vidéos : gardez-les pour les pièces principales.")
                propre, extension = _video(fichier)
                ouverts.append(propre)
                prets.append((fichier, genre, empreinte, propre, None, "", extension))
            else:
                propre, prise_le, alertes = _photo(fichier)
                prets.append((fichier, genre, empreinte, propre, prise_le, alertes, "jpg"))
        for fichier, genre, empreinte, contenu, prise_le, alertes, extension in prets:
            rangee = _somme(contenu)
            chemin = default_storage.save(f"constats/{constat.maison_id}/{constat.pk}-{uuid4().hex[:12]}.{extension}", contenu)
            chemins.append(chemin)
            ajoutees.append(VueConstat.objects.create(
                constat=constat, zone=zone, genre=genre, fichier=chemin, empreinte=empreinte, rangee=rangee,
                prise_le=prise_le, alertes=alertes, deposee_le=maintenant,
                nom=(getattr(fichier, "name", "") or "").replace("\x00", "")[-120:]))
    except Exception:
        for chemin in chemins:
            default_storage.delete(chemin)
        raise
    finally:
        for ouvert in ouverts:
            ouvert.close()
    if ajoutees:
        _zone_vue(constat, zone)  # une vue dans une zone dite absente ou pas vue : elle l'a donc été
        Journal.objects.create(auteur=auteur, par_ia=False, action="vues ajoutées au constat",
                               objet=f"Maison {constat.maison_id}", detail=f"{NOMS[zone]} : {len(ajoutees)}")
    return ajoutees


def _zone_vue(constat, zone):
    cles = absentes(constat) - {zone}
    constat.sans_objet = ",".join(cle for cle in NOMS if cle in cles)
    constat.pas_vues = {cle: motif for cle, motif in constat.pas_vues.items() if cle != zone}
    constat.save(update_fields=["sans_objet", "pas_vues"])


@transaction.atomic
def retirer(constat, auteur, vue_pk):
    constat = _prendre(constat)
    vue = constat.vues.filter(pk=vue_pk).first()
    if vue is None:
        raise ValidationError("Cette vue n’est plus dans le constat.")
    chemin, zone = vue.fichier, vue.zone
    vue.delete()
    Journal.objects.create(auteur=auteur, par_ia=False, action="vue retirée du constat",
                           objet=f"Maison {constat.maison_id}", detail=NOMS.get(zone, zone))
    transaction.on_commit(lambda: default_storage.delete(chemin))


@transaction.atomic
def marquer(constat, zone, absente=True):
    """« La maison n'a pas cette zone » : elle ne manque plus au constat. absente=False la remet à faire."""
    constat = _prendre(constat)
    if zone not in NOMS:
        raise ValidationError("Choisissez la zone de la maison.")
    if not absente:
        return _zone_vue(constat, zone)
    if zone not in FACULTATIVES:
        raise ValidationError("Cette zone existe dans toute maison : prenez-la en photo, ou dites pourquoi vous "
                              "n’avez pas pu la voir.")
    if constat.vues.filter(zone=zone).exists():
        raise ValidationError("Cette zone a déjà des vues : retirez-les d’abord.")
    _zone_vue(constat, zone)
    cles = absentes(constat) | {zone}
    constat.sans_objet = ",".join(cle for cle in NOMS if cle in cles)
    constat.save(update_fields=["sans_objet"])


@transaction.atomic
def passer(constat, zone, motif):
    """« Pas vue ce jour » : la zone existe, mais l'agent n'a pas pu y entrer. Il dit pourquoi, et c'est écrit."""
    constat = _prendre(constat)
    if zone not in NOMS:
        raise ValidationError("Choisissez la zone de la maison.")
    motif = " ".join((motif or "").split())[:80]
    if not motif:
        raise ValidationError("Dites en quelques mots pourquoi : cave fermée à clé, combles sans trappe…")
    if constat.vues.filter(zone=zone).exists():
        raise ValidationError("Cette zone a déjà des vues : retirez-les d’abord.")
    _zone_vue(constat, zone)
    constat.pas_vues = {**constat.pas_vues, zone: motif}
    constat.save(update_fields=["pas_vues"])


@transaction.atomic
def legender(constat, vue_pk, legende):
    """Où la vue a été prise : pignon nord, chambre 2. Six mois plus tard, c'est ce qui la rend lisible."""
    constat = _prendre(constat)
    vue = constat.vues.filter(pk=vue_pk).first()
    if vue is None:
        raise ValidationError("Cette vue n’est plus dans le constat.")
    vue.legende = " ".join((legende or "").split())[:60]
    if not vue.legende and vue.zone == "defauts":
        raise ValidationError("Dites où se trouve ce défaut : pignon nord, chambre 2, plafond de la cuisine…")
    vue.save(update_fields=["legende"])
    return vue


@transaction.atomic
def noter(constat, compteurs, remarques, cles=""):
    constat = _prendre(constat)
    constat.compteurs = " ".join((compteurs or "").split())[:200]
    constat.cles = " ".join((cles or "").split())[:120]
    constat.remarques = (remarques or "").strip()[:2000]
    constat.save(update_fields=["compteurs", "cles", "remarques"])


@transaction.atomic
def ajouter_un_objet(constat, nom, sort):
    """Une ligne de ce qui reste ou part. La même ligne redite change seulement de sort."""
    constat = _prendre(constat)
    nom = " ".join((nom or "").split())[:80]
    if not nom:
        raise ValidationError("Écrivez ce dont il s’agit : la cuisinière, les rideaux du séjour…")
    if sort not in ObjetConstat.Sort.values:
        raise ValidationError("Dites s’il reste, s’il part, ou si c’est à décider plus tard.")
    deja = next((o for o in constat.objets.all() if o.nom.casefold() == nom.casefold()), None)
    if deja:
        deja.sort = sort
        deja.save(update_fields=["sort"])
        return deja
    if constat.objets.count() >= OBJETS_MAXIMUM:
        raise ValidationError(f"Pas plus de {OBJETS_MAXIMUM} lignes : regroupez par pièce.")
    return ObjetConstat.objects.create(constat=constat, nom=nom, sort=sort)


@transaction.atomic
def changer_un_objet(constat, objet_pk, sort=None, retirer=False):
    constat = _prendre(constat)
    objet = constat.objets.filter(pk=objet_pk).first()
    if objet is None:
        raise ValidationError("Cette ligne n’est plus dans le constat.")
    if retirer:
        objet.delete()
        return
    if sort not in ObjetConstat.Sort.values:
        raise ValidationError("Dites s’il reste, s’il part, ou si c’est à décider plus tard.")
    objet.sort = sort
    objet.save(update_fields=["sort"])


def propositions(constat):
    """Les lignes courantes qui ne sont pas encore dans la liste."""
    deja = {o.nom.casefold() for o in constat.objets.all()}
    return [nom for nom in PROPOSES if nom.casefold() not in deja]


def zones(constat):
    """La liste de prises de vue, zone par zone : ses vues, et si elle manque encore."""
    vues, hors = {}, absentes(constat)
    for vue in constat.vues.all():
        vues.setdefault(vue.zone, []).append(vue)
    lignes = []
    for cle, nom, quoi, facultative, publiable in ZONES:
        siennes = vues.get(cle, [])
        for vue in siennes:
            vue.doutes = [ALERTES[a] for a in vue.alertes.split(",") if a in ALERTES]
            vue.sans_lieu = cle == "defauts" and not vue.legende
        motif = constat.pas_vues.get(cle, "")
        reglee = bool(siennes) or cle in hors or bool(motif)
        lignes.append({"cle": cle, "nom": nom, "quoi": quoi, "vues": siennes, "absente": cle in hors and not siennes,
                       "pas_vue": "" if siennes else motif, "facultative": facultative, "publiable": publiable,
                       "localisee": cle in LOCALISEES,
                       "inchangee": constat.suite_de if constat.suite_de_id and not reglee else None,
                       "manque": not reglee and not constat.suite_de_id,
                       "a_refaire": sum(1 for vue in siennes if vue.alertes)})
    return lignes


def manques(constat):
    """Ce qui empêche de sceller, avec l'endroit de l'écran où le régler : (texte, ancre)."""
    lignes = [(z["nom"], f"zone-{z['cle']}") for z in zones(constat) if z["manque"]]
    if constat.suite_de_id and not constat.vues.exists():
        lignes.append(("Au moins une vue de ce qui a changé dans la maison", "zone-" + ZONES[0][0]))
    sans_lieu = constat.vues.filter(zone="defauts", legende="").count()
    if sans_lieu:
        lignes.append((f"Dire où se trouve {'chaque défaut' if sans_lieu > 1 else 'le défaut'} photographié", "zone-defauts"))
    return lignes


def _instant(quand):
    return quand.astimezone(fuseaux.utc).isoformat() if quand else ""


def _empreinte(constat):
    """Une seule empreinte pour tout le constat : changer une vue, une date, une ligne ou un mot la changerait."""
    total = hashlib.sha256()
    morceaux = [f"maison {constat.maison_id}", f"constat {constat.pk}", f"suite de {constat.suite_de_id or ''}",
                _instant(constat.commence_le), _instant(constat.scelle_le), f"par {constat.scelle_par_id or ''}",
                constat.compteurs, constat.cles, constat.remarques, constat.sans_objet,
                json.dumps(constat.pas_vues, sort_keys=True, ensure_ascii=False)]
    morceaux += ["|".join((str(v.pk), v.zone, v.genre, v.empreinte, v.rangee, v.fichier, _instant(v.deposee_le),
                           _instant(v.prise_le), v.legende)) for v in constat.vues.order_by("pk")]
    morceaux += [f"{o.nom}|{o.sort}" for o in constat.objets.order_by("pk")]
    for morceau in morceaux:
        total.update(morceau.encode() + b"\x00")
    return total.hexdigest()


@transaction.atomic
def sceller(constat, auteur, maintenant=None):
    constat = _prendre(constat)
    reste = manques(constat)
    if reste:
        raise ValidationError("Il manque encore : " + " ; ".join(texte for texte, _ in reste) + ".")
    constat.scelle_le, constat.scelle_par = maintenant or timezone.now(), auteur
    constat.save(update_fields=["scelle_le", "scelle_par"])
    constat = Constat.objects.get(pk=constat.pk)  # tel que la base le garde : c'est lui qu'on relira
    constat.empreinte = _empreinte(constat)
    constat.save(update_fields=["empreinte"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="constat de la maison scellé",
                           objet=f"Maison {constat.maison_id}", detail=constat.empreinte[:16])
    return constat


def intact(constat):
    """Vrai si le constat scellé est tel qu'au jour du scellé : ce qui est écrit, et chaque fichier gardé, relu."""
    if not constat.scelle_le or constat.empreinte != _empreinte(constat):
        return False
    for vue in constat.vues.all():
        try:
            with default_storage.open(vue.fichier) as contenu:
                if _somme(contenu) != vue.rangee:
                    return False
        except OSError:
            return False
    return True


def ouvrir(maison, vue_pk):
    """Le fichier d'une vue, de n'importe quel constat de cette maison : un constat scellé reste consultable."""
    vue = VueConstat.objects.filter(constat__maison=maison, pk=vue_pk).first()
    if vue is None or not default_storage.exists(vue.fichier):
        raise FileNotFoundError
    return default_storage.open(vue.fichier), vue


def type_de(vue):
    return TYPES.get(vue.fichier.rsplit(".", 1)[-1], "application/octet-stream")


@transaction.atomic
def vers_l_annonce(constat, auteur, vue_pk):
    """Une photo du constat, reprise dans l'annonce : on ne la reprend pas deux fois dans la maison."""
    vue = constat.vues.filter(pk=vue_pk, genre="photo").first()
    if vue is None:
        raise ValidationError("Cette photo n’est plus dans le constat.")
    try:
        with default_storage.open(vue.fichier) as contenu:
            fichier = ContentFile(contenu.read(), name=vue.nom or "constat.jpg")
    except OSError:
        raise ValidationError("Le fichier de cette photo est introuvable : prévenez le titulaire de la carte.")
    if not annonces.ajouter_des_photos(constat.maison, auteur, [fichier]):
        raise ValidationError("Cette photo est déjà dans l’annonce.")


def resume(maison):
    from .templatetags.affichage import jour_mois
    constat = courant(maison)
    if constat is None:
        return "À faire le jour du mandat : photos datées, zone par zone"
    nombre = constat.vues.count()
    if constat.scelle_le:
        return f"Scellé le {jour_mois(timezone.localdate(constat.scelle_le))} · {nombre} vue{'s' if nombre > 1 else ''}"
    reste = len([z for z in zones(constat) if z["manque"]])
    return f"En cours · {nombre} vue{'s' if nombre > 1 else ''}" + (f" · {reste} zone{'s' if reste > 1 else ''} à faire" if reste else " · prêt à sceller")
