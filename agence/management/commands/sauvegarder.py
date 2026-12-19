from django.core.management.base import BaseCommand, CommandError

from agence.sauvegarde import ErreurSauvegarde, sauvegarder


class Command(BaseCommand):
    help = "Écrit une sauvegarde chiffrée de la base dans le fichier indiqué."

    def add_arguments(self, parser):
        parser.add_argument("chemin")

    def handle(self, chemin, **options):
        try:
            taille = sauvegarder(chemin)
        except ErreurSauvegarde as erreur:
            raise CommandError(str(erreur))
        self.stdout.write(f"Sauvegarde écrite : {chemin} ({taille} octets)")
