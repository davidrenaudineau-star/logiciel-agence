"""Les chiffres de l'agence : ils se relisent dans les dossiers, et chacun ne lit que ce qui est à lui."""
from datetime import datetime, timedelta

from django.urls import reverse
from django.utils import timezone

from agence import chiffres, horaires, offres, ventes
from agence.models import Demande, Mandat, Offre, Vente, Visite

from . import test_ventes


class _Socle(test_ventes.Ventes):
    pass


for _nom in dir(test_ventes.Ventes):  # les essais hérités sont déjà lancés ailleurs
    if _nom.startswith("test_"):
        setattr(_Socle, _nom, None)


class Chiffres(_Socle):
    def setUp(self):
        super().setUp()
        self.page = reverse("chiffres")

    def _vendue(self, il_y_a=0):
        """La vente va jusqu'à l'acte ; « il_y_a » recule ensuite toutes ses dates d'autant de jours."""
        vente = self._signe(jours=20)
        vente = ventes.noter(vente, self.titulaire, "retractation")
        vente = self._dire(vente)
        vente = ventes.noter(vente, self.titulaire, "pret", obtenu_le=timezone.localdate() - timedelta(days=12),
                             comment="par courriel")
        vente = self._dire(vente)
        quand = timezone.now() + timedelta(days=9)
        jour = timezone.localdate(quand)
        quand += timedelta(days=1 if jour.weekday() == 6 or horaires.est_ferie(jour) else 0)
        vente = ventes.noter(vente, self.titulaire, "date_acte", quand=quand, lieu="Étude Roux, Aix")
        vente = self._dire(vente)
        hier = timezone.localdate() - timedelta(days=1)
        hier -= timedelta(days=1 if hier.weekday() == 6 or horaires.est_ferie(hier) else 0)
        vente = ventes.noter(vente, self.titulaire, "acter", acte_le=hier)
        if il_y_a:
            recul = timedelta(days=il_y_a)
            Vente.objects.filter(pk=vente.pk).update(acte_le=vente.acte_le - recul, compromis_le=vente.compromis_le - recul)
            offre = vente.offre
            Offre.objects.filter(pk=offre.pk).update(reponse_le=offre.reponse_le - recul,
                                                     suite_le=offre.suite_le - recul if offre.suite_le else None)
        return Vente.objects.get(pk=vente.pk)

    def test_la_vente_signee_se_lit_dans_les_chiffres(self):
        vente = self._vendue()
        attendu = offres.honoraires(ventes.prix(vente), vente.mandat)
        tableau = chiffres.tableau(self.titulaire, "30")
        self.assertEqual((tableau["argent"]["signes"], tableau["argent"]["signes_nombre"]), (attendu, 1))
        self.assertEqual(attendu, round(ventes.prix(vente) * 5 / 100))
        fil = {e["cle"]: e["nombre"] for e in tableau["fil"]}
        self.assertEqual((fil["actes"], fil["compromis"]), (1, 1))
        self.assertEqual(fil["visites"], 1)  # la visite faite ; une visite annulée ou à venir ne compte pas
        Visite.objects.update(annulee_le=timezone.now())
        self.assertEqual({e["cle"]: e["nombre"] for e in chiffres.tableau(self.titulaire, "30")["fil"]}["visites"], 0)
        Visite.objects.update(annulee_le=None)
        self.assertEqual(tableau["delais"]["ventes"], 1)
        self.assertEqual(tableau["argent"]["signes_ht"], round(attendu / 1.2))
        for cle in ("mandat_accord", "accord_acte", "mandat_acte"):  # jamais de durée négative à l'écran
            self.assertTrue(tableau["delais"][cle] is None or tableau["delais"][cle] >= 0, cle)
        self.assertNotRegex(self.client.get(self.page + "?periode=30").content.decode(), r">-\d")
        self.assertLess(tableau["delais"]["ecart"], 0)  # vendue sous le prix du mandat
        self.assertEqual(tableau["argent"]["compromis"], 0)  # une vente signée n'est plus « à venir »
        page = self.client.get(self.page + "?periode=30")
        self.assertContains(page, f"{attendu:,}".replace(",", "\u202f").split("\u202f")[0])
        self.assertContains(page, "Actes authentiques signés")
        self.assertNotContains(page, "Par négociateur")  # une seule personne porte des dossiers

    def test_la_periode_trie_et_compare(self):
        self._vendue(il_y_a=100)
        court, long_ = chiffres.tableau(self.titulaire, "30"), chiffres.tableau(self.titulaire, "365")
        self.assertEqual(court["argent"]["signes"], 0)
        self.assertGreater(long_["argent"]["signes"], 0)
        trois = chiffres.tableau(self.titulaire, "90")
        self.assertEqual(trois["argent"]["signes"], 0)
        self.assertGreater(trois["argent"]["signes_avant"], 0)  # elle compte dans les trois mois d'avant
        self.assertEqual(chiffres.tableau(self.titulaire, "n’importe quoi")["cle"], chiffres.DEFAUT)
        (debut, fin), (avant_debut, avant_fin) = chiffres.bornes("30", timezone.localdate())
        self.assertEqual(((fin - debut).days, (avant_fin - avant_debut).days, (debut - avant_fin).days), (29, 29, 1))

    def test_ce_qui_est_a_venir(self):
        tableau = chiffres.tableau(self.titulaire, "30")  # l'offre est acceptée, rien n'est signé
        prix = ventes.prix(self.vente)
        self.assertEqual(tableau["argent"]["accords"], offres.honoraires(prix, self.vente.mandat))
        self.assertEqual((tableau["argent"]["compromis"], tableau["argent"]["signes"]), (0, 0))
        self.assertEqual(tableau["argent"]["a_vendre_nombre"], 0)  # la maison n'est plus « à vendre » : une vente court
        self._signe(jours=2)
        tableau = chiffres.tableau(self.titulaire, "30")
        self.assertEqual((tableau["argent"]["accords"], tableau["argent"]["compromis_nombre"]), (0, 1))
        self.assertIsNone(tableau["delais"]["mandat_acte"])
        self.assertContains(self.client.get(self.page), "pas encore d’acte")

    def test_un_negociateur_ne_lit_que_ses_chiffres(self):
        self._vendue()
        self.assertGreater(chiffres.tableau(self.titulaire, "30")["argent"]["signes"], 0)
        tableau = chiffres.tableau(self.nego, "30")
        self.assertEqual(tableau["argent"]["signes"], 0)
        self.assertTrue(tableau["vide"])
        self.assertEqual(tableau["equipe"], [])
        self.client.force_login(self.nego)
        page = self.client.get(self.page)
        self.assertContains(page, "Vos chiffres")
        self.assertNotContains(page, "Par négociateur")
        # Une vente passée au négociateur : elle devient la sienne, et le titulaire lit l'équipe.
        Vente.objects.update(responsable=self.nego)
        self.assertGreater(chiffres.tableau(self.nego, "30")["argent"]["signes"], 0)
        equipe = chiffres.tableau(self.titulaire, "30")["equipe"]
        self.assertEqual(len(equipe), 2)
        self.assertEqual(equipe[0]["actes"], 1)

    def test_les_alertes(self):
        maintenant = timezone.now()
        Vente.objects.all().delete()  # la maison est simplement en vente
        mandat = Mandat.objects.get(maison=self.maison)
        Mandat.objects.filter(pk=mandat.pk).update(signe_le=maintenant - timedelta(days=75))
        self.assertNotIn("visites", [a["cle"] for a in chiffres.tableau(self.titulaire, "30")["alertes"]])  # visitée il y a trois jours
        Visite.objects.update(creneau=maintenant - timedelta(days=40))
        cles = [a["cle"] for a in chiffres.tableau(self.titulaire, "30")["alertes"]]
        self.assertIn("terme", cles)  # le mandat de trois mois finit dans moins de trente jours
        self.assertIn("visites", cles)  # et la dernière visite date
        Demande.objects.create(personne=self.acheteur, canal="site", objet="question", responsable=self.titulaire,
                               recue_le=maintenant - timedelta(days=4))
        tableau = chiffres.tableau(self.titulaire, "30")
        self.assertIn("demandes", [a["cle"] for a in tableau["alertes"]])
        self.assertContains(self.client.get(self.page), "Voir les demandes")
        site = next(o for o in tableau["origines"] if o["nom"] == "Site")
        self.assertEqual(site["acheteurs"], 1)  # une question n'est pas une demande d'estimation
        self.assertEqual(tableau["delais"]["jamais"], 1)  # jamais rappelée : elle pèse dans « sur combien »
        self.assertEqual(tableau["delais"]["a_temps"], 0)
        self.assertContains(self.client.get(reverse("aujourd_hui")), "à surveiller")

    def test_les_alertes_ne_se_laissent_pas_endormir(self):
        maintenant = timezone.now()
        Vente.objects.all().delete()
        mandat = Mandat.objects.get(maison=self.maison)
        Mandat.objects.filter(pk=mandat.pk).update(signe_le=maintenant - timedelta(days=120))
        Visite.objects.update(creneau=maintenant + timedelta(days=3))  # une visite prévue ne vaut pas une visite faite
        cles = [a["cle"] for a in chiffres.tableau(self.titulaire, "30")["alertes"]]
        self.assertIn("visites", cles)
        self.assertIn("echu", cles)  # terme dépassé : toujours dit, et la maison reste comptée
        self.assertNotIn("terme", cles)
        self.assertEqual(chiffres.tableau(self.titulaire, "30")["argent"]["a_vendre_nombre"], 1)
        Mandat.objects.filter(pk=mandat.pk).update(prix=None)
        tableau = chiffres.tableau(self.titulaire, "30")
        self.assertEqual((tableau["argent"]["a_vendre_nombre"], tableau["argent"]["sans_prix"]), (1, 1))
        Mandat.objects.filter(pk=mandat.pk).update(etat=Mandat.Etat.TERMINE)
        self.assertContains(self.client.get(self.page), "Plus aucune maison à vendre")
        self.assertIn("stock", [a["cle"] for a in chiffres.alertes(self.titulaire)])

    def test_la_maison_preemptee_n_est_plus_a_vendre(self):
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.PREEMPTION)
        tableau = chiffres.tableau(self.titulaire, "30")
        self.assertEqual((tableau["argent"]["a_vendre_nombre"], tableau["argent"]["accords"]), (0, 0))
        self.assertNotIn("visites", [a["cle"] for a in tableau["alertes"]])

    def test_estimations_et_visites_ne_se_flattent_pas(self):
        from agence.models import Estimation
        vente = self._vendue()
        Visite.objects.update(creneau=timezone.now() - timedelta(days=60))
        tableau = chiffres.tableau(self.titulaire, "30")
        self.assertEqual(tableau["delais"]["visites"], 1)  # la visite de l'acheteur, faite avant son offre
        Visite.objects.update(creneau=timezone.now() - timedelta(hours=2))  # après l'accord : elle n'a pas mené à la vente
        self.assertIsNone(chiffres.tableau(self.titulaire, "30")["delais"]["visites"])
        self.assertContains(self.client.get(self.page + "?periode=30"), "visites non saisies")
        # Une estimation remise après le mandat ne « devient » pas ce mandat.
        Estimation.objects.all().delete()
        Estimation.objects.create(maison=vente.mandat.maison, prix_conseille=900000, remise_le=timezone.localdate(),
                                  responsable=self.titulaire)
        Mandat.objects.update(signe_le=timezone.now() - timedelta(days=200))
        delais = chiffres.tableau(self.titulaire, "30")["delais"]
        self.assertEqual((delais["remises"], delais["devenues_mandat"]), (1, 0))

    def test_la_maison_vendue_par_un_collegue_n_est_plus_a_vendre(self):
        Mandat.objects.filter(maison=self.maison).update(responsable=self.nego)  # le mandat est à lui, la vente au titulaire
        tableau = chiffres.tableau(self.nego, "30")
        self.assertEqual(tableau["argent"]["a_vendre_nombre"], 0)
        self.assertEqual(tableau["argent"]["accords"], 0)
        self.assertEqual([a["cle"] for a in tableau["alertes"]], ["stock"])  # il n'a plus rien à vendre, sans adresse

    def test_le_pret_qui_approche(self):
        vente = self._signe(jours=20)
        Vente.objects.filter(pk=vente.pk).update(pret_avant=timezone.localdate() + timedelta(days=5), pret_obtenu_le=None)
        tableau = chiffres.tableau(self.titulaire, "30")
        self.assertIn("prets_proches", [a["cle"] for a in tableau["alertes"]])
        self.assertEqual(tableau["argent"]["prets_attendus"], 1)
        self.assertContains(self.client.get(self.page), "prêt à obtenir")

    def test_l_ecran_et_son_entree(self):
        self.assertContains(self.client.get(reverse("aujourd_hui")), self.page)
        for periode in ("30", "90", "365", "x"):
            self.assertEqual(self.client.get(self.page, {"periode": periode}).status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get(self.page).status_code, 302)
