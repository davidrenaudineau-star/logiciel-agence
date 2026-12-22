"""Les copies des pièces d'identité vues aux contrôles contre le blanchiment.

La loi demande de garder la copie cinq ans après la fin de la relation avec le client. Elle n'est lue que par le
titulaire de la carte et par l'agent qui suit la maison ; chaque lecture est écrite au journal ; le client ne la
voit jamais. Avant toute mise en ligne : stockage chiffré, et effacement à l'échéance des cinq ans.
"""

from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.utils import timezone

from . import pieces
from .models import Controle, CopiePiece, Journal

MAXIMUM = 6  # recto, verso, pour deux personnes, et une marge

GENRES = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}


def controle_de(utilisateur, pk):
    """Le contrôle, s'il a le droit de l'ouvrir : le titulaire, ou l'agent qui suit la maison."""
    controles = Controle.objects.select_related("personne", "maison")
    if utilisateur.role == utilisateur.Role.NEGOCIATEUR:  # une maison sans agent n'ouvre pas ses pièces à tous
        controles = controles.filter(maison__responsable=utilisateur)
    return controles.filter(pk=pk).first()


def copies_de(controle):
    """Toutes les copies gardées pour cette personne et cette maison : un contrôle refait ne perd pas la pièce déjà rangée."""
    return CopiePiece.objects.filter(controle__personne_id=controle.personne_id, controle__maison_id=controle.maison_id)


def attendues(controle):
    """Une copie par personne contrôlée : deux quand ils achètent à deux."""
    from . import offres
    from .models import Offre
    a_deux = any(offres.a_plusieurs(o) for o in Offre.objects.filter(maison_id=controle.maison_id,
                                                                    acheteur_id=controle.personne_id))
    return 2 if a_deux else 1


def deposer(controle, auteur, fichier, pour="", maintenant=None):
    # Un contrôle refusé garde aussi ce qui a été recueilli.
    if copies_de(controle).count() >= MAXIMUM:
        raise ValidationError(f"{MAXIMUM} copies sont déjà rangées pour ce contrôle : c’est le maximum.")
    if fichier is None:
        raise ValidationError("Choisissez la photo ou le PDF de la pièce.")
    genre, empreinte = pieces._verifier(fichier)
    if copies_de(controle).filter(empreinte=empreinte).exists():
        raise ValidationError("Cette copie est déjà rangée.")
    chemin = default_storage.save(f"identites/{controle.pk}-{uuid4().hex}.{genre}", fichier)
    copie = CopiePiece.objects.create(controle=controle, fichier=chemin, genre=genre, empreinte=empreinte,
                                      pour=pour.strip()[:80], deposee_par=auteur, deposee_le=maintenant or timezone.now())
    Journal.objects.create(auteur=auteur, par_ia=False, action="copie de pièce d'identité rangée",
                           objet=f"Contrôle {controle.pk}", detail=copie.pour)
    return copie


def ouvrir(copie, lecteur):
    """Le fichier, et une ligne au journal : on sait qui a regardé une pièce d'identité, et quand."""
    contenu = default_storage.open(copie.fichier, "rb")
    Journal.objects.create(auteur=lecteur, par_ia=False, action="copie de pièce d'identité consultée",
                           objet=f"Contrôle {copie.controle_id}")
    return contenu, copie.genre, GENRES.get(copie.genre, "application/octet-stream")


def manque(controle):
    """Le nombre de copies qui manquent à un contrôle validé : une par personne contrôlée."""
    if not (controle and controle.valide):
        return 0
    return max(0, attendues(controle) - copies_de(controle).count())
