"""L'état des lieux pièce par pièce, dans le constat de la maison : les pièces réelles, leurs éléments, leur état.

C'est un constat visuel fait par l'agent, pas une expertise : ce qui se voit reçoit un état, ce qui est technique
reçoit seulement « rien de visible » ou « défaut visible », un équipement « fonctionne » ou non. Rien ici ne vient
de la location : ni vétusté, ni propreté, ni chiffrage."""

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Constat, ElementConstat, PieceConstat

PIECES_MAXIMUM = 60
ELEMENTS_MAXIMUM = 20  # par pièce

VISIBLE, TECHNIQUE, EQUIPEMENT, DECLARATION = "visible", "technique", "equipement", "declaration"
ABSENT = "absent"  # « il n'y en a pas » : ne s'imprime pas, et ne laisse pas l'élément sans réponse
ECHELLES = {
    VISIBLE: (("tres_bon", "Très bon état"), ("bon", "Bon état"), ("usage", "État d’usage"),
              ("a_reprendre", "Abîmé, à signaler"), ("non_vu", "Non vu")),
    TECHNIQUE: (("rien", "Rien de visible"), ("defaut", "Défaut visible"), ("non_accessible", "Non accessible"),
                ("non_verifie", "Non vérifié"), (ABSENT, "Il n’y en a pas")),
    EQUIPEMENT: (("fonctionne", "Mis en marche ce jour"), ("hs", "Ne fonctionne pas"), ("non_essaye", "Non essayé"),
                 ("declare", "Selon le vendeur"), (ABSENT, "Il n’y en a pas")),
    # Ce qui ne se voit ni ne s'essaie (raccordement à l'égout, débroussaillement) : on écrit d'où vient l'information.
    DECLARATION: (("declare", "Selon le vendeur"), ("justifie", "Justificatif vu"), ("non_verifie", "Non vérifié")),
}
COURTS = {"tres_bon": "Très bon", "bon": "Bon", "usage": "D’usage", "a_reprendre": "Abîmé", "fonctionne": "Marche",
          "hs": "Panne", "non_essaye": "Pas essayé", "declare": "Déclaré", ABSENT: "Il n’y en a pas"}
A_PART = {"non_vu", ABSENT}  # ces réponses se tiennent à l'écart des états, en haut à droite de l'élément  # sur les boutons ; le rapport écrit l'état entier
LIBELLES = {cle: nom for echelle in ECHELLES.values() for cle, nom in echelle}
A_SIGNALER = {"a_reprendre", "defaut", "hs"}  # une remarque, et une photo dans la pièce
A_EXPLIQUER = A_SIGNALER | {"non_accessible", "declare", "justifie"}  # une remarque au moins : ce qu'on voit, ou ce qu'il dit
# Dans ces pièces, « rien à signaler » d'un geste ne suffit pas : chaque point technique reçoit sa réponse.
EXIGEANTES = {"toiture", "assainissement", "technique", "piscine", "combles"}

_V, _T, _E, _D = VISIBLE, TECHNIQUE, EQUIPEMENT, DECLARATION
FAMILLES = {
    "vie": (("Sol", _V), ("Murs et plafond", _V), ("Fenêtres et baies", _V), ("Volets", _V),
            ("Volets roulants et stores motorisés", _E), ("Portes", _V), ("Chauffage", _E),
            ("Climatisation réversible", _E), ("Prises et éclairage", _T), ("Cheminée ou poêle", _T)),
    "cuisine": (("Sol", _V), ("Murs et crédence", _V), ("Plafond", _V), ("Meubles et plan de travail", _V),
                ("Évier et robinetterie", _E), ("Électroménager encastré", _E), ("Hotte", _E),
                ("Fenêtres et volets", _V), ("Prises", _T)),
    "chambre": (("Sol", _V), ("Murs", _V), ("Plafond", _V), ("Fenêtres", _V), ("Volets", _V), ("Porte", _V),
                ("Placards ou dressing", _V), ("Chauffage", _E), ("Climatisation réversible", _E)),
    "bains": (("Sol", _V), ("Murs et faïence", _V), ("Plafond", _V), ("Douche ou baignoire", _V),
              ("Vasque et meuble", _V), ("Robinetterie", _E), ("Joints et traces d’humidité", _T),
              ("Ventilation", _E), ("Sèche-serviettes", _E)),
    "wc": (("Sol", _V), ("Murs", _V), ("Cuvette et chasse", _E), ("Lave-mains", _E), ("Ventilation", _E)),
    "passage": (("Sol et marches", _V), ("Murs", _V), ("Plafond", _V), ("Rampe et garde-corps", _V),
                ("Éclairage", _T)),
    "combles": (("Accès", _V), ("Plancher", _V), ("Isolation visible", _T), ("Charpente visible", _T),
                ("Traces d’infiltration", _T)),
    "cave": (("Sol", _V), ("Murs", _V), ("Traces d’humidité", _T), ("Ventilation", _T), ("Porte", _V)),
    "technique": (("Chaudière ou pompe à chaleur", _E), ("Ballon d’eau chaude", _E), ("Tableau électrique", _T),
                  ("Adoucisseur", _E), ("Cuve fioul ou gaz", _T), ("Ventilation", _T), ("Alarme", _E)),
    "garage": (("Sol", _V), ("Murs", _V), ("Porte et motorisation", _E), ("Électricité", _T),
               ("Borne de recharge", _E)),
    "toiture": (("Couverture", _T), ("Gouttières et descentes", _T), ("Souches de cheminée", _T), ("Enduit", _V),
                ("Fissures visibles", _T), ("Génoises et débords", _T), ("Panneaux et chauffe-eau solaires", _T)),
    "acces": (("Portail et motorisation", _E), ("Portillon", _V), ("Interphone ou visiophone", _E), ("Allée", _V),
              ("Éclairage extérieur", _E), ("Boîte aux lettres", _V)),
    "terrasse": (("Revêtement", _V), ("Garde-corps", _V), ("Pergola ou store", _V), ("Évacuation des eaux", _T),
                 ("Éclairage et prises", _T)),
    "piscine": (("Bassin et revêtement", _V), ("Margelles et plage", _V), ("Filtration et pompe", _E),
                ("Traitement", _E), ("Chauffage", _E), ("Volet roulant ou couverture", _E), ("Robot", _E),
                ("Sécurité (alarme, barrière)", _T), ("Local", _V)),
    "jardin": (("Arrosage automatique", _E), ("Plantations et arbres", _V), ("Clôture et haies", _V),
               ("Murs de soutènement et restanques", _T), ("Abri", _V), ("Éclairage", _E), ("Débroussaillement", _D)),
    "assainissement": (("Raccordement (tout-à-l’égout ou fosse)", _D), ("Regards", _T)),
    "forage": (("Pompe", _E), ("Programmateur d’arrosage", _E)),
}
# clé, nom, moment de la visite, famille d'éléments, zone du constat où vont ses photos
TYPES = (
    ("acces", "Accès, portail, allée", "Arrivée", "acces", "menuiseries"),
    ("stationnement", "Stationnement, carport", "Arrivée", "garage", "annexes"),
    ("facades", "Façades et toiture", "Arrivée", "toiture", "facade"),
    ("entree", "Entrée", "Rez-de-chaussée", "vie", "entree"),
    ("sejour", "Séjour", "Rez-de-chaussée", "vie", "sejour"),
    ("salle_a_manger", "Salle à manger", "Rez-de-chaussée", "vie", "sejour"),
    ("cuisine", "Cuisine", "Rez-de-chaussée", "cuisine", "cuisine"),
    ("cellier", "Arrière-cuisine, cellier", "Rez-de-chaussée", "cave", "cuisine"),
    ("buanderie", "Buanderie", "Rez-de-chaussée", "cave", "annexes"),
    ("bureau", "Bureau", "Rez-de-chaussée", "vie", "chambres"),
    ("wc", "WC", "Rez-de-chaussée", "wc", "eau"),
    ("couloir", "Dégagement, couloir", "Rez-de-chaussée", "passage", "entree"),
    ("suite", "Suite parentale", "Rez-de-chaussée", "chambre", "chambres"),
    ("escalier", "Escalier, palier", "Étage", "passage", "entree"),
    ("chambre", "Chambre", "Étage", "chambre", "chambres"),
    ("salle_de_bains", "Salle de bains", "Étage", "bains", "eau"),
    ("salle_d_eau", "Salle d’eau", "Étage", "bains", "eau"),
    ("mezzanine", "Mezzanine, salle de jeux", "Étage", "vie", "sejour"),
    ("combles", "Combles, grenier", "Étage", "combles", "annexes"),
    ("cave", "Sous-sol, cave", "Niveau bas et annexes", "cave", "annexes"),
    ("local_technique", "Chaufferie, local technique", "Niveau bas et annexes", "technique", "technique"),
    ("garage", "Garage", "Niveau bas et annexes", "garage", "annexes"),
    ("atelier", "Atelier", "Niveau bas et annexes", "garage", "annexes"),
    ("dependance", "Dépendance, studio, pool house", "Niveau bas et annexes", "vie", "annexes"),
    ("terrasse", "Terrasse", "Extérieur", "terrasse", "jardin"),
    ("veranda", "Véranda, pergola", "Extérieur", "terrasse", "jardin"),
    ("cuisine_d_ete", "Cuisine d’été", "Extérieur", "cuisine", "jardin"),
    ("piscine", "Piscine", "Extérieur", "piscine", "piscine"),
    ("jardin", "Jardin, terrain", "Extérieur", "jardin", "jardin"),
    ("clotures", "Clôtures et limites", "Extérieur", "jardin", "jardin"),
    ("assainissement", "Assainissement", "Extérieur", "assainissement", "assainissement"),
    ("forage", "Forage, puits, arrosage", "Extérieur", "forage", "assainissement"),
)
PAR_CLE = {t[0]: t for t in TYPES}
# Une maison familiale, dans l'ordre d'une visite : proposée d'un geste, puis l'agent ajoute ou retire.
MAISON_TYPE = ("acces", "facades", "entree", "sejour", "cuisine", "wc", "chambre", "chambre", "chambre",
               "salle_de_bains", "local_technique", "garage", "terrasse", "jardin", "assainissement")


def _ouvert(constat):
    """Le constat tel qu'il est maintenant, verrouillé : un constat scellé ne change plus."""
    constat = Constat.objects.select_for_update().get(pk=constat.pk)
    if constat.scelle_le:
        raise ValidationError("Ce constat est scellé : il ne change plus.")
    return constat


def _propre(texte, longueur):
    return " ".join(str(texte or "").split())[:longueur]


def groupes():
    """Les types de pièces, rangés par moment de la visite, pour le choix à l'écran."""
    rangs = {}
    for cle, nom, moment, _, _ in TYPES:
        rangs.setdefault(moment, []).append((cle, nom))
    return list(rangs.items())


def _nom_libre(constat, nom):
    """« Chambre », puis « Chambre 2 », « Chambre 3 » : deux pièces ne portent jamais le même nom."""
    pris = set(constat.pieces.values_list("nom", flat=True))
    if nom not in pris:
        return nom
    numero = 2
    while f"{nom} {numero}" in pris:
        numero += 1
    return f"{nom} {numero}"


def _creer(constat, genre, nom=""):
    if genre not in PAR_CLE:
        raise ValidationError("Ce type de pièce n’existe pas.")
    if constat.pieces.count() >= PIECES_MAXIMUM:
        raise ValidationError(f"Un constat compte {PIECES_MAXIMUM} pièces au plus.")
    _, defaut, _, famille, _ = PAR_CLE[genre]
    dernier = constat.pieces.order_by("-rang").values_list("rang", flat=True).first() or 0
    piece = PieceConstat.objects.create(constat=constat, genre=genre, rang=dernier + 1,
                                        nom=_nom_libre(constat, _propre(nom, 60) or defaut.split(",")[0]))
    ElementConstat.objects.bulk_create([ElementConstat(piece=piece, nom=element, echelle=echelle, rang=rang)
                                        for rang, (element, echelle) in enumerate(FAMILLES[famille], 1)])
    return piece


@transaction.atomic
def ajouter(constat, genre, nom=""):
    return _creer(_ouvert(constat), genre, nom)


@transaction.atomic
def proposer(constat):
    """Les pièces d'une maison familiale, d'un geste, quand le constat n'en a encore aucune."""
    constat = _ouvert(constat)
    if constat.pieces.exists():
        raise ValidationError("Ce constat a déjà ses pièces : ajoutez celles qui manquent.")
    genres = MAISON_TYPE + (("piscine",) if constat.maison.piscine else ())
    return [_creer(constat, genre) for genre in genres]


def _la_piece(constat, piece_pk):
    piece = constat.pieces.filter(pk=piece_pk).first()
    if piece is None:
        raise ValidationError("Cette pièce n’est pas dans ce constat.")
    return piece


@transaction.atomic
def renommer(constat, piece_pk, nom):
    constat = _ouvert(constat)
    piece, nom = _la_piece(constat, piece_pk), _propre(nom, 60)
    if not nom:
        raise ValidationError("Donnez un nom à la pièce.")
    if nom != piece.nom:
        if signales_avant(piece):  # le nom est celui sous lequel le défaut a été signé
            raise ValidationError(f"{piece.nom} porte un point signalé au constat précédent : elle garde son nom.")
        if constat.pieces.filter(nom=nom).exists():
            raise ValidationError("Une autre pièce porte déjà ce nom.")
        piece.nom = nom
        piece.save(update_fields=["nom"])
    return piece


@transaction.atomic
def dupliquer(constat, piece_pk):
    """Une chambre de plus, avec les mêmes éléments : ses états restent à dire, ce n'est pas la même pièce."""
    constat = _ouvert(constat)
    modele = _la_piece(constat, piece_pk)
    if constat.pieces.count() >= PIECES_MAXIMUM:
        raise ValidationError(f"Un constat compte {PIECES_MAXIMUM} pièces au plus.")
    base = modele.nom.rstrip("0123456789 ") or modele.nom
    piece = PieceConstat.objects.create(constat=constat, genre=modele.genre, nom=_nom_libre(constat, base),
                                        rang=(constat.pieces.order_by("-rang").first().rang + 1))
    ElementConstat.objects.bulk_create([ElementConstat(piece=piece, nom=e.nom, echelle=e.echelle, rang=e.rang)
                                        for e in modele.elements.all()])
    return piece  # une pièce de plus : elle ne reprend aucune pièce du constat précédent


@transaction.atomic
def retirer(constat, piece_pk):
    """Retire une pièce ajoutée par erreur. Ses photos restent dans le constat, dans leur zone."""
    constat = _ouvert(constat)
    piece = _la_piece(constat, piece_pk)
    if signales_avant(piece):
        raise ValidationError(f"{piece.nom} porte un point signalé au constat précédent : elle ne se retire pas. "
                              "Si vous ne pouvez pas la voir, dites-le avec le motif.")
    piece.vues.update(piece=None)
    piece.elements.all().delete()
    piece.delete()


@transaction.atomic
def ajouter_un_element(constat, piece_pk, nom, echelle=VISIBLE):
    constat = _ouvert(constat)
    piece, nom = _la_piece(constat, piece_pk), _propre(nom, 60)
    if not nom:
        raise ValidationError("Dites quel élément ajouter.")
    if echelle not in ECHELLES:
        echelle = VISIBLE
    if piece.elements.count() >= ELEMENTS_MAXIMUM:
        raise ValidationError(f"Une pièce compte {ELEMENTS_MAXIMUM} éléments au plus.")
    if piece.elements.filter(nom__iexact=nom).exists():
        raise ValidationError("Cet élément est déjà dans la pièce.")
    rang = (piece.elements.order_by("-rang").values_list("rang", flat=True).first() or 0) + 1
    if piece.inchangee:  # un élément de plus : la pièce n'est plus « comme la dernière fois »
        piece.inchangee = False
        piece.save(update_fields=["inchangee"])
    return ElementConstat.objects.create(piece=piece, nom=nom, echelle=echelle, rang=rang)


@transaction.atomic
def regler(constat, piece_pk, etats=None, remarques=None, rien=None, non_vue=None, note=None, strict=True):
    """Enregistre ce que l'agent a vu dans la pièce. `etats` et `remarques` : numéro de l'élément -> valeur.
    « Rien à signaler » vaut pour toute la pièce ; un élément à signaler demande sa remarque. `strict=False` : un
    enregistrement en cours de saisie, qui garde tout sans rien exiger (le scellé, lui, exigera)."""
    constat = _ouvert(constat)
    piece = _la_piece(constat, piece_pk)
    etats, remarques = etats or {}, remarques or {}
    rien = piece.rien if rien is None else bool(rien)
    non_vue = piece.non_vue if non_vue is None else _propre(non_vue, 120)
    note = piece.note if note is None else _propre(note, 300)
    elements = list(piece.elements.all())
    connus = signales_avant(piece) if strict else {}
    for element in elements:
        etat = str(etats.get(element.pk, element.etat) or "")
        if etat and etat not in dict(ECHELLES.get(element.echelle, ())):
            raise ValidationError(f"« {element.nom} » : cet état n’existe pas.")
        remarque = _propre(remarques.get(element.pk, element.remarque), 200)
        if strict and etat in A_EXPLIQUER and not remarque:
            quoi = {"declare": "écrivez ce que dit le vendeur", "justifie": "écrivez quel justificatif, et sa date"}.get(
                etat, "dites en quelques mots ce que vous voyez, et où")
            raise ValidationError(f"« {element.nom} » : {quoi}.")
        if etat not in SANS_REPONSE and etat not in A_SIGNALER and element.nom in connus and not remarque:
            # un défaut connu qui disparaît : c'est la ligne que l'acheteur lira
            raise ValidationError(f"« {element.nom} » était signalé au dernier constat : dites ce qui a été fait "
                                  "(réparé, remplacé, par qui).")
        element.etat, element.remarque = etat, remarque
    if rien and any(e.etat in A_SIGNALER for e in elements):
        if strict and not piece.rien:
            raise ValidationError("Un élément est à signaler : la pièce ne peut pas être « rien de visible à signaler ».")
        rien = False
    if non_vue and any(e.etat or e.remarque for e in elements):
        if non_vue != piece.non_vue:
            raise ValidationError("Des éléments sont décrits : la pièce a donc été vue. Effacez-les, ou enregistrez-la.")
        non_vue = ""  # un état dit dans une pièce notée « pas vue » : elle a été vue, le motif tombe
    if rien and not piece.rien and strict:
        muets = _techniques_muets(piece, elements) + a_redire(piece, elements)
        if muets:
            raise ValidationError("Ici, un geste ne suffit pas. Répondez pour : " + ", ".join(muets).lower() + ".")
    for element in elements:
        element.save(update_fields=["etat", "remarque"])
    piece.rien, piece.non_vue, piece.note = rien and not non_vue, non_vue, note
    if non_vue or rien or any(e.etat or e.remarque for e in elements):
        piece.inchangee = False  # la pièce est décrite ce jour : elle n'est plus « comme la dernière fois »
    piece.save(update_fields=["rien", "non_vue", "note", "inchangee"])
    return piece


BLOQUE = ("a_faire", "photo", "remarque", "technique")  # ces situations empêchent de sceller


def exigeante(piece):
    return piece.genre in PAR_CLE and PAR_CLE[piece.genre][3] in EXIGEANTES


def _techniques_muets(piece, elements):
    """Dans une pièce exigeante (toiture, chaufferie, piscine…), ce qui ne se juge pas d'un coup d'œil et reste sans
    réponse : points techniques, équipements, déclarations. « Il n'y en a pas » ou « non essayé » sont des réponses."""
    if exigeante(piece):
        return [e.nom for e in elements if e.echelle != VISIBLE and not e.etat]
    return [e.nom for e in elements if e.echelle == DECLARATION and not e.etat]  # partout, une déclaration se dit


def decrite(piece):
    """La même pièce telle qu'elle a été décrite pour la dernière fois, en remontant les constats « inchangée »."""
    for _ in range(20):
        piece = piece.reprise_de
        if piece is None or not piece.inchangee:
            return piece
    return None


def derniere(piece):
    """Le dernier vrai relevé de la même pièce : on remonte les constats « inchangée » et « pas vue »."""
    for _ in range(40):
        piece = piece.reprise_de
        if piece is None or not (piece.inchangee or piece.non_vue):
            return piece
    return None


SANS_REPONSE = {"", "non_vu", "non_accessible", "non_verifie", "non_essaye"}


def signales_avant(piece):
    """Les défauts connus de la pièce : pour chaque élément, sa dernière vraie réponse, en remontant les constats
    tant que la pièce était « inchangée » ou « pas vue », ou l'élément « non vu ». Un défaut ne s'efface donc pas
    parce qu'un jour on n'a pas pu le regarder."""
    connus, clos = {}, set()
    for _ in range(200):
        piece = piece.reprise_de
        if piece is None:
            break
        if piece.inchangee or piece.non_vue:
            continue
        for element in piece.elements.all():
            if element.nom in clos:
                continue
            if element.etat in SANS_REPONSE:
                if piece.rien and not element.etat:  # « rien à signaler » ce jour-là : ce qui n'était pas dit était sain
                    clos.add(element.nom)
                continue
            clos.add(element.nom)
            if element.etat in A_SIGNALER:
                connus[element.nom] = element
    return connus


def repares_sans_mot(piece, elements):
    """Un défaut connu qui n'est plus signalé ce jour, sans un mot sur ce qui a été fait."""
    connus = signales_avant(piece) if piece.reprise_de_id else {}
    return [e.nom for e in elements
            if e.nom in connus and e.etat not in SANS_REPONSE and e.etat not in A_SIGNALER and not e.remarque]


def a_redire(piece, elements):
    """Dans un constat suivant, les éléments signalés la dernière fois et restés sans réponse ce jour : un défaut
    connu ne disparaît pas parce qu'on n'en dit rien."""
    signales = signales_avant(piece) if piece.reprise_de_id else {}
    return [e.nom for e in elements if e.nom in signales and not e.etat]


def situation(piece, elements=None, vues=None, du_jour=None, acte=None):
    """Où en est une pièce : (clé, phrase). Les situations de BLOQUE empêchent de sceller.
    `du_jour` : le nombre de photos de la pièce qui ne figuraient dans aucun constat précédent."""
    elements = list(piece.elements.all()) if elements is None else elements
    vues = piece.vues.count() if vues is None else vues
    acte = piece.constat.moment == "acte" if acte is None else acte
    signales = [e for e in elements if e.etat in A_SIGNALER]
    if piece.non_vue:
        return "non_vue", "Pas pu la voir : " + piece.non_vue
    muets = [e for e in elements if e.etat in A_EXPLIQUER and not e.remarque]
    if muets:
        return "remarque", f"Une remarque manque : {muets[0].nom.lower()}"
    if signales and not vues:
        return "photo", "Une photo du point à signaler manque"
    if piece.inchangee:
        if acte and exigeante(piece):
            return "technique", "À décrire de nouveau avant l’acte"
        if not (photos_du_jour(piece) if du_jour is None else du_jour):
            return "photo", "Une photo du jour manque"
        return "inchangee", "Inchangé"
    dits = sum(1 for e in elements if e.etat or e.remarque)
    sans_mot = repares_sans_mot(piece, elements)
    if sans_mot:
        return "remarque", "Dire ce qui a été fait : " + ", ".join(sans_mot).lower()
    if piece.rien or dits:
        sans_reponse = _techniques_muets(piece, elements)
        sans_reponse += [nom for nom in a_redire(piece, elements) if nom not in sans_reponse]
        if sans_reponse:
            return "technique", "Reste à dire : " + ", ".join(sans_reponse).lower()
    if signales:
        return "signale", f"{len(signales)} point{'s' if len(signales) > 1 else ''} à signaler"
    if piece.rien:
        return "rien", "Rien de visible à signaler"
    if dits:
        return "dite", f"{dits} élément{'s' if dits > 1 else ''} sur {len(elements)} décrit{'s' if dits > 1 else ''}"
    return "a_faire", "À faire"


def photos_du_jour(piece):
    """Les photos de la pièce prises pour ce constat : un fichier déjà déposé dans un constat d'avant ne compte pas."""
    from .models import VueConstat
    deja = set(VueConstat.objects.filter(constat__maison_id=piece.constat.maison_id, constat_id__lt=piece.constat_id)
               .values_list("empreinte", flat=True))
    return sum(1 for v in piece.vues.all() if v.empreinte not in deja)


def pieces(constat):
    """Les pièces du constat, dans l'ordre de la visite, chacune avec ses éléments, ses vues et sa situation."""
    lignes = []
    for piece in constat.pieces.prefetch_related("elements", "vues"):
        elements, vues = list(piece.elements.all()), list(piece.vues.all())
        for element in elements:
            element.choix = [{"cle": cle, "nom": COURTS.get(cle, nom), "dire": cle in A_EXPLIQUER,
                              "signale": cle in A_SIGNALER, "a_part": cle in A_PART}
                             for cle, nom in ECHELLES.get(element.echelle, ECHELLES[VISIBLE])]
            element.libelle = LIBELLES.get(element.etat, "")
            element.a_signaler = element.etat in A_SIGNALER
            element.a_expliquer = element.etat in A_EXPLIQUER
        cle, phrase = situation(piece, elements, len(vues), acte=constat.moment == "acte")
        lignes.append({"piece": piece, "elements": elements, "vues": vues, "situation": cle, "phrase": phrase,
                       "zone": PAR_CLE[piece.genre][4] if piece.genre in PAR_CLE else "sejour",
                       "exigeante": exigeante(piece),
                       # la maison n'a rien de ce que la pièce propose : cela s'écrit, plutôt qu'un titre nu
                       "vide": bool(elements) and all(e.etat == ABSENT and not e.remarque for e in elements),
                       "signales": [e for e in elements if e.a_signaler],
                       # ce qui s'imprime : un état dit (sauf « il n'y en a pas »), ou une remarque écrite seule
                       "decrits": [e for e in elements if (e.etat and e.etat != ABSENT) or e.remarque]})
    return lignes


def manques(constat):
    """Ce qui, dans les pièces, empêche de sceller : (texte, adresse de la pièce)."""
    return [(f"{ligne['piece'].nom} : {ligne['phrase'].lower()}", ligne["piece"].pk)
            for ligne in pieces(constat) if ligne["situation"] in BLOQUE]


def resume(constat):
    lignes = pieces(constat)
    return {"nombre": len(lignes), "a_faire": sum(1 for p in lignes if p["situation"] in BLOQUE),
            "signales": sum(len(p["signales"]) for p in lignes)}


def lignes_d_empreinte(constat):
    """Ce que le scellé protège des pièces : leur nom, leur situation, chaque élément, les vues qui s'y rattachent."""
    lignes = []
    par_pk = lambda objets: sorted(objets, key=lambda o: o.pk)  # noqa: E731 (trié ici : un tri en base relirait tout)
    for piece in par_pk(constat.pieces.prefetch_related("elements", "vues")):
        marque = str(int(piece.rien)) + ("i" if piece.inchangee else "") + (f"r{piece.reprise_de_id}" if piece.reprise_de_id else "")
        lignes.append("|".join(("pièce", str(piece.pk), piece.genre, piece.nom, str(piece.rang), marque,
                                piece.non_vue, piece.note, ",".join(str(v.pk) for v in par_pk(piece.vues.all())))))
        lignes += ["|".join(("élément", str(e.pk), str(piece.pk), e.nom, e.echelle, e.etat, e.remarque))
                   for e in par_pk(piece.elements.all())]
    return lignes


def photographier(constat, auteur, piece_pk, fichiers):
    """Des photos prises dans une pièce : elles vont dans la zone du constat qui lui correspond, avec son nom pour lieu."""
    from . import constats
    piece = _la_piece(constat, piece_pk)
    zone = PAR_CLE[piece.genre][4] if piece.genre in PAR_CLE else "sejour"
    fichiers = [f for f in fichiers if f]
    with transaction.atomic():
        constat = _ouvert(constat)
        deja = []  # une photo déjà déposée par la liste des zones : elle se rattache à la pièce, sans doublon
        for fichier in fichiers[:20]:
            try:
                empreinte = constats._genre(fichier)[1]
            except ValidationError:
                continue  # le dépôt ci-dessous dira ce qui ne va pas
            deja += list(constat.vues.filter(empreinte=empreinte, piece__isnull=True)[:1])
        vues = (constats.ajouter(constat, auteur, zone, fichiers) if len(deja) < len(fichiers) or not fichiers else []) + deja
        for vue in vues:
            vue.piece, vue.legende = piece, vue.legende or piece.nom[:60]
            vue.save(update_fields=["piece", "legende"])
    return vues


def voisines(constat, piece):
    """La pièce d'avant et celle d'après, dans l'ordre de la visite."""
    toutes = list(constat.pieces.all())
    rang = next((i for i, p in enumerate(toutes) if p.pk == piece.pk), 0)
    return (toutes[rang - 1] if rang else None, toutes[rang + 1] if rang + 1 < len(toutes) else None, rang + 1, len(toutes))
