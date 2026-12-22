"""L'écran des chiffres : activité, honoraires, délais, origine des mandats, et ce qui décroche."""

from django.shortcuts import render
from django.utils import timezone

from . import chiffres
from .models import Utilisateur
from .views import reserve_a_l_agence


@reserve_a_l_agence
def tableau(request):
    maintenant = timezone.now()
    donnees = chiffres.tableau(request.user, request.GET.get("periode", chiffres.DEFAUT), maintenant)
    nom, jours = chiffres.PERIODES[donnees["cle"]]
    return render(request, "agence/chiffres.html", {
        **donnees, "onglet": "aujourd_hui", "maintenant": maintenant,
        "periodes": [(cle, libelle) for cle, (libelle, _) in chiffres.PERIODES.items()],
        "duree": {"30": "les 30 jours d’avant", "90": "les 3 mois d’avant", "365": "les 12 mois d’avant"}[donnees["cle"]],
        "les_siens": request.user.role == Utilisateur.Role.NEGOCIATEUR,
    })
