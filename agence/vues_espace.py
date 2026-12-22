"""L'espace du client, et l'écran où l'agent lui en donne le lien."""

import secrets
from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth import login, logout
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import droits, espace, espace_acheteur
from .models import Maison, Personne, Reglage
from .parcours import a_lui
from .views import reserve_a_l_agence


def _sans_trace(reponse):
    """Une page qui porte un secret : ni gardée par le navigateur, ni transmise ailleurs (seul le nom du site part,
    jamais l'adresse entière, pour que le formulaire reste accepté)."""
    reponse["Referrer-Policy"] = "origin"
    reponse["Cache-Control"] = "no-store"
    return reponse


def entrer(request, jeton):
    """Le lien personnel : on confirme d'un appui, puis l'espace s'ouvre."""
    compte = espace.compte_du_lien(jeton)
    if compte is None:
        return _sans_trace(render(request, "espace/ferme.html", status=404))
    if request.user.is_authenticated and request.user.est_de_l_agence:
        return redirect("espace_de", compte.personne_id)  # un agent ne quitte pas l'agence en touchant le lien d'un client
    if request.method == "POST":
        if request.user.is_authenticated:
            logout(request)
        login(request, compte, backend="django.contrib.auth.backends.ModelBackend")
        compte.espace_vu_le = timezone.now()
        compte.save(update_fields=["espace_vu_le"])
        return _sans_trace(redirect("espace"))
    maison = next(iter(espace.maisons_ouvertes(compte.personne)), None)
    agent = maison.responsable if maison else None
    if maison is None:  # un acheteur : son agent est celui de sa recherche
        agent = espace_acheteur.carnet(compte.personne)["agent"]
    return _sans_trace(render(request, "espace/entrer.html", {
        "personne": compte.personne, "salut": espace.salut(compte.personne), "maison": maison,
        "agent_nom": (agent.get_full_name() or agent.username) if agent else "",
        "agence": Reglage.valeur_de("agence_nom", "") or "Votre agence"}))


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
        vu = request.user.espace_vu_le
        if vu is None or timezone.now() - vu > timedelta(minutes=30):
            request.user.espace_vu_le = timezone.now()
            request.user.save(update_fields=["espace_vu_le"])
        reponse = vue(request, *args, **kwargs)
        reponse["Referrer-Policy"] = "same-origin"
        return reponse

    return gardee


@reserve_au_client
def achat(request):
    """Le côté acheteur de l'espace : sa recherche, ses visites, son offre, son achat."""
    personne = request.user.personne
    if not espace_acheteur.suivi(personne):
        raise Http404
    contexte = espace_acheteur.carnet(personne)
    contexte.update({"personne": personne, "vend_aussi": bool(espace.maisons_ouvertes(personne))})
    return render(request, "espace/acheteur.html", contexte)


@reserve_au_client
def accueil(request, pk=None):
    personne = request.user.personne
    maisons = espace.maisons_ouvertes(personne)
    if not maisons and pk is None and espace_acheteur.suivi(personne):
        return redirect("espace_achat")
    if not maisons:
        return render(request, "espace/ferme.html", status=403)
    maison = next((m for m in maisons if m.pk == pk), None) if pk else maisons[0]
    if maison is None:
        raise Http404
    contexte = espace.carnet(personne, maison)
    contexte.update({"personne": personne, "maisons": maisons if len(maisons) > 1 else [],
                     "achete_aussi": espace_acheteur.suivi(personne)})
    return render(request, "espace/vendeur.html", contexte)


@reserve_au_client
def vos_droits(request):
    """Ce que le client peut faire, jusqu'à quand, et à qui s'adresser."""
    contexte = droits.page(request.user.personne)
    contexte.update({"personne": request.user.personne, "retour": reverse("espace")})
    return render(request, "espace/droits.html", contexte)


@require_POST
def quitter(request):
    if request.user.is_authenticated and not request.user.est_de_l_agence:
        logout(request)
    return render(request, "espace/ferme.html", {"quitte": True})


def _son_vendeur(request, pk):
    """La personne, si l'agent peut ouvrir sa fiche et chacune de ses maisons : sinon, comme si elle n'existait pas."""
    personne = get_object_or_404(a_lui(Personne.objects.all(), request.user), pk=pk)
    maisons = espace.maisons_de(personne)
    if a_lui(maisons, request.user).count() != maisons.count():
        raise Http404
    return personne


@reserve_a_l_agence
@never_cache
def espace_de(request, pk):
    """Pour l'agent : donner à un vendeur le lien de son espace, le refaire ou le fermer."""
    personne = _son_vendeur(request, pk)
    refus = espace.refus_d_ouvrir(personne)
    contexte = {"personne": personne, "refus": refus, "onglet": "dossiers"}
    if request.method == "POST" and request.POST.get("action") == "fermer":
        espace.fermer(personne, request.user)
        messages.success(request, "L’espace est fermé : le lien ne répond plus.")
        return redirect("espace_de", personne.pk)
    if request.method == "POST" and request.POST.get("action") == "creer" and not refus:
        # Le lien s'affiche dans cette seule réponse : il n'est gardé nulle part, pas même le temps d'une redirection.
        # Le bon ne sert qu'une fois : recharger la page ne refait pas un lien par mégarde.
        bon = request.session.pop("espace_bon", None)
        if not bon or request.POST.get("bon") != bon:
            return redirect("espace_de", personne.pk)
        lien = request.build_absolute_uri(reverse("espace_entrer", args=[espace.ouvrir(personne, request.user)]))
        contexte.update({"lien": lien, "texte": espace.invitation(personne, lien, request.user),
                         "tel": personne.telephone_normalise or personne.telephone, "mel": personne.courriel})
    else:
        request.session["espace_bon"] = contexte["bon"] = secrets.token_hex(8)
    compte = getattr(personne, "compte", None)
    contexte["compte"] = compte if compte is not None and espace.ouvert(compte) else None
    contexte["tenu"] = bool(contexte["compte"]) and espace.tenu_par_une_vente(personne)
    contexte["vend"] = bool(espace.maisons_ouvertes(personne))
    contexte["achete"] = espace_acheteur.suivi(personne)
    return _sans_trace(render(request, "agence/espace_personne.html", contexte))


@reserve_a_l_agence
@never_cache
def apercu_droits(request, pk):
    """La page « Vos droits » telle que le client la lit."""
    personne = _son_vendeur(request, pk)
    if not droits.concerne(personne):
        raise Http404
    contexte = droits.page(personne)
    contexte.update({"personne": personne, "apercu": True, "retour": reverse("espace_apercu", args=[personne.pk])})
    return render(request, "espace/droits.html", contexte)


@reserve_a_l_agence
@never_cache
def apercu(request, pk, maison=None):
    """« Voir ce qu'il voit » : la page du vendeur, telle qu'elle s'affiche chez lui, sans rien y changer."""
    personne = _son_vendeur(request, pk)
    compte = getattr(personne, "compte", None)
    maisons = espace.maisons_ouvertes(personne)
    if (request.GET.get("volet") == "achat" or not maisons) and espace_acheteur.suivi(personne):
        contexte = espace_acheteur.carnet(personne)
        contexte.update({"personne": personne, "vend_aussi": bool(maisons), "apercu": True,
                         "ferme": compte is None or not espace.ouvert(compte)})
        return render(request, "espace/acheteur.html", contexte)
    choisie = next((m for m in maisons if m.pk == maison), None) if maison else (maisons[0] if maisons else None)
    if choisie is None:
        raise Http404
    contexte = espace.carnet(personne, choisie)
    contexte.update({"personne": personne, "maisons": maisons if len(maisons) > 1 else [], "apercu": True,
                     "achete_aussi": espace_acheteur.suivi(personne),
                     "ferme": compte is None or not espace.ouvert(compte)})
    return render(request, "espace/vendeur.html", contexte)
