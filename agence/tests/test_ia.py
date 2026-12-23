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
        def fournisseur(consigne, texte):
            self.vus.append((consigne, texte))
            return reponse, lus, ecrits
        ia.brancher(fournisseur)

    def _allumer(self, plafond="30", usages=("point_du_lundi",)):
        saisie = {"allumee": "oui", "plafond": plafond}
        saisie.update({f"usage_{u}": "oui" for u in usages})
        return ia.regler(self.titulaire, saisie)

    def _demander(self, texte="Trois visites cette semaine.", **plus):
        return ia.demander("point_du_lundi", "Rédige le point.", texte, "Texte sans IA.", auteur=self.nego,
                           objet="Mandat 1", **plus)

    def test_au_depart_tout_est_eteint_et_rien_ne_part(self):
        self._brancher()
        reponse = self._demander()
        self.assertEqual((reponse.texte, reponse.par_ia, reponse.issue), ("Texte sans IA.", False, ia.ETEINTE))
        self.assertEqual(self.vus, [])
        appel = AppelIA.objects.get()
        self.assertEqual((appel.usage, appel.issue, appel.cout, appel.objet), ("point_du_lundi", ia.ETEINTE, 0, "Mandat 1"))

    def test_sans_fournisseur_le_logiciel_continue_sans_ia(self):
        self._allumer()
        reponse = self._demander()
        self.assertEqual((reponse.texte, reponse.par_ia, reponse.issue), ("Texte sans IA.", False, ia.SANS_FOURNISSEUR))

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
        # Le mois suivant, le compteur repart de zéro.
        AppelIA.objects.update(quand=ia._debut_du_mois() - ia.timezone.timedelta(days=1))
        self.assertEqual(ia.depense_du_mois(), 0)

    def test_les_coordonnees_sont_masquees_puis_remises(self):
        self._brancher(reponse="Écrivez à [COURRIEL 1] ou appelez [PERSONNE 1] au [TELEPHONE 1].")
        self._allumer()
        reponse = self._demander("Mme Durand (anne.durand@exemple.fr, 06 12 34 56 78, IBAN FR76 3000 6000 0112 3456 7890 189) "
                                 "a visité. Rappeler anne.durand@exemple.fr.", connus=["Mme Durand"])
        _, parti = self.vus[0]
        for secret in ("anne.durand@exemple.fr", "06 12 34 56 78", "FR76", "Durand"):
            self.assertNotIn(secret, parti)
        self.assertEqual(parti.count("[COURRIEL 1]"), 2)
        self.assertEqual(reponse.texte, "Écrivez à anne.durand@exemple.fr ou appelez Mme Durand au 06 12 34 56 78.")
        self.assertEqual(AppelIA.objects.get().masques, 4)

    def test_un_chiffre_que_le_dossier_ne_contient_pas_ecarte_la_reponse(self):
        self._brancher(reponse="Je conseille de baisser le prix à 890 000 €.")
        self._allumer()
        reponse = self._demander("Trois visites, prix affiché 920 000 €.")
        self.assertEqual((reponse.texte, reponse.par_ia, reponse.issue), ("Texte sans IA.", False, ia.REFUSEE))
        self.assertEqual(ia.chiffres_inventes("3 visites, 920 000 €", "Prix : 920000 €, 3 visites"), [])
        self.assertGreater(AppelIA.objects.get().cout, 0)  # la demande est partie : elle compte dans le mois

    def test_une_panne_ou_une_piece_rendent_le_repli(self):
        self._allumer()
        ia.brancher(lambda consigne, texte: 1 / 0)
        self.assertEqual(self._demander().issue, ia.PANNE)
        ia.brancher(lambda consigne, texte: ("", 1, 1))
        self.assertEqual(self._demander().issue, ia.PANNE)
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
        self.assertNotContains(page, "checked")
        self.client.post(self.ecran, {"allumee": "oui", "usage_annonce": "oui", "plafond": "45,50 €"})
        self.assertTrue(ia.allumee() and ia.usage_allume("annonce") and not ia.usage_allume("message"))
        self.assertEqual(ia.plafond(), Decimal("45.50"))
        self.assertIn("IA allumée", Journal.objects.get(action="pilotage de l'IA réglé").detail)
        self.client.post(self.ecran, {"plafond": "45,50"})  # tout décoché : tout s'éteint
        self.assertFalse(ia.allumee() or ia.usage_allume("annonce"))

    def test_un_plafond_faux_est_refuse_sans_rien_changer(self):
        self.client.force_login(self.titulaire)
        for faux in ("", "beaucoup", "-5", "501", "NaN", "1e3", "Infinity"):
            page = self.client.post(self.ecran, {"allumee": "oui", "plafond": faux})
            self.assertEqual(page.status_code, 200, faux)
            self.assertContains(page, "plafond")
            self.assertFalse(ia.allumee(), faux)
        Reglage.objects.create(cle="ia_plafond", valeur="n'importe quoi")
        self.assertEqual(ia.plafond(), ia.PLAFOND_DEPART)

    def test_un_compte_rendu_n_est_pas_dit_ecrit_par_l_ia_par_defaut(self):
        self.assertFalse(CompteRendu._meta.get_field("ecrit_par_ia").default)
