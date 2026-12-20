"""Le compte rendu de la semaine, son envoi au vendeur, et les messages gardés dans l'historique."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from agence import comptes_rendus, courriers, visites
from agence.models import CompteRendu, Echange, Mandat, Personne, Visite

from . import test_ecrans


class MessagesEtCompteRendu(test_ecrans.AcheteursEtVisites):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.titulaire)

    def _vendu_depuis(self, jours=21):
        """Une maison en ligne dont le mandat est signé depuis trois semaines, et le lundi de la semaine écoulée."""
        self._en_ligne()
        Mandat.objects.filter(maison=self.maison).update(signe_le=timezone.now() - timedelta(days=jours))
        return comptes_rendus.lundi_de(timezone.localdate()) - timedelta(days=7)

    def _visite_de_la_semaine(self, lundi, personne, jour=2, **champs):
        quand = timezone.make_aware(timezone.datetime(lundi.year, lundi.month, lundi.day, 10, 0)) + timedelta(days=jour)
        champs.setdefault("vendeur_d_accord_le", quand - timedelta(days=2))  # le vendeur avait dit oui
        champs.setdefault("connu_vendeur", quand)
        visite = Visite.objects.create(maison=self.maison, responsable=self.titulaire, creneau=quand, **champs)
        visite.visiteurs.set([personne])
        return visite

    def test_le_lundi_prepare_le_point_de_la_semaine_d_apres_les_faits(self):
        lundi = self._vendu_depuis()
        acheteur = self._acheteur().personne
        self._visite_de_la_semaine(lundi, acheteur, retour="Ont aimé le jardin, hésitent sur la cuisine",
                                   retour_saisi_le=timezone.now(), interet="fort", avis_prix="cher", suite="seconde_visite")
        self._visite_de_la_semaine(lundi, self._acheteur(nom="Morel").personne, jour=4)  # retour pas encore saisi
        faits = comptes_rendus.preparer()
        self.assertEqual(len(faits), 1)
        cr = faits[0]
        self.assertEqual((cr.semaine_du, cr.ecrit_par_ia, cr.chiffres), (lundi, False, {"visites": 2}))
        for attendu in ("2 visites ont eu lieu la semaine dernière", "Ont aimé le jardin, hésitent sur la cuisine.",
                        "Ils sont très intéressés et trouvent le prix élevé. Ils souhaitent revenir.",
                        "Je vous écris le retour des visiteurs au plus tard dans le prochain point", "Votre annonce est",
                        "Prochain point en début de semaine prochaine"):
            self.assertIn(attendu, cr.texte)
        for interdit in ("Jourdan", "Morel", "950", "06 39"):  # ni nom, ni budget, ni téléphone des visiteurs
            self.assertNotIn(interdit, cr.texte)
        # Un seul par semaine, même si l'écran s'ouvre dix fois ; l'accueil le propose à la relecture.
        self.assertEqual(comptes_rendus.preparer(), [])
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Compte rendu à relire")
        self.assertEqual(CompteRendu.objects.count(), 1)
        # Le prix jugé élevé est dit : aucune alerte de ton ne reste à lever.
        page = self.client.get(reverse("compte_rendu", args=[cr.pk]))
        self.assertContains(page, "Texte préparé par le logiciel")
        self.assertNotContains(page, "rédigé par l’IA")
        # Le retour qui manque est signalé ; saisi ensuite, il entre dans le texte tant que l'agent ne l'a pas repris.
        self.assertContains(page, "n’est pas saisi")
        sans_retour = Visite.objects.get(retour_saisi_le__isnull=True)
        Visite.objects.filter(pk=sans_retour.pk).update(retour="Ont trouvé la maison lumineuse.", retour_saisi_le=timezone.now(),
                                                        interet="moyen")
        page = self.client.get(reverse("compte_rendu", args=[cr.pk]))
        self.assertContains(page, "Ont trouvé la maison lumineuse.")
        self.assertNotContains(page, "n’est pas saisi")

    def test_le_vendeur_ne_lit_que_ce_qu_il_peut_lire(self):
        lundi = self._vendu_depuis()
        acheteur = self._acheteur().personne
        # Un retour ancien qui nomme le visiteur n'est pas repris ; une visite que le vendeur n'a jamais acceptée non plus.
        self._visite_de_la_semaine(lundi, acheteur, retour="M. Jourdan a aimé, budget 950 000 €.", retour_saisi_le=timezone.now(),
                                   a_taire="Leur divorce en cours")
        self._visite_de_la_semaine(lundi, self._acheteur(nom="Morel").personne, jour=3, vendeur_d_accord_le=None,
                                   connu_vendeur=None)
        cr = comptes_rendus.preparer()[0]
        self.assertEqual(cr.chiffres["visites"], 1)
        for interdit in ("Jourdan", "950", "divorce"):
            self.assertNotIn(interdit, cr.texte)
        adresse = reverse("compte_rendu", args=[cr.pk])
        page = self.client.get(adresse)
        self.assertContains(page, "nomme le visiteur ou donne ses coordonnées")
        self.assertContains(page, "Leur divorce en cours")  # rappelé à l'agent, jamais écrit au vendeur
        # Repris à la main avec le nom du visiteur : la validation est refusée.
        page = self.client.post(adresse, {"corriger": "1", "verifie": "1", "texte": cr.texte + "\n\nM. Jourdan rappelle jeudi."})
        self.assertContains(page, "Le vendeur ne doit pas lire le nom du visiteur")
        cr.refresh_from_db()
        self.assertIsNone(cr.valide_par)

    def test_rouvrir_avant_l_envoi_puis_plus_apres(self):
        lundi = self._vendu_depuis()
        visite = self._visite_de_la_semaine(lundi, self._acheteur().personne, retour="Ont aimé le jardin.",
                                            retour_saisi_le=timezone.now(), interet="moyen", suite="relance")
        cr = comptes_rendus.preparer()[0]
        adresse = reverse("compte_rendu", args=[cr.pk])
        self.client.post(adresse, {})
        cr.refresh_from_db()
        self.assertIsNotNone(cr.valide_par)
        self.assertContains(self.client.get(adresse), "Rouvrir pour corriger")
        self.client.post(adresse, {"action": "rouvrir"})
        cr.refresh_from_db()
        self.assertIsNone(cr.valide_par)
        self.client.post(adresse, {})
        self.client.post(adresse, {"action": "envoye"})
        self.assertContains(self.client.post(adresse, {"action": "rouvrir"}), "ne se réécrit plus")
        # Le retour que le vendeur vient de lire est dit : il ne se réécrit plus et n'est plus « à envoyer ».
        visite.refresh_from_db()
        self.assertIsNotNone(visite.vendeur_informe_le)
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "Retour à envoyer au vendeur")
        # L'écran relit le texte gardé, pas un texte recalculé.
        garde = Echange.objects.get(canal="message", personne=self.personne)
        self.personne.civilite = ""
        self.personne.save()
        self.assertContains(self.client.get(adresse), "Bonjour Madame Durand,")
        self.assertIn("Bonjour Madame Durand,", garde.texte)

    def test_un_vendeur_protege_se_lit_par_son_representant(self):
        from agence.models import Proprietaire
        self._vendu_depuis()
        self.maison.proprietaires.all().delete()
        lien = Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre=Proprietaire.Titre.PROTEGE)
        cr = comptes_rendus.preparer()[0]
        adresse = reverse("compte_rendu", args=[cr.pk])
        self.client.post(adresse, {"verifie": "1"})
        self.assertContains(self.client.post(adresse, {"action": "envoye"}), "notez d’abord son représentant")
        cr.refresh_from_db()
        self.assertIsNone(cr.envoye_le)
        Proprietaire.objects.filter(pk=lien.pk).update(represente_par="Maître Roux, tutrice")
        self.assertContains(self.client.get(adresse), "remettez ce point à Maître Roux, tutrice")
        self.client.post(adresse, {"action": "envoye"})
        self.assertIn("remis à Maître Roux, tutrice", Echange.objects.get(canal="message").suite)
        # Et on ne lui écrit pas en direct depuis sa fiche.
        self.assertContains(self.client.post(reverse("ecrire", args=[self.personne.pk]), {
            "action": "preparer", "texte": "Bonjour,\n\nUn mot pour vous.\n\nBien cordialement,"}), "On n’écrit pas en direct")

    def test_une_semaine_manquee_se_rattrape_et_le_terme_ne_promet_rien(self):
        lundi = self._vendu_depuis(jours=40)
        CompteRendu.objects.create(mandat=Mandat.objects.get(maison=self.maison), semaine_du=lundi - timedelta(days=14),
                                   texte="Point d’il y a trois semaines.", ecrit_par_ia=False)
        self.assertEqual(sorted(cr.semaine_du for cr in comptes_rendus.preparer()), [lundi - timedelta(days=7), lundi])
        # Un mandat qui finit cette semaine-là : le point ne promet pas de point suivant.
        mandat = Mandat.objects.get(maison=self.maison)
        from agence.parcours import fin_du_mandat
        from unittest import mock
        with mock.patch("agence.parcours.fin_du_mandat", return_value=lundi + timedelta(days=5)):
            texte = comptes_rendus.rediger(mandat, lundi)[1]
        self.assertNotIn("Prochain point", texte)
        self.assertIn("arrivé à son terme", texte)
        self.assertIn("Prochain point", comptes_rendus.rediger(mandat, lundi)[1])

    def test_les_messages_courants_ne_contournent_pas_les_regles(self):
        self._en_ligne()
        acheteur = self._acheteur().personne
        ecrire = reverse("ecrire", args=[acheteur.pk])
        # Un passage à compléter ne part pas tel quel.
        texte = courriers.brouillon(acheteur, self.titulaire, "pas_joint")
        self.assertContains(self.client.post(ecrire, {"action": "preparer", "texte": texte}), "entre crochets")
        texte = texte.replace("[à compléter]", "votre demande de visite")
        self.client.post(ecrire, {"action": "envoye", "texte": texte, "canal": "sms", "modele": "pas_joint"})
        self.assertContains(self.client.post(ecrire, {"action": "envoye", "texte": texte, "canal": "sms", "modele": "pas_joint"}),
                            "déjà dans l’historique")
        self.assertEqual(Echange.objects.filter(canal="message").count(), 1)
        # Celui qui a retiré son accord aux propositions n'est pas relancé par écrit.
        visites.noter_l_accord(acheteur, self.titulaire, True)
        visites.noter_l_accord(acheteur, self.titulaire, False)
        page = self.client.get(ecrire)
        self.assertNotContains(page, "Où en est sa recherche")
        self.assertContains(page, "sans relance")
        # Le vendeur ne lit pas le nom d'un visiteur de sa maison, même dans un message libre.
        self._passee(acheteur)
        page = self.client.post(reverse("ecrire", args=[self.personne.pk]), {
            "action": "preparer", "texte": "Bonjour Madame Durand,\n\nM. Jourdan souhaite revenir samedi.\n\nBien cordialement,"})
        self.assertContains(page, "Le vendeur ne doit pas lire le nom du visiteur")

    def test_un_negociateur_n_ouvre_pas_le_point_d_une_maison_qui_n_est_pas_a_lui(self):
        self._vendu_depuis()
        Mandat.objects.filter(maison=self.maison).update(responsable=None)  # mandat sans responsable, maison attribuée
        cr = comptes_rendus.preparer()[0]
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(reverse("compte_rendu", args=[cr.pk])).status_code, 404)

    def test_un_mandat_signe_cette_semaine_ou_termine_n_a_pas_de_point(self):
        self._vendu_depuis(jours=0)
        self.assertEqual(comptes_rendus.preparer(), [])
        Mandat.objects.filter(maison=self.maison).update(signe_le=timezone.now() - timedelta(days=200))
        self.assertEqual(comptes_rendus.preparer(), [])  # le mandat est arrivé à son terme

    def test_valider_puis_envoyer_et_garder_ce_qui_est_parti(self):
        lundi = self._vendu_depuis()
        self._visite_de_la_semaine(lundi, self._acheteur().personne, retour="Ont aimé le jardin.",
                                   retour_saisi_le=timezone.now(), interet="moyen", suite="relance")
        cr = comptes_rendus.preparer()[0]
        adresse = reverse("compte_rendu", args=[cr.pk])
        # Rien ne part sans relecture.
        self.assertContains(self.client.post(adresse, {"action": "envoye"}), "Validez d’abord")
        self.assertEqual(Echange.objects.filter(canal="message").count(), 0)
        self.assertRedirects(self.client.post(adresse, {"corriger": "1", "texte": cr.texte + "\n\nMon avis : gardons le prix.",
                                                        "vues": "412", "demandes": "7"}), adresse)
        page = self.client.get(adresse)
        for attendu in ("Bonjour Madame Durand,", "Mon avis : gardons le prix.", "C’est envoyé au vendeur",
                        "Sur les sites d’annonces la semaine dernière : 412 vues et 7 demandes."):
            self.assertContains(page, attendu)
        self.assertContains(self.client.get(reverse("aujourd_hui")), "À envoyer au vendeur")
        # Validé, il ne se réécrit plus.
        self.client.post(adresse, {"corriger": "1", "texte": "Tout autre chose."})
        cr.refresh_from_db()
        self.assertIn("Mon avis : gardons le prix.", cr.texte)
        attendu = comptes_rendus.message(cr, self.titulaire)
        self.assertRedirects(self.client.post(adresse, {"action": "envoye"}), reverse("aujourd_hui"))
        cr.refresh_from_db()
        self.assertIsNotNone(cr.envoye_le)
        garde = Echange.objects.get(canal="message", personne=self.personne)
        self.assertEqual((garde.texte, garde.maison), (attendu, self.maison))
        self.assertIn("Compte rendu de la semaine du", garde.suite)
        # Un second appui ne garde rien de plus ; l'accueil n'en parle plus ; l'historique montre le texte parti.
        self.assertContains(self.client.post(adresse, {"action": "envoye"}), "déjà noté comme envoyé")
        self.assertEqual(Echange.objects.filter(canal="message").count(), 1)
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "À envoyer au vendeur")
        for fiche in (reverse("fiche_maison", args=[self.maison.pk]), reverse("fiche_personne", args=[self.personne.pk])):
            page = self.client.get(fiche)
            self.assertContains(page, "Message envoyé")
            self.assertContains(page, "Mon avis : gardons le prix.")

    def test_un_point_non_envoye_le_mardi_soir_est_en_retard(self):
        lundi = self._vendu_depuis()
        cr = comptes_rendus.preparer()[0]
        mardi = timezone.make_aware(timezone.datetime(lundi.year, lundi.month, lundi.day, 12, 0)) + timedelta(days=8)
        self.assertFalse(comptes_rendus.en_retard(cr, mardi))
        self.assertTrue(comptes_rendus.en_retard(cr, mardi + timedelta(days=1)))

    def test_un_negociateur_n_envoie_pas_le_point_d_un_autre(self):
        self._vendu_depuis()
        cr = comptes_rendus.preparer()[0]
        self.client.force_login(self.nego)
        self.assertEqual(self.client.post(reverse("compte_rendu", args=[cr.pk]), {"action": "envoye"}).status_code, 404)
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "À envoyer au vendeur")

    def test_chaque_message_note_comme_envoye_est_garde_mot_pour_mot(self):
        self._en_ligne()
        acheteur = self._acheteur().personne
        visite = self._visite(acheteur)
        fiche = reverse("visite", args=[visite.pk])
        # Un geste refusé ne garde rien.
        self.client.post(fiche, {"action": "visiteur", "empreinte": visites.empreinte(visite)})
        self.assertEqual(Echange.objects.filter(canal="message").count(), 0)
        au_vendeur = visites.message_au_vendeur(visite, self.titulaire)
        self.client.post(fiche, {"action": "vendeur"})
        garde = Echange.objects.get(canal="message")
        self.assertEqual((garde.personne, garde.maison, garde.texte), (self.personne, self.maison, au_vendeur))
        self.client.post(fiche, {"action": "accord"})
        visite.refresh_from_db()
        au_visiteur = visites.message_au_visiteur(visite, self.titulaire)
        self.client.post(fiche, {"action": "visiteur", "empreinte": visites.empreinte(visite)})
        self.assertEqual(Echange.objects.get(canal="message", personne=acheteur).texte, au_visiteur)
        # La fiche du visiteur montre ce qu'il a reçu ; celle du vendeur ne montre pas le message du visiteur.
        self.assertContains(self.client.get(reverse("fiche_personne", args=[acheteur.pk])), "reconnais visiter")
        self.assertNotContains(self.client.get(reverse("fiche_personne", args=[self.personne.pk])), "reconnais visiter")

    def test_ecrire_a_une_personne_depuis_sa_fiche(self):
        acheteur = self._acheteur().personne
        Personne.objects.filter(pk=acheteur.pk).update(courriel="marc.jourdan@exemple.fr")
        acheteur.refresh_from_db()
        ecrire = reverse("ecrire", args=[acheteur.pk])
        self.assertContains(self.client.get(reverse("fiche_personne", args=[acheteur.pk])), ecrire)
        page = self.client.get(ecrire)
        for attendu in ("Message libre", "Je n’ai pas pu vous joindre", "Où en est sa recherche", "Bonjour Monsieur Jourdan,"):
            self.assertContains(page, attendu)
        self.assertNotContains(page, "Après l’estimation")  # il n'a pas reçu d'estimation
        self.assertContains(self.client.get(ecrire + "?modele=recherche"), "Où en est votre recherche ?")
        self.assertEqual(self.client.get(ecrire + "?modele=n-existe-pas").status_code, 200)
        # Une page blanche ne part pas.
        vide = courriers.brouillon(acheteur, self.titulaire)
        self.assertContains(self.client.post(ecrire, {"action": "preparer", "texte": vide}), "encore vide")
        texte = courriers.brouillon(acheteur, self.titulaire, "recherche")
        page = self.client.post(ecrire, {"action": "preparer", "texte": texte, "modele": "recherche"})
        self.assertContains(page, "C’est envoyé")
        self.assertContains(page, "sms:0639980055")
        self.assertContains(page, "mailto:marc.jourdan@exemple.fr")
        # Il faut dire par où il est parti ; ensuite il est gardé, une fois.
        self.assertContains(self.client.post(ecrire, {"action": "envoye", "texte": texte, "modele": "recherche"}),
                            "Indiquez comment le message est parti")
        self.assertEqual(Echange.objects.filter(canal="message").count(), 0)
        self.assertRedirects(self.client.post(ecrire, {"action": "envoye", "texte": texte, "modele": "recherche",
                                                       "canal": "courriel"}), reverse("fiche_personne", args=[acheteur.pk]))
        garde = Echange.objects.get(canal="message")
        self.assertEqual((garde.texte, garde.suite, garde.auteur), (texte, "Où en est sa recherche, par courriel", self.titulaire))
        page = self.client.get(reverse("fiche_personne", args=[acheteur.pk]))
        self.assertContains(page, "Message envoyé")
        self.assertContains(page, "Lire le message")
        with self.assertRaises(ValidationError):
            courriers.noter_l_envoi(acheteur, self.titulaire, "Bonjour,\n\n" + "x" * 1600, "sms")

    def test_ecrire_respecte_le_cloisonnement(self):
        autre = self._acheteur(nom="Morel", responsable=self.titulaire).personne
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(reverse("ecrire", args=[autre.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("ecrire", args=[autre.pk]), {"action": "envoye", "canal": "sms",
                                                                              "texte": "Bonjour,\n\nUn mot.\n\nBien à vous"}).status_code, 404)
        self.assertEqual(Echange.objects.filter(canal="message").count(), 0)


# Les essais hérités des étapes précédentes tournent déjà dans leur propre fichier : ici, seulement ceux de cette étape.
for _nom in dir(test_ecrans.AcheteursEtVisites):
    if _nom.startswith("test_") and _nom not in vars(MessagesEtCompteRendu):
        setattr(MessagesEtCompteRendu, _nom, None)
