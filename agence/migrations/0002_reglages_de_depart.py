from django.db import migrations

REGLAGES = [
    ("rappel_vendeur_heures_ouvrees", "2", "Rappel d'un vendeur après sa demande"),
    ("rendez_vous_estimation_jours", "3", "Rendez-vous d'estimation"),
    ("remise_prix_jours", "3", "Remise du dossier et du prix après la visite (5 au plus)"),
    ("relances_vendeur_non_signe_jours", "3,10,30", "Relances d'un vendeur estimé mais non signé, puis arrêt"),
    ("relances_pieces_jours", "3,7", "Relances des pièces manquantes"),
    ("avant_premiere_jours", "3", "Durée de l'avant-première"),
    ("jour_compte_rendu", "lundi", "Jour du compte rendu au vendeur"),
    ("point_prix_jours_sans_demande", "15", "Point sur le prix : jours sans demande de visite sérieuse"),
    ("point_prix_visites_sans_suite", "6", "Point sur le prix : visites sans seconde visite ni offre"),
    ("point_fin_exclusivite_jours", "30", "Point avant la fin de l'exclusivité"),
    ("offre_vers_compromis_jours", "21", "De l'offre acceptée au compromis (alerte à 10 jours sans date)"),
    ("tache_depot_pret_jours", "5", "Tâche avant le dépôt des demandes de prêt"),
    ("taches_limite_pret_jours", "15,5", "Tâches avant la date limite du prêt"),
    ("tache_acte_jours", "15", "Tâche avant l'acte"),
    ("avis_apres_acte_jours", "3", "Avis demandé après la vente"),
    ("acheteur_inactif_jours", "60", "Question « cherchez-vous toujours ? »"),
]


def poser(apps, schema_editor):
    Reglage = apps.get_model("agence", "Reglage")
    for cle, valeur, explication in REGLAGES:
        Reglage.objects.get_or_create(cle=cle, defaults={"valeur": valeur, "explication": explication})


class Migration(migrations.Migration):
    dependencies = [("agence", "0001_initial")]
    operations = [migrations.RunPython(poser, migrations.RunPython.noop)]
