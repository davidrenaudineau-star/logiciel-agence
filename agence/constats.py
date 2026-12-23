"""Le constat de la maison, à la prise de mandat : ce que l'agent a vu, daté, zone par zone.

Une liste de prises de vue guide l'agent dans la maison ; chaque photo ou vidéo est gardée avec son empreinte et sa
date de dépôt (et la date de l'appareil quand il en donne une). La liste de ce qui reste ou part évite la dispute du
jour de l'acte. Une fois scellé, le constat ne change plus ; si la maison change, un constat suivant ne reprend que
ce qui a changé. Ce n'est pas un état des lieux contradictoire, ni un constat de commissaire de justice : c'est
une preuve parmi d'autres de l'état de la maison à une date. L'agent le remet au vendeur dans son espace ; le vendeur
répond « c'est exact » ou écrit ce qui ne l'est pas, et sa réponse est gardée avec l'empreinte du constat qu'il a lu.
Les vidéos sont gardées sans le son : la voix du vendeur n'a pas à y rester.
"""

import hashlib
import io
import json
import struct
import tempfile
from bisect import bisect_right
from datetime import datetime, timedelta, timezone as fuseaux
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files import File
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from PIL import Image, ImageFilter, ImageOps, ImageStat

from . import annonces, pieces
from .models import AvisConstat, Constat, Journal, ObjetConstat, Tache, VueConstat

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
PUBLIABLES = {zone[0] for zone in ZONES if zone[4]}
HEIC = (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"avif")
A_TAIRE = (b"udta", b"meta", b"uuid", b"meco", b"free", b"skip")  # là où un appareil peut écrire le lieu
A_OUVRIR = (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"dinf", b"edts", b"mvex", b"moof", b"traf", b"mfra")
BOITES_MAXIMUM = 10_000  # un film de téléphone en a quelques centaines

# Ce qu'un vendeur laisse ou emporte le plus souvent : proposé d'un toucher, pour ne rien taper sur place.
PROPOSES = ("Four", "Plaque de cuisson", "Hotte", "Lave-vaisselle", "Réfrigérateur", "Poêle ou insert", "Luminaires",
            "Rideaux et tringles", "Meubles et miroirs de salle de bains", "Dressings et placards aménagés",
            "Climatiseurs", "Alarme", "Moteur du portail et télécommandes", "Abri de jardin",
            "Robot et bâche de la piscine", "Bois ou fioul restant", "Volets roulants et leurs télécommandes",
            "Antenne ou parabole", "Cuve de récupération d’eau")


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


def commencer(maison, auteur):
    """Le premier constat, ou le suivant : il part de ce que le précédent disait de la maison."""
    try:
        with transaction.atomic():
            pieces._verrouiller(maison)
            dernier = courant(maison)
            if dernier and not dernier.scelle_le:
                return dernier
            constat = Constat.objects.create(
                maison=maison, commence_par=auteur, suite_de=dernier, moment="" if dernier else "mandat",
                sans_objet=dernier.sans_objet if dernier else ("piscine" if maison.piscine is False else ""),
                cles=dernier.cles if dernier else "")
            if dernier:
                from . import releves_constat
                releves_constat.reprendre(constat, dernier)
                ObjetConstat.objects.bulk_create([ObjetConstat(constat=constat, nom=o.nom, sort=o.sort)
                                                  for o in dernier.objets.all()])
            Journal.objects.create(auteur=auteur, par_ia=False, action="constat de la maison commencé",
                                   objet=f"Maison {maison.pk}")
            return constat
    except IntegrityError:  # deux appuis en même temps : le constat ouvert par l'autre est le bon
        return courant(maison)


def _tout(constat):
    """Les motifs et les réserves levées, tels que le constat les garde."""
    return dict(constat.pas_vues) if isinstance(constat.pas_vues, dict) else {}


def _motifs(constat):
    """Les zones pas vues et leur motif ; rien si ce champ a été abîmé (le scellé le dira)."""
    brut = constat.pas_vues
    return {cle: str(motif) for cle, motif in brut.items() if cle in NOMS and motif} if isinstance(brut, dict) else {}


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


def _taire(copie, debut, fin, profondeur=0, compte=None):
    """Efface ce qui peut porter le lieu de prise de vue, où que ce soit dans le film : la boîte devient « free » et
    son contenu des zéros. Le lecteur la saute, et rien ne se décale dans le fichier."""
    compte = compte if compte is not None else [0]
    if profondeur > 8:
        raise ValueError("trop de boîtes imbriquées")
    for genre, position, contenu, limite in _boites(copie, debut, fin):
        compte[0] += 1
        if compte[0] > BOITES_MAXIMUM:
            raise ValueError("trop de boîtes")
        if genre in A_TAIRE:
            copie.seek(position + 4)
            copie.write(b"free")
            copie.seek(contenu)
            reste = limite - contenu
            while reste > 0:
                copie.write(b"\x00" * min(reste, 1024 * 1024))
                reste -= 1024 * 1024
        elif genre in A_OUVRIR:
            _taire(copie, contenu, limite, profondeur + 1, compte)


SANS_PISTE = (b"soun", b"meta")  # la voix de ceux qui sont là ; les notes de l'appareil, qui peuvent porter le lieu


PISTES_MAXIMUM = 16  # un téléphone en écrit de deux à six
MORCEAUX_MAXIMUM = 200_000  # toutes pistes confondues : une heure de film n'en a pas autant


def _piste(copie, debut, fin, compte):
    """Le genre d'une piste (« vide », « soun »…) et les positions où commencent ses morceaux dans le fichier.
    Sans table des morceaux, les positions valent None : on ne saurait pas où sont ses données."""
    genre, departs = None, None

    def boites(a, b):
        for boite in _boites(copie, a, b):
            compte[0] += 1
            if compte[0] > BOITES_MAXIMUM:
                raise ValueError("trop de boîtes")
            yield boite

    for nom, _, contenu, limite in boites(debut, fin):
        if nom != b"mdia":
            continue
        for nom2, _, contenu2, limite2 in boites(contenu, limite):
            if nom2 == b"hdlr" and genre is None:
                copie.seek(contenu2 + 8)
                genre = copie.read(4)
            elif nom2 == b"minf":
                for nom3, _, contenu3, limite3 in boites(contenu2, limite2):
                    if nom3 != b"stbl":
                        continue
                    for nom4, _, contenu4, limite4 in boites(contenu3, limite3):
                        if nom4 in (b"stco", b"co64"):
                            if departs is not None:
                                raise ValueError("deux tables des morceaux")
                            large = 8 if nom4 == b"co64" else 4
                            copie.seek(contenu4 + 4)
                            nombre = struct.unpack(">I", copie.read(4))[0]
                            compte[1] += nombre
                            if compte[1] > MORCEAUX_MAXIMUM or contenu4 + 8 + nombre * large > limite4:
                                raise ValueError("table des morceaux incohérente")
                            lus = copie.read(nombre * large)
                            departs = list(struct.unpack(f">{nombre}{'Q' if large == 8 else 'I'}", lus))
    return genre or b"", departs


def _zeros(copie, debut, fin):
    copie.seek(debut)
    reste = fin - debut
    while reste > 0:
        copie.write(b"\x00" * min(reste, 1024 * 1024))
        reste -= 1024 * 1024


def _sans_le_son(copie, taille):
    """Retire le son du film : la piste disparaît de la table, et ses données deviennent des zéros. Un morceau de son
    va de son départ jusqu'au départ du morceau suivant, de n'importe quelle piste, ou jusqu'au bout des données."""
    hautes = list(_boites(copie, 0, taille))
    donnees = [(contenu, limite) for nom, _, contenu, limite in hautes if nom == b"mdat"]
    if len(donnees) > 32:  # un téléphone en écrit une ou deux
        raise ValueError("trop de blocs de données")
    pistes, compte = [], [0, 0]
    for nom, _, contenu, limite in hautes:
        if nom == b"moov":
            for nom2, position2, contenu2, limite2 in _boites(copie, contenu, limite):
                compte[0] += 1
                if compte[0] > BOITES_MAXIMUM:
                    raise ValueError("trop de boîtes")
                if nom2 == b"trak":
                    pistes.append((position2, contenu2, limite2) + _piste(copie, contenu2, limite2, compte))
    if len(pistes) > PISTES_MAXIMUM:
        raise ValueError("trop de pistes")
    a_retirer = [piste for piste in pistes if piste[3] in SANS_PISTE]
    if not a_retirer:
        return 0
    if any(nom == b"moof" for nom, _, _, _ in hautes):  # un film en morceaux : ses données ne se retrouvent pas ainsi
        raise ValidationError("Le son de cette vidéo ne peut pas être retiré : refilmez la pièce avec l’appareil "
                              "photo du téléphone, trente secondes suffisent.")
    gardes = {depart for piste in pistes if piste[3] not in SANS_PISTE for depart in piste[4] or []}
    if any(piste[4] is None for piste in a_retirer):  # on ne saurait pas où sont ses données : elles resteraient
        raise ValueError("piste sans table")
    partis = sorted({depart for piste in a_retirer for depart in piste[4]})
    tous = sorted(gardes | set(partis))
    for depart in partis:  # chaque plage n'est effacée qu'une fois, quel que soit le nombre de pistes qui la visent
        if depart in gardes:  # l'image et le son au même endroit : effacer l'un effacerait l'autre
            raise ValueError("morceau partagé")
        bloc = next(((a, b) for a, b in donnees if a <= depart < b), None)
        if bloc is None:
            raise ValueError("son hors des données")
        rang = bisect_right(tous, depart)
        _zeros(copie, depart, min(tous[rang] if rang < len(tous) else bloc[1], bloc[1]))
    for position, contenu, limite, _, _ in a_retirer:
        copie.seek(position + 4)
        copie.write(b"free")
        _zeros(copie, contenu, limite)
    return len(a_retirer)


def _video(fichier):
    """Une vraie vidéo de téléphone, recopiée sans le lieu de prise de vue que l'appareil y écrit."""
    if fichier.size > VIDEO_TAILLE:
        raise ValidationError("Cette vidéo dépasse 80 Mo : filmez une pièce à la fois, une minute au plus.")
    fichier.seek(0)
    marque = fichier.read(12)[8:12]
    if marque not in VIDEOS:
        raise ValidationError("Cette vidéo n’est pas lue : filmez-la avec l’appareil photo du téléphone (MP4 ou MOV).")
    copie = tempfile.TemporaryFile()
    try:
        fichier.seek(0)
        for morceau in fichier.chunks():
            copie.write(morceau)
        premieres = 0
        film = False
        for genre, _, _, _ in _boites(copie, 0, fichier.size):
            premieres += 1
            film = film or genre == b"moov"
            if premieres > BOITES_MAXIMUM:
                raise ValueError("trop de boîtes")
        if not film:
            raise ValueError("pas de film")
        _sans_le_son(copie, fichier.size)
        _taire(copie, 0, fichier.size)
    except ValidationError:
        copie.close()
        raise
    except (ValueError, struct.error):
        copie.close()
        raise ValidationError("Cette vidéo est abîmée ou incomplète : filmez-la de nouveau.")
    except Exception:
        copie.close()
        raise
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
    if debut[4:8] == b"ftyp" and debut[8:12] in HEIC:
        raise ValidationError("Cette photo est au format HEIC, que le constat ne lit pas : dans les réglages de "
                              "l’appareil photo, choisissez « le plus compatible », puis reprenez-la.")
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
    deja_vue = constat.vues.filter(zone=zone).exists()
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
        # Une vue dans une zone dite absente ou pas vue du tout : elle l'a donc été. « Une partie pas vue » reste.
        _zone_vue(constat, zone, garder_le_motif=deja_vue)
        Journal.objects.create(auteur=auteur, par_ia=False, action="vues ajoutées au constat",
                               objet=f"Maison {constat.maison_id}", detail=f"{NOMS[zone]} : {len(ajoutees)}")
    return ajoutees


def _zone_vue(constat, zone, garder_le_motif=False):
    cles = absentes(constat) - {zone}
    constat.sans_objet = ",".join(cle for cle in NOMS if cle in cles)
    constat.pas_vues = {cle: motif for cle, motif in _tout(constat).items() if cle != zone or garder_le_motif}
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
    """« Pas vue ce jour » : la zone, ou une partie d'elle, existe mais l'agent n'a pas pu y entrer. Il dit
    laquelle et pourquoi, et c'est écrit dans le constat."""
    constat = _prendre(constat)
    if zone not in NOMS or zone == "defauts":
        raise ValidationError("Choisissez la zone de la maison.")
    motif = _propre(motif)[:80]
    if sum(1 for lettre in motif if lettre.isalpha()) < 5:
        raise ValidationError("Dites en quelques mots quoi et pourquoi : cave fermée à clé, combles sans trappe…")
    cles = absentes(constat) - {zone}
    constat.sans_objet = ",".join(cle for cle in NOMS if cle in cles)
    constat.pas_vues = {**{c: m for c, m in _tout(constat).items() if c != f"{zone}:levee"}, zone: motif}
    constat.save(update_fields=["sans_objet", "pas_vues"])


def _propre(texte):
    """Un texte court, sans caractère invisible, aux espaces simples."""
    return " ".join("".join(c if c.isprintable() else " " for c in (texte or "")).split())


@transaction.atomic
def legender(constat, vue_pk, legende):
    """Où la vue a été prise : pignon nord, chambre 2. Six mois plus tard, c'est ce qui la rend lisible."""
    constat = _prendre(constat)
    vue = constat.vues.filter(pk=vue_pk).first()
    if vue is None:
        raise ValidationError("Cette vue n’est plus dans le constat.")
    vue.legende = _propre(legende)[:60]
    if not vue.legende and vue.zone == "defauts":
        raise ValidationError("Dites où se trouve ce défaut : pignon nord, chambre 2, plafond de la cuisine…")
    vue.save(update_fields=["legende"])
    return vue


@transaction.atomic
def noter(constat, compteurs, remarques, cles="", relue_avec="", relue_qualite=""):
    constat = _prendre(constat)
    constat.relue_qualite = relue_qualite if relue_qualite in dict(Constat._meta.get_field("relue_qualite").choices) else ""
    constat.compteurs = _propre(compteurs)[:200]
    constat.cles = _propre(cles)[:120]
    constat.relue_avec = _propre(relue_avec)[:120]
    constat.remarques = (remarques or "").strip()[:2000]
    if not constat.relue_avec:
        constat.relue_qualite = ""
    constat.save(update_fields=["compteurs", "cles", "relue_avec", "relue_qualite", "remarques"])


@transaction.atomic
def ajouter_un_objet(constat, nom, sort):
    """Une ligne de ce qui reste ou part. La même ligne redite change seulement de sort."""
    constat = _prendre(constat)
    nom = _propre(nom)[:80]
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


def _levee(constat, cle):
    return isinstance(constat.pas_vues, dict) and bool(constat.pas_vues.get(f"{cle}:levee"))


def _avant(constat):
    """Les constats précédents, du plus récent au plus ancien."""
    chaine, vus, avant = [], {constat.pk}, constat.suite_de
    while avant is not None and avant.pk not in vus:
        chaine.append(avant)
        vus.add(avant.pk)
        avant = avant.suite_de
    return chaine


def _deja_pas_vue(constat, cle, chaine):
    """Ce qu'un constat précédent disait ne pas avoir vu dans cette zone : (motif, ce constat). La réserve tient
    tant qu'un constat n'a pas dit « vu aujourd'hui » : une photo du garage ne dit rien de la cave fermée."""
    if _levee(constat, cle):
        return "", None
    for avant in chaine:
        motif = _motifs(avant).get(cle, "")
        if motif:
            return motif, avant
        if _levee(avant, cle):
            break
    return "", None


@transaction.atomic
def lever(constat, zone):
    """« Vu aujourd'hui » : ce qu'un constat précédent n'avait pas pu voir dans la zone l'a été, photos à l'appui."""
    constat = _prendre(constat)
    if zone not in NOMS or not constat.vues.filter(zone=zone).exists():
        raise ValidationError("Prenez d’abord en photo ce qui n’avait pas pu être vu.")
    constat.pas_vues = {**(constat.pas_vues if isinstance(constat.pas_vues, dict) else {}), f"{zone}:levee": "oui"}
    constat.save(update_fields=["pas_vues"])


def zones(constat):
    """La liste de prises de vue, zone par zone : ses vues, et si elle manque encore."""
    vues, hors, motifs, chaine = {}, absentes(constat), _motifs(constat), _avant(constat)
    for vue in constat.vues.all():
        vues.setdefault(vue.zone, []).append(vue)
    lignes = []
    for cle, nom, quoi, facultative, publiable in ZONES:
        siennes = vues.get(cle, [])
        for vue in siennes:
            vue.doutes = [ALERTES[a] for a in vue.alertes.split(",") if a in ALERTES]
            vue.sans_lieu = cle == "defauts" and not vue.legende
        motif = motifs.get(cle, "")
        reglee = bool(siennes) or cle in hors or bool(motif)
        pas_reprise = constat.suite_de if constat.suite_de_id and not reglee else None
        deja, deja_au = ("", None) if motif or cle in hors else _deja_pas_vue(constat, cle, chaine)
        lignes.append({"cle": cle, "nom": nom, "quoi": quoi, "vues": siennes, "absente": cle in hors and not siennes,
                       "pas_vue": motif, "facultative": facultative, "publiable": publiable,
                       "pas_reprise": pas_reprise, "deja_pas_vue": deja, "deja_au": deja_au,
                       "manque": not reglee and not constat.suite_de_id,
                       "a_refaire": sum(1 for vue in siennes if vue.alertes)})
    return lignes


def _a_change(constat):
    """Un constat suivant dit quelque chose de neuf : une vue, une remarque, ou une ligne qui a bougé."""
    avant = sorted((o.nom, o.sort) for o in constat.suite_de.objets.all())
    return (constat.vues.exists() or bool(_propre(constat.remarques)) 
            or constat.pieces.filter(Q(rien=True) | Q(inchangee=True) | Q(elements__etat__gt="")).exists()
            or sorted((o.nom, o.sort) for o in constat.objets.all()) != avant)


def manques(constat):
    """Ce qui empêche de sceller, avec l'endroit de l'écran où le régler : (texte, ancre)."""
    lignes = [(z["nom"], f"zone-{z['cle']}") for z in zones(constat) if z["manque"]]
    if constat.suite_de_id:
        if not constat.moment:
            lignes.append(("Dire à quel moment ce constat est fait", "moment"))
        if not _a_change(constat):
            lignes.append(("Dire ce qui a changé : une vue, une ligne ou une remarque", "zone-" + ZONES[0][0]))
    elif not lignes and not constat.vues.exists():
        lignes.append(("Au moins une vue de la maison", "zone-" + ZONES[0][0]))
    from . import pieces_constat
    a_regler = pieces_constat.manques(constat)
    if len(a_regler) == 1:
        lignes.append((a_regler[0][0], "pieces"))
    elif a_regler:
        lignes.append((f"{len(a_regler)} pièces à régler dans « Pièce par pièce »", "pieces"))
    from . import releves_constat
    lignes += releves_constat.manques(constat)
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
                constat.suite_de.empreinte if constat.suite_de_id else "", f"commencé par {constat.commence_par_id}",
                _instant(constat.commence_le), _instant(constat.scelle_le), f"par {constat.scelle_par_id or ''}",
                constat.compteurs, constat.cles, constat.relue_avec, constat.remarques, constat.sans_objet,
                json.dumps(constat.pas_vues, sort_keys=True, ensure_ascii=False, default=str)]
    morceaux += ["|".join((str(v.pk), v.zone, v.genre, v.empreinte, v.rangee, v.fichier, _instant(v.deposee_le),
                           _instant(v.prise_le), v.legende, v.nom, v.alertes)) for v in constat.vues.order_by("pk")]
    morceaux += [f"{o.nom}|{o.sort}" for o in constat.objets.order_by("pk")]
    from . import pieces_constat  # les pièces et leurs éléments : absents des premiers constats, sans effet sur eux
    from . import releves_constat
    morceaux += pieces_constat.lignes_d_empreinte(constat) + releves_constat.lignes_d_empreinte(constat)
    if constat.relue_qualite:  # ajouté après les premiers constats : leur empreinte ne doit pas bouger
        morceaux.append(f"relue en qualité de {constat.relue_qualite}")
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


def intact(constat, relire=True):
    """Vrai si le constat scellé correspond à l'empreinte prise au scellé : ce qui est écrit, et chaque fichier gardé.

    relire=False se contente, pour les fichiers, d'une relecture faite dans les cinq dernières minutes : relire
    plusieurs vidéos à chaque affichage de l'écran serait lourd."""
    if not constat.scelle_le or not isinstance(constat.pas_vues, dict) or constat.empreinte != _empreinte(constat):
        return False
    cle = f"constat-fichiers-{constat.pk}-{constat.empreinte}"
    if not relire and cache.get(cle):
        return True
    for vue in constat.vues.all():
        try:
            with default_storage.open(vue.fichier) as contenu:
                if _somme(contenu) != vue.rangee:
                    return False
        except OSError:
            return False
    cache.set(cle, True, 300)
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
    if vue.zone not in PUBLIABLES:
        raise ValidationError("Cette zone ne va pas dans une annonce.")
    try:
        with default_storage.open(vue.fichier) as contenu:
            fichier = ContentFile(contenu.read(), name=vue.nom or "constat.jpg")
    except OSError:
        raise ValidationError("Le fichier de cette photo est introuvable : prévenez le titulaire de la carte.")
    if not annonces.ajouter_des_photos(constat.maison, auteur, [fichier]):
        raise ValidationError("Cette photo est déjà dans l’annonce.")


REMARQUES_MAXIMUM = 10  # par personne et par constat : au-delà, c'est un appel qu'il faut
A_LIRE = "Remarque du vendeur à\u00a0lire"
TITRE_RELANCE_CLOSE = "Constat de la maison : relance sans objet ("
RELANCE_JOURS = 7
RELANCES_MAXIMUM = 3  # au-delà, ce n'est plus un rappel qu'il faut : la fiche continue de dire « sans réponse »
TITRE_REMARQUE = "Constat de la maison : lire la remarque du vendeur"
TITRE_RELANCE = "Constat de la maison : relancer "
MOYENS = dict(AvisConstat._meta.get_field("moyen").choices)


def inscrits(maison):
    """Ceux qui peuvent répondre au constat : les personnes inscrites sur la maison, avec leur titre."""
    return list(maison.proprietaires.select_related("personne").order_by("pk"))


def _chaine(constat):
    """Le constat et ceux qu'il complète, du plus ancien au plus récent."""
    suite, vus = [], set()
    while constat is not None and constat.pk not in vus:
        vus.add(constat.pk)
        suite.append(constat)
        constat = constat.suite_de
    return suite[::-1]


@transaction.atomic
def remettre(constat, auteur, maintenant=None):
    """L'agent met le constat scellé dans l'espace du vendeur : c'est lui qui décide du moment. Les constats qu'il
    complète partent avec lui, sinon le vendeur lirait « voir le constat précédent » sans pouvoir l'ouvrir."""
    constat = Constat.objects.select_for_update().get(pk=constat.pk)
    if not constat.scelle_le:
        raise ValidationError("Scellez d’abord le constat : le vendeur ne lit qu’un constat qui ne change plus.")
    if not inscrits(constat.maison):
        raise ValidationError("Personne n’est inscrit comme propriétaire sur cette maison : inscrivez d’abord le vendeur.")
    quand, nouveaux = maintenant or timezone.now(), 0
    for maillon in _chaine(constat):
        if maillon.scelle_le and not maillon.remis_le:
            nouveaux += 1
            Constat.objects.filter(pk=maillon.pk).update(remis_le=quand, remis_par=auteur)
            Journal.objects.create(auteur=auteur, par_ia=False, action="constat de la maison remis au vendeur",
                                   objet=f"Maison {maillon.maison_id}", detail=maillon.empreinte[:16])
    if nouveaux:
        _relancer(constat.maison, quand, auteur)
    constat = Constat.objects.get(pk=constat.pk)
    constat.vient_d_etre_remis = bool(nouveaux)
    return constat


def _titre_de_relance(muets):
    noms = " et ".join(str(p) for p in muets[:3])
    if len(TITRE_RELANCE + noms) > 180:  # jamais un nom coupé au milieu
        noms = f"{muets[0]} et {len(muets) - 1} autre{'s' if len(muets) > 2 else ''}" if len(muets) > 1 else str(muets[0])[:140]
    return (TITRE_RELANCE + noms + ", sans réponse")[:200]


def _fermer_d_office(taches, quand):
    """Le logiciel ferme une relance devenue sans objet : elle change de titre, pour ne jamais passer pour un rappel
    que l'agent aurait fait au vendeur."""
    for tache in taches:
        if tache.annulee_le:
            continue
        tache.titre = TITRE_RELANCE_CLOSE + tache.titre[len(TITRE_RELANCE):][:198 - len(TITRE_RELANCE_CLOSE)] + ")"
        tache.faite_le = tache.faite_le or quand
        tache.save(update_fields=["titre", "faite_le"])


def _relancer(maison, quand, auteur=None):
    """Une seule relance ouverte par maison : elle nomme ceux qui n'ont pas répondu, sept jours après."""
    muets = _sans_reponse(maison)
    ouvertes = maison.taches.filter(faite_le__isnull=True, titre__startswith=TITRE_RELANCE)
    if not muets or not _encore_utile(maison):
        _fermer_d_office(ouvertes, quand)
        return
    dernier = remis(maison)[0]
    if not ouvertes.exists() and len(relances_faites(maison, dernier)) >= RELANCES_MAXIMUM:
        return
    titre = _titre_de_relance(muets)
    if ouvertes.exists():
        ouvertes.update(titre=titre, pour_le=quand + timedelta(days=RELANCE_JOURS))
    else:
        Tache.objects.create(titre=titre, maison=maison, pour_le=quand + timedelta(days=RELANCE_JOURS),
                             responsable=maison.responsable or auteur or dernier.remis_par)


def _encore_utile(maison):
    """Relancer n'a de sens que tant que la maison est en mandat et qu'aucun compromis ne tient."""
    from .models import Mandat, Vente
    mandats = list(maison.mandats.all())  # avant le premier mandat, le constat vient d'être fait : on relance
    finis = (Mandat.Etat.TERMINE, Mandat.Etat.RETRACTE, Mandat.Etat.VENDU, Mandat.Etat.HORS_SEGMENT)
    if mandats and all(mandat.etat in finis for mandat in mandats):
        return False
    return not Vente.objects.filter(mandat__maison=maison, compromis_le__isnull=False,
                                    etat__in=(Vente.Etat.COMPROMIS, Vente.Etat.ACTE)).exists()


def relances_faites(maison, constat):
    """Les relances que l'agent a cochées pour ce constat, entre sa remise et celle du constat suivant : le jour,
    et les personnes que la relance nommait. Une relance fermée par le logiciel n'en est pas une."""
    if constat is None or not constat.remis_le:
        return []
    suivant = (maison.constats.filter(remis_le__gt=constat.remis_le).order_by("remis_le")
               .values_list("remis_le", flat=True).first())
    faites = maison.taches.filter(faite_le__gte=constat.remis_le, annulee_le__isnull=True,
                                  titre__startswith=TITRE_RELANCE)
    if suivant:
        faites = faites.filter(faite_le__lt=suivant)
    return [(timezone.localdate(t.faite_le), t.titre[len(TITRE_RELANCE):].removesuffix(", sans réponse"))
            for t in faites.order_by("faite_le")]


def relance_rouverte(tache, auteur=None):
    """Une relance décochée redevient la seule ouverte, au nom de qui suit la maison ; sans personne à relancer,
    elle se referme d'office."""
    if not (tache.maison_id and tache.titre.startswith(TITRE_RELANCE)):
        return
    maison = tache.maison
    autres = maison.taches.filter(faite_le__isnull=True, titre__startswith=TITRE_RELANCE).exclude(pk=tache.pk)
    if autres.exists():
        Journal.objects.create(auteur=auteur, par_ia=False, objet=f"Maison {maison.pk}",
                               action="relance du constat rouverte, celle revenue entre-temps retirée")
        autres.delete()
    if maison.responsable_id and tache.responsable_id != maison.responsable_id:
        tache.responsable = maison.responsable
        tache.save(update_fields=["responsable"])
    muets = _sans_reponse(maison)
    if not muets or not _encore_utile(maison):
        _fermer_d_office([tache], timezone.now())
    else:  # elle garde sa date : l'agent n'a pas fait le rappel
        Tache.objects.filter(pk=tache.pk).update(titre=_titre_de_relance(muets))


def sans_objet(tache):
    return tache.titre.startswith(TITRE_RELANCE_CLOSE)


def apres_une_relance(tache, maintenant=None):
    """L'agent coche la relance alors qu'une réponse manque encore : elle reviendra dans sept jours. Cochée alors
    qu'il n'y a plus personne à relancer, elle ne compte pas comme un rappel."""
    if tache.maison_id and tache.titre.startswith(TITRE_RELANCE) and tache.faite_le:
        if not _sans_reponse(tache.maison) or not _encore_utile(tache.maison):
            _fermer_d_office([tache], tache.faite_le)
        _relancer(tache.maison, maintenant or timezone.now())


def plus_rien_a_relancer(maison):
    """Appelée quand une vente ou un mandat s'enregistre. La relance ouverte se ferme d'office si relancer n'a plus
    de sens ; elle ne bouge pas sinon. Un compromis tombé : la relance fermée pour lui revient."""
    relances = maison.taches.filter(titre__startswith=TITRE_RELANCE[:-len("relancer ")] + "relance")
    if not relances.exists():
        return
    ouvertes = relances.filter(faite_le__isnull=True, titre__startswith=TITRE_RELANCE)
    utile = bool(_sans_reponse(maison)) and _encore_utile(maison)
    if ouvertes.exists():
        if not utile:
            _fermer_d_office(ouvertes, timezone.now())
    elif utile:
        derniere = relances.filter(annulee_le__isnull=True).order_by("-faite_le").first()
        if derniere is not None and sans_objet(derniere):
            _relancer(maison, timezone.now())


def message_de_remise(agent, personne=None):
    """Le mot que l'agent envoie lui-même pour dire que le constat attend dans l'espace. Il ne porte pas le lien."""
    prenom = agent.first_name or agent.username
    salut = f"Bonjour {personne.civilite} {personne.nom}," if personne is not None and personne.civilite else "Bonjour,"
    return (f"{salut}\n\nLe constat de votre maison est dans votre espace : les photos prises lors de ma visite et la "
            "liste de ce qui reste ou part. Prenez le temps de le relire, puis dites-moi en bas de page "
            "s’il est exact, ou ce qui ne l’est pas.\n\nVous y entrez avec le lien que je vous ai déjà envoyé. "
            f"S’il vous manque, je vous le renvoie.\n\n{prenom}")


def remis(maison):
    """Les constats que le vendeur peut lire, le plus récent d'abord."""
    return list(maison.constats.filter(remis_le__isnull=False, scelle_le__isnull=False))


def du_vendeur(personne, maison, numero=None):
    """Le constat qu'une personne inscrite sur la maison peut lire : le dernier remis, ou celui qu'elle demande."""
    if not maison.proprietaires.filter(personne=personne).exists():
        return None
    return next((c for c in remis(maison) if numero is None or c.pk == numero), None)


def reponse_de(constat, personne):
    """Où en est cette personne : son « c'est exact » s'il est donné, et ses remarques, dans l'ordre."""
    avis = list(constat.avis.filter(personne=personne).select_related("note_par", "lu_par"))
    return {"exact": next((a for a in avis if a.exact), None), "remarques": [a for a in avis if not a.exact]}


def _sans_reponse(maison):
    """Les personnes inscrites qui n'ont rien répondu au dernier constat remis."""
    dernier = next(iter(remis(maison)), None)
    if dernier is None:
        return []
    ont_repondu = set(dernier.avis.values_list("personne_id", flat=True))
    return [lien.personne for lien in inscrits(maison) if lien.personne_id not in ont_repondu]


def _clore_la_relance(maison, quand):
    """Quelqu'un vient de répondre : la relance ouverte ne nomme plus que ceux qui restent, ou se ferme."""
    ouvertes = maison.taches.filter(faite_le__isnull=True, titre__startswith=TITRE_RELANCE)
    muets = _sans_reponse(maison)
    if not muets:
        _fermer_d_office(ouvertes, quand)
    else:
        ouvertes.update(titre=_titre_de_relance(muets))


@transaction.atomic
def repondre(constat, personne, exact, remarque="", maintenant=None, note_par=None, moyen="", dit_le=None):
    """Le vendeur dit le constat exact, ou écrit ce qui ne l'est pas. Le constat, lui, ne change pas. Quand il a
    répondu autrement que dans son espace, c'est l'agent qui le note, et l'écran le dira."""
    constat = Constat.objects.select_for_update().get(pk=constat.pk)
    maison = constat.maison
    if not constat.remis_le or not maison.proprietaires.filter(personne=personne).exists():
        raise ValidationError("Remettez d’abord ce constat au vendeur." if note_par else
                              "Ce constat ne vous a pas été remis.")
    if remis(maison)[0].pk != constat.pk:
        raise ValidationError("Un constat plus récent a été remis : c’est à lui que l’on répond.")
    quand = maintenant or timezone.now()
    if note_par is not None:
        if not exact or moyen not in MOYENS:
            raise ValidationError("Dites comment il vous a répondu que le constat est exact.")
        if dit_le is None or dit_le > timezone.localdate(quand) or dit_le < timezone.localdate(constat.remis_le):
            raise ValidationError("Donnez le jour où il vous l’a dit : entre la remise du constat et aujourd’hui.")
    deja = reponse_de(constat, personne)
    if exact and deja["exact"]:
        raise ValidationError("Ce constat a déjà été dit exact." if note_par else "Vous avez déjà dit ce constat exact.")
    if not exact and len(deja["remarques"]) >= REMARQUES_MAXIMUM:
        raise ValidationError("Vous avez déjà écrit plusieurs remarques : le plus simple est d’en parler de vive voix.")
    remarque = (remarque or "").replace("\r\n", "\n").replace("\x00", "").strip()
    if not exact and len([lettre for lettre in remarque if lettre.isalpha()]) < 5:
        raise ValidationError("Écrivez en quelques mots ce qui n’est pas exact.")
    if len(remarque) > 2000:
        raise ValidationError(f"Ce texte est trop long ({len(remarque)} caractères, 2 000 au plus).")
    avis = AvisConstat.objects.create(constat=constat, personne=personne, quand=quand, exact=bool(exact),
                                      remarque="" if exact else remarque, empreinte=constat.empreinte,
                                      note_par=note_par, moyen=moyen if note_par else "",
                                      dit_le=dit_le if note_par else None)
    action = ("constat dit exact, noté par l'agent" if note_par else "constat dit exact par le vendeur" if exact
              else "remarque du vendeur sur le constat")
    Journal.objects.create(auteur=note_par, par_ia=False, objet=f"Maison {maison.pk}", action=action,
                           detail=f"{personne} (personne {personne.pk}) · constat {constat.pk} · {constat.empreinte[:16]}"
                                  + (f" · {MOYENS[moyen]}" if note_par else ""))
    if not exact and not maison.taches.filter(faite_le__isnull=True, titre=TITRE_REMARQUE).exists():
        Tache.objects.create(titre=TITRE_REMARQUE, maison=maison, pour_le=quand,
                             responsable=maison.responsable or constat.scelle_par)
    _clore_la_relance(maison, quand)
    return avis


def a_lire(maison):
    """Les remarques du vendeur que personne n'a encore traitées, sur tous les constats de la maison."""
    return list(AvisConstat.objects.filter(constat__maison=maison, exact=False, lu_le__isnull=True)
                .select_related("constat", "personne"))


@transaction.atomic
def donner_suite(constat, auteur, avis_pk, suite, maintenant=None):
    """L'agent a lu une remarque du vendeur et écrit ce qui a été convenu avec lui : c'est gardé, et lui seul le
    lit sous sa remarque. Chaque remarque reçoit sa suite : ce qui est dit à l'un ne part pas chez l'autre."""
    suite = (suite or "").replace("\r\n", "\n").replace("\x00", "").strip()
    if not constat.avis.filter(pk=avis_pk, exact=False).exists():
        raise ValidationError("Cette remarque n’est pas sur ce constat.")
    if len([lettre for lettre in suite if lettre.isalpha()]) < 5:
        raise ValidationError("Écrivez en une ligne ce qui a été convenu avec le vendeur : il le lira.")
    if len(suite) > 1000:
        raise ValidationError(f"Ce texte est trop long ({len(suite)} caractères, 1 000 au plus).")
    quand = maintenant or timezone.now()
    if not constat.avis.filter(pk=avis_pk, exact=False, lu_le__isnull=True).update(lu_le=quand, lu_par=auteur, suite=suite):
        raise ValidationError("Cette remarque a déjà reçu sa suite.")
    Journal.objects.create(auteur=auteur, par_ia=False, action="suite donnée à la remarque du vendeur",
                           objet=f"Maison {constat.maison_id}", detail=f"constat {constat.pk} · remarque {avis_pk} · {suite}"[:500])
    if not a_lire(constat.maison):
        constat.maison.taches.filter(faite_le__isnull=True, titre=TITRE_REMARQUE).update(faite_le=quand)


def reponses(constat):
    """Pour l'agent : chaque personne inscrite sur la maison, et ce qu'elle a répondu au constat remis. Quelqu'un
    qui a répondu puis a été retiré de la maison reste listé : sa réponse ne disparaît pas."""
    lignes, vus = [], set()
    for lien in inscrits(constat.maison):
        ligne = reponse_de(constat, lien.personne)
        ligne.update({"personne": lien.personne, "a_lire": [a for a in ligne["remarques"] if not a.lu_le],
                      "titre": lien.get_titre_display() if lien.titre == lien.Titre.CONJOINT else "", "inscrit": True})
        lignes.append(ligne)
        vus.add(lien.personne_id)
    for avis in constat.avis.exclude(personne_id__in=vus).select_related("personne"):
        if avis.personne_id not in vus:
            vus.add(avis.personne_id)
            ligne = reponse_de(constat, avis.personne)
            ligne.update({"personne": avis.personne, "a_lire": [a for a in ligne["remarques"] if not a.lu_le],
                          "titre": "N’est plus inscrit sur la maison", "inscrit": False})
            lignes.append(ligne)
    return lignes


def complete_par(constat):
    """Le constat scellé qui complète celui-ci, s'il y en a un : c'est lui qui vaut pour ce qu'il reprend."""
    return constat.suites.filter(scelle_le__isnull=False).order_by("pk").first()


def liste_pour_le_notaire(constat):
    """Ce qui reste et ce qui part, en clair, à coller dans le courriel au notaire avant le compromis."""
    from .templatetags.affichage import jour_mois
    objets = list(constat.objets.all())
    lignes = [f"{constat.maison.adresse}, {constat.maison.commune} : ce qui reste et ce qui part, d’après le constat "
              f"du {jour_mois(timezone.localdate(constat.scelle_le)).rstrip('.')}."]
    for sort, titre in (("reste", "Reste dans la maison"), ("part", "Part avec le vendeur"),
                        ("a_voir", "Encore à décider")):
        noms = [o.nom for o in objets if o.sort == sort]
        if noms:
            lignes.append(f"{titre} : {', '.join(noms)}.")
    if constat.relue_avec:
        lignes.append(f"Liste relue à voix haute avec {constat.relue_avec}"
                      + (f" ({constat.get_relue_qualite_display().lower()})." if constat.relue_qualite else "."))
    for avis in constat.avis.filter(exact=True).select_related("personne", "note_par"):
        lignes.append(f"Constat dit exact par {avis.personne} le {jour_mois(avis.dit_le or timezone.localdate(avis.quand))}"
                      + (f" ({MOYENS[avis.moyen]}, noté par l’agent)." if avis.note_par_id else " (dans son espace en ligne)."))
    for avis in constat.avis.filter(exact=False).select_related("personne"):
        lignes.append(f"Remarque de {avis.personne} du {jour_mois(timezone.localdate(avis.quand))} : {avis.remarque}")
        lignes.append(f"Convenu le {jour_mois(timezone.localdate(avis.lu_le))} : {avis.suite}" if avis.lu_le
                      else "Suite pas encore convenue.")
    suivant = complete_par(constat)
    if suivant is not None:
        lignes.append(f"Attention : un constat du {jour_mois(timezone.localdate(suivant.scelle_le))} complète "
                      "celui-ci. C’est sa liste qui vaut.")
    return "\n".join(lignes)


def etat_chez_le_vendeur(maison):
    """Où en est la reconnaissance du constat par le vendeur, en quelques mots, l'essentiel d'abord."""
    from .templatetags.affichage import jour_mois
    if a_lire(maison):
        return A_LIRE
    dernier = next(iter(remis(maison)), None)
    scelle = maison.constats.filter(scelle_le__isnull=False).first()
    if scelle is None:
        return ""
    if dernier is None or dernier.pk != scelle.pk:
        return "À remettre au vendeur"
    lignes = [l for l in reponses(dernier) if l["inscrit"]]
    exacts = [l for l in lignes if l["exact"]]
    if lignes and len(exacts) == len(lignes):
        return "Dit exact par le vendeur" if len(lignes) == 1 else f"Dit exact par les {len(lignes)} inscrits"
    if exacts:
        attend = next(l["personne"] for l in lignes if not l["exact"])
        return f"Dit exact par {len(exacts)} sur {len(lignes)}, attend {attend}"
    if any(l["remarques"] for l in lignes):
        attend = next(l["personne"] for l in lignes if not l["exact"])
        return f"Suite notée, attend le « exact » de {attend}"
    return f"Remis le {jour_mois(timezone.localdate(dernier.remis_le))}, sans réponse"


def a_rappeler_avant_l_annonce(maison):
    """Avant la mise en ligne : ce que l'agent gagne à faire pour le constat. Un rappel, jamais un blocage."""
    constat = courant(maison)
    if constat is None:
        return "Le constat de la maison n’est pas fait."
    if not constat.scelle_le and not constat.suite_de_id:
        return "Le constat de la maison n’est pas scellé."
    if a_lire(maison):
        return "Le vendeur a écrit une remarque sur le constat, pas encore lue."
    return ""


def a_rappeler_pour_la_vente(maison):
    """À l'offre et avant le compromis : ce qui reste ouvert autour du constat. Des rappels, jamais un blocage."""
    scelle = maison.constats.filter(scelle_le__isnull=False).first()
    if scelle is None:
        return ["le constat de la maison n’est pas scellé"]
    points = []
    if maison.constats.filter(scelle_le__isnull=True).exists():
        points.append("un constat suivant est ouvert, pas encore scellé")
    if a_lire(maison):
        points.append("une remarque du vendeur sur le constat attend sa suite")
    dernier = next(iter(remis(maison)), None)
    if dernier is None or dernier.pk != scelle.pk:
        points.append("le constat n’est pas remis au vendeur")
    else:
        points += [f"{l['personne']} n’a pas dit le constat exact" for l in reponses(dernier)
                   if l["inscrit"] and not l["exact"]]
    plus_tard = [o.nom for o in scelle.objets.all() if o.sort == "a_voir"]
    if plus_tard:
        points.append(("une ligne reste à décider" if len(plus_tard) == 1 else f"{len(plus_tard)} lignes restent à décider")
                      + f" ({', '.join(plus_tard).lower()})")
    return points


def resume(maison):
    from .templatetags.affichage import jour_mois
    constat = courant(maison)
    if constat is None:
        return "À faire le jour du mandat : photos datées, zone par zone"
    nombre = constat.vues.count()
    etat = etat_chez_le_vendeur(maison)
    if constat.scelle_le:
        return f"{etat} · scellé le {jour_mois(timezone.localdate(constat.scelle_le))}"
    zones_a_faire = len([z for z in zones(constat) if z["manque"]])
    points = len(manques(constat))
    suite = (f" · {zones_a_faire} zone{'s' if zones_a_faire > 1 else ''} à faire" if zones_a_faire else
             f" · {points} point{'s' if points > 1 else ''} à régler" if points else " · prêt à sceller")
    if constat.suite_de_id and etat == A_LIRE:
        return f"{etat} · constat suivant en cours"
    return f"En cours · {nombre} vue{'s' if nombre > 1 else ''}" + suite


@receiver(post_save, sender="agence.Vente")
def _vente_enregistree(sender, instance, raw=False, **_):
    if not raw:
        plus_rien_a_relancer(instance.mandat.maison)


@receiver(post_save, sender="agence.Mandat")
def _mandat_enregistre(sender, instance, raw=False, **_):
    if not raw:
        plus_rien_a_relancer(instance.maison)
