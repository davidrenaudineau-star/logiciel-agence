from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from agence.models import (CompteRendu, Demande, Echange, Journal, Maison, Mandat, Personne, Tache, Utilisateur,
                           Visite)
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
        self.client.post(reverse("retour_de_visite", args=[visite.pk]), {"retour": "Ont aimé le jardin", "interet": "fort"})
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
        cr = CompteRendu.objects.create(mandat=mandat, semaine_du=timezone.localdate(hier), texte="Bonjour",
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
