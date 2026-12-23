"""Compteurs, clés, signatures sur l'écran et comparaison entre deux constats de la même maison."""

import hashlib
import json
import re
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import pieces_constat
from .models import CleConstat, Constat, ElementConstat, Journal, PieceConstat, ReleveConstat, SignatureConstat
from .pieces_constat import _ouvert, _propre

# clé, nom, ce que dit le numéro, les index à lire, unité
COMPTEURS = (
    ("electricite", "Électricité", "Point de livraison (14 chiffres, sur la facture)", ("Heures pleines, ou index unique", "Heures creuses"), "kWh"),
    ("gaz", "Gaz de ville", "Numéro du compteur", ("Index",), "m³"),
    ("eau", "Eau", "Numéro du compteur", ("Index",), "m³"),
    ("eau_brute", "Eau brute (Canal de Provence)", "Numéro du compteur", ("Index",), "m³"),
    ("cuve", "Cuve de fioul ou de gaz", "", ("Niveau lu à la jauge",), ""),
    ("photovoltaique", "Panneaux photovoltaïques", "Numéro du compteur de production", ("Index de production",), "kWh"),
    ("fosse", "Fosse", "", ("Dernière vidange, dite par le vendeur",), ""),
)
PAR_COMPTEUR = {c[0]: c for c in COMPTEURS}
GENRES_DE_CLES = (("cle", "Clé", "Clés"), ("telecommande", "Télécommande", "Télécommandes"), ("badge", "Badge", "Badges"))
PORTEES = {  # dit à la personne au moment où elle signe (projets)
    "agent": "",
    "vendeur": "Vous confirmez ce qui se voyait ce jour-là, rien de plus. Vous pourrez tout relire au calme dans votre "
               "espace et signaler une erreur, même après avoir signé.",
    "acquereur": "Vous confirmez ce que vous avez vu ce jour-là, rien de plus. Ce constat ne remplace ni les diagnostics, "
                 "ni votre propre visite.",
}
ROLES = {"agent": "L’agent", "vendeur": "Le vendeur", "acquereur": "L’acquéreur"}
# Projets de phrases : à faire relire avant le premier client.
PHRASES = {
    "agent": "Constat visuel établi par mes soins à la date indiquée.",
    "vendeur": "Je confirme que ce constat décrit ma maison telle qu’elle était ce jour-là.",
    "acquereur": "J’ai visité la maison ce jour ; le constat correspond à ce que j’ai vu, sous les réserves écrites ici.",
}
_CODE = re.compile(r"(?:\d[ .\-]?){4,}")  # quatre chiffres ou plus, même espacés : sans doute un code
REPENTIR = timedelta(minutes=10)


@transaction.atomic
def relever(constat, genre, emplacement="", numero="", index="", index2=""):
    """Note ou corrige un compteur : un seul par genre."""
    constat = _ouvert(constat)
    if genre not in PAR_COMPTEUR:
        raise ValidationError("Choisissez le compteur.")
    index, index2, emplacement = _propre(index, 20), _propre(index2, 20), _propre(emplacement, 80)
    if _CODE.search(emplacement):
        raise ValidationError("N’écrivez jamais un code ici : seulement l’endroit où se trouve le compteur.")
    if index2 and len(PAR_COMPTEUR[genre][3]) < 2:
        index2 = ""
    releve, _ = ReleveConstat.objects.update_or_create(constat=constat, genre=genre, defaults={
        "emplacement": emplacement, "numero": _propre(numero, 40), "index": index, "index2": index2})
    return releve


@transaction.atomic
def retirer_un_releve(constat, releve_pk):
    _ouvert(constat).releves.filter(pk=releve_pk).delete()


@transaction.atomic
def ajouter_des_cles(constat, acces, genre, nombre, confiees):
    constat = _ouvert(constat)
    acces = _propre(acces, 60)
    if not acces:
        raise ValidationError("Dites quel accès : porte d’entrée, portail, garage…")
    if _CODE.search(acces):
        raise ValidationError("N’écrivez jamais un code ici : seulement le nom de l’accès.")
    if genre not in {g[0] for g in GENRES_DE_CLES}:
        raise ValidationError("Clé, télécommande ou badge ?")
    if not 1 <= nombre <= 20:
        raise ValidationError("Combien y en a-t-il ? De 1 à 20.")
    if not 0 <= confiees <= nombre:
        raise ValidationError("Vous ne pouvez pas en garder plus qu’il n’en existe.")
    if constat.trousseau.count() >= 20:
        raise ValidationError("Vingt lignes au plus.")
    return CleConstat.objects.create(constat=constat, acces=acces, genre=genre, nombre=nombre, confiees=confiees)


@transaction.atomic
def retirer_des_cles(constat, cle_pk):
    _ouvert(constat).trousseau.filter(pk=cle_pk).delete()


@transaction.atomic
def dire_le_moment(constat, moment):
    """Un constat suivant se fait avant le compromis ou avant l'acte ; le premier est celui du mandat."""
    constat = _ouvert(constat)
    if moment not in ("suivi", "compromis", "acte") or not constat.suite_de_id:
        raise ValidationError("Dites à quel moment de la vente ce constat est fait.")
    constat.moment = moment
    constat.save(update_fields=["moment"])
    if moment == "acte":  # avant l'acte, toiture, chaufferie, piscine, assainissement se décrivent de nouveau
        for piece in constat.pieces.filter(inchangee=True):
            if pieces_constat.exigeante(piece):
                piece.inchangee = False
                piece.save(update_fields=["inchangee"])


def releves(constat):
    lignes = []
    for releve in constat.releves.all():
        _, nom, quoi, index, unite = PAR_COMPTEUR.get(releve.genre, (releve.genre, releve.genre, "", ("Index",), ""))
        lignes.append({"releve": releve, "nom": nom, "quoi": quoi, "index": index, "unite": unite,
                       "sans_index": not releve.index})
    return lignes


def trousseau(constat):
    noms = {g[0]: (g[1], g[2]) for g in GENRES_DE_CLES}
    lignes = []
    for cle in constat.trousseau.all():
        un, plusieurs = noms.get(cle.genre, ("Clé", "Clés"))
        lignes.append({"cle": cle, "texte": f"{cle.nombre} {(plusieurs if cle.nombre > 1 else un).lower()}"})
    return lignes


def manques(constat):
    """Avant l'acte, chaque compteur noté doit avoir son index : c'est le jour où ils comptent."""
    if not constat.avant_l_acte:
        return []
    if not constat.releves.exists():
        return [("Relever les compteurs : c’est le jour où ils comptent", "compteurs")]
    sans = [l["nom"].lower() for l in releves(constat)
            if not l["releve"].index or (l["unite"] and not any(c.isdigit() for c in l["releve"].index))]
    return [("Index à lire : " + ", ".join(sans), "compteurs")] if sans else []


def lignes_d_empreinte(constat):
    lignes = ["|".join(("relevé", str(r.pk), r.genre, r.emplacement, r.numero, r.index, r.index2))
              for r in constat.releves.order_by("pk")]
    lignes += ["|".join(("clés", str(c.pk), c.acces, c.genre, str(c.nombre), str(c.confiees)))
               for c in constat.trousseau.order_by("pk")]
    if constat.suite_de_id or constat.moment != "mandat":  # le moment d'un constat suivant fait partie du scellé
        lignes.append("moment : " + constat.moment)
    return lignes


# ---- Le constat suivant : il repart des pièces du précédent, et dit ce qui a changé ----

def reprendre(constat, dernier):
    """Copie dans le constat suivant les pièces, les compteurs et les clés du précédent, sans leurs états ni index."""
    for piece in dernier.pieces.prefetch_related("elements"):
        copie = PieceConstat.objects.create(constat=constat, genre=piece.genre, nom=piece.nom, rang=piece.rang,
                                            reprise_de=piece)
        ElementConstat.objects.bulk_create([ElementConstat(piece=copie, nom=e.nom, echelle=e.echelle, rang=e.rang)
                                            for e in piece.elements.all()])
    ReleveConstat.objects.bulk_create([ReleveConstat(constat=constat, genre=r.genre, emplacement=r.emplacement,
                                                     numero=r.numero) for r in dernier.releves.all()])
    CleConstat.objects.bulk_create([CleConstat(constat=constat, acces=c.acces, genre=c.genre, nombre=c.nombre,
                                               confiees=c.confiees) for c in dernier.trousseau.all()])


@transaction.atomic
def inchangee(constat, piece_pk):
    """« Rien n'a changé depuis le constat précédent », pour une pièce revue ce jour : une photo du jour le montre."""
    constat = _ouvert(constat)
    if not constat.suite_de_id:
        raise ValidationError("Ce constat est le premier de la maison : il n’y a rien à quoi le comparer.")
    ligne = next((l for l in pieces_constat.pieces(constat) if l["piece"].pk == piece_pk), None)
    if ligne is None:
        raise ValidationError("Cette pièce n’est pas dans ce constat.")
    piece, avant = ligne["piece"], _decrite(ligne["piece"])
    if avant is None or avant.non_vue:  # jamais décrite : « rien n'a changé » ne voudrait rien dire
        raise ValidationError(f"{piece.nom} n’a pas été décrite au constat précédent : décrivez-la aujourd’hui, "
                              "ou dites pourquoi vous ne pouvez pas la voir.")
    if ligne["decrits"] or any(e.etat or e.remarque for e in ligne["elements"]):
        raise ValidationError(f"{piece.nom} : des éléments sont décrits ce jour. Enregistrez-les, ou effacez-les.")
    if constat.moment == "acte" and pieces_constat.exigeante(piece):
        raise ValidationError(f"{piece.nom} : avant l’acte, cette partie de la maison se décrit de nouveau. Chaque "
                              "équipement reçoit sa réponse du jour.")
    if {e.nom for e in ligne["elements"]} - {e.nom for e in avant.elements.all()}:
        raise ValidationError(f"{piece.nom} : un élément a été ajouté aujourd’hui. Décrivez-le.")
    if not pieces_constat.photos_du_jour(piece):
        raise ValidationError(f"{piece.nom} : prenez une photo de la pièce aujourd’hui, elle montre que vous l’avez revue.")
    piece.inchangee, piece.rien, piece.non_vue = True, False, ""
    piece.save(update_fields=["inchangee", "rien", "non_vue"])
    return piece


_decrite = pieces_constat.decrite


def _signale(etat):
    return etat in pieces_constat.A_SIGNALER


def ecarts(constat):
    """Ce qui diffère du constat précédent pour les points à signaler : (pièce, élément, avant, ce jour, remarque).
    Un « très bon » devenu « bon » n'est pas un écart : seul compte ce qui devient, ou cesse d'être, à signaler."""
    if not constat.suite_de_id:
        return []
    lignes, reprises = [], set()
    for piece in constat.pieces.prefetch_related("elements"):
        avant = _decrite(piece)
        if piece.reprise_de_id:
            reprises.add(piece.reprise_de_id)
        if piece.inchangee:
            continue
        if piece.non_vue:
            if avant is not None and not avant.non_vue:
                lignes.append((piece.nom, "", "Décrite", "Pas vue ce jour : " + piece.non_vue, ""))
            continue
        decrite = piece.rien or any(e.etat for e in piece.elements.all())
        if avant is None or avant.non_vue:
            if decrite:
                lignes.append((piece.nom, "", "Pas vue" if avant is not None else "Absente de la liste", "Décrite ce jour", ""))
            if avant is None:
                lignes += [(piece.nom, e.nom, "", pieces_constat.LIBELLES[e.etat], e.remarque)
                           for e in piece.elements.all() if _signale(e.etat)]
                continue
        pas_vue = avant.non_vue  # la comparaison se fait alors avec le dernier vrai relevé, s'il y en a un
        if pas_vue:
            avant = pieces_constat.derniere(piece)
        anciens = {e.nom: e for e in avant.elements.all()} if avant is not None else {}
        connus = pieces_constat.signales_avant(piece)
        for element in piece.elements.all():
            ancien = anciens.get(element.nom)
            etat_avant = ancien.etat if ancien else ""
            if etat_avant in pieces_constat.SANS_REPONSE and element.nom in connus:
                # pas revu la dernière fois : la comparaison se fait avec le défaut connu, daté
                connu = connus[element.nom]
                if element.etat and element.etat != connu.etat:
                    lignes.append((piece.nom, element.nom,
                                   f"{pieces_constat.LIBELLES.get(connu.etat, connu.etat)} le "
                                   f"{connu.piece.constat.scelle_le:%d/%m/%Y}, pas revu depuis",
                                   pieces_constat.LIBELLES.get(element.etat, element.etat), element.remarque))
                continue
            # « plus signalé » ne s'écrit jamais sans une réponse du jour sur l'élément
            if element.etat and element.etat != etat_avant and (_signale(element.etat) or _signale(etat_avant)):
                dit_avant = pieces_constat.LIBELLES.get(etat_avant) or "Rien de signalé"
                if pas_vue:  # jamais « rien de signalé » pour une pièce que personne n'avait vue
                    dit_avant = (f"{dit_avant} le {avant.constat.scelle_le:%d/%m/%Y}, pas vue depuis" if _signale(etat_avant)
                                 else "Pas vue au constat précédent")
                lignes.append((piece.nom, element.nom, dit_avant,
                               pieces_constat.LIBELLES.get(element.etat, element.etat), element.remarque))
    lignes += [(p.nom, "", "Dans la liste", "Retirée de la liste ce jour", "")
               for p in constat.suite_de.pieces.all() if p.pk not in reprises]
    return lignes


def pieces(constat):
    """Les pièces pour un rapport : une pièce « inchangée » reprend, datés, les éléments de son dernier relevé.
    Un défaut connu ne disparaît donc jamais d'un constat parce que la pièce n'a pas bougé."""
    lignes = pieces_constat.pieces(constat)
    for ligne in lignes:
        ligne["repris"], ligne["repris_le"] = [], None
        if ligne["piece"].inchangee:
            avant = _decrite(ligne["piece"])
            if avant is not None:
                anciens = list(avant.elements.all())
                for element in anciens:
                    element.libelle = pieces_constat.LIBELLES.get(element.etat, "")
                    element.a_signaler = element.etat in pieces_constat.A_SIGNALER
                ligne["repris"] = [e for e in anciens
                                   if (e.etat and e.etat != pieces_constat.ABSENT) or e.remarque]
                ligne["repris_le"], ligne["repris_rien"] = avant.constat.scelle_le, avant.rien
                deja = sum(1 for e in ligne["repris"] if e.a_signaler)
                if deja and ligne["situation"] == "inchangee":
                    ligne["situation"] = "inchangee_signale"
                    ligne["phrase"] += f" · {deja} point{'s' if deja > 1 else ''} déjà signalé{'s' if deja > 1 else ''}"
        avant = ligne["piece"].reprise_de if ligne["piece"].non_vue and ligne["piece"].reprise_de_id else None
        ligne["jamais_vue"] = bool(avant is not None and avant.non_vue)
        # Les défauts connus que ce constat n'a pas pu revoir : ils restent écrits, avec leur date.
        piece, ligne["connus"] = ligne["piece"], []
        if piece.reprise_de_id:
            du_jour = {e.nom: e.etat for e in (ligne["repris"] if piece.inchangee else ligne["elements"])}
            for nom, ancien in pieces_constat.signales_avant(piece).items():
                if piece.non_vue or du_jour.get(nom, "") in pieces_constat.SANS_REPONSE:
                    ancien.libelle = pieces_constat.LIBELLES.get(ancien.etat, "")
                    ancien.releve_le = ancien.piece.constat.scelle_le
                    ligne["connus"].append(ancien)
            if ligne["connus"] and ligne["situation"] == "inchangee":
                n = len(ligne["connus"])
                ligne["situation"] = "inchangee_signale"
                ligne["phrase"] += f" · {n} point{'s' if n > 1 else ''} déjà signalé{'s' if n > 1 else ''}"
    return lignes


def synthese(constat):
    """Le constat en bref : ce qui est à signaler (y compris relevé avant et revu inchangé) et ce qui n'a pas été vu."""
    lignes = pieces(constat)
    return {"pieces": sum(1 for l in lignes if not l["piece"].non_vue),
            "signales": [(l["piece"].nom, e.nom, e.libelle, e.remarque, None, False) for l in lignes for e in l["signales"]]
            + [(l["piece"].nom, e.nom, e.libelle, e.remarque, l["repris_le"], False) for l in lignes for e in l["repris"]
               if e.a_signaler]
            + [(l["piece"].nom, e.nom, e.libelle, e.remarque, e.releve_le, True) for l in lignes for e in l["connus"]],
            "non_vues": [(l["piece"].nom, l["piece"].non_vue, l["jamais_vue"]) for l in lignes if l["piece"].non_vue]}


def consommations(constat):
    """Les index de ce constat en face de ceux du précédent, compteur par compteur."""
    if not constat.suite_de_id:
        return []
    avant = {r.genre: r for r in constat.suite_de.releves.all()}
    return [{"nom": l["nom"], "unite": l["unite"], "avant": avant[l["releve"].genre].index if l["releve"].genre in avant else "",
             "apres": l["releve"].index} for l in releves(constat) if l["releve"].index]


# ---- Les signatures tracées sur l'écran ----

def _trace(brut):
    """Le tracé reçu de l'écran, vérifié : des traits faits de points entiers, dans un cadre de 1000 sur 400."""
    try:
        traits = json.loads(brut or "")
    except (ValueError, RecursionError):
        traits = None
    if not isinstance(traits, list) or not 1 <= len(traits) <= 80:
        raise ValidationError("Signez dans le cadre avec le doigt.")
    propres, points = [], 0
    for trait in traits:
        if not isinstance(trait, list) or not trait:
            raise ValidationError("Signez dans le cadre avec le doigt.")
        ligne = []
        for point in trait:
            if (not isinstance(point, list) or len(point) != 2 or any(isinstance(v, bool) or not isinstance(v, int) for v in point)
                    or not 0 <= point[0] <= 1000 or not 0 <= point[1] <= 400):
                raise ValidationError("Signez dans le cadre avec le doigt.")
            ligne.append([point[0], point[1]])
        points += len(ligne)
        propres.append(ligne)
    xs = [p[0] for t in propres for p in t]
    ys = [p[1] for t in propres for p in t]
    if points > 4000:
        raise ValidationError("Le tracé est trop long : effacez et signez d’un geste plus simple.")
    if points < 12 or (max(xs) - min(xs) < 80 and max(ys) - min(ys) < 80):
        raise ValidationError("La signature est trop courte : recommencez dans le cadre.")
    return json.dumps(propres, separators=(",", ":"))


def _sceau(constat, role, nom, trace, instant, reserve=""):
    morceaux = (constat.empreinte, role, nom, trace, str(int(instant.timestamp() * 1000000))) + ((reserve,) if reserve else ())
    return hashlib.sha256("\x00".join(morceaux).encode()).hexdigest()


@transaction.atomic
def signer(constat, auteur, role, nom, trace, reserve="", maintenant=None):
    """Une signature au doigt au bas du constat scellé. Elle porte l'empreinte du constat qu'on avait sous les yeux."""
    constat = Constat.objects.select_for_update().get(pk=constat.pk)
    if not constat.scelle_le:
        raise ValidationError("Scellez d’abord le constat : on signe un constat qui ne change plus.")
    if role not in ROLES:
        raise ValidationError("Dites qui signe.")
    if role == "acquereur" and constat.moment not in ("compromis", "acte"):
        raise ValidationError("L’acquéreur signe le constat fait avant le compromis ou avant l’acte, pas celui de la prise de mandat.")
    if len(" ".join(str(reserve or "").split())) > 200:
        raise ValidationError("La réserve est trop longue : 200 caractères au plus.")
    reserve = _propre(reserve, 200)
    nom = _propre(nom, 80)
    if len(nom) < 3:
        raise ValidationError("Écrivez le prénom et le nom de la personne qui signe.")
    if constat.signatures.filter(role=role, nom__iexact=nom).exists():
        raise ValidationError(f"{nom} a déjà signé ce constat.")
    if constat.signatures.count() >= 8:
        raise ValidationError("Huit signatures au plus.")
    trace, instant = _trace(trace), maintenant or timezone.now()
    signature = SignatureConstat.objects.create(
        constat=constat, role=role, nom=nom, trace=trace, reserve=reserve, signee_le=instant, recueillie_par=auteur,
        empreinte=constat.empreinte, sceau=_sceau(constat, role, nom, trace, instant, reserve))
    Journal.objects.create(auteur=auteur, par_ia=False, action="constat signé sur l'écran",
                           objet=f"Maison {constat.maison_id}", detail=f"{ROLES[role]} : {nom}")
    return signature


@transaction.atomic
def effacer_une_signature(constat, auteur, signature_pk, maintenant=None):
    """Un tracé raté se refait dans les dix minutes, par l'agent qui l'a recueilli ; ensuite il reste."""
    signature = constat.signatures.select_for_update().filter(pk=signature_pk).first()
    if signature is None:
        raise ValidationError("Cette signature n’est plus là.")
    if signature.recueillie_par_id != auteur.pk or (maintenant or timezone.now()) - signature.signee_le > REPENTIR:
        raise ValidationError("Une signature ne s’efface que dans les dix minutes, par l’agent qui l’a recueillie.")
    Journal.objects.create(auteur=auteur, par_ia=False, action="signature du constat effacée pour être refaite",
                           objet=f"Maison {constat.maison_id}", detail=f"{ROLES.get(signature.role, '')} : {signature.nom}")
    signature.delete()


def signatures(constat, maintenant=None):
    """Les signatures du constat, chacune avec son tracé prêt à dessiner et ce qu'elle vaut encore."""
    maintenant = maintenant or timezone.now()
    lignes = []
    for s in constat.signatures.select_related("recueillie_par"):
        try:
            traits = json.loads(s.trace)
            chemin = " ".join("M" + " L".join(f"{x} {y}" for x, y in trait) for trait in traits)
        except (ValueError, TypeError):
            chemin = ""
        lignes.append({"signature": s, "role": ROLES.get(s.role, s.role), "phrase": PHRASES.get(s.role, ""), "chemin": chemin,
                       "intacte": bool(chemin) and s.empreinte == constat.empreinte
                       and s.sceau == _sceau(constat, s.role, s.nom, s.trace, s.signee_le, s.reserve),
                       "effacable": maintenant - s.signee_le <= REPENTIR})
    return lignes


def attendues(constat):
    """Qui peut encore signer : l'agent, le vendeur, et l'acquéreur pour le constat d'avant l'acte."""
    roles = ["agent", "vendeur"] + (["acquereur"] if constat.moment in ("compromis", "acte") else [])
    return [(cle, ROLES[cle], PHRASES[cle], PORTEES[cle]) for cle in roles]
