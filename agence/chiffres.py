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
PRET_JOURS = 7  # prévenir une semaine avant la date limite du prêt
TVA = 20  # pour cent : les honoraires se lisent aussi hors taxes
EN_COURS = (Vente.Etat.OFFRE_ACCEPTEE, Vente.Etat.COMPROMIS)
CANAUX = {"site": "Site", "application": "Application", "telephone": "Téléphone", "téléphone": "Téléphone",
          "google": "Google", "instagram": "Instagram", "recommandation": "Bouche-à-oreille"}


def bornes(cle, jour):
    """La période glissante qui finit aujourd'hui, et celle de même durée juste avant."""
    jours = PERIODES.get(cle, PERIODES[DEFAUT])[1]
    debut = jour - timedelta(days=jours - 1)
    return (debut, jour), (debut - timedelta(days=jours), debut - timedelta(days=1))


def _a_lui(requete, utilisateur, libres=False):
    """Le titulaire lit les chiffres de l'agence ; un négociateur lit les siens, et seulement les siens.

    « libres » : avec ce qui n'a encore personne (les demandes : chacun doit pouvoir les rappeler)."""
    if utilisateur.role == Utilisateur.Role.NEGOCIATEUR:
        from django.db.models import Q
        return requete.filter(Q(responsable=utilisateur) | Q(responsable__isnull=True) if libres
                              else Q(responsable=utilisateur))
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
    for lien in sorted(maison.proprietaires.all(), key=lambda l: l.pk):
        if lien.personne.origine:
            return canal(lien.personne.origine)
    return canal("")


def maisons_prises():
    """Les maisons qui ne sont plus à vendre alors que leur mandat est encore « signé » : une vente court, même
    suivie par un collègue (on ne lit que l'identifiant), ou la commune a préempté."""
    return set(Vente.objects.filter(etat__in=EN_COURS + (Vente.Etat.PREEMPTION,))
               .values_list("mandat__maison_id", flat=True))


def _moyenne(valeurs):
    """La moyenne de ce qui a un sens : une durée négative est une date mal saisie, elle ne compte pas."""
    valeurs = [v for v in valeurs if v is not None and v >= 0]
    return round(sum(valeurs) / len(valeurs)) if valeurs else None


def hors_taxes(montant):
    return round(montant * 100 / (100 + TVA))


def _faits(utilisateur):
    """Tout ce qui se date, relu une fois : la période ne fait ensuite que trier."""
    demandes = list(_a_lui(Demande.objects.all(), utilisateur, libres=True))
    estimations = list(_a_lui(Estimation.objects.filter(remise_le__isnull=False), utilisateur))
    mandats = list(_a_lui(Mandat.objects.filter(numero__isnull=False, signe_le__isnull=False), utilisateur)
                   .exclude(etat=Mandat.Etat.RETRACTE).select_related("maison", "responsable")
                   .prefetch_related("maison__demandes", "maison__proprietaires__personne"))
    les_ventes = list(_a_lui(Vente.objects.all(), utilisateur)
                      .select_related("offre", "mandat__maison", "mandat__responsable", "responsable"))
    visites = [_jour(c) for c in _a_lui(Visite.objects.filter(annulee_le__isnull=True, creneau__lte=timezone.now()),
                                        utilisateur).values_list("creneau", flat=True)]
    return demandes, estimations, mandats, les_ventes, visites


def _vendeur(demande):
    return demande.objet == "estimation"


def _compte(faits, periode):
    demandes, estimations, mandats, les_ventes, visites = faits
    return {
        "visites": sum(_dans(v, periode) for v in visites),
        "demandes": sum(_vendeur(d) and _dans(_jour(d.recue_le), periode) for d in demandes),
        "estimations": sum(_dans(e.remise_le, periode) for e in estimations),
        "mandats": sum(_dans(_jour(m.signe_le), periode) for m in mandats),
        "accords": sum(_dans(accord_le(v), periode) for v in les_ventes),
        "compromis": sum(_dans(v.compromis_le, periode) for v in les_ventes),
        "actes": sum(v.etat == Vente.Etat.ACTE and _dans(v.acte_le, periode) for v in les_ventes),
    }


ETAPES = (("demandes", "Demandes d’estimation"), ("estimations", "Estimations remises"), ("mandats", "Mandats signés"),
          ("visites", "Visites faites"), ("accords", "Offres acceptées"), ("compromis", "Compromis signés"), ("actes", "Actes signés"))


def _ecart(vente):
    """Le prix vendu par rapport au prix du mandat, en dixièmes de pour cent."""
    return round(1000 * (ventes.prix(vente) - vente.mandat.prix) / vente.mandat.prix) if vente.mandat.prix else None


def tableau(utilisateur, cle=DEFAUT, maintenant=None):
    """Tout l'écran, pour la personne qui le lit."""
    maintenant = maintenant or timezone.now()
    jour = timezone.localdate(maintenant)
    cle = cle if cle in PERIODES else DEFAUT
    periode, avant = bornes(cle, jour)
    faits = _faits(utilisateur)
    demandes, estimations, mandats, les_ventes, _ = faits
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
    prises = maisons_prises()
    en_vente = [m for m in mandats if m.etat == Mandat.Etat.SIGNE and m.maison_id not in prises]
    ages = [(jour - _jour(m.signe_le)).days for m in en_vente]
    signes = sum(honoraires(v) for v in actes)
    a_venir = sorted(v.acte_prevu_le for v in sous_compromis if v.acte_prevu_le and v.acte_prevu_le >= jour)
    argent = {
        "signes": signes, "signes_ht": hors_taxes(signes), "signes_nombre": len(actes),
        "signes_avant": sum(honoraires(v) for v in actes_avant),
        "compromis": sum(honoraires(v) for v in sous_compromis), "compromis_nombre": len(sous_compromis),
        "prochain_acte": a_venir[0] if a_venir else None, "dernier_acte": a_venir[-1] if len(a_venir) > 1 else None,
        "en_retractation": sum(bool(v.fin_retractation_acheteur) and v.fin_retractation_acheteur >= jour
                               and not v.retractation_passee_le for v in sous_compromis),
        "age_moyen": _moyenne(ages), "age_max": max(ages, default=None),
        "prets_attendus": sum(ventes.a_un_pret(v) and not v.pret_obtenu_le for v in sous_compromis),
        "accords": sum(honoraires(v) for v in accord_seul), "accords_nombre": len(accord_seul),
        "a_vendre": sum(offres.honoraires(m.prix, m) for m in en_vente if m.prix), "a_vendre_nombre": len(en_vente),
        "sans_prix": sum(not m.prix for m in en_vente),
    }

    # Le rythme : les demandes dont le délai de rappel est passé, et les ventes allées jusqu'à l'acte.
    echues = [d for d in demandes if _dans(_jour(d.recue_le), periode)
              and horaires.ajouter_heures_ouvrees(d.recue_le, RAPPEL_HEURES) <= maintenant]
    limite = {d.pk: horaires.ajouter_heures_ouvrees(d.recue_le, RAPPEL_HEURES) for d in echues}
    remises = [e for e in estimations if _dans(e.remise_le, periode)]
    signatures = {}
    for m in mandats:
        signatures.setdefault(m.maison_id, []).append(_jour(m.signe_le))
    # Les visites qui ont mené à la vente : faites jusqu'au jour de l'accord.
    creneaux = {}
    if actes:
        for maison, creneau in Visite.objects.filter(maison__in=[v.mandat.maison_id for v in actes],
                                                     annulee_le__isnull=True).values_list("maison_id", "creneau"):
            creneaux.setdefault(maison, []).append(_jour(creneau))
    nombre_visites = [sum(c <= (accord_le(v) or v.acte_le) for c in creneaux.get(v.mandat.maison_id, []))
                      for v in actes]
    nombre_visites = [n for n in nombre_visites if n]  # zéro visite avant une vente : des visites non saisies
    delais = {
        "rappelees": len(echues), "a_temps": sum(bool(d.traitee_le) and d.traitee_le <= limite[d.pk] for d in echues),
        "jamais": sum(not d.traitee_le for d in echues),
        "remises": len(remises), "remises_recentes": sum((jour - e.remise_le).days < 30 for e in remises), "devenues_mandat": sum(any(s >= e.remise_le for s in signatures.get(e.maison_id, [])) for e in remises),
        "mandat_accord": _moyenne([(accord_le(v) - _jour(v.mandat.signe_le)).days for v in actes
                                   if v.mandat.signe_le and accord_le(v)]),
        "accord_acte": _moyenne([(v.acte_le - accord_le(v)).days for v in actes if accord_le(v)]),
        "mandat_acte": _moyenne([(v.acte_le - _jour(v.mandat.signe_le)).days for v in actes if v.mandat.signe_le]),
        "visites": int(sum(nombre_visites) / len(nombre_visites) + 0.5) if nombre_visites else None,
        "ecart": None, "ventes": len(actes),
    }
    ecarts = [e for e in map(_ecart, actes) if e is not None]
    if ecarts:
        delais["ecart"] = round(sum(ecarts) / len(ecarts)) / 10

    # D'où viennent les vendeurs, les mandats et les acheteurs de la période.
    sources = {}
    for d in demandes:
        if _dans(_jour(d.recue_le), periode):
            sources.setdefault(canal(d.canal), [0, 0, 0])[0 if _vendeur(d) else 2] += 1
    for m in mandats:
        if _dans(_jour(m.signe_le), periode):
            sources.setdefault(origine(m.maison), [0, 0, 0])[1] += 1
    origines = [{"nom": nom, "vendeurs": n[0], "mandats": n[1], "acheteurs": n[2]}
                for nom, n in sorted(sources.items(), key=lambda s: (-s[1][1], -s[1][0], -s[1][2], s[0]))]

    return {"cle": cle, "periode": periode, "avant": avant, "fil": fil, "argent": argent, "delais": delais,
            "origines": origines, "alertes": alertes(utilisateur, mandats, en_cours, maintenant, prises),
            "equipe": equipe(utilisateur, mandats, les_ventes, periode),
            "vide": not any(ici.values())}


def _alerte(cle, lignes, un, plusieurs, maisons=()):
    return {"cle": cle, "nombre": len(lignes), "maisons": list(maisons), "nom": un if len(lignes) == 1 else plusieurs}


def alertes(utilisateur, mandats=None, en_cours=None, maintenant=None, prises=None):
    """Ce qui décroche aujourd'hui, quelle que soit la période affichée."""
    maintenant = maintenant or timezone.now()
    if mandats is None:  # pour le compteur de l'écran « Aujourd'hui » : le strict nécessaire
        mandats = list(_a_lui(Mandat.objects.filter(numero__isnull=False, signe_le__isnull=False), utilisateur)
                       .exclude(etat=Mandat.Etat.RETRACTE).select_related("maison"))
        en_cours = list(_a_lui(Vente.objects.filter(etat__in=EN_COURS), utilisateur)
                        .select_related("offre", "mandat__maison"))
    maisons_prises = globals()['maisons_prises']() if prises is None else prises
    jour = timezone.localdate(maintenant)
    lignes = []
    tard = [d for d in demandes_sans_reponse(utilisateur)
            if horaires.ajouter_heures_ouvrees(d.recue_le, RAPPEL_HEURES) < maintenant]
    if utilisateur.role == Utilisateur.Role.NEGOCIATEUR:
        tard = [d for d in tard if d.responsable_id in (None, utilisateur.pk)]
    if tard:
        lignes.append(_alerte("demandes", tard, "demande attend un rappel depuis plus de deux heures ouvrées",
                              "demandes attendent un rappel depuis plus de deux heures ouvrées"))
    en_vente = [m for m in mandats if m.etat == Mandat.Etat.SIGNE and m.maison_id not in maisons_prises]
    passes = [m for m in en_vente if fin_du_mandat(m) and fin_du_mandat(m) < jour]
    if mandats and not en_vente:
        lignes.append({"cle": "stock", "nombre": 1, "maisons": [], "nom": "Plus aucune maison à vendre"})
    if passes:
        lignes.append(_alerte("echu", passes, "mandat a passé ses trois mois : à revoir avec le vendeur",
                              "mandats ont passé leurs trois mois : à revoir avec le vendeur",
                              [m.maison for m in passes]))
    terme = [m for m in en_vente if fin_du_mandat(m) and jour <= fin_du_mandat(m) <= jour + timedelta(days=TERME_JOURS)]
    if terme:
        lignes.append(_alerte("terme", terme, "mandat arrive au bout de ses trois mois dans les trente jours",
                              "mandats arrivent au bout de leurs trois mois dans les trente jours", [m.maison for m in terme]))
    seuil = maintenant - timedelta(days=SANS_VISITE_JOURS)
    anciens = [m for m in en_vente if m.signe_le <= seuil]
    visitees = set(Visite.objects.filter(maison__in=[m.maison_id for m in anciens], creneau__range=(seuil, maintenant),
                                         annulee_le__isnull=True).values_list("maison_id", flat=True))
    calmes = [m for m in anciens if m.maison_id not in visitees]
    if calmes:
        lignes.append(_alerte("visites", calmes, "maison en vente n’a pas été visitée depuis trois semaines",
                              "maisons en vente n’ont pas été visitées depuis trois semaines",
                              [m.maison for m in calmes]))
    prets = [v for v in en_cours if ventes.pret_en_retard(v, maintenant)]
    if prets:
        lignes.append(_alerte("prets", prets, "vente dont le prêt a dépassé sa date limite",
                              "ventes dont le prêt a dépassé sa date limite", [v.mandat.maison for v in prets]))
    proches = [v for v in en_cours if v.etat == Vente.Etat.COMPROMIS and ventes.a_un_pret(v) and not v.pret_obtenu_le
               and v.pret_avant and jour <= v.pret_avant <= jour + timedelta(days=PRET_JOURS)]
    if proches:
        lignes.append(_alerte("prets_proches", proches, "prêt doit être obtenu dans les sept jours",
                              "prêts doivent être obtenus dans les sept jours", [v.mandat.maison for v in proches]))
    return lignes


def equipe(utilisateur, mandats, les_ventes, periode):
    """Par négociateur, pour le titulaire, dès qu'ils sont plusieurs à porter des dossiers.

    Le mandat va à celui qui l'a rentré, la vente à celui qui l'a menée : ce sont deux colonnes."""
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
            une = ligne(v.responsable)
            une["actes"] += 1
            une["honoraires"] += honoraires(v)
    return sorted(lignes.values(), key=lambda l: (-l["honoraires"], -l["mandats"], l["nom"])) if len(lignes) > 1 else []
