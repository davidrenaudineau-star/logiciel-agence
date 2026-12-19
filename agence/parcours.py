"""Étape 1 du déroulé : l'arrivée d'une demande, et la liste du jour de l'agent."""

from django.db import transaction
from django.utils import timezone

from .horaires import ajouter_heures_ouvrees
from .models import CompteRendu, Demande, Journal, Maison, Mandat, Personne, Reglage, Tache


@transaction.atomic
def recevoir_demande(*, nom, canal, objet, prenom="", courriel="", telephone="", texte="",
                     adresse="", code_postal="", commune="", responsable=None, recue_le=None):
    """Toute demande, quel que soit le canal, arrive ici : même liste, même traitement.

    Si une seule fiche a déjà ce courriel ou ce téléphone, la demande s'y rattache.
    S'il y en a plusieurs, une nouvelle fiche est créée et l'agent devra trancher « même personne ? ».
    """
    recue_le = recue_le or timezone.now()
    semblables = list(Personne.doublons_possibles(courriel=courriel, telephone=telephone)[:5])
    if len(semblables) == 1:
        personne, nouvelle = semblables[0], False
    else:
        personne = Personne.objects.create(
            prenom=prenom, nom=nom, courriel=courriel, telephone=telephone, origine=canal, responsable=responsable
        )
        nouvelle = True

    maison = None
    if objet == "estimation" and adresse:
        maison = Maison.objects.create(
            adresse=adresse, code_postal=code_postal, commune=commune, responsable=responsable
        )
        Mandat.objects.create(maison=maison, responsable=responsable)

    demande = Demande.objects.create(
        personne=personne, maison=maison, canal=canal, objet=objet, texte=texte,
        recue_le=recue_le, responsable=responsable,
    )
    delai = int(Reglage.valeur_de("rappel_vendeur_heures_ouvrees", "2"))
    Tache.objects.create(
        titre=f"Rappeler {personne} ({objet}, reçu par {canal})",
        pour_le=ajouter_heures_ouvrees(recue_le, delai), maison=maison, responsable=responsable,
    )
    if nouvelle and len(semblables) > 1:
        Tache.objects.create(
            titre=f"Même personne ? {personne} ressemble à {len(semblables)} fiches existantes",
            pour_le=recue_le, responsable=responsable,
        )
    Journal.objects.create(
        par_ia=False, action="demande reçue", objet=f"Demande {demande.pk}",
        detail=f"{canal}, {objet}, " + ("nouvelle fiche" if nouvelle else "rattachée à une fiche existante"),
    )
    return demande


def liste_du_jour(utilisateur, maintenant=None):
    """L'écran d'accueil de l'agent : ce qu'il y a à faire aujourd'hui, le plus urgent d'abord."""
    maintenant = maintenant or timezone.now()
    fin_de_journee = timezone.localtime(maintenant).replace(hour=23, minute=59, second=59)
    taches = Tache.objects.filter(faite_le__isnull=True, pour_le__lte=fin_de_journee)
    if utilisateur.role == utilisateur.Role.NEGOCIATEUR:
        taches = taches.filter(responsable=utilisateur)
    taches = list(taches.order_by("pour_le"))
    return {
        "a_valider": list(CompteRendu.objects.filter(valide_par__isnull=True).order_by("semaine_du")),
        "en_retard": [t for t in taches if t.pour_le < maintenant],
        "aujourd_hui": [t for t in taches if t.pour_le >= maintenant],
        "demandes_sans_reponse": list(Demande.objects.filter(traitee_le__isnull=True).order_by("recue_le")),
    }
