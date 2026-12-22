"""L'espace du client, et l'écran où l'agent lui en donne le lien."""

from functools import wraps

from django.contrib import messages
from django.contrib.auth import login, logout
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import espace
from .models import Personne
from .parcours import a_lui
from .views import reserve_a_l_agence


def _sans_trace(reponse):
    """Une page qui porte un secret : ni gardée par le navigateur, ni transmise aux sites suivants."""
    reponse["Referrer-Policy"] = "same-origin"
    reponse["Cache-Control"] = "no-store"
    return reponse


def entrer(request, jeton):
    """Le lien personnel : on confirme d'un appui, puis l'espace s'ouvre."""
    compte = espace.compte_du_lien(jeton)
    if compte is None:
        return _sans_trace(render(request, "espace/ferme.html", status=404))
    if request.method == "POST":
        if request.user.is_authenticated:
            logout(request)
        login(request, compte, backend="django.contrib.auth.backends.ModelBackend")
        compte.espace_vu_le = timezone.now()
        compte.save(update_fields=["espace_vu_le"])
        return _sans_trace(redirect("espace"))
    return _sans_trace(render(request, "espace/entrer.html", {"personne": compte.personne, "salut": espace.salut(compte.personne)}))


def reserve_au_client(vue):
    @wraps(vue)
    @never_cache
    def gardee(request, *args, **kwargs):
        if request.user.is_authenticated and request.user.est_de_l_agence:
            return redirect("aujourd_hui")
        if not request.user.is_authenticated or not espace.ouvert(request.user):
            if request.user.is_authenticated:
                logout(request)
            return render(request, "espace/ferme.html", status=403)
        return vue(request, *args, **kwargs)

    return gardee


@reserve_au_client
def accueil(request, pk=None):
    personne = request.user.personne
    maisons = list(espace.maisons_de(personne))
    if not maisons:
        return render(request, "espace/ferme.html", status=403)
    maison = next((m for m in maisons if m.pk == pk), None) if pk else maisons[0]
    if maison is None:
        raise Http404
    contexte = espace.carnet(personne, maison)
    contexte.update({"personne": personne, "maisons": maisons if len(maisons) > 1 else []})
    return render(request, "espace/vendeur.html", contexte)


@require_POST
def quitter(request):
    if request.user.is_authenticated and not request.user.est_de_l_agence:
        logout(request)
    return render(request, "espace/ferme.html", {"quitte": True})


@reserve_a_l_agence
@never_cache
def espace_de(request, pk):
    """Pour l'agent : donner à un vendeur le lien de son espace, le refaire ou le fermer."""
    personne = get_object_or_404(a_lui(Personne.objects.all(), request.user), pk=pk)
    refus = espace.refus_d_ouvrir(personne)
    contexte = {"personne": personne, "refus": refus, "onglet": "dossiers"}
    if request.method == "POST" and request.POST.get("action") == "fermer":
        espace.fermer(personne, request.user)
        messages.success(request, "L’espace est fermé : le lien ne répond plus.")
        return redirect("espace_de", personne.pk)
    if request.method == "POST" and request.POST.get("action") == "creer" and not refus:
        secret = espace.ouvrir(personne, request.user)
        lien = request.build_absolute_uri(reverse("espace_entrer", args=[secret]))
        contexte.update({"lien": lien, "texte": espace.invitation(personne, lien, request.user),
                         "tel": personne.telephone_normalise or personne.telephone, "mel": personne.courriel})
    compte = getattr(personne, "compte", None)
    contexte["compte"] = compte if compte is not None and espace.ouvert(compte) else None
    return _sans_trace(render(request, "agence/espace_personne.html", contexte))
