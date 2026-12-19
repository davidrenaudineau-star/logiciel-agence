"""Ce que tous les écrans de l'espace agence ont besoin de savoir."""

from .parcours import demandes_sans_reponse


def espace_agence(request):
    utilisateur = getattr(request, "user", None)
    if not utilisateur or not utilisateur.is_authenticated or not utilisateur.est_de_l_agence:
        return {}
    return {"sans_reponse": demandes_sans_reponse(utilisateur).count()}
