"""Étape 1 du déroulé : l'arrivée d'une demande, et la liste du jour de l'agent."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .horaires import ajouter_heures_ouvrees
from .models import (CompteRendu, Demande, Echange, Financement, Journal, Maison, Mandat, Personne, Reglage, Tache, Utilisateur, Visite,
                     normaliser_telephone, sans_accents)


@transaction.atomic
def recevoir_demande(*, nom, canal, objet, prenom="", courriel="", telephone="", texte="",
                     adresse="", code_postal="", commune="", maison=None, responsable=None, recue_le=None,
                     auteur=None):
    """Toute demande, quel que soit le canal, arrive ici : même liste, même traitement.

    Si une seule fiche a déjà ce courriel ou ce téléphone, la demande s'y rattache.
    S'il y en a plusieurs, une nouvelle fiche est créée et l'agent devra trancher « même personne ? ».
    Quand un agent saisit la demande (« auteur »), seules les fiches qu'il a le droit de voir comptent pour lui :
    une fiche suivie par un collègue ne rattache rien et ne lui dit rien ; le titulaire, qui voit tout, tranchera.
    """
    recue_le = recue_le or timezone.now()
    prenom, nom, telephone, courriel = prenom.strip()[:80], nom.strip()[:120], telephone.strip()[:30], courriel.strip()[:254]
    semblables = list(Personne.doublons_possibles(courriel=courriel, telephone=telephone)[:20])
    if auteur is not None:
        les_siennes = set(a_lui(Personne.objects.filter(pk__in=[p.pk for p in semblables]), auteur)
                          .values_list("pk", flat=True))
        vues = [p for p in semblables if p.pk in les_siennes]
    else:
        vues = semblables
    cachees = len(semblables) - len(vues)
    if len(vues) == 1:
        personne, nouvelle = vues[0], False
    else:
        personne = Personne.objects.create(
            prenom=prenom, nom=nom, courriel=courriel, telephone=telephone, origine=canal, responsable=responsable
        )
        nouvelle = True

    if maison is None and objet == "estimation" and adresse:
        maison = Maison.objects.create(
            adresse=adresse, code_postal=code_postal, commune=commune, responsable=responsable
        )
        Mandat.objects.create(maison=maison, responsable=responsable)

    demande = Demande.objects.create(
        personne=personne, maison=maison, canal=canal, objet=objet, texte=texte,
        recue_le=recue_le, responsable=responsable,
    )
    delai = int(Reglage.valeur_de("rappel_vendeur_heures_ouvrees", "2"))
    Tache.objects.create(
        titre=f"Rappeler {personne} ({objet}, reçu par {canal})"[:200],
        pour_le=ajouter_heures_ouvrees(recue_le, delai), maison=maison, demande=demande, genre="appel",
        responsable=responsable,
    )

    def compte(nombre):
        return "une fiche existante" if nombre == 1 else f"{nombre} fiches existantes"

    if nouvelle and len(vues) > 1:
        Tache.objects.create(titre=f"Même personne ? {personne} ressemble à {compte(len(vues))}"[:200],
                             pour_le=recue_le, responsable=responsable)
    if nouvelle and cachees:
        # Des fiches que l'agent ne voit pas ont ce numéro : seul le titulaire l'apprend, jamais l'agent.
        titulaire = Utilisateur.objects.filter(role=Utilisateur.Role.TITULAIRE, is_active=True).first()
        if titulaire is not None:
            Tache.objects.create(titre=f"Même personne ? {personne} ressemble à {compte(len(semblables))}"[:200],
                                 pour_le=recue_le, responsable=titulaire)
    Journal.objects.create(
        par_ia=False, action="demande reçue", objet=f"Demande {demande.pk}",
        detail=f"{canal}, {objet}, " + ("nouvelle fiche" if nouvelle else "rattachée à une fiche existante"),
    )
    return demande


def prendre_en_charge(personne, utilisateur):
    """Une fiche sans responsable revient à l'agent qui la travaille : ce qu'il y note ne se lit pas chez un collègue."""
    if personne is not None and personne.pk and personne.responsable_id is None and utilisateur is not None:
        personne.responsable = utilisateur
        personne.save(update_fields=["responsable"])


def a_lui(requete, utilisateur, champ="responsable"):
    """Le titulaire voit tout. Un négociateur voit ses dossiers, et ce qui n'est encore à personne."""
    if utilisateur.role != utilisateur.Role.NEGOCIATEUR:
        return requete
    return requete.filter(Q(**{champ: utilisateur}) | Q(**{f"{champ}__isnull": True}))


def comptes_rendus_de(utilisateur):
    """Les comptes rendus qu'il peut lire : ceux des maisons qu'il peut ouvrir, et dont le mandat est à lui ou à personne."""
    return a_lui(a_lui(CompteRendu.objects.all(), utilisateur, "mandat__responsable"), utilisateur,
                 "mandat__maison__responsable")


def demandes_sans_reponse(utilisateur):
    return a_lui(Demande.objects.filter(traitee_le__isnull=True), utilisateur).select_related(
        "personne", "maison").order_by("recue_le")


def liste_du_jour(utilisateur, maintenant=None):
    """L'écran d'accueil de l'agent : ce qu'il y a à faire aujourd'hui, le plus urgent d'abord."""
    maintenant = maintenant or timezone.now()
    debut_de_journee = timezone.localtime(maintenant).replace(hour=0, minute=0, second=0, microsecond=0)
    fin_de_journee = debut_de_journee.replace(hour=23, minute=59, second=59)
    ouvertes = a_lui(Tache.objects.filter(faite_le__isnull=True), utilisateur).select_related(
        "maison", "demande__personne").order_by("pour_le")
    taches = list(ouvertes.filter(pour_le__lte=fin_de_journee))
    tenues = Visite.objects.filter(annulee_le__isnull=True)
    visites = a_lui(tenues.filter(creneau__range=(maintenant, fin_de_journee)), utilisateur)
    passees = a_lui(tenues.filter(creneau__lt=maintenant, retour_saisi_le__isnull=True), utilisateur)
    # Les mandats qui finissent dans le mois : à reparler avec le vendeur avant le terme, pas après.
    echeances = []
    for mandat in a_lui(Mandat.objects.filter(etat=Mandat.Etat.SIGNE, signe_le__isnull=False), utilisateur).select_related("maison"):
        restant = (fin_du_mandat(mandat) - debut_de_journee.date()).days
        point_prevu = mandat.maison.taches.filter(faite_le__isnull=True, titre__startswith="Faire le point").exists()
        if restant <= 30 and not point_prevu:
            echeances.append({"mandat": mandat, "maison": mandat.maison, "jours": restant, "fin": fin_du_mandat(mandat)})
    echeances.sort(key=lambda e: e["jours"])
    a_valider = comptes_rendus_de(utilisateur).filter(valide_par__isnull=True)
    a_envoyer = comptes_rendus_de(utilisateur).filter(valide_par__isnull=False, envoye_le__isnull=True)
    return {
        "comptes_rendus_a_envoyer": list(a_envoyer.select_related("mandat__maison").order_by("semaine_du")),
        "echeances": echeances,
        "a_valider": list(a_valider.select_related("mandat__maison").order_by("semaine_du")),
        "en_retard": [t for t in taches if t.pour_le < maintenant],
        "aujourd_hui": [t for t in taches if t.pour_le >= maintenant],
        "visites": list(visites.select_related("maison").prefetch_related("visiteurs").order_by("creneau")),
        "retours_a_saisir": _en_retard(passees.select_related("maison").prefetch_related("visiteurs")
                                       .order_by("creneau"), maintenant),
        "ensuite": list(ouvertes.filter(pour_le__gt=fin_de_journee)[:5]),
        "demandes_sans_reponse": list(demandes_sans_reponse(utilisateur)),
        "visites_a_preparer": _visites().a_preparer(utilisateur, maintenant),
        "retours_a_dire": _visites().suites_a_dire(utilisateur, maintenant),
    }


def _visites():
    from . import visites
    return visites


@transaction.atomic
def cocher_tache(tache, auteur, maintenant=None):
    """Cocher une tâche. Si c'est un rappel, la demande est répondue du même geste."""
    maintenant = maintenant or timezone.now()
    if tache.faite_le:
        return tache
    tache.faite_le = maintenant
    tache.save(update_fields=["faite_le"])
    if tache.demande_id and not tache.demande.traitee_le:
        tache.demande.traitee_le = maintenant
        tache.demande.save(update_fields=["traitee_le"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="tâche faite", objet=f"Tâche {tache.pk}",
                           detail=tache.titre)
    return tache


@transaction.atomic
def valider_compte_rendu(compte_rendu, auteur):
    """L'agent a lu le compte rendu et l'approuve. L'envoi au vendeur se fait ensuite."""
    if compte_rendu.valide_par_id:
        return compte_rendu
    if not compte_rendu.texte.strip():
        raise ValidationError("Ce compte rendu est vide : écrivez-le avant de le valider.")
    from . import comptes_rendus
    refus = comptes_rendus.controle(compte_rendu)
    if refus:
        raise ValidationError(refus)
    compte_rendu.valide_par = auteur
    compte_rendu.valide_le = timezone.now()
    compte_rendu.save(update_fields=["valide_par", "valide_le"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="compte rendu validé",
                           objet=f"Compte rendu {compte_rendu.pk}", detail=str(compte_rendu.mandat.maison))
    return compte_rendu


@transaction.atomic
def decocher_tache(tache, auteur):
    """Un appui par erreur se rattrape : la tâche revient, et la demande redevient sans réponse."""
    if not tache.faite_le or tache.annulee_le:  # un rendez-vous annulé a été dit à la personne : on en pose un autre
        return tache
    if tache.demande_id and tache.demande.traitee_le == tache.faite_le:
        tache.demande.traitee_le = None
        tache.demande.save(update_fields=["traitee_le"])
    tache.faite_le = None
    tache.save(update_fields=["faite_le"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="tâche rouverte", objet=f"Tâche {tache.pk}",
                           detail=tache.titre)
    return tache


@transaction.atomic
def noter_appel_sans_reponse(tache, auteur, maintenant=None):
    """« Pas joint » : la demande reste sans réponse, et le rappel revient après le délai habituel."""
    maintenant = maintenant or timezone.now()
    delai = int(Reglage.valeur_de("rappel_vendeur_heures_ouvrees", "2"))
    tache.essais += 1
    tache.pour_le = ajouter_heures_ouvrees(maintenant, delai)
    tache.save(update_fields=["essais", "pour_le"])
    if tache.contact:
        # La tentative reste dans l'historique : « vous ne m'avez jamais rappelé » doit pouvoir se vérifier.
        Echange.objects.create(personne=tache.contact, maison=tache.maison, auteur=auteur, quand=maintenant,
                               suite="Pas de réponse")
    Journal.objects.create(auteur=auteur, par_ia=False, action="appel sans réponse", objet=f"Tâche {tache.pk}",
                           detail=f"{tache.titre} (essai {tache.essais})")
    return tache


@transaction.atomic
def corriger_compte_rendu(compte_rendu, auteur, texte):
    """L'agent reprend le texte écrit par l'IA avant de le valider."""
    texte = texte.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(texte) > 4000:  # couper sans le dire ferait valider un texte que l'agent n'a pas écrit
        raise ValidationError(f"Ce texte est trop long ({len(texte)} caractères, 4 000 au plus) : raccourcissez-le.")
    if texte and texte != compte_rendu.texte and not compte_rendu.valide_par_id:
        compte_rendu.texte = texte
        if not compte_rendu.ecrit_par_ia:  # repris par l'agent : le texte ne suit plus les faits tout seul
            from . import comptes_rendus
            compte_rendu.chiffres = dict(compte_rendu.chiffres or {}, repris=True,
                                         base=comptes_rendus.empreinte_des_faits(compte_rendu))
        compte_rendu.save(update_fields=["texte", "chiffres"])
        Journal.objects.create(auteur=auteur, par_ia=False, action="compte rendu corrigé",
                               objet=f"Compte rendu {compte_rendu.pk}", detail=str(compte_rendu.mandat.maison))
    return compte_rendu


SUITES = {"rendez_vous": "Rendez-vous fixé", "relance": "À relancer", "sans_suite": "Sans suite"}


@transaction.atomic
def noter_appel_abouti(tache, auteur, note="", suite="sans_suite", quand=None, maintenant=None):
    """« Joint » : on garde ce qui s'est dit, et la suite se crée d'elle-même.

    Rendez-vous fixé : une tâche à l'heure du rendez-vous, et le dossier du vendeur avance.
    À relancer : un nouveau rappel à la date choisie. Sans suite : rien de plus.
    """
    maintenant = maintenant or timezone.now()
    personne = tache.contact
    cocher_tache(tache, auteur, maintenant)
    echange = Echange.objects.create(personne=personne, maison=tache.maison, auteur=auteur, quand=maintenant,
                                     texte=note.strip(), suite=SUITES.get(suite, ""))
    if suite == "rendez_vous" and quand:
        objet = "d’estimation " if tache.demande_id and tache.demande.objet == "estimation" else ""
        from . import agenda  # sans dossier, le lieu est figé le jour où le rendez-vous est pris : il ne bouge plus seul
        # La maison n'est reportée sur le rendez-vous que si c'est celle de la personne : après une demande de visite,
        # l'adresse du vendeur ne doit pas partir dans un message de rendez-vous.
        la_sienne = tache.maison_id and (objet or tache.maison.proprietaires.filter(personne=personne).exists())
        Tache.objects.create(titre=f"Rendez-vous {objet}avec {personne}"[:200], pour_le=quand,
                             maison=tache.maison if la_sienne else None,
                             personne=personne, genre="rendez_vous", responsable=tache.responsable or auteur,
                             lieu="" if la_sienne else agenda.lieu_de(Tache(personne=personne, demande=tache.demande)))
        mandat = tache.maison.mandats.order_by("-pk").first() if tache.maison_id else None
        if mandat and mandat.etat == Mandat.Etat.DEMANDE:
            from .etats import changer_etat
            changer_etat(mandat, Mandat.Etat.RENDEZ_VOUS, auteur)
        if objet and tache.maison_id:
            from .estimer import prevoir_le_dossier
            prevoir_le_dossier(tache.maison, quand, tache.responsable or auteur, maintenant)
    elif suite == "relance" and quand:
        Tache.objects.create(titre=f"Rappeler {personne}"[:200], pour_le=quand, maison=tache.maison, personne=personne,
                             genre="appel",
                             responsable=tache.responsable or auteur)
    return echange


@transaction.atomic
def saisir_retour_de_visite(visite, auteur, retour, interet="", note_interne="", suite="", quand=None,
                            maintenant=None, avis_prix="", freins=()):
    """Le retour du visiteur, saisi juste après.

    Deux textes : ce que le vendeur lira (sans le nom du visiteur), et la note de l'agent, qui reste à l'agence.
    La suite (seconde visite, à rappeler) crée le rappel.
    """
    from . import visites as regles
    maintenant = maintenant or timezone.now()
    visite = Visite.objects.select_for_update().get(pk=visite.pk)
    if visite.retour_saisi_le and (visite.vendeur_informe_le or visite.visiteur_remercie_le):
        raise ValidationError("Ce retour est déjà parti, au vendeur ou au visiteur : il ne se réécrit plus. "
                              "Ajoutez une note à la maison.")
    if visite.annulee_le or visite.creneau > maintenant:
        raise ValidationError("Le retour se saisit une fois la visite faite.")
    refus = regles.alerte_du_retour(visite, retour)
    if refus:
        raise ValidationError(refus)
    if avis_prix == "correct" and "prix" in freins:
        raise ValidationError("Le prix est coché comme frein : choisissez « Trop cher » comme avis sur le prix, "
                              "ou retirez ce frein. Le vendeur ne peut pas lire les deux.")
    suite = suite if suite in ("seconde_visite", "relance", "offre", "sans_suite") else ""
    a_rappeler = suite in ("seconde_visite", "relance", "offre")
    if a_rappeler and quand is None:
        quand = regles.jour_ouvre_suivant(maintenant).replace(hour=10)
    if a_rappeler and quand <= maintenant:
        raise ValidationError("La date du rappel est déjà passée : choisissez un jour à venir.")
    freins = [cle for cle in regles.FREINS if cle in freins]
    if suite == "sans_suite" and not freins:
        raise ValidationError("Cochez ce qui a freiné : le vendeur doit savoir pourquoi ils ne donnent pas suite.")
    visiteur = visite.visiteurs.order_by("pk").first()
    if visite.retour_saisi_le and visiteur and visite.rappel_le:
        # Correction avant envoi : le rappel né de ce retour est remplacé, pas doublé ; les autres rappels restent.
        Tache.objects.filter(faite_le__isnull=True, genre="appel", personne=visiteur, maison=visite.maison,
                             demande__isnull=True, pour_le=visite.rappel_le,
                             titre__startswith=f"Rappeler {visiteur}"[:200]).delete()
    visite.retour = retour.strip()
    visite.note_interne = note_interne.strip()
    visite.interet = interet if interet in ("fort", "moyen", "faible") else ""
    visite.avis_prix = avis_prix if avis_prix in AVIS_PRIX else ""
    visite.retour_saisi_le = maintenant
    visite.suite, visite.freins = suite, ",".join(freins)
    visite.rappel_le = quand if a_rappeler else None
    visite.save(update_fields=["retour", "note_interne", "interet", "avis_prix", "retour_saisi_le", "suite", "rappel_le",
                               "freins"])
    if visiteur and a_rappeler:
        titre = f"Rappeler {visiteur}"[:150] + {"seconde_visite": " pour une seconde visite, puis proposer le moment au vendeur",
                                                "offre": " pour son offre, puis appeler le vendeur",
                                                "relance": ", puis l’écrire au vendeur"}.get(suite, "")
        Tache.objects.create(titre=titre[:200], pour_le=quand, maison=visite.maison, personne=visiteur, genre="appel",
                             responsable=visite.responsable or auteur)
    Journal.objects.create(auteur=auteur, par_ia=False, action="retour de visite saisi",
                           objet=f"Visite {visite.pk}", detail=str(visite.maison))
    return visite


def _en_retard(les_visites, maintenant):
    """Le retour est promis au vendeur pour le lendemain ouvré : passé ce délai, la ligne le dit."""
    from . import visites as regles
    les_visites = list(les_visites)
    for visite in les_visites:
        visite.en_retard = regles.retour_en_retard(visite, maintenant)
    return les_visites


def _mois(jour):
    from .templatetags.affichage import MOIS
    return MOIS[jour.month - 1]


AVIS_PRIX = {"correct": "prix jugé correct", "cher": "prix jugé trop élevé", "bas": "prix jugé bas"}
QUI_ANNULE = {"visiteur": "par le visiteur", "vendeur": "par le vendeur", "agence": "par l’agence"}


def fin_du_mandat(mandat):
    """Le mandat exclusif dure trois mois, de date à date. None tant qu'il n'est pas signé."""
    if not mandat or not mandat.signe_le or mandat.etat != Mandat.Etat.SIGNE:
        return None
    return terme_si_signe_le(timezone.localdate(mandat.signe_le))


def terme_si_signe_le(jour):
    from calendar import monthrange
    mois, annee = (jour.month + 3 - 1) % 12 + 1, jour.year + (jour.month + 3 - 1) // 12
    return jour.replace(year=annee, month=mois, day=min(jour.day, monthrange(annee, mois)[1]))


def chercher(utilisateur, texte):
    """Un nom, un numéro ou une adresse : les personnes et les maisons qui correspondent."""
    texte = texte.strip()
    if len(texte) < 2:
        return {"personnes": [], "maisons": []}
    mots = sans_accents(texte).split()
    filtre, lieu = Q(), Q()
    for mot in mots:
        filtre &= Q(cle_recherche__contains=mot)
        lieu &= Q(cle_recherche__contains=mot)
    chiffres = normaliser_telephone(texte)
    if len(chiffres) >= 4 and not any(c.isalpha() for c in texte):
        filtre = Q(telephone_normalise__contains=chiffres)
    return {
        "personnes": list(a_lui(Personne.objects.filter(filtre), utilisateur).order_by("nom", "prenom")[:20]),
        "maisons": list(a_lui(Maison.objects.filter(lieu), utilisateur).order_by("commune", "adresse")[:20]),
    }


def historique(personne=None, maison=None, utilisateur=None):
    """Tout ce qui s'est passé avec une personne ou autour d'une maison, le plus récent d'abord.

    Avec « utilisateur » : un négociateur ne lit, sur une fiche ouverte à tous, que ce qui vient de ses dossiers.
    """
    lignes = []
    if personne is not None:
        demandes, echanges = personne.demandes.all(), personne.echanges.all()
        visites = personne.visites.all()
        if utilisateur is not None and utilisateur.role == utilisateur.Role.NEGOCIATEUR:
            demandes, visites = a_lui(demandes, utilisateur), a_lui(visites, utilisateur)
            echanges = echanges.filter(Q(auteur=utilisateur) | Q(auteur__isnull=True, maison__isnull=True)
                                       | Q(maison__responsable=utilisateur))
    else:
        demandes, echanges = maison.demandes.all(), maison.echanges.all()
        visites = maison.visites.all()
    for d in demandes.select_related("personne", "maison"):
        qui = "" if personne is not None else f"{d.personne} · "
        lignes.append({"quand": d.recue_le, "genre": "demande", "titre": f"Demande : {d.objet}",
                       "detail": f"{qui}reçue par {d.canal}", "texte": d.texte})
    for e in echanges.select_related("personne"):
        qui = "" if personne is not None else f" · {e.personne}"
        if e.canal == "message":  # un message parti : gardé mot pour mot, replié dans l'historique
            a_qui = "" if personne is not None else f" à {e.personne}"
            lignes.append({"quand": e.quand, "genre": "message", "titre": f"Message envoyé{a_qui}", "detail": e.suite,
                           "texte": "", "message": e.texte})
            continue
        titre = {"note": "Note", "estimation": "Estimation remise"}.get(
            e.canal, "Appel sans réponse" if e.suite == "Pas de réponse" else "Appel")
        detail = "" if e.suite == "Pas de réponse" else e.suite
        lignes.append({"quand": e.quand, "genre": "appel", "titre": f"{titre}{qui}", "detail": detail,
                       "texte": e.texte})
    faites = Tache.objects.filter(faite_le__isnull=False, genre="")
    faites = faites.filter(personne=personne) if personne is not None else faites.filter(maison=maison)
    if utilisateur is not None:
        faites = a_lui(faites, utilisateur)
    for t in faites:
        lignes.append({"quand": t.faite_le, "genre": "tache", "titre": f"Fait : {t.titre}", "detail": "", "texte": ""})
    for v in visites.select_related("maison").prefetch_related("visiteurs"):
        if v.creneau > timezone.now() and not v.annulee_le:
            continue  # une visite à venir n'est pas encore de l'histoire
        if personne is not None:
            titre = f"Visite : {v.maison.lieu}"
        else:
            titre = "Visite avec " + " et ".join(str(p) for p in v.visiteurs.all())
        detail = {"fort": "Intérêt fort", "moyen": "Intérêt moyen", "faible": "Intérêt faible"}.get(v.interet, "")
        if v.avis_prix in AVIS_PRIX:
            detail = f"{detail}, {AVIS_PRIX[v.avis_prix]}" if detail else AVIS_PRIX[v.avis_prix].capitalize()
        if v.annulee_le:
            par = QUI_ANNULE.get(v.annulee_par, "")
            titre = titre.replace("Visite", "Visite annulée", 1)
            detail = ". ".join(morceau for morceau in (par.capitalize(), v.motif_annulation) if morceau)
        lignes.append({"quand": v.creneau, "genre": "visite", "titre": titre, "detail": detail, "texte": v.retour,
                       "note": v.note_interne})
    if maison is not None:
        for mandat in maison.mandats.filter(signe_le__isnull=False):
            fin = fin_du_mandat(mandat)
            lignes.append({"quand": mandat.signe_le, "genre": "mandat", "titre": "Mandat exclusif signé", "texte": "",
                           "detail": f"Jusqu’au {fin.day} {_mois(fin)} {fin.year}" if fin else ""})
        # Envoyé, le compte rendu figure déjà dans l'historique comme message, avec son texte.
        for cr in CompteRendu.objects.filter(mandat__maison=maison, valide_le__isnull=False, envoye_le__isnull=True):
            lignes.append({"quand": cr.valide_le, "genre": "compte_rendu", "titre": "Compte rendu validé",
                           "detail": "", "texte": ""})
    return sorted(lignes, key=lambda ligne: ligne["quand"], reverse=True)


def sources_du_compte_rendu(compte_rendu, maintenant=None):
    """Ce sur quoi le texte s'appuie : le prix, la durée, les retours de la semaine."""
    from datetime import timedelta
    mandat = compte_rendu.mandat
    debut = compte_rendu.semaine_du
    visites = Visite.objects.filter(maison=mandat.maison, creneau__date__gte=debut, annulee_le__isnull=True,
                                    creneau__date__lt=debut + timedelta(days=7))
    retours = visites.exclude(retour="")
    annoncees = compte_rendu.chiffres.get("visites") if isinstance(compte_rendu.chiffres, dict) else None
    ecart = ""
    if isinstance(annoncees, int) and annoncees != visites.count():
        ecart = (f"Le compte rendu annonce {annoncees} visite{'s' if annoncees > 1 else ''}, "
                 f"{visites.count()} {'sont enregistrées' if visites.count() > 1 else 'est enregistrée'} pour cette semaine-là.")
    jours = None
    if mandat.signe_le:
        jours = ((maintenant or timezone.now()) - mandat.signe_le).days
    # Chaque contrôle donne sa propre alerte : l'agent les voit toutes avant de valider.
    texte = sans_accents(compte_rendu.texte)
    alertes = [ecart] if ecart else []
    if visites.exists() and not retours.exists() and compte_rendu.texte.strip() and compte_rendu.ecrit_par_ia:
        alertes.append("Aucun retour de visite n’est saisi pour cette semaine-là : ce que le texte dit des visiteurs ne "
                       "s’appuie sur rien. Saisissez les retours, ou corrigez le texte.")
    mot = next((m for m in MOTS_ENTHOUSIASTES if sans_accents(m) in texte), "")
    if mot and not visites.filter(interet="fort").exists():
        alertes.append(f"Le texte parle de « {mot} », mais aucune visite de la semaine n’est notée en intérêt fort.")
    if "financement" in texte and any(m in texte for m in ("verifie", "valide", "confirme")):
        if not Financement.objects.filter(personne__visites__in=visites, verifie_le__isnull=False).exists():
            alertes.append("Le texte dit le financement vérifié, mais aucun visiteur de la semaine n’a de "
                           "justificatif noté comme vu.")
    if retours.filter(avis_prix="cher").exists() and not any(m in texte for m in MOTS_DE_PRIX):
        alertes.append("Un visiteur a jugé le prix trop élevé : le texte ne le dit pas au vendeur.")
    saisis = bool(isinstance(compte_rendu.chiffres, dict) and compte_rendu.chiffres.get("saisis"))
    if not saisis and isinstance(compte_rendu.chiffres, dict) and (
            compte_rendu.chiffres.get("demandes") is not None or compte_rendu.chiffres.get("vues") is not None):
        alertes.append("Les demandes et les vues ne sont pas encore relevées par le logiciel : mettez vos chiffres "
                       "avec « Corriger », ou vérifiez ceux-ci.")
    from . import comptes_rendus
    alertes += comptes_rendus.alertes(compte_rendu, maintenant)
    return {"prix": mandat.prix, "jours": jours, "retours": list(retours.order_by("creneau")), "ecart": ecart,
            "alertes": alertes, "visites": visites.count(), "chiffres_saisis": saisis}


MOTS_DE_PRIX = ("trop cher", "trop eleve", "prix eleve", "juge le prix", "jugent le prix", "trouve le prix",
                "trouvent le prix", "au-dessus de leur budget", "au-dessus du marche")
MOTS_ENTHOUSIASTES = ("coup de cœur", "coup de coeur", "très intéressé", "enthousias", "séduit", "conquis",
                      "offre imminente", "prêts à faire une offre")


@transaction.atomic
def statut_parlant(maison, maintenant=None):
    """En une ligne, où en est une maison : la prochaine chose à faire, sinon l'état de son mandat."""
    from .templatetags.affichage import JOURS, MOIS
    prochaine = maison.taches.filter(faite_le__isnull=True).order_by("pour_le").first()
    action = ""
    if prochaine and prochaine.genre == "appel":
        action = "À rappeler"
    elif prochaine and prochaine.genre == "estimation":
        en_cours = maison.estimations.order_by("-pk").first()
        action = "Estimation à remettre" if en_cours and en_cours.prix_conseille else "Estimation à préparer"
    elif prochaine and prochaine.genre == "rendez_vous":
        jour = timezone.localtime(prochaine.pour_le)
        action = f"Rendez-vous {JOURS[jour.weekday()]} {jour.day} {MOIS[jour.month - 1]}"
    mandat = maison.mandats.order_by("-pk").first()
    if mandat is None:
        return action
    if mandat.etat == Mandat.Etat.DEMANDE:
        return action or "Estimation demandée"
    if mandat.etat == Mandat.Etat.SIGNE:
        etat = "Mandat exclusif signé" if mandat.exclusif else "Mandat signé"
        from . import offres  # ici pour éviter un import en rond
        if offres.acceptee_de(maison):
            etat = "Offre acceptée"
        elif offres.en_cours(maison).exists():
            etat = "Offre en cours"
    else:
        etat = mandat.get_etat_display()
    return f"{etat} · {action[0].lower()}{action[1:]}" if action else etat


def rattachement(personne, utilisateur=None):
    """En une ligne, ce qui relie une personne à l'agence : sa maison, ou la maison qu'elle a visitée ou demandée.

    Pour un négociateur, seules ses propres visites et demandes comptent : rien d'un dossier de collègue.
    """
    from .templatetags.affichage import JOURS
    sien = (lambda requete: a_lui(requete, utilisateur)) if utilisateur is not None else (lambda requete: requete)
    propriete = personne.proprietes.select_related("maison").filter(
        maison__in=sien(Maison.objects.all())).first()
    if propriete:
        return propriete.maison.adresse
    visite = sien(personne.visites.all()).select_related("maison").order_by("-creneau").first()
    if visite:
        jour = JOURS[timezone.localtime(visite.creneau).weekday()]
        interet = f", intérêt {visite.interet}" if visite.interet else ""
        return f"Visite de {jour}{interet} · {visite.maison.adresse}"
    demande = sien(personne.demandes.all()).select_related("maison").filter(maison__isnull=False).order_by("-recue_le").first()
    if demande:
        debut = "Souhaite visiter" if demande.objet == "visite" else "Estimation demandée"
        return f"{debut} · {demande.maison.adresse}"
    return personne.telephone or personne.courriel
