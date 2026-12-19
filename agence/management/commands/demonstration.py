"""Remplit une base d’essai avec de faux dossiers, pour regarder les écrans. Jamais sur les données réelles."""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from agence.models import CompteRendu, Maison, Mandat, Personne, Tache, Utilisateur, Visite
from agence.parcours import cocher_tache, recevoir_demande

# Numéros réservés à la fiction (06 39 98 ..), noms et adresses inventés.
MAISONS = [
    ("14 chemin des Restanques", "13510", "Éguilles", 165, 1800, "agence/demo/maison-1.jpg"),
    ("8 traverse du Vieux Moulin", "13090", "Aix-en-Provence", 142, 950, "agence/demo/maison-2.jpg"),
    ("31 route de la Bastide Rose", "13122", "Ventabren", 180, 2400, "agence/demo/maison-3.jpg"),
    ("5 impasse des Bougainvilliers", "13770", "Venelles", 128, 700, "agence/demo/maison-4.jpg"),
    ("22 chemin du Puits Neuf", "13100", "Le Tholonet", 210, 3100, "agence/demo/maison-5.jpg"),
]


class Command(BaseCommand):
    help = "Crée de faux dossiers pour regarder les écrans (base d’essai seulement)."

    def handle(self, *args, **options):
        if settings.EN_REEL:
            raise CommandError("Refusé : cette commande ne s’utilise jamais sur les données réelles.")
        if Maison.objects.exists():
            raise CommandError("La base contient déjà des dossiers : rien n’a été ajouté.")

        maintenant = timezone.now()
        matin = timezone.localtime(maintenant).replace(hour=8, minute=0, second=0, microsecond=0)
        agent = Utilisateur.objects.create_user(
            "demonstration", password="demonstration", first_name="Camille", last_name="Essai",
            role=Utilisateur.Role.TITULAIRE,
        )
        maisons = []
        for adresse, code, commune, surface, terrain, photo in MAISONS:
            maison = Maison.objects.create(adresse=adresse, code_postal=code, commune=commune, surface_m2=surface,
                                           terrain_m2=terrain, photo=photo, responsable=agent)
            Mandat.objects.create(maison=maison, responsable=agent)
            maisons.append(maison)

        lundi = (matin - timedelta(days=matin.weekday() + 7)).date()  # la semaine passée
        CompteRendu.objects.create(
            mandat=maisons[0].mandats.first(), semaine_du=lundi,
            chiffres={"visites": 3, "demandes": 7, "vues": 412},
            texte="Bonjour,\n\nTrois visites ont eu lieu cette semaine. Deux familles ont beaucoup aimé le jardin "
                  "et la pièce de vie. Une remarque revient : la cuisine demandera des travaux.\n\n"
                  "Une des deux familles souhaite revenir avec un artisan la semaine prochaine. "
                  "Nous vous proposons de garder le prix actuel et de refaire le point après cette seconde visite.",
        )
        CompteRendu.objects.create(
            mandat=maisons[2].mandats.first(), semaine_du=lundi,
            chiffres={"visites": 1, "demandes": 4, "vues": 268},
            texte="Bonjour,\n\nUne visite cette semaine, avec un couple qui cherche à Ventabren depuis six mois. "
                  "Ils ont apprécié la vue et le calme. Leur financement est vérifié.\n\n"
                  "Nous attendons leur retour d’ici mardi.",
        )

        Tache.objects.create(titre="Relancer le diagnostiqueur", maison=maisons[3],
                             pour_le=matin - timedelta(days=1) + timedelta(hours=9), responsable=agent)
        recevoir_demande(prenom="Hélène", nom="Fabregat", telephone="06 39 98 01 12", canal="site",
                         objet="estimation", adresse="3 chemin de la Source", code_postal="13510",
                         texte="Maison de famille, souhaite vendre avant l’été. Joignable le matin.",
                         commune="Éguilles", responsable=agent, recue_le=maintenant - timedelta(hours=5))
        recevoir_demande(prenom="Julien", nom="Mercadier", telephone="06 39 98 01 27", canal="application",
                         objet="visite", responsable=agent, recue_le=maintenant - timedelta(minutes=20))
        ancienne = recevoir_demande(prenom="Sophie", nom="Roumanille", telephone="06 39 98 01 44", canal="Instagram",
                                    objet="question", responsable=agent, recue_le=maintenant - timedelta(days=2))
        cocher_tache(ancienne.taches.first(), agent, maintenant - timedelta(days=2) + timedelta(hours=1))

        soir = matin.replace(hour=23, minute=30)
        for heures, minutes, titre, maison in [
            (16, 0, "Envoyer les photos retouchées au vendeur", maisons[1]),
            (18, 0, "Préparer le dossier d’estimation", maisons[4]),
        ]:
            Tache.objects.create(titre=titre, maison=maison, responsable=agent,
                                 pour_le=min(max(matin.replace(hour=heures, minute=minutes),
                                                 maintenant + timedelta(minutes=30)), soir))
        visiteurs = [
            Personne.objects.create(prenom="Antoine", nom="Bellon", telephone="06 39 98 01 63", responsable=agent),
            Personne.objects.create(prenom="Claire", nom="Bellon", telephone="06 39 98 01 64", responsable=agent),
        ]
        visite = Visite.objects.create(
            maison=maisons[1], responsable=agent,
            creneau=min(max(matin.replace(hour=14, minute=30), maintenant + timedelta(minutes=45)), soir),
        )
        visite.visiteurs.set(visiteurs)
        Tache.objects.create(titre="Rendez-vous d’estimation chez Mme Fabregat", responsable=agent,
                             pour_le=matin + timedelta(days=1, hours=2))
        self.stdout.write("Faux dossiers créés. Connexion : demonstration / demonstration")
