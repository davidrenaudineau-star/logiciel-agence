"""Étape 1 du déroulé : l'arrivée d'une demande, et la liste du jour de l'agent."""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .horaires import ajouter_heures_ouvrees
from .models import CompteRendu, Demande, Journal, Maison, Mandat, Personne, Reglage, Tache, Visite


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
        pour_le=ajouter_heures_ouvrees(recue_le, delai), maison=maison, demande=demande,
        responsable=responsable,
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


def a_lui(requete, utilisateur, champ="responsable"):
    """Le titulaire voit tout. Un négociateur voit ses dossiers, et ce qui n'est encore à personne."""
    if utilisateur.role != utilisateur.Role.NEGOCIATEUR:
        return requete
    return requete.filter(Q(**{champ: utilisateur}) | Q(**{f"{champ}__isnull": True}))


def demandes_sans_reponse(utilisateur):
    return a_lui(Demande.objects.filter(traitee_le__isnull=True), utilisateur).select_related(
        "personne", "maison").order_by("recue_le")


def liste_du_jour(utilisateur, maintenant=None):
    """L'écran d'accueil de l'agent : ce qu'il y a à faire aujourd'hui, le plus urgent d'abord."""
    maintenant = maintenant or timezone.now()
    debut_de_journee = timezone.localtime(maintenant).replace(hour=0, minute=0, second=0, microsecond=0)
    fin_de_journee = debut_de_journee.replace(hour=23, minute=59, second=59)
    ouvertes = a_lui(Tache.objects.filter(faite_le__isnull=True), utilisateur).select_related(
        "maison", "demande__personne").order_by("pour_le")
    taches = list(ouvertes.filter(pour_le__lte=fin_de_journee))
    visites = a_lui(Visite.objects.filter(creneau__range=(debut_de_journee, fin_de_journee)), utilisateur)
    a_valider = a_lui(CompteRendu.objects.filter(valide_par__isnull=True), utilisateur, "mandat__responsable")
    return {
        "a_valider": list(a_valider.select_related("mandat__maison").order_by("semaine_du")),
        "en_retard": [t for t in taches if t.pour_le < maintenant],
        "aujourd_hui": [t for t in taches if t.pour_le >= maintenant],
        "visites": list(visites.select_related("maison").prefetch_related("visiteurs").order_by("creneau")),
        "ensuite": list(ouvertes.filter(pour_le__gt=fin_de_journee)[:5]),
        "demandes_sans_reponse": list(demandes_sans_reponse(utilisateur)),
    }


@transaction.atomic
def cocher_tache(tache, auteur, maintenant=None):
    """Cocher une tâche. Si c'est un rappel, la demande est répondue du même geste."""
    maintenant = maintenant or timezone.now()
    if tache.faite_le:
        return tache
    tache.faite_le = maintenant
    tache.save(update_fields=["faite_le"])
    if tache.demande_id and not tache.demande.traitee_le:
        tache.demande.traitee_le = maintenant
        tache.demande.save(update_fields=["traitee_le"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="tâche faite", objet=f"Tâche {tache.pk}",
                           detail=tache.titre)
    return tache


@transaction.atomic
def valider_compte_rendu(compte_rendu, auteur):
    """L'agent a lu le compte rendu écrit par l'IA et l'approuve. L'envoi au vendeur se fait ensuite."""
    if compte_rendu.valide_par_id:
        return compte_rendu
    compte_rendu.valide_par = auteur
    compte_rendu.valide_le = timezone.now()
    compte_rendu.save(update_fields=["valide_par", "valide_le"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="compte rendu validé",
                           objet=f"Compte rendu {compte_rendu.pk}", detail=str(compte_rendu.mandat.maison))
    return compte_rendu


@transaction.atomic
def decocher_tache(tache, auteur):
    """Un appui par erreur se rattrape : la tâche revient, et la demande redevient sans réponse."""
    if not tache.faite_le:
        return tache
    if tache.demande_id and tache.demande.traitee_le == tache.faite_le:
        tache.demande.traitee_le = None
        tache.demande.save(update_fields=["traitee_le"])
    tache.faite_le = None
    tache.save(update_fields=["faite_le"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="tâche rouverte", objet=f"Tâche {tache.pk}",
                           detail=tache.titre)
    return tache


@transaction.atomic
def noter_appel_sans_reponse(tache, auteur, maintenant=None):
    """« Pas joint » : la demande reste sans réponse, et le rappel revient après le délai habituel."""
    maintenant = maintenant or timezone.now()
    delai = int(Reglage.valeur_de("rappel_vendeur_heures_ouvrees", "2"))
    tache.essais += 1
    tache.pour_le = ajouter_heures_ouvrees(maintenant, delai)
    tache.save(update_fields=["essais", "pour_le"])
    Journal.objects.create(auteur=auteur, par_ia=False, action="appel sans réponse", objet=f"Tâche {tache.pk}",
                           detail=f"{tache.titre} (essai {tache.essais})")
    return tache


@transaction.atomic
def corriger_compte_rendu(compte_rendu, auteur, texte):
    """L'agent reprend le texte écrit par l'IA avant de le valider."""
    texte = texte.strip()
    if texte and texte != compte_rendu.texte and not compte_rendu.valide_par_id:
        compte_rendu.texte = texte
        compte_rendu.save(update_fields=["texte"])
        Journal.objects.create(auteur=auteur, par_ia=False, action="compte rendu corrigé",
                               objet=f"Compte rendu {compte_rendu.pk}", detail=str(compte_rendu.mandat.maison))
    return compte_rendu
