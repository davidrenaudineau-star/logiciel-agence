from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from agence.models import CompteRendu, Demande, Journal, Maison, Mandat, Personne, Tache, Utilisateur
from agence.parcours import recevoir_demande
from agence.templatetags.affichage import depuis, heure, jour_long
from agence.views import phrase_du_jour


class Base(TestCase):
    def setUp(self):
        self.titulaire = Utilisateur.objects.create_user("t", password="x", role=Utilisateur.Role.TITULAIRE)
        self.nego = Utilisateur.objects.create_user("n", password="x", role=Utilisateur.Role.NEGOCIATEUR)
        self.client_final = Utilisateur.objects.create_user("c", password="x", role=Utilisateur.Role.CLIENT)


class Acces(Base):
    def test_sans_connexion_on_est_renvoye_a_la_connexion(self):
        for nom in ("aujourd_hui", "demandes", "nouvelle_demande"):
            reponse = self.client.get(reverse(nom))
            self.assertRedirects(reponse, f"/connexion/?next={reverse(nom)}")

    def test_un_client_n_entre_pas_dans_l_espace_agence(self):
        self.client.force_login(self.client_final)
        for nom in ("aujourd_hui", "demandes", "nouvelle_demande"):
            self.assertEqual(self.client.get(reverse(nom)).status_code, 403)

    def test_la_page_de_connexion_s_affiche(self):
        self.assertContains(self.client.get("/connexion/"), "Se connecter")


class EcranAujourdHui(Base):
    def test_ecran_vide(self):
        self.client.force_login(self.titulaire)
        reponse = self.client.get(reverse("aujourd_hui"))
        self.assertContains(reponse, "Rien à faire pour l’instant.")
        self.assertNotContains(reponse, "En retard")

    def test_les_trois_parties_et_la_phrase(self):
        maison = Maison.objects.create(adresse="1 rue Essai", code_postal="13100", commune="Aix")
        CompteRendu.objects.create(mandat=Mandat.objects.create(maison=maison), semaine_du="2027-01-04", texte="Bonjour")
        recevoir_demande(nom="Durand", prenom="Anne", telephone="06 39 98 00 01", canal="site", objet="visite",
                         recue_le=timezone.now() - timedelta(days=3))
        Tache.objects.create(titre="Tâche du soir", pour_le=timezone.now() + timedelta(seconds=30))
        self.client.force_login(self.titulaire)
        reponse = self.client.get(reverse("aujourd_hui"))
        self.assertContains(reponse, "1 compte rendu à valider, 1 tâche en retard.")
        self.assertContains(reponse, "Rappeler Anne Durand")
        self.assertContains(reponse, "Compte rendu à relire")
        self.assertContains(reponse, "Tâche du soir")

    def test_cocher_un_rappel_repond_a_la_demande(self):
        demande = recevoir_demande(nom="Durand", telephone="06 39 98 00 01", canal="site", objet="visite")
        tache = demande.taches.get()
        self.client.force_login(self.titulaire)
        self.assertEqual(self.client.get(reverse("tache_faite", args=[tache.pk])).status_code, 405)
        reponse = self.client.post(reverse("tache_faite", args=[tache.pk]), follow=True)
        self.assertContains(reponse, "Annuler")
        tache.refresh_from_db()
        demande.refresh_from_db()
        self.assertIsNotNone(tache.faite_le)
        self.assertIsNotNone(demande.traitee_le)
        self.assertTrue(Journal.objects.filter(action="tâche faite", auteur=self.titulaire).exists())
        # un appui par erreur se rattrape : la demande redevient sans réponse
        self.client.post(reverse("tache_rouverte", args=[tache.pk]))
        tache.refresh_from_db()
        demande.refresh_from_db()
        self.assertIsNone(tache.faite_le)
        self.assertIsNone(demande.traitee_le)

    def test_pas_joint_garde_la_demande_ouverte_et_reprogramme_le_rappel(self):
        demande = recevoir_demande(nom="Durand", telephone="06 39 98 00 01", canal="site", objet="visite",
                                   recue_le=timezone.now() - timedelta(days=3))
        tache = demande.taches.get()
        self.client.force_login(self.titulaire)
        reponse = self.client.post(reverse("pas_joint", args=[tache.pk]), follow=True)
        self.assertContains(reponse, "pas répondu")
        tache.refresh_from_db()
        demande.refresh_from_db()
        self.assertEqual(tache.essais, 1)
        self.assertGreater(tache.pour_le, timezone.now())
        self.assertIsNone(tache.faite_le)
        self.assertIsNone(demande.traitee_le)
        self.assertTrue(Journal.objects.filter(action="appel sans réponse").exists())

    def test_la_note_de_la_demande_se_lit_avant_d_appeler(self):
        recevoir_demande(nom="Durand", telephone="06 39 98 00 01", canal="site", objet="visite",
                         texte="Joignable le matin", recue_le=timezone.now() - timedelta(days=3))
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Joignable le matin")

    def test_ce_qui_n_est_a_personne_est_vu_par_le_negociateur(self):
        recevoir_demande(nom="Durand", telephone="06 39 98 00 01", canal="site", objet="visite",
                         recue_le=timezone.now() - timedelta(days=3))
        recevoir_demande(nom="Autre", telephone="06 39 98 00 09", canal="site", objet="visite",
                         responsable=self.titulaire, recue_le=timezone.now() - timedelta(days=3))
        self.client.force_login(self.nego)
        reponse = self.client.get(reverse("aujourd_hui"))
        self.assertContains(reponse, "Rappeler Durand")
        self.assertNotContains(reponse, "Rappeler Autre")
        self.assertContains(reponse, 'aria-label="1 sans réponse"')
        self.assertContains(self.client.get(reverse("demandes")), "1 sans réponse.")

    def test_un_negociateur_ne_coche_pas_la_tache_d_un_autre(self):
        tache = Tache.objects.create(titre="À elle", pour_le=timezone.now(), responsable=self.titulaire)
        self.client.force_login(self.nego)
        self.assertEqual(self.client.post(reverse("tache_faite", args=[tache.pk])).status_code, 404)
        tache.refresh_from_db()
        self.assertIsNone(tache.faite_le)

    def test_phrase_quand_rien_n_est_urgent(self):
        liste = {"a_valider": [], "en_retard": [], "aujourd_hui": [], "visites": [1, 2, 3]}
        self.assertEqual(phrase_du_jour(liste), "Rien d’urgent. 3 choses prévues aujourd’hui.")


class CompteRenduAValider(Base):
    def test_lire_puis_valider(self):
        maison = Maison.objects.create(adresse="1 rue Essai", code_postal="13100", commune="Aix")
        cr = CompteRendu.objects.create(mandat=Mandat.objects.create(maison=maison), semaine_du="2027-01-04",
                                        texte="Trois visites cette semaine.", chiffres={"visites": 3})
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(reverse("compte_rendu", args=[cr.pk])), "Trois visites cette semaine.")
        self.assertRedirects(self.client.post(reverse("compte_rendu", args=[cr.pk]), {"texte": "Texte repris.", "corriger": "1"}),
                             reverse("aujourd_hui"))
        cr.refresh_from_db()
        self.assertEqual(cr.valide_par, self.titulaire)
        self.assertIsNotNone(cr.valide_le)
        self.assertEqual(cr.texte, "Texte repris.")
        self.assertTrue(Journal.objects.filter(action="compte rendu corrigé").exists())
        self.assertIsNone(cr.envoye_le)  # valider n'envoie rien
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Compte rendu à relire")


    def test_un_negociateur_ne_voit_ni_ne_valide_le_compte_rendu_d_un_autre(self):
        maison = Maison.objects.create(adresse="1 rue Essai", code_postal="13100", commune="Aix")
        mandat = Mandat.objects.create(maison=maison, responsable=self.titulaire)
        cr = CompteRendu.objects.create(mandat=mandat, semaine_du="2027-01-04", texte="Bonjour")
        self.client.force_login(self.nego)
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Compte rendu à relire")
        self.assertEqual(self.client.get(reverse("compte_rendu", args=[cr.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("compte_rendu", args=[cr.pk])).status_code, 404)
        cr.refresh_from_db()
        self.assertIsNone(cr.valide_par)


    def test_sans_demander_la_correction_le_texte_ne_change_pas(self):
        maison = Maison.objects.create(adresse="1 rue Essai", code_postal="13100", commune="Aix")
        cr = CompteRendu.objects.create(mandat=Mandat.objects.create(maison=maison), semaine_du="2027-01-04",
                                        texte="Texte de départ.")
        self.client.force_login(self.titulaire)
        self.client.post(reverse("compte_rendu", args=[cr.pk]), {"texte": "Autre chose."})
        cr.refresh_from_db()
        self.assertEqual(cr.texte, "Texte de départ.")
        self.assertIsNotNone(cr.valide_le)


class SaisieDemande(Base):
    def test_saisie_complete(self):
        self.client.force_login(self.titulaire)
        reponse = self.client.post(reverse("nouvelle_demande"), {
            "nom": "Marie Du Pont", "telephone": "06 39 98 00 02", "objet": "estimation", "canal": "téléphone",
            "adresse": "2 chemin Essai", "commune": "Éguilles", "texte": "Rappeler le soir",
        }, follow=True)
        self.assertContains(reponse, "Demande enregistrée.")
        personne = Personne.objects.get()
        self.assertEqual((personne.prenom, personne.nom), ("Marie", "Du Pont"))
        demande = Demande.objects.get()
        self.assertEqual(demande.responsable, self.titulaire)
        self.assertEqual(demande.maison.commune, "Éguilles")
        self.assertContains(self.client.get(reverse("demandes")), "Rappeler Marie Du Pont")

    def test_deux_appuis_ne_font_qu_une_demande(self):
        self.client.force_login(self.titulaire)
        saisie = {"nom": "Marie Du Pont", "telephone": "06 39 98 00 02", "objet": "estimation",
                  "canal": "téléphone", "adresse": "2 chemin Essai"}
        self.client.post(reverse("nouvelle_demande"), saisie)
        self.client.post(reverse("nouvelle_demande"), saisie)
        self.assertEqual(Demande.objects.count(), 1)
        self.assertEqual(Maison.objects.count(), 1)

    def test_numero_deja_connu_on_le_dit(self):
        Personne.objects.create(prenom="Anne", nom="Durand", telephone="06 39 98 00 02")
        self.client.force_login(self.titulaire)
        reponse = self.client.post(reverse("nouvelle_demande"), {
            "nom": "Paul Martin", "telephone": "0639980002", "objet": "question", "canal": "téléphone"}, follow=True)
        self.assertContains(reponse, "Ce numéro est déjà celui de Anne Durand")

    def test_un_seul_mot_devient_le_nom(self):
        self.client.force_login(self.titulaire)
        self.client.post(reverse("nouvelle_demande"),
                         {"nom": "Durand", "telephone": "0639980003", "objet": "question", "canal": "téléphone"})
        self.assertEqual(Personne.objects.get().nom, "Durand")

    def test_numero_incomplet_refuse(self):
        self.client.force_login(self.titulaire)
        reponse = self.client.post(reverse("nouvelle_demande"),
                                   {"nom": "Durand", "telephone": "06 39", "objet": "question", "canal": "téléphone"})
        self.assertContains(reponse, "Ce numéro semble incomplet.")
        self.assertFalse(Demande.objects.exists())


class ListeDesDemandes(Base):
    def test_sans_reponse_puis_repondues(self):
        demande = recevoir_demande(nom="Durand", prenom="Anne", telephone="06 39 98 00 01", canal="site", objet="visite")
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(reverse("demandes")), "1 sans réponse.")
        self.client.post(reverse("tache_faite", args=[demande.taches.get().pk]), {"retour": "demandes"})
        self.assertContains(self.client.get(reverse("demandes")), "Tout le monde a eu une réponse.")


class Affichage(TestCase):
    def test_heures_et_jours(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        paris = ZoneInfo("Europe/Paris")
        self.assertEqual(heure(datetime(2027, 1, 4, 11, 30, tzinfo=paris)), "11\u00a0h\u00a030")
        self.assertEqual(heure(datetime(2027, 1, 4, 9, 0, tzinfo=paris)), "9\u00a0h")
        self.assertEqual(jour_long(datetime(2027, 1, 1, 9, 0, tzinfo=paris)), "vendredi 1er janvier")
        maintenant = datetime(2027, 1, 6, 15, 0, tzinfo=paris)
        self.assertEqual(depuis(datetime(2027, 1, 6, 9, 40, tzinfo=paris), maintenant), "depuis 9\u00a0h\u00a040")
        self.assertEqual(depuis(datetime(2027, 1, 5, 9, 40, tzinfo=paris), maintenant), "depuis hier")
        self.assertEqual(depuis(datetime(2027, 1, 4, 9, 40, tzinfo=paris), maintenant), "depuis lundi")


class FauxDossiers(Base):
    def test_la_demonstration_remplit_l_ecran(self):
        call_command("demonstration", verbosity=0)
        self.client.force_login(Utilisateur.objects.get(username="demonstration"))
        reponse = self.client.get(reverse("aujourd_hui"))
        self.assertContains(reponse, "agence/demo/maison-1.jpg")
        self.assertContains(reponse, "2 comptes rendus à valider")

    @override_settings(EN_REEL=True)
    def test_la_demonstration_est_refusee_en_reel(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("demonstration")
