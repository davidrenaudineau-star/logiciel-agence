"""L'estimation d'une maison : les ventes publiques comme preuves, le prix fixé par l'agent après la visite.

Règle de la maison : la médiane au mètre carré n'est jamais un prix. Un essai à l'aveugle sur quatre ventes
d'Éguilles (18 décembre 2026) a donné des écarts de -20 % à +44 %. Le logiciel montre donc des repères et
laisse l'agent écarter les ventes qui ne ressemblent pas à la maison ; le prix conseillé reste une saisie humaine.
"""

import csv
import gzip
import statistics
from decimal import Decimal
from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import Echange, Estimation, Journal, Mandat, Tache, VenteReelle, cle_de_commune

TOLERANCE_SURFACE = 0.30  # une maison de 150 m² se compare aux maisons de 105 à 195 m²
MINIMUM_POUR_RESSERRER = 8  # on ne resserre sur le terrain que s'il reste assez de ventes
MINIMUM_POUR_REPERES = 4
AFFICHEES = 20  # les plus récentes d'abord ; les autres se déplient, toutes peuvent être écartées
ANCIENNETE_JOURS = 3 * 365  # une vente de plus de trois ans ne dit plus le marché
MOIS_COURTS = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc.")
PRIX_MINIMUM, PRIX_MAXIMUM = 50_000, 20_000_000
AUTRES_LOCAUX = ("Appartement", "Local industriel. commercial ou assimilé")


def lire_ventes(chemin, communes=None):
    """Les ventes de maisons seules d'un fichier public (csv ou csv.gz), une par mutation."""
    voulues = {cle_de_commune(c) for c in communes} if communes else None
    ouvrir = gzip.open if str(chemin).endswith(".gz") else open
    mutations = {}
    with ouvrir(chemin, "rt", encoding="utf-8") as fichier:
        for ligne in csv.DictReader(fichier):
            if ligne["nature_mutation"] != "Vente":
                continue
            if voulues is not None and cle_de_commune(ligne["nom_commune"]) not in voulues:
                continue
            m = mutations.setdefault(ligne["id_mutation"], {
                "date": ligne["date_mutation"], "prix": ligne["valeur_fonciere"], "commune": ligne["nom_commune"],
                "code_postal": ligne["code_postal"], "locaux": {}, "parcelles": {}, "voies": set(),
                "latitude": None, "longitude": None})
            genre = ligne["type_local"]
            if genre:
                cle = (ligne["id_parcelle"], genre, ligne["surface_reelle_bati"],
                       ligne["nombre_pieces_principales"], ligne["numero_disposition"])
                m["locaux"][cle] = (genre, float(ligne["surface_reelle_bati"] or 0), ligne["nombre_pieces_principales"])
            if ligne["surface_terrain"]:
                m["parcelles"][(ligne["id_parcelle"], ligne["nature_culture"])] = float(ligne["surface_terrain"])
            if ligne["adresse_nom_voie"]:
                m["voies"].add(ligne["adresse_nom_voie"])
            if ligne["latitude"] and ligne["longitude"]:
                m["latitude"], m["longitude"] = float(ligne["latitude"]), float(ligne["longitude"])
    for reference, m in mutations.items():
        locaux = list(m["locaux"].values())
        maisons = [local for local in locaux if local[0] == "Maison"]
        if len(maisons) != 1 or not m["prix"] or any(local[0] in AUTRES_LOCAUX for local in locaux):
            continue
        surface = maisons[0][1]
        if surface < 50:
            continue
        yield VenteReelle(
            reference=reference, date=datetime.strptime(m["date"], "%Y-%m-%d").date(), prix=round(float(m["prix"])),
            surface_m2=round(surface), pieces=int(maisons[0][2]) if maisons[0][2] else None,
            terrain_m2=round(sum(m["parcelles"].values())), voie=sorted(m["voies"])[0] if m["voies"] else "",
            code_postal=(m["code_postal"] or "")[:5], commune=m["commune"], cle_commune=cle_de_commune(m["commune"]),
            latitude=m["latitude"], longitude=m["longitude"])


def importer_ventes(chemins, communes=None):
    """Range les ventes publiques dans la base. Relancer l'import ne crée pas de doublon."""
    total = 0
    for chemin in chemins:
        lot = list(lire_ventes(chemin, communes))
        VenteReelle.objects.bulk_create(
            lot, batch_size=500, update_conflicts=True, unique_fields=["reference"],
            update_fields=["date", "prix", "surface_m2", "pieces", "terrain_m2", "voie", "code_postal", "commune",
                           "cle_commune", "latitude", "longitude"])
        total += len(lot)
    return total


def comparables(maison, estimation=None):
    """Les ventes qui ressemblent à la maison, les repères qu'elles donnent, et la phrase qui dit comment on a cherché.

    Même commune, surface à 30 % près ; le terrain (de la moitié au double) ne resserre que s'il reste au moins
    huit ventes. Les ventes très loin du prix au mètre carré de la commune (cession partielle, vente en famille,
    erreur de saisie) sont montrées mais sorties du calcul, comme celles que l'agent écarte.
    """
    resultat = {"ventes": [], "reperes": None, "criteres": "", "dans_la_commune": 0, "retenues": 0, "depuis": None, "suite": [], "gardees": [], "en_vente": []}
    if not maison.surface_m2 or not maison.commune:
        return resultat
    debut = timezone.localdate() - timedelta(days=ANCIENNETE_JOURS)
    toutes = VenteReelle.objects.filter(cle_commune=cle_de_commune(maison.commune), date__gte=debut)
    # À vendre ou sous compromis : rien n'est encore vendu, donc jamais dans les repères.
    resultat["en_vente"] = list(toutes.filter(source__in=EN_COURS).order_by("-date"))
    commune = toutes.exclude(source__in=EN_COURS)
    resultat["dans_la_commune"] = commune.count()
    if not resultat["dans_la_commune"]:
        return resultat
    resultat["depuis"] = commune.order_by("date").first().date
    bas, haut = round(maison.surface_m2 * (1 - TOLERANCE_SURFACE)), round(maison.surface_m2 * (1 + TOLERANCE_SURFACE))
    ventes = list(commune.filter(surface_m2__gte=bas, surface_m2__lte=haut))
    criteres = f"Maisons de {bas} à {haut} m² vendues à {maison.commune}"
    if maison.terrain_m2:
        resserre = [v for v in ventes if maison.terrain_m2 * 0.5 <= v.terrain_m2 <= maison.terrain_m2 * 2]
        if len(resserre) >= MINIMUM_POUR_RESSERRER:
            ventes = resserre
            criteres += f", terrain de {_milliers(round(maison.terrain_m2 * 0.5))} à {_milliers(maison.terrain_m2 * 2)} m²"
    reference = statistics.median(v.prix_m2 for v in commune)
    ecartees = set(estimation.ecartees.values_list("pk", flat=True)) if estimation and estimation.pk else set()
    for vente in ventes:
        vente.atypique = not (0.4 * reference <= vente.prix_m2 <= 2.5 * reference)
        vente.ecartee = vente.pk in ecartees
    gardees = [v for v in ventes if not v.atypique and not v.ecartee]
    resultat.update(ventes=ventes[:AFFICHEES], suite=ventes[AFFICHEES:], criteres=criteres + ".",
                    retenues=len(gardees), gardees=gardees)
    if len(gardees) >= MINIMUM_POUR_REPERES:
        quarts = statistics.quantiles([v.prix_m2 for v in gardees], n=4, method="inclusive")
        resultat["reperes"] = [
            {"nom": nom, "m2": round(valeur), "prix": _arrondi(valeur * maison.surface_m2)}
            for nom, valeur in zip(("Quart bas", "Médiane", "Quart haut"), quarts)]
    return resultat


EN_COURS = ("en_vente", "compromis")


def _milliers(nombre):
    return f"{nombre:,}".replace(",", "\u202f")


def _arrondi(prix):
    """Au millier d'euros : un repère affiché à l'euro près ferait croire à une précision qu'il n'a pas."""
    return int(round(prix, -3))


def estimation_de(maison, auteur=None):
    """L'estimation en cours de la maison ; elle est créée à la première ouverture."""
    estimation = maison.estimations.order_by("-pk").first()
    if estimation is None:
        estimation = Estimation.objects.create(maison=maison, responsable=maison.responsable or auteur)
    return estimation


def resume(maison):
    """En une ligne, où en est l'estimation : pour la fiche de la maison."""
    estimation = maison.estimations.order_by("-pk").first()
    if estimation and estimation.remise_le:
        return f"{_milliers(estimation.prix_conseille)} € · remise le {estimation.remise_le.day}\u00a0{MOIS_COURTS[estimation.remise_le.month - 1]}"
    if estimation and estimation.prix_conseille:
        return f"{_milliers(estimation.prix_conseille)} € · à remettre"
    if not maison.surface_m2:
        return "Surface à renseigner"
    trouvees = comparables(maison, estimation)
    if not trouvees["ventes"]:
        return "Aucune vente comparable trouvée"
    nombre = trouvees["retenues"]
    return f"Prix à fixer · {nombre} vente{'s' if nombre > 1 else ''} proche{'s' if nombre > 1 else ''}"


def _mois(jour):
    from .templatetags.affichage import MOIS
    return MOIS[jour.month - 1]


def entier(texte):
    """« 1 200 » saisi au téléphone devient 1200 ; un champ vide devient None."""
    chiffres = "".join(c for c in str(texte or "") if c.isdigit())
    return int(chiffres) if chiffres else None


def mesure(texte):
    """Une surface en mètres carrés entiers : « 210,5 » vaut 210, jamais 2105."""
    brut = str(texte or "").replace("\u202f", "").replace("\xa0", "").replace(" ", "").replace("m²", "").strip()
    entiere = brut.replace(".", ",").split(",")[0]
    return int(entiere) if entiere.isdigit() and 0 < int(entiere) < 1_000_000 else None


def montant(texte, nom="Le montant"):
    """Un prix en euros entiers. « 1,29 M » ou « 895 000,50 » sont refusés plutôt que mal compris."""
    brut = str(texte or "").replace("€", "").replace("\u202f", "").replace("\xa0", "").replace(" ", "").strip()
    if not brut:
        return None
    if len(brut) > 12 or not (brut.isascii() and brut.isdigit()):
        raise ValidationError(f"{nom} s’écrit en euros, en chiffres seulement : 895 000.")
    valeur = int(brut)
    if not PRIX_MINIMUM <= valeur <= PRIX_MAXIMUM:
        raise ValidationError(f"{nom} paraît invraisemblable : {_milliers(valeur)} €. Vérifiez la saisie.")
    return valeur


def somme(texte, nom="Le montant"):
    """Une somme en euros entiers qui n'est pas un prix de maison : un apport peut être petit."""
    brut = str(texte or "").replace("€", "").replace("\u202f", "").replace("\xa0", "").replace(" ", "").strip()
    if not brut:
        return None
    if len(brut) > 12 or not (brut.isascii() and brut.isdigit()):
        raise ValidationError(f"{nom} s’écrit en euros, en chiffres seulement : 80 000.")
    valeur = int(brut)
    if valeur > PRIX_MAXIMUM:
        raise ValidationError(f"{nom} paraît invraisemblable : {_milliers(valeur)} €. Vérifiez la saisie.")
    return valeur


def net_vendeur(prix, taux):
    """Le prix est affiché honoraires inclus ; ce qui revient au vendeur s'en déduit."""
    return round(prix * (100 - Decimal(str(taux))) / 100) if prix else None


def vendeur_de(maison):
    """L'interlocuteur de l'estimation : le premier propriétaire, sinon la personne qui a fait la demande."""
    proprietaire = maison.proprietaires.select_related("personne").first()
    if proprietaire:
        return proprietaire.personne
    demande = maison.demandes.select_related("personne").order_by("-recue_le").first()
    return demande.personne if demande else None


def enregistrer(estimation, points_forts="", points_faibles="", basse=None, haute=None, prix=None, espere=None,
                justification=""):
    """Garde le travail en cours. Rien n'est dit au vendeur."""
    estimation.points_forts, estimation.points_faibles = points_forts.strip(), points_faibles.strip()
    estimation.justification = justification.strip()
    estimation.fourchette_basse, estimation.fourchette_haute, estimation.prix_conseille = basse, haute, prix
    estimation.prix_espere = espere
    estimation.save()
    return estimation


def verifier(estimation):
    """Ce qui manque pour remettre l'estimation ; lève le premier refus."""
    if estimation.remise_le:
        raise ValidationError("Cette estimation a déjà été remise.")
    if vendeur_de(estimation.maison) is None:
        raise ValidationError("Rattachez d’abord le vendeur à cette maison : sans lui, ni historique ni rappel.")
    if not estimation.prix_conseille:
        raise ValidationError("Indiquez le prix conseillé : c’est vous qui le fixez, après la visite.")
    basse, haute = estimation.fourchette_basse, estimation.fourchette_haute
    if bool(basse) != bool(haute) or (basse and basse > haute):
        raise ValidationError("La fourchette va du prix le plus bas au prix le plus haut.")
    if basse and not basse <= estimation.prix_conseille <= haute:
        raise ValidationError("Le prix conseillé doit se trouver dans la fourchette.")
    reperes = comparables(estimation.maison, estimation)["reperes"]
    if reperes and not estimation.justification.strip():
        if not reperes[0]["prix"] < estimation.prix_conseille < reperes[2]["prix"]:
            cote = "en haut" if estimation.prix_conseille >= reperes[2]["prix"] else "en bas"
            raise ValidationError(f"Ce prix est {cote} des repères, ou au-delà : dites pourquoi en une phrase. "
                                  "Le vendeur la lira dans son dossier.")


def figer(estimation):
    """Les preuves telles qu'elles étaient le jour de la remise : un nouvel import ne les changera plus."""
    trouvees = comparables(estimation.maison, estimation)
    return {
        "criteres": trouvees["criteres"], "retenues": trouvees["retenues"], "reperes": trouvees["reperes"],
        "surface_m2": estimation.maison.surface_m2, "terrain_m2": estimation.maison.terrain_m2,
        "ventes": [_copie(v) for v in trouvees["gardees"]],
        "ecartees": sum(1 for v in trouvees["ventes"] + trouvees["suite"] if v.ecartee),
        "en_vente": [_copie(v) for v in trouvees["en_vente"]],
        "hors_calcul": [dict(_copie(v), atypique=v.atypique, ecartee=v.ecartee)
                        for v in trouvees["ventes"] + trouvees["suite"] if v.atypique or v.ecartee]}


def _copie(vente):
    return {"voie": vente.voie, "date": vente.date.isoformat(), "surface_m2": vente.surface_m2,
            "terrain_m2": vente.terrain_m2, "prix": vente.prix, "prix_m2": vente.prix_m2,
            "source": vente.source, "note": vente.note}


def ajouter_reference(maison, auteur, genre, voie, surface, prix, terrain=None, jour=None, note=""):
    """Une vente que l'agent connaît, ou un bien à vendre aujourd'hui : ce que le fichier public ne dit pas encore."""
    import uuid
    if genre not in ("agence", "en_vente", "compromis"):
        raise ValidationError("Indiquez si la maison est vendue, sous compromis ou encore à vendre.")
    if not voie.strip() or not surface or not prix:
        raise ValidationError("Il faut au moins la rue, la surface et le prix.")
    return VenteReelle.objects.create(
        reference=f"{genre}-{uuid.uuid4().hex[:12]}", source=genre, voie=voie.strip()[:120], surface_m2=surface,
        terrain_m2=terrain or 0, prix=prix, date=jour or timezone.localdate(), commune=maison.commune,
        code_postal=maison.code_postal, note=note.strip()[:200], ajoutee_par=auteur)


def honoraires_de(maison):
    mandat = maison.mandats.order_by("-pk").first()
    return mandat.taux_honoraires if mandat else Decimal("5")


def nouvelle_version(estimation, auteur):
    """Réestimer plus tard, ou corriger une estimation remise : l'ancienne reste telle quelle, datée."""
    suivante = Estimation.objects.create(
        maison=estimation.maison, responsable=estimation.responsable or auteur,
        points_forts=estimation.points_forts, points_faibles=estimation.points_faibles,
        fourchette_basse=estimation.fourchette_basse, fourchette_haute=estimation.fourchette_haute,
        prix_conseille=estimation.prix_conseille, prix_espere=estimation.prix_espere,
        justification=estimation.justification)
    suivante.ecartees.set(estimation.ecartees.all())
    return suivante


@transaction.atomic
def remettre(estimation, auteur, maintenant=None, jour=None):
    """L'estimation a été présentée au vendeur : le dossier avance et la relance se programme d'elle-même."""
    maintenant = maintenant or timezone.now()
    verifier(estimation)
    basse, haute = estimation.fourchette_basse, estimation.fourchette_haute
    maison = estimation.maison
    taux = honoraires_de(maison)
    estimation.preuves = dict(figer(estimation), taux=str(taux), net=net_vendeur(estimation.prix_conseille, taux),
                              vendeur=str(vendeur_de(maison)))
    aujourd_hui = timezone.localdate(maintenant)
    estimation.remise_le = jour if jour and aujourd_hui - timedelta(days=30) <= jour <= aujourd_hui else aujourd_hui
    if estimation.remise_le < aujourd_hui:  # présentée hier, saisie ce matin : le rappel part du vrai jour
        maintenant = maintenant - (aujourd_hui - estimation.remise_le)
    estimation.save(update_fields=["remise_le", "preuves"])
    mandat = maison.mandats.order_by("-pk").first()
    if mandat is None:
        mandat = Mandat.objects.create(maison=maison, responsable=maison.responsable or auteur)
    from .etats import changer_etat
    # Un mandat qui a pris son numéro au registre ne bouge plus : ni son état, ni son prix.
    if not mandat.numero:
        if mandat.etat == Mandat.Etat.DEMANDE:
            changer_etat(mandat, Mandat.Etat.RENDEZ_VOUS, auteur)
        if mandat.etat in (Mandat.Etat.RENDEZ_VOUS, Mandat.Etat.A_SUIVRE):
            changer_etat(mandat, Mandat.Etat.ESTIMEE, auteur)
        if mandat.etat == Mandat.Etat.ESTIMEE:
            mandat.prix = estimation.prix_conseille
            mandat.save(update_fields=["prix"])
    maison.taches.filter(genre="estimation", faite_le__isnull=True).update(faite_le=maintenant)
    personne = vendeur_de(maison)
    fourchette = f" (fourchette de {_milliers(basse)} à {_milliers(haute)} €)" if basse else ""
    Echange.objects.create(personne=personne, maison=maison, auteur=auteur, quand=maintenant, canal="estimation",
                           texte="", suite=f"{_milliers(estimation.prix_conseille)} € honoraires inclus{fourchette}")
    from .horaires import ajouter_heures_ouvrees
    Tache.objects.create(titre=f"Rappeler {personne} après l’estimation", genre="appel", maison=maison,
                         personne=personne, pour_le=ajouter_heures_ouvrees(maintenant, 20),
                         responsable=maison.responsable or auteur)
    Journal.objects.create(auteur=auteur, par_ia=False, action="estimation remise", objet=f"Estimation {estimation.pk}",
                           detail=f"{maison} : {estimation.prix_conseille} €")
    return estimation


def prevoir_le_dossier(maison, rendez_vous, responsable, maintenant=None):
    """Un rendez-vous d'estimation est pris : la préparation du dossier s'inscrit la veille."""
    maintenant = maintenant or timezone.now()
    if maison.taches.filter(genre="estimation", faite_le__isnull=True).exists():
        return None
    return Tache.objects.create(titre="Préparer l’estimation", genre="estimation", maison=maison,
                                pour_le=max(maintenant, rendez_vous - timedelta(days=1)), responsable=responsable)
