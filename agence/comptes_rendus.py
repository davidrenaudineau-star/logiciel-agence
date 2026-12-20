"""Le compte rendu de la semaine, pour le vendeur.

Chaque lundi, le logiciel prépare pour chaque mandat signé le point de la semaine écoulée, à partir de ce qui est
enregistré : l'annonce, les visites et leurs retours, ce qui est prévu, les pièces qui manquent. Il n'invente rien
et ne donne pas de conseil : l'agent relit, complète s'il le veut, valide, puis l'envoie. Ce qui est parti est gardé.
"""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import courriers, pieces
from .models import CompteRendu, Journal, Mandat, Visite

JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")


def _insecable(texte):
    """Un montant, une heure ou la signature ne se coupent pas en fin de ligne : « 895 000 € », « 14 h 30 »."""
    import re
    texte = re.sub(r"(?<=\d) (?=\d{3}(?!\d))", "\u202f", texte)
    texte = re.sub(r"(?<=\d) (?=(€|h\b|%))", "\u00a0", texte)
    texte = re.sub(r"(?<=\d\u00a0h) (?=\d\d\b)", "\u00a0", texte)
    return re.sub(r" (?=[·?!])", "\u00a0", texte)


def _sans_insecable(texte):
    return (texte or "").replace("\u202f", " ").replace("\u00a0", " ")


def empreinte(texte):
    """De quoi savoir que le texte validé ou noté comme envoyé est bien celui que l'écran montrait."""
    import hashlib
    return hashlib.sha256(_sans_insecable(texte).replace("\r\n", "\n").strip().encode()).hexdigest()[:16]


def lundi_de(jour):
    return jour - timedelta(days=jour.weekday())


def _jour(jour):
    """« mardi 15 décembre » : le jour de la semaine, puis la date."""
    return pieces._jour_long(jour)


def _heure(moment):
    local = timezone.localtime(moment)
    return f"{local.hour} h" + (f" {local.minute:02d}" if local.minute else "")


def titre(compte_rendu):
    debut = compte_rendu.semaine_du
    return f"Compte rendu de la semaine du {_jour(debut).split(' ', 1)[1]}"


def _annonce(mandat, fin):
    """Où en est l'annonce, dit au vendeur : seulement ce qui est enregistré."""
    from .models import Annonce
    maison = mandat.maison
    annonce = getattr(mandat, "annonce", None)
    if annonce is None or annonce.etat == Annonce.Etat.PREPARATION:
        if pieces.manques(maison, "annonce"):
            return "Votre annonce est en préparation : il reste des documents à réunir avant de la mettre en ligne."
        return "Votre annonce est en préparation : elle vous sera envoyée pour accord avant toute diffusion."
    if annonce.etat == Annonce.Etat.AVANT_PREMIERE:
        return ("Votre annonce est présentée en avant-première aux acheteurs que nous suivons déjà, avant sa mise "
                "en ligne.")
    if annonce.etat == Annonce.Etat.SUSPENDUE:
        return "Votre annonce est suspendue pour le moment."
    if annonce.etat == Annonce.Etat.RETIREE:
        return "Votre annonce est retirée des sites."
    sites = list(annonce.parutions.filter(retiree_le__isnull=True, parue_le__lt=fin).order_by("parue_le"))
    if not sites:
        return "Votre annonce est validée : je la dépose sur les sites d’annonces."
    depuis = sites[0].parue_le
    return (f"Votre annonce est en ligne depuis le {_jour(depuis).split(' ', 1)[1]} ("
            + ", ".join(s.site for s in sites) + ").")


def _lisible(visite):
    """Le retour tel qu'il peut être lu par le vendeur : rien si le contrôle des retours le refuserait aujourd'hui."""
    from . import visites
    return "" if visites.alerte_du_retour(visite, visite.retour) else visite.retour.strip()


def _visite_d_avant(visite):
    """La visite précédente de la même maison par les mêmes acheteurs, ou rien."""
    from . import visites
    premier = visite.visiteurs.order_by("pk").first()
    if premier is None:
        return None
    return visites._tenues(premier, visite.maison).filter(  # seulement une visite que le vendeur avait acceptée
        creneau__lt=visite.creneau, vendeur_d_accord_le__isnull=False).order_by("-creneau").first()


def _dit(visite):
    """Le retour tel que le point le reprend : « Ils ont aimé… » devient « les visiteurs ont aimé… » après la date."""
    retour = _lisible(visite)
    return "les visiteurs " + retour[4:] if retour.startswith("Ils ") else retour


def _de_la_visite(visite, echeance=""):
    """Une visite, en une ou deux phrases : ce que l'agent a écrit pour le vendeur, puis l'avis et la suite."""
    from . import visites
    jour = _jour(timezone.localdate(visite.creneau)).capitalize()
    avant = _visite_d_avant(visite)
    venus = f"des acheteurs venus {_jour(timezone.localdate(avant.creneau))}" if avant else ""
    retour = _dit(visite) if visite.retour_saisi_le else ""
    if not retour:
        debut = (f"{jour} : les acheteurs venus {_jour(timezone.localdate(avant.creneau))} sont revenus pour une "
                 "nouvelle visite." if avant else f"{jour} : la visite a eu lieu.")
        return f"{debut} Je vous donne leur retour dès que je l’ai" + (f", au plus tard {echeance}." if echeance else ".")
    if avant:
        jour += f", nouvelle visite {venus}"
    avis = [morceau for morceau in (
        {"fort": "sont très intéressés", "moyen": "sont moyennement intéressés",
         "faible": "sont peu intéressés"}.get(visite.interet, ""),
        {"correct": "trouvent le prix correct", "cher": "trouvent le prix élevé",
         "bas": "trouvent le prix bas"}.get(visite.avis_prix, "")) if morceau]
    suite = {"seconde_visite": "Ils souhaitent revenir.", "offre": "Ils réfléchissent à une offre.",
             "relance": "Ils réfléchissent encore.", "sans_suite": "Ils ne donnent pas suite."}.get(visite.suite, "")
    if visite.suite == "seconde_visite" and "revien" in retour.lower():
        suite = ""  # le retour le dit déjà
    if retour[-1] not in ".!?…":
        retour += "."
    freins = visites.freins_dits(visite)  # dits ici comme dans le retour envoyé seul : le vendeur ne lit pas moins
    frein = (f"Ce qui les {'a arrêtés' if visite.suite == 'sans_suite' else 'fait hésiter'} : {pieces._liste(freins)}."
             if freins else "")
    return " ".join(morceau for morceau in (f"{jour} : {retour}", f"Ils {' et '.join(avis)}." if avis else "", frein,
                                            suite) if morceau)


def _de_l_annulation(visite):
    jour = _jour(timezone.localdate(visite.creneau))
    cause = ("les visiteurs ne sont pas venus" if visite.motif_annulation == "N’est pas venu" else
             {"visiteur": "annulée par les visiteurs", "vendeur": "annulée à votre demande",
              "agence": "annulée par l’agence"}.get(visite.annulee_par, "annulée"))
    return f"La visite prévue {jour} n’a pas eu lieu : {cause}."


def _pieces(maison, partis=()):
    """Les documents qui manquent encore pour la vente : ceux du vendeur, puis les diagnostics à faire établir.

    Si le point précédent, parti chez le vendeur, donnait déjà la même liste, elle n'est pas répétée.
    """
    toutes = pieces.lignes(maison)
    du_vendeur = [l["ligne"].cle for l in pieces._attendues_du_vendeur(toutes) if l["quand"] != "utile"]
    if {"dommages", "travaux"} <= set(du_vendeur):  # les mêmes travaux : dits une seule fois
        du_vendeur = [cle for cle in du_vendeur if cle != "travaux"]
        noms = ["les papiers de vos travaux (autorisations, factures, assurances)" if cle == "dommages"
                else pieces.DANS_L_ACCUSE.get(cle, pieces._minuscule(pieces.PAR_CLE[cle].nom)) for cle in du_vendeur]
    else:
        noms = [pieces.DANS_L_ACCUSE.get(cle, pieces._minuscule(pieces.PAR_CLE[cle].nom)) for cle in du_vendeur]
    noms.sort(key=lambda mot: "si vous l’avez" in mot)
    autres = [pieces._minuscule(l["ligne"].nom) for l in toutes
              if l["manque"] and l["quand"] != "utile" and l["ligne"].par != "vendeur"]
    phrases = []
    if noms:
        phrases.append("Pour le dossier du notaire, il me manque encore de votre côté : " + pieces._liste(noms) + ".")
    if autres:
        phrases.append(("Il reste aussi un diagnostic à faire établir : " if len(autres) == 1 else
                        "Il reste aussi des diagnostics à faire établir : ") + pieces._liste(autres)
                       + ". Je m’en occupe : rien n’est commandé sans votre accord sur le devis.")
    # Le dernier point parti qui donnait cette même liste en entier : on y renvoie, sans la répéter.
    deja = next((quand for texte, quand in partis if all(phrase in _sans_insecable(texte) for phrase in phrases)), None)
    if phrases and deja:
        restes = []
        if noms:
            restes.append("il me manque toujours " + ("un document" if len(noms) == 1 else f"{len(noms)} documents")
                          + " de votre côté")
        if autres:
            restes.append(("un diagnostic reste" if len(autres) == 1 else f"{len(autres)} diagnostics restent")
                          + " à faire établir")
        return ["Dossier du notaire : rien de nouveau depuis le dernier point, " + " et ".join(restes)
                + f". La liste est dans mon point du {_jour(timezone.localdate(deja))} ; je vous la renvoie si vous "
                "le souhaitez."]
    return [" ".join(phrases)] if phrases else []


def _deja_partis(mandat, debut):
    """Les points partis chez le vendeur avant cette semaine, du plus récent au plus ancien : (texte, date d'envoi)."""
    avant = CompteRendu.objects.filter(mandat=mandat, semaine_du__lt=debut, envoye_le__isnull=False).order_by(
        "-semaine_du")[:16]
    return [(parti(point) or point.texte, point.envoye_le) for point in avant]


def _prochain_point(fin, maintenant):
    """Le jour du prochain point : le lundi qui suit, ou le premier jour ouvré après lui s'il est férié."""
    from .horaires import est_ferie
    jour = max(fin, lundi_de(timezone.localdate(maintenant))) + timedelta(days=7)
    while est_ferie(jour) or jour.weekday() > 4:
        jour += timedelta(days=1)
    return jour


def faits(mandat, debut, maintenant=None):
    """Ce que le logiciel sait de la semaine. Le vendeur ne lit que les visites dont il a eu connaissance."""
    from .models import Rapprochement
    maintenant = maintenant or timezone.now()
    fin = debut + timedelta(days=7)
    de_la_maison = Visite.objects.filter(maison=mandat.maison)
    semaine = de_la_maison.filter(creneau__date__gte=debut, creneau__date__lt=fin)
    return {
        "tenues": list(semaine.filter(annulee_le__isnull=True, vendeur_d_accord_le__isnull=False,
                                      creneau__lt=maintenant).order_by("creneau")),
        "annulees": list(semaine.filter(annulee_le__isnull=False, connu_vendeur__isnull=False).order_by("creneau")),
        "a_venir": list(de_la_maison.filter(annulee_le__isnull=True, vendeur_d_accord_le__isnull=False,
                                            creneau__gt=maintenant, creneau__date__lt=fin + timedelta(days=14))
                        .order_by("creneau")),
        "prix": list(de_la_maison.filter(annulee_le__isnull=True, retour_saisi_le__isnull=False, creneau__date__lt=fin,
                                         vendeur_d_accord_le__isnull=False)
                     .exclude(avis_prix="").values_list("avis_prix", flat=True)),
        "proposees": Rapprochement.objects.filter(maison=mandat.maison, propose_le__date__gte=debut,
                                                  propose_le__date__lt=fin).count(),
    }


def rediger(mandat, debut, maintenant=None):
    """Le texte de la semaine et ses chiffres, d'après ce qui est enregistré. Rien d'autre."""
    from .parcours import fin_du_mandat
    maintenant = maintenant or timezone.now()
    f = faits(mandat, debut, maintenant)
    fin = debut + timedelta(days=7)
    dimanche = fin - timedelta(days=1)
    # Un point rattrapé parle d'une semaine plus ancienne : il ne dit pas « la semaine dernière ».
    quand = "la semaine dernière" if fin == lundi_de(timezone.localdate(maintenant)) else "cette semaine-là"
    lignes = [f"Voici le point de la semaine du {_jour(debut)} au {_jour(dimanche)} pour votre maison.",
              _annonce(mandat, fin)]
    tenues = f["tenues"]
    annonce = getattr(mandat, "annonce", None)
    # Tant que l'annonce n'est pas montrée, l'absence de visite ne se commente pas.
    diffusee = annonce is not None and annonce.etat in ("avant_premiere", "en_ligne")
    if f["proposees"]:
        lignes.append(f"{quand.capitalize()}, j’ai proposé votre maison à "
                      + ("un acheteur que nous suivons." if f["proposees"] == 1 else
                         f"{f['proposees']} acheteurs que nous suivons."))
    if tenues:
        nombre = "Une visite a eu lieu" if len(tenues) == 1 else f"{len(tenues)} visites ont eu lieu"
        terme_ = fin_du_mandat(mandat)
        echeance = "" if terme_ and terme_ < fin else _jour(_prochain_point(fin, maintenant))
        lignes.append(f"{nombre} {quand}.")
        lignes += [_de_la_visite(v, echeance) for v in tenues]
    elif diffusee:
        lignes.append(f"Il n’y a pas eu de visite {quand}.")
    if f["annulees"]:
        lignes.append("\n".join(_de_l_annulation(v) for v in f["annulees"][:4]))
    if f["a_venir"]:
        moments = [f"{_jour(timezone.localdate(v.creneau))} à {_heure(v.creneau)}" for v in f["a_venir"]]
        lignes.append(("Prochaine visite prévue : " if len(moments) == 1 else "Prochaines visites prévues : ")
                      + pieces._liste(moments) + ".")
    elif diffusee:
        lignes.append("Aucune visite n’est prévue pour l’instant : je vous propose le moment dès qu’une demande arrive.")
    chers = len([avis for avis in f["prix"] if avis == "cher"])
    if chers and len(f["prix"]) >= 3:  # sur un ou deux retours, le chiffre alarmerait pour rien
        lignes.append(f"Depuis le début de la vente, {chers} retour{'s' if chers > 1 else ''} sur {len(f['prix'])} "
                      f"{'jugent' if chers > 1 else 'juge'} le prix élevé.")
    lignes += _pieces(mandat.maison, _deja_partis(mandat, debut))
    terme = fin_du_mandat(mandat)
    if terme and terme < fin:  # il n'y aura pas d'autre point : on ne le promet pas
        lignes.append(f"Votre mandat est arrivé à son terme le {_jour(terme).split(' ', 1)[1]}. Une question ? Appelez-moi.")
    else:
        lignes.append(f"Prochain point {_jour(_prochain_point(fin, maintenant))}. Une question d’ici là ? Appelez-moi.")
    return {"visites": len(tenues)}, "\n\n".join(lignes)


def _repris(compte_rendu):
    return bool(isinstance(compte_rendu.chiffres, dict) and compte_rendu.chiffres.get("repris"))


def empreinte_des_faits(compte_rendu, maintenant=None):
    import hashlib
    return hashlib.sha256(rediger(compte_rendu.mandat, compte_rendu.semaine_du, maintenant)[1].encode()).hexdigest()[:16]


def rafraichir(compte_rendu, maintenant=None, force=False):
    """Tant que l'agent n'a ni repris ni validé le texte, il suit les faits : un retour saisi après coup y entre."""
    if compte_rendu.valide_par_id or compte_rendu.ecrit_par_ia or (_repris(compte_rendu) and not force):
        return compte_rendu
    chiffres, texte = rediger(compte_rendu.mandat, compte_rendu.semaine_du, maintenant)
    gardes = {cle: valeur for cle, valeur in (compte_rendu.chiffres or {}).items() if cle in ("vues", "demandes", "saisis")}
    chiffres.update(gardes)
    if texte != compte_rendu.texte or chiffres != compte_rendu.chiffres:
        compte_rendu.texte, compte_rendu.chiffres = texte, chiffres
        compte_rendu.save(update_fields=["texte", "chiffres"])
    return compte_rendu


def alertes(compte_rendu, maintenant=None):
    """Ce que l'agent doit voir avant de valider un point préparé par le logiciel."""
    if compte_rendu.ecrit_par_ia or compte_rendu.valide_par_id:
        return []
    mandat = compte_rendu.mandat
    f = faits(mandat, compte_rendu.semaine_du, maintenant)
    liste = []
    for visite in f["tenues"]:
        jour = _jour(timezone.localdate(visite.creneau))
        if not visite.retour_saisi_le and _visite_d_avant(visite):
            liste.append(f"Nouvelle visite de {jour} sans retour saisi : appelez ces acheteurs avant d’envoyer, "
                         "c’est ce que le vendeur attend le plus.")
        elif not visite.retour_saisi_le:
            liste.append(f"Le retour de la visite de {jour} n’est pas saisi : le point dira seulement qu’il suivra. "
                         "Saisissez-le d’abord si vous l’avez.")
        elif not _lisible(visite):
            liste.append(f"Le retour de la visite de {jour} nomme le visiteur ou donne ses coordonnées : il n’est pas "
                         "repris dans le point. Corrigez-le sur la fiche de la visite.")
        if visite.a_taire:
            liste.append(f"Visite de {jour} : les visiteurs ont demandé de ne pas transmettre « {visite.a_taire} ».")
    annonce = getattr(mandat, "annonce", None)
    if not f["tenues"] and annonce is not None and annonce.etat in ("avant_premiere", "en_ligne") and not _repris(compte_rendu):
        liste.append("Semaine sans visite : c’est celle où le vendeur attend votre avis. Ajoutez-le avec « Corriger ».")
    if _repris(compte_rendu) and compte_rendu.chiffres.get("base") not in (None, empreinte_des_faits(compte_rendu, maintenant)):
        liste.append("Depuis votre correction, les faits ont changé (retour saisi, visite ajoutée ou annulée) : "
                     "relisez votre texte, ou repartez du texte à jour.")
    return liste


def _mots_du_gabarit(compte_rendu):
    """Les mots que le logiciel écrit lui-même (jours, mois, formules) : ils ne nomment personne, même si un visiteur
    s'appelle Lundi, Avril ou Point. Les retours des visites n'en font pas partie."""
    import re
    from . import visites
    texte = rediger(compte_rendu.mandat, compte_rendu.semaine_du)[1]
    for retour in Visite.objects.filter(maison=compte_rendu.mandat.maison).exclude(retour="").values_list("retour", flat=True):
        texte = texte.replace(retour.strip(), " ").replace(retour.strip()[4:] or retour.strip(), " ")
    return frozenset(visites._lettres(mot) for mot in re.findall(r"[^\W\d_]+", texte))


def controle(compte_rendu, texte=None):
    """Pourquoi ce texte ne peut pas partir chez le vendeur : il nomme un visiteur, donne ses coordonnées ou son budget,
    ou répète ce que le visiteur a demandé de taire."""
    from . import visites
    texte = compte_rendu.texte if texte is None else texte
    connus = _mots_du_gabarit(compte_rendu)
    for visite in Visite.objects.filter(maison=compte_rendu.mandat.maison).prefetch_related("visiteurs"):
        refus = visites.alerte_du_retour(visite, texte, connus) or visites.a_taire_dit(visite, texte)
        if refus:
            return refus
    return ""


def preparer(maintenant=None):
    """Chaque lundi : le compte rendu de la semaine écoulée, pour chaque mandat signé avant ce lundi et encore en cours.

    Si une semaine a passé sans que le logiciel soit ouvert, le point manqué est préparé lui aussi : il est promis.
    """
    from .parcours import fin_du_mandat
    maintenant = maintenant or timezone.now()
    ce_lundi = lundi_de(timezone.localdate(maintenant))
    faits_ = []
    mandats = Mandat.objects.filter(etat=Mandat.Etat.SIGNE, signe_le__isnull=False).select_related("maison")
    for mandat in mandats:
        terme = fin_du_mandat(mandat)
        deja = set(CompteRendu.objects.filter(mandat=mandat).values_list("semaine_du", flat=True))
        semaines = [ce_lundi - timedelta(days=7)]
        if deja and ce_lundi - timedelta(days=14) > max(deja):
            semaines.insert(0, ce_lundi - timedelta(days=14))  # le point de la semaine d'avant a été manqué
        for semaine in semaines:
            if timezone.localdate(mandat.signe_le) >= semaine + timedelta(days=7):
                continue  # signé après cette semaine-là : son premier point viendra ensuite
            if (terme and terme < semaine) or semaine in deja:
                continue
            chiffres, texte = rediger(mandat, semaine, maintenant)
            try:
                with transaction.atomic():
                    faits_.append(CompteRendu.objects.create(mandat=mandat, semaine_du=semaine, chiffres=chiffres,
                                                             texte=texte, ecrit_par_ia=False))
            except IntegrityError:
                pass  # deux écrans ouverts au même instant : il n'y en a qu'un par semaine
    return faits_


def _chiffres_des_sites(compte_rendu):
    """Les vues et les demandes relevées par l'agent sur les sites : dites seulement s'il les a saisies."""
    chiffres = compte_rendu.chiffres if isinstance(compte_rendu.chiffres, dict) else {}
    if not chiffres.get("saisis"):
        return ""
    dits = []
    for cle, un, des in (("vues", "vue", "vues"), ("demandes", "demande", "demandes")):
        valeur = chiffres.get(cle)
        if isinstance(valeur, int):
            dits.append(f"{valeur} {un if valeur < 2 else des}")
    return f"Sur les sites d’annonces, la même semaine : {' et '.join(dits)}." if dits else ""


def message(compte_rendu, agent=None):
    """Le message entier pour le vendeur : le salut, le texte validé, les chiffres des sites, la signature."""
    maison = compte_rendu.mandat.maison
    corps = compte_rendu.texte.strip()
    premiere, _, reste = corps.partition("\n")
    if premiere.strip().lower().startswith("bonjour") and len(premiere) < 60 and premiere.rstrip().endswith(","):
        corps = reste.strip()  # le salut est écrit par le logiciel, au nom de chaque vendeur
    sites = _chiffres_des_sites(compte_rendu)
    blocs = [bloc for bloc in corps.split("\n\n") if bloc.strip()]
    if sites:  # les chiffres des sites se lisent avec l'annonce ; sinon, juste avant le mot de la fin
        apres = next((rang for rang, bloc in enumerate(blocs) if bloc.startswith("Votre annonce")), None)
        if apres is None:
            apres = len(blocs) - 2 if blocs and blocs[-1].startswith("Prochain point") else len(blocs) - 1
        blocs.insert(apres + 1, sites)
    return _insecable("\n\n".join([pieces._salut(maison)] + blocs + [pieces._signature(agent).replace(" · ", "\n")]))


def en_retard(compte_rendu, maintenant=None):
    """Le point de la semaine est promis pour le lundi : le mardi soir passé, il est en retard."""
    maintenant = maintenant or timezone.now()
    return not compte_rendu.envoye_le and timezone.localdate(maintenant) > compte_rendu.semaine_du + timedelta(days=8)


def destinataires(maison):
    """À qui le point est écrit, et sous quel nom il est gardé : les vendeurs, ou celui qui représente un vendeur protégé."""
    directs = pieces.vendeurs(maison)
    if directs:
        return directs, ""
    liens = list(maison.proprietaires.select_related("personne").order_by("pk"))
    representant = next((lien.represente_par for lien in liens if lien.represente_par), "")
    return ([lien.personne for lien in liens] if representant else []), representant


@transaction.atomic
def rouvrir(compte_rendu, auteur):
    """Une faute vue avant l'envoi : le texte validé se rouvre. Une fois parti, il ne change plus."""
    compte_rendu = CompteRendu.objects.select_for_update().get(pk=compte_rendu.pk)
    if compte_rendu.envoye_le:
        raise ValidationError("Ce compte rendu est parti chez le vendeur : il ne se réécrit plus.")
    if compte_rendu.valide_par_id:
        compte_rendu.valide_par, compte_rendu.valide_le = None, None
        compte_rendu.save(update_fields=["valide_par", "valide_le"])
        Journal.objects.create(auteur=auteur, par_ia=False, action="compte rendu rouvert",
                               objet=f"Compte rendu {compte_rendu.pk}", detail=str(compte_rendu.mandat.maison))
    return compte_rendu


@transaction.atomic
def noter_l_envoi(compte_rendu, auteur, maintenant=None, vu=None, canal=""):
    """« C'est envoyé au vendeur » : le texte parti est gardé dans l'historique de la maison et de chaque vendeur."""
    maintenant = maintenant or timezone.now()
    compte_rendu = CompteRendu.objects.select_for_update().select_related("mandat__maison").get(pk=compte_rendu.pk)
    if not compte_rendu.valide_par_id:
        raise ValidationError("Validez d’abord ce compte rendu : rien ne part au vendeur sans votre relecture.")
    if compte_rendu.envoye_le:
        raise ValidationError("Ce compte rendu est déjà noté comme envoyé.")
    refus = controle(compte_rendu)
    if refus:
        raise ValidationError(refus + " Rouvrez le compte rendu pour le corriger.")
    maison = compte_rendu.mandat.maison
    a_qui, representant = destinataires(maison)
    if not a_qui:
        raise ValidationError("Personne à qui écrire pour ce vendeur : notez d’abord son représentant sur le mandat.")
    parti = message(compte_rendu, auteur)
    if vu is not None and vu != empreinte(parti):  # corrigé ailleurs depuis : ce n'est pas ce texte qui est parti
        raise ValidationError("Le texte a changé depuis l’affichage de cet écran. Relisez-le ci-dessous : si c’est "
                              "une autre version qui est partie, rouvrez le compte rendu pour remettre le bon texte.")
    compte_rendu.envoye_le = maintenant
    compte_rendu.save(update_fields=["envoye_le"])
    nom = (titre(compte_rendu) + (f", remis à {representant}" if representant else "")
           + (f", {courriers.CANAUX[canal]}" if canal in courriers.CANAUX else ""))
    courriers.garder(a_qui, maison, auteur, nom, parti, maintenant)
    # Les retours que le vendeur vient de lire sont dits : ils ne se réécrivent plus et ne sont plus « à envoyer ».
    for visite in faits(compte_rendu.mandat, compte_rendu.semaine_du, maintenant)["tenues"]:
        if (visite.retour_saisi_le and not visite.vendeur_informe_le
                and _dit(visite) and _sans_insecable(_insecable(_dit(visite))) in _sans_insecable(parti)):
            visite.vendeur_informe_le = maintenant
            visite.save(update_fields=["vendeur_informe_le"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="compte rendu envoyé",
                           objet=f"Compte rendu {compte_rendu.pk}", detail=str(maison))
    return compte_rendu


def parti(compte_rendu):
    """Le message tel qu'il est parti : celui qui est gardé, pas un texte recalculé."""
    from .models import Echange
    garde = Echange.objects.filter(maison=compte_rendu.mandat.maison, canal=courriers.CANAL,
                                   suite__startswith=titre(compte_rendu), quand__date__gte=compte_rendu.semaine_du,
                                   quand__date__lt=compte_rendu.semaine_du + timedelta(days=300)).order_by("pk").first()
    return garde.texte if garde else ""
