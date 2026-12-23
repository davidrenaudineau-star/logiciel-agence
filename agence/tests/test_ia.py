"""Le point de passage vers l'IA : interrupteurs, plafond, masquage, repli, journal, écran du titulaire."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from agence import ia
from agence.models import AppelIA, CompteRendu, Journal, Reglage


class PilotageDeLIA(TestCase):
    def setUp(self):
        Utilisateur = get_user_model()
        self.titulaire = Utilisateur.objects.create_user("camille", password="x", role="titulaire")
        self.nego = Utilisateur.objects.create_user("louis", password="x", role="negociateur")
        self.client_agence = Utilisateur.objects.create_user("client", password="x", role="client")
        self.ecran = reverse("pilotage_ia")
        self.vus = []
        self.addCleanup(ia.brancher, None)

    def _brancher(self, reponse="Trois visites cette semaine.", lus=1000, ecrits=500):
        def fournisseur(consigne, texte, sortie_maximum):
            self.vus.append((consigne, texte))
            return reponse, lus, ecrits
        ia.brancher(fournisseur)

    def _allumer(self, plafond="30", usages=("point_du_lundi",)):
        saisie = {"allumee": "oui", "plafond": plafond}
        saisie.update({f"usage_{u}": "oui" for u in usages})
        return ia.regler(self.titulaire, saisie)

    def _demander(self, texte="Trois visites cette semaine.", **plus):
        plus.setdefault("objet", "Mandat 1")
        return ia.demander("point_du_lundi", "Rédige le point.", texte, "Texte sans IA.", auteur=self.nego, **plus)

    def test_au_depart_tout_est_eteint_et_rien_ne_part(self):
        self._brancher()
        reponse = self._demander()
        self.assertEqual((reponse.texte, reponse.par_ia, reponse.issue), ("Texte sans IA.", False, ia.ETEINTE))
        self.assertEqual(self.vus, [])
        self.assertFalse(AppelIA.objects.exists())  # rien n'est parti : rien au journal

    def test_sans_fournisseur_le_logiciel_continue_sans_ia(self):
        self._allumer()
        reponse = self._demander()
        self.assertEqual((reponse.texte, reponse.par_ia, reponse.issue), ("Texte sans IA.", False, ia.SANS_SERVICE))

    def test_l_interrupteur_de_l_usage_vaut_seul(self):
        self._brancher()
        self._allumer(usages=("annonce",))
        self.assertEqual(self._demander().issue, ia.USAGE_ETEINT)
        self._allumer()
        reponse = self._demander()
        self.assertEqual((reponse.texte, reponse.par_ia), ("Trois visites cette semaine.", True))
        with self.assertRaises(ValueError):
            ia.demander("usage_invente", "x", "y", "z")

    def test_le_cout_s_additionne_et_le_plafond_arrete(self):
        self._brancher(lus=1_000_000, ecrits=1_000_000)  # 2,20 € + 11 € = 13,20 € la demande
        self._allumer(plafond="20")
        self.assertTrue(self._demander().par_ia)
        self.assertEqual(ia.depense_du_mois(), Decimal("13.2"))
        self.assertTrue(self._demander().par_ia)  # 13,20 € < 20 € : la demande part encore
        troisieme = self._demander()
        self.assertEqual((troisieme.par_ia, troisieme.issue), (False, ia.PLAFOND))
        self.assertEqual(len(self.vus), 2)
        self.assertTrue(ia.etat()["atteint"])
        self._demander()
        self.assertEqual(AppelIA.objects.filter(issue=ia.PLAFOND).count(), 1)  # une seule ligne par jour au journal
        # Le mois suivant, le compteur repart de zéro.
        AppelIA.objects.update(quand=ia._debut_du_mois() - ia.timezone.timedelta(days=1))
        self.assertEqual(ia.depense_du_mois(), 0)

    def test_les_coordonnees_sont_masquees_puis_remises(self):
        self._brancher(reponse="Écrivez à ⟦COURRIEL 1⟧ ou appelez Mme [PERSONNE 1] au ⟦NUMERO 1⟧.")
        self._allumer()
        reponse = ia.demander("point_du_lundi", "Écris à Mme Durand (06 12 34 56 78).",
                              "Mme Durand (anne.durand@exemple.fr, 06 12 34 56 78, IBAN FR76 3000 6000 0112 3456 7890 189) "
                              "a visité. Rappeler anne.durand@exemple.fr.", "Texte sans IA.", connus=["Mme Anne Durand"])
        consigne, parti = self.vus[0]
        for secret in ("anne.durand@exemple.fr", "06 12 34 56 78", "FR76", "Durand"):
            self.assertNotIn(secret, parti)
            self.assertNotIn(secret, consigne)  # la consigne est masquée avec la même table
        self.assertEqual(parti.count("⟦COURRIEL 1⟧"), 2)
        self.assertEqual(reponse.texte, "Écrivez à anne.durand@exemple.fr ou appelez Mme Durand au 06 12 34 56 78.")
        self.assertEqual(AppelIA.objects.get().masques, 4)

    def test_chaque_forme_de_coordonnee_est_masquee(self):
        for secret in ("0033 6 12 34 56 78", "0033612345678", "+33 (0)6 12 34 56 78", "(06) 12 34 56 78",
                       "06\u202f12\u202f34\u202f56\u202f78", "06  12  34  56  78", "06/12/34/56/78", "06.12.34.56.78",
                       "+32 475 12 34 56", "+44 20 7946 0958", "fr76 3000 6000 0112 3456 7890 189",
                       "FR76-3000-6000-0112-3456-7890-189", "30006 00001 12345678901 89", "Jean.Dupont@Mail.Exemple.FR",
                       "jean(at)gmail.com", "jean@localhost"):
            parti, table = ia.masquer(f"Joindre {secret} demain.")
            self.assertEqual(len(table), 1, secret)
            self.assertNotIn(secret[-6:], parti, secret)
            self.assertEqual(ia.demasquer(parti, table), f"Joindre {secret} demain.")
        # Une date, un prix, une surface ne sont pas des coordonnées.
        for clair in ("Visite le 21/12/2026 à 10 h 40.", "Prix 1 250 000 €, 185 m², 4 chambres.", "En 2019, 3 visites."):
            self.assertEqual(ia.masquer(clair), (clair, {}))

    def test_un_nom_est_masque_sous_toutes_ses_formes(self):
        for ecrit in ("Marc Jourdan", "M. Jourdan", "marc  jourdan", "Marc\nJourdan", "JOURDAN", "Marc"):
            parti, table = ia.masquer(f"Rappeler {ecrit} lundi.", connus=["Marc Jourdan"])
            self.assertNotIn("ourdan", parti.lower(), ecrit)
            self.assertNotIn("marc", parti.lower(), ecrit)
            self.assertEqual(ia.demasquer(parti, table), f"Rappeler {ecrit} lundi.")
        for connu, ecrit in (("Awa N'Diaye", "Mme N’Diaye"), ("Awa N’Diaye", "Mme N'Diaye"), ("Anne Vidal-Roux", "Mme Vidal"),
                             ("Anne Vidal-Roux", "Mme Roux"), ("Anne Vidal-Roux", "Anne Vidal Roux"),
                             ("Jean-Pierre Dupont", "Jean Pierre Dupont"), ("Jean-Pierre Dupont", "Jean-Pierre")):
            parti, table = ia.masquer(f"Rappeler {ecrit} lundi.", connus=[connu])
            for morceau in ("Diaye", "Vidal", "Roux", "Jean", "Pierre", "Dupont", "Anne"):
                self.assertNotIn(morceau, parti, (connu, ecrit))
            self.assertEqual(ia.demasquer(parti, table), f"Rappeler {ecrit} lundi.")
        for tordu in (["Dupont --"], ["---"], ["Martin -- indivision"], ["\u2011\u2011"], [""], ["'"]):
            self.assertEqual(ia.demasquer(*ia.masquer("M. Dupont est venu.", connus=tordu)), "M. Dupont est venu.")
        for connu, ecrit in (("Awa N'Diaye", "Mme Ndiaye"), ("Paul D'Artagnan", "Dartagnan"), ("SCI Les Oliviers", "Oliviers")):
            self.assertNotIn(ecrit.split()[-1], ia.masquer(f"Voir {ecrit}.", connus=[connu])[0], connu)
        self.assertEqual(ia.masquer("Les visiteurs aiment.", connus=["SCI Les Oliviers"]), ("Les visiteurs aiment.", {}))
        parti = []
        ia.brancher(lambda consigne, texte, sortie: (parti.append((consigne, texte)), ("Bien noté.", 10, 5))[1])
        ia.demander("point_du_lundi", "Écris à Marc Jourdan.", "M. Jourdan est venu.", "REPLI", auteur=self.titulaire,
                    connus=(nom for nom in ["Marc Jourdan"]))
        self.assertNotIn("Jourdan", " ".join(parti[-1]) if parti else "")
        self.assertEqual(ia.masquer("Parcelle BK45 avec bois, lot 12.", connus=None), ("Parcelle BK45 avec bois, lot 12.", {}))
        parti, _ = ia.masquer("Helene Vidal et Hélène VIDAL, puis Mme Ly.", connus=["Hélène Vidal", "Ly"])
        self.assertNotIn("idal", parti.lower())
        self.assertNotIn("Ly", parti)
        # Un nom qui est aussi un mot courant ne mange pas le texte.
        parti, table = ia.masquer("M. Petit aime le petit jardin et le mur blanc.", connus=["Paul Petit", "Blanc"])
        self.assertIn("petit jardin et le mur blanc", parti)
        self.assertEqual(len(table), 1)
        with self.assertRaises(TypeError):
            ia.masquer("x", connus="Durand")
        # Le masquage passe avant la coupe : aucun courriel ne part à moitié.
        self._brancher()
        self._allumer()
        self._demander("a" * (ia.TEXTE_MAXIMUM - 8) + " jean.dupont@exemple.fr")
        self.assertNotIn("jean", self.vus[0][1])

    def _temps(self, geste):
        import time
        debut = time.monotonic()
        geste()
        return time.monotonic() - debut

    def test_un_jeton_que_le_service_abime_ecarte_la_reponse(self):
        self._allumer()
        for reponse in ("Bonjour ⟦PERSONNE 9⟧.", "Bonjour [Personne 1].", "Écrivez à [COURRIEL 4]."):
            self._brancher(reponse=reponse)
            self.assertEqual(self._demander("Mme Durand a visité.", connus=["Durand"]).issue, ia.REFUSEE, reponse)
        # Un texte qui contient déjà des crochets de jeton ne reçoit pas le nom d'un autre.
        self._brancher(reponse="⟦PERSONNE 1⟧ a dit oui.")
        self.assertEqual(self._demander("⟦PERSONNE 1⟧ est un modèle. M. Blin a visité.", connus=["Blin"]).texte, "Blin a dit oui.")

    def test_un_chiffre_que_le_dossier_ne_contient_pas_ecarte_la_reponse(self):
        self._brancher(reponse="Je conseille de baisser le prix à 890 000 €.")
        self._allumer()
        reponse = self._demander("Trois visites, prix affiché 920 000 €.")
        self.assertEqual((reponse.texte, reponse.par_ia, reponse.issue), ("Texte sans IA.", False, ia.REFUSEE))
        self.assertGreater(AppelIA.objects.get().cout, 0)  # la demande est partie : elle compte dans le mois
        source = "Mardi 3 mars 2026 : 4 visites, 12 demandes, prix 920 000 €, honoraires 3,5 %, 185 m²."
        for juste in ("4 visites et 12 demandes.", "Prix : 920000 €.", "920.000 euros, 3,50 %.", "1. Visites\n2. Retours",
                      "Le 1er point : 185 m2.", "Mardi 3 mars, 4 visites en mars 2026.", "Quatre visites, douze demandes.",
                      "La 2e visite, puis la 3ème.", "Un peu loin du centre, des loisirs à proximité.",
                      "Cuisine refaite à neuf. Mille mercis."):
            self.assertEqual(ia.inventions(juste, source), [], juste)
        for invente in ("Baissez à 890 000 €.", "Honoraires de 35 %.", "Baisse de 4 % dès le 12/3/2026.", "Prix : 12 €.",
                        "Baissez à huit cent quatre-vingt-dix mille euros.", "Signature lundi.", "Signature le 4 mars.", "14 demandes et 12 visites.", "Réponse avant fin avril.",
                        "On se voit demain.", "Le délai légal de rétractation court.", "C’est obligatoire.", "920 m².",
                        "Cinq visites.", "Une dizaine d’acheteurs.", "La moitié hésite.", "Une offre ce week-end.",
                        "La semaine prochaine.", "C’est imposé par la réglementation.", "Après le délai de réflexion."):
            self.assertTrue(ia.inventions(invente, source), invente)
        fiche = "Visites : 4\nDemandes : 12\nPrix : 890 000 €\nVisite à 14:30 le 19/12/2026.\n6 chambres dont 2 en rez-de-jardin. Réponse sous 48 heures. Rappel le 5 janvier."
        for juste in ("4 visites et 12 demandes.", "Visite à 14 h 30.", "Visite le 19 à 14 heures 30.", "Sous 48 h.",
                      "Deux chambres en rez-de-jardin.", "Prochaine étape : notre prochain échange.", "Offre à 890 000 euros.",
                      "Dans les prochains jours.", "1 visite sur les 4."):
            self.assertEqual(ia.inventions(juste, fiche), [], juste)
        for invente in ("12 visites et 4 demandes.", "Rappel le 5 janvier 2027.", "Samedi prochain.", "Le 18, une visite.",
                        "Visite à 15:30.", "Prix _850000 €_."):
            self.assertTrue(ia.inventions(invente, fiche), invente)
        maison = "Maison de 180 m², 4 chambres, 2 salles de bains, piscine 10 x 5, 1 garage. DPE : C. À 10 min d'Aix. Honoraires 5 %."
        for juste in ("Quatre chambres et deux salles de bains.", "À 10 minutes d'Aix.", "Classe énergie C.", "Piscine de 10 x 5.",
                      "Un garage.", "La piscine de 10 x 5 m.", "Piscine 10 m x 5 m.", "10 mètres sur 5.",
                      "180 mètres carrés habitables.", "Trois options s'offrent à vous.", "Deux pistes sont possibles."):
            self.assertEqual(ia.inventions(juste, maison), [], juste)
        for invente in ("À 5 minutes des commerces.", "À 2 km de l'autoroute.", "2 garages.", "4 places de stationnement.",
                        "Deux terrasses.", "DPE : B.", "Classé B.", "Honoraires de 1.5 %.", "14:30 €", "Piscine de 12 x 6.", "Piscine 10 x 4 m.",
                        "Terrasse de 10 m."):
            self.assertTrue(ia.inventions(invente, maison + " Visite à 14:30."), invente)
        self.assertLess(self._temps(lambda: ia.inventions("a" * 40000, "b" * 40000)), 2)
        annonce = "6 pièces, dont 4 chambres. 4 chambres dont 1 suite. Honoraires : 6 %. Piscine 10 x 5 m."
        for juste in ("La maison compte 4 chambres.", "6 pièces avec 4 chambres et 1 suite.", "Deux points à retenir.",
                      "Piscine de 5 x 10 m."):
            self.assertEqual(ia.inventions(juste, annonce), [], juste)
        for invente in ("5 chambres.", "7 pièces.", "2 suites.", "Baisser les honoraires de deux points.", "Payable en trois temps."):
            self.assertTrue(ia.inventions(invente, annonce), invente)
        self.assertLess(self._temps(lambda: ia.inventions("DPE" + " " * 40000 + "Z", annonce)), 2)
        dossier = "Visites les 15/12/2026, 17/12/2026 et 19/12/2026 à 14h30 : 3 visites, 1 offre à 860 000 €."
        for juste in ("Une offre reçue le samedi 19 décembre.", "Visites mardi 15, jeudi 17 et samedi 19 décembre.",
                      "Trois visites en décembre 2026.", "Offre reçue le 19/12.", "Les deux premières visites.",
                      "Prochaine visite le samedi 19 décembre à 14 h 30.", "Offre à 860 k€."):
            self.assertEqual(ia.inventions(juste, dossier), [], juste)
        for invente in ("Offre reçue le 21 décembre.", "Cent mille euros.", "Vingt pour cent.", "Les cinq premières visites.", "Offre du samedi 17 décembre.",
                        "Offre reçue le 19/11.", "Trois offres et une visite.", "12 offres.", "Visite à 15 h.", "Offre à 900 k€."):
            self.assertTrue(ia.inventions(invente, dossier + " 100 m², 20 vues, 1000 clics."), invente)
        # Une date du dossier donne droit à son jour et à son mois, pas aux autres.
        self.assertEqual(ia.inventions("Visite mardi, en décembre.", "Visite le 22/12/2026."), [])
        self.assertTrue(ia.inventions("Visite jeudi.", "Visite le 22/12/2026."))
        # Le journal garde les mots qui ont fait écarter, pas le texte.
        self.assertEqual(AppelIA.objects.get().ecarts, "890\u00a0000 €")
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(self.ecran), "Réponse écartée pour : 890\u00a0000 €")
        # La consigne ne sert pas de source : ses nombres n'autorisent rien.
        ia.brancher(lambda consigne, texte, sortie: ("Baisse de 100 % en 3 jours.", 10, 10))
        self.assertEqual(ia.demander("point_du_lundi", "Rédige en 3 paragraphes de 100 mots.", "Des visites.", "Repli.").issue,
                         ia.REFUSEE)

    def test_une_panne_ou_une_piece_rendent_le_repli(self):
        self._allumer()
        for folle in ("Total : " + "9" * 4400, "Le 5 avr\u0130l.", "9" * 4400 + " k€", "5 \u017feptembre"):
            ia.brancher(lambda consigne, texte, sortie, f=folle: (f, 10, 10))
            self.assertEqual(ia.demander("resume", "Résume.", "Dossier.", "REPLI", auteur=self.titulaire).texte, "REPLI")
        ia.brancher(lambda consigne, texte, sortie: 1 / 0)
        self.assertEqual(self._demander().issue, ia.PANNE)
        self.assertGreater(ia.depense_du_mois(), 0)  # une panne a pu être facturée : la réservation reste comptée
        ia.brancher(lambda consigne, texte, sortie: ("Oui.", None, "beaucoup"))
        self.assertTrue(self._demander().par_ia)
        self.assertGreater(AppelIA.objects.first().cout, 0)  # compte illisible : l'estimation reste
        ia.brancher(lambda consigne, texte, sortie: ("", 500_000, 500_000))
        self.assertEqual(self._demander().issue, ia.PANNE)
        self.assertEqual(AppelIA.objects.first().cout, Decimal("6.6"))  # une réponse vide est payée : elle compte
        for tordu in ((None, 1, 1), ("ok", "beaucoup", None), ("Oui.", 10 ** 30, -5), ("Oui.",)):
            ia.brancher(lambda consigne, texte, sortie, t=tordu: t)
            self.assertIn(self._demander(objet=None).issue, (ia.PANNE, ia.FAIT), tordu)
        self.assertLessEqual(AppelIA.objects.first().jetons_lus, ia.JETONS_MAXIMUM)
        self._brancher()
        self.assertEqual(self._demander(piece=True).issue, ia.INTERDIT)
        self.assertEqual(self.vus, [])

    def test_le_journal_ne_garde_jamais_le_texte(self):
        self._brancher()
        self._allumer()
        self._demander("Le secret de Mme Durand.")
        champs = " ".join(str(v) for v in AppelIA.objects.values().get().values())
        self.assertNotIn("secret", champs)
        self.assertNotIn("Durand", champs)

    def test_seul_le_titulaire_voit_et_regle(self):
        self.assertEqual(self.client.get(self.ecran).status_code, 302)
        for compte in (self.nego, self.client_agence):
            self.client.force_login(compte)
            self.assertIn(self.client.get(self.ecran).status_code, (302, 403))
            self.assertIn(self.client.post(self.ecran, {"allumee": "oui", "plafond": "30"}).status_code, (302, 403))
            self.assertFalse(ia.allumee())
        self.client.force_login(self.nego)
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Pilotage de l’IA")
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Pilotage de l’IA")
        page = self.client.get(self.ecran)
        self.assertContains(page, "rien ne part, rien ne coûte")
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Arrêtée")
        self.assertNotContains(page, "checked")
        self.client.post(self.ecran, {"allumee": "oui", "usage_annonce": "oui", "plafond": "45,50 €"})
        self.assertTrue(ia.allumee() and ia.usage_allume("annonce") and not ia.usage_allume("message"))
        self.assertEqual(ia.plafond(), Decimal("45.50"))
        self.assertIn("IA autorisée", Journal.objects.get(action="pilotage de l'IA réglé").detail)
        self.assertContains(self.client.get(reverse("aujourd_hui")), "en attente : aucun service relié")
        self.assertContains(self.client.get(self.ecran), "Derniers réglages")
        self.client.post(self.ecran, {"plafond": "45,50"})  # tout décoché : tout s'éteint
        self.assertFalse(ia.allumee() or ia.usage_allume("annonce"))

    def test_un_plafond_faux_est_refuse_sans_rien_changer(self):
        self.client.force_login(self.titulaire)
        for faux in ("", "beaucoup", "-5", "501", "NaN", "1e3", "Infinity"):
            page = self.client.post(self.ecran, {"allumee": "oui", "plafond": faux})
            self.assertEqual(page.status_code, 200, faux)
            self.assertContains(page, "plafond")
            self.assertFalse(ia.allumee(), faux)
        self.assertContains(self.client.post(self.ecran, {"allumee": "oui", "usage_annonce": "oui", "plafond": "trop"}),
                            "checked", count=2)  # ce qui venait d'être coché reste à l'écran
        for tordu in ("n'importe quoi", "NaN", "Infinity", "1e9", "-3", ""):
            Reglage.objects.update_or_create(cle="ia_plafond", defaults={"valeur": tordu})
            self.assertEqual(ia.plafond(), ia.PLAFOND_DEPART, tordu)
            self.assertEqual(self.client.get(self.ecran).status_code, 200)
            self.assertEqual(self.client.get(reverse("aujourd_hui")).status_code, 200)

    def test_la_depense_est_reservee_avant_l_appel(self):
        self._allumer(plafond="1")
        vus = []

        def service(consigne, texte, sortie):
            vus.append(ia.depense_du_mois())  # pendant l'appel, la réservation compte déjà
            return "Oui.", 100, 100
        ia.brancher(service)
        self.assertTrue(self._demander().par_ia)
        self.assertGreater(vus[0], 0)
        self.assertLess(ia.depense_du_mois(), vus[0])  # après l'appel, le vrai coût remplace l'estimation
        # Une demande dont l'estimation dépasse ce qui reste ne part pas.
        self._allumer(plafond="0,05")
        self.assertEqual(self._demander("x" * 50_000).issue, ia.PLAFOND)
        self.assertEqual(len(vus), 1)

    def test_tout_eteindre_agit_tout_de_suite(self):
        self._allumer()
        self.client.force_login(self.nego)
        self.assertEqual(self.client.post(self.ecran, {"action": "eteindre"}).status_code, 403)
        self.assertTrue(ia.allumee())
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(self.ecran), "Tout arrêter maintenant")
        self.assertContains(self.client.post(self.ecran, {"action": "eteindre"}, follow=True), "Tout est arrêté depuis")
        self.assertFalse(ia.allumee())
        self.assertTrue(ia.usage_allume("point_du_lundi"))  # les autres réglages restent
        self.assertNotContains(self.client.get(self.ecran), "Tout arrêter maintenant")

    def test_un_compte_rendu_n_est_pas_dit_ecrit_par_l_ia_par_defaut(self):
        self.assertFalse(CompteRendu._meta.get_field("ecrit_par_ia").default)
