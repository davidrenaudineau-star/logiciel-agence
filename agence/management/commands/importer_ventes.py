from django.core.management.base import BaseCommand

from agence.estimer import importer_ventes


class Command(BaseCommand):
    help = ("Range dans la base les ventes publiques de maisons (fichiers DVF de l'État, csv ou csv.gz). "
            "Exemple : manage.py importer_ventes 13_2024.csv.gz 13_2025.csv.gz --commune Éguilles --commune Venelles")

    def add_arguments(self, parser):
        parser.add_argument("fichiers", nargs="+")
        parser.add_argument("--commune", action="append", help="ne garder que ces communes (option répétable)")

    def handle(self, *args, **options):
        total = importer_ventes(options["fichiers"], options["commune"])
        self.stdout.write(f"{total} ventes de maisons rangées.")
