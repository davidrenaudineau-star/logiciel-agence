from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from agence import estimer
from agence.models import (CompteRendu, Demande, Echange, Journal, Maison, Mandat, Personne, Tache, Utilisateur,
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
                  "basse": "750 000", "haute": "800 000", "prix": "780 000"}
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
