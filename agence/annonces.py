"""L'annonce d'une maison : photos, texte, mentions obligatoires, accord du vendeur, mise en ligne.

La première version met en ligne à la main : le logiciel prépare tout (texte complet, photos en un fichier), vérifie
que rien d'obligatoire ne manque, garde l'accord du vendeur sur ce qu'il a vu, et note où l'annonce est parue.
"""

import hashlib
import io
import re
import zipfile
from datetime import datetime, time, timedelta
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone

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
CONTACT = re.compile(r"(\d[\s.]?){10}|@|https?://|www\.", re.I)
MOTS_A_EVITER = ("idéal jeune couple", "idéal pour jeune couple", "idéal retraités", "pour famille française",
                 "quartier sûr", "sans vis-à-vis garanti", "affaire à saisir", "à saisir", "rare", "coup de cœur",
                 "urgent")


def _milliers(nombre):
    return f"{nombre:,}".replace(",", "\u202f")


def mandat_de(maison):
    return maison.mandats.filter(etat=Mandat.Etat.SIGNE).order_by("-pk").first()


def annonce_de(maison, auteur=None, creer=True):
    """L'annonce du mandat signé. Elle naît au prix du mandat, honoraires à la charge du vendeur."""
    mandat = mandat_de(maison)
    if mandat is None:
        return None
    annonce = Annonce.objects.filter(mandat=mandat).first()
    if annonce is None and creer:
        annonce, _ = Annonce.objects.get_or_create(mandat=mandat, defaults={
            "prix_affiche": mandat.prix, "honoraires_a_la_charge_de": "vendeur",
            "responsable": maison.responsable or auteur})
    return annonce


# Les photos

def _ranger_une_photo(maison, fichier):
    genre, empreinte = pieces._verifier(fichier)
    if genre == "pdf":
        raise ValidationError("Une photo est attendue (JPEG ou PNG), pas un PDF.")
    return genre, empreinte


@transaction.atomic
def ajouter_des_photos(maison, auteur, fichiers):
    """Plusieurs photos d'un coup. Une photo déjà là n'est pas ajoutée deux fois."""
    fichiers = [f for f in fichiers if f]
    if not fichiers:
        raise ValidationError("Choisissez au moins une photo.")
    pieces._verrouiller(maison)
    connues = set(maison.photos.values_list("empreinte", flat=True))
    if len(connues) + len(fichiers) > PHOTOS_MAXIMUM:
        raise ValidationError(f"Pas plus de {PHOTOS_MAXIMUM} photos : gardez les meilleures.")
    verifiees = [(fichier, *_ranger_une_photo(maison, fichier)) for fichier in fichiers]
    rang = (maison.photos.order_by("-ordre").values_list("ordre", flat=True).first() or 0) + 1
    ajoutees, chemins = [], []
    try:
        for fichier, genre, empreinte in verifiees:
            if empreinte in connues:
                continue
            connues.add(empreinte)
            chemin = default_storage.save(f"photos/{maison.pk}/{uuid4().hex[:12]}.{genre}", fichier)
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
    chemin = photo.fichier
    photo.delete()
    transaction.on_commit(lambda: default_storage.delete(chemin))
    _l_annonce_a_change(maison, auteur, "photo retirée")


@transaction.atomic
def mettre_en_premier(maison, auteur, photo_pk):
    """La photo principale : celle que l'acheteur voit dans la liste."""
    pieces._verrouiller(maison)
    photo = maison.photos.filter(pk=photo_pk).first()
    if photo is None:
        raise ValidationError("Cette photo a été retirée.")
    premier = maison.photos.order_by("ordre", "pk").first()
    if premier.pk != photo.pk:
        photo.ordre = premier.ordre - 1
        photo.save(update_fields=["ordre"])
        _l_annonce_a_change(maison, auteur, "photo principale changée")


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
    faits.append("[À écrire avec vos mots : la lumière, les volumes, le jardin, la vue, le quartier, ce qui est à "
                 "pied. Trois ou quatre phrases suffisent.]")
    return " ".join(faits[:2]) + "\n\n" + " ".join(faits[2:-1]) + ("\n\n" if len(faits) > 3 else "") + faits[-1]


def titre_propose(maison):
    morceaux = ["Maison"]
    if maison.nombre_pieces:
        morceaux.append(f"{maison.nombre_pieces} pièces")
    if maison.surface_m2:
        morceaux.append(f"{maison.surface_m2} m²")
    return " ".join(morceaux) + (f" à {maison.commune}" if maison.commune else "")


def alertes_du_texte(titre, texte):
    """Ce qui ferait refuser l'annonce par un site, ou qui choisit l'acheteur à sa place."""
    alertes, tout = [], f"{titre}\n{texte}"
    if "[" in texte and "]" in texte:
        alertes.append("Il reste un passage entre crochets à écrire.")
    if CONTACT.search(tout):
        alertes.append("Retirez le téléphone, l’adresse de courriel ou le lien : les sites d’annonces les refusent.")
    trouves = [mot for mot in MOTS_A_EVITER if mot in tout.lower()]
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
    bloquantes = [a for a in alertes_du_texte(titre, texte) if a.startswith(("Il reste", "Retirez"))]
    if bloquantes:
        raise ValidationError(bloquantes[0])
    annonce.titre, annonce.texte = titre, texte
    annonce.save(update_fields=["titre", "texte"])
    _l_annonce_a_change(maison, auteur, "texte de l’annonce")
    return annonce


# Les mentions que la loi demande, composées à partir du dossier

def mentions(annonce):
    """Les lignes ajoutées d'office sous le texte. Rien n'est tapé à la main : tout vient du mandat et des pièces."""
    maison, mandat = annonce.mandat.maison, annonce.mandat
    lignes = []
    if annonce.prix_affiche:
        lignes.append(f"Prix : {_milliers(annonce.prix_affiche)} €. Honoraires à la charge du vendeur.")
    if maison.copropriete and annonce.copro_lots:
        lignes.append(
            f"Bien en copropriété : {annonce.copro_lots} lots. Charges annuelles : {_milliers(annonce.copro_charges or 0)} €. "
            + ("Procédure en cours dans la copropriété." if annonce.copro_procedure else
               "Pas de procédure en cours dans la copropriété."))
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
    lignes.append(GEORISQUES + ".")
    agence = [Reglage.valeur_de(cle, "") for cle in ("agence_nom", "agence_siren", "agence_carte")]
    if agence[0]:
        lignes.append(agence[0] + (f", SIREN {agence[1]}" if agence[1] else "")
                      + (f", {agence[2][0].lower()}{agence[2][1:]}" if agence[2] else "") + ".")
    return lignes


def texte_complet(annonce):
    """Ce qui se colle sur un site d'annonces : le titre, le texte, puis les mentions."""
    return "\n\n".join(morceau for morceau in (annonce.titre, annonce.texte, "\n".join(mentions(annonce))) if morceau)


# L'accord du vendeur

def empreinte(annonce):
    """Ce que le vendeur valide : le titre, le texte, le prix, les photos et leur ordre."""
    maison = annonce.mandat.maison
    contenu = "\x1f".join([annonce.titre, annonce.texte, str(annonce.prix_affiche or ""),
                           *maison.photos.values_list("empreinte", flat=True)])
    return hashlib.sha256(contenu.encode()).hexdigest()


def accord_valable(annonce):
    return bool(annonce.validee_par_le_vendeur_le) and annonce.empreinte_validee == empreinte(annonce)


def _modifiable(annonce):
    if annonce.etat == Annonce.Etat.RETIREE:
        raise ValidationError("Cette annonce est retirée : elle ne se modifie plus.")


def _l_annonce_a_change(maison, auteur, quoi):
    """Tout changement de ce que le vendeur a vu fait tomber son accord : il revoit l'annonce avant qu'elle parte."""
    annonce = annonce_de(maison, auteur, creer=False)
    if annonce is None:
        return
    if annonce.validee_par_le_vendeur_le and annonce.empreinte_validee != empreinte(annonce):
        annonce.validee_par_le_vendeur_le, annonce.empreinte_validee, annonce.accord_comment = None, "", ""
        annonce.envoyee_au_vendeur_le = None
        annonce.save(update_fields=["validee_par_le_vendeur_le", "empreinte_validee", "accord_comment",
                                    "envoyee_au_vendeur_le"])
        Journal.objects.create(auteur=auteur, par_ia=False, action="accord du vendeur à redemander",
                               objet=f"Annonce {annonce.pk}", detail=quoi[:200])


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
    return manques


def message_d_accord(annonce, agent=None, maintenant=None):
    """Ce que le vendeur reçoit : son annonce telle qu'elle paraîtra, et ce qui se passe ensuite."""
    maison = annonce.mandat.maison
    if avant_l_accord(annonce) or accord_valable(annonce):
        return ""
    nombre = maison.photos.count()
    return "\n\n".join([
        pieces._salut(maison),
        "Voici l’annonce de votre maison, telle qu’elle paraîtra. Rien n’est diffusé sans votre accord.",
        f"{annonce.titre}\n{_milliers(annonce.prix_affiche)} € (honoraires à la charge du vendeur, compris dans ce prix)",
        annonce.texte,
        f"Avec {nombre} photos, que je vous envoie en pièces jointes dans l’ordre où elles paraîtront, et les "
        "mentions obligatoires (performance énergétique, risques).",
        "Si tout vous convient, répondez simplement « d’accord » à ce message. Sinon, dites-moi ce qu’il faut "
        "changer : un mot, une photo à retirer, un détail à ne pas montrer.",
        f"Ensuite : pendant {AVANT_PREMIERE_JOURS} jours, l’annonce est montrée d’abord aux acheteurs déjà inscrits "
        "chez nous, puis elle est mise en ligne. Je vous préviens à chaque étape.",
        pieces._signature(agent)])


def noter_l_envoi(annonce, auteur, maintenant=None):
    if avant_l_accord(annonce):
        raise ValidationError("L’annonce n’est pas prête à être montrée au vendeur.")
    annonce.envoyee_au_vendeur_le = maintenant or timezone.now()
    annonce.save(update_fields=["envoyee_au_vendeur_le"])


@transaction.atomic
def noter_l_accord(annonce, auteur, comment, maintenant=None):
    """Le vendeur a dit oui, par écrit : on garde quand, comment, et sur quelle version exactement."""
    pieces._verrouiller(annonce.mandat.maison)
    manques = avant_l_accord(annonce)
    if manques:
        raise ValidationError("Avant l’accord du vendeur, il manque : " + pieces._liste(manques) + ".")
    comment = " ".join(comment.replace("\x00", "").split())[:120]
    if not comment:
        raise ValidationError("Notez comment le vendeur a donné son accord : « par SMS », « par courriel »…")
    annonce.validee_par_le_vendeur_le, annonce.accord_comment = maintenant or timezone.now(), comment
    annonce.empreinte_validee = empreinte(annonce)
    annonce.save(update_fields=["validee_par_le_vendeur_le", "accord_comment", "empreinte_validee"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="annonce validée par le vendeur",
                           objet=f"Annonce {annonce.pk}", detail=comment)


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


def acheteurs_en_avant_premiere(annonce):
    """Les acheteurs déjà inscrits dont le budget permet cette maison : ils la voient avant tout le monde."""
    prix = annonce.prix_affiche or 0
    actifs = Recherche.objects.exclude(etat__in=(Recherche.Etat.A_ACHETE, Recherche.Etat.DESINSCRIT)).select_related("personne")
    return [r for r in actifs if r.budget_max is None or r.budget_max >= prix * 0.95]


def _verrou(annonce, maintenant):
    if annonce.validee_par_le_vendeur_le and not accord_valable(annonce):
        raise ValidationError("L’annonce ne peut pas partir : elle a changé depuis l’accord du vendeur, il doit la revoir.")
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
    _verrou(annonce, maintenant)
    etats.changer_etat(annonce, Annonce.Etat.AVANT_PREMIERE, auteur)
    annonce.avant_premiere_le = maintenant
    annonce.save(update_fields=["avant_premiere_le"])
    jour = pieces._jour_ouvre(timezone.localdate(maintenant) + timedelta(days=AVANT_PREMIERE_JOURS))
    Tache.objects.create(titre="Mettre l’annonce en ligne"[:200], maison=annonce.mandat.maison,
                         responsable=annonce.mandat.maison.responsable or auteur,
                         pour_le=timezone.make_aware(datetime.combine(jour, time(9, 0))))
    return annonce


@transaction.atomic
def mettre_en_ligne(annonce, auteur, maintenant=None):
    maintenant = maintenant or timezone.now()
    pieces._verrouiller(annonce.mandat.maison)
    annonce.refresh_from_db()
    _verrou(annonce, maintenant)
    etats.changer_etat(annonce, Annonce.Etat.EN_LIGNE, auteur)
    if not annonce.en_ligne_le:
        annonce.en_ligne_le = maintenant
        annonce.save(update_fields=["en_ligne_le"])
    annonce.mandat.maison.taches.filter(faite_le__isnull=True, titre="Mettre l’annonce en ligne").update(faite_le=maintenant)
    return annonce


@transaction.atomic
def suspendre(annonce, auteur, motif):
    etats.changer_etat(annonce, Annonce.Etat.SUSPENDUE, auteur, motif.replace("\x00", "")[:200])
    Tache.objects.create(titre="Annonce suspendue : la retirer des sites où elle est parue", maison=annonce.mandat.maison,
                         responsable=annonce.mandat.maison.responsable or auteur, pour_le=timezone.now())


@transaction.atomic
def retirer(annonce, auteur, motif):
    etats.changer_etat(annonce, Annonce.Etat.RETIREE, auteur, motif.replace("\x00", "")[:200])
    annonce.parutions.filter(retiree_le__isnull=True).update(retiree_le=timezone.localdate())


@transaction.atomic
def noter_une_parution(annonce, auteur, site, lien="", maintenant=None):
    """Mise en ligne à la main : on note où l'annonce est parue, quand, à quel prix, avec son lien."""
    if annonce.etat != Annonce.Etat.EN_LIGNE:
        raise ValidationError("Notez une parution une fois l’annonce en ligne.")
    site = " ".join(site.replace("\x00", "").split())[:60]
    lien = lien.replace("\x00", "").strip()
    if not site:
        raise ValidationError("Sur quel site l’annonce est-elle parue ?")
    if lien and not (lien.startswith("https://") and len(lien) <= 200 and " " not in lien):
        raise ValidationError("Le lien doit commencer par https:// (copiez-le depuis la page de l’annonce).")
    if annonce.parutions.filter(site__iexact=site, retiree_le__isnull=True).exists():
        raise ValidationError("Cette parution est déjà notée.")
    return Parution.objects.create(annonce=annonce, site=site, lien=lien, parue_le=timezone.localdate(maintenant),
                                   prix_affiche=annonce.prix_affiche)


def retirer_une_parution(annonce, parution_pk, maintenant=None):
    trouvee = annonce.parutions.filter(pk=parution_pk, retiree_le__isnull=True).first()
    if trouvee is None:
        raise ValidationError("Cette parution est déjà retirée.")
    trouvee.retiree_le = timezone.localdate(maintenant)
    trouvee.save(update_fields=["retiree_le"])


def message_en_ligne(annonce, agent=None):
    """Le vendeur apprend que son annonce est partie, où, et ce qu'il va recevoir ensuite."""
    if annonce.etat not in (Annonce.Etat.AVANT_PREMIERE, Annonce.Etat.EN_LIGNE):
        return ""
    maison = annonce.mandat.maison
    if annonce.etat == Annonce.Etat.AVANT_PREMIERE:
        nombre = len(acheteurs_en_avant_premiere(annonce))
        corps = ("Votre annonce est prête. Pendant trois jours, je la présente d’abord aux acheteurs déjà inscrits chez "
                 "nous" + (f" ({nombre} correspond{'ent' if nombre > 1 else ''} à votre maison)" if nombre else "")
                 + ". Elle sera ensuite mise en ligne, et je vous envoie les liens ce jour-là.")
    else:
        liens = [f"• {p.site}" + (f" : {p.lien}" if p.lien else "") for p in annonce.parutions.filter(retiree_le__isnull=True)]
        corps = "Votre annonce est en ligne." + ("\n" + "\n".join(liens) if liens else "")
        corps += ("\n\nChaque demande de visite passe par moi : je vérifie le projet et le financement de l’acheteur "
                  "avant de vous proposer un créneau. Vous recevrez un compte rendu chaque semaine.")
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
