"""Les copies des pièces d'identité : les ranger, les relire."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from . import identites
from .models import CopiePiece, Offre
from .views import _propre, reserve_a_l_agence


@reserve_a_l_agence
def copies(request, pk):
    _propre(request)
    controle = identites.controle_de(request.user, pk)
    if controle is None:
        raise Http404
    erreur = ""
    if request.method == "POST":
        fichiers = request.FILES.getlist("fichier") or [None]
        ranges = 0
        try:
            with transaction.atomic():  # un fichier refusé : rien du lot n'est rangé, et on le dit
                for fichier in fichiers:
                    identites.deposer(controle, request.user, fichier, request.POST.get("pour", ""))
                    ranges += 1
        except ValidationError as refus:
            erreur, ranges = refus.messages[0] + (" Rien n’a été rangé." if len(fichiers) > 1 else ""), 0
        if ranges:
            messages.success(request, "Copie rangée." if ranges == 1 else f"{ranges} copies rangées.")
        if not erreur:
            return redirect("copies_identite", controle.pk)
    # D'où il vient : l'offre ou la vente de cet acheteur, sinon la maison.
    offre = Offre.objects.filter(maison=controle.maison, acheteur=controle.personne).order_by("-pk").first()
    vente = getattr(offre, "vente", None) if offre else None
    retour = ((reverse("vente", args=[vente.pk]), "Revenir à la vente") if vente is not None
              else (reverse("offre", args=[offre.pk]), "Revenir à l’offre") if offre
              else (reverse("fiche_maison", args=[controle.maison_id]), "Revenir à la maison"))
    return render(request, "agence/copies_identite.html", {
        "onglet": "dossiers", "controle": controle, "maison": controle.maison, "erreur": erreur,
        "copies": identites.copies_de(controle).order_by("pk"), "retour": retour,
        "manque": identites.manque(controle), "attendues": identites.attendues(controle),
        "noms": identites.noms(controle), "pour": request.POST.get("pour", "")})


@reserve_a_l_agence
def copie(request, pk):
    fiche = get_object_or_404(CopiePiece.objects.select_related("controle"), pk=pk)
    if identites.controle_de(request.user, fiche.controle_id) is None:
        raise Http404
    try:
        contenu, extension, genre = identites.ouvrir(fiche, request.user)
    except FileNotFoundError:
        raise Http404
    reponse = FileResponse(contenu, content_type=genre)
    reponse["Content-Disposition"] = f'inline; filename="piece-{fiche.pk}.{extension}"'
    reponse["X-Content-Type-Options"] = "nosniff"
    reponse["Cache-Control"] = "private, no-store"
    return reponse
