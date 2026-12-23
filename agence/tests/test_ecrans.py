from datetime import timedelta

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from agence import estimer
from agence.models import (Financement, Reglage, CompteRendu, Demande, Echange, Journal, Maison, Mandat, Personne, Tache, Utilisateur,
                           VenteReelle, Visite)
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
        self.assertContains(reponse, "1 à valider, 1 en retard.")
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
        cr = CompteRendu.objects.create(ecrit_par_ia=True, mandat=Mandat.objects.create(maison=maison), semaine_du="2027-01-04",
                                        texte="Trois visites cette semaine.", chiffres={"visites": 3})
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(reverse("compte_rendu", args=[cr.pk])), "Trois visites cette semaine.")
        adresse = reverse("compte_rendu", args=[cr.pk])
        # Trois visites annoncées, aucune enregistrée : l'alerte ne se passe pas sans dire qu'on a vérifié.
        reponse = self.client.post(adresse, {"texte": "Texte repris.", "corriger": "1"})
        self.assertContains(reponse, "Des points restent à vérifier")
        cr.refresh_from_db()
        self.assertIsNone(cr.valide_par)
        self.assertRedirects(self.client.post(adresse, {"texte": "Texte repris.", "corriger": "1", "verifie": "1"}),
                             adresse)  # validé : l'écran propose aussitôt l'envoi au vendeur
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
        cr = CompteRendu.objects.create(ecrit_par_ia=True, mandat=Mandat.objects.create(maison=maison), semaine_du="2027-01-04",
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


class SuiteDUnAppel(Base):
    def setUp(self):
        super().setUp()
        self.demande = recevoir_demande(nom="Durand", prenom="Anne", telephone="06 39 98 00 01", canal="site",
                                        objet="estimation", adresse="1 rue Essai", commune="Aix")
        self.tache = self.demande.taches.get()
        self.client.force_login(self.titulaire)

    def test_rendez_vous_fixe(self):
        reponse = self.client.post(reverse("appel_abouti", args=[self.tache.pk]), {
            "note": "Veut vendre avant l'été", "suite": "rendez_vous", "quand": "2027-01-12T10:00"}, follow=True)
        self.assertContains(reponse, "Rendez-vous noté")
        self.demande.refresh_from_db()
        self.assertIsNotNone(self.demande.traitee_le)
        echange = Echange.objects.get()
        self.assertEqual((echange.personne, echange.texte, echange.suite),
                         (self.demande.personne, "Veut vendre avant l'été", "Rendez-vous fixé"))
        rendez_vous = Tache.objects.get(genre="rendez_vous")
        self.assertEqual(rendez_vous.personne, self.demande.personne)
        self.assertEqual(self.demande.maison.mandats.get().etat, Mandat.Etat.RENDEZ_VOUS)

    def test_a_rappeler_plus_tard_cree_un_nouveau_rappel(self):
        self.client.post(reverse("appel_abouti", args=[self.tache.pk]),
                         {"note": "", "suite": "relance", "quand": "2027-01-12T10:00"})
        rappel = Tache.objects.get(faite_le__isnull=True)
        self.assertEqual((rappel.genre, rappel.personne), ("appel", self.demande.personne))

    def test_une_suite_datee_demande_une_date(self):
        reponse = self.client.post(reverse("appel_abouti", args=[self.tache.pk]), {"suite": "rendez_vous", "quand": ""})
        self.assertContains(reponse, "Indiquez le jour")
        self.assertFalse(Echange.objects.exists())

    def test_sans_suite(self):
        self.client.post(reverse("appel_abouti", args=[self.tache.pk]), {"note": "Simple curiosité", "suite": "sans_suite"})
        self.assertEqual(Tache.objects.filter(faite_le__isnull=True).count(), 0)
        self.assertEqual(Echange.objects.get().suite, "Sans suite")


class FichesEtRecherche(Base):
    def setUp(self):
        super().setUp()
        self.demande = recevoir_demande(nom="Durand", prenom="Anne", telephone="06 39 98 00 01", canal="site",
                                        objet="estimation", adresse="12 chemin des Oliviers", commune="Éguilles",
                                        responsable=self.titulaire, texte="Maison de famille")
        self.maison, self.personne = self.demande.maison, self.demande.personne
        self.client.force_login(self.titulaire)

    def test_fiche_personne_avec_historique(self):
        reponse = self.client.get(reverse("fiche_personne", args=[self.personne.pk]))
        self.assertContains(reponse, "Anne Durand")
        self.assertContains(reponse, "Demande : estimation")
        self.assertContains(reponse, "12 chemin des Oliviers")
        self.assertContains(reponse, "Maison de famille")

    def test_fiche_maison(self):
        reponse = self.client.get(reverse("fiche_maison", args=[self.maison.pk]))
        self.assertContains(reponse, "12 chemin des Oliviers")
        self.assertContains(reponse, "Anne Durand")
        self.assertContains(reponse, "Rappeler Anne Durand")

    def test_recherche_par_nom_numero_adresse(self):
        for texte in ("durand", "anne dur", "39 98 00 01", "0639980001", "oliviers", "éguilles", "eguilles"):
            reponse = self.client.get(reverse("dossiers"), {"q": texte})
            trouve = b"Anne Durand" in reponse.content or b"12 chemin des Oliviers" in reponse.content
            self.assertTrue(trouve, texte)
        self.assertContains(self.client.get(reverse("dossiers"), {"q": "zzz"}), "Rien ne correspond")

    def test_un_negociateur_n_ouvre_pas_les_fiches_d_un_autre(self):
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(reverse("fiche_maison", args=[self.maison.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("fiche_personne", args=[self.personne.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("dossiers"), {"q": "durand"}), "Anne Durand")
        self.assertNotContains(self.client.get(reverse("dossiers")), "12 chemin des Oliviers")

    def test_un_client_n_ouvre_aucune_fiche(self):
        self.client.force_login(self.client_final)
        for nom, pk in (("fiche_maison", self.maison.pk), ("fiche_personne", self.personne.pk)):
            self.assertEqual(self.client.get(reverse(nom, args=[pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("dossiers")).status_code, 403)

    def test_tache_a_la_main_sur_une_maison(self):
        reponse = self.client.post(reverse("nouvelle_tache") + f"?maison={self.maison.pk}",
                                   {"titre": "Commander les diagnostics", "quand": "2027-01-12T09:00"}, follow=True)
        self.assertContains(reponse, "Commander les diagnostics")
        tache = Tache.objects.get(titre="Commander les diagnostics")
        self.assertEqual((tache.maison, tache.responsable), (self.maison, self.titulaire))

    def test_demande_de_visite_exige_la_maison(self):
        saisie = {"nom": "Paul Martin", "telephone": "06 39 98 00 07", "objet": "visite", "canal": "téléphone"}
        self.assertContains(self.client.post(reverse("nouvelle_demande"), saisie), "indiquez la maison")
        self.client.post(reverse("nouvelle_demande"), dict(saisie, maison=self.maison.pk))
        self.assertEqual(Demande.objects.get(objet="visite").maison, self.maison)
        self.assertEqual(Maison.objects.count(), 1)

    def test_dossiers_par_vendeurs_et_acheteurs_avec_statut_parlant(self):
        self.assertContains(self.client.get(reverse("dossiers")), "À rappeler")
        self.assertContains(self.client.get(reverse("dossiers"), {"vue": "vendeurs"}), "Anne Durand")
        self.assertNotContains(self.client.get(reverse("dossiers"), {"vue": "acheteurs"}), "Anne Durand")
        recevoir_demande(nom="Martin", prenom="Paul", telephone="06 39 98 00 07", canal="téléphone", objet="visite",
                         maison=self.maison, responsable=self.titulaire)
        acheteurs = self.client.get(reverse("dossiers"), {"vue": "acheteurs"})
        self.assertContains(acheteurs, "Paul Martin")
        self.assertContains(acheteurs, "Souhaite visiter · 12 chemin des Oliviers")
        self.assertContains(self.client.get(reverse("fiche_personne", args=[self.personne.pk])), "Vendeur")
        Mandat.objects.filter(maison=self.maison).update(etat=Mandat.Etat.SIGNE)
        self.assertContains(self.client.get(reverse("dossiers")), "Mandat exclusif signé · à rappeler")
        self.assertNotContains(acheteurs, "Anne Durand")

    def test_modifier_une_personne_et_la_retrouver(self):
        adresse = reverse("modifier_personne", args=[self.personne.pk])
        self.assertContains(self.client.get(adresse), "Durand")
        reponse = self.client.post(adresse, {"prenom": "Anne", "nom": "Durand-Élie", "telephone": "06 39 98 00 02",
                                             "courriel": "anne@exemple.fr"}, follow=True)
        self.assertContains(reponse, "Anne Durand-Élie")
        self.assertContains(self.client.get(reverse("dossiers"), {"q": "elie"}), "Durand-Élie")
        self.assertContains(self.client.post(adresse, {"prenom": "Anne", "nom": ""}), "obligatoire")

    def test_note_libre_dans_l_historique(self):
        adresse = reverse("noter", args=[self.personne.pk])
        self.assertContains(self.client.post(adresse, {"note": " "}), "au moins une phrase")
        reponse = self.client.post(adresse, {"note": "Vend pour se rapprocher de ses enfants"}, follow=True)
        self.assertContains(reponse, "Vend pour se rapprocher de ses enfants")
        self.assertEqual(Echange.objects.get(canal="note").auteur, self.titulaire)

    def test_un_negociateur_ne_modifie_ni_ne_note_la_fiche_d_un_autre(self):
        self.client.force_login(self.nego)
        for nom in ("modifier_personne", "noter"):
            self.assertEqual(self.client.post(reverse(nom, args=[self.personne.pk]), {"note": "x", "nom": "x"}).status_code, 404)
        self.assertEqual(Echange.objects.count(), 0)

    def test_pas_joint_et_tache_faite_se_lisent_dans_l_historique(self):
        rappel = Tache.objects.get(demande=self.demande)
        self.client.post(reverse("pas_joint", args=[rappel.pk]))
        self.assertContains(self.client.get(reverse("fiche_personne", args=[self.personne.pk])), "Appel sans réponse")
        autre = Tache.objects.create(titre="Envoyer le plan cadastral", pour_le=timezone.now(), maison=self.maison,
                                     responsable=self.titulaire)
        self.client.post(reverse("tache_faite", args=[autre.pk]))
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "Envoyer le plan cadastral")

    def test_tache_a_la_main_avec_dossier_choisi(self):
        self.client.post(reverse("nouvelle_tache"), {"titre": "Relancer le notaire", "quand": "2027-01-12T09:00",
                                                     "dossier": self.maison.pk})
        self.assertEqual(Tache.objects.get(titre="Relancer le notaire").maison, self.maison)


class RetourDeVisite(Base):
    def test_saisir_le_retour_puis_le_retrouver_dans_les_sources(self):
        maison = Maison.objects.create(adresse="1 rue Essai", code_postal="13100", commune="Aix")
        mandat = Mandat.objects.create(maison=maison, prix=850000)
        visiteur = Personne.objects.create(nom="Vidal", prenom="Lucie")
        hier = timezone.now() - timedelta(days=1)
        visite = Visite.objects.create(maison=maison, creneau=hier)
        visite.visiteurs.add(visiteur)
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(reverse("aujourd_hui")), "1 retour de visite.")
        self.assertContains(self.client.post(reverse("retour_de_visite", args=[visite.pk]), {"retour": " "}),
                            "au moins une phrase")
        self.client.post(reverse("retour_de_visite", args=[visite.pk]),
                         {"retour": "Ont aimé le jardin", "interet": "fort", "suite": "sans_suite", "freins": ["prix"]})
        visite.refresh_from_db()
        self.assertEqual((visite.retour, visite.interet), ("Ont aimé le jardin", "fort"))
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "à saisir")
        cr = CompteRendu.objects.create(mandat=mandat, semaine_du=timezone.localdate(hier), texte="Bonjour")
        reponse = self.client.get(reverse("compte_rendu", args=[cr.pk]))
        self.assertContains(reponse, "Ont aimé le jardin")
        self.assertContains(reponse, "850\u202f000")
        self.assertContains(self.client.get(reverse("fiche_maison", args=[maison.pk])), "Intérêt fort")

    def test_note_interne_cachee_au_vendeur_et_suite_qui_cree_le_rappel(self):
        maison = Maison.objects.create(adresse="1 rue Essai", code_postal="13100", commune="Aix")
        mandat = Mandat.objects.create(maison=maison, prix=850000)
        visiteur = Personne.objects.create(nom="Vidal", prenom="Lucie")
        hier = timezone.now() - timedelta(days=1)
        visite = Visite.objects.create(maison=maison, creneau=hier)
        visite.visiteurs.add(visiteur)
        self.client.force_login(self.titulaire)
        self.client.post(reverse("retour_de_visite", args=[visite.pk]), {
            "retour": "Ont aimé le jardin", "interet": "fort", "note_interne": "Budget serré, prêt non vu",
            "suite": "seconde_visite", "quand": "2027-01-12T09:00"})
        self.assertContains(self.client.post(reverse("retour_de_visite", args=[visite.pk]), {
            "retour": "Ont aimé", "suite": "relance", "quand": ""}), "date du rappel")
        rappel = Tache.objects.get(personne=visiteur)
        self.assertEqual((rappel.genre, rappel.maison), ("appel", maison))
        self.assertIn("seconde visite", rappel.titre)
        self.assertContains(self.client.get(reverse("fiche_maison", args=[maison.pk])), "Budget serré")
        cr = CompteRendu.objects.create(ecrit_par_ia=True, mandat=mandat, semaine_du=timezone.localdate(hier), texte="Bonjour",
                                        chiffres={"visites": 3})
        reponse = self.client.get(reverse("compte_rendu", args=[cr.pk]))
        self.assertNotContains(reponse, "Budget serré")
        self.assertContains(reponse, "Le compte rendu annonce 3 visites, 1 est enregistrée")
        self.assertContains(reponse, "(intérêt fort)")
        cr.chiffres = {"visites": 1}
        cr.save()
        self.assertNotContains(self.client.get(reverse("compte_rendu", args=[cr.pk])), "À vérifier avant de valider")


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
        self.assertContains(reponse, "2 à valider")

    @override_settings(EN_REEL=True)
    def test_la_demonstration_est_refusee_en_reel(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("demonstration")


class EstimationDUneMaison(Base):
    def setUp(self):
        super().setUp()
        self.demande = recevoir_demande(nom="Durand", prenom="Anne", telephone="06 39 98 00 01", canal="site",
                                        objet="estimation", adresse="12 chemin des Oliviers", commune="Éguilles",
                                        responsable=self.titulaire)
        self.maison = self.demande.maison
        self.adresse = reverse("estimation", args=[self.maison.pk])
        jour = timezone.localdate() - timedelta(days=200)
        for rang, (surface, prix) in enumerate([(140, 700000), (150, 780000), (160, 800000), (155, 790000),
                                                (145, 760000), (150, 150000), (300, 1500000)]):
            VenteReelle.objects.create(reference=f"t{rang}", date=jour, prix=prix, surface_m2=surface, terrain_m2=1000,
                                       voie="CHEMIN DE L ESSAI", commune="EGUILLES", code_postal="13510")
        VenteReelle.objects.create(reference="ailleurs", date=jour, prix=900000, surface_m2=150, commune="Venelles")
        self.client.force_login(self.titulaire)

    def test_sans_surface_on_la_demande_puis_les_ventes_arrivent(self):
        self.assertContains(self.client.get(self.adresse), "Indiquez la surface habitable")
        self.client.post(self.adresse, {"action": "maison", "surface": "150", "terrain": "1 200"})
        self.maison.refresh_from_db()
        self.assertEqual((self.maison.surface_m2, self.maison.terrain_m2), (150, 1200))
        reponse = self.client.get(self.adresse)
        self.assertContains(reponse, "Maisons de 105 à 195 m² vendues à Éguilles.")
        self.assertContains(reponse, "5 ventes retenues")
        self.assertContains(reponse, "Chemin de l’Essai")
        self.assertContains(reponse, "Prix très éloigné du marché")
        self.assertNotContains(reponse, "1\u202f500\u202f000")

    def test_reperes_et_vente_ecartee(self):
        self.maison.surface_m2 = 150
        self.maison.save()
        trouvees = estimer.comparables(self.maison)
        self.assertEqual([r["nom"] for r in trouvees["reperes"]], ["Quart bas", "Médiane", "Quart haut"])
        self.assertEqual(trouvees["reperes"][1]["m2"], 5097)
        self.assertEqual(trouvees["reperes"][1]["prix"], 765000)
        chere = VenteReelle.objects.get(reference="t1")
        self.client.post(self.adresse, {"action": "ecarter", "vente": chere.pk})
        fiche = self.maison.estimations.get()
        self.assertEqual(estimer.comparables(self.maison, fiche)["retenues"], 4)
        self.assertContains(self.client.get(self.adresse), "Écartée par vous")
        self.client.post(self.adresse, {"action": "reprendre", "vente": chere.pk})
        self.assertEqual(estimer.comparables(self.maison, fiche)["retenues"], 5)

    def test_remise_refusee_sans_prix_ou_hors_fourchette(self):
        self.assertContains(self.client.post(self.adresse, {"action": "remettre"}), "Indiquez le prix conseillé")
        saisie = {"action": "remettre", "basse": "750 000", "haute": "800 000", "prix": "820 000 €"}
        self.assertContains(self.client.post(self.adresse, saisie), "dans la fourchette")
        self.assertIsNone(self.maison.estimations.get().remise_le)

    def test_enregistrer_puis_remettre(self):
        saisie = {"action": "enregistrer", "points_forts": "Vue dégagée", "points_faibles": "Toiture",
                  "basse": "750 000", "haute": "800 000", "prix": "780 000",
                  "justification": "Vue rare dans le quartier."}
        self.client.post(self.adresse, saisie)
        fiche = self.maison.estimations.get()
        self.assertEqual((fiche.prix_conseille, fiche.points_forts, fiche.remise_le), (780000, "Vue dégagée", None))
        self.assertEqual(self.maison.mandats.get().etat, Mandat.Etat.DEMANDE)
        reponse = self.client.post(self.adresse, dict(saisie, action="remettre"))
        self.assertContains(reponse, "Remettre cette estimation ?")
        self.assertContains(reponse, "741\u202f000")  # net vendeur, honoraires de 5 % déduits
        self.assertIsNone(self.maison.estimations.get().remise_le)
        self.maison.surface_m2 = 150
        self.maison.save()
        reponse = self.client.post(self.adresse, {"action": "confirmer"}, follow=True)
        self.assertContains(reponse, "Estimation remise")
        self.assertContains(reponse, "780\u202f000 € honoraires inclus")
        mandat = self.maison.mandats.get()
        self.assertEqual((mandat.etat, mandat.prix), (Mandat.Etat.ESTIMEE, 780000))
        self.assertTrue(Tache.objects.filter(titre__contains="après l’estimation", genre="appel").exists())
        self.client.post(self.adresse, dict(saisie, action="enregistrer", prix="1"))
        self.assertEqual(self.maison.estimations.get().prix_conseille, 780000)
        self.assertContains(self.client.get(self.adresse), "Remise le")
        # Les preuves sont figées : une vente importée ensuite ne change pas ce qui a été remis.
        fiche = self.maison.estimations.get()
        self.assertEqual((fiche.preuves["retenues"], len(fiche.preuves["ventes"])), (5, 5))
        self.assertEqual((fiche.preuves["net"], fiche.preuves["vendeur"], fiche.preuves["taux"]),
                         (741000, "Anne Durand", "5.00"))
        self.assertEqual(len(fiche.preuves["hors_calcul"]), 1)
        self.assertContains(self.client.get(self.adresse), "laissée hors calcul")
        VenteReelle.objects.create(reference="apres", date=timezone.localdate(), prix=990000, surface_m2=150,
                                   commune="Éguilles")
        self.assertNotContains(self.client.get(self.adresse), "990\u202f000")
        # Réestimer : une nouvelle version, l'ancienne reste datée.
        self.client.post(self.adresse, {"action": "nouvelle"})
        self.assertEqual(self.maison.estimations.count(), 2)
        self.client.post(self.adresse, {"action": "nouvelle"})  # second appui : rien ne s'efface
        self.assertEqual(self.maison.estimations.count(), 2)
        self.assertEqual(self.maison.estimations.order_by("-pk").first().prix_conseille, 780000)
        reponse = self.client.get(self.adresse)
        self.assertContains(reponse, "Estimations précédentes")
        self.assertContains(reponse, "990\u202f000")

    def test_montant_mal_ecrit_refuse_et_saisie_gardee(self):
        for texte in ("1,29 M", "895 000,50", "129"):
            reponse = self.client.post(self.adresse, {"action": "enregistrer", "prix": texte, "points_forts": "Vue"})
            self.assertContains(reponse, "Le prix conseillé")
            self.assertContains(reponse, texte)
        self.assertIsNone(self.maison.estimations.get().prix_conseille)

    def test_net_vendeur_a_l_euro_et_surface_a_virgule(self):
        self.assertEqual(estimer.net_vendeur(1230000, "5.00"), 1168500)
        self.client.post(self.adresse, {"action": "maison", "surface": "210,5", "terrain": "1 200 m²"})
        self.maison.refresh_from_db()
        self.assertEqual((self.maison.surface_m2, self.maison.terrain_m2), (210, 1200))

    def test_pas_de_remise_sans_vendeur(self):
        seule = Maison.objects.create(adresse="1 rue Vide", code_postal="13100", commune="Aix", responsable=self.titulaire)
        reponse = self.client.post(reverse("estimation", args=[seule.pk]), {"action": "remettre", "prix": "800 000"})
        self.assertContains(reponse, "Rattachez d’abord le vendeur")

    def test_les_ventes_de_plus_de_trois_ans_ne_comptent_pas(self):
        self.maison.surface_m2 = 150
        self.maison.save()
        VenteReelle.objects.create(reference="vieille", date=timezone.localdate() - timedelta(days=1200), prix=600000,
                                   surface_m2=150, commune="Éguilles")
        self.assertEqual(estimer.comparables(self.maison)["retenues"], 5)

    def test_un_rendez_vous_d_estimation_inscrit_la_preparation(self):
        rappel = Tache.objects.get(demande=self.demande)
        self.client.post(reverse("appel_abouti", args=[rappel.pk]),
                         {"note": "D’accord", "suite": "rendez_vous", "quand": "2027-01-12T10:00"})
        tache = Tache.objects.get(genre="estimation")
        self.assertEqual((tache.maison, tache.titre), (self.maison, "Préparer l’estimation"))
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), self.adresse)

    def test_un_negociateur_n_estime_pas_la_maison_d_un_autre(self):
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(self.adresse).status_code, 404)
        self.assertEqual(self.client.post(self.adresse, {"action": "remettre", "prix": "1"}).status_code, 404)


class ImportDesVentesPubliques(TestCase):
    ENTETE = ("id_mutation,date_mutation,nature_mutation,valeur_fonciere,adresse_nom_voie,code_postal,nom_commune,"
              "id_parcelle,numero_disposition,type_local,surface_reelle_bati,nombre_pieces_principales,"
              "nature_culture,surface_terrain,longitude,latitude\n")

    def test_une_maison_seule_par_vente_et_pas_de_doublon(self):
        import tempfile
        lignes = [
            "m1,2025-03-10,Vente,800000,CHEMIN A,13510,Éguilles,p1,1,Maison,150,5,S,1200,5.35,43.56",
            "m1,2025-03-10,Vente,800000,CHEMIN A,13510,Éguilles,p1,1,Dépendance,,0,S,1200,5.35,43.56",
            "m2,2025-04-10,Vente,300000,RUE B,13510,Éguilles,p2,1,Appartement,60,3,,,,",
            "m3,2025-05-10,Vente,900000,RUE C,13510,Éguilles,p3,1,Maison,120,4,S,500,,",
            "m3,2025-05-10,Vente,900000,RUE C,13510,Éguilles,p4,1,Maison,90,4,S,400,,",
            "m4,2025-06-10,Echange,500000,RUE D,13510,Éguilles,p5,1,Maison,100,4,S,400,,",
            "m5,2025-06-11,Vente,700000,RUE E,13770,Venelles,p6,1,Maison,110,4,S,600,,",
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".csv", encoding="utf-8", delete=False) as fichier:
            fichier.write(self.ENTETE + "\n".join(lignes) + "\n")
        self.assertEqual(estimer.importer_ventes([fichier.name], ["eguilles"]), 1)
        self.assertEqual(estimer.importer_ventes([fichier.name]), 2)
        self.assertEqual(VenteReelle.objects.count(), 2)
        vente = VenteReelle.objects.get(reference="m1")
        self.assertEqual((vente.prix, vente.surface_m2, vente.terrain_m2, vente.prix_m2), (800000, 150, 1200, 5333))


class CeQueLExpertAttendait(Base):
    def setUp(self):
        super().setUp()
        self.demande = recevoir_demande(nom="Durand", prenom="Anne", telephone="06 39 98 00 01", canal="site",
                                        objet="estimation", adresse="12 chemin des Oliviers", commune="Éguilles",
                                        responsable=self.titulaire)
        self.maison, self.personne = self.demande.maison, self.demande.personne
        self.client.force_login(self.titulaire)

    def test_fiche_personne_complete_et_projet_d_achat(self):
        adresse = reverse("modifier_personne", args=[self.personne.pk])
        self.client.post(adresse, {"prenom": "Anne", "nom": "Durand", "telephone": "06 39 98 00 01",
                                   "telephone_2": "04 42 00 00 00", "conjoint": "Marc Durand",
                                   "adresse": "3 rue Mignet, Aix", "budget": "900 000", "financement": "pret",
                                   "communes": "Éguilles, Ventabren"})
        reponse = self.client.get(reverse("fiche_personne", args=[self.personne.pk]))
        for texte in ("04 42 00 00 00", "Marc Durand", "3 rue Mignet", "900\u202f000", "Prêt",
                      "Justificatif pas encore vu"):
            self.assertContains(reponse, texte)
        self.assertContains(self.client.get(reverse("dossiers"), {"q": "marc"}), "Anne Durand")
        self.assertContains(self.client.post(adresse, {"nom": "Durand", "budget": "900k"}), "Le budget")

    def test_courriel_a_la_saisie_d_une_demande(self):
        self.client.post(reverse("nouvelle_demande"), {
            "nom": "Paul Martin", "telephone": "06 39 98 00 07", "courriel": "paul@exemple.fr", "objet": "question",
            "canal": "téléphone"})
        self.assertEqual(Personne.objects.get(nom="Martin").courriel, "paul@exemple.fr")

    def test_confirmer_deplacer_annuler_une_visite(self):
        # Encore aujourd'hui, même quand les tests tournent tard le soir.
        fin_de_journee = timezone.localtime().replace(hour=23, minute=59, second=59, microsecond=0)
        tout_a_l_heure = min(timezone.now() + timedelta(hours=1), fin_de_journee)
        visite = Visite.objects.create(maison=self.maison, creneau=tout_a_l_heure, responsable=self.titulaire)
        visite.visiteurs.add(Personne.objects.create(nom="Vidal", prenom="Lucie"))
        adresse, fiche = reverse("modifier_visite", args=[visite.pk]), reverse("visite", args=[visite.pk])
        self.assertContains(self.client.get(reverse("aujourd_hui")), fiche)
        from unittest import mock
        visitable = mock.patch("agence.visites.annonce_visitable", return_value=(None, ""))
        visitable.start()
        self.addCleanup(visitable.stop)
        self.client.post(fiche, {"action": "accord"})
        self.client.post(fiche, {"action": "confirmer"})
        visite.refresh_from_db()
        self.assertIsNotNone(visite.confirmee_le)
        self.assertContains(self.client.post(adresse, {"action": "deplacer", "qui": "agence", "quand": ""}), "Indiquez le jour")
        self.client.post(adresse, {"action": "deplacer", "qui": "agence", "quand": "2027-03-02T15:00"})
        visite.refresh_from_db()
        self.assertEqual((timezone.localtime(visite.creneau).day, visite.confirmee_le), (2, None))
        self.client.post(adresse, {"action": "annuler", "motif": "A trouvé ailleurs", "par": "visiteur"})
        visite.refresh_from_db()
        self.assertEqual((visite.annulee_le is None, visite.annulee_par), (False, "visiteur"))
        self.assertRedirects(self.client.get(adresse), fiche)  # un second appui retombe sur la visite, pas sur une erreur
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "Visite annulée")
        self.client.force_login(self.nego)
        self.assertEqual(self.client.post(fiche, {"action": "confirmer"}).status_code, 404)

    def test_une_visite_annulee_ne_demande_pas_de_retour(self):
        hier = timezone.now() - timedelta(days=1)
        Visite.objects.create(maison=self.maison, creneau=hier, responsable=self.titulaire, annulee_le=hier)
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Retours de visite à saisir")

    def test_le_ton_du_compte_rendu_est_controle(self):
        mandat = self.maison.mandats.get()
        hier = timezone.now() - timedelta(days=1)
        visite = Visite.objects.create(maison=self.maison, creneau=hier, retour="Bien", interet="moyen")
        cr = CompteRendu.objects.create(ecrit_par_ia=True, mandat=mandat, semaine_du=timezone.localdate(hier),
                                        texte="Un vrai coup de cœur cette semaine.", chiffres={"visites": 1, "vues": 40})
        reponse = self.client.get(reverse("compte_rendu", args=[cr.pk]))
        self.assertContains(reponse, "aucune visite de la semaine n’est notée en intérêt fort")
        self.assertContains(reponse, "pas encore relevées par le logiciel")
        visite.interet = "fort"
        visite.save()
        self.assertNotContains(self.client.get(reverse("compte_rendu", args=[cr.pk])), "intérêt fort.")
        # Même contrôle pour un financement annoncé comme vérifié.
        acheteur = Personne.objects.create(nom="Jourdan")
        visite.visiteurs.add(acheteur)
        financement = Financement.objects.create(personne=acheteur, type="pret")
        cr.texte = "Une visite. Leur financement est vérifié."
        cr.save()
        self.assertContains(self.client.get(reverse("compte_rendu", args=[cr.pk])), "aucun visiteur de la semaine")
        financement.verifie_le = timezone.now()
        financement.save()
        self.assertNotContains(self.client.get(reverse("compte_rendu", args=[cr.pk])), "aucun visiteur de la semaine")

    def test_references_de_l_agence_et_biens_en_vente(self):
        self.maison.surface_m2 = 150
        self.maison.save()
        jour = timezone.localdate() - timedelta(days=100)
        for rang, prix in enumerate((700000, 750000, 800000)):
            VenteReelle.objects.create(reference=f"r{rang}", date=jour, prix=prix, surface_m2=150, commune="Éguilles")
        adresse = reverse("reference", args=[self.maison.pk])
        self.assertContains(self.client.post(adresse, {"genre": "agence", "voie": "", "prix": "1"}), "Le prix")
        self.assertContains(self.client.post(adresse, {"genre": "agence", "voie": "", "prix": "800 000"}), "au moins la rue")
        self.client.post(adresse, {"genre": "agence", "voie": "Chemin du Test", "surface": "150", "prix": "850 000",
                                   "note": "Avec piscine"})
        self.client.post(adresse, {"genre": "en_vente", "voie": "Rue en Vente", "surface": "150", "prix": "2 000 000"})
        trouvees = estimer.comparables(self.maison)
        self.assertEqual((trouvees["retenues"], len(trouvees["en_vente"])), (4, 1))
        reponse = self.client.get(reverse("estimation", args=[self.maison.pk]))
        for texte in ("Votre référence", "Avec piscine", "À vendre ou sous compromis", "Rue en Vente"):
            self.assertContains(reponse, texte)

    def test_dossier_pour_le_vendeur_et_date_de_remise(self):
        self.maison.surface_m2 = 150
        self.maison.save()
        adresse = reverse("estimation", args=[self.maison.pk])
        dossier = reverse("dossier_estimation", args=[self.maison.pk])
        self.client.post(adresse, {"action": "enregistrer", "prix": "780 000", "points_forts": "Vue dégagée",
                                   "espere": "900 000"})
        reponse = self.client.get(dossier)
        self.assertContains(reponse, "Brouillon")
        self.assertContains(reponse, "780\u202f000&nbsp;€")
        self.assertNotContains(reponse, "900\u202f000")  # le prix espéré par le vendeur ne se réimprime pas
        hier = timezone.localdate() - timedelta(days=1)
        self.client.post(adresse, {"action": "confirmer", "jour": hier.isoformat()})
        self.assertEqual(self.maison.estimations.get().remise_le, hier)
        reponse = self.client.get(dossier)
        self.assertNotContains(reponse, "Brouillon")
        for texte in ("Anne Durand</span>", "Il vous reste 741\u202f000&nbsp;€", "Vue dégagée", "pas une expertise"):
            self.assertContains(reponse, texte)
        # Sans le nom de l'agence et la carte professionnelle, pas de PDF à laisser.
        self.assertNotContains(reponse, "js-imprimer")
        Reglage.objects.create(cle="agence_nom", valeur="Agence d’essai")
        Reglage.objects.create(cle="agence_siege", valeur="1 cours d’essai, Aix-en-Provence")
        Reglage.objects.create(cle="agence_carte", valeur="Carte professionnelle CPI 0000 (essai)")
        reponse = self.client.get(dossier)
        for texte in ("js-imprimer", "Agence d’essai", "CPI 0000"):
            self.assertContains(reponse, texte)
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(dossier).status_code, 404)

    def test_un_prix_hors_des_reperes_s_explique(self):
        self.maison.surface_m2 = 150
        self.maison.save()
        jour = timezone.localdate() - timedelta(days=100)
        for rang, prix in enumerate((700000, 750000, 800000, 850000)):
            VenteReelle.objects.create(reference=f"r{rang}", date=jour, prix=prix, surface_m2=150, commune="Éguilles",
                                       cle_commune="eguilles")
        estimer.ajouter_reference(self.maison, self.titulaire, "compromis", "Rue du Compromis", 150, 3000000)
        trouvees = estimer.comparables(self.maison)
        self.assertEqual((trouvees["retenues"], len(trouvees["en_vente"])), (4, 1))  # un compromis n'est pas une vente
        adresse = reverse("estimation", args=[self.maison.pk])
        reponse = self.client.post(adresse, {"action": "remettre", "prix": "900 000"})
        self.assertContains(reponse, "dites pourquoi")
        reponse = self.client.post(adresse, {"action": "remettre", "prix": "900 000",
                                             "justification": "Seule maison avec vue sur Sainte-Victoire."})
        self.assertContains(reponse, "Remettre cette estimation ?")
        self.client.post(adresse, {"action": "confirmer"})
        reponse = self.client.get(reverse("dossier_estimation", args=[self.maison.pk]))
        self.assertContains(reponse, "Seule maison avec vue sur Sainte-Victoire.")
        self.assertContains(reponse, "Sous compromis")

    def test_un_compte_rendu_sans_retour_de_visite_alerte(self):
        mandat = self.maison.mandats.get()
        hier = timezone.now() - timedelta(days=1)
        visite = Visite.objects.create(maison=self.maison, creneau=hier, responsable=self.titulaire)
        cr = CompteRendu.objects.create(ecrit_par_ia=True, mandat=mandat, semaine_du=timezone.localdate(hier),
                                        texte="Ils ont apprécié la vue.", chiffres={"visites": 1, "vues": 40})
        adresse = reverse("compte_rendu", args=[cr.pk])
        reponse = self.client.get(adresse)
        self.assertContains(reponse, "Aucun retour de visite n’est saisi pour cette semaine-là")
        self.assertContains(reponse, "mettez vos chiffres")  # des vues affichées sans origine : alerte aussi
        visite.visiteurs.add(self.personne)
        self.assertContains(self.client.get(reverse("fiche_personne", args=[self.personne.pk])),
                            "Retour de visite à saisir")
        self.client.post(reverse("retour_de_visite", args=[visite.pk]),
                         {"retour": "Aiment la vue.", "interet": "moyen", "avis_prix": "cher", "suite": "sans_suite",
                          "freins": ["prix"]})
        reponse = self.client.get(adresse)
        self.assertNotContains(reponse, "Aucun retour de visite n’est saisi pour cette semaine-là")
        self.assertContains(reponse, "prix jugé trop élevé")
        self.assertContains(reponse, "le texte ne le dit pas au vendeur")
        self.client.post(adresse, {"corriger": "1", "texte": "Une visite. Ils trouvent le prix élevé.", "demandes": "3",
                                   "vues": "55"})
        cr.refresh_from_db()
        self.assertEqual((cr.chiffres["demandes"], cr.chiffres["vues"], cr.chiffres["visites"]), (3, 55, 1))
        self.assertTrue(cr.chiffres["saisis"] and cr.valide_par)  # plus d'alerte : validé du premier coup

    def test_le_justificatif_de_financement_se_note(self):
        adresse = reverse("modifier_personne", args=[self.personne.pk])
        fiche = {"prenom": "Anne", "nom": "Durand", "financement": "pret", "apport": "300 000",
                 "situation": "Locataire à Aix"}
        self.client.post(adresse, fiche)
        financement = self.personne.financements.get()
        self.assertEqual((financement.apport, financement.verifie_le), (300000, None))
        self.client.post(adresse, dict(fiche, justificatif="Accord de principe de la banque"))
        financement.refresh_from_db()
        self.assertEqual((financement.verifie_par, financement.piece_type),
                         (self.titulaire, "Accord de principe de la banque"))
        reponse = self.client.get(reverse("fiche_personne", args=[self.personne.pk]))
        for texte in ("Justificatif vu : Accord de principe", "apport de 300\u202f000", "Locataire à Aix"):
            self.assertContains(reponse, texte)
        self.assertContains(self.client.post(adresse, {"nom": "Durand", "justificatif": "Relevé"}),
                            "Indiquez d’abord le financement")

    def test_un_mandat_qui_arrive_a_terme_remonte_le_matin(self):
        Mandat.objects.filter(maison=self.maison).update(
            etat=Mandat.Etat.SIGNE, signe_le=timezone.now() - timedelta(days=75))
        reponse = self.client.get(reverse("aujourd_hui"))
        self.assertContains(reponse, "Mandats qui arrivent à terme")
        self.assertContains(reponse, "Faire%20le%20point")
        Tache.objects.create(titre="Faire le point avec le vendeur avant la fin du mandat", maison=self.maison,
                             pour_le=timezone.now() + timedelta(days=1), responsable=self.titulaire)
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Mandats qui arrivent à terme")
        Tache.objects.all().delete()
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "Mandat exclusif signé")
        Mandat.objects.filter(maison=self.maison).update(signe_le=timezone.now() - timedelta(days=10))
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Mandats qui arrivent à terme")

    def test_echeance_du_mandat_sur_la_fiche(self):
        Mandat.objects.filter(maison=self.maison).update(
            etat=Mandat.Etat.SIGNE, signe_le=timezone.now().replace(year=2026, month=11, day=30, hour=12))  # midi : même jour à Paris
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "Jusqu’au 28&nbsp;février")


class SignerLeMandat(Base):
    def setUp(self):
        super().setUp()
        self.demande = recevoir_demande(nom="Durand", prenom="Anne", telephone="06 39 98 00 01", canal="site",
                                        objet="estimation", adresse="12 chemin des Oliviers", commune="Éguilles",
                                        responsable=self.titulaire)
        self.maison, self.personne = self.demande.maison, self.demande.personne
        self.client.force_login(self.titulaire)
        self.adresse = reverse("mandat", args=[self.maison.pk])

    def _estimee(self):
        self.client.post(reverse("estimation", args=[self.maison.pk]), {"action": "enregistrer", "prix": "780 000"})
        self.client.post(reverse("estimation", args=[self.maison.pk]), {"action": "confirmer"})

    def test_pas_de_mandat_avant_l_estimation(self):
        reponse = self.client.get(self.adresse)
        self.assertContains(reponse, "une fois l’estimation remise")
        self.client.post(self.adresse, {"action": "remis", "document": "bareme"})
        self.assertIsNone(self.maison.mandats.get().bareme_remis_le)

    CONTROLE = {"piece": "cni", "ne_le": "1970-03-12", "ne_a": "Marseille", "risque": "faible", "gel": "1"}

    def _pret(self, titre="seul"):
        """Estimation remise, un propriétaire, tout ce qui précède le numéro est fait."""
        from agence.models import Proprietaire
        self._estimee()
        lien = Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre=titre)
        self.client.post(self.adresse, {"action": "droit", "proprietaire": lien.pk})
        self.client.post(reverse("controle_d_identite", args=[self.maison.pk, lien.pk]), self.CONTROLE)
        for document in ("fiche", "bareme", "formulaire"):
            self.client.post(self.adresse, {"action": "remis", "document": document})
        return lien

    def test_du_premier_point_au_registre(self):
        from agence.models import Controle, Proprietaire
        self._estimee()
        lien = Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre="epoux")
        reponse = self.client.get(self.adresse)
        for texte in ("780\u202f000", "Honoraires : 39\u202f000", "Il reste 5 points", "Formulaire de rétractation"):
            self.assertContains(reponse, texte)
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "5 points avant de signer")
        # Le numéro trop tôt : refus, avec ce qui manque. La signature avant le numéro : refus aussi.
        self.assertContains(self.client.post(self.adresse, {"action": "numero"}), "Il manque encore")
        self.assertContains(self.client.post(self.adresse, {"action": "signe", "proprietaire": lien.pk}),
                            "Prenez d’abord le numéro")
        # Une seconde personne, représentée : il faut dire par qui, puis voir le pouvoir.
        ajout = reverse("nouveau_proprietaire", args=[self.maison.pk])
        self.assertContains(self.client.post(ajout, {"prenom": "Marc", "nom": "Durand", "titre": "epoux",
                                                      "signe": "non"}), "qui signe pour lui")
        self.client.post(ajout, {"prenom": "Marc", "nom": "Durand", "titre": "epoux", "signe": "non",
                                 "represente_par": "Anne Durand"})
        second = self.maison.proprietaires.exclude(pk=lien.pk).get()
        # Celle qui signe pour un autre est contrôlée elle aussi.
        controle = reverse("controle_d_identite", args=[self.maison.pk, second.pk])
        self.assertContains(self.client.post(controle, self.CONTROLE), "de Anne Durand")
        for p in (lien, second):
            self.client.post(self.adresse, {"action": "droit", "proprietaire": p.pk})
            controle = reverse("controle_d_identite", args=[self.maison.pk, p.pk])
            saisie = dict(self.CONTROLE, s_piece="cni", s_ne_le="1972-01-30", s_ne_a="Aix-en-Provence")
            sans_gel = {cle: valeur for cle, valeur in saisie.items() if cle != "gel"}
            self.assertContains(self.client.post(controle, sans_gel), "registre des gels")
            self.assertContains(self.client.post(controle, dict(saisie, q_etranger="1")), "ne peut pas être")
            self.assertContains(self.client.post(controle, dict(saisie, risque="eleve")), "Risque élevé")
            self.assertContains(self.client.post(controle, dict(saisie, ne_le="0001-01-01")), "pas possible")
            self.client.post(controle, saisie)
        self.assertEqual(Controle.objects.filter(pieces_vues__contains="1970").count(), 0)
        for document in ("fiche", "bareme", "formulaire"):
            self.client.post(self.adresse, {"action": "remis", "document": document})
        self.assertContains(self.client.post(self.adresse, {"action": "numero"}), "Pouvoir écrit de Marc Durand")
        self.client.post(self.adresse, {"action": "pouvoir", "proprietaire": second.pk})
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "Prêt : prendre le numéro")
        reponse = self.client.post(self.adresse, {"action": "numero"}, follow=True)
        self.assertContains(reponse, "N° 1 au registre")
        mandat = self.maison.mandats.get()
        self.assertEqual((mandat.etat, mandat.numero), (Mandat.Etat.ESTIMEE, 1))
        # Le numéro pris, le prix et les points d'avant ne bougent plus ; un second envoi ne prend pas de second numéro.
        self.client.post(self.adresse, {"action": "prix", "prix": "650 000"})
        self.client.post(self.adresse, {"action": "remis_non", "document": "bareme"})
        self.client.post(self.adresse, {"action": "numero"})
        mandat.refresh_from_db()
        self.assertEqual((mandat.prix, bool(mandat.bareme_remis_le), mandat.entrees_registre.count()), (780000, True, 1))
        # Signer : chacun, puis l'exemplaire laissé au vendeur. Une date à venir est refusée.
        self.assertContains(self.client.post(self.adresse, {"action": "conclure"}), "Il manque encore")
        demain = (timezone.localdate() + timedelta(days=1)).isoformat()
        self.assertContains(self.client.post(self.adresse, {"action": "signe", "proprietaire": lien.pk, "jour": demain}),
                            "à l’avance")
        for p in (lien, second):
            self.client.post(self.adresse, {"action": "signe", "proprietaire": p.pk})
        self.assertContains(self.client.post(self.adresse, {"action": "conclure"}), "Signature pour l’agence")
        self.client.post(self.adresse, {"action": "agence"})
        self.assertContains(self.client.post(self.adresse, {"action": "conclure"}), "Exemplaire signé")
        self.client.post(self.adresse, {"action": "exemplaire"})
        self.assertContains(self.client.post(self.adresse, {"action": "conclure", "lieu": " "}), "Indiquez la commune")
        # L'agence a signé après les vendeurs : c'est sa signature qui fait partir les délais.
        mandat.signatures.update(signe_le=timezone.now() - timedelta(hours=3))
        reponse = self.client.post(self.adresse, {"action": "conclure", "lieu": "Éguilles"}, follow=True)
        mandat.refresh_from_db()
        self.assertEqual(mandat.signe_le, mandat.agence_signe_le)
        self.assertEqual((mandat.etat, mandat.numero, mandat.prix, mandat.signe_a),
                         (Mandat.Etat.SIGNE, 1, 780000, "Éguilles"))
        for texte in ("N° 1 au registre", "Anne Durand, Anne Durand pour Marc Durand", "peut se rétracter jusqu’au"):
            self.assertContains(reponse, texte)
        # La relance d'après estimation est fermée, la suite est programmée au lendemain du délai.
        self.assertFalse(Tache.objects.filter(maison=self.maison, faite_le__isnull=True,
                                              titre__contains="après l’estimation").exists())
        suite = Tache.objects.get(maison=self.maison, titre__startswith="Délai de rétractation passé")
        self.assertGreater(suite.pour_le, mandat.fin_retractation)
        # Signé : plus rien ne se modifie d'un toucher.
        self.client.post(self.adresse, {"action": "signe_non", "proprietaire": lien.pk})
        self.assertEqual(mandat.signatures.count(), 2)
        self.client.post(self.adresse, {"action": "commencer"})
        mandat.refresh_from_db()
        self.assertIsNotNone(mandat.demande_expresse_le)
        self.client.post(self.adresse, {"action": "retractation", "motif": "A changé d’avis"})
        mandat.refresh_from_db()
        self.assertEqual(mandat.etat, Mandat.Etat.RETRACTE)
        # Après une rétractation, un nouveau mandat se prépare, et prendra le numéro suivant.
        self.client.post(self.adresse, {"action": "nouveau"})
        self.assertEqual(self.maison.mandats.count(), 2)
        for document in ("fiche", "bareme", "formulaire"):  # un nouveau mandat : les documents se remettent à nouveau
            self.client.post(self.adresse, {"action": "remis", "document": document})
        self.client.post(self.adresse, {"action": "numero"})
        self.assertEqual(self.maison.mandats.order_by("-pk").first().numero, 2)

    def test_le_delai_de_retractation(self):
        """Le jour de la signature ne compte pas ; le quatorzième jour va jusqu'à minuit, reporté s'il n'est pas ouvrable."""
        from datetime import date, datetime
        from agence import mandats
        mandat = Mandat.objects.create(maison=self.maison, etat=Mandat.Etat.SIGNE, prix=700000, numero=7)
        heure = lambda j, h: timezone.make_aware(datetime(j.year, j.month, j.day, h, 0))
        mandat.signe_le = heure(date(2026, 12, 5), 10)  # samedi 5 : le 19 est un samedi, report au lundi 21
        self.assertEqual(mandat.dernier_jour_retractation, date(2026, 12, 21))
        self.assertTrue(mandat.en_retractation(heure(date(2026, 12, 21), 23)))
        self.assertFalse(mandat.en_retractation(heure(date(2026, 12, 22), 0)))
        mandat.signe_le = heure(date(2026, 12, 11), 18)  # le 25 décembre est férié : report au lundi 28
        self.assertEqual(mandat.dernier_jour_retractation, date(2026, 12, 28))
        mandat.signe_le = heure(date(2026, 12, 1), 9)  # mardi : mardi 15, sans report
        self.assertEqual(mandat.dernier_jour_retractation, date(2026, 12, 15))
        mandat.save()
        # Reçue le 18, envoyée le 15 : elle compte. Envoyée le 16 : trop tard.
        le_18 = heure(date(2026, 12, 18), 15)
        with self.assertRaises(ValidationError):
            mandats.noter_la_retractation(mandat, self.titulaire, "", date(2026, 12, 16), maintenant=le_18)
        mandats.noter_la_retractation(mandat, self.titulaire, "", date(2026, 12, 15), maintenant=le_18)
        self.assertEqual(mandat.etat, Mandat.Etat.RETRACTE)

    def test_un_refus_n_est_pas_un_feu_vert(self):
        from agence.models import Controle, Proprietaire
        self._estimee()
        lien = Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre="seul")
        controle = reverse("controle_d_identite", args=[self.maison.pk, lien.pk])
        self.client.post(controle, self.CONTROLE)
        self.client.post(controle, dict(self.CONTROLE, risque="eleve", decision="Fonds d’origine inconnue",
                                        action="refuser"))
        self.assertEqual(Controle.objects.count(), 2)  # l'ancien contrôle reste, rien n'est écrasé
        self.assertContains(self.client.get(self.adresse), "Refusé : le mandat ne peut pas être signé")
        for document in ("fiche", "bareme", "formulaire"):
            self.client.post(self.adresse, {"action": "remis", "document": document})
        self.client.post(self.adresse, {"action": "droit", "proprietaire": lien.pk})
        self.assertContains(self.client.post(self.adresse, {"action": "numero"}), "refusé pour Anne Durand")
        # Un refus se note même sans pièce : le vendeur qui ne veut rien montrer.
        self.client.post(controle, {"action": "refuser", "decision": "Refuse de montrer sa pièce"})
        self.assertEqual(Controle.objects.count(), 3)
        # Un négociateur ne lève pas un refus, n'accepte seul ni un risque élevé, ni une personne exposée.
        self.maison.responsable = self.nego
        self.maison.save()
        self.client.force_login(self.nego)
        self.assertContains(self.client.post(controle, dict(self.CONTROLE, decision="Tout va bien")),
                            "Un refus a été noté")
        Controle.objects.all().delete()
        reponse = self.client.post(controle, dict(self.CONTROLE, risque="eleve", decision="Élu local, fonds clairs"))
        self.assertContains(reponse, "seul le titulaire de la carte")
        reponse = self.client.post(controle, dict(self.CONTROLE, risque="moyen", q_expose="1", decision="Maire"))
        self.assertContains(reponse, "Personne exposée")
        self.assertFalse(Controle.objects.exists())
        # Ce que le titulaire a accepté, un négociateur ne le ramène pas ensuite à « faible ».
        self.client.force_login(self.titulaire)
        self.client.post(controle, dict(self.CONTROLE, risque="eleve", q_expose="1", decision="Maire, fonds clairs"))
        self.assertTrue(Controle.objects.get().valide)
        self.client.force_login(self.nego)
        self.assertContains(self.client.post(controle, self.CONTROLE), "demandait le titulaire")
        self.assertEqual(Controle.objects.count(), 1)
        # Un octet nul dans une saisie est retiré, pas enregistré.
        self.client.post(controle, {"action": "refuser", "decision": "Dou\x00te"})
        self.assertEqual(Controle.objects.order_by("-pk").first().decision, "Doute")

    def test_le_numero_fige_le_mandat_meme_face_a_une_nouvelle_estimation(self):
        lien = self._pret()
        self.client.post(self.adresse, {"action": "numero"})
        self.client.post(reverse("estimation", args=[self.maison.pk]), {"action": "nouvelle"})
        self.client.post(reverse("estimation", args=[self.maison.pk]), {"action": "enregistrer", "prix": "650 000"})
        self.client.post(reverse("estimation", args=[self.maison.pk]), {"action": "confirmer"})
        mandat = self.maison.mandats.get()
        self.assertEqual((mandat.prix, mandat.numero, mandat.etat), (780000, 1, Mandat.Etat.ESTIMEE))
        # Un numéro abandonné ne se rouvre pas, et un refus au dernier moment empêche de signer.
        self.client.post(reverse("controle_d_identite", args=[self.maison.pk, lien.pk]),
                         {"action": "refuser", "decision": "Doute sur l’origine des fonds"})
        self.client.post(self.adresse, {"action": "signe", "proprietaire": lien.pk})
        self.assertContains(self.client.post(self.adresse, {"action": "conclure", "lieu": "Éguilles"}), "refusé")
        self.client.post(self.adresse, {"action": "a_suivre", "motif": "Contrôle refusé"})
        self.client.post(reverse("estimation", args=[self.maison.pk]), {"action": "nouvelle"})
        self.client.post(reverse("estimation", args=[self.maison.pk]), {"action": "enregistrer", "prix": "640 000"})
        self.client.post(reverse("estimation", args=[self.maison.pk]), {"action": "confirmer"})
        mandat.refresh_from_db()
        self.assertEqual((mandat.prix, mandat.etat), (780000, Mandat.Etat.A_SUIVRE))

    def test_societe_retrait_et_personnes_proposees(self):
        from agence import mandats
        self._estimee()
        ajout = reverse("nouveau_proprietaire", args=[self.maison.pk])
        # Celle qui a demandé l'estimation est proposée ; un visiteur de la maison ne l'est jamais.
        visiteur = Personne.objects.create(nom="Acheteur", responsable=self.titulaire)
        Demande.objects.create(personne=visiteur, maison=self.maison, objet="visite", canal="site",
                               responsable=self.titulaire)
        self.assertEqual(mandats.personnes_connues(self.maison, self.titulaire), [self.personne])
        self.client.post(ajout, {"personne": self.personne.pk, "titre": "seul", "signe": "oui"})
        self.assertEqual(self.maison.proprietaires.get().personne, self.personne)
        # Une société ne signe pas elle-même : il faut son dirigeant, et qui la détient.
        self.assertContains(self.client.post(ajout, {"nom": "SCI Les Oliviers", "titre": "societe"}), "Indiquez qui signe")
        self.client.post(ajout, {"nom": "SCI Les Oliviers", "titre": "societe", "represente_par": "Luc Morel"})
        sci = self.maison.proprietaires.get(titre="societe")
        self.assertFalse(sci.doit_signer)
        controle = reverse("controle_d_identite", args=[self.maison.pk, sci.pk])
        dirigeant = {"s_piece": "passeport", "s_ne_le": "1965-05-05", "s_ne_a": "Lyon", "risque": "faible", "gel": "1"}
        self.assertContains(self.client.post(controle, dirigeant), "plus du quart")
        self.client.post(controle, dict(dirigeant, beneficiaires="Luc Morel, né le 5 mai 1965"))
        self.assertTrue(mandats.controle_de(sci).valide)
        # Détenteurs inconnus : un négociateur ne valide pas seul. Et il ne retire pas une personne déjà contrôlée.
        self.maison.responsable = self.nego
        self.maison.save()
        Personne.objects.filter(pk=sci.personne_id).update(responsable=self.nego)
        self.client.force_login(self.nego)
        self.assertContains(self.client.post(controle, dict(dirigeant, q_societe="1", risque="moyen", decision="?")),
                            "seul le titulaire")
        self.assertContains(self.client.post(self.adresse, {"action": "retirer", "proprietaire": sci.pk}),
                            "seul le titulaire")
        self.client.force_login(self.titulaire)
        # Une société seule propriétaire va jusqu'à la signature : son dirigeant signe pour elle.
        premier = self.maison.proprietaires.exclude(pk=sci.pk).get()
        self.client.post(self.adresse, {"action": "retirer", "proprietaire": premier.pk})
        self.assertEqual(self.maison.proprietaires.get(), sci)
        for action in ({"action": "droit", "proprietaire": sci.pk}, {"action": "pouvoir", "proprietaire": sci.pk},
                       {"action": "remis", "document": "fiche"}, {"action": "remis", "document": "bareme"},
                       {"action": "remis", "document": "formulaire"}, {"action": "numero"},
                       {"action": "signe", "proprietaire": sci.pk}, {"action": "agence"}, {"action": "exemplaire"},
                       {"action": "conclure", "lieu": "Éguilles"}):
            self.client.post(self.adresse, action)
        self.assertEqual(self.maison.mandats.get().etat, Mandat.Etat.SIGNE)
        # Signé : la ligne ne se retire plus, et un identifiant démesuré ne casse rien.
        self.assertEqual(self.client.post(self.adresse, {"action": "retirer", "proprietaire": "9" * 5000}).status_code, 302)
        self.assertEqual(self.client.post(self.adresse, {"action": "prix", "prix": "9" * 5000}).status_code, 200)

    def test_curatelle_mineur_et_rappels(self):
        from agence import mandats
        self._estimee()
        ajout = reverse("nouveau_proprietaire", args=[self.maison.pk])
        self.assertContains(self.client.post(ajout, {"nom": "Roux", "titre": "curatelle"}), "son curateur")
        self.client.post(ajout, {"nom": "Roux", "prenom": "Jean", "titre": "curatelle", "represente_par": "Luc Roux"})
        lien = self.maison.proprietaires.get()
        self.assertEqual(mandats.points(self.maison.mandats.get())["proprietaires"][0]["signataire"],
                         "Jean Roux et Luc Roux")
        controle = reverse("controle_d_identite", args=[self.maison.pk, lien.pk])
        jeune = timezone.localdate().replace(year=timezone.localdate().year - 17).strftime("%d/%m/%Y")
        self.assertContains(self.client.post(controle, dict(self.CONTROLE, ne_le=jeune)), "mineure")
        self.client.post(controle, dict(self.CONTROLE, ne_le="12/03/1970"))
        self.assertEqual(lien.personne.__class__.objects.get(pk=lien.personne_id).ne_le.isoformat(), "1970-03-12")
        # « À suivre » deux fois : le dernier motif, un seul rappel.
        self.client.post(self.adresse, {"action": "a_suivre", "motif": "Réfléchit", "rappel": "7"})
        self.client.post(self.adresse, {"action": "a_suivre", "motif": "Attend le printemps", "rappel": "30"})
        self.assertEqual(self.maison.mandats.get().motif_etat, "Attend le printemps")
        self.assertEqual(Tache.objects.filter(maison=self.maison, titre__endswith="pour le mandat").count(), 1)

    def test_numero_sans_signature_puis_nouveau_mandat(self):
        lien = self._pret()
        self.client.post(self.adresse, {"action": "numero"})
        self.client.post(self.adresse, {"action": "signe", "proprietaire": lien.pk})
        self.client.post(self.adresse, {"action": "a_suivre", "motif": "Veut en reparler", "rappel": "7"})
        mandat = self.maison.mandats.get()
        self.assertEqual((mandat.etat, mandat.numero, mandat.signatures.count()), (Mandat.Etat.A_SUIVRE, 1, 0))
        self.assertIn("N° 1 non signé", mandat.motif_etat)
        self.assertTrue(Tache.objects.filter(maison=self.maison, titre__startswith="Rappeler Anne Durand").exists())
        self.assertContains(self.client.get(self.adresse), "Préparer un nouveau mandat")
        self.client.post(self.adresse, {"action": "nouveau"})
        self.assertContains(self.client.get(self.adresse), "Prendre le numéro au registre")

    def test_envois_tordus_et_cloisonnement(self):
        lien = self._pret()
        self.assertEqual(self.client.post(self.adresse, {"action": "droit_non", "proprietaire": "abc"}).status_code, 302)
        self.assertEqual(self.client.post(self.adresse, {"action": "droit_non", "proprietaire": "²"}).status_code, 302)
        self.assertEqual(self.client.post(self.adresse, {"action": "prix", "prix": "²²²²²²"}).status_code, 200)
        self.assertEqual(self.client.post(self.adresse, {"action": "remis", "document": "autre"}).status_code, 200)
        self.assertIsNotNone(self.maison.proprietaires.get().justificatif_vu_le)
        self.client.force_login(self.nego)
        for nom, args in (("controle_d_identite", [self.maison.pk, lien.pk]), ("nouveau_proprietaire", [self.maison.pk])):
            self.assertEqual(self.client.get(reverse(nom, args=args)).status_code, 404)
            self.assertEqual(self.client.post(reverse(nom, args=args), self.CONTROLE).status_code, 404)

    def test_le_vendeur_reflechit_et_un_collegue_ne_voit_rien(self):
        self._estimee()
        self.assertContains(self.client.post(self.adresse, {"action": "a_suivre", "motif": ""}), "Notez en une phrase")
        self.client.post(self.adresse, {"action": "a_suivre", "motif": "Attend le printemps"})
        self.assertEqual(self.maison.mandats.get().etat, Mandat.Etat.A_SUIVRE)
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(self.adresse).status_code, 404)
        self.assertEqual(self.client.post(self.adresse, {"action": "remis", "document": "fiche"}).status_code, 404)


class PiecesEtDiagnostics(Base):
    PDF = b"%PDF-1.4 essai"
    JPEG = b"\xff\xd8\xff\xe0 page"
    DPE = {"fait_le": "14/03/2025", "energie": "F", "climat": "e", "consommation": "352", "emissions": "71",
           "depense_min": "3 100", "depense_max": "4200", "annee_prix": "2023", "action": "recevoir"}

    def setUp(self):
        import shutil
        import tempfile
        super().setUp()
        self.depot = tempfile.mkdtemp(prefix="depot-essais-")
        reglage = self.settings(MEDIA_ROOT=self.depot)
        reglage.enable()
        self.addCleanup(shutil.rmtree, self.depot, True)
        self.addCleanup(reglage.disable)
        self.demande = recevoir_demande(nom="Durand", prenom="Anne", telephone="06 39 98 00 01", canal="site",
                                        objet="estimation", adresse="12 chemin des Oliviers", commune="Éguilles",
                                        responsable=self.titulaire)
        self.maison, self.personne = self.demande.maison, self.demande.personne
        self.client.force_login(self.titulaire)
        self.liste = reverse("pieces", args=[self.maison.pk])
        self.rapport = reverse("rapport_diagnostics", args=[self.maison.pk])

    def _fichier(self, contenu=None, nom="dpe.pdf"):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile(nom, contenu or self.PDF)

    def _piece(self, cle):
        return reverse("piece", args=[self.maison.pk, cle])

    def _etats(self):
        from agence import pieces
        self.maison.refresh_from_db()
        return {l["ligne"].cle: l["etat"] for l in pieces.lignes(self.maison)}

    def _ranges(self):
        import os
        return sorted(nom for _, _, noms in os.walk(self.depot) for nom in noms)

    def _signer(self, jours=20):
        from agence.models import Mandat as M
        mandat = self.maison.mandats.get()
        mandat.etat, mandat.numero = M.Etat.SIGNE, 1
        mandat.signe_le = timezone.now() - timedelta(days=jours)
        mandat.save()
        return mandat

    def _repondre(self, annee="1986", **reponses):
        tout = {"electricite_ancienne": "oui", "gaz_ancien": "non", "assainissement_individuel": "non",
                "zone_termites": "oui", "piscine": "non", "lotissement": "non", "copropriete": "non",
                "travaux_recents": "non", "panneaux_solaires": "non", "forage": "non", "cuve": "non"}
        tout.update(reponses)
        reponse = self.client.post(reverse("questions_maison", args=[self.maison.pk]), dict(tout, annee=annee))
        self.maison.refresh_from_db()
        return reponse

    def test_les_durees_de_validite(self):
        from datetime import date
        from agence import pieces
        fait = date(2026, 3, 14)
        attendu = {"dpe": date(2036, 3, 14), "audit": date(2031, 3, 14), "electricite": date(2029, 3, 14),
                   "gaz": date(2029, 3, 14), "assainissement": date(2029, 3, 14), "erp": date(2026, 9, 14),
                   "termites": date(2026, 9, 14), "amiante": None, "titre": None}
        for cle, fin in attendu.items():
            self.assertEqual(pieces.fin_de_validite(cle, fait), fin, cle)
        self.assertEqual(pieces.fin_de_validite("plomb", fait, "presence"), date(2027, 3, 14))
        self.assertIsNone(pieces.fin_de_validite("plomb", fait, "absence"))
        self.assertEqual(pieces.fin_de_validite("erp", date(2026, 8, 31)), date(2027, 2, 28))
        # Un repérage d'amiante d'avant avril 2013 est à refaire, même sans amiante.
        self.assertEqual(pieces.fin_de_validite("amiante", date(2013, 3, 31), "absence"), date(2013, 3, 31))
        self.assertIsNone(pieces.fin_de_validite("amiante", date(2013, 4, 1), "absence"))

    def test_la_liste_suit_la_maison(self):
        etats = self._etats()
        self.assertEqual((etats["amiante"], etats["audit"], etats["dpe"]), ("a_preciser", "a_preciser", "a_demander"))
        reponse = self.client.get(self.liste)
        self.assertContains(reponse, "12 questions sur la maison")
        # Mandat pas signé : on ne propose pas de commander, on demande ce que le vendeur a déjà.
        self.assertContains(reponse, "Le vendeur l’a-t-il déjà ?")
        self.assertNotContains(reponse, "À commander")
        self.assertContains(reponse, "Pour publier l’annonce, il manque : performance énergétique (DPE), état des risques.")
        self.assertContains(self._repondre(annee="87"), "quatre chiffres")
        self._repondre(annee="2004", zone_termites="")
        vus = self._etats()
        self.assertEqual((vus["amiante"], vus["plomb"], vus["electricite"], vus["gaz"], vus["termites"], vus["piscine"],
                          vus["raccordement"], vus["assainissement"], vus["copropriete"], vus["forage"]),
                         ("sans_objet", "sans_objet", "a_demander", "sans_objet", "a_preciser", "sans_objet",
                          "a_demander", "sans_objet", "sans_objet", "sans_objet"))
        self.assertContains(self.client.get(self.liste), "À vérifier par l’agence")
        # Une fosse : le contrôle de la fosse remplace celui du raccordement. Des panneaux, un puits : leurs papiers.
        self._repondre(annee="1940", assainissement_individuel="oui", panneaux_solaires="oui", forage="oui",
                       travaux_recents="oui")
        vus = self._etats()
        self.assertEqual((vus["amiante"], vus["plomb"], vus["raccordement"], vus["assainissement"], vus["solaire"],
                          vus["forage"], vus["dommages"]),
                         ("a_demander", "a_demander", "sans_objet", "a_demander", "a_demander", "a_demander", "a_demander"))

    def test_amiante_entre_1997_et_1999_et_copropriete(self):
        from agence import pieces
        self._repondre(annee="1998", copropriete="oui")
        vus = self._etats()
        # Achevée en 1998 : le permis peut dater d'avant juillet 1997. Dû par prudence, écartable à la main.
        self.assertEqual((vus["amiante"], vus["copropriete"], vus["audit"]), ("a_demander", "a_demander", "sans_objet"))
        self.assertContains(self.client.get(self.liste), "permis peut-être d’avant juillet 1997")
        self.client.post(self._piece("amiante"), {"action": "sans_objet", "note": "Permis de mars 1998"})
        self.assertEqual(self._etats()["amiante"], "sans_objet")
        self._repondre(annee="1990", copropriete="non")
        self.assertContains(self.client.post(self._piece("amiante"), {"action": "sans_objet"}), "ne peut pas être écartée")
        # Hors copropriété, une maison classée F doit l'audit.
        self.client.post(self._piece("dpe"), dict(self.DPE, fichier=self._fichier()))
        self.assertEqual(self._etats()["audit"], "a_demander")
        self.assertEqual(pieces.manques(self.maison, "annonce"), ["Audit énergétique", "État des risques"])

    def test_recevoir_le_dpe_remplit_la_maison(self):
        from agence.models import Piece
        dpe = self._piece("dpe")
        base = self.DPE
        self.assertContains(self.client.post(dpe, dict(base, fait_le="")), "date du diagnostic")
        self.assertContains(self.client.post(dpe, dict(base, fait_le="30/06/2021")), "plus valable")
        self.assertContains(self.client.post(dpe, dict(base, energie="H")), "deux lettres")
        self.assertContains(self.client.post(dpe, dict(base, depense_max="")), "de tant à tant")
        self.assertContains(self.client.post(dpe, dict(base, annee_prix="1999")), "2021 ou après")
        self.assertContains(self.client.post(dpe, dict(base, consommation="beaucoup")), "nombre entier")
        self.assertContains(self.client.post(dpe, dict(base, numero="26<13")), "chiffres et de lettres")
        self.assertContains(self.client.post(dpe, base), "Ajoutez le fichier")
        self.assertContains(self.client.post(dpe, dict(base, action="n_importe_quoi")), "n’existe pas")
        self.assertContains(self.client.post(dpe, dict(base, fichier=self._fichier(b"MZ programme"))), "Seuls un PDF")
        # Un bon fichier et un mauvais dans le même envoi : rien n'est rangé, rien ne traîne dans le stockage.
        self.client.post(dpe, dict(base, fichier=[self._fichier(), self._fichier(b"MZ programme", "x.pdf")]))
        self.assertEqual((self._ranges(), Piece.objects.filter(cle="dpe").count()), ([], 0))
        self.client.post(dpe, dict(base, fichier=self._fichier(), numero="2613e0123456a"))
        self.maison.refresh_from_db()
        m, piece = self.maison, Piece.objects.get(maison=self.maison, cle="dpe")
        self.assertEqual((m.classe_energie, m.classe_climat, m.dpe_consommation, m.dpe_emissions, m.dpe_numero,
                          piece.valable_jusqu_au.isoformat()), ("F", "E", 352, 71, "2613E0123456A", "2035-03-14"))
        self.assertEqual(m.depenses_energie, "entre 3\u202f100 et 4\u202f200 € par an (prix de l’énergie de 2023)")
        self.assertTrue(piece.fichier.startswith(f"pieces/{self.maison.pk}/dpe-"))
        reponse = self.client.get(self.liste)
        self.assertContains(reponse, "Pour publier l’annonce, il manque : audit énergétique, état des risques.")
        self.assertContains(reponse, "Énergie F\u00a0· climat E")
        # Le fichier ne se lit qu'en passant par la vue, et pas par un collègue ni par un client.
        fichier = reverse("piece_fichier", args=[self.maison.pk, "dpe"])
        servi = self.client.get(fichier)
        self.assertEqual((servi.status_code, servi["Content-Type"], b"".join(servi.streaming_content)),
                         (200, "application/pdf", self.PDF))
        self.client.force_login(self.nego)
        for adresse in (fichier, dpe, self.liste, self.rapport, reverse("questions_maison", args=[self.maison.pk])):
            self.assertEqual(self.client.get(adresse).status_code, 404)
        self.client.force_login(self.client_final)
        for adresse in (fichier, dpe, self.liste, self.rapport, reverse("questions_maison", args=[self.maison.pk])):
            self.assertEqual(self.client.get(adresse).status_code, 403)
        # Retirer : les fichiers disparaissent, les chiffres aussi, et c'est au journal.
        self.client.force_login(self.titulaire)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(dpe, {"action": "retirer"})
        self.maison.refresh_from_db()
        self.assertEqual((self.maison.classe_energie, self.maison.dpe_consommation, self.maison.depenses_energie,
                          Piece.objects.filter(cle="dpe").count(), self._ranges()), ("", None, "", 0, []))
        self.assertEqual(self.client.get(fichier).status_code, 404)
        self.assertTrue(Journal.objects.filter(action="pièce retirée").exists())

    def test_plusieurs_photos_pour_une_piece(self):
        from agence.models import Piece
        titre = self._piece("titre")
        envoi = lambda *fichiers: self.client.post(titre, {"action": "recevoir", "fichier": list(fichiers)})
        envoi(self._fichier(nom="p1.pdf"), self._fichier(self.JPEG, "p2.jpg"), self._fichier(self.JPEG + b"3", "p3.jpg"))
        piece = Piece.objects.get(cle="titre")
        self.assertEqual([f.nom for f in piece.feuilles.all()], ["p1.pdf", "p2.jpg", "p3.jpg"])
        # Le double appui, ou la même photo renvoyée : pas de doublon, ni en base ni dans le stockage.
        envoi(self._fichier(nom="p1.pdf"), self._fichier(self.JPEG, "encore.jpg"))
        self.assertEqual((piece.feuilles.count(), len(self._ranges())), (3, 3))
        page = lambda n: self.client.get(reverse("piece_feuille", args=[self.maison.pk, "titre", n]))
        self.assertEqual((page(3)["Content-Type"], page(4).status_code), ("image/jpeg", 404))
        self.assertContains(self.client.get(titre), "Fichier 3")
        # Retirer vise un fichier précis : appuyer deux fois n'en enlève qu'un.
        premiere = piece.feuilles.first().pk
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(titre, {"action": "retirer_feuille", "feuille": premiere})
            self.assertContains(self.client.post(titre, {"action": "retirer_feuille", "feuille": premiere}), "déjà été retiré")
        piece.refresh_from_db()
        self.assertEqual(([f.nom for f in piece.feuilles.all()], piece.nom_fichier, len(self._ranges())),
                         (["p2.jpg", "p3.jpg"], "p2.jpg", 2))
        self.client.force_login(self.nego)
        self.assertEqual(self.client.post(titre, {"action": "retirer_feuille", "feuille": piece.feuilles.first().pk}).status_code, 404)
        # Le dernier fichier retiré : la pièce n'est plus « reçue », elle manque de nouveau pour le compromis.
        self.client.force_login(self.titulaire)
        with self.captureOnCommitCallbacks(execute=True):
            for feuille in list(piece.feuilles.all()):
                self.client.post(titre, {"action": "retirer_feuille", "feuille": feuille.pk})
        self.assertEqual((self._etats()["titre"], Piece.objects.filter(cle="titre").count(), self._ranges()),
                         ("a_demander", 0, []))

    def test_perime_bientot_perime_et_document_refait(self):
        from agence import pieces
        from agence.models import Annonce, Piece
        jour = lambda age: (timezone.localdate() - timedelta(days=age)).strftime("%d/%m/%Y")
        erp = self._piece("erp")
        self.client.post(erp, {"action": "recevoir", "fait_le": jour(200), "fichier": self._fichier(nom="ancien.pdf")})
        etat = lambda cle: next(l for l in pieces.lignes(self.maison) if l["ligne"].cle == cle)
        self.assertEqual((etat("erp")["etat"], etat("erp")["manque"]), ("perimee", True))
        self.assertContains(self.client.get(self.liste), "à refaire")
        # Périmé : l'annonce est bloquée, même si l'état des risques a été rangé un jour.
        annonce = Annonce(mandat=self.maison.mandats.get())
        self.assertIn("pièce à jour : État des risques", annonce.mentions_manquantes())
        # Changer la date sans nouveau fichier ne « renouvelle » pas le document.
        self.assertContains(self.client.post(erp, {"action": "recevoir", "fait_le": jour(150)}), "nouveau document")
        self.assertEqual(etat("erp")["etat"], "perimee")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(erp, {"action": "recevoir", "fait_le": jour(150),
                                   "fichier": self._fichier(self.PDF + b" refait", "nouveau.pdf")})
        piece = Piece.objects.get(cle="erp")
        self.assertEqual(([f.nom for f in piece.feuilles.all()], len(self._ranges()), piece.recue_le),
                         (["nouveau.pdf"], 1, timezone.localdate()))
        self.assertEqual((etat("erp")["etat"], etat("erp")["manque"]), ("bientot", False))
        self.assertContains(self.client.get(self.liste), "Expire le")
        self.assertNotIn("pièce à jour : État des risques", annonce.mentions_manquantes())
        self._repondre()
        self.assertContains(self.client.post(self._piece("termites"), {"action": "recevoir", "fait_le": jour(10), "note": "x"}),
                            "conclusion")
        demain = (timezone.localdate() + timedelta(days=1)).strftime("%d/%m/%Y")
        self.assertContains(self.client.post(erp, {"action": "recevoir", "fait_le": demain, "note": "x"}), "pas possible")

    def test_commander_les_diagnostics_en_une_fois(self):
        from agence import pieces
        from agence.models import Piece, Proprietaire
        Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre="seul")
        self._repondre()
        commander = lambda **plus: self.client.post(self.liste, dict({"action": "commander"}, **plus))
        self.assertContains(commander(), "n’est pas signé")
        self.assertContains(self.client.post(self._piece("dpe"), {"action": "demander"}), "n’est pas signé")
        mandat = self._signer(jours=3)
        self.assertContains(commander(), "Délai de rétractation")
        self.assertIn("J’attends pour cela la fin de votre délai de rétractation",
                      pieces.message_au_vendeur(self.maison, self.titulaire))
        mandat.demande_expresse_le = timezone.now()
        mandat.save()
        self.assertContains(self.client.get(self.liste), "Commander les 5 diagnostics")
        self.assertContains(commander(visite_le="hier"), "pas lisible")
        self.assertContains(commander(visite_le="01/01/2020"), "n’est pas possible")
        self.assertContains(commander(visite_le="31/12/9999"), "n’est pas possible")
        self.assertContains(commander(visite_heure="tôt"), "pas lisible")
        # Une question en suspens (les termites) : on ne commande pas, le cabinet devrait revenir.
        self._repondre(zone_termites="")
        self.assertContains(self.client.get(self.liste), "Avant de commander, il reste à trancher : termites.")
        self.assertContains(commander(), "répondez aux questions")
        from agence.models import Reglage
        Reglage.objects.create(cle="zones_termites", valeur="13, 84")
        self.maison.code_postal = "13510"
        self.maison.save()
        self.assertEqual(self._etats()["termites"], "a_demander")
        self.assertContains(self.client.get(self.liste), "Zone classée (réglage de l’agence)".lower())
        commander(cabinet="Cabinet Mistral")
        etats = self._etats()
        self.assertEqual([etats[cle] for cle in ("dpe", "erp", "amiante", "electricite", "termites", "audit", "gaz")],
                         ["demandee"] * 5 + ["a_preciser", "sans_objet"])
        self.assertContains(self.client.get(self.liste), "noter le jour de passage")
        self.assertEqual(pieces.message_du_passage(self.maison), "")
        self.assertIn("ils sont commandés, je vous propose le jour de passage",
                      pieces.message_au_vendeur(self.maison, self.titulaire))
        # Le jour de passage arrive après : il s'ajoute, et le vendeur est prévenu par écrit, une seule fois.
        passage = timezone.localdate() + timedelta(days=6)
        commander(cabinet="Cabinet Mistral", visite_le=passage.strftime("%d%m%Y"), visite_heure="9h30")
        self.assertEqual(Piece.objects.filter(visite_le=passage, cabinet="Cabinet Mistral").count(), 5)
        message = pieces.message_du_passage(self.maison, self.titulaire)
        # Ce que le vendeur doit savoir : qui, quel jour, à quelle heure, combien de temps, quoi ouvrir, et s'il ne peut pas.
        for attendu in ("Cabinet Mistral passera le", " à 9 h 30", "environ deux heures", "tableau électrique",
                        "Si ce jour ne vous convient pas", "je déplace le rendez-vous"):
            self.assertIn(attendu, message)
        # Le vendeur paie les diagnostics (décision du 20/12/2026) : il le lit, sans montant inventé.
        self.assertIn("sa facture, au montant du devis que vous avez accepté", message)
        for interdit in ("€", "DPE", "ERP"):
            self.assertNotIn(interdit, message)
        self.assertContains(self.client.get(self.liste), "Passage du diagnostiqueur")
        self.client.post(self.liste, {"action": "passage"})
        self.assertNotContains(self.client.get(self.liste), "Passage du diagnostiqueur")
        self.assertContains(commander(), "rien de nouveau")
        # Le jour change : il se corrige, et le vendeur est prévenu de nouveau.
        self.assertContains(self.client.get(self.liste), "changer le jour de passage")
        commander(cabinet="Cabinet Mistral", visite_le=(passage + timedelta(days=2)).strftime("%d/%m/%Y"), visite_heure="14")
        self.assertIn(" à 14 h ;", pieces.message_du_passage(self.maison, self.titulaire))
        # Une pièce qui n'est pas due ne se « commande » pas.
        self.assertContains(self.client.post(self._piece("gaz"), {"action": "demander"}), "n’est pas due")

    def test_le_rapport_du_cabinet_se_range_en_une_fois(self):
        from agence.models import Feuille, Piece
        self._repondre()
        self._signer()
        self.client.post(self.liste, {"action": "commander"})
        page = self.client.get(self.rapport)
        for nom in ("Performance énergétique (DPE)", "État des risques", "Amiante", "Électricité", "Termites",
                    "Audit énergétique"):
            self.assertContains(page, nom)
        self.assertNotContains(page, "Plomb")
        envoi = {"fait_le": "02/12/2026", "cabinet": "Cabinet Mistral", "dans_dpe": "1", "dans_erp": "1",
                 "dans_amiante": "1", "dans_electricite": "1", "dans_termites": "1", "resultat_amiante": "absence",
                 "resultat_electricite": "presence", **{c: v for c, v in self.DPE.items() if c not in ("fait_le", "action")},
                 "energie": "C", "climat": "B"}
        self.assertContains(self.client.post(self.rapport, envoi), "Ajoutez le rapport")
        self.assertContains(self.client.post(self.rapport, dict(envoi, fichier=self._fichier())), "Termites : indiquez la conclusion")
        self.assertEqual((self._ranges(), Piece.objects.filter(etat="recue").count()), ([], 0))
        self.assertContains(self.client.post(self.rapport, {"fait_le": "02/12/2026", "fichier": self._fichier()}),
                            "Cochez au moins un diagnostic")
        self.assertContains(self.client.post(self.rapport, dict(envoi, fait_le="", fichier=self._fichier())), "date du rapport")
        self.client.post(self.rapport, dict(envoi, resultat_termites="absence", fichier=self._fichier(nom="rapport.pdf")))
        etats = self._etats()
        self.assertEqual([etats[c] for c in ("dpe", "erp", "amiante", "electricite", "termites", "audit")],
                         ["recue"] * 5 + ["sans_objet"])
        # Un seul fichier dans le stockage, montré par les cinq lignes.
        self.assertEqual((len(self._ranges()), Feuille.objects.count(), self.maison.classe_energie), (1, 5, "C"))
        self.assertContains(self.client.get(self.liste), "Tout est là pour l’annonce.")
        # Le vendeur apprend ce que disent les rapports, en clair, et qu'on l'appelle pour le point relevé.
        from agence import pieces
        message = pieces.message_des_rapports(self.maison, self.titulaire)
        for attendu in ("J’ai reçu les rapports", "Performance énergétique : classe C", "Pas d’amiante repéré",
                        "L’électricité présente des anomalies", "n’empêche pas la vente", "Je vous appelle au plus tard",
                        "en pièce jointe"):
            self.assertIn(attendu, message)
        self.assertContains(self.client.get(self.liste), "Rapports des diagnostics")
        self.client.post(self.liste, {"action": "rapports"})
        self.assertEqual(pieces.message_des_rapports(self.maison), "")
        # L'appel promis entre dans la liste du jour, une seule fois.
        self.assertEqual(Tache.objects.filter(maison=self.maison, titre__endswith="expliquer les diagnostics").count(), 1)
        # Le dossier se transmet en un fichier : le rapport commun n'y figure qu'une fois.
        import io
        import zipfile
        self.client.post(self._piece("titre"), {"action": "recevoir", "fichier": self._fichier(self.JPEG, "titre.jpg")})
        lire = lambda pour: zipfile.ZipFile(io.BytesIO(self.client.get(
            reverse("dossier_des_pieces", args=[self.maison.pk, pour])).content)).namelist()
        self.assertEqual(lire("notaire"), ["01 Rapport des diagnostics.pdf", "02 Titre de propriété.jpg"])
        self.assertEqual(lire("visiteur"), ["01 Rapport des diagnostics.pdf"])
        self.assertEqual(self.client.get(reverse("dossier_des_pieces", args=[self.maison.pk, "tout"])).status_code, 404)
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(reverse("dossier_des_pieces", args=[self.maison.pk, "notaire"])).status_code, 404)
        self.client.force_login(self.client_final)
        self.assertEqual(self.client.get(reverse("dossier_des_pieces", args=[self.maison.pk, "notaire"])).status_code, 403)
        self.client.force_login(self.titulaire)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self._piece("titre"), {"action": "retirer"})
        # Retirer une ligne ne casse pas les autres : le fichier reste tant qu'une pièce le montre.
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self._piece("termites"), {"action": "retirer"})
        self.assertEqual((len(self._ranges()), self.client.get(reverse("piece_fichier", args=[self.maison.pk, "dpe"])).status_code),
                         (1, 200))
        with self.captureOnCommitCallbacks(execute=True):
            for cle in ("dpe", "erp", "amiante", "electricite"):
                self.client.post(self._piece(cle), {"action": "retirer"})
        self.assertEqual(self._ranges(), [])
        # Un diagnostic qui n'est pas attendu ne s'ajoute pas par un envoi fabriqué.
        self.assertContains(self.client.post(self.rapport, {"fait_le": "02/12/2026", "dans_gaz": "1", "resultat_gaz": "absence",
                                                           "fichier": self._fichier()}), "Cochez au moins un diagnostic")

    def test_ce_que_le_vendeur_recoit(self):
        """Le client de l'agence : ce qu'on lui écrit, dans ses mots, sans lui redemander ce qu'il a donné."""
        from agence import pieces
        from agence.models import Proprietaire, Reglage
        Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre="seul")
        Reglage.objects.create(cle="agence_nom", valeur="Agence d’essai")
        self.titulaire.telephone = "04 42 00 00 00"
        self.titulaire.save()
        self._repondre(travaux_recents="oui")
        message = pieces.message_au_vendeur(self.maison, self.titulaire)
        self.assertTrue(message.startswith("Bonjour Anne,"))
        self.personne.civilite = "Madame"
        self.personne.save()
        message = pieces.message_au_vendeur(self.maison, self.titulaire)
        self.assertTrue(message.startswith("Bonjour Madame Durand,"))
        # Pourquoi, où trouver chaque papier, pour quand, comment, et que faire s'il manque.
        for attendu in ("le notaire aura besoin", "impots.gouv.fr", "donnez-moi le nom de votre notaire, je le lui demande",
                        "Si vous les avez, ils rassurent les acheteurs", "en réponse à ce message", "si possible avant le ",
                        "Si un document vous manque", "Je vous confirme chaque réception",
                        "ne sont vus que par l’agence et le notaire", "qu’avec votre accord",
                        "Agence d’essai · 04\u00a042\u00a000\u00a000\u00a000"):
            self.assertIn(attendu, message)
        # Rien qui engage sans décision : ni prix, ni devis, ni « la loi ».
        for interdit in ("devis", "€", "La loi", "gratuit", "offert"):
            self.assertNotIn(interdit, message)
        # Les mêmes travaux ne sont demandés qu'une fois.
        self.assertEqual(message.count("Pour vos travaux"), 1)
        # L'échéance ne tombe ni un week-end, ni un jour férié, ni une veille de fête.
        from datetime import date
        from agence.pieces import _jour_ouvre
        self.assertEqual([_jour_ouvre(date(2026, 12, j)).isoformat() for j in (24, 26, 31)],
                         ["2026-12-28", "2026-12-28", "2027-01-04"])
        # Par SMS, une ligne annonce le courriel ; sans adresse, le texte entier part par SMS.
        self.assertNotContains(self.client.get(self.liste), "je vous envoie par courriel la liste")
        self.personne.courriel = "anne@exemple.fr"
        self.personne.save()
        page = self.client.get(self.liste)
        self.assertContains(page, "Bonjour%20Madame%20Durand%2C%20je%20vous%20envoie%20par%20courriel%20la%20liste")
        self.assertLess(len(pieces.version_courte(self.maison, "la liste des documents à réunir pour le notaire", self.titulaire)), 300)
        self.assertContains(page, "mailto:anne@exemple.fr?subject=")
        # Ses mots à lui : aucun sigle du métier, et rien de ce que l'agence fait elle-même.
        for jargon in ("DPE", "ERP", "SPANC", "assainissement", "raccordement", "termites", "Carrez", "diagnostic technique"):
            self.assertNotIn(jargon, message)
        # L'indispensable avant l'utile ; chaque papier une seule fois.
        self.assertLess(message.index("titre de propriété"), message.index("Les plans de la maison"))
        self.assertLess(message.index("Pour vos travaux de moins de dix ans"), message.index("Si vous les avez"))
        self.assertEqual(message.count("Votre dernier avis de taxe foncière"), 1)
        # Mandat non signé : on ne parle pas de commander, on demande ce qu'il a déjà.
        self.assertIn("Si vous avez déjà des diagnostics", message)
        self.assertNotIn("je les commande", message)
        reponse = self.client.get(self.liste)
        self.assertContains(reponse, "Documents à réunir")
        self.assertContains(self.client.post(self._piece("titre"), {"action": "sans_objet"}), "ne peut pas être écartée")
        self.assertNotIn("Les plans de la maison", pieces.message_au_vendeur(self.maison) if not self.client.post(
            self._piece("plans"), {"action": "sans_objet", "note": "Perdus"}) else pieces.message_au_vendeur(self.maison))
        self.client.post(self.liste, {"action": "demander_au_vendeur"})
        relance = Tache.objects.get(maison=self.maison, titre="Relancer Anne Durand pour les pièces")
        from datetime import timedelta
        self.assertEqual(relance.pour_le.date(), _jour_ouvre(pieces._echeance(self.maison) + timedelta(days=1)))
        self.assertContains(self.client.post(self.liste, {"action": "demander_au_vendeur"}), "rien de nouveau")
        self.assertContains(self.client.get(self.liste), "Rappel des documents")
        # Il envoie deux papiers : on lui confirme ce qui est arrivé, on ne lui redemande que le reste.
        self.assertEqual(pieces.accuse_de_reception(self.maison), "")
        for cle in ("titre", "taxe"):
            self.client.post(self._piece(cle), {"action": "recevoir", "fichier": self._fichier(self.PDF + cle.encode())})
        accuse = pieces.accuse_de_reception(self.maison, self.titulaire)
        self.assertIn("J’ai bien reçu votre titre de propriété et votre dernier avis de taxe foncière. Merci.", accuse)
        self.assertIn("Il me manque encore votre livret de famille et les papiers de vos travaux (autorisations, "
                      "factures, assurances). Si possible avant le ", accuse)
        self.assertIn("si vous n’avez pas l’un de ces documents, dites-le-moi simplement", accuse)
        for texte in (accuse, pieces.version_courte(self.maison, "x", self.titulaire)):
            self.assertIn("Agence d’essai", texte)
            for jargon in ("DPE", "ERP", "SPANC", "Carrez"):
                self.assertNotIn(jargon, texte)
        rappel = pieces.message_au_vendeur(self.maison, self.titulaire)
        self.assertNotIn("titre de propriété", rappel)
        self.assertNotIn("taxe foncière", rappel)
        self.assertIn("Petit rappel pour le dossier du notaire. Il me manque encore :", rappel)
        # Tant que l'accusé n'est pas parti, le rappel n'est pas proposé : pas deux fois la même liste le même jour.
        page = self.client.get(self.liste)
        self.assertContains(page, "Accusé de réception")
        self.assertNotContains(page, "Rappel des documents")
        self.client.post(self.liste, {"action": "accuse"})
        self.assertContains(self.client.get(self.liste), "Rappel des documents")
        self.assertEqual(pieces.accuse_de_reception(self.maison), "")
        self.assertContains(self.client.post(self.liste, {"action": "accuse"}), "rien de nouveau")
        # La relance ne recule pas à chaque papier reçu ; elle disparaît quand il a tout donné.
        self.assertEqual(Tache.objects.get(titre__endswith="pour les pièces").pk, relance.pk)
        for l in pieces.lignes(self.maison):
            if l["ligne"].par == "vendeur" and l["etat"] == "demandee":
                self.client.post(self._piece(l["ligne"].cle), {"action": "recevoir", "note": "Vue sur papier"})
        self.assertFalse(Tache.objects.filter(maison=self.maison, titre__endswith="pour les pièces").exists())
        self.assertIn("vous n’avez plus rien à chercher", pieces.accuse_de_reception(self.maison))
        self.assertEqual(pieces.message_au_vendeur(self.maison), "")
        self.assertEqual(self.client.get(self._piece("inconnue")).status_code, 404)

    def test_deux_vendeurs_avant_le_mandat_et_personne_protegee(self):
        from agence import pieces
        from agence.models import Personne, Proprietaire
        # Avant le mandat, personne n'est encore inscrit comme propriétaire : on écrit à qui a fait la demande.
        self.assertTrue(pieces.message_au_vendeur(self.maison).startswith("Bonjour Anne,"))
        self.assertContains(self.client.get(self.liste), "sms:0639980001?")
        leo = Personne.objects.create(prenom="Léo", nom="Durand", telephone="06 39 98 00 02", responsable=self.titulaire)
        Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre="epoux")
        Proprietaire.objects.create(maison=self.maison, personne=leo, titre="epoux")
        self.assertTrue(pieces.message_au_vendeur(self.maison).startswith("Bonjour Anne et Léo,"))
        # Le SMS part aux deux.
        self.assertContains(self.client.get(self.liste), "sms:0639980001,0639980002?")
        self.personne.civilite, leo.civilite = "Madame", "Monsieur"
        self.personne.save()
        leo.save()
        self.assertTrue(pieces.message_au_vendeur(self.maison).startswith("Bonjour Madame Durand et Monsieur Durand,"))
        # Un majeur protégé n'est pas salué par son prénom : on écrit à ceux qui décident.
        Proprietaire.objects.filter(personne=leo).update(titre="protege")
        self.assertTrue(pieces.message_au_vendeur(self.maison).startswith("Bonjour Madame Durand,"))

    def test_ce_que_la_troisieme_relecture_a_trouve(self):
        from datetime import date, time
        from agence import pieces
        from agence.models import Personne, Piece, Proprietaire, Reglage
        # Plomb : l'année est donnée « à peu près » ; autour de 1949 le diagnostic est dû par prudence, et écartable.
        self._repondre(annee="1950")
        self.assertEqual(self._etats()["plomb"], "a_demander")
        self.assertEqual(self.client.post(self._piece("plomb"), {"action": "sans_objet", "note": "Permis de 1950"}).status_code, 302)
        self.assertEqual(self._etats()["plomb"], "sans_objet")
        self._repondre(annee="1951")
        self.assertEqual(self._etats()["plomb"], "sans_objet")
        # Zones à termites : seul le titulaire les règle ; ensuite la question ne se pose plus.
        reglage = reverse("reglage_termites")
        self.maison.code_postal = "13510"
        self.maison.save()
        self._repondre(annee="1986", zone_termites="non")  # un « non » donné avant le réglage ne doit pas rester
        self.assertEqual(self._etats()["termites"], "sans_objet")
        self.assertContains(self.client.post(reglage, {"zones": "13 510"}), "débuts de codes postaux")
        self.assertContains(self.client.post(reglage, {"zones": "treize"}), "débuts de codes postaux")
        self.assertEqual(self.client.post(reglage + f"?maison={self.maison.pk}", {"zones": "13, 84120"}).status_code, 302)
        self.assertEqual(Reglage.valeur_de("zones_termites"), "13, 84120")
        self.assertEqual(self._etats()["termites"], "a_demander")
        self.assertContains(self.client.get(reverse("questions_maison", args=[self.maison.pk])), "Zone à termites : oui")
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(reglage).status_code, 403)
        self.client.force_login(self.titulaire)
        # Un second appui sur « commandé » ne perd ni le cabinet ni le jour de passage.
        self._signer()
        passe = timezone.localdate() + timedelta(days=3)
        pieces.commander(self.maison, self.titulaire, "Cabinet Mistral", passe, time(9, 30))
        self.client.post(self._piece("termites"), {"action": "demander"})
        termites = Piece.objects.get(maison=self.maison, cle="termites")
        self.assertEqual((termites.cabinet, termites.visite_le), ("Cabinet Mistral", passe))
        # Le jour de passage est derrière nous : le message ne l'annonce plus au futur.
        Piece.objects.filter(maison=self.maison, etat="demandee").update(visite_le=timezone.localdate() - timedelta(days=3))
        message = pieces.message_au_vendeur(self.maison)
        self.assertIn("est passé le", message)
        self.assertEqual(pieces.message_du_passage(self.maison), "")
        self.assertNotIn(" passe le ", message)
        # Un rapport trop ancien ne s'annonce pas au vendeur comme un bon résultat.
        ancien = (timezone.localdate() - timedelta(days=4 * 365)).strftime("%d/%m/%Y")
        self.client.post(self._piece("electricite"), {"action": "recevoir", "fait_le": ancien, "resultat": "presence",
                                                      "fichier": self._fichier()})
        self.assertEqual(self._etats()["electricite"], "perimee")
        self.assertEqual(pieces.message_des_rapports(self.maison), "")
        # Vendeur sans adresse : on ne lui promet pas une pièce jointe.
        self.client.post(self._piece("gaz"), {"action": "avec_objet"})
        self._repondre(annee="1986", gaz_ancien="oui", zone_termites="")
        recent = (timezone.localdate() - timedelta(days=5)).strftime("%d/%m/%Y")
        self.client.post(self._piece("gaz"), {"action": "recevoir", "fait_le": recent, "resultat": "absence",
                                              "fichier": self._fichier(self.PDF + b"gaz")})
        self.assertIn("Donnez-moi une adresse de courriel", pieces.message_des_rapports(self.maison, par_courriel=False))
        self.assertNotIn("Je vous appelle", pieces.message_des_rapports(self.maison))
        # Propriétaire sous protection : la relance vise son représentant, jamais lui, et l'écran le dit.
        Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre="protege",
                                    represente_par="Maître Roux, tutrice")
        self.client.post(self.liste, {"action": "demander_au_vendeur"})
        relance = Tache.objects.get(maison=self.maison, titre__endswith="pour les pièces")
        self.assertEqual((relance.titre, relance.personne), ("Relancer Maître Roux, tutrice pour les pièces", None))
        self.assertContains(self.client.get(self.liste), "écrivez à Maître Roux, tutrice")
        # Une relance déjà faite ne renaît pas à la réception suivante ; elle part si plus rien n'est attendu.
        relance.faite_le = timezone.now()
        relance.save()
        self.client.post(self._piece("taxe"), {"action": "recevoir", "note": "Vue sur papier"})
        self.assertFalse(Tache.objects.filter(maison=self.maison, faite_le__isnull=True, titre__endswith="pour les pièces").exists())

    def test_les_etats_restent_coherents_quand_les_reponses_changent(self):
        from agence import pieces
        from agence.models import Piece
        jour = lambda age: (timezone.localdate() - timedelta(days=age)).strftime("%d/%m/%Y")
        # Amiante écarté pour une maison de 1998, puis l'année est corrigée : la ligne redevient due.
        self._repondre(annee="1998")
        self.client.post(self._piece("amiante"), {"action": "sans_objet", "note": "Permis de 1998"})
        self.assertEqual(self._etats()["amiante"], "sans_objet")
        self._repondre(annee="1975")
        self.assertEqual(self._etats()["amiante"], "a_demander")
        self.assertIn("Amiante", pieces.manques(self.maison, "compromis"))
        self.assertEqual(self.client.post(self._piece("amiante"), {"action": "avec_objet"}).status_code, 302)
        # Électricité reçue, puis la réponse passe à « non » : le document reste visible et retirable.
        electricite = self._piece("electricite")
        self.client.post(electricite, {"action": "recevoir", "fait_le": jour(10), "resultat": "absence",
                                       "fichier": self._fichier()})
        self._repondre(annee="1975", electricite_ancienne="non")
        self.assertEqual(self._etats()["electricite"], "recue")
        self.assertContains(self.client.get(electricite), "Retirer cette pièce")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(electricite, {"action": "retirer"})
        self.assertEqual((self._etats()["electricite"], self._ranges()), ("sans_objet", []))
        # Un état des risques périmé, recommandé avec un jour de passage : retirer l'ancien fichier garde la commande.
        self._signer()
        self._repondre(annee="1975")
        erp = self._piece("erp")
        self.client.post(erp, {"action": "recevoir", "fait_le": jour(300), "fichier": self._fichier(nom="ancien.pdf")})
        passage = timezone.localdate() + timedelta(days=5)
        self.client.post(self.liste, {"action": "commander", "visite_le": passage.strftime("%d/%m/%Y")})
        piece = Piece.objects.get(cle="erp")
        self.assertEqual((piece.etat, piece.visite_le), ("demandee", passage))
        self.client.post(erp, {"action": "retirer_feuille", "feuille": piece.feuilles.get().pk})
        piece.refresh_from_db()
        self.assertEqual((piece.etat, piece.visite_le, piece.feuilles.count()), ("demandee", passage, 0))
        # Renvoyer le même fichier avec une date récente ne renouvelle pas un diagnostic.
        self.client.post(self._piece("termites"), {"action": "recevoir", "fait_le": jour(300), "resultat": "absence",
                                                  "fichier": self._fichier(nom="termites.pdf")})
        self.assertContains(self.client.post(self._piece("termites"), {
            "action": "recevoir", "fait_le": jour(3), "resultat": "absence", "fichier": self._fichier(nom="termites.pdf")}),
            "le fichier est le même")
        self.assertEqual(self._etats()["termites"], "perimee")
        # L'accusé ne dit pas « plus rien à chercher » tant qu'une question au vendeur reste ouverte.
        self._repondre(annee="1975", lotissement="")
        self.client.post(self.liste, {"action": "demander_au_vendeur"})
        for l in pieces.lignes(self.maison):
            if l["ligne"].par == "vendeur" and l["etat"] == "demandee":
                self.client.post(self._piece(l["ligne"].cle), {"action": "recevoir", "note": "Vue sur papier"})
        self.assertNotIn("plus rien à chercher", pieces.accuse_de_reception(self.maison))
        # Le rapport peut porter un état des risques refait à part, à sa propre date.
        self.client.post(self.rapport, {"fait_le": jour(400), "fait_le_erp": jour(20), "dans_erp": "1", "dans_amiante": "1",
                                        "resultat_amiante": "absence", "fichier": self._fichier(self.PDF + b" lot")})
        self.assertEqual((Piece.objects.get(cle="erp").date_document, Piece.objects.get(cle="amiante").date_document),
                         (timezone.localdate() - timedelta(days=20), timezone.localdate() - timedelta(days=400)))


class AnnonceDeLaMaison(PiecesEtDiagnostics):
    """L'annonce : photos, chiffres, texte, mentions, accord du vendeur, avant-première, mise en ligne."""

    TEXTE = ("À Éguilles, dans un quartier calme, maison de 165 m² sur un jardin plat et arboré. La pièce de vie "
             "traversante ouvre au sud sur la terrasse. Quatre chambres, dont une de plain-pied avec sa salle d’eau, "
             "et un bureau côté jardin. Construite en 1986 et bien entretenue, elle est habitable tout de suite. "
             "Écoles et commerces à pied.")

    def setUp(self):
        super().setUp()
        self.annonce = reverse("annonce", args=[self.maison.pk])
        self.photos = reverse("annonce_photos", args=[self.maison.pk])
        self.texte = reverse("annonce_texte", args=[self.maison.pk])
        self.chiffres = reverse("annonce_chiffres", args=[self.maison.pk])
        self.accord = reverse("annonce_accord", args=[self.maison.pk])

    def _photo(self, rang, cote=(64, 48)):
        """Une vraie image, différente à chaque rang : les photos sont rouvertes et refaites à l'ajout."""
        import io
        from PIL import Image
        tampon = io.BytesIO()
        Image.new("RGB", cote, (20 + 9 * rang, 90, 160)).save(tampon, "JPEG")
        return self._fichier(tampon.getvalue(), f"photo-{rang}.jpg")

    def _pret(self, photos=5):
        """Mandat signé depuis vingt jours, diagnostics de l'annonce reçus, photos, chiffres et texte."""
        from agence import annonces, pieces
        from datetime import date
        mandat = self._signer()
        mandat.prix = 895000
        mandat.save()
        self._repondre()
        jour = timezone.localdate() - timedelta(days=10)
        pieces.recevoir(self.maison, "dpe", self.titulaire, fichier=self._fichier(), fait_le=jour,
                        dpe={"energie": "C", "climat": "B", "consommation": "148", "emissions": "9",
                             "depense_min": "1850", "depense_max": "2550", "annee_prix": "2023", "numero": ""})
        pieces.recevoir(self.maison, "erp", self.titulaire, fichier=self._fichier(self.PDF + b"erp"), fait_le=jour)
        self.maison.refresh_from_db()
        if photos:
            self.client.post(self.photos, {"action": "ajouter", "fichier": [self._photo(r) for r in range(photos)]})
        self.client.post(self.chiffres, {"surface": "165", "terrain": "1 800", "pieces": "6", "chambres": "4",
                                         "etat": "bon", "debroussaillement": "non"})
        self.client.post(self.texte, {"titre": "Maison familiale avec jardin à Éguilles", "texte": self.TEXTE})
        return annonces.annonce_de(self.maison)

    def _acheteur(self, budget=950000, communes="Éguilles, Ventabren", responsable=None, nom="Jourdan"):
        from agence.models import Personne, Recherche
        personne = Personne.objects.create(nom=nom, prenom="Marc", responsable=responsable or self.titulaire)
        return Recherche.objects.create(personne=personne, budget_max=budget, communes=communes)

    def _plus_tard(self, jours=7):
        """L'avant-première est finie : on avance sa date de départ, comme si les jours avaient passé."""
        from agence.models import Annonce
        fiche = Annonce.objects.get(mandat__maison=self.maison)
        fiche.avant_premiere_le -= timedelta(days=jours)
        fiche.save(update_fields=["avant_premiere_le"])

    def test_l_annonce_attend_le_mandat_signe(self):
        self.assertContains(self.client.get(self.annonce), "une fois le mandat signé")
        for adresse in (self.photos, self.texte, self.chiffres, self.accord):
            self.assertEqual(self.client.get(adresse).status_code, 404)

    def test_preparer_puis_diffuser(self):
        from agence import annonces
        from agence.models import Annonce, Photo
        fiche = self._pret(photos=4)
        self.assertEqual((fiche.prix_affiche, fiche.honoraires_a_la_charge_de), (895000, "vendeur"))
        # Quatre photos : il en faut cinq. Un PDF n'est pas une photo ; la même photo n'entre pas deux fois.
        self.assertContains(self.client.get(self.annonce), "4 photos\u00a0· 5 au moins".replace("\u00a0", " "))
        self.assertContains(self.client.post(self.photos, {"action": "ajouter", "fichier": self._fichier()}), "pas un PDF")
        self.assertContains(self.client.post(self.photos, {"action": "ajouter", "fichier": self._photo(0)}), "déjà dans l’annonce")
        self.assertContains(self.client.get(self.accord), "il manque : au moins 5 photos")
        self.client.post(self.photos, {"action": "ajouter", "fichier": self._photo(4)})
        self.assertEqual(Photo.objects.filter(maison=self.maison).count(), 5)
        # La photo principale se choisit ; le fichier se sert après contrôle des droits.
        derniere = Photo.objects.filter(maison=self.maison).last()
        self.client.post(self.photos, {"action": "premiere", "photo": derniere.pk})
        self.assertEqual(Photo.objects.filter(maison=self.maison).first().pk, derniere.pk)
        une = reverse("annonce_photo", args=[self.maison.pk, 1])
        self.assertEqual(self.client.get(une)["Content-Type"], "image/jpeg")
        self.assertEqual(self.client.get(reverse("annonce_photo", args=[self.maison.pk, 9])).status_code, 404)
        # Les mentions obligatoires viennent du dossier, pas de la saisie.
        mentions = "\n".join(annonces.mentions(fiche))
        for attendu in ("Prix : 895\u202f000 €. Honoraires à la charge du vendeur.",
                        "165 m² habitables, 6 pièces dont 4 chambres, terrain de 1\u202f800 m².", "Référence M",
                        "Classe énergie C (148 kWh/m²/an)",
                        "classe climat B (9 kg CO₂/m²/an)", "entre 1\u202f850 € et 2\u202f550 € par an",
                        "indexés sur l’année 2023", "georisques.gouv.fr"):
            self.assertIn(attendu, mentions)
        self.assertNotIn("consommation énergétique excessive", mentions)
        # Rien ne part sans l'accord du vendeur.
        page = self.client.get(self.annonce)
        self.assertContains(page, "il ne manque que l’accord du vendeur")
        self.assertContains(page, "Demander l’accord du vendeur")
        self.assertNotContains(page, "Lancer l’avant-première")
        self._acheteur()
        self.assertContains(self.client.post(self.annonce, {"action": "avant_premiere"}), "ne peut pas partir")
        self.assertContains(self.client.post(self.accord, {"action": "accord", "comment": ""}), "Notez comment")
        self.client.post(self.accord, {"action": "envoyee"})
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        fiche.refresh_from_db()
        self.assertTrue(annonces.accord_valable(fiche))
        self.assertContains(self.client.get(self.annonce), "Lancer l’avant-première")
        # Avant-première : trois jours, et la mise en ligne entre dans la liste du jour.
        self.client.post(self.annonce, {"action": "avant_premiere"})
        fiche.refresh_from_db()
        self.assertEqual(fiche.etat, Annonce.Etat.AVANT_PREMIERE)
        tache = Tache.objects.get(maison=self.maison, titre="Mettre l’annonce en ligne")
        self.assertGreaterEqual((tache.pour_le.date() - timezone.localdate()).days, 3)
        self.assertContains(self.client.post(self.annonce, {"action": "parution", "site": "Site"}), "une fois l’annonce en ligne")
        # La date donnée au vendeur est tenue : pas de mise en ligne avant, ni de bouton pour la faire.
        self.assertNotContains(self.client.get(self.annonce), 'value="en_ligne"')
        self.assertContains(self.client.post(self.annonce, {"action": "en_ligne"}), "L’avant-première dure jusqu’au")
        self.assertContains(self.client.post(self.annonce, {"action": "avant_premiere"}), "déjà lancée")
        self._plus_tard()
        self.client.post(self.annonce, {"action": "en_ligne"})
        self.assertContains(self.client.post(self.annonce, {"action": "en_ligne"}), "déjà en ligne")
        fiche.refresh_from_db()
        tache.refresh_from_db()
        self.assertEqual((fiche.etat, tache.faite_le is not None), (Annonce.Etat.EN_LIGNE, True))
        # Parutions notées à la main : pas de doublon, lien en https seulement.
        self.assertContains(self.client.post(self.annonce, {"action": "parution", "site": "Site", "lien": "javascript:alert(1)"}),
                            "https://")
        self.client.post(self.annonce, {"action": "parution", "site": "Site de l’agence", "lien": "https://exemple.fr/a/1"})
        self.assertContains(self.client.post(self.annonce, {"action": "parution", "site": "site de l’agence"}), "déjà notée")
        page = self.client.get(self.annonce)
        self.assertContains(page, "Où elle est parue")
        self.assertContains(page, "Copier le titre")
        self.assertContains(page, "Copier le texte et les mentions")
        # Les photos en un fichier, dans l'ordre.
        import io
        import zipfile
        archive = zipfile.ZipFile(io.BytesIO(self.client.get(reverse("annonce_photos_zip", args=[self.maison.pk])).content))
        self.assertEqual(archive.namelist(), ["01.jpg", "02.jpg", "03.jpg", "04.jpg", "05.jpg"])
        # Suspendre demande un motif et crée la tâche de retrait des sites.
        self.assertContains(self.client.post(self.annonce, {"action": "suspendre", "motif": ""}), "motif")
        self.client.post(self.annonce, {"action": "suspendre", "motif": "Offre acceptée"})
        a_enlever = Tache.objects.filter(maison=self.maison, titre=annonces.A_ENLEVER, faite_le__isnull=True)
        self.assertEqual(a_enlever.count(), 1)
        self.client.post(self.annonce, {"action": "en_ligne"})
        # Retirer : l'annonce s'arrête, mais chaque site reste noté tant qu'elle n'en a pas été enlevée.
        self.client.post(self.annonce, {"action": "retirer", "motif": "Vendue"})
        fiche.refresh_from_db()
        self.assertEqual((fiche.etat, fiche.parutions.filter(retiree_le__isnull=True).count()), (Annonce.Etat.RETIREE, 1))
        page = self.client.get(self.annonce)
        self.assertContains(page, "encore sur 1 site")
        self.assertContains(page, "C’est enlevé")
        self.assertEqual(a_enlever.count(), 1)
        self.client.post(self.annonce, {"action": "retirer_parution", "parution": fiche.parutions.get().pk})
        self.assertEqual(a_enlever.count(), 0)
        self.assertContains(self.client.get(self.annonce), "plus sur aucun site")
        self.assertContains(self.client.post(self.texte, {"titre": "Autre", "texte": self.TEXTE}), "ne se modifie plus")
        self.assertContains(self.client.post(self.annonce, {"action": "retirer", "motif": "Encore"}), "déjà retirée")
        self.assertEqual(self.client.post(self.annonce, {"action": "inconnue"}).status_code, 200)

    def test_ce_que_le_vendeur_valide_est_ce_qui_part(self):
        from agence import annonces, pieces
        fiche = self._pret()
        self.personne.civilite = "Madame"
        self.personne.save()
        message = annonces.message_d_accord(fiche, self.titulaire)
        # Il voit son annonce entière, le prix, et ce qui se passe ensuite ; rien n'est diffusé sans lui.
        for attendu in ("Bonjour Madame Durand,", "Rien n’est diffusé sans votre accord", "Maison familiale avec jardin à Éguilles",
                        "895\u202f000 €", "honoraires à la charge du vendeur", self.TEXTE, "5 photos",
                        "répondez simplement « d’accord »", "une photo à retirer",
                        # tout ce qui paraît lui est montré, et son adresse ne paraît pas
                        "165 m² habitables, 6 pièces dont 4 chambres, terrain de 1\u202f800 m².",
                        "classe énergie C, classe climat B", "entre 1\u202f850 € et 2\u202f550 € par an",
                        "Le texte ne donne ni votre rue ni votre numéro : l’annonce indique seulement « Éguilles ».",
                        # aucun acheteur inscrit : pas de promesse d'avant-première
                        "dès votre accord, je mets l’annonce en ligne"):
            self.assertIn(attendu, message)
        self.assertNotIn("jours ouvrés", message)
        self._acheteur()
        self.assertIn("pendant 3 jours ouvrés, je présente l’annonce d’abord aux acheteurs déjà inscrits",
                      annonces.message_d_accord(fiche, self.titulaire))
        for jargon in ("DPE", "ERP", "mandat", "avenant", "verrou"):
            self.assertNotIn(jargon, message)
        self.client.post(self.accord, {"action": "accord", "comment": "par courriel"})
        fiche.refresh_from_db()
        self.assertEqual(annonces.message_d_accord(fiche), "")
        # Le texte change après son accord : l'accord tombe, et l'annonce ne peut plus partir sans lui.
        self.client.post(self.texte, {"titre": "Maison familiale avec jardin à Éguilles", "texte": self.TEXTE + " Vue dégagée."})
        fiche.refresh_from_db()
        self.assertFalse(annonces.accord_valable(fiche))
        self.assertIsNone(fiche.validee_par_le_vendeur_le)
        self.assertTrue(Journal.objects.filter(action="accord du vendeur à redemander").exists())
        self.assertContains(self.client.post(self.annonce, {"action": "avant_premiere"}), "ne peut pas partir")
        # Une photo retirée après l'accord : même chose. Le fichier quitte le dépôt.
        self.client.post(self.accord, {"action": "accord", "comment": "par courriel"})
        from agence.models import Photo
        avant = len(self._ranges())
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.photos, {"action": "retirer", "photo": Photo.objects.filter(maison=self.maison).first().pk})
        fiche.refresh_from_db()
        self.assertEqual((annonces.accord_valable(fiche), len(self._ranges())), (False, avant - 1))
        # Enregistrer le même texte ne fait pas tomber un accord.
        self.client.post(self.photos, {"action": "ajouter", "fichier": self._photo(9)})
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        self.client.post(self.texte, {"titre": "Maison familiale avec jardin à Éguilles", "texte": self.TEXTE + " Vue dégagée."})
        fiche.refresh_from_db()
        self.assertTrue(annonces.accord_valable(fiche))
        # En avant-première puis en ligne, il est prévenu ; les liens lui sont donnés.
        self.client.post(self.annonce, {"action": "avant_premiere"})
        fiche.refresh_from_db()
        fin = pieces._jour_long(annonces.fin_de_l_avant_premiere(fiche))
        prete = annonces.message_en_ligne(fiche)
        for attendu in (f"D’ici le {fin}, je la présente d’abord aux acheteurs déjà inscrits", "visible sur aucun site",
                        f"mise en ligne le {fin}"):
            self.assertIn(attendu, prete)
        self.assertNotIn("correspond à votre maison", prete)  # pas de chiffre qui déçoit
        self._plus_tard()
        self.client.post(self.annonce, {"action": "en_ligne"})
        fiche.refresh_from_db()
        self.assertEqual(annonces.message_en_ligne(fiche), "")  # rien à annoncer tant qu'aucun site n'est noté
        self.client.post(self.annonce, {"action": "parution", "site": "Site de l’agence", "lien": "https://exemple.fr/a/1"})
        self.client.post(self.annonce, {"action": "parution", "site": "Portail"})
        en_ligne = annonces.message_en_ligne(fiche, self.titulaire)
        for attendu in ("Votre annonce est en ligne.", "• Site de l’agence : https://exemple.fr/a/1",
                        "• Portail (lien à venir)", "répondez à ce message et je corrige",
                        "Chaque demande de visite passe par moi", "compte rendu chaque semaine"):
            self.assertIn(attendu, en_ligne)
        # Une personne protégée ne reçoit rien en direct : l'écran nomme son représentant.
        from agence.models import Proprietaire
        Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre="protege", represente_par="Maître Roux")
        self.assertContains(self.client.get(self.annonce), "écrivez à Maître Roux")

    def test_le_texte_est_controle(self):
        from agence import annonces
        self._pret()
        court = self.client.post(self.texte, {"titre": "Maison", "texte": "Belle maison."})
        self.assertContains(court, "trop court")
        self.assertContains(self.client.post(self.texte, {"titre": "Maison", "texte": self.TEXTE + " Appelez le 06 12 34 56 78."}),
                            "Retirez le téléphone")
        self.assertContains(self.client.post(self.texte, {"titre": "Maison", "texte": self.TEXTE + " [À écrire]"}), "entre crochets")
        self.assertContains(self.client.post(self.texte, {"titre": "", "texte": self.TEXTE}), "Donnez un titre")
        self.assertContains(self.client.post(self.texte, {"titre": "x" * 91, "texte": self.TEXTE}), "trop long")
        self.assertIn("À éviter", annonces.alertes_du_texte("Maison", self.TEXTE + " Idéal jeune couple, à saisir !")[0])
        self.assertEqual(annonces.alertes_du_texte("Maison", self.TEXTE + " On y vient rarement à pied."), [])
        # Pas de fausse alerte : un retour de l'étranger, des surfaces et des années à la suite, le village.
        self.assertEqual(annonces.alertes_du_texte(
            "Maison", self.TEXTE + " Vendue après un retour de l’étranger. 165 m², 1986, 1 800 m², 2019. Au cœur du village.",
            self.maison), [])
        # Un contact déguisé, un crochet seul, un mot qui choisit l'acheteur, l'adresse du vendeur : refusés.
        for ajout, refus in ((" Tél 06-12-34-56-78.", "Retirez le téléphone"), (" agence(at)exemple.fr", "Retirez le téléphone"),
                             (" Voir exemple.fr/maison", "Retirez le téléphone"), (" [à compléter", "entre crochets"),
                             (" Pas d'étrangers.", "ne choisit pas l’acheteur"),
                             (" ETRANGERS S'ABSTENIR.", "ne choisit pas l’acheteur"), (" Pour celibataire.", "ne choisit pas"),
                             (" Tél (06) 12 34 56 78.", "Retirez le téléphone"), (" +33 (0)6 12 34 56 78", "Retirez le téléphone"),
                             (" Au 12 Chemin des Oliviers.", "Retirez le nom de la rue"),
                             (" Côté ch. des  OLIVIERS.", "Retirez le nom de la rue")):
            self.assertContains(self.client.post(self.texte, {"titre": "Maison", "texte": self.TEXTE + ajout}), refus,
                                msg_prefix=ajout)
        # Les chiffres : nombres entiers, cohérents ; le débroussaillement doit avoir une réponse.
        refus = self.client.post(self.chiffres, {"surface": "cent", "pieces": "6", "etat": "bon"})
        self.assertContains(refus, "Surface habitable : écrivez un nombre entier.")
        self.assertContains(self.client.post(self.chiffres, {"surface": "165", "pieces": "3", "chambres": "4", "etat": "bon"}),
                            "plus de chambres que de pièces")
        self.assertContains(self.client.post(self.chiffres, {"surface": "165", "pieces": "6", "etat": "ruine"}), "Choisissez l’état")
        # Un texte proposé part de la fiche et dit ce qu'il reste à écrire.
        self.maison.refresh_from_db()
        brouillon = annonces.proposer_un_texte(self.maison)
        self.assertIn("maison de 165 m² sur un terrain de 1\u202f800 m²", brouillon)
        self.assertIn("[À écrire avec vos mots", brouillon)

    def test_maison_classee_f_et_copropriete(self):
        from agence import annonces
        fiche = self._pret()
        self.maison.classe_energie = "F"
        self.maison.copropriete = True
        self.maison.save()
        self.assertIn("Logement à consommation énergétique excessive : classe F.", annonces.mentions(fiche))
        self.assertIn("mentions de copropriété (lots, charges, procédure)", fiche.mentions_manquantes())
        donnees = {"surface": "165", "pieces": "6", "etat": "bon", "debroussaillement": "oui"}
        self.assertContains(self.client.post(self.chiffres, donnees), "Nombre de lots")
        self.client.post(self.chiffres, dict(donnees, lots="12", charges="1 400", procedure="non"))
        fiche.refresh_from_db()
        self.assertIn("Bien en copropriété : 12 lots. Montant moyen annuel de la quote-part du budget prévisionnel à la "
                      "charge du vendeur : 1\u202f400 €. Le syndicat des copropriétaires ne fait l’objet d’aucune procédure.",
                      annonces.mentions(fiche))
        self.assertIn("Ce bien est soumis à une obligation légale de débroussaillement.", annonces.mentions(fiche))

    def test_ce_que_la_premiere_relecture_de_l_annonce_a_trouve(self):
        from agence import annonces, pieces
        from agence.etats import changer_etat
        from agence.models import Annonce, Mandat, Photo, Tache
        fiche = self._pret(photos=6)
        # L'ordre des photos : en premier, avancer, autant de fois qu'on veut (une erreur de base au second appui).
        ordre = lambda: list(Photo.objects.filter(maison=self.maison).values_list("pk", flat=True))
        depart = ordre()
        for _ in range(3):
            self.assertEqual(self.client.post(self.photos, {"action": "premiere", "photo": ordre()[-1]}).status_code, 302)
        self.assertEqual(ordre(), depart[3:] + depart[:3])
        self.client.post(self.photos, {"action": "avancer", "photo": ordre()[2]})
        self.assertEqual(ordre()[:3], [depart[3], depart[5], depart[4]])
        # La photo est refaite : allégée, sans données de prise de vue ; un faux JPEG est refusé.
        self.assertContains(self.client.post(self.photos, {"action": "ajouter", "fichier": self._fichier(self.JPEG + b"<script>", "x.jpg")}),
                            "ne s’ouvre pas")
        self.client.post(self.photos, {"action": "ajouter", "fichier": self._photo(30, cote=(5000, 3000))})
        from PIL import Image
        import io
        reponse = self.client.get(reverse("annonce_photo", args=[self.maison.pk, 7]))
        image = Image.open(io.BytesIO(b"".join(reponse.streaming_content)))
        self.assertEqual((image.size, dict(image.getexif())), ((2400, 1440), {}))
        # L'accord couvre tout ce qui paraît : un chiffre ou un diagnostic qui change le fait tomber.
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        fiche.refresh_from_db()
        self.assertIsNotNone(fiche.envoyee_au_vendeur_le)
        self.client.post(self.chiffres, {"surface": "265", "terrain": "1 800", "pieces": "6", "chambres": "4", "etat": "bon",
                                         "debroussaillement": "non"})
        fiche.refresh_from_db()
        self.assertFalse(annonces.accord_valable(fiche))
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        self.maison.refresh_from_db()
        pieces.recevoir(self.maison, "dpe", self.titulaire, fichier=self._fichier(self.PDF + b"dpe2"),
                        fait_le=timezone.localdate() - timedelta(days=2),
                        dpe={"energie": "D", "climat": "B", "consommation": "190", "emissions": "9",
                             "depense_min": "2100", "depense_max": "2900", "annee_prix": "2023", "numero": ""})
        fiche.refresh_from_db()
        self.assertFalse(annonces.accord_valable(fiche))
        self.assertContains(self.client.post(self.annonce, {"action": "en_ligne"}), "ne peut pas partir")
        # Sans acheteur inscrit, l'annonce part en ligne directement ; avec, l'avant-première est due.
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        self._acheteur(budget=None, nom="Sans budget")
        self._acheteur(communes="Lille", nom="Ailleurs")
        self._acheteur(budget=3000000, nom="Trop grand")
        self.assertContains(self.client.get(self.annonce), "part directement en ligne")
        # Ce que le vendeur a lu est gardé : un acheteur qui s'inscrit après coup ne change pas la suite annoncée.
        self._acheteur(responsable=self.nego, nom="Collegue", communes="St-Cannat ; Eguilles")
        fiche.refresh_from_db()
        self.assertIs(fiche.avec_avant_premiere, False)
        self.assertIn("dès votre accord, je mets l’annonce en ligne", annonces.suite_annoncee(fiche))
        self.assertContains(self.client.post(self.annonce, {"action": "avant_premiere"}), "partait directement en ligne")
        # L'annonce change et lui est renvoyée : il lit cette fois l'avant-première, et elle est due.
        self.client.post(self.texte, {"titre": "Maison familiale avec jardin à Éguilles", "texte": self.TEXTE + " Portail électrique."})
        self.client.post(self.accord, {"action": "envoyee"})
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        fiche.refresh_from_db()
        self.assertIs(fiche.avec_avant_premiere, True)
        self.assertContains(self.client.post(self.annonce, {"action": "en_ligne"}), "lancez l’avant-première")
        self.client.post(self.annonce, {"action": "avant_premiere"})
        page = self.client.get(self.annonce)
        self.assertContains(page, "Collegue")  # la titulaire voit tous les acheteurs
        self.client.force_login(self.nego)
        self.maison.responsable = self.nego
        self.maison.save()
        page = self.client.get(self.annonce)
        self.assertContains(page, "Collegue")
        self.maison.responsable = self.titulaire
        self.maison.save()
        self.client.force_login(self.titulaire)
        self._plus_tard()
        self.client.post(self.annonce, {"action": "en_ligne"})
        self.client.post(self.annonce, {"action": "parution", "site": "Se Loger", "lien": "https://exemple.fr/a/1"})
        for site, lien, refus in (("SeLoger", "", "déjà notée"), ("Autre", "https://", "https://"),
                                  ("Autre", "https://moi:secret@exemple.fr", "https://")):
            self.assertContains(self.client.post(self.annonce, {"action": "parution", "site": site, "lien": lien}), refus)
        # En ligne, l'annonce garde ses cinq photos ; modifiée, elle le dit, et la tâche entre dans la liste du jour.
        for _ in range(2):
            self.client.post(self.photos, {"action": "retirer", "photo": ordre()[-1]})
        self.assertContains(self.client.post(self.photos, {"action": "retirer", "photo": ordre()[-1]}), "garde au moins 5 photos")
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        self.client.post(self.texte, {"titre": "Maison familiale avec jardin à Éguilles", "texte": self.TEXTE + " Vue dégagée."})
        fiche.refresh_from_db()
        page = self.client.get(self.annonce)
        self.assertContains(page, "L’annonce a changé depuis l’accord du vendeur")
        self.assertNotContains(page, "Votre annonce est en ligne")
        self.assertNotContains(page, "Noter une parution")
        self.assertContains(self.client.post(self.annonce, {"action": "parution", "site": "Nouveau"}), "a changé depuis l’accord")
        self.assertTrue(Tache.objects.filter(maison=self.maison, titre=annonces.A_REVOIR, faite_le__isnull=True).exists())
        self.assertIn("J’ai modifié l’annonce de votre maison", annonces.message_d_accord(fiche))
        self.client.post(self.accord, {"action": "accord", "comment": "par courriel"})
        self.assertFalse(Tache.objects.filter(maison=self.maison, titre=annonces.A_REVOIR, faite_le__isnull=True).exists())
        self.assertTrue(Tache.objects.filter(maison=self.maison, titre=annonces.A_REPORTER, faite_le__isnull=True).exists())
        # Le mandat cesse : l'annonce est retirée d'office, et ce qui a paru est à enlever des sites.
        mandat = Mandat.objects.get(maison=self.maison, etat=Mandat.Etat.SIGNE)
        changer_etat(mandat, Mandat.Etat.TERMINE, self.titulaire, "Fin du mandat")
        fiche.refresh_from_db()
        self.assertEqual(fiche.etat, Annonce.Etat.RETIREE)
        page = self.client.get(self.annonce)
        self.assertContains(page, "Le mandat n’est plus en cours.")
        self.assertContains(page, "C’est enlevé")
        self.assertTrue(Tache.objects.filter(maison=self.maison, titre=annonces.A_ENLEVER, faite_le__isnull=True).exists())
        self.client.post(self.annonce, {"action": "retirer_parution", "parution": fiche.parutions.get(retiree_le__isnull=True).pk})
        self.assertContains(self.client.get(self.annonce), "une fois le mandat signé")

    def test_ce_que_la_deuxieme_relecture_de_l_annonce_a_trouve(self):
        from datetime import date, datetime
        from agence import annonces, pieces
        from agence.models import Annonce, Tache
        fiche = self._pret()
        # Trois jours ouvrés pleins : partie un vendredi, l'avant-première finit le mercredi.
        fiche.avant_premiere_le = timezone.make_aware(datetime(2027, 3, 5, 10, 0))  # un vendredi
        self.assertEqual(annonces.fin_de_l_avant_premiere(fiche), date(2027, 3, 10))
        fiche.avant_premiere_le = timezone.make_aware(datetime(2027, 3, 7, 10, 0))  # un dimanche : compte du lundi
        self.assertEqual(annonces.fin_de_l_avant_premiere(fiche), date(2027, 3, 11))
        fiche.avant_premiere_le = None
        # Les communes se comparent une par une : « Aix » vaut « Aix-en-Provence », « St » vaut « Saint ».
        cherche = lambda communes, commune: annonces._cherche_ici(
            type("R", (), {"communes": communes})(), " ".join(annonces._communes(commune)))
        self.assertTrue(cherche("Aix, Venelles", "Aix-en-Provence"))
        self.assertTrue(cherche("St Cannat", "Saint-Cannat"))
        self.assertTrue(cherche("", "Éguilles"))
        self.assertFalse(cherche("Rognes", "Éguilles"))
        self.assertFalse(cherche("Ventabren (pas Éguilles)", "Aix-en-Provence"))
        # Suspendre pendant l'avant-première ne permet pas de devancer la date donnée au vendeur.
        self._acheteur()
        self.client.post(self.accord, {"action": "envoyee"})
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        self.client.post(self.annonce, {"action": "avant_premiere"})
        self.client.post(self.annonce, {"action": "suspendre", "motif": "Vendeur absent"})
        self.assertFalse(Tache.objects.filter(maison=self.maison, titre=annonces.A_ENLEVER).exists())  # rien n'a paru
        page = self.client.get(self.annonce)
        self.assertNotContains(page, 'value="en_ligne"')
        self.assertContains(self.client.post(self.annonce, {"action": "en_ligne"}), "L’avant-première dure jusqu’au")
        self._plus_tard()
        self.client.post(self.annonce, {"action": "en_ligne"})
        fiche.refresh_from_db()
        self.assertEqual(fiche.etat, Annonce.Etat.EN_LIGNE)
        # Suspendue alors qu'elle a paru : le site reste à l'écran, avec « C'est enlevé », et la tâche se solde.
        self.client.post(self.annonce, {"action": "parution", "site": "Portail", "lien": "https://exemple.fr/a/2"})
        self.client.post(self.annonce, {"action": "suspendre", "motif": "Offre en cours"})
        page = self.client.get(self.annonce)
        self.assertContains(page, "suspendue mais se lit encore sur 1 site")
        self.assertContains(page, "C’est enlevé")
        self.client.post(self.annonce, {"action": "retirer_parution", "parution": fiche.parutions.get().pk})
        self.assertFalse(Tache.objects.filter(maison=self.maison, titre=annonces.A_ENLEVER, faite_le__isnull=True).exists())
        self.client.post(self.annonce, {"action": "en_ligne"})
        # Le DPE retiré alors qu'elle est en ligne : ni nouvel accord, ni nouvelle parution sans lui.
        self.maison.refresh_from_db()
        with self.captureOnCommitCallbacks(execute=True):
            pieces.retirer(self.maison, "dpe", self.titulaire)
        fiche.refresh_from_db()
        self.assertFalse(annonces.accord_valable(fiche))
        self.assertContains(self.client.post(self.accord, {"action": "accord", "comment": "par SMS"}), "les diagnostics de l’annonce")
        self.assertContains(self.client.post(self.annonce, {"action": "parution", "site": "Autre"}), "a changé depuis l’accord")
        page = self.client.get(self.annonce)
        self.assertContains(page, "Copier les mentions")
        self.assertNotContains(page, "Copier le titre")
        # Retirée pendant le mandat, elle peut se préparer de nouveau ; tout est à revalider.
        self.client.post(self.annonce, {"action": "retirer", "motif": "Erreur"})
        self.assertContains(self.client.get(self.annonce), "Préparer de nouveau l’annonce")
        self.client.post(self.annonce, {"action": "rouvrir"})
        fiche.refresh_from_db()
        self.assertEqual((fiche.etat, fiche.validee_par_le_vendeur_le, fiche.en_ligne_le), (Annonce.Etat.PREPARATION, None, None))

    def test_ce_que_la_troisieme_relecture_de_l_annonce_a_trouve(self):
        from agence import annonces
        from agence.models import Annonce, Tache
        fiche = self._pret()
        autre = {"titre": "Maison familiale avec jardin à Éguilles", "texte": self.TEXTE + " Vue dégagée."}
        # Envoyée puis modifiée avant sa réponse : ce qu'il a reçu n'est plus l'annonce, l'envoi est à refaire.
        self.client.post(self.accord, {"action": "envoyee"})
        self.assertContains(self.client.post(self.accord, {"action": "envoyee"}), "déjà noté")
        self.client.post(self.texte, autre)
        fiche.refresh_from_db()
        self.assertIsNone(fiche.envoyee_au_vendeur_le)
        page = self.client.get(self.accord)
        self.assertContains(page, "Lui envoyer l’annonce")
        self.assertNotContains(page, "Le vendeur est d’accord")
        # Un second « C'est envoyé » ne réécrit pas ce qu'il a lu de la suite, même si un acheteur s'inscrit entre-temps.
        self.client.post(self.accord, {"action": "envoyee"})
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        self._acheteur()
        self.assertContains(self.client.post(self.accord, {"action": "envoyee"}), "déjà")
        self.assertContains(self.client.post(self.accord, {"action": "accord", "comment": "encore"}), "déjà donné son accord")
        fiche.refresh_from_db()
        self.assertIs(fiche.avec_avant_premiere, False)
        # Une annonce d'avant ce suivi (rien de gardé) : les acheteurs inscrits décident, l'écran ne prétend rien.
        Annonce.objects.filter(pk=fiche.pk).update(avec_avant_premiere=None)
        self.assertContains(self.client.get(self.annonce), "Lancer l’avant-première")
        Annonce.objects.filter(pk=fiche.pk).update(avec_avant_premiere=False)
        # En ligne, parue, suspendue puis remise en ligne sans rien enlever : plus de tâche « enlever ».
        self.client.post(self.annonce, {"action": "en_ligne"})
        self.client.post(self.annonce, {"action": "parution", "site": "Portail", "lien": "https://exemple.fr/a/3"})
        self.client.post(self.annonce, {"action": "suspendre", "motif": "Offre en cours"})
        a_enlever = Tache.objects.filter(maison=self.maison, titre=annonces.A_ENLEVER, faite_le__isnull=True)
        self.assertEqual(a_enlever.count(), 1)
        self.client.post(self.annonce, {"action": "en_ligne"})
        self.assertEqual(a_enlever.count(), 0)
        # Suspendue puis modifiée : le message dit vrai selon qu'un site la montre encore ou non.
        self.client.post(self.annonce, {"action": "suspendre", "motif": "Offre en cours"})
        self.client.post(self.texte, dict(autre, texte=self.TEXTE + " Portail électrique."))
        fiche.refresh_from_db()
        self.assertIn("les sites gardent l’ancienne", annonces.message_d_accord(fiche))
        self.client.post(self.annonce, {"action": "retirer_parution", "parution": fiche.parutions.get().pk})
        self.assertIn("visible sur aucun site : elle ne repartira qu’une fois votre accord donné", annonces.message_d_accord(fiche))
        # Retirée alors qu'un site la montre encore : elle ne se rouvre pas avant d'en être enlevée.
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        self.client.post(self.annonce, {"action": "en_ligne"})
        self.client.post(self.annonce, {"action": "parution", "site": "Portail", "lien": "https://exemple.fr/a/3"})
        self.client.post(self.annonce, {"action": "retirer", "motif": "Erreur"})
        self.assertNotContains(self.client.get(self.annonce), "Préparer de nouveau")
        self.assertContains(self.client.post(self.annonce, {"action": "rouvrir"}), "encore sur un site")

    def test_annonce_modifiee_pendant_l_avant_premiere(self):
        from agence import annonces, pieces
        fiche = self._pret()
        self._acheteur()
        self.client.post(self.accord, {"action": "envoyee"})
        self.client.post(self.accord, {"action": "accord", "comment": "par SMS"})
        self.client.post(self.annonce, {"action": "avant_premiere"})
        self.client.post(self.texte, {"titre": "Maison familiale avec jardin à Éguilles", "texte": self.TEXTE + " Vue dégagée."})
        fiche.refresh_from_db()
        message = annonces.message_d_accord(fiche)
        self.assertIn("Elle n’est visible sur aucun site", message)
        self.assertIn("reste prévue le " + pieces._jour_long(annonces.fin_de_l_avant_premiere(fiche)), message)
        self.assertNotIn("les sites gardent l’ancienne", message)
        self.assertContains(self.client.get(self.annonce), "ne sera mise en ligne qu’après son nouvel accord")
        self.assertEqual(annonces.message_en_ligne(fiche), "")

    def test_cloisonnement_de_l_annonce(self):
        self._pret()
        adresses = [self.annonce, self.photos, self.texte, self.chiffres, self.accord,
                    reverse("annonce_apercu", args=[self.maison.pk]), reverse("annonce_photo", args=[self.maison.pk, 1]),
                    reverse("annonce_photos_zip", args=[self.maison.pk])]
        self.client.force_login(self.nego)
        for adresse in adresses:
            self.assertEqual(self.client.get(adresse).status_code, 404, adresse)
        self.client.force_login(self.client_final)
        for adresse in adresses:
            self.assertEqual(self.client.get(adresse).status_code, 403, adresse)
        self.client.logout()
        self.assertEqual(self.client.get(adresses[6]).status_code, 302)


def mock_diagnostics(prets):
    from unittest import mock
    return mock.patch("agence.visites.diagnostics_prets", return_value=prets)


class AcheteursEtVisites(PiecesEtDiagnostics):
    """Qui prévenir pour une maison, programmer une visite, et ce qui se dit au vendeur et au visiteur."""

    TEXTE = AnnonceDeLaMaison.TEXTE
    _photo = AnnonceDeLaMaison._photo
    _pret = AnnonceDeLaMaison._pret

    def setUp(self):
        super().setUp()
        for nom in ("photos", "texte", "chiffres"):
            setattr(self, nom, reverse(f"annonce_{nom}", args=[self.maison.pk]))
        self.acheteurs = reverse("acheteurs", args=[self.maison.pk])
        self.nouvelle = reverse("nouvelle_visite")
        self.personne.civilite = "Madame"
        self.personne.save()

    def _en_ligne(self):
        from agence import annonces
        fiche = self._pret()
        annonces.noter_l_envoi(fiche, self.titulaire)
        annonces.noter_l_accord(fiche, self.titulaire, "par SMS")
        annonces.mettre_en_ligne(fiche, self.titulaire)
        fiche.refresh_from_db()
        return fiche

    def _acheteur(self, nom="Jourdan", budget=950000, communes="Éguilles, Ventabren", responsable=None, **plus):
        from agence.models import Recherche
        personne = Personne.objects.create(nom=nom, prenom="Marc", civilite="Monsieur", telephone="06 39 98 00 55",
                                           responsable=responsable or self.titulaire)
        return Recherche.objects.create(personne=personne, budget_max=budget, communes=communes, **plus)

    def _dans(self, jours=2, heure_=10):
        quand = (timezone.localtime() + timedelta(days=jours)).replace(hour=heure_, minute=0, second=0, microsecond=0)
        return quand

    def _visite(self, personne, quand=None):
        from agence import visites
        return visites.programmer(self.maison, personne, quand or self._dans(), self.titulaire)

    def _passee(self, personne, jours=1, **champs):
        visite = Visite.objects.create(maison=self.maison, responsable=self.titulaire,
                                       creneau=timezone.now() - timedelta(days=jours), **champs)
        visite.visiteurs.set([personne])
        return visite

    def test_une_maison_ne_se_visite_qu_avec_une_annonce_validee(self):
        from agence import visites
        acheteur = self._acheteur().personne
        self._pret()
        with self.assertRaises(ValidationError):
            visites.programmer(self.maison, acheteur, self._dans(), self.titulaire)
        self.assertContains(self.client.get(self.acheteurs), "ne se visite pas encore")
        page = self.client.get(self.nouvelle, {"maison": self.maison.pk})
        self.assertContains(page, "ne se visite pas encore")
        self.assertNotContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), self.acheteurs)
        reponse = self.client.post(self.nouvelle, {"maison": self.maison.pk, "personne": acheteur.pk,
                                                   "quand": self._dans().strftime("%Y-%m-%dT%H:%M")})
        self.assertEqual((reponse.status_code, Visite.objects.count()), (200, 0))

    def test_programmer_pour_une_nouvelle_personne_puis_tout_dire(self):
        self._en_ligne()
        quand = self._dans().strftime("%Y-%m-%dT%H:%M")
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), self.acheteurs)
        self.assertContains(self.client.post(self.nouvelle, {"maison": self.maison.pk, "quand": quand}), "son nom et son téléphone")
        reponse = self.client.post(self.nouvelle, {"maison": self.maison.pk, "prenom": "Lucie", "nom": "Vidal",
                                                   "telephone": "06 39 98 00 71", "quand": quand})
        self.assertContains(reponse, "Madame ou Monsieur")  # sans civilité, pas de message correct
        reponse = self.client.post(self.nouvelle, {"maison": self.maison.pk, "prenom": "Lucie", "nom": "Vidal",
                                                   "civilite": "Madame", "telephone": "06 39 98 00 71", "quand": quand,
                                                   "accompagne": "Paul Vidal"})
        visite = Visite.objects.get()
        self.assertEqual(visite.accompagne, "Paul Vidal")
        self.assertRedirects(reponse, reverse("visite", args=[visite.pk]))
        lucie = Personne.objects.get(nom="Vidal")
        self.assertEqual(list(visite.visiteurs.all()), [lucie])
        demande = Demande.objects.get(personne=lucie)
        self.assertIsNotNone(demande.traitee_le)  # la demande a sa réponse : plus de rappel à faire
        self.assertFalse(Tache.objects.filter(demande=demande, faite_le__isnull=True).exists())
        # Le même moment ne se prend pas deux fois, ni la nuit, ni dans le passé.
        autre = self._acheteur().personne
        for moment, phrase in ((quand, "laissez une heure"), (self._dans(3, 22).strftime("%Y-%m-%dT%H:%M"), "entre 8 h et 20 h"),
                               ("2020-01-06T10:00", "déjà passé")):
            page = self.client.post(self.nouvelle, {"maison": self.maison.pk, "personne": autre.pk, "quand": moment})
            self.assertContains(page, phrase)
        self.assertEqual(Visite.objects.count(), 1)
        # La liste du jour le rappelle tant que le vendeur et le visiteur ne sont pas prévenus.
        fiche = reverse("visite", args=[visite.pk])
        # D'abord l'accord du vendeur : tant qu'il n'a pas dit oui, l'écran ne donne pas le message au visiteur.
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Vendeur à prévenir")
        page = self.client.get(fiche)
        self.assertContains(page, "Au vendeur : demander son accord")
        self.assertNotContains(page, "Au visiteur : confirmer le rendez-vous")
        self.client.post(fiche, {"action": "vendeur"})
        page = self.client.get(fiche)
        self.assertContains(page, "Le vendeur est d’accord")
        self.assertNotContains(page, "Au visiteur : confirmer le rendez-vous")
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Accord du vendeur")  # il a un jour pour répondre
        Visite.objects.filter(pk=visite.pk).update(vendeur_prevenu_le=timezone.now() - timedelta(days=1, minutes=1))
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Accord du vendeur à obtenir")
        self.client.post(fiche, {"action": "accord"})
        # Un seul message au visiteur : le rendez-vous et la reconnaissance de visite à approuver.
        page = self.client.get(fiche)
        self.assertContains(page, "Au visiteur : rendez‑vous à approuver")
        self.assertContains(page, "accompagnée de Paul Vidal, reconnais visiter")
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Visiteur à prévenir")
        self.client.post(fiche, {"action": "visiteur"})
        visite.refresh_from_db()
        self.assertTrue(visite.vendeur_d_accord_le and visite.visiteur_prevenu_le and not visite.confirmee_le)
        self.assertIn("Lucie Vidal", visite.bon_texte)  # le texte parti est gardé dès l'envoi
        # Sa réponse « Lu et approuvé » confirme sa venue et approuve la reconnaissance, d'un seul geste.
        self.assertContains(self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": " "}), "mot pour mot")
        # Si la fiche change entre l'envoi et la réponse, ce qu'il a lu n'est plus le texte du jour : on renvoie.
        Personne.objects.filter(pk=lucie.pk).update(nom="Autre")
        self.assertContains(self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "Lu et approuvé"}),
                            "La fiche a changé depuis l’envoi")
        Personne.objects.filter(pk=lucie.pk).update(nom="Vidal")
        self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "Lu et approuvé"})
        visite.refresh_from_db()
        self.assertEqual((visite.bon_comment, visite.bon_reponse), ("par SMS", "Lu et approuvé"))
        self.assertIsNotNone(visite.confirmee_le)
        # L'approbation ne se remplace pas, et le texte gardé est celui qui est parti.
        Personne.objects.filter(pk=lucie.pk).update(nom="Autre")
        self.assertContains(self.client.post(fiche, {"action": "bon", "comment": "par courriel", "reponse": "oui"}),
                            "ne se remplace pas")
        visite.refresh_from_db()
        self.assertEqual(visite.bon_comment, "par SMS")
        self.assertIn("Lucie Vidal", visite.bon_texte)
        # Le vendeur apprend que c'est confirmé ; ensuite tout est prêt.
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Confirmation à dire au vendeur")
        self.assertContains(self.client.get(fiche), "Les visiteurs ont confirmé : je serai chez vous")
        self.client.post(fiche, {"action": "vendeur_confirme"})
        self.assertContains(self.client.get(fiche), "Tout est prêt pour la visite")
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Confirmation à dire")

    def test_rien_ne_part_au_visiteur_sans_l_accord_du_vendeur(self):
        """L'ordre est tenu par la règle, pas seulement par l'écran : un envoi forcé est refusé."""
        self._en_ligne()
        visite = self._visite(self._acheteur().personne)
        fiche = reverse("visite", args=[visite.pk])
        for geste in ("visiteur", "confirmer", "bon_envoye"):
            self.assertContains(self.client.post(fiche, {"action": geste}), "Attendez l’accord du vendeur")
        self.assertContains(self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "oui"}),
                            "Attendez l’accord du vendeur")
        visite.refresh_from_db()
        self.assertEqual((visite.visiteur_prevenu_le, visite.confirmee_le, visite.bon_de_visite_signe_le), (None,) * 3)

    def test_une_maison_retiree_bloque_ses_visites(self):
        from agence import annonces, visites
        fiche_annonce = self._en_ligne()
        visite = self._visite(self._acheteur().personne)
        annonces.retirer(fiche_annonce, self.titulaire, "Le vendeur fait une pause")
        fiche = reverse("visite", args=[visite.pk])
        page = self.client.post(fiche, {"action": "vendeur"})
        self.assertContains(page, "annulez cette visite")
        self.assertNotContains(self.client.get(fiche), "Tout est prêt")
        with self.assertRaises(ValidationError):
            visites.deplacer(visite, self.titulaire, self._dans(5))
        self.assertContains(self.client.get(reverse("aujourd_hui")), "À annuler : la maison ne se visite plus")

    def test_le_rappel_de_la_veille(self):
        from agence import visites
        self._en_ligne()
        visite = self._visite(self._acheteur().personne, self._dans(1, 15))
        for geste in ("vendeur", "accord", "visiteur", "confirmer", "vendeur_confirme"):
            visites.noter(visite, self.titulaire, geste)
        visite.refresh_from_db()
        self.assertFalse(visites.rappel_a_faire(visite))  # confirmée aujourd'hui : inutile de rappeler
        Visite.objects.filter(pk=visite.pk).update(confirmee_le=timezone.now() - timedelta(days=2))
        visite.refresh_from_db()
        self.assertTrue(visites.rappel_a_faire(visite))
        fiche = reverse("visite", args=[visite.pk])
        self.client.post(fiche, {"action": "bon", "comment": "sur place", "reponse": "Lu et approuvé"})
        self.assertContains(self.client.get(fiche), "Rappel au visiteur")
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Rappel de la veille")
        self.client.post(fiche, {"action": "rappel"})
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Rappel de la veille")

    def test_chacun_ne_lit_que_ce_qui_le_regarde(self):
        """Le vendeur ne lit pas le nom du visiteur ; le visiteur ne lit pas celui du vendeur ; la proposition tait l'adresse."""
        from agence import visites
        self._en_ligne()
        recherche = self._acheteur()
        acheteur = recherche.personne
        visite = self._visite(acheteur)
        au_vendeur = visites.message_au_vendeur(visite, self.titulaire)
        au_visiteur = visites.message_au_visiteur(visite, self.titulaire)
        self.assertIn("Bonjour Madame Durand,", au_vendeur)
        self.assertIn("Ce moment vous convient-il ?", au_vendeur)
        self.assertIn("je ne confirme rien aux visiteurs avant votre accord", au_vendeur)
        for interdit in ("Jourdan", "Marc", "06 39 98 00 55"):
            self.assertNotIn(interdit, au_vendeur)
        self.assertIn("Bonjour Monsieur Jourdan,", au_visiteur)
        self.assertIn("12 chemin des Oliviers", au_visiteur)
        self.assertIn("ce qui vous fait hésiter et si vous pensez donner suite, sans votre nom", au_visiteur)
        self.assertIn("Reconnaissance de visite\nJe soussigné Marc Jourdan", au_visiteur)
        self.assertLess(au_visiteur.index("En cas d’empêchement"), au_visiteur.index("Reconnaissance de visite\n"))  # ce qui s'approuve vient en dernier
        for interdit in ("Durand", "Anne", "06 39 98 00 01"):
            self.assertNotIn(interdit, au_visiteur)
        proposition = visites.message_de_proposition(self.maison, acheteur, self.titulaire)
        self.assertIn("895\u202f000 €", proposition)
        self.assertIn("répondez STOP", proposition)
        for interdit in ("chemin des Oliviers", "Durand"):
            self.assertNotIn(interdit, proposition)
        # Après la visite : le retour au vendeur reprend ce qui est écrit pour lui, jamais la note de l'agence.
        Visite.objects.filter(pk=visite.pk).update(creneau=timezone.now() - timedelta(hours=3))
        fiche, retour = reverse("visite", args=[visite.pk]), reverse("retour_de_visite", args=[visite.pk])
        self.assertContains(self.client.post(retour, {"retour": "Ont aimé le jardin."}), "Choisissez la suite")
        donnees = {"retour": "Ont aimé le jardin.", "note_interne": "Budget serré, à vérifier.",
                   "interet": "fort", "avis_prix": "cher", "suite": "seconde_visite", "freins": ["prix", "travaux"],
                   "quand": self._dans().strftime("%Y-%m-%dT%H:%M")}
        # Le vendeur ne doit lire ni le nom ni le téléphone du visiteur, même par mégarde ; un rappel passé est refusé.
        self.assertContains(self.client.post(retour, {**donnees, "retour": "M. Jourdan a adoré."}), "retirez « Jourdan »")
        self.assertContains(self.client.post(retour, {**donnees, "retour": "Joignable au 06.39.98.00.55."}), "téléphone du visiteur")
        self.assertContains(self.client.post(retour, {**donnees, "quand": "2000-01-03T10:00"}), "déjà passée")
        self.assertContains(self.client.post(retour, {**donnees, "suite": "sans_suite", "freins": []}), "Cochez ce qui a freiné")
        self.client.post(retour, donnees)
        self.assertEqual(Tache.objects.filter(titre__startswith="Rappeler Marc Jourdan pour une seconde").count(), 1)
        visite.refresh_from_db()
        du_retour, merci = visites.message_du_retour(visite, self.titulaire), visites.message_de_merci(visite, self.titulaire)
        self.assertIn("Ont aimé le jardin.", du_retour)
        self.assertNotIn("compte rendu", du_retour)  # rien n'est promis qui n'existe pas encore
        self.assertIn("Ils sont très intéressés et trouvent le prix élevé. Ce qui les fait hésiter : le prix et les travaux. Ils souhaitent revenir", du_retour)
        self.assertIn("je vous propose le moment avant de le leur confirmer", du_retour)
        for interdit in ("Jourdan", "Budget serré"):
            self.assertNotIn(interdit, du_retour)
        self.assertIn("une attestation de votre banque", merci)
        self.assertNotIn("Durand", merci)
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Retour à envoyer au vendeur")
        self.client.post(fiche, {"action": "retour"})
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Retour à envoyer au vendeur")
        # Le retour ne se réécrit plus une fois envoyé au vendeur ; un intérêt inventé est refusé.
        self.client.post(retour, {"retour": "Tout autre chose.", "interet": "fort", "suite": "sans_suite", "freins": ["prix"]})
        visite.refresh_from_db()
        self.assertEqual((visite.retour, visite.suite), ("Ont aimé le jardin.", "seconde_visite"))
        # La reconnaissance de visite oubliée se rattrape après coup, et l'écran le dit.
        self.assertContains(self.client.get(fiche), "n’a pas été approuvée avant la visite")
        self.assertContains(self.client.post(fiche, {"action": "bon", "comment": "", "reponse": "ok"}), "Indiquez comment")
        # Ce qui s'approuve par message, c'est le texte parti : sans envoi noté, pas d'approbation par SMS.
        self.assertContains(self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "Lu et approuvé"}),
                            "Notez d’abord que la reconnaissance de visite est partie")
        self.client.post(fiche, {"action": "bon_envoye"})
        self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "Lu et approuvé"})
        visite.refresh_from_db()
        self.assertEqual((visite.bon_comment, visite.bon_de_visite_signe_le is None), ("par SMS", False))
        self.assertIn("reconnais avoir visité", visite.bon_texte)  # la visite a eu lieu : le texte le dit

    def test_le_retour_ne_se_reecrit_plus_apres_le_merci(self):
        """Le visiteur a lu la date de son rappel : on ne la lui retire pas dans son dos."""
        from agence import visites
        self._en_ligne()
        visite = self._passee(self._acheteur().personne)
        retour = reverse("retour_de_visite", args=[visite.pk])
        self.client.post(retour, {"retour": "Bien.", "suite": "relance", "quand": self._dans().strftime("%Y-%m-%dT%H:%M")})
        self.client.post(reverse("visite", args=[visite.pk]), {"action": "merci"})
        self.assertContains(self.client.post(retour, {"retour": "Non.", "suite": "sans_suite", "freins": ["prix"]}),
                            "ne se réécrit plus")
        visite.refresh_from_db()
        self.assertEqual((visite.suite, Tache.objects.filter(titre__startswith="Rappeler Marc Jourdan").count()), ("relance", 1))

    def test_deplacer_puis_annuler_et_le_dire(self):
        from agence import visites
        self._en_ligne()
        acheteur = self._acheteur().personne
        visite = self._visite(acheteur)
        fiche, modifier = reverse("visite", args=[visite.pk]), reverse("modifier_visite", args=[visite.pk])
        # Report quand seul le vendeur savait : lui lit « déplacée », le visiteur recevra une confirmation ordinaire.
        self.client.post(fiche, {"action": "vendeur"})
        premier = visite.creneau
        self.client.post(modifier, {"action": "deplacer", "qui": "agence", "quand": self._dans(3, 15).strftime("%Y-%m-%dT%H:%M")})
        visite.refresh_from_db()
        self.assertIn("je dois déplacer la visite", visites.message_au_vendeur(visite, self.titulaire))
        self.assertIn("Je vous confirme la visite", visites.message_au_visiteur(visite, self.titulaire))
        self.assertNotIn("déplacée", visites.message_au_visiteur(visite, self.titulaire))
        # Le vendeur accepte le deuxième moment ; le visiteur n'en sait encore rien. Nouveau report :
        # le vendeur lit le moment qu'il a accepté, pas le tout premier.
        for geste in ("vendeur", "accord"):
            self.client.post(fiche, {"action": geste})
        visite.refresh_from_db()
        deuxieme = visite.creneau
        self.client.post(modifier, {"action": "deplacer", "qui": "agence", "quand": self._dans(4, 15).strftime("%Y-%m-%dT%H:%M")})
        visite.refresh_from_db()
        au_vendeur = visites.message_au_vendeur(visite, self.titulaire)
        self.assertIn(visites._moment(deuxieme), au_vendeur)
        self.assertNotIn(visites._moment(premier), au_vendeur)
        for geste in ("vendeur", "accord", "visiteur"):
            self.client.post(fiche, {"action": geste})
        self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "Lu et approuvé"})
        troisieme = Visite.objects.get(pk=visite.pk).creneau
        self.client.post(modifier, {"action": "deplacer", "qui": "agence", "quand": self._dans(5, 15).strftime("%Y-%m-%dT%H:%M")})
        visite.refresh_from_db()
        self.assertEqual((visite.confirmee_le, visite.vendeur_prevenu_le, visite.vendeur_d_accord_le,
                          visite.visiteur_prevenu_le), (None, None, None, None))
        self.assertIsNone(visite.bon_de_visite_signe_le)  # elle portait l'ancien jour : à refaire approuver
        self.assertTrue(Journal.objects.filter(action="reconnaissance de visite à refaire").exists())
        self.assertIn("Pardon pour ce changement", visites.message_au_vendeur(visite, self.titulaire))
        au_visiteur = visites.message_au_visiteur(visite, self.titulaire)
        self.assertIn("Pardon pour ce changement", au_visiteur)
        self.assertIn("avec le nouveau jour", au_visiteur)
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Vendeur à prévenir")
        # Annulée juste après un report, avant d'avoir redit quoi que ce soit : les deux savaient, il faut le leur dire,
        # avec le moment que chacun connaissait ; la nouvelle date promise a sa tâche.
        copie = Visite.objects.get(pk=visite.pk)
        visites.annuler(copie, self.titulaire, "agence", "Empêchement")
        copie.refresh_from_db()
        self.assertEqual(visites.annulation_a_dire(copie), ["vendeur", "visiteur"])
        self.assertIn(visites._moment(troisieme), visites.message_au_visiteur(copie, self.titulaire))
        self.assertIn("de mon fait", visites.message_au_visiteur(copie, self.titulaire))
        self.assertIn("Je vous propose une nouvelle date d’ici", visites.message_au_vendeur(copie, self.titulaire))
        self.assertEqual(Tache.objects.filter(titre__startswith="Visite annulée", pour_le=copie.rappel_le).count(), 1)
        Tache.objects.filter(titre__startswith="Visite annulée").delete()
        Visite.objects.filter(pk=visite.pk).update(annulee_le=None, annulee_par="", motif_annulation="",
                                                   annulation_dite_le=None, rappel_le=None)
        visite.refresh_from_db()
        for geste in ("vendeur", "accord", "visiteur"):
            self.client.post(fiche, {"action": geste})
        visite.refresh_from_db()
        self.assertIsNone(visites._ancien(visite, "vendeur"))
        # Le visiteur annule : le vendeur, qui était prévenu, doit le savoir ; le visiteur n'a rien à recevoir.
        self.assertContains(self.client.post(modifier, {"action": "annuler", "par": ""}), "Indiquez qui annule")
        self.client.post(modifier, {"action": "annuler", "par": "visiteur", "motif": "Sa mère est à l’hôpital"})
        visite.refresh_from_db()
        self.assertEqual(visite.motif_annulation, "")  # une liste fermée : rien de personnel n'est gardé
        self.assertEqual(visites.annulation_a_dire(visite), ["vendeur"])
        self.assertIn("n’aura pas lieu", visites.message_au_vendeur(visite, self.titulaire))
        self.assertIn("Je vous écris d’ici", visites.message_au_vendeur(visite, self.titulaire))
        self.assertIn("je vous propose le moment avant de le leur confirmer", visites.message_au_vendeur(visite, self.titulaire))
        self.assertEqual(visites.message_au_visiteur(visite, self.titulaire), "")
        # « A trouvé ailleurs » : aucune nouvelle date n'est promise, et aucune tâche n'est créée pour rien.
        ailleurs = Visite.objects.get(pk=visite.pk)
        ailleurs.motif_annulation, ailleurs.rappel_le = "A trouvé ailleurs", None
        self.assertNotIn("autre date", visites.message_au_vendeur(ailleurs, self.titulaire))
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Annulée : vendeur à prévenir")
        page = self.client.get(fiche)
        self.assertContains(page, "Au vendeur : la visite n’a pas lieu")
        self.assertNotContains(page, "Au visiteur : la visite n’a pas lieu")
        self.client.post(fiche, {"action": "annulation"})
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Annulée")
        # Une visite annulée avant que quiconque soit prévenu ne demande rien.
        autre = self._visite(acheteur, self._dans(6))
        visites.annuler(autre, self.titulaire, "agence", "Erreur de saisie")
        self.assertEqual(visites.annulation_a_dire(autre), [])
        # Le visiteur ne vient pas : le vendeur le lit au passé, et l'agent peut encore le noter après l'heure.
        tierce = self._visite(acheteur, self._dans(7))
        for geste in ("vendeur", "accord", "visiteur", "confirmer"):
            visites.noter(tierce, self.titulaire, geste)
        Tache.objects.filter(titre__startswith="Visite annulée").delete()
        Visite.objects.filter(pk=tierce.pk).update(creneau=timezone.now() - timedelta(hours=2))
        self.client.post(reverse("modifier_visite", args=[tierce.pk]),
                         {"action": "annuler", "par": "visiteur", "motif": "N’est pas venu"})
        tierce.refresh_from_db()
        au_vendeur = visites.message_au_vendeur(tierce, self.titulaire)
        self.assertIn("n’a pas eu lieu : les visiteurs ne sont pas venus, et je regrette de vous avoir dérangé", au_vendeur)
        self.assertEqual(tierce.motif_annulation, "N’est pas venu")
        self.assertContains(self.client.get(reverse("fiche_personne", args=[acheteur.pk])), "N’est pas venu à la visite")
        self.assertNotIn("n’aura pas lieu", au_vendeur)

    # Troisième tour : ce qui est écrit à chacun est vrai, gardé et tenu.

    def _confirmee(self, personne, jours=2):
        from agence import visites
        visite = self._visite(personne, self._dans(jours))
        for geste in ("vendeur", "accord", "visiteur", "confirmer"):
            visites.noter(visite, self.titulaire, geste)
        visite.refresh_from_db()
        return visite

    def test_une_annulation_n_ecrit_que_ce_qui_est_vrai(self):
        from unittest import mock
        from agence import visites
        self._en_ligne()
        acheteur = self._acheteur().personne
        # Un motif qui ne va pas avec celui qui annule est refusé : il écrirait une phrase fausse.
        visite = self._confirmee(acheteur)
        for par, motif in (("visiteur", "Erreur de saisie"), ("visiteur", "Maison indisponible"), ("agence", "A trouvé ailleurs"),
                           ("vendeur", "A trouvé ailleurs"), ("visiteur", "N’est pas venu")):
            with self.assertRaises(ValidationError):
                visites.annuler(visite, self.titulaire, par, motif)
        page = self.client.get(reverse("modifier_visite", args=[visite.pk]))
        self.assertNotContains(page, 'value="visiteur" checked')  # personne n'est désigné d'office
        # Le vendeur annule : le visiteur ne lit ni raison ni date promise ; le vendeur lit ce qui est dit au visiteur.
        visites.annuler(visite, self.titulaire, "vendeur", "Empêchement")
        visite.refresh_from_db()
        au_visiteur, au_vendeur = (visites.message_au_visiteur(visite, self.titulaire),
                                   visites.message_au_vendeur(visite, self.titulaire))
        self.assertIn("car la maison n’est pas disponible ce jour-là. Je reviens vers vous dès que", au_visiteur)
        for faux in ("empêchement", "propriétaire", "Je vous rappelle d’ici"):
            self.assertNotIn(faux, au_visiteur)
        self.assertIn("que la maison n’est pas disponible ce jour-là, sans autre détail", au_vendeur)
        self.assertIn("je ne propose aucune date aux visiteurs avant", au_vendeur)
        self.assertIsNone(visite.rappel_le)
        self.assertEqual(Tache.objects.filter(titre__startswith="Visite annulée par le vendeur").count(), 1)
        # L'agence annule parce que la maison ne se visite plus : aucune date promise, aucune tâche, aucune relance offerte.
        autre = self._confirmee(acheteur, 4)
        Tache.objects.filter(titre__startswith="Visite annulée").delete()
        with mock.patch("agence.visites.annonce_visitable", return_value=(None, "L’annonce est retirée : cette maison ne se visite plus.")):
            visites.annuler(autre, self.titulaire, "agence", "Empêchement")
            autre.refresh_from_db()
            page = self.client.get(reverse("visite", args=[autre.pk]))
        self.assertEqual((autre.motif_annulation, autre.rappel_le), ("Maison indisponible", None))
        self.assertFalse(Tache.objects.filter(titre__startswith="Visite annulée").exists())
        self.assertNotContains(page, "Programmer une nouvelle visite")
        for texte in (visites.message_au_visiteur(autre, self.titulaire), visites.message_au_vendeur(autre, self.titulaire)):
            self.assertIn("plus proposée à la visite", texte)
            for faux in ("nouvelle date", "autre moment", "de mon fait", "Je vous rappelle"):
                self.assertNotIn(faux, texte)
        # « A trouvé ailleurs » : rien n'est promis, et le vendeur lit que cela ne change rien pour les autres visites.
        tierce = self._confirmee(acheteur, 6)
        visites.annuler(tierce, self.titulaire, "visiteur", "A trouvé ailleurs")
        tierce.refresh_from_db()
        self.assertIn("Cela ne change rien pour les autres visites", visites.message_au_vendeur(tierce, self.titulaire))
        self.assertIsNone(tierce.rappel_le)
        self.assertNotContains(self.client.get(reverse("visite", args=[tierce.pk])), "Programmer une nouvelle visite")

    def test_la_reconnaissance_approuvee_est_celle_qui_est_partie(self):
        from unittest import mock
        from agence import visites
        self._en_ligne()
        acheteur = self._acheteur().personne
        visite = self._visite(acheteur)
        fiche = reverse("visite", args=[visite.pk])
        for geste in ("vendeur", "accord", "confirmer"):  # il a confirmé de vive voix : rien n'est encore parti
            self.client.post(fiche, {"action": geste})
        self.client.post(fiche, {"action": "vendeur_confirme"})
        page = self.client.get(fiche)
        self.assertContains(page, 'value="bon_envoye"')
        self.assertContains(self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "Lu et approuvé"}),
                            "Notez d’abord que la reconnaissance de visite est partie")
        self.assertContains(self.client.post(fiche, {"action": "bon", "comment": "sur place", "reponse": "Lu et approuvé"}),
                            "se note le jour de la visite")
        self.client.post(fiche, {"action": "bon_envoye"})
        visite.refresh_from_db()
        parti = visite.bon_texte
        self.assertEqual((visite.connu_visiteur, bool(parti)), (visite.creneau, True))
        # La fiche change après l'envoi : l'approbation par SMS est refusée tant que le nouveau texte n'est pas reparti.
        Visite.objects.filter(pk=visite.pk).update(accompagne="Paul Martin")
        self.assertContains(self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "Lu et approuvé"}),
                            "La fiche a changé depuis l’envoi")
        Visite.objects.filter(pk=visite.pk).update(accompagne="")
        self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "Lu et approuvé"})
        visite.refresh_from_db()
        self.assertEqual((visite.bon_texte, visite.bon_comment), (parti, "par SMS"))
        # Sur une maison retirée, la reconnaissance ne part plus pour une visite à venir.
        autre = self._visite(self._acheteur(nom="Roux").personne, self._dans(5))
        for geste in ("vendeur", "accord"):
            visites.noter(autre, self.titulaire, geste)
        with mock.patch("agence.visites.annonce_visitable", return_value=(None, "L’annonce est retirée.")):
            with self.assertRaises(ValidationError):
                visites.noter(autre, self.titulaire, "bon_envoye")
        # Reconnaissance partie seule : le visiteur connaît le jour, une annulation est donc à lui dire.
        visites.noter(autre, self.titulaire, "bon_envoye")
        visites.annuler(Visite.objects.get(pk=autre.pk), self.titulaire, "agence", "Empêchement")
        self.assertIn("visiteur", visites.annulation_a_dire(Visite.objects.get(pk=autre.pk)))

    def test_les_diagnostics_ne_sont_attestes_que_s_ils_sont_remis(self):
        from agence import visites
        self._en_ligne()
        acheteur = self._acheteur().personne
        Personne.objects.filter(pk=acheteur.pk).update(courriel="marc@exemple.fr")
        visite = self._visite(acheteur)
        with mock_diagnostics(True):
            self.assertNotIn("J’ai reçu les diagnostics", visites.texte_du_bon(visite))
            self.assertIn("Je vous remets les diagnostics de la maison sur place", visites.message_au_visiteur(visite, self.titulaire))
            for geste in ("vendeur", "accord"):
                visites.noter(visite, self.titulaire, geste)
            page = self.client.get(reverse("visite", args=[visite.pk]))
            self.assertContains(page, "Le dossier est parti par courriel")
            self.client.post(reverse("visite", args=[visite.pk]), {"action": "diagnostics"})
            visite.refresh_from_db()
            self.assertIsNotNone(visite.diagnostics_remis_le)
            self.assertIn("J’ai reçu les diagnostics de la maison", visites.texte_du_bon(visite))
            self.assertIn("Je vous ai envoyé par courriel les diagnostics", visites.message_au_visiteur(visite, self.titulaire))
            # Seconde visite : attestés seulement si une visite d'avant les a remis.
            sans = self._acheteur(nom="Roux").personne
            self._passee(sans, retour="Bien", retour_saisi_le=timezone.now(), suite="seconde_visite")
            seconde = visites.programmer(self.maison, sans, self._dans(4), self.titulaire,
                                         derogation=visites.MOTIFS_DEROGATION[0])
            self.assertNotIn("J’ai reçu les diagnostics", visites.texte_du_bon(seconde))
        with mock_diagnostics(False):
            with self.assertRaises(ValidationError):
                visites.noter(self._visite(self._acheteur(nom="Brun").personne, self._dans(6)), self.titulaire, "diagnostics")

    def test_le_retour_ne_nomme_personne_meme_ecrit_autrement(self):
        from agence import visites
        visiteur = Personne.objects.create(nom="Bérenger", prenom="Marc", civilite="Monsieur", telephone="06 39 98 00 77",
                                           courriel="marc.berenger@exemple.fr", conjoint="Sophie Lemoine",
                                           responsable=self.titulaire)
        visite = self._passee(visiteur, accompagne="M. Durandal")
        for texte in ("M. Berenger a aimé.", "Mme BERENGER hésite.", "Les Bérengers reviennent.", "berenger rappelle.",
                      "M. Durandal trouve la toiture à refaire.", "Sa compagne Sophie Lemoine hésite.", "Marc a aimé.",
                      "Écrire à marc.berenger @exemple.fr", "Joindre au 06.39.98.00.77"):
            self.assertTrue(visites.alerte_du_retour(visite, texte), texte)
        for texte in ("Ils ont aimé le jardin et la lumière.", "Ils trouvent la toiture à refaire."):
            self.assertEqual(visites.alerte_du_retour(visite, texte), "", texte)
        court = Personne.objects.create(nom="Ly", prenom="An", responsable=self.titulaire)
        particule = Personne.objects.create(nom="de la Tour", prenom="Jean", responsable=self.titulaire)
        petit = Personne.objects.create(nom="Petit", prenom="Pierre", responsable=self.titulaire)
        self.assertTrue(visites.alerte_du_retour(self._passee(court), "M. Ly reviendra."))
        self.assertTrue(visites.alerte_du_retour(self._passee(particule), "Les Delatour reviennent."))
        self.assertTrue(visites.alerte_du_retour(self._passee(particule), "M. de la Tour hésite."))
        visite_petit = self._passee(petit)
        self.assertTrue(visites.alerte_du_retour(visite_petit, "M. Petit hésite."))
        self.assertEqual(visites.alerte_du_retour(visite_petit, "Le jardin est petit, les murs en pierre leur plaisent."), "")

    def test_le_texte_garde_est_celui_que_l_ecran_affichait(self):
        from agence import visites
        self._en_ligne()
        acheteur = self._acheteur().personne
        visite = self._visite(acheteur)
        fiche = reverse("visite", args=[visite.pk])
        # Un message au visiteur ne part qu'après le oui du vendeur : les diagnostics non plus.
        with mock_diagnostics(True), self.assertRaises(ValidationError):
            visites.noter(visite, self.titulaire, "diagnostics")
        for geste in ("vendeur", "accord"):
            visites.noter(visite, self.titulaire, geste)
        affiche = visites.empreinte(visite)
        Visite.objects.filter(pk=visite.pk).update(accompagne="Paul Vidal")  # la fiche change, l'écran est resté ouvert
        visite.refresh_from_db()
        self.assertContains(self.client.post(fiche, {"action": "visiteur", "empreinte": affiche}), "Le texte a changé")
        visite.refresh_from_db()
        self.assertIsNone(visite.visiteur_prevenu_le)
        self.client.post(fiche, {"action": "visiteur", "empreinte": visites.empreinte(visite)})
        visite.refresh_from_db()
        self.assertIn("Paul Vidal", visite.bon_texte)
        # Tant que la fiche ne change pas, le message relu est le texte gardé ; si elle change, il est à renvoyer.
        self.assertIn(visite.bon_texte, visites.message_du_bon(visite, self.titulaire))
        Visite.objects.filter(pk=visite.pk).update(accompagne="Luc Morel")
        visite.refresh_from_db()
        self.assertTrue(visites.bon_a_renvoyer(visite))
        self.assertIn("Paul Vidal", visite.bon_texte)
        self.assertContains(self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "Lu et approuvé"}),
                            "La fiche a changé depuis l’envoi")

    def test_une_adresse_mal_ecrite_ne_casse_aucun_ecran(self):
        self._en_ligne()
        for adresse in (self.nouvelle + "?maison=abc", self.nouvelle + "?personne=1x", self.nouvelle + "?maison=²",
                        reverse("aujourd_hui") + "?faite=²", reverse("nouvelle_tache") + "?maison=abc&personne=1x"):
            self.assertLess(self.client.get(adresse).status_code, 500, adresse)

    def test_les_reports_et_annulations_disent_la_meme_chose_aux_deux(self):
        from agence import visites
        self._en_ligne()
        acheteur = self._acheteur().personne
        # Le vendeur annule parce que la maison ne se visite plus : les deux lisent la même raison.
        visite = self._confirmee(acheteur)
        visites.annuler(visite, self.titulaire, "vendeur", "Maison indisponible")
        visite.refresh_from_db()
        for texte in (visites.message_au_visiteur(visite, self.titulaire), visites.message_au_vendeur(visite, self.titulaire)):
            self.assertIn("plus proposée à la visite pour le moment", texte)
        # Deux reports de suite demandés par deux personnes : le changement n'est attribué à personne.
        autre = self._confirmee(self._acheteur(nom="Morel").personne, 3)
        visites.deplacer(autre, self.titulaire, self._dans(4, 11), par="visiteur")
        visites.deplacer(autre, self.titulaire, self._dans(5, 11), par="vendeur")
        autre.refresh_from_db()
        self.assertEqual(autre.deplacee_par, "agence")
        self.assertNotIn("Comme vous me l’avez demandé", visites.message_au_vendeur(autre, self.titulaire))
        # Une durée que le vendeur connaît ne change pas en silence.
        troisieme = self._confirmee(self._acheteur(nom="Roche").personne, 6)
        with self.assertRaises(ValidationError):
            visites.deplacer(troisieme, self.titulaire, troisieme.creneau, par="agence", duree=90)

    def test_ce_que_le_visiteur_veut_taire_reste_a_l_agence(self):
        from agence import visites
        self._en_ligne()
        acheteur = self._acheteur().personne
        visite = self._passee(acheteur)
        retour = reverse("retour_de_visite", args=[visite.pk])
        donnees = {"interet": "moyen", "suite": "relance", "quand": self._dans(3).strftime("%Y-%m-%dT%H:%M")}
        # Le budget du visiteur ne part pas chez le vendeur, même écrit en toutes lettres dans le retour.
        self.assertContains(self.client.post(retour, {**donnees, "retour": "Leur budget est de 950 000 €."}),
                            "budget du visiteur")
        self.client.post(retour, {**donnees, "retour": "Ont aimé la lumière.", "a_taire": "Leur vente en cours à Lyon"})
        visite.refresh_from_db()
        self.assertEqual((visite.retour, visite.a_taire), ("Ont aimé la lumière.", "Leur vente en cours à Lyon"))
        self.assertNotIn("Lyon", visites.message_du_retour(visite, self.titulaire))
        self.assertContains(self.client.get(retour), "Leur vente en cours à Lyon")
        # Ce qui est promis au vendeur (« je vous écris ensuite ») a sa tâche.
        self.assertEqual(Tache.objects.filter(titre="Rappeler Marc Jourdan, puis l’écrire au vendeur").count(), 1)
        # Un retour déjà saisi qui nomme le visiteur ne part pas : le geste d'envoi relit le texte.
        Visite.objects.filter(pk=visite.pk).update(retour="M. Jourdan a aimé.")
        with self.assertRaises(ValidationError):
            visites.noter(visite, self.titulaire, "retour")

    def test_un_numero_connu_d_un_collegue_ne_dit_rien_et_ne_double_rien(self):
        self._en_ligne()
        Maison.objects.filter(pk=self.maison.pk).update(responsable=self.nego)
        secret = Personne.objects.create(nom="Secret", prenom="Paul", telephone="06 39 98 00 71", responsable=self.titulaire)
        self.client.force_login(self.nego)
        donnees = {"maison": self.maison.pk, "civilite": "Madame", "prenom": "Lucie", "nom": "Vidal",
                   "telephone": "06 39 98 00 71", "duree": "45"}
        page = self.client.post(self.nouvelle, {**donnees, "quand": self._dans(2).strftime("%Y-%m-%dT%H:%M")}, follow=True)
        self.assertNotContains(page, "Secret")
        premiere = Visite.objects.get()
        from agence import visites
        visites.annuler(premiere, self.nego, "agence", "Erreur de saisie")
        page = self.client.post(self.nouvelle, {**donnees, "quand": self._dans(3).strftime("%Y-%m-%dT%H:%M")}, follow=True)
        self.assertNotContains(page, "Secret")
        self.assertEqual(Personne.objects.filter(nom="Vidal").count(), 1)  # la seconde saisie retrouve sa propre fiche
        self.assertEqual(set(Visite.objects.values_list("visiteurs", flat=True)), {Personne.objects.get(nom="Vidal").pk})
        meme = Tache.objects.filter(titre__startswith="Même personne ?")
        self.assertEqual([t.responsable for t in meme], [self.titulaire])  # le titulaire seul l'apprend, une seule fois
        # Même règle à l'écran « Nouvelle demande » : ni le nom du collègue, ni sa fiche.
        page = self.client.post(reverse("nouvelle_demande"), {
            "nom": "Rose Vidal", "telephone": "06 39 98 00 71", "objet": "visite", "maison": self.maison.pk,
            "canal": "téléphone"}, follow=True)
        self.assertNotContains(page, "Secret")
        self.assertFalse(secret.demandes.exists())
        self.assertEqual(self.client.get(reverse("fiche_personne", args=[secret.pk])).status_code, 404)

    def test_une_fiche_sans_responsable_revient_a_celui_qui_la_travaille(self):
        from agence import parcours, visites
        self._en_ligne()
        libre = self._acheteur(nom="Ouverte").personne
        Personne.objects.filter(pk=libre.pk).update(responsable=None)
        libre.refresh_from_db()
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(reverse("fiche_personne", args=[libre.pk])).status_code, 200)
        visites.noter_le_financement(libre, self.titulaire, "pret", "30000", "Attestation Crédit Agricole")  # un petit apport passe
        libre.refresh_from_db()
        self.assertEqual((libre.responsable, visites.financement_de(libre).apport), (self.titulaire, 30000))
        self.assertEqual(self.client.get(reverse("fiche_personne", args=[libre.pk])).status_code, 404)
        # Une ligne de recherche ne montre à un négociateur que ses propres visites.
        autre = Personne.objects.create(nom="Passant", prenom="Zoé", telephone="06 39 98 00 99")
        self._passee(autre, interet="fort")
        self.assertNotIn("chemin des Oliviers", parcours.rattachement(autre, self.nego))
        self.assertIn("chemin des Oliviers", parcours.rattachement(autre, self.titulaire))

    def test_rien_d_enregistre_ne_depasse_la_place_prevue(self):
        from django.apps import apps
        from django.db import models as modeles
        from agence import parcours
        self._en_ligne()
        long = Personne.objects.create(prenom="P" * 80, nom="N" * 120, telephone="06 39 98 00 88", responsable=self.titulaire)
        for suite in ("rendez_vous", "relance"):
            tache = Tache.objects.create(titre="Rappeler", pour_le=timezone.now(), personne=long, genre="appel",
                                         responsable=self.titulaire)
            parcours.noter_appel_abouti(tache, self.titulaire, "note", suite, self._dans())
        parcours.recevoir_demande(nom="N" * 200, prenom="P" * 200, telephone="06 39 98 00 87", canal="téléphone",
                                  objet="visite", maison=self.maison, responsable=self.titulaire)
        page = self.client.post(reverse("modifier_personne", args=[long.pk]), {
            "nom": "Durand", "courriel": "a" * 300 + "@ex.fr"})
        self.assertContains(page, "254")
        trop = []
        for modele in apps.get_app_config("agence").get_models():
            champs = [c for c in modele._meta.fields if isinstance(c, modeles.CharField) and c.max_length]
            for objet in modele.objects.all():
                trop += [(modele.__name__, c.name) for c in champs if len(getattr(objet, c.attname) or "") > c.max_length]
        self.assertEqual(trop, [])

    def test_le_vendeur_relit_ses_consignes_et_une_date_vraie(self):
        from agence import visites
        self._en_ligne()
        Maison.objects.filter(pk=self.maison.pk).update(consignes_visite="clé chez la voisine, alarme coupée")
        acheteur = self._acheteur().personne
        visite = self._visite(acheteur)
        Visite.objects.filter(pk=visite.pk).update(accompagne="ses parents")
        visite.refresh_from_db()
        demande = visites.message_au_vendeur(visite, self.titulaire)
        self.assertIn("Des acheteurs souhaitent visiter", demande)  # jamais « deux personnes » : on ne sait pas
        promis = visites.pieces._jour_long(timezone.localdate(visites.jour_ouvre_suivant(visite.creneau)))
        self.assertIn(f"au plus tard {promis} au soir", demande)
        self.assertNotIn("le lundi pour une visite du samedi", demande)
        for geste in ("vendeur", "accord", "visiteur", "confirmer"):
            visites.noter(visite, self.titulaire, geste)
        visite.refresh_from_db()
        self.assertIn("j’ai bien noté : « clé chez la voisine, alarme coupée »", visites.message_de_confirmation(visite, self.titulaire))
        rappel = visites.messages_de_rappel(visite, self.titulaire)[0]
        self.assertIn("« clé chez la voisine, alarme coupée »", rappel)
        self.assertNotIn("retour", rappel)
        # Sans consigne notée, la confirmation pose la question ; une visite suivante la repose.
        Maison.objects.filter(pk=self.maison.pk).update(consignes_visite="")
        visite.refresh_from_db()
        self.assertIn("Serez-vous présent ?", visites.message_de_confirmation(visite, self.titulaire))
        suivante = self._visite(self._acheteur(nom="Roux").personne, self._dans(5))
        self.assertIn("Si vous vous absentez cette fois", visites.message_au_vendeur(suivante, self.titulaire))
        # Qui déplace est dit : le visiteur ne lit pas « pardon » pour un report qu'il a demandé.
        visites.deplacer(visite, self.titulaire, self._dans(3, 15), par="visiteur")
        visite.refresh_from_db()
        self.assertIn("Comme vous me l’avez demandé", visites.message_au_visiteur(visite, self.titulaire))
        self.assertIn("Les visiteurs me demandent de déplacer", visites.message_au_vendeur(visite, self.titulaire))
        with self.assertRaises(ValidationError):
            visites.deplacer(visite, self.titulaire, self._dans(4, 15))

    def test_un_rendez_vous_a_heure_fixe_avertit_sans_bloquer(self):
        self._en_ligne()
        acheteur = self._acheteur().personne
        quand = self._dans(2, 11)
        Tache.objects.create(titre="Rendez-vous d’estimation avec Hélène Fabregat", pour_le=quand - timedelta(hours=1),
                             genre="rendez_vous", responsable=self.titulaire)
        donnees = {"maison": self.maison.pk, "personne": acheteur.pk, "quand": quand.strftime("%Y-%m-%dT%H:%M"), "duree": "45"}
        self.assertContains(self.client.get(self.nouvelle + f"?maison={self.maison.pk}&personne={acheteur.pk}"),
                            '<i class="soude">Rendez-vous</i> d’estimation avec Hélène Fabregat')
        page = self.client.post(self.nouvelle, donnees)
        self.assertContains(page, "cette visite tombe trop près")
        self.assertContains(page, "Programmer quand même")
        self.assertEqual(Visite.objects.count(), 0)
        self.client.post(self.nouvelle, {**donnees, "malgre": "1"})
        self.assertEqual(Visite.objects.count(), 0)  # l'accord donné pour un moment ne vaut pas pour un autre
        self.client.post(self.nouvelle, {**donnees, "malgre": donnees["quand"]})
        visite = Visite.objects.get()
        self.assertContains(self.client.get(reverse("modifier_visite", args=[visite.pk])), "d’estimation avec Hélène Fabregat")

    def test_seconde_visite_apres_le_justificatif(self):
        from agence import visites
        self._en_ligne()
        acheteur = self._acheteur().personne
        self._passee(acheteur, retour="Bien", retour_saisi_le=timezone.now(), suite="seconde_visite")
        quand = self._dans().strftime("%Y-%m-%dT%H:%M")
        page = self.client.post(self.nouvelle, {"maison": self.maison.pk, "personne": acheteur.pk, "quand": quand})
        self.assertContains(page, "le justificatif de financement doit avoir été vu")
        self.assertEqual(Visite.objects.count(), 1)
        Financement.objects.create(personne=acheteur, type="pret", piece_type="Accord de banque",
                                   verifie_par=self.titulaire, verifie_le=timezone.now())
        self.client.post(self.nouvelle, {"maison": self.maison.pk, "personne": acheteur.pk, "quand": quand})
        seconde = Visite.objects.order_by("-pk").first()
        self.assertEqual(visites.rang(seconde), 2)
        self.assertIn("qui ont déjà vu votre maison souhaitent revenir", visites.message_au_vendeur(seconde, self.titulaire))
        self.assertContains(self.client.get(reverse("visite", args=[seconde.pk])), "Seconde visite")
        # Pas deux visites à venir pour la même personne dans la même maison.
        with self.assertRaises(ValidationError):
            self._visite(acheteur, self._dans(5))

    def test_passer_outre_le_justificatif_se_dit_et_se_garde(self):
        from agence import visites
        self._en_ligne()
        acheteur = self._acheteur().personne
        self._passee(acheteur, retour="Bien", retour_saisi_le=timezone.now(), suite="seconde_visite")
        donnees = {"maison": self.maison.pk, "personne": acheteur.pk, "quand": self._dans().strftime("%Y-%m-%dT%H:%M")}
        # Le choix est proposé d'emblée, en liste fermée : aucune remarque libre sur une personne.
        self.assertContains(self.client.get(self.nouvelle, donnees), "passer outre ?")
        self.assertContains(self.client.post(self.nouvelle, {**donnees, "derogation": "Il a l’air riche"}),
                            "choisissez pourquoi vous passez outre")
        self.client.post(self.nouvelle, {**donnees, "derogation": "Attestation promise sous quelques jours"})
        seconde = Visite.objects.order_by("-pk").first()
        self.assertEqual((seconde.derogation, seconde.duree), ("Attestation promise sous quelques jours", 90))
        self.assertContains(self.client.get(reverse("visite", args=[seconde.pk])), "Passé outre : Attestation promise")
        self.assertTrue(Journal.objects.filter(detail__contains="Attestation promise").exists())
        self.assertIn("une heure et demie", visites.message_au_vendeur(seconde, self.titulaire))
        # Une visite d'une heure et demie garde plus de temps : rien d'autre dans l'heure trois quarts.
        autre = self._acheteur(nom="Suivant").personne
        Personne.objects.filter(pk=autre.pk).update(telephone="06 39 98 00 66")
        with self.assertRaises(ValidationError):
            visites.programmer(self.maison, autre, seconde.creneau + timedelta(minutes=90), self.titulaire)
        visites.programmer(self.maison, autre, seconde.creneau + timedelta(minutes=105), self.titulaire)

    def test_un_telephone_connu_ne_montre_pas_la_fiche_d_un_collegue(self):
        """Un négociateur qui tape le téléphone d'un acheteur suivi par un collègue n'apprend rien et ne crée rien."""
        self._en_ligne()
        autre = self._acheteur(nom="Secret").personne
        self.client.force_login(self.nego)
        self.maison.responsable = self.nego
        self.maison.save()
        avant = (Personne.objects.count(), Demande.objects.count())
        page = self.client.post(self.nouvelle, {"maison": self.maison.pk, "nom": "Inconnu", "civilite": "Monsieur",
                                                "telephone": autre.telephone, "quand": self._dans(3).strftime("%Y-%m-%dT%H:%M")})
        # Rien n'est dit, rien n'est rattaché : une fiche à part, et le titulaire tranchera « même personne ? ».
        visite = Visite.objects.get()
        self.assertRedirects(page, reverse("visite", args=[visite.pk]))
        nouveau = visite.visiteurs.get()
        self.assertNotEqual(nouveau.pk, autre.pk)
        self.assertEqual((nouveau.nom, nouveau.responsable), ("Inconnu", self.nego))
        suite = self.client.get(reverse("visite", args=[visite.pk]))
        self.assertNotContains(suite, "Secret")
        self.assertNotContains(suite, "déjà celui")
        self.assertTrue(Tache.objects.filter(titre__startswith="Même personne ?", responsable=self.titulaire).exists())

    def test_une_fiche_ouverte_a_tous_ne_montre_pas_les_dossiers_des_autres(self):
        from agence.models import Echange
        self._en_ligne()
        libre = Personne.objects.create(nom="Libre", prenom="Paul", telephone="06 39 98 00 88")  # sans responsable
        self._passee(libre, retour="Vu.", retour_saisi_le=timezone.now(), suite="relance", note_interne="Note du titulaire")
        Echange.objects.create(personne=libre, maison=self.maison, auteur=self.titulaire, canal="note", texte="Confidence")
        self.maison.responsable = self.titulaire
        self.maison.save()
        Visite.objects.update(responsable=self.titulaire)
        self.client.force_login(self.nego)
        page = self.client.get(reverse("fiche_personne", args=[libre.pk]))
        self.assertEqual(page.status_code, 200)
        for cache in ("chemin des Oliviers", "Note du titulaire", "Confidence"):
            self.assertNotContains(page, cache)

    def test_des_adresses_trafiquees_ne_font_rien_planter(self):
        self._en_ligne()
        acheteur = self._acheteur().personne
        visite = self._visite(acheteur)
        for parametres in ({"maison": "²"}, {"personne": "１２"}, {"demande": "9" * 40}, {"maison": "-1"}):
            self.assertEqual(self.client.get(self.nouvelle, parametres).status_code, 200, parametres)
        for quand in ("0001-01-01T00:00", "9999-12-31T23:59", "n’importe quoi"):
            page = self.client.post(self.nouvelle, {"maison": self.maison.pk, "personne": acheteur.pk, "quand": quand})
            self.assertEqual(page.status_code, 200, quand)
        fiche = reverse("visite", args=[visite.pk])
        self.assertIn(self.client.post(fiche, {"action": "bon", "comment": "par SMS", "reponse": "oui\x00"}).status_code,
                      (200, 302))
        self.assertEqual(self.client.post(fiche, {"action": "inconnue"}).status_code, 302)
        # Des noms au maximum de leur longueur ne débordent pas des titres de tâches (PostgreSQL les refuserait).
        self.client.post(self.nouvelle, {"maison": self.maison.pk, "nom": "N" * 120, "prenom": "P" * 80, "civilite": "Madame",
                                         "telephone": "+33 6 12 34 56 78 poste 12345678",
                                         "quand": self._dans(6).strftime("%Y-%m-%dT%H:%M")})
        longue = Personne.objects.get(nom="N" * 120)
        self.assertLessEqual(len(longue.telephone_normalise), 20)
        self.assertTrue(all(len(t.titre) <= 200 for t in Tache.objects.all()))
        Visite.objects.filter(visiteurs=longue).delete()
        self.assertContains(self.client.post(self.nouvelle, {"maison": self.maison.pk, "nom": "Court", "civilite": "Madame",
                                                             "telephone": "abc", "quand": self._dans(6).strftime("%Y-%m-%dT%H:%M")}),
                            "paraît incomplet")
        # L'apport d'un financement : ni « ² », ni vingt chiffres ne font planter.
        for apport in ("²", "9" * 20):
            page = self.client.post(fiche, {"action": "financement", "type": "pret", "apport": apport})
            self.assertContains(page, "en chiffres seulement")
        self.client.post(fiche, {"action": "financement", "type": "pret", "apport": "250 000", "justificatif": "Attestation"})
        self.assertEqual(Financement.objects.get(personne=acheteur).apport, 250000)
        for quand in ("9999-12-31T23:59", "0001-01-01T00:00"):
            self.assertEqual(self.client.post(reverse("modifier_visite", args=[visite.pk]),
                                              {"action": "deplacer", "qui": "agence", "quand": quand}).status_code, 200)

    def test_proposer_la_maison_aux_acheteurs_inscrits(self):
        from agence import visites
        from agence.models import Accord, Rapprochement
        self._en_ligne()
        recherche = self._acheteur()
        self._acheteur(nom="Trop Court", budget=500000)
        self._acheteur(nom="Ailleurs", communes="Marseille")
        self._acheteur(nom="Collègue", responsable=self.nego)
        self._acheteur(nom="Grande Famille", criteres={"chambres": 6})
        page = self.client.get(self.acheteurs)
        self.assertContains(page, "Marc Jourdan")
        for absent in ("Trop Court", "Ailleurs", "Grande Famille"):
            self.assertNotContains(page, absent)
        # Un négociateur ne voit que les acheteurs qu'il suit.
        self.assertEqual([l["personne"].nom for l in visites.acheteurs_pour(self.maison, self.nego)], ["Collègue"])
        self.assertContains(page, "n’a pas dit oui aux messages")
        # Sans son oui, pas de message : le logiciel le refuse, même si on force l'envoi.
        self.assertContains(self.client.post(self.acheteurs, {"action": "propose", "recherche": recherche.pk}),
                            "n’a pas dit oui aux messages")
        self.assertFalse(Rapprochement.objects.exists())
        # Son oui se note sur sa fiche, avec le texte accepté ; il se retire de la même façon.
        fiche = reverse("modifier_personne", args=[recherche.personne.pk])
        donnees = {"nom": "Jourdan", "prenom": "Marc", "civilite": "Monsieur", "telephone": "06 39 98 00 55",
                   "budget": "950000", "communes": "Éguilles, Ventabren", "chambres": "4", "a_savoir": "Piscine"}
        self.client.post(fiche, {**donnees, "messages_ok": "on"})
        self.assertEqual(visites.accepte_les_messages(recherche.personne), {"sms", "courriel"})
        self.assertIn("STOP", Accord.objects.filter(personne=recherche.personne).first().texte_accepte)
        recherche.refresh_from_db()
        self.assertEqual(recherche.criteres, {"chambres": 4, "a_savoir": "Piscine"})
        self.assertContains(self.client.get(self.acheteurs), "Une maison en vente chez nous correspond")
        self.client.post(self.acheteurs, {"action": "propose", "recherche": recherche.pk})
        self.client.post(self.acheteurs, {"action": "propose", "recherche": recherche.pk})
        self.assertEqual((Rapprochement.objects.count(), Echange.objects.filter(personne=recherche.personne).count()), (1, 1))
        self.assertContains(self.client.get(self.acheteurs), "Prévenu le")
        self.assertContains(self.client.get(reverse("fiche_personne", args=[recherche.personne.pk])), "déjà proposée")
        # Écarter demande un motif ; la maison ne lui est plus proposée.
        self.assertContains(self.client.post(self.acheteurs, {"action": "ecarter", "recherche": recherche.pk,
                                                             "motif": "Divorce en cours"}), "Indiquez pourquoi")
        self.client.post(self.acheteurs, {"action": "ecarter", "recherche": recherche.pk, "motif": "Trop de travaux"})
        self.assertContains(self.client.get(self.acheteurs), "Trop de travaux")
        self.assertEqual(visites.maisons_pour(recherche.personne, self.titulaire), [])
        # Une réponse « STOP » se note d'un geste : plus aucun message ne part.
        self.client.post(self.acheteurs, {"action": "stop", "recherche": recherche.pk})
        self.assertEqual(visites.accepte_les_messages(recherche.personne), set())
        self.client.post(fiche, {**donnees, "messages_ok": "on"})
        self.client.post(fiche, donnees)
        self.assertEqual(visites.accepte_les_messages(recherche.personne), set())
        self.assertEqual(Accord.objects.filter(personne=recherche.personne, retire_le__isnull=False).count(), 4)

    def test_les_visites_sont_cloisonnees(self):
        self._en_ligne()
        acheteur = self._acheteur().personne
        visite = self._visite(acheteur)
        adresses = [reverse("visite", args=[visite.pk]), reverse("modifier_visite", args=[visite.pk]), self.acheteurs]
        self.client.force_login(self.nego)
        self.maison.responsable = self.titulaire
        self.maison.save()
        Visite.objects.filter(pk=visite.pk).update(responsable=self.titulaire)
        for adresse in adresses:
            self.assertEqual(self.client.get(adresse).status_code, 404, adresse)
        page = self.client.post(self.nouvelle, {"maison": self.maison.pk, "personne": acheteur.pk,
                                                "quand": self._dans(5).strftime("%Y-%m-%dT%H:%M")})
        self.assertEqual((page.status_code, Visite.objects.count()), (200, 1))
        self.client.force_login(self.client_final)
        for adresse in adresses + [self.nouvelle]:
            self.assertEqual(self.client.get(adresse).status_code, 403, adresse)
        self.client.logout()
        for adresse in adresses + [self.nouvelle]:
            self.assertEqual(self.client.get(adresse).status_code, 302, adresse)


# Les essais des pièces ne sont pas rejoués ici : seules leurs aides servent.
for _nom in dir(PiecesEtDiagnostics):
    if _nom.startswith("test_"):
        setattr(AcheteursEtVisites, _nom, None)
