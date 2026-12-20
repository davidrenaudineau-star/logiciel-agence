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
        return "Votre annonce est en préparation : je vous l’envoie pour accord dès qu’elle est prête."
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
    return (f"Votre annonce est en ligne depuis le {_jour(depuis).split(' ', 1)[1]}, sur "
            + pieces._liste([s.site for s in sites]) + ".")


def _de_la_visite(visite):
    """Une visite, en une ou deux phrases : ce que l'agent a écrit pour le vendeur, puis l'avis et la suite."""
    jour = _jour(timezone.localdate(visite.creneau)).capitalize()
    if not visite.retour_saisi_le:
        return f"{jour} : la visite a eu lieu, je vous écris le retour des visiteurs dès que je l’ai."
    avis = [morceau for morceau in (
        {"fort": "sont très intéressés", "moyen": "sont moyennement intéressés",
         "faible": "sont peu intéressés"}.get(visite.interet, ""),
        {"correct": "trouvent le prix correct", "cher": "trouvent le prix élevé",
         "bas": "trouvent le prix bas"}.get(visite.avis_prix, "")) if morceau]
    suite = {"seconde_visite": "Ils souhaitent revenir.", "offre": "Ils réfléchissent à une offre.",
             "relance": "Ils réfléchissent encore.", "sans_suite": "Ils ne donnent pas suite."}.get(visite.suite, "")
    retour = visite.retour.strip()
    if retour and retour[-1] not in ".!?…":
        retour += "."
    return " ".join(morceau for morceau in (f"{jour} : {retour}", f"Ils {' et '.join(avis)}." if avis else "", suite)
                    if morceau)


def _pieces(maison):
    """Les documents qui manquent encore pour la vente : ceux du vendeur, puis ceux dont l'agence s'occupe."""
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
        phrases.append(("Il reste aussi un diagnostic à faire établir (" if len(autres) == 1 else
                        "Il reste aussi des diagnostics à faire établir (") + pieces._liste(autres)
                       + ") : je m’occupe de l’organiser avec vous.")
    return [" ".join(phrases)] if phrases else []


def faits(mandat, debut, maintenant=None):
    """Ce que le logiciel sait de la semaine : les visites tenues, annulées, à venir."""
    maintenant = maintenant or timezone.now()
    fin = debut + timedelta(days=7)
    de_la_maison = Visite.objects.filter(maison=mandat.maison)
    semaine = de_la_maison.filter(creneau__date__gte=debut, creneau__date__lt=fin)
    return {
        "tenues": list(semaine.filter(annulee_le__isnull=True, creneau__lt=maintenant).order_by("creneau")),
        "annulees": semaine.filter(annulee_le__isnull=False).count(),
        # Le vendeur ne lit que les visites auxquelles il a déjà dit oui.
        "a_venir": list(de_la_maison.filter(annulee_le__isnull=True, vendeur_d_accord_le__isnull=False,
                                            creneau__date__gte=fin, creneau__date__lt=fin + timedelta(days=7),
                                            creneau__gt=maintenant).order_by("creneau")),
        "prix": list(de_la_maison.filter(annulee_le__isnull=True, retour_saisi_le__isnull=False, creneau__date__lt=fin)
                     .exclude(avis_prix="").values_list("avis_prix", flat=True)),
    }


def rediger(mandat, debut, maintenant=None):
    """Le texte de la semaine et ses chiffres, d'après ce qui est enregistré. Rien d'autre."""
    f = faits(mandat, debut, maintenant)
    fin = debut + timedelta(days=7)
    dimanche = fin - timedelta(days=1)
    lignes = [f"Voici le point de la semaine du {_jour(debut)} au {_jour(dimanche)} pour votre maison.",
              _annonce(mandat, fin)]
    tenues = f["tenues"]
    annonce = getattr(mandat, "annonce", None)
    # Tant que l'annonce n'est pas montrée, l'absence de visite ne se commente pas.
    diffusee = annonce is not None and annonce.etat in ("avant_premiere", "en_ligne")
    if tenues:
        nombre = "Une visite a eu lieu" if len(tenues) == 1 else f"{len(tenues)} visites ont eu lieu"
        lignes.append(f"{nombre} cette semaine.\n" + "\n".join(_de_la_visite(v) for v in tenues))
    elif diffusee:
        lignes.append("Il n’y a pas eu de visite cette semaine.")
    if f["annulees"]:
        lignes.append("Une visite prévue n’a pas eu lieu." if f["annulees"] == 1 else
                      f"{f['annulees']} visites prévues n’ont pas eu lieu.")
    if f["a_venir"]:
        moments = [f"{_jour(timezone.localdate(v.creneau))} à {_heure(v.creneau)}" for v in f["a_venir"]]
        lignes.append(("Visite déjà prévue cette semaine : " if len(moments) == 1 else
                       "Visites déjà prévues cette semaine : ") + pieces._liste(moments) + ".")
    elif diffusee:
        lignes.append("Aucune visite n’est encore prévue cette semaine : je vous propose le moment dès qu’une "
                      "demande arrive.")
    chers = len([avis for avis in f["prix"] if avis == "cher"])
    if chers and len(f["prix"]) > 1:
        lignes.append(f"Depuis le début de la vente, {chers} retour{'s' if chers > 1 else ''} sur {len(f['prix'])} "
                      f"{'jugent' if chers > 1 else 'juge'} le prix élevé.")
    lignes += _pieces(mandat.maison)
    prochain = debut + timedelta(days=14)
    lignes.append(f"Prochain point : {_jour(prochain)}. D’ici là, vous pouvez m’appeler quand vous voulez.")
    return {"visites": len(tenues)}, "\n\n".join(lignes)


def preparer(maintenant=None):
    """Chaque lundi : le compte rendu de la semaine écoulée, pour chaque mandat signé avant ce lundi et encore en cours."""
    from .parcours import fin_du_mandat
    maintenant = maintenant or timezone.now()
    ce_lundi = lundi_de(timezone.localdate(maintenant))
    semaine = ce_lundi - timedelta(days=7)
    faits_ = []
    mandats = Mandat.objects.filter(etat=Mandat.Etat.SIGNE, signe_le__isnull=False).select_related("maison")
    for mandat in mandats:
        if timezone.localdate(mandat.signe_le) >= ce_lundi:
            continue  # signé cette semaine : son premier point viendra lundi prochain
        terme = fin_du_mandat(mandat)
        if terme and terme < semaine:
            continue
        if CompteRendu.objects.filter(mandat=mandat, semaine_du=semaine).exists():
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
    return f"Sur les sites d’annonces cette semaine : {' et '.join(dits)}." if dits else ""


def message(compte_rendu, agent=None):
    """Le message entier pour le vendeur : le salut, le texte validé, les chiffres des sites, la signature."""
    maison = compte_rendu.mandat.maison
    corps = compte_rendu.texte.strip()
    premiere, _, reste = corps.partition("\n")
    if premiere.strip().lower().startswith("bonjour") and len(premiere) < 60:
        corps = reste.strip()  # le salut est écrit par le logiciel, au nom de chaque vendeur
    sites = _chiffres_des_sites(compte_rendu)
    blocs = [bloc for bloc in corps.split("\n\n") if bloc.strip()]
    if sites:  # les chiffres des sites se lisent avec l'annonce ; sinon, juste avant le mot de la fin
        apres = next((rang for rang, bloc in enumerate(blocs) if bloc.startswith("Votre annonce")), None)
        if apres is None:
            apres = len(blocs) - 2 if blocs and blocs[-1].startswith("Prochain point") else len(blocs) - 1
        blocs.insert(apres + 1, sites)
    return "\n\n".join([pieces._salut(maison)] + blocs + [pieces._signature(agent)])


def en_retard(compte_rendu, maintenant=None):
    """Le point de la semaine est promis pour le lundi : le mardi soir passé, il est en retard."""
    maintenant = maintenant or timezone.now()
    return not compte_rendu.envoye_le and timezone.localdate(maintenant) > compte_rendu.semaine_du + timedelta(days=8)


@transaction.atomic
def noter_l_envoi(compte_rendu, auteur, maintenant=None):
    """« C'est envoyé au vendeur » : le texte parti est gardé dans l'historique de la maison et de chaque vendeur."""
    maintenant = maintenant or timezone.now()
    compte_rendu = CompteRendu.objects.select_for_update().select_related("mandat__maison").get(pk=compte_rendu.pk)
    if not compte_rendu.valide_par_id:
        raise ValidationError("Validez d’abord ce compte rendu : rien ne part au vendeur sans votre relecture.")
    if compte_rendu.envoye_le:
        raise ValidationError("Ce compte rendu est déjà noté comme envoyé.")
    maison = compte_rendu.mandat.maison
    compte_rendu.envoye_le = maintenant
    compte_rendu.save(update_fields=["envoye_le"])
    courriers.garder(pieces.vendeurs(maison), maison, auteur, titre(compte_rendu), message(compte_rendu, auteur),
                     maintenant)
    Journal.objects.create(auteur=auteur, par_ia=False, action="compte rendu envoyé",
                           objet=f"Compte rendu {compte_rendu.pk}", detail=str(maison))
    return compte_rendu
