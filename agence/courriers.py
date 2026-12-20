"""Les messages écrits aux clients : ce qui est parti est gardé, mot pour mot, dans l'historique.

Le logiciel prépare les textes ; pour l'instant l'agent les envoie depuis son téléphone (SMS ou courriel) et note
l'envoi. Ce module garde le texte parti, et propose quelques messages courants à écrire depuis la fiche d'une personne.
"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import Echange, Journal, Tache

CANAL = "message"
LONGUEUR = 1500
CANAUX = {"sms": "par SMS", "courriel": "par courriel"}


def garder(personnes, maison, auteur, titre, texte, maintenant=None):
    """Le message parti s'inscrit dans l'historique de chaque destinataire, et de la maison s'il y en a une."""
    maintenant = maintenant or timezone.now()
    if not (texte or "").strip():
        return []
    return [Echange.objects.create(personne=personne, maison=maison, auteur=auteur, quand=maintenant, canal=CANAL,
                                   texte=texte.strip(), suite=titre[:160])
            for personne in personnes if personne is not None]


def _salut(personne):
    if personne.civilite in ("Monsieur", "Madame") and personne.nom:
        return f"Bonjour {personne.civilite} {personne.nom},"
    return "Bonjour,"  # sans civilité sur la fiche, pas de prénom d'office : l'agent écrit comme il s'adresse à elle


def _rendez_vous(personne, utilisateur, maintenant):
    from .parcours import a_lui
    return a_lui(Tache.objects.filter(personne=personne, genre="rendez_vous", faite_le__isnull=True,
                                      pour_le__gt=maintenant), utilisateur).order_by("pour_le").first()


def modeles(personne, utilisateur, maintenant=None):
    """Les messages courants proposés pour cette personne : (clé, nom, corps). Le premier est une page blanche."""
    from . import pieces
    maintenant = maintenant or timezone.now()
    liste = [("libre", "Message libre", "")]
    rendez_vous = _rendez_vous(personne, utilisateur, maintenant)
    if rendez_vous:
        quand = timezone.localtime(rendez_vous.pour_le)
        heure = f"{quand.hour} h" + (f" {quand.minute:02d}" if quand.minute else "")
        lieu = f", {rendez_vous.maison.adresse}, {rendez_vous.maison.commune}" if rendez_vous.maison_id else ""
        liste.append(("rendez_vous", "Confirmer notre rendez-vous",
                      f"Je vous confirme notre rendez-vous {pieces._jour_long(quand.date())} à {heure}{lieu}. "
                      "En cas d’empêchement, un simple message suffit."))
    liste.append(("pas_joint", "Je n’ai pas pu vous joindre",
                  "J’ai essayé de vous joindre aujourd’hui, sans succès. Quel moment vous arrange pour que je vous "
                  "rappelle ?"))
    if personne.echanges.filter(canal="estimation").exists() and not personne.proprietes.filter(
            maison__mandats__signe_le__isnull=False).exists():
        liste.append(("apres_estimation", "Après l’estimation",
                      "Je reviens vers vous après la remise de l’estimation de votre maison. Avez-vous des questions "
                      "sur le prix ou sur la suite ? Je vous rappelle au moment qui vous arrange, sans engagement de "
                      "votre part."))
    if personne.recherches.exists():
        liste.append(("recherche", "Où en est sa recherche",
                      "Où en est votre recherche ? Si vos critères ont changé (budget, communes, surface), dites-le-moi : "
                      "je mets votre fiche à jour pour ne vous proposer que ce qui vous correspond."))
    return liste


def brouillon(personne, utilisateur, cle="libre", maintenant=None):
    """Le message entier, prêt à être repris : le salut, le corps du modèle, la signature."""
    from . import pieces
    choix = {c: (nom, corps) for c, nom, corps in modeles(personne, utilisateur, maintenant)}
    nom, corps = choix.get(cle, choix["libre"])
    return "\n\n".join([_salut(personne), corps, pieces._signature(utilisateur)])


def nom_du_modele(personne, utilisateur, cle, maintenant=None):
    return {c: nom for c, nom, _ in modeles(personne, utilisateur, maintenant)}.get(cle, "Message libre")


def refus(personne, texte, canal=None):
    """Pourquoi ce message ne peut pas partir (sans canal), ou être noté comme envoyé (avec), ou rien."""
    texte = (texte or "").strip()
    if not (personne.telephone or personne.courriel):
        return "Sa fiche n’a ni téléphone ni courriel : complétez-la d’abord."
    if canal is None:
        pass
    elif canal not in CANAUX:
        return "Indiquez comment le message est parti : par SMS ou par courriel."
    elif canal == "sms" and not personne.telephone:
        return "Sa fiche n’a pas de téléphone : envoyez-le par courriel, ou complétez la fiche."
    elif canal == "courriel" and not personne.courriel:
        return "Sa fiche n’a pas de courriel : envoyez-le par SMS, ou complétez la fiche."
    if len(texte) < 20:
        return "Écrivez le message avant de noter l’envoi."
    if len(texte) > LONGUEUR:
        return f"Ce message est trop long ({len(texte)} caractères, {LONGUEUR} au plus) : raccourcissez-le."
    lignes = [ligne.strip() for ligne in texte.splitlines() if ligne.strip()]
    if len(lignes) < 2 or lignes[1].startswith("Bien cordialement"):
        return "Le message est encore vide entre le bonjour et la signature : écrivez-le."
    return ""


@transaction.atomic
def noter_l_envoi(personne, auteur, texte, canal, cle="libre", maison=None, maintenant=None):
    """« C'est envoyé » : le texte parti est gardé tel quel dans l'historique de la personne."""
    probleme = refus(personne, texte, canal)
    if probleme:
        raise ValidationError(probleme)
    titre = f"{nom_du_modele(personne, auteur, cle, maintenant)}, {CANAUX[canal]}"
    echange = garder([personne], maison, auteur, titre, texte, maintenant)[0]
    Journal.objects.create(auteur=auteur, par_ia=False, action="message envoyé", objet=f"Personne {personne.pk}",
                           detail=titre[:200])
    return echange
