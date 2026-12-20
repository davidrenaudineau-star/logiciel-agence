"""Les écrans des visites et des acheteurs d'une maison."""

from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import annonces, pieces, visites
from .models import Demande, Maison, Personne, Recherche, Visite
from .parcours import QUI_ANNULE, a_lui, recevoir_demande
from .views import _propre, _quand, projet_d_achat, reserve_a_l_agence


def _vendeurs(maison):
    vendeurs = pieces.vendeurs(maison)
    return {"tel": ",".join(v.telephone.replace(" ", "") for v in vendeurs if v.telephone),
            "mel": ",".join(v.courriel for v in vendeurs if v.courriel)}


def _personne(personne):
    return {"tel": (personne.telephone or "").replace(" ", ""), "mel": personne.courriel or ""} if personne else {}


def _dit(refus):
    return " ".join(refus.messages)


@reserve_a_l_agence
def visite(request, pk):
    """Une visite, du rendez-vous pris au retour donné au vendeur : chaque message, et ce qui est parti."""
    _propre(request)
    la_visite = get_object_or_404(a_lui(Visite.objects.select_related("maison"), request.user), pk=pk)
    erreur = ""
    if request.method == "POST":
        try:
            fait = visites.noter(la_visite, request.user, request.POST.get("action", ""),
                                 comment=request.POST.get("comment", ""))
        except ValidationError as refus:
            erreur = _dit(refus)
        else:
            if fait:
                messages.success(request, {
                    "vendeur": "Noté : le vendeur connaît le jour et l’heure.",
                    "visiteur": "Noté : le visiteur a reçu le rendez-vous. Reste sa confirmation.",
                    "confirmer": "Visite confirmée.", "annulation": "Noté : l’annulation est dite.",
                    "bon_envoye": "Noté : la reconnaissance de visite est partie.",
                    "bon": "Reconnaissance de visite approuvée : elle est gardée avec sa date.",
                    "retour": "Noté : le vendeur a reçu le retour de la visite.",
                    "merci": "Noté : le visiteur a reçu la suite."}[request.POST["action"]])
            return redirect("visite", la_visite.pk)
    maintenant = timezone.now()
    maison, visiteur = la_visite.maison, la_visite.visiteurs.order_by("pk").first()
    passee = la_visite.creneau <= maintenant
    annonce = annonces.annonce_de(maison, creer=False)
    return render(request, "agence/visite.html", {
        "onglet": "dossiers", "visite": la_visite, "maison": maison, "visiteur": visiteur, "erreur": erreur,
        "vendeur": (pieces.vendeurs(maison) or [None])[0], "passee": passee, "rang": visites.rang(la_visite),
        "points": visites.points(la_visite, maintenant), "projet": projet_d_achat(visiteur) if visiteur else None,
        "au_vendeur": visites.message_au_vendeur(la_visite, request.user, maintenant),
        "au_visiteur": visites.message_au_visiteur(la_visite, request.user, maintenant),
        "a_dire": visites.annulation_a_dire(la_visite),
        "bon": visites.message_du_bon(la_visite, request.user) if passee and visiteur else "",
        "retour": visites.message_du_retour(la_visite, request.user),
        "merci": visites.message_de_merci(la_visite, request.user),
        "dossier": visites.dossier_du_visiteur(maison), "envoi_vendeur": _vendeurs(maison),
        "envoi_visiteur": _personne(visiteur), "reference": annonces.reference(annonce) if annonce else "",
        "qui_annule": QUI_ANNULE.get(la_visite.annulee_par, ""), "suite": visites.SUITES.get(la_visite.suite, "")})


@reserve_a_l_agence
def modifier_visite(request, pk):
    """Déplacer ou annuler une visite à venir (ou noter que le visiteur n'est pas venu)."""
    _propre(request)
    la_visite = get_object_or_404(a_lui(Visite.objects.select_related("maison"), request.user).filter(
        annulee_le__isnull=True, retour_saisi_le__isnull=True), pk=pk)
    erreur = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "deplacer":
                visites.deplacer(la_visite, request.user, _quand(request))
                messages.success(request, "Visite déplacée. Le nouveau moment est à redire au vendeur et au visiteur.")
            elif action == "annuler":
                visites.annuler(la_visite, request.user, request.POST.get("par", ""), request.POST.get("motif", ""))
                messages.success(request, "Visite annulée. Elle reste dans l’historique de la maison.")
            return redirect("visite", la_visite.pk)
        except ValidationError as refus:
            erreur = _dit(refus)
    return render(request, "agence/modifier_visite.html", {
        "visite": la_visite, "erreur": erreur, "onglet": "dossiers", "passee": la_visite.creneau <= timezone.now(),
        "creneau": timezone.localtime(la_visite.creneau).strftime("%Y-%m-%dT%H:%M")})


@reserve_a_l_agence
def nouvelle_visite(request):
    """Programmer une visite : une maison qui se visite, une personne, un moment."""
    _propre(request)
    source = request.POST if request.method == "POST" else request.GET
    les_maisons = visites.maisons_visitables(request.user)
    maison = next((m for m in les_maisons if str(m.pk) == source.get("maison", "")), None)
    personne = a_lui(Personne.objects.all(), request.user).filter(pk=source.get("personne") or 0).first() \
        if (source.get("personne") or "").isdigit() else None
    demande = a_lui(Demande.objects.filter(objet="visite", traitee_le__isnull=True), request.user).filter(
        pk=source.get("demande") or 0).select_related("personne", "maison").first() \
        if (source.get("demande") or "").isdigit() else None
    if demande:
        personne = personne or demande.personne
        maison = maison or next((m for m in les_maisons if m.pk == demande.maison_id), None)
    maison_refusee = ""
    if maison is None and (source.get("maison") or "").isdigit():
        voulue = a_lui(Maison.objects.all(), request.user).filter(pk=source["maison"]).first()
        maison_refusee = visites.annonce_visitable(voulue)[1] if voulue else ""
    elif maison is None and demande and demande.maison_id:
        maison_refusee = visites.annonce_visitable(demande.maison)[1]
    erreur, saisie = "", {}
    if request.method == "POST":
        quand = _quand(request)
        saisie = {cle: request.POST.get(cle, "").strip() for cle in ("prenom", "nom", "telephone")}
        if maison is None:
            erreur = maison_refusee or "Choisissez la maison à visiter."
        elif personne is None and not (saisie["nom"] and saisie["telephone"]):
            erreur = "Choisissez la personne, ou notez son nom et son téléphone."
        else:
            try:
                with transaction.atomic():  # un refus n'enregistre rien, pas même la nouvelle personne
                    recue = demande
                    if personne is None:
                        recue = recevoir_demande(nom=saisie["nom"][:120], prenom=saisie["prenom"][:80],
                                                   telephone=saisie["telephone"][:30], canal="téléphone",
                                                   objet="visite", maison=maison, responsable=request.user)
                    la_visite = visites.programmer(maison, personne or recue.personne, quand, request.user, demande=recue)
            except ValidationError as refus:
                erreur = _dit(refus)
            else:
                messages.success(request, "Visite programmée. Prévenez maintenant le vendeur et le visiteur.")
                return redirect("visite", la_visite.pk)
    demain = (timezone.localtime() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    acheteurs = [] if personne else [l["personne"] for l in visites.acheteurs_pour(maison, request.user)
                                     if l["etat"] != "ecartee"] if maison else []
    return render(request, "agence/nouvelle_visite.html", {
        "onglet": "dossiers", "maison": maison, "personne": personne, "demande": demande, "erreur": erreur,
        "maisons": [] if maison else les_maisons, "acheteurs": acheteurs, "saisie": saisie,
        "maison_refusee": maison_refusee, "quand": request.POST.get("quand") or demain.strftime("%Y-%m-%dT%H:%M"),
        "financement": visites.financement_de(personne) if personne else None,
        "rang": (visites._tenues(personne, maison).count() + 1) if personne and maison else 1})


@reserve_a_l_agence
def acheteurs(request, pk):
    """Les acheteurs inscrits pour qui cette maison est possible : qui prévenir, qui a visité, qui a dit non."""
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    annonce, raison = visites.annonce_visitable(maison)
    erreur, ouvert = "", request.GET.get("ouvert", "")
    if request.method == "POST":
        recherche = a_lui(Recherche.objects.all(), request.user, "personne__responsable").filter(
            pk=request.POST.get("recherche") or 0).first() if (request.POST.get("recherche") or "").isdigit() else None
        action = request.POST.get("action", "")
        if recherche is None:
            return redirect("acheteurs", maison.pk)
        ouvert = str(recherche.pk)
        try:
            if action in ("propose", "appele"):
                visites.noter_la_proposition(maison, recherche, request.user,
                                             canal="appel" if action == "appele" else "message")
                messages.success(request, f"Noté : la maison a été proposée à {recherche.personne}.")
            elif action == "ecarter":
                visites.ecarter(maison, recherche, request.user, request.POST.get("motif", ""))
                messages.success(request, f"Noté : cette maison n’est pas pour {recherche.personne}.")
            return redirect("acheteurs", maison.pk)
        except ValidationError as refus:
            erreur = _dit(refus)
    lignes = visites.acheteurs_pour(maison, request.user) if annonce else []
    for ligne in lignes:
        ligne["texte"] = visites.message_de_proposition(maison, ligne["personne"], request.user)
        ligne["envoi"] = _personne(ligne["personne"])
        ligne["ouvert"] = str(ligne["recherche"].pk) == ouvert
    return render(request, "agence/acheteurs.html", {
        "onglet": "dossiers", "maison": maison, "annonce": annonce, "raison": raison, "lignes": lignes,
        "erreur": erreur, "motifs": visites.MOTIFS_ECART,
        "avant_premiere": bool(annonce and annonce.etat == annonce.Etat.AVANT_PREMIERE),
        "a_venir": maison.visites.filter(creneau__gte=timezone.now(), annulee_le__isnull=True)
        .prefetch_related("visiteurs").order_by("creneau"),
        "faites": maison.visites.filter(creneau__lt=timezone.now(), annulee_le__isnull=True)
        .prefetch_related("visiteurs").order_by("-creneau")[:10]})
