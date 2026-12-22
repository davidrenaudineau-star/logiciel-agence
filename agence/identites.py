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
from .parcours import a_lui

GENRES = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}


def controle_de(utilisateur, pk):
    """Le contrôle, s'il a le droit de l'ouvrir : le titulaire, ou l'agent qui suit la maison."""
    return a_lui(Controle.objects.select_related("personne", "maison"), utilisateur, "maison__responsable").filter(pk=pk).first()


def deposer(controle, auteur, fichier, pour="", maintenant=None):
    if controle.refuse or not controle.valide:
        raise ValidationError("Ce contrôle n’est pas validé : il n’y a pas de pièce à garder.")
    if fichier is None:
        raise ValidationError("Choisissez la photo ou le PDF de la pièce.")
    genre, empreinte = pieces._verifier(fichier)
    if controle.copies.filter(empreinte=empreinte).exists():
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
    """Vrai si un contrôle validé n'a pas encore sa copie."""
    return bool(controle and controle.valide and not controle.copies.exists())
