from django.db import migrations, models


def reprendre(apps, schema_editor):
    """Ce que chacun savait : l'ancien moment si un report restait à dire, sinon le moment prévu."""
    Visite = apps.get_model("agence", "Visite")
    for visite in Visite.objects.all():
        ancien = visite.deplacee_du or visite.creneau
        if visite.report_vendeur:
            visite.connu_vendeur = ancien
        elif visite.vendeur_prevenu_le:
            visite.connu_vendeur = visite.creneau
        if visite.report_visiteur:
            visite.connu_visiteur = ancien
        elif visite.visiteur_prevenu_le:
            visite.connu_visiteur = visite.creneau
        if visite.confirmee_le:
            visite.vendeur_confirme_le = visite.confirmee_le
        visite.save(update_fields=["connu_vendeur", "connu_visiteur", "vendeur_confirme_le"])


class Migration(migrations.Migration):

    dependencies = [
        ("agence", "0013_visite_accord"),
    ]

    operations = [
        migrations.AddField("visite", "connu_vendeur", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("visite", "connu_visiteur", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("visite", "vendeur_confirme_le", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("visite", "rappele_le", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("visite", "duree", models.PositiveSmallIntegerField(default=45)),
        migrations.AddField("visite", "freins", models.CharField(blank=True, max_length=200)),
        migrations.RunPython(reprendre, migrations.RunPython.noop),
        migrations.RemoveField("visite", "deplacee_du"),
        migrations.RemoveField("visite", "report_vendeur"),
        migrations.RemoveField("visite", "report_visiteur"),
    ]
