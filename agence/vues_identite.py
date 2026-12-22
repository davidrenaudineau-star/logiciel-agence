"""Les copies des pièces d'identité : les ranger, les relire."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render

from . import identites
from .models import CopiePiece
from .views import _propre, reserve_a_l_agence


@reserve_a_l_agence
def copies(request, pk):
    _propre(request)
    controle = identites.controle_de(request.user, pk)
    if controle is None:
        raise Http404
    erreur = ""
    if request.method == "POST":
        try:
            identites.deposer(controle, request.user, request.FILES.get("fichier"), request.POST.get("pour", ""))
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            messages.success(request, "Copie rangée.")
            return redirect("copies_identite", controle.pk)
    return render(request, "agence/copies_identite.html", {
        "onglet": "dossiers", "controle": controle, "maison": controle.maison, "erreur": erreur,
        "copies": controle.copies.order_by("pk"), "retour": request.GET.get("retour", "")})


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
