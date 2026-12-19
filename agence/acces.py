"""Le cloisonnement : chaque client ne voit que son dossier.

Toute lecture faite pour un client passe par ces fonctions. L'agence voit tout.
"""

from .models import Annonce, Maison, Mandat, Offre, Piece, Visite


def _personne(utilisateur):
    return getattr(utilisateur, "personne", None)


def maisons_du_vendeur(utilisateur):
    if utilisateur.est_de_l_agence:
        return Maison.objects.all()
    personne = _personne(utilisateur)
    if personne is None:
        return Maison.objects.none()
    return Maison.objects.filter(proprietaires__personne=personne).distinct()


def mandats_visibles(utilisateur):
    return Mandat.objects.filter(maison__in=maisons_du_vendeur(utilisateur))


def maisons_ouvertes_a_l_acheteur(utilisateur):
    """Les maisons en ligne, plus celles proposées à cet acheteur en avant-première."""
    if utilisateur.est_de_l_agence:
        return Maison.objects.all()
    en_ligne = Maison.objects.filter(mandats__annonce__etat=Annonce.Etat.EN_LIGNE)
    personne = _personne(utilisateur)
    if personne is None:
        return en_ligne.distinct()
    avant_premiere = Maison.objects.filter(
        mandats__annonce__etat=Annonce.Etat.AVANT_PREMIERE, rapprochements__recherche__personne=personne
    )
    return (en_ligne | avant_premiere).distinct()


def pieces_visibles(utilisateur, maison):
    pieces = Piece.objects.filter(maison=maison)
    if utilisateur.est_de_l_agence:
        return pieces
    personne = _personne(utilisateur)
    if personne is None:
        return pieces.none()
    if maison.proprietaires.filter(personne=personne).exists():
        return pieces.exclude(visibilite=Piece.Visibilite.AGENCE)
    if Visite.objects.filter(maison=maison, visiteurs=personne).exists():
        return pieces.filter(visibilite=Piece.Visibilite.ACHETEUR)
    return pieces.none()


def offres_visibles(utilisateur):
    """Le vendeur voit les offres sur sa maison ; l'acheteur ne voit que les siennes."""
    if utilisateur.est_de_l_agence:
        return Offre.objects.all()
    personne = _personne(utilisateur)
    if personne is None:
        return Offre.objects.none()
    return (
        Offre.objects.filter(maison__proprietaires__personne=personne, transmise_au_vendeur_le__isnull=False)
        | Offre.objects.filter(acheteur=personne)
    ).distinct()


def retours_de_visite_pour_le_vendeur(utilisateur, maison):
    """Les retours, sans le nom des visiteurs."""
    if not maisons_du_vendeur(utilisateur).filter(pk=maison.pk).exists():
        return []
    visites = Visite.objects.filter(maison=maison).exclude(retour="").order_by("creneau")
    return [{"date": v.creneau.date(), "retour": v.retour} for v in visites]
