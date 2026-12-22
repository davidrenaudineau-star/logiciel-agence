"""Les chiffres de l'agence : ce qui est entré, ce qui s'est signé, ce que cela rapporte, et ce qui décroche.

Rien n'est saisi ici : tout se relit dans les dossiers. Un chiffre qui ne peut pas être calculé n'est pas affiché.
"""

from datetime import timedelta

from django.utils import timezone

from . import horaires, offres, ventes
from .models import Demande, Estimation, Mandat, Utilisateur, Vente, Visite
from .parcours import demandes_sans_reponse, fin_du_mandat

PERIODES = {"30": ("30 jours", 30), "90": ("3 mois", 90), "365": ("12 mois", 365)}
DEFAUT = "90"
RAPPEL_HEURES = 2  # une demande se rappelle dans les deux heures ouvrées
SANS_VISITE_JOURS = 21
TERME_JOURS = 30
EN_COURS = (Vente.Etat.OFFRE_ACCEPTEE, Vente.Etat.COMPROMIS)
CANAUX = {"site": "Site", "application": "Application", "telephone": "Téléphone", "téléphone": "Téléphone",
          "google": "Google", "instagram": "Instagram", "recommandation": "Recommandation"}


def bornes(cle, jour):
    """La période glissante qui finit aujourd'hui, et celle de même durée juste avant."""
    jours = PERIODES.get(cle, PERIODES[DEFAUT])[1]
    debut = jour - timedelta(days=jours - 1)
    return (debut, jour), (debut - timedelta(days=jours), debut - timedelta(days=1))


def _a_lui(requete, utilisateur):
    """Le titulaire lit les chiffres de l'agence ; un négociateur lit les siens, et seulement les siens."""
    if utilisateur.role == Utilisateur.Role.NEGOCIATEUR:
        return requete.filter(responsable=utilisateur)
    return requete


def _dans(jour, periode):
    return jour is not None and periode[0] <= jour <= periode[1]


def _jour(instant):
    return timezone.localdate(instant) if instant else None


def accord_le(vente):
    """Le jour où vendeur et acheteur se sont accordés par écrit sur le prix."""
    return _jour(vente.offre.suite_le or vente.offre.reponse_le)


def honoraires(vente):
    return offres.honoraires(ventes.prix(vente), vente.mandat)


def canal(nom):
    nom = (nom or "").strip()
    return CANAUX.get(nom.lower(), nom[:1].upper() + nom[1:]) if nom else "Non noté"


def origine(maison):
    """D'où vient la maison : le canal de sa première demande, sinon celui de son propriétaire."""
    premiere = min((d for d in maison.demandes.all() if d.objet == "estimation"), key=lambda d: d.recue_le,
                   default=None)
    if premiere and premiere.canal:
        return canal(premiere.canal)
    for lien in maison.proprietaires.all():
        if lien.personne.origine:
            return canal(lien.personne.origine)
    return canal("")


def _moyenne(valeurs):
    valeurs = [v for v in valeurs if v is not None]
    return round(sum(valeurs) / len(valeurs)) if valeurs else None


def _faits(utilisateur):
    """Tout ce qui se date, relu une fois : la période ne fait ensuite que trier."""
    demandes = list(_a_lui(Demande.objects.all(), utilisateur))
    estimations = list(_a_lui(Estimation.objects.filter(remise_le__isnull=False), utilisateur))
    mandats = list(_a_lui(Mandat.objects.filter(numero__isnull=False, signe_le__isnull=False), utilisateur)
                   .exclude(etat=Mandat.Etat.RETRACTE).select_related("maison", "responsable")
                   .prefetch_related("maison__demandes", "maison__proprietaires__personne"))
    les_ventes = list(_a_lui(Vente.objects.all(), utilisateur).select_related("offre", "mandat__maison", "responsable"))
    return demandes, estimations, mandats, les_ventes


def _compte(faits, periode):
    demandes, estimations, mandats, les_ventes = faits
    return {
        "demandes": sum(_dans(_jour(d.recue_le), periode) for d in demandes),
        "estimations": sum(_dans(e.remise_le, periode) for e in estimations),
        "mandats": sum(_dans(_jour(m.signe_le), periode) for m in mandats),
        "accords": sum(_dans(accord_le(v), periode) for v in les_ventes),
        "compromis": sum(_dans(v.compromis_le, periode) for v in les_ventes),
        "actes": sum(v.etat == Vente.Etat.ACTE and _dans(v.acte_le, periode) for v in les_ventes),
    }


ETAPES = (("demandes", "Demandes reçues"), ("estimations", "Estimations remises"), ("mandats", "Mandats signés"),
          ("accords", "Offres acceptées"), ("compromis", "Compromis signés"), ("actes", "Actes signés"))


def tableau(utilisateur, cle=DEFAUT, maintenant=None):
    """Tout l'écran, pour la personne qui le lit."""
    maintenant = maintenant or timezone.now()
    jour = timezone.localdate(maintenant)
    cle = cle if cle in PERIODES else DEFAUT
    periode, avant = bornes(cle, jour)
    faits = _faits(utilisateur)
    demandes, estimations, mandats, les_ventes = faits
    ici, hier = _compte(faits, periode), _compte(faits, avant)
    plus_haut = max(ici.values()) or 1
    fil = [{"cle": c, "nom": nom, "nombre": ici[c], "avant": hier[c], "part": round(100 * ici[c] / plus_haut),
            "compare": any(hier.values())}
           for c, nom in ETAPES]

    actes = [v for v in les_ventes if v.etat == Vente.Etat.ACTE and _dans(v.acte_le, periode)]
    actes_avant = [v for v in les_ventes if v.etat == Vente.Etat.ACTE and _dans(v.acte_le, avant)]
    en_cours = [v for v in les_ventes if v.etat in EN_COURS]
    sous_compromis = [v for v in en_cours if v.etat == Vente.Etat.COMPROMIS]
    accord_seul = [v for v in en_cours if v.etat == Vente.Etat.OFFRE_ACCEPTEE]
    maisons_prises = {v.mandat.maison_id for v in en_cours}
    a_vendre = [m for m in mandats if m.etat == Mandat.Etat.SIGNE and m.maison_id not in maisons_prises and m.prix]
    argent = {
        "signes": sum(honoraires(v) for v in actes), "signes_nombre": len(actes),
        "signes_avant": sum(honoraires(v) for v in actes_avant),
        "compromis": sum(honoraires(v) for v in sous_compromis), "compromis_nombre": len(sous_compromis),
        "accords": sum(honoraires(v) for v in accord_seul), "accords_nombre": len(accord_seul),
        "a_vendre": sum(offres.honoraires(m.prix, m) for m in a_vendre), "a_vendre_nombre": len(a_vendre),
    }

    # Les délais : seulement ce qui s'est réellement passé dans la période.
    rappelees = [d for d in demandes if _dans(_jour(d.recue_le), periode) and d.traitee_le]
    a_temps = sum(d.traitee_le <= horaires.ajouter_heures_ouvrees(d.recue_le, RAPPEL_HEURES) for d in rappelees)
    accords = [v for v in les_ventes if _dans(accord_le(v), periode)]
    delais = {
        "rappelees": len(rappelees), "a_temps": a_temps,
        "mandat_accord": _moyenne([(accord_le(v) - _jour(v.mandat.signe_le)).days for v in accords
                                   if v.mandat.signe_le]),
        "accord_acte": _moyenne([(v.acte_le - accord_le(v)).days for v in actes if accord_le(v)]),
        "mandat_acte": _moyenne([(v.acte_le - _jour(v.mandat.signe_le)).days for v in actes if v.mandat.signe_le]),
        "ecart": _moyenne([round(1000 * (ventes.prix(v) - v.mandat.prix) / v.mandat.prix) for v in actes
                           if v.mandat.prix]),
        "ventes": len(actes),
    }
    if delais["ecart"] is not None:
        delais["ecart"] = delais["ecart"] / 10

    # D'où viennent les demandes et les mandats de la période.
    sources = {}
    for d in demandes:
        if _dans(_jour(d.recue_le), periode):
            sources.setdefault(canal(d.canal), [0, 0])[0] += 1
    for m in mandats:
        if _dans(_jour(m.signe_le), periode):
            sources.setdefault(origine(m.maison), [0, 0])[1] += 1
    origines = [{"nom": nom, "demandes": n[0], "mandats": n[1]}
                for nom, n in sorted(sources.items(), key=lambda s: (-s[1][1], -s[1][0], s[0]))]

    return {"cle": cle, "periode": periode, "avant": avant, "fil": fil, "argent": argent, "delais": delais,
            "origines": origines, "alertes": alertes(utilisateur, mandats, en_cours, maintenant),
            "equipe": equipe(utilisateur, mandats, les_ventes, periode), "vide": not any(ici.values())}


def alertes(utilisateur, mandats, en_cours, maintenant):
    """Ce qui décroche aujourd'hui, quelle que soit la période affichée."""
    jour = timezone.localdate(maintenant)
    maisons_prises = {v.mandat.maison_id for v in en_cours}
    lignes = []
    tard = [d for d in demandes_sans_reponse(utilisateur)
            if horaires.ajouter_heures_ouvrees(d.recue_le, RAPPEL_HEURES) < maintenant]
    if utilisateur.role == Utilisateur.Role.NEGOCIATEUR:
        tard = [d for d in tard if d.responsable_id in (None, utilisateur.pk)]
    if tard:
        lignes.append({"cle": "demandes", "nombre": len(tard), "maisons": [],
                       "nom": "demande attend un rappel depuis plus de deux heures ouvrées" if len(tard) == 1 else
                              "demandes attendent un rappel depuis plus de deux heures ouvrées"})
    en_vente = [m for m in mandats if m.etat == Mandat.Etat.SIGNE and m.maison_id not in maisons_prises]
    terme = [m for m in en_vente if fin_du_mandat(m) and jour <= fin_du_mandat(m) <= jour + timedelta(days=TERME_JOURS)]
    if terme:
        lignes.append({"cle": "terme", "nombre": len(terme), "maisons": [m.maison for m in terme],
                       "nom": "mandat arrive à son terme dans les trente jours" if len(terme) == 1 else
                              "mandats arrivent à leur terme dans les trente jours"})
    seuil = maintenant - timedelta(days=SANS_VISITE_JOURS)
    anciens = [m for m in en_vente if m.signe_le <= seuil]
    visitees = set(Visite.objects.filter(maison__in=[m.maison_id for m in anciens], creneau__gte=seuil,
                                         annulee_le__isnull=True).values_list("maison_id", flat=True))
    calmes = [m for m in anciens if m.maison_id not in visitees]
    if calmes:
        lignes.append({"cle": "visites", "nombre": len(calmes), "maisons": [m.maison for m in calmes],
                       "nom": "maison en vente sans visite depuis trois semaines" if len(calmes) == 1 else
                              "maisons en vente sans visite depuis trois semaines"})
    prets = [v for v in en_cours if ventes.pret_en_retard(v, maintenant)]
    if prets:
        lignes.append({"cle": "prets", "nombre": len(prets), "maisons": [v.mandat.maison for v in prets],
                       "nom": "vente dont le prêt a dépassé sa date limite" if len(prets) == 1 else
                              "ventes dont le prêt a dépassé sa date limite"})
    return lignes


def equipe(utilisateur, mandats, les_ventes, periode):
    """Par négociateur, pour le titulaire, dès qu'ils sont plusieurs à porter des dossiers."""
    if utilisateur.role == Utilisateur.Role.NEGOCIATEUR:
        return []
    lignes = {}

    def ligne(agent):
        return lignes.setdefault(agent.pk if agent else 0, {
            "nom": (agent.get_full_name() or agent.username) if agent else "Sans responsable",
            "mandats": 0, "actes": 0, "honoraires": 0})

    for m in mandats:
        if _dans(_jour(m.signe_le), periode):
            ligne(m.responsable)["mandats"] += 1
    for v in les_ventes:
        if v.etat == Vente.Etat.ACTE and _dans(v.acte_le, periode):
            une = ligne(v.responsable or v.mandat.responsable)
            une["actes"] += 1
            une["honoraires"] += honoraires(v)
    return sorted(lignes.values(), key=lambda l: (-l["honoraires"], -l["mandats"], l["nom"])) if len(lignes) > 1 else []
