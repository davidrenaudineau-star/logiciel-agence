from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from agence import offres, ventes
from agence.models import Annonce, Maison, Mandat, Offre, Personne, Proprietaire, Tache, Utilisateur, Vente

from .test_espace import Espace


def _propre(page):
    return page.replace("\u00a0", " ").replace("\u202f", " ")


class Suite(Espace):
    """Ce que le deuxième passage du contradicteur a montré : chaque essai garde un défaut corrigé."""

    def test_a_apercu_d_un_vendeur_du_collegue(self):
        """La fiche de la personne n'est à personne, sa maison est au titulaire : le négociateur lit-il l'aperçu ?"""
        Personne.objects.filter(pk=self.vendeur.pk).update(responsable=None)
        Maison.objects.filter(pk=self.maison.pk).update(responsable=self.titulaire)
        Mandat.objects.filter(maison=self.maison).update(responsable=self.titulaire)
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(reverse("fiche_maison", args=[self.maison.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("espace_apercu", args=[self.vendeur.pk])).status_code, 404)

    def test_a2_lien_refait_par_un_collegue(self):
        Personne.objects.filter(pk=self.vendeur.pk).update(responsable=None)
        Maison.objects.filter(pk=self.maison.pk).update(responsable=self.titulaire)
        self.client.force_login(self.nego)
        avant = self.vendeur.compte.jeton_espace
        self.assertEqual(self.client.get(reverse("espace_de", args=[self.vendeur.pk])).status_code, 404)
        self.client.post(reverse("espace_de", args=[self.vendeur.pk]), {"action": "creer"})
        self.vendeur.compte.refresh_from_db()
        self.assertEqual(self.vendeur.compte.jeton_espace, avant)

    def test_b_tout_est_pret_sans_la_condition(self):
        """L'offre dépend de la vente du bien de l'acheteur : la condition n'est pas levée."""
        Offre.objects.filter(pk=self.vente.offre_id).update(financement="vente_prealable")
        self.vente = Vente.objects.get(pk=self.vente.pk)
        self._signe(jours=20)
        vente = Vente.objects.get(pk=self.vente.pk)
        self.assertIsNone(vente.condition_levee_le)
        jour = timezone.localdate() + timedelta(days=40)
        vente.dits = dict(vente.dits or {}, **{"vendeur:retractation": str(vente.fin_retractation_acheteur),
                                               "vendeur:acte_date": f"{jour}|14:30:00|Étude Roux"})
        vente.save()
        self._entrer()
        page = self._page()
        self.assertNotIn("Tout est prêt", page)
        self.assertNotIn("La vente se signe", page)
        self.assertIn("dépend encore de celle du bien", page)
        self.assertIn("Bien de l’acheteur vendu", page)

    def test_d_offre_encore_acceptee_apres_l_echec_dit(self):
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.PRET_REFUSE)
        vente = Vente.objects.get(pk=self.vente.pk)
        vente.dits = dict(vente.dits or {}, **{"vendeur:echec": ventes.valeur(vente, "echec")})
        vente.save()
        self._entrer()
        page = self._page()
        self.assertIn("Votre maison est en vente", page)
        self.assertNotIn("Acceptée", page)

    def test_d2_echec_par_le_vrai_geste(self):
        """L'échec noté et dit par l'écran de la vente : que lit le vendeur de son offre ?"""
        ventes.noter(self.vente, self.titulaire, "echouer", pourquoi="offre_abandonnee", par="acheteur",
                     comment="par SMS", tous=True)
        self._dire()
        vente = Vente.objects.get(pk=self.vente.pk)
        self._entrer()
        page = self._page()
        self.assertNotIn("Acceptée", page)
        nom = Offre.objects.get(pk=vente.offre_id).au_nom_de or "Jourdan"
        # Le message que l'agent lui a écrit garde le nom ; la liste des offres, non.
        self.assertNotIn(nom, page.split('id="t-ecrits"')[0])

    def test_e_deux_maisons_la_vendue_reste_lisible(self):
        autre = Maison.objects.create(adresse="3 rue des Autres", code_postal="13100", commune="Aix-en-Provence",
                                      responsable=self.titulaire)
        Proprietaire.objects.create(maison=autre, personne=self.vendeur, titre=Proprietaire.Titre.SEUL)
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.ACTE,
                                                      acte_le=timezone.localdate() - timedelta(days=45))
        self._entrer()
        page = self.client.get(reverse("espace_maison", args=[self.maison.pk]))
        self.assertNotEqual(page.status_code, 200)  # 45 jours après l'acte, cette maison ne se lit plus

    def test_g_titre_du_rendez_vous(self):
        dans = timezone.now() + timedelta(days=3)
        Tache.objects.create(titre=f"Rendez-vous de signature du mandat avec {self.vendeur}", pour_le=dans,
                             genre="rendez_vous", personne=self.vendeur, maison=self.maison, responsable=self.titulaire,
                             confirme_le=timezone.now())
        self._entrer()
        page = self._page()
        self.assertNotIn(f"avec {self.vendeur}", page)

    def test_h_l_offre_qui_attend_se_lit_en_haut(self):
        """Une offre transmise attend sa réponse : c'est la première phrase, avec le geste pour répondre."""
        Vente.objects.filter(pk=self.vente.pk).delete()
        Offre.objects.filter(maison=self.maison).update(etat="recue", reponse_le=None, suite_le=None, vendeur_informe_le=None,
                                                        transmise_au_vendeur_le=timezone.now())
        self._entrer()
        page = _propre(self._page())
        self.assertIn("Vous avez reçu une offre à", page)
        self.assertIn("Offre reçue", page)
        self.assertIn("Vous pouvez accepter, refuser", page)

    def test_i_le_lien_tient_du_compromis_a_l_acte(self):
        """Le lien de 90 jours ne tombe pas entre le compromis et un mois après l'acte."""
        from agence.models import Utilisateur
        self._signe(jours=20)
        Utilisateur.objects.filter(personne=self.vendeur).update(espace_jusqu_au=timezone.localdate() - timedelta(days=1))
        self.assertEqual(self.client.get(reverse("espace_entrer", args=[self.secret])).status_code, 200)

    # Troisième passage du contradicteur

    def _sans_vente(self):
        Vente.objects.filter(pk=self.vente.pk).delete()
        Offre.objects.filter(maison=self.maison).update(etat="transmise", reponse_le=None, suite_le=None, prix_convenu=None,
                                                        vendeur_informe_le=None, acheteur_informe_le=None, close_le=None)
        return Offre.objects.get(maison=self.maison)

    def test_1_lien_echu_ressuscite_par_le_compromis(self):
        Utilisateur.objects.filter(personne=self.vendeur).update(espace_jusqu_au=timezone.localdate() - timedelta(days=30))
        self.assertEqual(self.client.get(self.entree).status_code, 404)  # échu depuis un mois : « ne répond plus »
        self._signe(jours=2)
        self.client.logout()
        self.assertEqual(self.client.get(self.entree).status_code, 404)  # personne n'a refait de lien

    def test_3_offre_remplacee_attend_toujours(self):
        ancienne = self._sans_vente()
        nouvelle = self._offre(montant=860000)
        offres.noter(nouvelle, self.titulaire, "transmettre")
        ancienne.refresh_from_db()
        self.assertEqual(ancienne.etat, "retiree")
        self.client.logout()
        self._entrer()
        page = _propre(self._page())
        self.assertNotIn("2 offres", page)
        self.assertEqual(page.count("e-etat--attente"), 1)
        self.assertIn("remplacée par une nouvelle offre", page)

    def test_4_titre_libre_du_rendez_vous(self):
        Tache.objects.create(titre="Point prix : lui faire accepter l’offre Jourdan avant qu’il ne voie Durand",
                             pour_le=timezone.now() + timedelta(days=3), genre="rendez_vous", personne=self.vendeur,
                             maison=self.maison, responsable=self.titulaire, confirme_le=timezone.now())
        self._entrer()
        page = self._page()
        self.assertNotIn("Durand", page)
        self.assertNotIn("lui faire accepter", page)

    def test_q5_prolongation_non_redite_rouvre_l_offre(self):
        offre = self._sans_vente()
        Offre.objects.filter(pk=offre.pk).update(valable_jusqu_au=timezone.localdate() - timedelta(days=1),
                                                 accuse_le=timezone.now())
        self._entrer()
        page = _propre(self._page())
        self.assertIn("arrivée à son terme", page)
        self.assertNotIn("Vous avez reçu une offre", page)
        offres.noter(Offre.objects.get(pk=offre.pk), self.titulaire, "prolonger",
                     jusqu_au=timezone.localdate() + timedelta(days=5), comment="par courriel", tous=True)
        self.assertTrue(Offre.objects.get(pk=offre.pk).date_a_redire)
        page = _propre(self._page())
        self.assertNotIn("Vous avez reçu une offre", page)  # la prolongation ne lui a pas été redite
        self.assertNotIn("Répondre à", page)

    def test_6_mandat_termine(self):
        self._sans_vente()
        Offre.objects.filter(maison=self.maison).update(etat="refusee", close_le=timezone.now(), reponse_le=timezone.now())
        Mandat.objects.filter(maison=self.maison).update(etat=Mandat.Etat.TERMINE)
        Annonce.objects.filter(mandat__maison=self.maison).update(etat="retiree")
        self._entrer()
        page = _propre(self._page())
        self.assertNotIn("Nous préparons la mise en vente", page)

    def test_7_autre_offre_apres_l_accord(self):
        """Il a accepté une offre : l'autre, pas encore close par l'agent, « attend »-elle encore sa réponse ?"""
        autre = self._acheteur(nom="Durand", budget=990000).personne
        self._passee(autre, jours=2)
        self._sans_vente()
        b = self._offre(montant=840000, acheteur=autre)
        offres.noter(b, self.titulaire, "transmettre")
        a = Offre.objects.exclude(pk=b.pk).get(maison=self.maison)
        a = offres.noter(a, self.titulaire, "accuse")
        offres.noter(a, self.titulaire, "reponse", reponse="acceptee", comment="par SMS", tous=True)
        self.client.logout()
        self._entrer()
        page = _propre(self._page())
        self.assertNotIn("Elle attend votre réponse", page)

    def test_8_contre_qui_le_tient_et_autre_offre(self):
        autre = self._acheteur(nom="Durand", budget=990000).personne
        self._passee(autre, jours=2)
        a = self._sans_vente()
        a = offres.noter(a, self.titulaire, "accuse")
        offres.noter(a, self.titulaire, "reponse", reponse="contre_proposition", comment="par SMS", tous=True,
                     montant=880000, jusqu_au=timezone.localdate() + timedelta(days=3))
        b = self._offre(montant=840000, acheteur=autre)
        offres.noter(b, self.titulaire, "transmettre")
        self.client.logout()
        self._entrer()
        page = _propre(self._page())
        self.assertNotIn("Elles attendent votre réponse", page)

    # Quatrième passage du contradicteur : l'état des offres, tel que le vendeur le connaît

    def _vue(self):
        self.client.logout()
        self._entrer()
        return _propre(self._page())

    def test_q1_prolongee_non_redite_puis_retiree(self):
        """Arrivée à son terme, prolongée (non redit), puis retirée (non dit) : elle ne doit pas se rouvrir."""
        offre = self._sans_vente()
        Offre.objects.filter(pk=offre.pk).update(valable_jusqu_au=timezone.localdate() - timedelta(days=1),
                                                 accuse_le=timezone.now())
        self.assertIn("arrivée à son terme", self._vue())
        offre = offres.noter(Offre.objects.get(pk=offre.pk), self.titulaire, "prolonger",
                             jusqu_au=timezone.localdate() + timedelta(days=5), comment="par courriel", tous=True)
        self.assertNotIn("Vous avez reçu une offre", self._vue())
        offres.noter(offre, self.titulaire, "retirer", comment="par courriel", tous=True)
        page = self._vue()
        self.assertNotIn("Vous avez reçu une offre", page)
        self.assertNotIn("Valable jusqu’au", page)
        self.assertNotIn("Répondre à", page)

    def test_1b_prolongee_en_cours_puis_retiree_devoile_la_date(self):
        from agence.templatetags.affichage import jour_mois
        offre = self._sans_vente()
        Offre.objects.filter(pk=offre.pk).update(accuse_le=timezone.now())
        nouvelle = self.dans + timedelta(days=4)
        offre = offres.noter(Offre.objects.get(pk=offre.pk), self.titulaire, "prolonger", jusqu_au=nouvelle,
                             comment="par courriel", tous=True)
        self.assertNotIn(_propre(f"Valable jusqu’au {jour_mois(nouvelle)}"), self._vue())
        offres.noter(offre, self.titulaire, "retirer", comment="par courriel", tous=True)
        self.assertNotIn(_propre(f"Valable jusqu’au {jour_mois(nouvelle)}"), self._vue())  # jamais redite

    def test_q2_autre_dit_avant_que_le_vendeur_sache_l_accord(self):
        """L'acheteur A accepte la contre-proposition ; l'agent prévient B avant de le dire au vendeur."""
        autre = self._acheteur(nom="Durand", budget=990000).personne
        self._passee(autre, jours=2)
        a = self._sans_vente()
        a = offres.noter(a, self.titulaire, "accuse")
        a = offres.noter(a, self.titulaire, "reponse", reponse="contre_proposition", comment="par SMS", tous=True,
                         montant=880000, jusqu_au=timezone.localdate() + timedelta(days=3))
        a = offres.noter(a, self.titulaire, "acheteur")
        b = self._offre(montant=840000, acheteur=autre)
        b = offres.noter(b, self.titulaire, "transmettre")
        b = offres.noter(b, self.titulaire, "accuse")
        avant = self._vue()
        self.assertIn("Vous avez proposé", avant)
        self.assertNotIn("sans suite", avant)
        a = offres.noter(a, self.titulaire, "suite", reponse="acceptee", comment="par courriel", tous=True)
        self.assertEqual(offres.etape(Offre.objects.get(pk=b.pk)), "autre")
        offres.noter(Offre.objects.get(pk=b.pk), self.titulaire, "autre")
        self.assertEqual(offres.etape(Offre.objects.get(pk=a.pk)), "vendeur")  # il ne sait encore rien
        page = self._vue()
        self.assertNotIn("L’offre est acceptée", page)
        self.assertNotIn("refusée", page)  # il n'a rien refusé, et ne sait pas qu'une offre est acceptée
        self.assertNotIn("sans suite", page)

    def test_q3_remplacante_jamais_transmise_puis_retiree_et_dite(self):
        """Il a lu A ; l'acheteur la refait (B, pas transmise) puis retire tout ; on le lui dit : A attend-elle encore ?"""
        a = self._sans_vente()
        Offre.objects.filter(pk=a.pk).update(accuse_le=timezone.now())
        b = self._offre(montant=860000)
        b = offres.noter(b, self.titulaire, "retirer", comment="par courriel", tous=True)
        self.assertEqual(offres.etape(b), "vendeur")
        b = offres.noter(b, self.titulaire, "vendeur")
        self.assertIsNotNone(b.vendeur_informe_le)
        page = self._vue()
        self.assertNotIn("Vous avez reçu une offre", page)
        self.assertNotIn("Elle attend votre réponse", page)
        self.assertNotIn("Répondre à", page)

    def test_q4_contre_echue_il_n_est_plus_tenu(self):
        """Sa proposition a passé sa date : il peut de nouveau répondre à l'autre offre, la page le dit-elle ?"""
        autre = self._acheteur(nom="Durand", budget=990000).personne
        self._passee(autre, jours=2)
        a = self._sans_vente()
        a = offres.noter(a, self.titulaire, "accuse")
        a = offres.noter(a, self.titulaire, "reponse", reponse="contre_proposition", comment="par SMS", tous=True,
                         montant=880000, jusqu_au=timezone.localdate() + timedelta(days=1))
        a = offres.noter(a, self.titulaire, "acheteur")
        b = self._offre(montant=840000, acheteur=autre)
        b = offres.noter(b, self.titulaire, "transmettre")
        offres.noter(b, self.titulaire, "accuse")
        Offre.objects.filter(pk=a.pk).update(contre_jusqu_au=timezone.localdate() - timedelta(days=1))  # deux jours passent
        self.assertIsNone(offres.contre_en_cours(self.maison))
        page = self._vue()
        self.assertNotIn("vous dira sa réponse dès qu’elle arrive", page)
        self.assertIn("Vous pouvez accepter, refuser", page)

    def test_q5_echec_non_dit_et_nouvelle_offre(self):
        autre = self._acheteur(nom="Durand", budget=990000).personne
        self._passee(autre, jours=2)
        ventes.noter(Vente.objects.get(pk=self.vente.pk), self.titulaire, "echouer", pourquoi="offre_abandonnee",
                     par="acheteur", comment="par SMS", tous=True)
        b = self._offre(montant=840000, acheteur=autre)
        offres.noter(b, self.titulaire, "transmettre")
        page = self._vue()
        self.assertNotIn("1 offre sans suite", page)  # une offre qu'on vient de lui transmettre

    def test_q6_refusee_par_un_autre_accord(self):
        """Il a accepté A ; B est close par « autre » : il lit « refusée », alors qu'il n'a rien refusé."""
        autre = self._acheteur(nom="Durand", budget=990000).personne
        self._passee(autre, jours=2)
        self._sans_vente()
        b = self._offre(montant=840000, acheteur=autre)
        b = offres.noter(b, self.titulaire, "transmettre")
        a = Offre.objects.exclude(pk=b.pk).get(maison=self.maison)
        a = offres.noter(a, self.titulaire, "accuse")
        offres.noter(a, self.titulaire, "reponse", reponse="acceptee", comment="par SMS", tous=True)
        self.assertIn("· sans suite", self._vue())
        b = Offre.objects.get(pk=b.pk)
        while offres.etape(b):
            b = offres.noter(b, self.titulaire, offres.etape(b))
        self.assertNotIn("· refusée", self._vue())
