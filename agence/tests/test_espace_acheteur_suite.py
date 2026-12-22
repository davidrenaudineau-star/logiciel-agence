"""Contradicteur, passage 5 : l'espace de l'acheteur."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from agence import courriers, espace, espace_acheteur, offres, ventes, visites
from agence.models import Echange, Maison, Offre, Proprietaire, Recherche, Tache, Utilisateur, Vente, Visite

from .test_espace_acheteur import EspaceAcheteur, _propre


class SuiteAcheteur(EspaceAcheteur):
    def _a_venir(self):
        """Une visite à venir, dite au vendeur puis écrite au visiteur, par les gestes."""
        self._sans_vente()
        Visite.objects.filter(visiteurs=self.acheteur).delete()
        visite = None
        for jours in range(2, 9):
            try:
                visite = visites.programmer(self.maison, self.acheteur, self._dans(jours), self.titulaire)
                break
            except ValidationError as refus:
                dernier = refus
        self.assertIsNotNone(visite, locals().get("dernier"))
        for geste in ("vendeur", "accord", "visiteur"):
            visite = visites.noter(visite, self.titulaire, geste)
        return visite

    def test_a_visite_deplacee_non_redite(self):
        visite = self._a_venir()
        page = self._vue()
        self.assertIn("Visite à", page)
        self.assertIn(self.maison.adresse, page)
        libre = None
        for jours in range(9, 16):
            try:
                visites.deplacer(visite, self.titulaire, self._dans(jours, 15), par="vendeur")
                libre = jours
                break
            except ValidationError:
                continue
        self.assertIsNotNone(libre)
        page = self._vue()
        # Rien ne lui a été redit : il lit toujours sa visite, à l'ancien moment, et l'adresse qu'on lui a écrite.
        self.assertIn("Visite à", page)
        self.assertIn(self.maison.adresse, page)

    def test_b_proposition_arrivee_a_son_terme_n_est_pas_un_refus(self):
        self._sans_vente()
        offre = self._chez_le_vendeur()
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="contre_proposition", comment="par SMS", tous=True,
                             montant=880000, jusqu_au=timezone.localdate() + timedelta(days=3))
        offre = offres.noter(offre, self.titulaire, "acheteur")
        self.assertIn("Le vendeur vous propose 880 000", self._vue())
        plus_tard = timezone.now() + timedelta(days=5)
        self.assertEqual(offres.etape(offre, plus_tard), "expiree")
        avant = set(Echange.objects.filter(personne=self.acheteur, canal="message").values_list("pk", flat=True))
        offres.noter(offre, self.titulaire, "expiree", maintenant=plus_tard)
        # Le geste n'écrit qu'au vendeur : l'acheteur n'a rien reçu de plus.
        self.assertEqual(avant, set(Echange.objects.filter(personne=self.acheteur, canal="message").values_list("pk", flat=True)))
        page = self._vue()
        self.assertNotIn("Refusée par le vendeur", page)

    def test_c_un_ancien_achat_ne_ferme_pas_le_nouveau_projet(self):
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.ACTE, acte_le=timezone.localdate() - timedelta(days=400))
        Recherche.objects.filter(personne=self.acheteur).update(etat=Recherche.Etat.A_ACHETE)
        # Un an après, il cherche de nouveau : une nouvelle recherche, une visite à venir.
        Recherche.objects.create(personne=self.acheteur, budget_max=700000, communes="Ventabren")
        self.assertTrue(espace_acheteur.est_acheteur(self.acheteur))
        self.assertEqual(espace.refus_d_ouvrir(self.acheteur), "")
        cle = espace.ouvrir(self.acheteur, self.titulaire)  # l'agent crée le lien et l'envoie
        self.assertEqual(self.client.get(reverse("espace_entrer", args=[cle])).status_code, 200)

    def test_d_vendeur_et_acheteur_chacun_son_cote(self):
        # L'acheteur vend aussi une maison : un rendez-vous d'estimation chez lui, confirmé par écrit.
        sienne = Maison.objects.create(adresse="4 chemin des Lauves", code_postal="13100", commune="Aix-en-Provence",
                                       responsable=self.titulaire)
        Proprietaire.objects.create(maison=sienne, personne=self.acheteur, titre=Proprietaire.Titre.SEUL)
        Tache.objects.create(titre=f"Rendez-vous d’estimation avec {self.acheteur}", genre="rendez_vous", maison=sienne,
                             personne=self.acheteur, pour_le=timezone.now() + timedelta(days=3),
                             confirme_le=timezone.now(), responsable=self.titulaire)
        self.client.post(reverse("espace_entrer", args=[self.cle]))
        vendeur = _propre(self.client.get(reverse("espace")).content.decode())
        self.assertIn("Rendez-vous d’estimation", vendeur)
        achat = _propre(self.client.get(reverse("espace_achat")).content.decode())
        self.assertNotIn("Rendez-vous avec", achat)  # ce rendez-vous regarde sa vente

    def test_e_message_sur_son_achat_range_du_cote_de_sa_vente(self):
        sienne = Maison.objects.create(adresse="4 chemin des Lauves", code_postal="13100", commune="Aix-en-Provence",
                                       responsable=self.titulaire)
        Proprietaire.objects.create(maison=sienne, personne=self.acheteur, titre=Proprietaire.Titre.SEUL)
        self.client.force_login(self.titulaire)
        texte = ("Bonjour Monsieur,\n\nPour votre achat à Éguilles, la banque attend votre dossier de prêt complet.\n\n"
                 "Bien cordialement,\nPaul")
        self.client.post(reverse("ecrire", args=[self.acheteur.pk]),
                         {"action": "envoye", "canal": "sms", "modele": "libre", "texte": texte})
        self.assertTrue(Echange.objects.filter(personne=self.acheteur, canal="message", texte__contains="dossier de prêt").exists())
        self.client.logout()
        self.client.post(reverse("espace_entrer", args=[self.cle]))
        achat = _propre(self.client.get(reverse("espace_achat")).content.decode())
        self.assertIn("dossier de prêt", achat)

    def test_f_la_trace_d_une_proposition_n_est_pas_un_message(self):
        self._sans_vente()
        neuf = self._acheteur(nom="Neuf", budget=990000)
        visites.noter_l_accord(neuf.personne, self.titulaire, True)
        visites.noter_la_proposition(self.maison, neuf, self.titulaire)
        cle = espace.ouvrir(neuf.personne, self.titulaire)
        self.client.logout()
        self.client.post(reverse("espace_entrer", args=[cle]))
        page = _propre(self.client.get(reverse("espace_achat")).content.decode())
        self.assertIn("Votre recherche", page)
        self.assertNotIn("Maison proposée", page)  # une trace écrite pour l'agent, pas le message parti
        self.assertNotIn("référence", page)

    def test_i_sans_projet_l_espace_se_referme(self):
        vente = ventes.noter(self.vente, self.titulaire, "echouer", pourquoi="offre_abandonnee", par="acheteur",
                             comment="par SMS", tous=True)
        self._dire(vente)
        self.assertTrue(ventes.lu(Vente.objects.get(pk=vente.pk), "acheteur", "echec"))
        Recherche.objects.filter(personne=self.acheteur).update(etat=Recherche.Etat.DESINSCRIT)
        Visite.objects.filter(visiteurs=self.acheteur, creneau__gte=timezone.now()).delete()
        self.assertFalse(espace_acheteur.suivi(self.acheteur, timezone.now() + timedelta(days=200)))

    def test_g_rien_ne_plante(self):
        Vente.objects.filter(pk=self.vente.pk).update(dits={"acheteur:signe": "x", "acheteur:compromis": "zz|",
                                                             "acheteur:acte_date": "a|b|c", "acheteur:retractation": 3,
                                                             "acheteur:pret": ["x"]})
        Recherche.objects.filter(personne=self.acheteur).update(criteres=["x"], communes="")
        self._vue()
        Vente.objects.filter(pk=self.vente.pk).update(dits=["x"])
        self._vue()
        Recherche.objects.filter(personne=self.acheteur).delete()
        Visite.objects.filter(visiteurs=self.acheteur).delete()
        self._vue()
        # Le second d'un couple : visiteur, sans offre à son nom ni recherche.
        second = self._acheteur(nom="Second", budget=1).personne
        Recherche.objects.filter(personne=second).delete()
        v = self._passee(second, jours=-3)
        self.client.force_login(self.titulaire)
        self.assertEqual(self.client.get(reverse("espace_apercu", args=[second.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("espace_de", args=[second.pk])).status_code, 200)

    def test_h_lien_cree_pour_un_projet_fini(self):
        # Un ancien visiteur, désinscrit, sans rien à venir : le lien se crée-t-il pour ne rien ouvrir ?
        ancien = self._acheteur(nom="Ancien", budget=700000).personne
        Recherche.objects.filter(personne=ancien).update(etat=Recherche.Etat.DESINSCRIT)
        self._passee(ancien, jours=200)
        self.assertFalse(espace_acheteur.suivi(ancien))
        self.assertNotEqual(espace.refus_d_ouvrir(ancien), "")

    # Deuxième passage du contradicteur

    def test_1_proposition_prolongee_apres_son_terme_non_redite(self):
        self._sans_vente()
        offre = self._chez_le_vendeur()
        t0 = timezone.now() - timedelta(days=5)
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="contre_proposition", comment="par SMS", tous=True,
                             montant=880000, jusqu_au=timezone.localdate() - timedelta(days=2), maintenant=t0)
        offre = offres.noter(offre, self.titulaire, "acheteur", maintenant=t0)
        self.assertIsNotNone(offre.acheteur_informe_le)
        self.assertIn("arrivée à son terme", self._vue())
        # Le vendeur maintient son prix par écrit ; rien n'est encore redit à l'acheteur.
        offre = offres.noter(offre, self.titulaire, "prolonger", jusqu_au=timezone.localdate() + timedelta(days=5),
                             comment="par SMS", tous=True)
        self.assertEqual(offres.etape(offre), "redire")
        page = self._vue()
        self.assertNotIn("Le vendeur vous propose", page)
        self.assertIn("arrivée à son terme", page)

    def test_1b_proposition_prolongee_avant_son_terme_la_date_dite_reste(self):
        self._sans_vente()
        offre = self._chez_le_vendeur()
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="contre_proposition", comment="par SMS", tous=True,
                             montant=880000, jusqu_au=timezone.localdate() + timedelta(days=2))
        offre = offres.noter(offre, self.titulaire, "acheteur")
        self.assertIn("Votre réponse est attendue jusqu’au", self._vue())
        offres.noter(offre, self.titulaire, "prolonger", jusqu_au=timezone.localdate() + timedelta(days=6),
                     comment="par SMS", tous=True)
        self.assertIn("Votre réponse est attendue jusqu’au", self._vue())  # la date qu'on lui a écrite

    def test_2_ancien_achat_et_nouvelle_recherche(self):
        self._signe(jours=2)
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.ACTE, acte_le=timezone.localdate() - timedelta(days=400),
                                                      compromis_le=timezone.localdate() - timedelta(days=480))
        Recherche.objects.filter(personne=self.acheteur).update(etat=Recherche.Etat.A_ACHETE)
        Recherche.objects.create(personne=self.acheteur, budget_max=700000, communes="Ventabren")
        self.cle = espace.ouvrir(self.acheteur, self.titulaire)
        page = self._vue()
        self.assertIn("Votre recherche", page)
        self.assertNotIn("vous êtes chez vous", page)
        self.assertIn("Ventabren", page)

    def test_3_ancien_achat_ne_tient_pas_le_lien(self):
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.ACTE, acte_le=timezone.localdate() - timedelta(days=400),
                                                      compromis_le=timezone.localdate() - timedelta(days=480))
        Recherche.objects.filter(personne=self.acheteur).update(etat=Recherche.Etat.A_ACHETE)
        Recherche.objects.create(personne=self.acheteur, budget_max=700000, communes="Ventabren")
        espace.ouvrir(self.acheteur, self.titulaire)
        compte = Utilisateur.objects.get(personne=self.acheteur)
        plus_tard = timezone.now() + timedelta(days=espace.VALIDITE_JOURS + 20)
        self.assertFalse(espace.tenu_par_une_vente(self.acheteur, plus_tard))
        self.assertFalse(espace.ouvert(compte, plus_tard))  # le lien de trois mois doit échoir

    def test_4_delai_de_retractation_passe_de_date(self):
        self._signe(jours=14)
        vente = Vente.objects.get(pk=self.vente.pk)
        self.assertLess(vente.fin_retractation_acheteur, timezone.localdate())
        self.assertFalse(vente.retractation_passee_le)
        page = self._vue()
        self.assertNotIn("court jusqu’au", page)
        self.assertNotIn("vous pouvez vous rétracter", page)

    def test_5_reponse_non_dite_la_date_ne_bouge_pas(self):
        self._sans_vente()
        offre = self._chez_le_vendeur()
        avant = self._vue()
        self.assertIn("Valable jusqu’au", avant)
        offres.noter(offre, self.titulaire, "reponse", reponse="refusee", comment="par SMS", tous=True)
        apres = self._vue()
        self.assertIn("Valable jusqu’au", apres)

    def test_6_confirmation_de_vive_voix_sans_adresse_ecrite(self):
        self._sans_vente()
        Visite.objects.filter(visiteurs=self.acheteur).delete()
        visite = None
        for jours in range(2, 9):
            try:
                visite = visites.programmer(self.maison, self.acheteur, self._dans(jours), self.titulaire)
                break
            except ValidationError:
                continue
        for geste in ("vendeur", "accord", "confirmer"):
            visite = visites.noter(visite, self.titulaire, geste)
        self.assertIsNone(visite.bon_envoye_le)
        page = self._vue()
        self.assertNotIn(self.maison.adresse, page)

    def test_7_refus_non_dit_sans_recherche(self):
        self._sans_vente()
        offre = self._chez_le_vendeur()
        Visite.objects.filter(visiteurs=self.acheteur, creneau__gte=timezone.now()).delete()
        Recherche.objects.filter(personne=self.acheteur).delete()  # venu par une visite, sans recherche notée
        self.assertTrue(espace_acheteur.suivi(self.acheteur))
        offres.noter(offre, self.titulaire, "reponse", reponse="refusee", comment="par SMS", tous=True)
        self.assertTrue(espace_acheteur.suivi(self.acheteur))  # il ne sait rien : son espace ne se ferme pas

    def test_8_pret_date_limite_passee(self):
        self._signe(jours=14)
        vente = Vente.objects.get(pk=self.vente.pk)
        plus = timezone.now() + timedelta(days=70)
        c = espace_acheteur.carnet(self.acheteur, plus)
