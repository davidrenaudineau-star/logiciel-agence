"""Les messages écrits aux clients : ce qui est parti est gardé, mot pour mot, dans l'historique.

Le logiciel prépare les textes ; pour l'instant l'agent les envoie depuis son téléphone (SMS ou courriel) et note
l'envoi. Ce module garde le texte parti, et propose quelques messages courants à écrire depuis la fiche d'une personne.
"""
from django.core.exceptions import ValidationError
from django.db import transaction
from datetime import timedelta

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


def propositions_refusees(personne):
    """Vrai si cette personne a retiré son accord aux propositions par message : on ne la relance pas par écrit."""
    from .models import Accord
    accords = Accord.objects.filter(personne=personne, finalite="alertes")
    return accords.filter(retire_le__isnull=False).exists() and not accords.filter(retire_le__isnull=True).exists()


RELANCE = "Où en est sa recherche"


def relance_recente(personne, maintenant=None):
    """La date de la dernière relance écrite sur sa recherche, si elle a moins de trente jours : pas deux par mois."""
    from datetime import timedelta
    depuis = (maintenant or timezone.now()) - timedelta(days=30)
    dernier = Echange.objects.filter(personne=personne, canal=CANAL, suite__startswith=RELANCE,
                                     quand__gte=depuis).order_by("-quand").first()
    return dernier.quand if dernier else None


def represente_par(personne):
    """Le représentant d'une personne à qui l'on n'écrit pas en direct (protégée, sous curatelle, société), ou rien."""
    from .pieces import SANS_SALUT
    lien = personne.proprietes.filter(titre__in=SANS_SALUT).order_by("pk").first()
    return (lien.represente_par or "son représentant") if lien else ""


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
        deplace = Journal.objects.filter(action="rendez-vous déplacé", objet=f"Tâche {rendez_vous.pk}").exists()
        liste.append(("rendez_vous", "Confirmer notre rendez-vous",
                      (f"Notre rendez-vous change de moment : il est maintenant prévu {pieces._jour_long(quand.date())} "
                       f"à {heure}{lieu}. Si cela ne vous convient pas, dites-le-moi : nous en trouverons un autre."
                       if deplace else
                       f"Je vous confirme notre rendez-vous {pieces._jour_long(quand.date())} à {heure}{lieu}. "
                       "En cas d’empêchement, un simple message suffit.")))
        if quand.date() == timezone.localdate(maintenant) + timedelta(days=1):
            liste.append(("rendez_vous_veille", "Rappel de la veille",
                          f"Je vous rappelle notre rendez-vous de demain, {pieces._jour_long(quand.date())} à {heure}{lieu}. "
                          "En cas d’empêchement, un simple message suffit. À demain."))
    annule = Echange.objects.filter(personne=personne, canal="note", suite="Rendez-vous annulé", texte__endswith="par l’agence.",
                                    quand__gte=maintenant - timedelta(days=2)).order_by("-quand").first()
    if annule and not Echange.objects.filter(personne=personne, canal=CANAL, suite__startswith="Rendez-vous annulé",
                                             quand__gte=annule.quand).exists():
        du = annule.texte.split(" annulé ")[0].replace("Rendez-vous du ", "")
        liste.append(("rendez_vous_annule", "Rendez-vous annulé",
                      f"Je dois annuler notre rendez-vous du {du}, et je vous prie de m’en excuser. Je vous rappelle "
                      "d’ici demain soir pour convenir d’un autre moment ; si vous préférez me proposer une date par "
                      "écrit, répondez simplement à ce message."))
    from django.db.models import Q
    from .models import Maison
    vend = any(personne in pieces.vendeurs(maison) for maison in Maison.objects.filter(
        Q(proprietaires__personne=personne) | Q(demandes__personne=personne)).distinct())
    sujet = "la vente de votre maison" if vend else "[à compléter]"
    liste.append(("pas_joint", "Je n’ai pas pu vous joindre",
                  f"J’ai essayé de vous joindre aujourd’hui au sujet de {sujet}. Dites-moi quand vous rappeler, "
                  "ou répondez-moi simplement par écrit. Si vous préférez que je ne vous rappelle pas, dites-le-moi."))
    if personne.echanges.filter(canal="estimation").exists() and not personne.proprietes.filter(
            maison__mandats__signe_le__isnull=False).exists():
        liste.append(("apres_estimation", "Après l’estimation",
                      "Je reviens vers vous après la remise de l’estimation de votre maison. Avez-vous des questions "
                      "sur le prix ou sur la suite ? Je vous rappelle au moment qui vous arrange, sans engagement de "
                      "votre part."))
    if personne.recherches.exists() and not propositions_refusees(personne) and not relance_recente(personne, maintenant):
        liste.append(("recherche", "Où en est sa recherche",
                      "Je reviens vers vous pour savoir où en est votre recherche. Si vos critères ont changé (budget, communes, surface), dites-le-moi : "
                      "je corrige ce que j’ai noté, pour mieux cibler ce que je vous propose. Si vous avez trouvé, ou si "
                      "vous ne souhaitez plus de messages, dites-le-moi aussi : j’arrête."))
    return liste


def brouillon(personne, utilisateur, cle="libre", maintenant=None):
    """Le message entier, prêt à être repris : le salut, le corps du modèle, la signature."""
    from . import pieces
    choix = {c: (nom, corps) for c, nom, corps in modeles(personne, utilisateur, maintenant)}
    nom, corps = choix.get(cle, choix["libre"])
    return "\n\n".join([_salut(personne), corps, pieces._signature(utilisateur).replace(" · ", "\n")])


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
    representant = represente_par(personne)
    if representant:
        return f"On n’écrit pas en direct à cette personne : adressez-vous à {representant}, qui la représente."
    if "[" in texte or "]" in texte:
        return "Il reste un passage entre crochets : complétez-le avant d’envoyer."
    # Un vendeur ne lit pas le nom ni les coordonnées de ceux qui ont visité sa maison, même dans un message libre.
    from django.db.models import Q
    from . import pieces, visites
    from .models import Maison, Visite
    les_siennes = [maison for maison in Maison.objects.filter(
        Q(proprietaires__personne=personne) | Q(demandes__personne=personne)).distinct()
        if personne in pieces.vendeurs(maison)]
    for visite in Visite.objects.filter(maison__in=les_siennes).exclude(visiteurs=personne).prefetch_related("visiteurs"):
        fuite = visites.alerte_du_retour(visite, texte) or visites.a_taire_dit(visite, texte)
        if fuite:
            return fuite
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
    from datetime import timedelta
    recent = (maintenant or timezone.now()) - timedelta(minutes=10)
    if Echange.objects.filter(personne=personne, canal=CANAL, texte=texte.strip(), quand__gte=recent).exists():
        raise ValidationError("Ce message vient d’être noté comme envoyé : il est déjà dans l’historique.")
    echange = garder([personne], maison, auteur, titre, texte, maintenant)[0]
    Journal.objects.create(auteur=auteur, par_ia=False, action="message envoyé", objet=f"Personne {personne.pk}",
                           detail=titre[:200])
    return echange
