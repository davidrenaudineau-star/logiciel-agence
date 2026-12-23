"""Remplit une base d’essai avec de faux dossiers, pour regarder les écrans. Jamais sur les données réelles."""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from agence.models import (CompteRendu, Controle, Echange, Estimation, Financement, Maison, Mandat, Personne, Proprietaire, Recherche, Reglage, SignatureMandat, Tache, Utilisateur,
                           VenteReelle, Visite)
from agence import estimer
from agence import visites as les_visites
from agence.registre import signer_mandat
from agence.parcours import cocher_tache, recevoir_demande

# Numéros réservés à la fiction (06 39 98 ..), noms et adresses inventés.
MAISONS = [
    ("14 chemin des Restanques", "13510", "Éguilles", 165, 1800, "agence/demo/maison-1.jpg"),
    ("8 traverse du Vieux Moulin", "13090", "Aix-en-Provence", 142, 950, "agence/demo/maison-2.jpg"),
    ("31 route de la Bastide Rose", "13122", "Ventabren", 180, 2400, "agence/demo/maison-3.jpg"),
    ("5 impasse des Bougainvilliers", "13770", "Venelles", 128, 700, "agence/demo/maison-4.jpg"),
    ("22 chemin du Puits Neuf", "13100", "Le Tholonet", 210, 3100, "agence/demo/maison-5.jpg"),
]

VENTES = [
    ("Le Tholonet", "13100", [
        ("CHEMIN DES CIGALES", 5, 195, 2800, 1180000), ("ROUTE DU VALLON CLAIR", 7, 220, 3400, 1340000),
        ("CHEMIN DE LA GARRIGUE", 9, 180, 2100, 1020000), ("IMPASSE DES MICOCOULIERS", 11, 240, 4200, 1495000),
        ("CHEMIN DU BERGER", 13, 205, 2600, 1150000), ("TRAVERSE DES AMANDIERS", 15, 170, 1900, 960000),
        ("CHEMIN DE LA FONT VIEILLE", 18, 230, 3900, 1390000), ("ROUTE DES PINS PARASOLS", 20, 190, 2300, 1090000),
        ("CHEMIN DES LAVANDINS", 24, 215, 3000, 1235000), ("ALLEE DU CADE", 27, 160, 2500, 310000),
        ("CHEMIN DE L ERMITAGE", 30, 250, 5200, 1580000), ("IMPASSE DU ROMARIN", 8, 120, 900, 690000),
        ("CHEMIN DES OLIVETTES", 16, 95, 700, 560000), ("ROUTE DU PLATEAU", 22, 310, 6000, 1950000),
    ]),
    ("Éguilles", "13510", [
        ("CHEMIN DES FIGUIERS", 4, 150, 1500, 815000), ("TRAVERSE DU LAVOIR", 6, 175, 2000, 930000),
        ("CHEMIN DE LA COLLINE", 10, 160, 1700, 870000), ("IMPASSE DES GENETS", 12, 140, 1300, 742000),
        ("CHEMIN DU PIGEONNIER", 14, 185, 2400, 985000), ("ROUTE DES VIGNES HAUTES", 17, 170, 1600, 905000),
        ("CHEMIN DE LA BERGERIE", 21, 155, 2100, 836000), ("ALLEE DES CYPRES", 26, 130, 1200, 705000),
        ("CHEMIN DES AIRES", 29, 200, 2600, 1040000),
    ]),
]


def _faux_pdf(cle):
    """Une page blanche qui dit ce qu'elle est : la démonstration ne contient aucun vrai document."""
    from django.core.files.base import ContentFile
    texte = f"BT /F1 18 Tf 72 760 Td (Document de demonstration : {cle}) Tj ET".encode()
    objets = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
              b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
              b"/Resources << /Font << /F1 5 0 R >> >> >>",
              b"<< /Length %d >>\nstream\n%s\nendstream" % (len(texte), texte),
              b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    corps, places = b"%PDF-1.4\n", []
    for rang, objet in enumerate(objets, 1):
        places.append(len(corps))
        corps += b"%d 0 obj\n%s\nendobj\n" % (rang, objet)
    table = len(corps)
    corps += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objets) + 1)
    corps += b"".join(b"%010d 00000 n \n" % place for place in places)
    corps += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objets) + 1, table)
    return ContentFile(corps, name=f"{cle}-demonstration.pdf")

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

        # Deux maisons déjà en vente. Pour la démonstration, le mandat est posé directement à « signé » ;
        # dans le vrai parcours, seul registre.signer_mandat le fait, après ses contrôles.
        vendeurs = [("Bernard", "Castellan", "06 39 98 01 31", 0, 895000, 38),
                    ("Nadine", "Rostaing", "06 39 98 01 52", 2, 1150000, 21)]
        for prenom, nom, telephone, rang, prix, jours in vendeurs:
            vendeur = Personne.objects.create(prenom=prenom, nom=nom, telephone=telephone, origine="site",
                                              civilite="Monsieur" if prenom == "Bernard" else "Madame",
                                              courriel=f"{prenom}.{nom}@exemple.fr".lower(), responsable=agent)
            quand = maintenant - timedelta(days=jours)
            lien = Proprietaire.objects.create(maison=maisons[rang], personne=vendeur, titre=Proprietaire.Titre.SEUL,
                                               justificatif_vu_le=quand.date())
            Controle.objects.create(personne=vendeur, maison=maisons[rang], pieces_vues="Carte d’identité", piece_type="cni",
                                    niveau_risque="faible", gel_avoirs_verifie_le=quand.date(), valide_par=agent,
                                    valide_le=quand)
            mandat = Mandat.objects.get(maison=maisons[rang])
            mandat.etat, mandat.prix = Mandat.Etat.ESTIMEE, prix
            mandat.fiche_information_remise_le = mandat.bareme_remis_le = quand - timedelta(hours=1)
            mandat.formulaire_retractation_remis_le = quand - timedelta(hours=1)
            mandat.exemplaire_remis_le, mandat.signe_a = quand, maisons[rang].commune
            mandat.save()
            SignatureMandat.objects.create(mandat=mandat, proprietaire=lien, signe_le=quand)
            signer_mandat(mandat, agent)  # le vrai parcours : contrôles du verrou, puis numéro au registre
            Echange.objects.create(personne=vendeur, maison=maisons[rang], auteur=agent,
                                   quand=maintenant - timedelta(days=jours + 9), suite="Rendez-vous fixé",
                                   texte="Souhaite vendre avant l’été. Tient au prix, ouvert à la discussion.")
            Estimation.objects.create(
                maison=maisons[rang], responsable=agent, prix_conseille=prix, fourchette_basse=prix - 45000,
                fourchette_haute=prix + 30000, remise_le=(maintenant - timedelta(days=jours + 4)).date(),
                points_forts="Jardin plat et arboré, pièce de vie traversante, quartier calme.",
                points_faibles="Cuisine et salle d’eau à reprendre.",
                justification="Le jardin plat et la pièce de vie traversante placent la maison en haut des ventes "
                              "du secteur ; la cuisine à reprendre empêche d’aller au-delà.")
            Echange.objects.create(personne=vendeur, maison=maisons[rang], auteur=agent, canal="estimation", texte="",
                                   quand=maintenant - timedelta(days=jours + 4),
                                   suite=f"{prix:,} € honoraires inclus".replace(",", "\u202f"))

        # La maison à estimer a son vendeur : sans lui, l'estimation ne peut pas être remise.
        futur = Personne.objects.create(prenom="Étienne", nom="Laugier", telephone="06 39 98 01 44", origine="site",
                                        responsable=agent)
        Proprietaire.objects.create(maison=maisons[4], personne=futur, titre=Proprietaire.Titre.SEUL)
        Echange.objects.create(personne=futur, maison=maisons[4], auteur=agent, quand=maintenant - timedelta(days=3),
                               suite="Rendez-vous fixé", texte="Mutation à Lyon en juin. A vu deux autres agences.")
        Mandat.objects.filter(maison=maisons[4]).update(etat=Mandat.Etat.RENDEZ_VOUS)

        # Un mandat en préparation : estimation remise vendredi, un couple, la moitié des points réglés.
        from datetime import date
        paul = Personne.objects.create(prenom="Paul", nom="Vasseur", telephone="06 39 98 01 85", origine="site",
                                       civilite="Monsieur", responsable=agent, ne_le=date(1971, 9, 14), ne_a="Marseille")
        irene = Personne.objects.create(prenom="Irène", nom="Vasseur", telephone="06 39 98 01 86", responsable=agent)
        vendredi = maintenant - timedelta(days=3)
        lien_paul = Proprietaire.objects.create(maison=maisons[3], personne=paul, titre=Proprietaire.Titre.EPOUX,
                                                justificatif_vu_le=vendredi.date())
        Proprietaire.objects.create(maison=maisons[3], personne=irene, titre=Proprietaire.Titre.EPOUX)
        Controle.objects.create(personne=paul, maison=maisons[3], pieces_vues="Carte d’identité", piece_type="cni",
                                niveau_risque="faible", gel_avoirs_verifie_le=vendredi.date(), valide_par=agent, valide_le=vendredi)
        Estimation.objects.create(
            maison=maisons[3], responsable=agent, prix_conseille=695000, fourchette_basse=670000,
            fourchette_haute=710000, remise_le=vendredi.date(), points_forts="Plain-pied, proche des écoles.",
            points_faibles="Terrain petit pour le secteur.")
        Echange.objects.create(personne=paul, maison=maisons[3], auteur=agent, canal="estimation", texte="",
                               quand=vendredi, suite="695\u202f000 € honoraires inclus")
        Mandat.objects.filter(maison=maisons[3]).update(
            etat=Mandat.Etat.ESTIMEE, prix=695000, fiche_information_remise_le=vendredi, bareme_remis_le=vendredi)
        Tache.objects.create(titre="Rappeler Paul Vasseur après l’estimation", genre="appel", maison=maisons[3],
                             personne=paul, responsable=agent, pour_le=maintenant + timedelta(hours=4))

        # Pièces et diagnostics : un dossier bien avancé, un autre qui commence.
        from agence import pieces
        jour = maintenant.date()
        pieces.repondre(maisons[0], 1986, {"electricite_ancienne": True, "gaz_ancien": False,
                                           "assainissement_individuel": False, "zone_termites": True,
                                           "piscine": True, "lotissement": False, "copropriete": False,
                                           "travaux_recents": True, "panneaux_solaires": False, "forage": True,
                                           "cuve": False})
        chiffres = {"energie": "C", "climat": "B", "consommation": "148", "emissions": "9", "depense_min": "1850",
                    "depense_max": "2550", "annee_prix": "2023", "numero": "2613E0123456A"}
        pieces.recevoir_le_rapport(maisons[0], agent, [_faux_pdf("rapport")], jour - timedelta(days=30),
                                   {"dpe": "", "amiante": "absence", "electricite": "presence"}, chiffres,
                                   "Cabinet de démonstration", maintenant=maintenant)
        pieces.recevoir(maisons[0], "erp", agent, fichier=_faux_pdf("erp"), fait_le=jour - timedelta(days=150),
                        note="Cabinet de démonstration", maintenant=maintenant)
        pieces.demander_au_vendeur(maisons[0], agent, maintenant - timedelta(days=4))
        for cle in ("titre", "etat_civil"):
            pieces.recevoir(maisons[0], cle, agent, fichier=_faux_pdf(cle), note="Copie remise par le vendeur",
                            maintenant=maintenant - timedelta(days=1))
        from datetime import time
        pieces.commander(maisons[0], agent, "Cabinet de démonstration", jour + timedelta(days=8), time(9, 30),
                         maintenant - timedelta(days=4))
        pieces.noter_sans_objet(maisons[0], "plans", True, "Le vendeur n’en a plus")
        pieces.noter_sans_objet(maisons[0], "raccordement", True, "La commune ne le demande pas")
        pieces.repondre(maisons[2], 1962, {"electricite_ancienne": True, "gaz_ancien": True,
                                           "assainissement_individuel": None, "zone_termites": None,
                                           "piscine": False, "lotissement": True, "copropriete": False,
                                           "travaux_recents": None, "panneaux_solaires": True})

        # Fausses ventes « publiques » pour l'écran d'estimation : voies inventées, prix plausibles.
        for commune, code, ventes in VENTES:
            for rang, (voie, mois, surface, terrain, prix) in enumerate(ventes):
                VenteReelle.objects.create(
                    reference=f"demo-{code}-{rang}", commune=commune, code_postal=code, voie=voie, surface_m2=surface,
                    terrain_m2=terrain, prix=prix, pieces=max(4, surface // 30),
                    date=(maintenant - timedelta(days=30 * mois + 7 * rang)).date())

        # Ce que le fichier public ne dit pas encore : une vente suivie par l'agence, deux maisons à vendre.
        estimer.ajouter_reference(maisons[4], agent, "agence", "Chemin de la Tuilière", 200, 1210000, terrain=2900,
                                  jour=(maintenant - timedelta(days=40)).date(),
                                  note="Vendue en six semaines, sans négociation.")
        estimer.ajouter_reference(maisons[4], agent, "compromis", "Chemin du Bau Rouge", 225, 1320000, terrain=3600,
                                  jour=(maintenant - timedelta(days=12)).date(), note="Acte prévu en février.")
        # Les mentions de l'agence, imprimées au pied du dossier d'estimation (fictives ici).
        for cle, valeur in [("nom", "Agence de démonstration"), ("siege", "Siège : 1 cours de la Démonstration, 13100 Aix-en-Provence"),
                            ("carte", "Carte professionnelle CPI 0000 0000 000 000 000 (fictive), CCI Aix-Marseille-Provence"),
                            ("telephone", "04 39 98 01 00"), ("siren", "000 000 000"), ("rcs", "Aix-en-Provence"), ("forme", "SAS au capital de 10 000 € (fictive)"),
                            ("fonds", "Ne détient aucun fonds pour le compte de ses clients"),
                            ("mediateur", "Médiateur de démonstration, mediateur.exemple"),
                            ("bareme", "https://agence-demonstration.exemple/honoraires"), ("courriel", "bonjour@agence-demonstration.exemple")]:
            Reglage.objects.update_or_create(cle=f"agence_{cle}", defaults={"valeur": valeur})
        agent.telephone = "06 39 98 01 01"
        agent.save(update_fields=["telephone"])
        estimer.ajouter_reference(maisons[4], agent, "en_vente", "Chemin de la Sarriette", 215, 1390000, terrain=3300,
                                  note="En vente depuis cinq mois, prix baissé une fois.")
        estimer.ajouter_reference(maisons[4], agent, "en_vente", "Traverse du Cabanon", 190, 1195000, terrain=2400,
                                  note="En vente depuis trois semaines chez un confrère.")

        lundi = (matin - timedelta(days=matin.weekday() + 7)).date()  # la semaine passée
        CompteRendu.objects.create(
            mandat=maisons[2].mandats.first(), semaine_du=lundi,
            chiffres={"visites": 1, "demandes": 4, "vues": 268, "repris": True},  # écrit par l'agent : il ne suit plus les faits
            texte="Bonjour,\n\nUne visite cette semaine, avec un acheteur qui cherche à Ventabren depuis six mois. "
                  "Il a apprécié la vue et le calme. Son financement est vérifié.\n\n"
                  "Nous attendons son retour d’ici mardi.",
        )

        Tache.objects.create(titre="Relancer le diagnostiqueur", maison=maisons[2],
                             pour_le=matin - timedelta(days=1) + timedelta(hours=9), responsable=agent)
        recevoir_demande(prenom="Hélène", nom="Fabregat", telephone="06 39 98 01 12", canal="site",
                         objet="estimation", adresse="3 chemin de la Source", code_postal="13510",
                         texte="Maison de famille, souhaite vendre avant l’été. Joignable le matin.",
                         commune="Éguilles", responsable=agent, recue_le=maintenant - timedelta(hours=5))
        recevoir_demande(prenom="Julien", nom="Mercadier", telephone="06 39 98 01 27", canal="application",
                         objet="visite", maison=maisons[0], responsable=agent, recue_le=maintenant - timedelta(minutes=20))
        ancienne = recevoir_demande(prenom="Sophie", nom="Roumanille", telephone="06 39 98 01 44", canal="Instagram",
                                    objet="question", responsable=agent, recue_le=maintenant - timedelta(days=2))
        cocher_tache(ancienne.taches.first(), agent, maintenant - timedelta(days=2) + timedelta(hours=1))

        # Les estimations déjà remises gardent leurs preuves, comme dans le vrai parcours.
        for remise in Estimation.objects.filter(remise_le__isnull=False):
            remise.preuves = dict(estimer.figer(remise), taux="5.00", net=estimer.net_vendeur(remise.prix_conseille, 5),
                                  vendeur=str(estimer.vendeur_de(remise.maison)))
            remise.save(update_fields=["preuves"])

        soir = matin.replace(hour=23, minute=30)
        for heures, minutes, titre, maison in [
            (16, 0, "Envoyer les photos retouchées au vendeur", maisons[2]),
            (18, 0, "Préparer l’estimation", maisons[4]),
        ]:
            Tache.objects.create(titre=titre, maison=maison, responsable=agent,
                                 genre="estimation" if "estimation" in titre else "",
                                 pour_le=min(max(matin.replace(hour=heures, minute=minutes),
                                                 maintenant + timedelta(minutes=30)), soir))
        visiteurs = [
            Personne.objects.create(civilite="Monsieur", prenom="Antoine", nom="Bellon", telephone="06 39 98 01 63", responsable=agent),
        ]
        visite = Visite.objects.create(
            maison=maisons[0], responsable=agent,
            creneau=min(max(matin.replace(hour=14, minute=30), maintenant + timedelta(minutes=45)), soir),
        )
        visite.vendeur_prevenu_le = visite.vendeur_d_accord_le = maintenant - timedelta(days=2)
        visite.visiteur_prevenu_le = visite.confirmee_le = maintenant - timedelta(days=2) + timedelta(hours=3)
        visite.connu_vendeur = visite.connu_visiteur = visite.creneau
        visite.vendeur_confirme_le = visite.confirmee_le
        visite.bon_envoye_le = visite.adresse_ecrite_le = visite.visiteur_prevenu_le
        visite.accompagne = "Claire Bellon"
        visite.save()
        visite.visiteurs.set(visiteurs[:1])
        visiteurs[0].conjoint = "Claire Bellon"
        visiteurs[0].save()
        Recherche.objects.create(personne=visiteurs[0], responsable=agent, etat=Recherche.Etat.EN_VISITES,
                                 budget_max=950000, communes="Éguilles, Ventabren",
                                 criteres={"chambres": 4, "a_savoir": "Jardin plat pour les enfants, école à pied."})
        # Visites de la semaine passée : deux retours saisis, un qui attend.
        lundi_passe = matin - timedelta(days=matin.weekday() + 7)
        famille = Personne.objects.create(civilite="Madame", prenom="Lucie", nom="Vidal", telephone="06 39 98 01 71", responsable=agent)
        couple = Personne.objects.create(
            prenom="Marc", nom="Jourdan", telephone="06 39 98 01 78", telephone_2="06 39 98 01 79",
            courriel="marc.jourdan@exemple.fr", conjoint="Élise Jourdan", adresse="12 rue Cardinale\n13100 Aix-en-Provence",
            situation="Locataires, bail jusqu’en juin",
            responsable=agent)
        Recherche.objects.create(personne=couple, responsable=agent, etat=Recherche.Etat.DECLARE, budget_max=1200000,
                                 communes="Ventabren, Éguilles, Aix ouest")
        Financement.objects.create(personne=couple, type=Financement.Type.PRET, montant=700000, apport=500000)
        for jour, heure_, qui, interet, retour in [
            (1, 11, famille, "fort", "Ils ont eu un coup de cœur pour le jardin et la pièce de vie. Ils reviendront avec un artisan."),
            (3, 15, couple, "moyen", "Ils aiment le quartier. Pour eux, la cuisine demandera des travaux."),
        ]:
            passee = Visite.objects.create(maison=maisons[0], responsable=agent, interet=interet, retour=retour,
                                           avis_prix="correct" if interet == "fort" else "cher",
                                           note_interne="Budget à confirmer." if interet == "moyen" else "",
                                           creneau=lundi_passe + timedelta(days=jour, hours=heure_ - 8),
                                           retour_saisi_le=lundi_passe + timedelta(days=jour, hours=heure_ - 7),
                                           suite="seconde_visite" if interet == "fort" else "relance",
                                           vendeur_prevenu_le=lundi_passe, visiteur_prevenu_le=lundi_passe, adresse_ecrite_le=lundi_passe,
                                           vendeur_d_accord_le=lundi_passe, confirmee_le=lundi_passe,
                                           bon_envoye_le=lundi_passe, vendeur_confirme_le=lundi_passe,
                                           freins="" if interet == "fort" else "travaux,prix",
                                           vendeur_informe_le=lundi_passe + timedelta(days=jour, hours=heure_ - 6),
                                           visiteur_remercie_le=lundi_passe + timedelta(days=jour, hours=heure_ - 6),
                                           bon_de_visite_signe_le=lundi_passe + timedelta(hours=2),
                                           bon_comment="par SMS", bon_reponse="Lu et approuvé")
            passee.visiteurs.set([qui])
            passee.connu_vendeur = passee.connu_visiteur = passee.creneau
            passee.rappel_le = passee.creneau + timedelta(days=2)
            passee.save()
        en_attente = Visite.objects.create(maison=maisons[0], responsable=agent,
                                           creneau=min(maintenant - timedelta(hours=1),
                                                       matin - timedelta(days=2) + timedelta(hours=8, minutes=30)))
        en_attente.visiteurs.set([famille])
        avant = en_attente.creneau - timedelta(days=2)
        en_attente.vendeur_prevenu_le = en_attente.vendeur_d_accord_le = avant
        en_attente.visiteur_prevenu_le = en_attente.confirmee_le = en_attente.bon_envoye_le = avant
        en_attente.adresse_ecrite_le = avant
        en_attente.bon_de_visite_signe_le, en_attente.bon_comment = avant + timedelta(hours=1), "par SMS"
        en_attente.bon_reponse = "Lu et approuvé"
        en_attente.connu_vendeur = en_attente.connu_visiteur = en_attente.creneau
        en_attente.vendeur_confirme_le, en_attente.duree = avant, 90
        en_attente.save()
        Recherche.objects.create(personne=famille, responsable=agent, etat=Recherche.Etat.EN_VISITES, budget_max=920000,
                                 communes="Éguilles", criteres={"chambres": 4})
        Financement.objects.create(personne=famille, type=Financement.Type.PRET, apport=250000,
                                   piece_type="Accord de principe de la banque", piece_date=timezone.localdate(maintenant),
                                   verifie_par=agent, verifie_le=maintenant - timedelta(days=3))
        # Deux acheteurs inscrits qui n'ont pas encore entendu parler de la maison : l'un reçoit des messages, l'autre non.
        sophie = Personne.objects.create(civilite="Madame", prenom="Inès", nom="Lambert", telephone="06 39 98 01 85",
                                         courriel="ines.lambert@exemple.fr", responsable=agent)
        Recherche.objects.create(personne=sophie, responsable=agent, etat=Recherche.Etat.DECLARE, budget_max=900000,
                                 communes="Éguilles, Saint-Cannat", criteres={"a_savoir": "Piscine, quatre chambres."})
        les_visites.noter_l_accord(sophie, agent, True, maintenant - timedelta(days=30))
        hugo = Personne.objects.create(prenom="Hugo", nom="Morel", telephone="06 39 98 01 92", responsable=agent)
        Recherche.objects.create(personne=hugo, responsable=agent, etat=Recherche.Etat.NOUVEAU, budget_max=1000000,
                                 communes="Éguilles")
        Tache.objects.create(titre="Rendez-vous d’estimation chez Mme Fabregat", responsable=agent, genre="rendez_vous",
                             pour_le=matin + timedelta(days=1, hours=2),
                             personne=Personne.objects.filter(nom="Fabregat").first())
        Personne.objects.filter(nom="Fabregat").update(civilite="Madame")
        # Pour l'agenda : un second rendez-vous dans la semaine, rattaché à une personne et à sa maison.
        Tache.objects.create(titre="Signature du mandat avec M. et Mme Vasseur", responsable=agent, genre="rendez_vous",
                             pour_le=matin + timedelta(days=2, hours=7), personne=paul, maison=maisons[3])
        # L'annonce de la première maison : tout le parcours, jusqu'à la mise en ligne. Photos d'ambiance.
        from pathlib import Path
        from django.core.files.base import ContentFile
        from agence import annonces
        images = Path(__file__).resolve().parents[2] / "static" / "agence" / "demo"
        photo = lambda rang: ContentFile((images / f"annonce-{rang}.jpg").read_bytes(), name=f"photo-{rang}.jpg")
        annonces.ajouter_des_photos(maisons[0], agent, [photo(rang) for rang in range(1, 7)])
        annonces.noter_les_chiffres(maisons[0], agent, str(maisons[0].surface_m2), str(maisons[0].terrain_m2 or ""), "6", "4",
                                    "bon", False)
        annonces.ecrire(
            maisons[0], agent, f"Maison familiale avec jardin et piscine à {maisons[0].commune}",
            f"À {maisons[0].commune}, dans un quartier calme à dix minutes à pied du village, maison de "
            f"{maisons[0].surface_m2} m² sur un jardin plat et arboré, avec piscine de 9 m sur 4, clôturée.\n\n"
            "La pièce de vie ouvre au sud sur la terrasse et la piscine, avec des fenêtres des deux côtés. Quatre "
            "chambres, dont une de plain-pied avec sa salle d’eau, et un bureau côté jardin. Garage et deux places "
            "dans la cour. Chauffage par pompe à chaleur, posée en 2019.\n\n"
            "Construite en 1986 et bien entretenue, elle est habitable tout de suite. La cuisine et la salle d’eau de "
            "l’étage sont d’origine : à prévoir. École et commerces à dix minutes à pied, centre d’Aix à quinze "
            "minutes en voiture hors heures de pointe.")
        fiche = annonces.annonce_de(maisons[0], agent)
        annonces.noter_l_envoi(fiche, agent, maintenant - timedelta(days=22))
        annonces.noter_l_accord(fiche, agent, "par SMS", maintenant - timedelta(days=21))
        annonces.lancer_l_avant_premiere(fiche, agent, maintenant - timedelta(days=20))
        annonces.mettre_en_ligne(fiche, agent, maintenant - timedelta(days=13))
        annonces.noter_une_parution(fiche, agent, "Site de l’agence", "https://exemple.fr/annonces/eguilles-maison",
                                    maintenant - timedelta(days=13))
        annonces.noter_une_parution(fiche, agent, "Portail d’annonces", "", maintenant - timedelta(days=12))
        # La troisième maison commence : quatre photos, le reste à faire.
        annonces.ajouter_des_photos(maisons[2], agent, [photo(rang) for rang in (3, 2, 5, 4)])
        # Les reconnaissances approuvées gardent leur texte, tel qu'il a été lu.
        for approuvee in Visite.objects.filter(bon_de_visite_signe_le__isnull=False, bon_texte=""):
            approuvee.bon_texte = les_visites.texte_du_bon(approuvee)
            approuvee.save(update_fields=["bon_texte"])
        # Le point de la semaine de la première maison : préparé par le logiciel d'après les visites enregistrées.
        from agence import comptes_rendus
        lundi = (maintenant - timedelta(days=maintenant.weekday() + 7)).date()
        le_mandat = maisons[0].mandats.first()
        chiffres, texte = comptes_rendus.rediger(le_mandat, lundi, maintenant)
        CompteRendu.objects.get_or_create(mandat=le_mandat, semaine_du=lundi,
                                          defaults={"chiffres": chiffres, "texte": texte, "ecrit_par_ia": False})
        # Deux offres sur la première maison : l'une attend la réponse du vendeur, l'autre vient d'arriver.
        from agence import offres
        prix = le_mandat.prix
        premiere = offres.saisir(maisons[0], couple, agent, prix - 40000, (maintenant + timedelta(days=5)).date(),
                                 "par courriel", "pret", apport=500000, maintenant=maintenant - timedelta(days=1),
                                 conditions="Signature de l’acte souhaitée avant la fin juin.")
        offres.noter(premiere, agent, "transmettre", maintenant=maintenant - timedelta(days=1))
        offres.noter(premiere, agent, "accuse", maintenant=maintenant - timedelta(days=1) + timedelta(minutes=20))
        Tache.objects.filter(offre=premiere, genre="appel").update(faite_le=maintenant - timedelta(hours=20))  # appelé hier
        offres.saisir(maisons[0], famille, agent, prix - 50000, (maintenant + timedelta(days=7)).date(),
                      "par courriel", "pret", apport=250000, maintenant=maintenant - timedelta(minutes=50))
        self.stdout.write("Faux dossiers créés. Connexion : demonstration / demonstration")
