from django.core.management.base import BaseCommand, CommandError

from agence.sauvegarde import ErreurSauvegarde, restaurer


class Command(BaseCommand):
    help = "Restaure une sauvegarde chiffrée. REMPLACE le contenu de la base."

    def add_arguments(self, parser):
        parser.add_argument("chemin")
        parser.add_argument("--oui", action="store_true", help="Confirme le remplacement de la base.")

    def handle(self, chemin, oui, **options):
        if not oui:
            raise CommandError("La restauration remplace toute la base. Relancez avec --oui pour confirmer.")
        try:
            restaurer(chemin)
        except ErreurSauvegarde as erreur:
            raise CommandError(str(erreur))
        self.stdout.write("Base restaurée.")
