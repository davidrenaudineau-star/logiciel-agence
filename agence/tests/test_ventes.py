"""Le suivi d'une vente, de l'offre acceptée à l'acte : ce qui se note, et ce que chacun lit."""
from datetime import date, datetime, timedelta

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from agence import offres, ventes
from agence.models import Controle, Echange, Recherche, Tache, Vente

from . import test_offres


class _Socle(test_offres.Offres):
    pass


for _nom in dir(test_offres.Offres):  # les essais hérités sont déjà lancés ailleurs : pas deux fois
    if _nom.startswith("test_"):
        setattr(_Socle, _nom, None)


class Ventes(_Socle):
    def setUp(self):
        super().setUp()
        self.maintenant = timezone.now()
        self.vente = self._acceptee()
        self.adresse = reverse("vente", args=[self.vente.pk])

    def _acceptee(self, financement="pret", **plus):
        offre = self._chez_le_vendeur(financement=financement, **plus)
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="acceptee", comment="par SMS", tous=True)
        while offres.etape(offre):
            offre = offres.noter(offre, self.titulaire, offres.etape(offre))
        return Vente.objects.get(offre=offre)

    def _dire(self, vente=None, quand=None):
        vente = Vente.objects.get(pk=(vente or self.vente).pk)
        while ":" in ventes.etape(vente, quand):
            vente = ventes.noter(vente, self.titulaire, "dire", maintenant=quand)
        return vente

    def _controle(self, vente=None, **plus):
        return ventes.noter(vente or self.vente, self.titulaire, "controle", **dict(dict(
            piece=self._piece(), ne_le=date(1980, 5, 2), ne_a="Lyon", reponses={}, risque="faible", gel=True, decision="",
            accepte=True), **plus))

    def _jusqu_au_compromis(self, vente=None, signe=None):
        vente = vente or self.vente
        ventes.noter(vente, self.titulaire, "notaires", vendeur="Maître Roux, Aix-en-Provence", meme=True)
        self._controle(vente)
        ventes.noter(vente, self.titulaire, "dossier")
        ventes.noter(vente, self.titulaire, "date_compromis", quand=self.maintenant + timedelta(days=9),
                     lieu="Étude Roux, 3 cours Mirabeau, Aix-en-Provence")
        return self._dire(vente)

    def _signe(self, vente=None, jours=0, **plus):
        vente = vente or self.vente
        self._jusqu_au_compromis(vente)
        jour = timezone.localdate() - timedelta(days=jours)
        dates = dict(signe_le=jour, notifie_le=jour, pret_avant=jour + timedelta(days=60), acte_avant=jour + timedelta(days=95))
        ventes.noter(vente, self.titulaire, "signer", **dict(dates, **plus))
        return self._dire(vente)

    def _piece(self):
        from agence import mandats
        return next(iter(mandats.PIECES))

    def test_le_parcours_entier_par_l_ecran(self):
        page = self.client.get(self.adresse)
        self.assertContains(page, "Notaires à noter")
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), self.adresse)
        self.assertContains(self.client.get(reverse("offre", args=[self.vente.offre_id])), "Suivre la vente")
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Vente : noter les notaires")
        self.assertContains(self.client.post(self.adresse, {"action": "notaires"}), "notaire du vendeur")
        self.assertContains(self.client.post(self.adresse, {"action": "notaires", "vendeur": "Maître Roux, Aix"}), "notaire de l’acheteur")
        self.client.post(self.adresse, {"action": "notaires", "vendeur": "Maître Roux, Aix", "meme": "1"})
        self.assertContains(self.client.get(self.adresse), "Identité de l’acheteur à vérifier")
        # Pas de dossier chez le notaire sans contrôle de l'acheteur.
        self.client.post(self.adresse, {"action": "dossier"})
        self.assertIsNone(Vente.objects.get().dossier_notaire_envoye_le)
        controle = {"action": "controle", "piece": self._piece(), "ne_le": "02051980", "ne_a": "Lyon", "risque": "faible"}
        self.assertContains(self.client.post(self.adresse, controle), "registre des gels")
        self.assertContains(self.client.post(self.adresse, dict(controle, gel="1", q_fonds="1")), "ne peut pas être")
        self.client.post(self.adresse, dict(controle, gel="1"))
        self.assertTrue(Controle.objects.get(personne=self.acheteur).valide)
        self.assertContains(self.client.get(self.adresse), "Le dossier est parti chez le notaire")
        self.client.post(self.adresse, {"action": "dossier"})
        quand = (timezone.localtime() + timedelta(days=9)).replace(hour=14, minute=30, second=0, microsecond=0)
        self.assertContains(self.client.post(self.adresse, {"action": "date_compromis", "quand": quand.strftime("%Y-%m-%dT%H:%M")}), "où l’on signe")
        self.client.post(self.adresse, {"action": "date_compromis", "quand": quand.strftime("%Y-%m-%dT%H:%M"), "lieu": "Étude Roux, Aix-en-Provence"})
        rendez_vous = Tache.objects.get(vente=self.vente, genre="rendez_vous")
        self.assertEqual((rendez_vous.pour_le, rendez_vous.lieu), (quand, "Étude Roux, Aix-en-Provence"))
        self.assertContains(self.client.get(reverse("agenda") + f"?semaine={quand.date().isoformat()}"), "Signature du compromis")
        # Le compromis ne se note pas signé avant que la date soit dite aux deux.
        self.assertContains(self.client.post(self.adresse, {"action": "signer"}), "Dites d’abord la date")
        for a_qui in ("acheteur", "vendeur"):
            page = self.client.get(self.adresse)
            _, _, _, texte = ventes.message(Vente.objects.get(), "compromis:" + a_qui, self.titulaire)
            self.assertIn("14 h 30", texte)
            self.assertIn("Étude Roux, Aix-en-Provence", texte)
            self.assertContains(self.client.post(self.adresse, {"action": "dire", "empreinte": "faux"}), "Le texte a changé")
            self.client.post(self.adresse, {"action": "dire", "empreinte": offres.empreinte(texte)})
            self.assertEqual(self._messages(self.acheteur if a_qui == "acheteur" else self.personne)[-1], texte)
        self.assertContains(self.client.get(self.adresse), "Compromis à signer")
        jour = timezone.localdate()
        saisie = {"action": "signer", "signe_le": jour.isoformat(), "notifie_le": jour.isoformat(),
                  "pret_avant": (jour + timedelta(days=60)).isoformat(), "acte_avant": (jour + timedelta(days=95)).isoformat()}
        self.assertContains(self.client.post(self.adresse, dict(saisie, notifie_le="")), "dix jours")
        self.assertContains(self.client.post(self.adresse, dict(saisie, pret_avant="")), "date limite du prêt")
        self.client.post(self.adresse, saisie)
        vente = Vente.objects.get()
        self.assertEqual((vente.etat, vente.fin_retractation_acheteur), ("compromis", ventes.fin_retractation(jour)))
        self.assertEqual(Recherche.objects.get(personne=self.acheteur).etat, "compromis")
        self._dire()
        self.assertContains(self.client.get(self.adresse), "Délai de rétractation en cours")
        self.assertContains(self.client.post(self.adresse, {"action": "retractation"}), "pas encore passé")

    def test_dix_jours_comptes_juste(self):
        # Remis un lundi 4 : premier jour le mardi 5, dixième le jeudi 14.
        self.assertEqual(ventes.fin_retractation(date(2027, 1, 4)), date(2027, 1, 14))
        # Le dixième jour tombe un samedi ou un dimanche : reporté au lundi.
        self.assertEqual(ventes.fin_retractation(date(2027, 1, 6)), date(2027, 1, 18))
        self.assertEqual(ventes.fin_retractation(date(2027, 1, 7)), date(2027, 1, 18))
        # Le dixième jour est férié (lundi de Pâques, 29 mars 2027) : reporté au mardi.
        self.assertEqual(ventes.fin_retractation(date(2027, 3, 19)), date(2027, 3, 30))
        # 1er mai 2027 un samedi : reporté au lundi 3.
        self.assertEqual(ventes.fin_retractation(date(2027, 4, 21)), date(2027, 5, 3))

    def test_apres_le_compromis_jusqu_a_l_acte(self):
        vente = self._signe(jours=0)
        fin = vente.fin_retractation_acheteur
        au_vendeur = self._messages(self.personne)[-1]
        self.assertIn(ventes._jour(fin), au_vendeur)
        self.assertNotIn("définitive", au_vendeur.split("rétract")[0])
        self.assertEqual(ventes.etape(vente), "delai")
        attente = Tache.objects.get(vente=vente, faite_le__isnull=True, genre="")
        self.assertEqual(timezone.localdate(attente.pour_le), ventes._matin(fin + timedelta(days=1)).date())
        apres = timezone.make_aware(datetime.combine(fin + timedelta(days=1), datetime.min.time())) + timedelta(hours=11)
        self.assertEqual(ventes.etape(vente, apres), "retractation")
        # Avant la confirmation du notaire, rien n'est écrit au vendeur.
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "date_acte", maintenant=apres, quand=apres + timedelta(days=30), lieu="Étude")
        vente = ventes.noter(vente, self.titulaire, "retractation", maintenant=apres)
        self.assertEqual(ventes.etape(vente, apres), "retractation:vendeur")
        _, _, _, texte = ventes.message(vente, "retractation:vendeur", self.titulaire, apres)
        self.assertIn("notaire", texte)
        self.assertIn("prêt", texte)  # la vente dépend encore du prêt : on ne dit pas « définitive »
        vente = self._dire(vente, apres)
        self.assertEqual(ventes.etape(vente, apres), "pret")
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "pret", maintenant=apres, obtenu_le=apres.date())
        vente = ventes.noter(vente, self.titulaire, "pret", maintenant=apres, obtenu_le=apres.date(), comment="par courriel")
        vente = self._dire(vente, apres)
        self.assertIn("prêt", self._messages(self.personne)[-1])
        self.assertEqual(ventes.etape(vente, apres), "date_acte")
        acte = apres + timedelta(days=40)
        vente = ventes.noter(vente, self.titulaire, "date_acte", maintenant=apres, quand=acte, lieu="Étude Roux, Aix-en-Provence")
        self.assertEqual(Tache.objects.filter(vente=vente, genre="rendez_vous", faite_le__isnull=True).count(), 1)
        vente = self._dire(vente, apres)
        a_l_acheteur, au_vendeur = self._messages(self.acheteur)[-1], self._messages(self.personne)[-1]
        for mot in ("clés", "compteurs"):
            self.assertIn(mot, au_vendeur)
        self.assertIn("virement", a_l_acheteur)
        self.assertEqual(ventes.etape(vente, apres), "acter")
        le_jour = acte + timedelta(hours=3)
        vente = ventes.noter(vente, self.titulaire, "acter", maintenant=le_jour, acte_le=acte.date())
        self.assertEqual(vente.etat, "acte")
        self.assertEqual(vente.mandat.__class__.objects.get(pk=vente.mandat_id).etat, "vendu")
        self.assertEqual(Recherche.objects.get(personne=self.acheteur).etat, "a_achete")
        vente = self._dire(vente, le_jour)
        self.assertTrue(vente.close_le)
        self.assertFalse(Tache.objects.filter(vente=vente, faite_le__isnull=True).exists())
        page = self.client.get(self.adresse)
        self.assertContains(page, "Vendue")
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "Vendue le")
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "echouer", pourquoi="preemption", comment="par courriel")

    def test_sans_pret_rien_ne_parle_de_pret(self):
        vente = self._acceptee_comptant()
        self._signe(vente, pret_avant=None)
        vente.refresh_from_db()
        self.assertIsNone(vente.pret_avant)
        for texte in self._messages(self.acheteur)[-1:] + self._messages(self.personne)[-1:]:
            self.assertNotIn("prêt", texte)
        self.assertNotIn("Prêt accordé", [p["nom"] for p in ventes.points(vente)])
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "echouer", pourquoi="pret_refuse", comment="par courriel")

    def _acceptee_comptant(self):
        Vente.objects.all().delete()
        self.vente.offre.delete()
        return self._acceptee(financement="comptant", apport=850000)

    def test_la_vente_n_aboutit_pas(self):
        # Avant le compromis : il faut dire qui renonce, par quel écrit, et l'écrit de chacun des deux acheteurs.
        for dit, mot in (({}, "pourquoi"), ({"pourquoi": "retractation"}, "pourquoi"),
                         ({"pourquoi": "offre_abandonnee", "comment": "par SMS"}, "qui renonce"),
                         ({"pourquoi": "offre_abandonnee", "par": "acheteur"}, "par quel écrit"),
                         ({"pourquoi": "offre_abandonnee", "par": "acheteur", "comment": "par SMS"}, "de chacun")):
            self.assertContains(self.client.post(self.adresse, dict(dit, action="echouer")), mot)
        self._jusqu_au_compromis()
        self.client.post(self.adresse, {"action": "echouer", "pourquoi": "offre_abandonnee", "par": "acheteur",
                                        "comment": "par SMS", "tous": "1"})
        vente = Vente.objects.get()
        self.assertEqual(vente.etat, "offre_abandonnee")
        rendez_vous = Tache.objects.get(vente=vente, genre="rendez_vous")
        self.assertTrue(rendez_vous.annulee_le)
        self.assertEqual(ventes.etape(vente), "echec:vendeur")
        _, _, _, texte = ventes.message(vente, "echec:vendeur", self.titulaire)
        self.assertIn("renonce", texte)
        self.assertIn("Je vous appelle aujourd’hui", texte)
        vente = self._dire(vente)
        self.assertTrue(Tache.objects.filter(vente=vente, genre="appel", personne=self.personne, faite_le__isnull=True).exists())
        a_l_acheteur = self._messages(self.acheteur)[-1]
        self.assertIn("signature", a_l_acheteur)  # le rendez-vous qu'il connaissait est annulé, et c'est écrit
        self.assertTrue(vente.close_le)
        self.assertContains(self.client.get(self.adresse), "Vente non aboutie")
        self.assertEqual(Recherche.objects.get(personne=self.acheteur).etat, "en_visites")
        # La maison peut recevoir une nouvelle offre.
        self.assertContains(self.client.get(self.nouvelle_offre), "Marc Jourdan")

    def test_retractation_et_pret_refuse(self):
        vente = self._signe()
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "echouer", pourquoi="offre_abandonnee", par="acheteur", comment="par SMS", tous=True)
        vente = ventes.noter(vente, self.titulaire, "echouer", pourquoi="retractation", comment="sur papier signé")
        self.assertEqual(vente.etat, "retractation")
        _, _, _, texte = ventes.message(vente, "echec:vendeur", self.titulaire)
        self.assertIn("rétract", texte)
        self.assertIn("aucune raison", texte)
        self._dire(vente)
        self.assertIn("vingt et un jours", self._messages(self.acheteur)[-1])

    def test_pret_refuse_apres_le_delai(self):
        vente = self._signe(jours=14)
        vente = ventes.noter(vente, self.titulaire, "retractation")
        vente = self._dire(vente)
        with self.assertRaises(ValidationError):  # le délai est passé et confirmé : plus de rétractation ici
            ventes.noter(vente, self.titulaire, "echouer", pourquoi="retractation", comment="par courriel")
        self.assertContains(self.client.get(self.adresse), "Prêt de l’acheteur attendu")
        self.assertNotContains(self.client.get(self.adresse), "L’acheteur se rétracte")
        vente = ventes.noter(vente, self.titulaire, "echouer", pourquoi="pret_refuse", comment="par courriel")
        _, _, _, texte = ventes.message(vente, "echec:vendeur", self.titulaire)
        self.assertIn("prêt", texte)
        self.assertNotIn("400", texte)  # l'apport ne se dit jamais

    def test_pret_en_retard_et_signature_deplacee(self):
        vente = self._signe(jours=14, pret_avant=timezone.localdate() + timedelta(days=3))
        vente = ventes.noter(vente, self.titulaire, "retractation")
        vente = self._dire(vente)
        self.assertFalse(ventes.en_retard(vente))
        tard = self.maintenant + timedelta(days=5)
        self.assertTrue(ventes.en_retard(vente, tard))
        vente = ventes.noter(vente, self.titulaire, "pret", obtenu_le=timezone.localdate(), comment="par SMS")
        vente = self._dire(vente)
        quand = self.maintenant + timedelta(days=30)
        vente = ventes.noter(vente, self.titulaire, "date_acte", quand=quand, lieu="Étude Roux, Aix")
        vente = self._dire(vente)
        self.assertEqual(ventes.etape(vente), "acter")
        # Déplacée : c'est à redire aux deux, et le message rappelle l'ancien moment.
        vente = ventes.noter(vente, self.titulaire, "date_acte", quand=quand + timedelta(days=2), lieu="Étude Roux, Aix")
        self.assertEqual(ventes.etape(vente), "acte_date:acheteur")
        _, _, _, texte = ventes.message(vente, "acte_date:acheteur", self.titulaire)
        self.assertIn(ventes._jour(timezone.localdate(quand)), texte)
        self.assertIn(ventes._jour(timezone.localdate(quand + timedelta(days=2))), texte)
        self.assertEqual(Tache.objects.filter(vente=vente, genre="rendez_vous", faite_le__isnull=True).count(), 1)
        # Depuis l'agenda, cette signature ne se déplace pas et ne s'annule pas.
        from agence import agenda
        rendez_vous = Tache.objects.get(vente=vente, genre="rendez_vous", faite_le__isnull=True)
        with self.assertRaises(ValidationError):
            agenda.annuler(rendez_vous, self.titulaire, "agence", "")
        self.assertEqual(self.client.get(reverse("rendez_vous", args=[rendez_vous.pk])).status_code, 302)

    def test_controle_refuse_et_cloisonnement(self):
        ventes.noter(self.vente, self.titulaire, "notaires", vendeur="Maître Roux", acheteur="Maître Blanc, Marseille")
        with self.assertRaises(ValidationError):
            self._controle(accepte=False)
        self._controle(accepte=False, decision="Pièce illisible")
        self.assertEqual(ventes.etape(Vente.objects.get()), "controle")
        self.assertContains(self.client.get(self.adresse), "Refus noté")
        with self.assertRaises(ValidationError):  # après un refus, il faut une décision écrite
            self._controle()
        self._controle(decision="Pièce revue en original")
        self.assertEqual(ventes.etape(Vente.objects.get()), "dossier")
        # Un négociateur qui ne suit pas la maison ne voit pas la vente.
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(self.adresse).status_code, 404)
        self.assertEqual(self.client.post(self.adresse, {"action": "dossier"}).status_code, 404)
        self.assertIsNone(Vente.objects.get().dossier_notaire_envoye_le)

    def test_rien_n_est_ecrit_deux_fois_et_chaque_etape_a_sa_tache(self):
        vente = self._jusqu_au_compromis()
        avant = Echange.objects.filter(canal="message").count()
        ventes.noter(vente, self.titulaire, "dire")  # second appui
        self.assertEqual(Echange.objects.filter(canal="message").count(), avant)
        ouvertes = Tache.objects.filter(vente=vente, faite_le__isnull=True, genre="")
        self.assertEqual([t.titre for t in ouvertes], ["Vente : noter le compromis signé"])
        for adresse in ("x" * 300, "a\x00b"):
            self.assertIn(self.client.post(self.adresse, {"action": "notaires", "vendeur": adresse}).status_code, (200, 302))
