"""Le suivi d'une vente, de l'offre acceptée à l'acte : ce qui se note, et ce que chacun lit."""
from datetime import date, datetime, timedelta

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from agence import horaires, offres, ventes
from agence.models import Controle, Echange, Offre, Recherche, Tache, Vente

from . import test_offres


def ouvrable(quand):
    """Le même moment, repoussé au premier jour qui n'est ni un dimanche ni un jour férié : les essais passent toute
    l'année, y compris neuf jours avant le 1er janvier."""
    for _ in range(4):
        jour = timezone.localdate(quand)
        if jour.weekday() != 6 and not horaires.est_ferie(jour):
            break
        quand += timedelta(days=1)
    return quand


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
            sans_texte = ventes.message(vente, None, self.titulaire, quand) is None
            vente = ventes.noter(vente, self.titulaire, "dire", maintenant=quand,
                                 vu=offres.empreinte(ventes.etape(vente, quand)) if sans_texte else None)
        return vente

    def _controle(self, vente=None, **plus):
        return ventes.noter(vente or self.vente, self.titulaire, "controle", **dict(dict(
            piece=self._piece(), ne_le=date(1980, 5, 2), ne_a="Lyon", reponses={}, risque="faible", gel=True, decision="",
            accepte=True, second=True), **plus))

    def _jusqu_au_compromis(self, vente=None, signe=None):
        vente = vente or self.vente
        ventes.noter(vente, self.titulaire, "notaires", vendeur="Maître Roux, Aix-en-Provence", meme=True)
        self._controle(vente)
        ventes.noter(vente, self.titulaire, "dossier")
        ventes.noter(vente, self.titulaire, "date_compromis", quand=ouvrable(self.maintenant + timedelta(days=9)),
                     lieu="Étude Roux, 3 cours Mirabeau, Aix-en-Provence")
        return self._dire(vente)

    def _signe(self, vente=None, jours=0, **plus):
        vente = vente or self.vente
        self._jusqu_au_compromis(vente)
        jour = timezone.localdate() - timedelta(days=jours)
        for _ in range(3):  # jamais un dimanche ni un jour férié
            if jour.weekday() == 6 or horaires.est_ferie(jour):
                jour -= timedelta(days=1)
        Offre.objects.filter(pk=vente.offre_id).update(reponse_le=timezone.now() - timedelta(days=jours + 5))
        dates = dict(dict(signe_le=jour, notifie_le=jour, pret_avant=timezone.localdate() + timedelta(days=60),
                          acte_avant=timezone.localdate() + timedelta(days=95)), **plus)
        ventes.noter(vente, self.titulaire, "signer", **dates)
        ventes.noter(vente, self.titulaire, "remise", notifie_le=dates["notifie_le"])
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
        self.assertContains(self.client.get(self.adresse), "Identité à vérifier")
        # Pas de dossier chez le notaire sans contrôle de l'acheteur.
        self.client.post(self.adresse, {"action": "dossier"})
        self.assertIsNone(Vente.objects.get().dossier_notaire_envoye_le)
        controle = {"action": "controle", "piece": self._piece(), "ne_le": "02051980", "ne_a": "Lyon", "risque": "faible"}
        self.assertContains(self.client.post(self.adresse, controle), "registre des gels")
        self.assertContains(self.client.post(self.adresse, dict(controle, gel="1", q_fonds="1")), "ne peut pas être")
        self.assertContains(self.client.post(self.adresse, dict(controle, gel="1")), "Ils sont deux")
        self.client.post(self.adresse, dict(controle, gel="1", second="1"))
        self.assertTrue(Controle.objects.get(personne=self.acheteur).valide)
        page = self.client.get(self.adresse)
        self.assertContains(page, "Le dossier est parti chez le notaire")
        for mot in ("Au notaire : le\u00a0dossier de la vente", "42\u00a0500\u00a0€", "à la charge du vendeur"):
            self.assertContains(page, mot)
        self.client.post(self.adresse, {"action": "dossier"})
        quand = ouvrable((timezone.localtime() + timedelta(days=9)).replace(hour=14, minute=30, second=0, microsecond=0))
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
            if a_qui == "acheteur":  # il a un courriel : le SMS ne porte que la date et le lieu
                self.assertContains(page, "Rappel par SMS")
            self.assertContains(self.client.post(self.adresse, {"action": "dire", "empreinte": "faux"}), "Le texte a changé")
            self.client.post(self.adresse, {"action": "dire", "empreinte": offres.empreinte(texte)})
            self.assertEqual(self._messages(self.acheteur if a_qui == "acheteur" else self.personne)[-1], texte)
        self.assertContains(self.client.get(self.adresse), "Compromis à signer")
        jour = timezone.localdate()
        saisie = {"action": "signer", "signe_le": jour.isoformat(),
                  "pret_avant": (jour + timedelta(days=60)).isoformat(), "acte_avant": (jour + timedelta(days=95)).isoformat()}
        self.assertContains(self.client.post(self.adresse, dict(saisie, pret_avant="")), "date limite du prêt")
        self.client.post(self.adresse, saisie)
        self.assertContains(self.client.get(self.adresse), "Remise du compromis à noter")
        self.assertContains(self.client.post(self.adresse, {"action": "remise"}), "dix jours")
        self.client.post(self.adresse, {"action": "remise", "notifie_le": jour.isoformat()})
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
        self.assertEqual(attente.pour_le, ventes.confirmation_du_delai(vente))
        self.assertGreaterEqual((timezone.localdate(attente.pour_le) - fin).days, 3)
        # Les promesses datées ont leur tâche : le point sur le prêt, le dépôt de garantie.
        suivis = [t.titre for t in Tache.objects.filter(vente=vente, genre="suivi", faite_le__isnull=True)]
        self.assertTrue(any("point sur le prêt" in t for t in suivis) and any("dépôt de garantie" in t for t in suivis), suivis)
        point = Tache.objects.get(vente=vente, genre="suivi", titre__contains="point sur le prêt")
        self.assertIn(ventes._jour(timezone.localdate(point.pour_le)), self._messages(self.acheteur)[-1])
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
        self.assertIn("vous engage", self._messages(self.acheteur)[-1])
        self.assertEqual(ventes.etape(vente, apres), "pret")
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "pret", maintenant=apres, obtenu_le=apres.date())
        vente = ventes.noter(vente, self.titulaire, "pret", maintenant=apres, obtenu_le=apres.date(), comment="par courriel")
        self.assertFalse(Tache.objects.filter(vente=vente, genre="suivi", titre__contains="point sur le prêt", faite_le__isnull=True).exists())
        vente = self._dire(vente, apres)
        self.assertIn("onzième jour", self._messages(self.acheteur)[-1])
        au_vendeur = self._messages(self.personne)[-1]
        self.assertIn("prêt", au_vendeur)
        self.assertNotIn(ventes._jour(apres.date()), au_vendeur)  # la date de l'offre de prêt ne regarde pas le vendeur
        with self.assertRaises(ValidationError):  # pas d'acte avant le onzième jour après l'offre de prêt
            ventes.noter(vente, self.titulaire, "date_acte", maintenant=apres, quand=apres + timedelta(days=6), lieu="Étude")
        self.assertEqual(ventes.etape(vente, apres), "date_acte")
        acte = apres + timedelta(days=40)
        acte += timedelta(days=1 if acte.weekday() == 6 else 0)
        vente = ventes.noter(vente, self.titulaire, "date_acte", maintenant=apres, quand=acte, lieu="Étude Roux, Aix-en-Provence")
        self.assertEqual(Tache.objects.filter(vente=vente, genre="rendez_vous", faite_le__isnull=True).count(), 1)
        self.assertTrue(Tache.objects.filter(vente=vente, genre="suivi", titre__contains="facture d’honoraires").exists())
        vente = self._dire(vente, apres)
        visite = Tache.objects.get(vente=vente, genre="suivi", titre__contains="visite avant l’acte", faite_le__isnull=True)
        self.assertIn(ventes._jour(timezone.localdate(visite.pour_le)), self._messages(self.acheteur)[-1])
        a_l_acheteur, au_vendeur = self._messages(self.acheteur)[-1], self._messages(self.personne)[-1]
        for mot in ("clés", "compteurs"):
            self.assertIn(mot, au_vendeur)
        self.assertIn("virement", a_l_acheteur)
        self.assertEqual(ventes.etape(vente, apres), "acter")
        le_jour = acte + timedelta(hours=3)
        with self.assertRaises(ValidationError):  # pas avant le rendez-vous annoncé
            ventes.noter(vente, self.titulaire, "acter", maintenant=acte - timedelta(hours=1), acte_le=acte.date())
        vente = ventes.noter(vente, self.titulaire, "acter", maintenant=le_jour, acte_le=acte.date())
        self.assertEqual(vente.etat, "acte")
        self.assertEqual(vente.mandat.__class__.objects.get(pk=vente.mandat_id).etat, "vendu")
        self.assertEqual(Recherche.objects.get(personne=self.acheteur).etat, "a_achete")
        vente = self._dire(vente, le_jour)
        self.assertTrue(vente.close_le)
        self.assertCountEqual([t.titre for t in Tache.objects.filter(vente=vente, faite_le__isnull=True)],
                              ["Envoyer la facture d’honoraires au notaire", "Vérifier que les honoraires sont encaissés",
                               ventes.AVIS_TACHE, ventes.AVIS_TACHE_ACTE])
        # L'acte signé se redit au vendeur par un écrit avec preuve, même dossier clos ; la tâche se ferme par la preuve.
        self.assertEqual(ventes.avis_au_vendeur(vente, "acte"), vente.acte_le + timedelta(days=8))
        # La lettre du compromis, jamais notée, reste due après l'acte : sa tâche ne s'est pas fermée seule.
        self.assertIsNotNone(ventes.avis_au_vendeur(vente))
        self.assertTrue(Tache.objects.filter(vente=vente, titre=ventes.AVIS_TACHE, faite_le__isnull=True).exists())
        ventes.noter_l_avis(vente, self.titulaire, "remis", le=vente.compromis_le, maintenant=le_jour)
        with self.assertRaises(ValidationError):  # rien à corriger tant que rien n'est noté
            ventes.noter_l_avis(vente, self.titulaire, "remis", temps="acte", corriger=True, maintenant=le_jour)
        lettre = ventes.lettre_d_avis(vente, "acte", self.titulaire)
        self.assertIn("Objet : acte de vente signé", lettre)
        self.assertIn("honoraires", lettre)
        tache = Tache.objects.get(vente=vente, titre=ventes.AVIS_TACHE_ACTE)
        self.client.force_login(self.titulaire)
        self.assertRedirects(self.client.post(reverse("tache_faite", args=[tache.pk])),
                             reverse("vente", args=[vente.pk]) + "?avis=acte#avis-acte", fetch_redirect_response=False)
        page = self.client.get(reverse("vente", args=[vente.pk]) + "?avis=acte")
        self.assertContains(page, "Informer le vendeur que l’acte est signé")
        with self.assertRaises(ValidationError):
            ventes.noter_l_avis(vente, self.titulaire, "recommande", temps="acte")
        ventes.noter_l_avis(vente, self.titulaire, "recommande", reference="1A 234 567 8901 2", temps="acte",
                            maintenant=le_jour + timedelta(days=1))
        vente.refresh_from_db()
        tache.refresh_from_db()
        self.assertEqual(vente.vendeur_avise_acte_reference, "1A 234 567 8901 2")
        self.assertIsNotNone(tache.faite_le)
        self.assertContains(self.client.get(reverse("vente", args=[vente.pk])), "Vendeur informé de l’acte le")
        page = self.client.get(self.adresse)
        self.assertContains(page, "Vendue")
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "Vendue le")
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "echouer", pourquoi="preemption", comment="par courriel")
        self.assertEqual(ventes.noter(vente, self.titulaire, "dire").pk, vente.pk)  # second appui : sans alerte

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
        self.assertIn("Je vous appelle", texte)  # aujourd’hui avant 17 h, sinon le prochain jour ouvré
        vente = self._dire(vente)
        self.assertTrue(Tache.objects.filter(vente=vente, genre="appel", personne=self.personne, faite_le__isnull=True).exists())
        a_l_acheteur = self._messages(self.acheteur)[-1]
        self.assertIn("signature du", a_l_acheteur)  # le rendez-vous qu'il connaissait est annulé, et c'est écrit
        self.assertNotIn("Je vous appelle", a_l_acheteur)  # c'est lui qui renonce : pas de relance
        self.assertTrue(vente.close_le)
        self.assertContains(self.client.get(self.adresse), "Vente arrêtée")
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
        self.assertIn("rétractation écrite", texte)
        self.assertIn("aucune raison", texte)
        self.assertIn("Vous ne devez rien", texte)
        self._dire(vente)
        self.assertIn("vingt et un jours", self._messages(self.acheteur)[-1])

    def test_pret_refuse_apres_le_delai(self):
        vente = self._signe(jours=14)
        vente = ventes.noter(vente, self.titulaire, "retractation")
        vente = self._dire(vente)
        with self.assertRaises(ValidationError):  # le délai est passé et confirmé : plus de rétractation ici
            ventes.noter(vente, self.titulaire, "echouer", pourquoi="retractation", comment="par courriel")
        self.assertContains(self.client.get(self.adresse), "Prêt attendu")
        self.assertNotContains(self.client.get(self.adresse), "L’acheteur se rétracte")
        vente = ventes.noter(vente, self.titulaire, "echouer", pourquoi="pret_refuse", comment="par courriel")
        _, _, _, texte = ventes.message(vente, "echec:vendeur", self.titulaire)
        self.assertIn("le notaire confirme", texte)
        self.assertIn("Vous ne devez rien", texte)
        self.assertNotIn("banque", texte)
        self.assertNotIn("400", texte)  # l'apport ne se dit jamais

    def test_pret_en_retard_et_signature_deplacee(self):
        vente = self._signe(jours=14, pret_avant=timezone.localdate() + timedelta(days=3))
        # Dix jours avant la date du prêt, c'est déjà passé : le point promis est daté du prochain jour travaillé.
        point = Tache.objects.get(vente=vente, genre="suivi", titre__contains="point sur le prêt")
        self.assertGreater(timezone.localdate(point.pour_le), timezone.localdate())
        self.assertIn(ventes._jour(timezone.localdate(point.pour_le)), self._messages(self.acheteur)[-1])
        self.assertNotIn("vous pouvez vous rétracter", self._messages(self.acheteur)[-1])  # ce délai est déjà passé
        vente = ventes.noter(vente, self.titulaire, "retractation")
        vente = self._dire(vente)
        self.assertFalse(ventes.en_retard(vente))
        tard = self.maintenant + timedelta(days=5)
        self.assertTrue(ventes.en_retard(vente, tard))
        self.assertEqual(ventes.statut(vente, tard)[0], "Délai du prêt dépassé")
        # Un avenant prolonge le prêt : la date se corrige, et le message d'après compromis est à redire.
        vente = ventes.noter(vente, self.titulaire, "corriger", pret_avant=timezone.localdate() + timedelta(days=20))
        self.assertEqual(ventes.etape(vente), "signe:acheteur")
        self.assertIn("Je corrige les dates", ventes.message(vente, None, self.titulaire)[3])
        vente = self._dire(vente)
        vente = ventes.noter(vente, self.titulaire, "pret", obtenu_le=timezone.localdate(), comment="par SMS")
        vente = self._dire(vente)
        quand = self.maintenant + timedelta(days=30)
        vente = ventes.noter(vente, self.titulaire, "date_acte", quand=quand, lieu="Étude Roux, Aix")
        vente = self._dire(vente)
        self.assertEqual(ventes.etape(vente), "acter")
        # Déplacée : c'est à redire aux deux, et le message rappelle l'ancien moment.
        vente = ventes.noter(vente, self.titulaire, "date_acte", quand=ouvrable(quand + timedelta(days=2)), lieu="Étude Roux, Aix")
        self.assertEqual(ventes.etape(vente), "acte_date:acheteur")
        _, _, _, texte = ventes.message(vente, "acte_date:acheteur", self.titulaire)
        self.assertIn(ventes._jour(timezone.localdate(quand)), texte)
        self.assertIn(ventes._jour(timezone.localdate(ouvrable(quand + timedelta(days=2)))), texte)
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
        self.assertContains(self.client.get(self.adresse), "Refus déjà noté")
        with self.assertRaises(ValidationError):  # après un refus, il faut une décision écrite
            self._controle()
        self._controle(decision="Pièce revue en original")
        self.assertEqual(ventes.etape(Vente.objects.get()), "dossier")
        # Un refus noté après une validation bloque de nouveau le dossier.
        self._controle(accepte=False, decision="Doute sur l’origine des fonds")
        self.assertEqual(ventes.etape(Vente.objects.get()), "controle")
        ventes.noter(Vente.objects.get(), self.titulaire, "dossier")
        self.assertIsNone(Vente.objects.get().dossier_notaire_envoye_le)
        self._controle(decision="Fonds justifiés par le notaire")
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

    def test_vente_du_bien_de_l_acheteur_preemption_et_autre_cas(self):
        Vente.objects.all().delete()
        self.vente.offre.delete()
        vente = self._acceptee(financement="vente_prealable")
        self._jusqu_au_compromis(vente)
        self.assertIn("bien vendu", self._messages(self.personne)[-1])
        vente = self._signe_apres(vente)
        self.assertIn("celle de leur bien", self._messages(self.personne)[-1])
        vente = ventes.noter(vente, self.titulaire, "retractation")
        self.assertIn("la vente de leur bien", ventes.message(vente, None, self.titulaire)[3])
        vente = self._dire(vente)
        self.assertEqual(ventes.etape(vente), "condition")
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "date_acte", quand=self.maintenant + timedelta(days=30), lieu="Étude")
        # Sans prêt et délai passé : il reste une sortie, réservée au titulaire, avec une phrase.
        self.assertEqual(ventes.echecs_possibles(vente), ["preemption", "annulee"])
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.nego, "echouer", pourquoi="annulee", comment="par courriel", motif="Le bien ne se vend pas")
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "echouer", pourquoi="annulee", comment="par courriel")
        arretee = ventes.noter(vente, self.titulaire, "echouer", pourquoi="annulee", comment="par courriel",
                               motif="Condition de vente du bien non réalisée")
        self.assertEqual(arretee.etat, "annulee")
        self.assertIn("s’arrête", ventes.message(arretee, None, self.titulaire)[3])

    def test_la_tache_d_avis_au_vendeur_se_pose_a_la_signature_et_se_ferme_par_sa_preuve(self):
        vente = self._signe()
        tache = Tache.objects.get(vente=vente, titre=ventes.AVIS_TACHE, faite_le__isnull=True)
        reponse = self.client.post(reverse("tache_faite", args=[tache.pk]))
        self.assertRedirects(reponse, reverse("vente", args=[vente.pk]) + "?avis=compromis#avis", fetch_redirect_response=False)
        tache.refresh_from_db()
        self.assertIsNone(tache.faite_le)
        ventes.noter_l_avis(Vente.objects.get(pk=vente.pk), self.titulaire, "remis")
        tache.refresh_from_db()
        self.assertIsNotNone(tache.faite_le)

    def _signe_apres(self, vente):
        jour = timezone.localdate() - timedelta(days=14)
        jour -= timedelta(days=1 if jour.weekday() == 6 or horaires.est_ferie(jour) else 0)
        Offre.objects.filter(pk=vente.offre_id).update(reponse_le=timezone.now() - timedelta(days=20))
        ventes.noter(vente, self.titulaire, "signer", signe_le=jour, acte_avant=timezone.localdate() + timedelta(days=95))
        ventes.noter(vente, self.titulaire, "remise", notifie_le=jour)
        return self._dire(vente)

    def test_preemption_la_maison_n_est_pas_remise_en_vente(self):
        from agence.models import Personne
        autre = Personne.objects.create(nom="Vidal", prenom="Lucie", telephone="06 39 98 00 71")
        Vente.objects.all().delete()
        self.vente.offre.delete()
        refusee = self._offre(montant=840000, acheteur=autre, financement="comptant", apport=840000)
        offres.noter(offres.noter(refusee, self.titulaire, "transmettre"), self.titulaire, "accuse")
        self.vente = self._acceptee()
        self.adresse = reverse("vente", args=[self.vente.pk])
        type(refusee).objects.filter(pk=refusee.pk).update(motif="Une autre offre est acceptée", etat="refusee")
        vente = self._signe(jours=14)
        vente = ventes.noter(vente, self.titulaire, "echouer", pourquoi="preemption", comment="par courriel")
        self.assertFalse(Tache.objects.filter(titre__contains="de nouveau à vendre").exists())
        texte = ventes.message(vente, "echec:vendeur", self.titulaire)[3]
        self.assertNotIn("de nouveau à vendre", texte)
        self.assertIn("prend fin", texte)
        self._dire(vente)
        self.assertNotContains(self.client.get(self.adresse), "nouvelles offres")

    def test_dimanche_sans_telephone_et_represente(self):
        ici = timezone.localtime(self.maintenant)  # le dimanche d'ici, pas celui du méridien de Greenwich
        dimanche = ici + timedelta(days=(6 - ici.weekday()) % 7 or 7)
        self.assertEqual(timezone.localtime(ventes._ouvre(dimanche)).weekday(), 0)
        self._jusqu_au_compromis()
        vente = ventes.noter(Vente.objects.get(), self.titulaire, "echouer", maintenant=dimanche, pourquoi="offre_abandonnee",
                             par="vendeur", comment="par SMS", tous=True)
        vente = ventes.noter(vente, self.titulaire, "dire", maintenant=dimanche)
        texte = ventes.message(vente, None, self.titulaire, dimanche)[3]
        self.assertIn("Je vous appelle", texte)
        self.assertNotIn("aujourd’hui", texte)
        vente = ventes.noter(vente, self.titulaire, "dire", maintenant=dimanche)
        for tache in Tache.objects.filter(vente=vente, faite_le__isnull=True):
            self.assertNotEqual(timezone.localtime(tache.pour_le).weekday(), 6, tache.titre)
        self.assertEqual(Tache.objects.filter(vente=vente, genre="appel", faite_le__isnull=True).count(), 2)
        # Sans téléphone, on ne promet pas d'appel.
        self.personne.telephone = ""
        self.personne.save()
        self.assertNotIn("Je vous appelle", ventes.message(Vente.objects.get(), "echec:vendeur", self.titulaire)[3])

    def test_vendeur_represente_un_seul_appui(self):
        from agence.models import Journal, Proprietaire
        ventes.noter(self.vente, self.titulaire, "notaires", vendeur="Maître Roux", meme=True)
        self._controle()
        ventes.noter(Vente.objects.get(), self.titulaire, "dossier")
        ventes.noter(Vente.objects.get(), self.titulaire, "date_compromis", quand=ouvrable(self.maintenant + timedelta(days=9)), lieu="Étude")
        ventes.noter(Vente.objects.get(), self.titulaire, "dire")
        Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre=Proprietaire.Titre.PROTEGE,
                                    represente_par="Me Garde")
        vente = Vente.objects.get()
        self.assertEqual(ventes.etape(vente), "compromis:vendeur")
        self.assertIsNone(ventes.message(vente, None, self.titulaire))
        page = self.client.get(self.adresse)
        self.assertContains(page, "C’est dit à son représentant")
        ventes.noter(vente, self.titulaire, "dire")  # sans l'empreinte de l'écran : rien n'est noté
        self.assertEqual(ventes.etape(Vente.objects.get()), "compromis:vendeur")
        self.client.post(self.adresse, {"action": "dire", "empreinte": offres.empreinte("compromis:vendeur")})
        self.assertEqual(ventes.etape(Vente.objects.get()), "signer")
        self.assertTrue(Journal.objects.filter(action="dit au représentant").exists())
        self.client.post(self.adresse, {"action": "dire", "empreinte": offres.empreinte("compromis:vendeur")})
        self.assertEqual(ventes.etape(Vente.objects.get()), "signer")

    def test_deuxieme_passage_du_contradicteur(self):
        vente = self._signe(jours=14)
        fige = vente.acte_prevu_le
        # 1. La date de l'acte corrigée avant d'être fixée se redit aux deux.
        vente = ventes.noter(vente, self.titulaire, "retractation")
        vente = self._dire(vente)
        self.assertFalse(ventes.a_dire(vente, "vendeur", "signe"))
        plus_tard = fige + timedelta(days=14)
        vente = ventes.noter(vente, self.titulaire, "corriger", signe_le=vente.compromis_le,
                             notifie_le=vente.compromis_notifie_le, pret_avant=vente.pret_avant, acte_avant=plus_tard)
        self.assertTrue(ventes.a_dire(vente, "vendeur", "signe") and ventes.a_dire(vente, "acheteur", "signe"))
        # 3. Le délai confirmé par le notaire n'est plus annoncé comme en attente.
        texte = ventes.message(vente, "signe:vendeur", self.titulaire)[3]
        self.assertIn("le notaire a confirmé", texte)
        self.assertNotIn("je vous écris dès que le notaire", texte)
        vente = self._dire(vente)
        # 10. Le compromis ne se date pas après l'offre de prêt.
        vente = ventes.noter(vente, self.titulaire, "pret", obtenu_le=timezone.localdate(), comment="par courriel")
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "corriger", signe_le=timezone.localdate() + timedelta(days=0),
                         notifie_le=timezone.localdate(), pret_avant=vente.pret_avant, acte_avant=plus_tard)
        vente = self._dire(vente)
        # 8. Pas de signature un dimanche.
        dimanche = plus_tard + timedelta(days=(6 - plus_tard.weekday()) % 7)
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "date_acte", quand=timezone.make_aware(datetime.combine(dimanche, datetime.min.time())) + timedelta(hours=10), lieu="Étude Blanc")
        jour = offres._jour_travaille(plus_tard)
        vente = ventes.noter(vente, self.titulaire, "date_acte", lieu="Étude Blanc",
                             quand=timezone.make_aware(datetime.combine(jour, datetime.min.time())) + timedelta(hours=15))
        # 5 et 6. Le rendez-vous passé ne s'annonce plus ; l'acte ne se note pas avant son heure.
        self.assertTrue(ventes.etape(vente).startswith("acte_date"))
        apres = ventes._acte_a(vente) + timedelta(hours=2)
        self.assertEqual(ventes.etape(vente, apres), "acter")
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "acter", acte_le=jour, maintenant=ventes._acte_a(vente) - timedelta(hours=3))
        vente = ventes.noter(vente, self.titulaire, "acter", acte_le=jour, maintenant=apres)
        self.assertTrue(Tache.objects.filter(vente=vente, faite_le__isnull=True, titre__contains="honoraires sont encaissés").exists())

    def test_messages_brefs_et_question_a_l_etude(self):
        vente = self._signe(jours=1)
        self.assertIn("Selon l’endroit", self._messages(self.acheteur)[-1])
        self.assertTrue(Tache.objects.filter(vente=vente, titre__contains="dépôt des demandes de prêt").exists())
        self.assertEqual(Tache.objects.filter(vente=vente, titre__contains="point sur le prêt").count(), 1)

    def test_troisieme_passage_du_contradicteur(self):
        vente = self.vente
        self._jusqu_au_compromis(vente)
        vente = Vente.objects.get(pk=vente.pk)
        # Le compromis ne se note pas le jour du rendez-vous avant son heure, ni avant l'accord, ni un dimanche.
        if timezone.localdate(vente.compromis_prevu_le) == timezone.localdate():
            with self.assertRaises(ValidationError):
                ventes.noter(vente, self.titulaire, "signer", signe_le=timezone.localdate(),
                             pret_avant=timezone.localdate() + timedelta(days=60), acte_avant=timezone.localdate() + timedelta(days=95))
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.titulaire, "signer", signe_le=timezone.localdate() - timedelta(days=40),
                         pret_avant=timezone.localdate() + timedelta(days=60), acte_avant=timezone.localdate() + timedelta(days=95))
        vente = self._signe(vente, jours=14)
        # Avant la confirmation du notaire, l'acheteur ne lit pas « l'achat vous engage désormais ».
        self.assertNotIn("désormais", self._messages(self.acheteur)[-1])
        self.assertIn("vous pouviez vous rétracter", self._messages(self.acheteur)[-1])
        # Un appel « aujourd'hui » ne se promet pas à 22 h 30.
        tard = timezone.localtime().replace(hour=22, minute=30)
        self.assertNotIn("aujourd’hui", ventes._appel_dit(self.acheteur, tard))
        # Sous compromis, un refus de contrôle ne s'enregistre pas en silence.
        with self.assertRaises(ValidationError):
            ventes.noter(vente, self.nego, "controle", accepte=False, decision="Un doute sérieux")

    def test_controle_refuse_l_agence_arrete_sans_mentir(self):
        vente = self.vente
        ventes.noter(vente, self.titulaire, "notaires", vendeur="Maître Roux, Aix", meme=True)
        ventes.noter(vente, self.titulaire, "controle", accepte=False, decision="Fonds sans explication")
        vente = Vente.objects.get(pk=vente.pk)
        self.assertIn("refus_agence", ventes.echecs_possibles(vente))
        for sortie in (dict(pourquoi="refus_agence"), dict(pourquoi="offre_abandonnee", par="acheteur", comment="par SMS", tous=True)):
            with self.assertRaises(ValidationError):  # après un refus, seul le titulaire décide de la suite
                ventes.noter(vente, self.nego, "echouer", **sortie)
        vente = ventes.noter(vente, self.titulaire, "echouer", pourquoi="refus_agence")
        self.assertEqual(vente.etat, "annulee")
        for a_qui in ("vendeur", "acheteur"):
            texte = ventes.message(vente, f"echec:{a_qui}", self.titulaire)[3]
            self.assertIn("met fin à son intervention", texte)
            self.assertNotIn("de nouveau à vendre", texte)
            self.assertNotIn("renonce", texte)
            self.assertNotIn("notaire me confirme", texte)
            self.assertNotIn("doute", texte)

    def test_acte_signe_plus_tot_que_prevu(self):
        vente = self._signe(jours=20)
        vente = ventes.noter(vente, self.titulaire, "retractation")
        vente = self._dire(vente)
        vente = ventes.noter(vente, self.titulaire, "pret", obtenu_le=timezone.localdate() - timedelta(days=12), comment="par courriel")
        vente = self._dire(vente)
        quand = timezone.now() + timedelta(days=9)
        quand += timedelta(days=1 if timezone.localdate(quand).weekday() == 6 or horaires.est_ferie(timezone.localdate(quand)) else 0)
        vente = ventes.noter(vente, self.titulaire, "date_acte", quand=quand, lieu="Étude Roux, Aix")
        vente = self._dire(vente)
        hier = timezone.localdate() - timedelta(days=1)
        hier -= timedelta(days=1 if hier.weekday() == 6 or horaires.est_ferie(hier) else 0)
        vente = ventes.noter(vente, self.titulaire, "acter", acte_le=hier)
        self.assertEqual((vente.etat, vente.acte_le), ("acte", hier))
        self.assertIn(ventes._jour(hier), ventes.message(vente, "acte:vendeur", self.titulaire)[3])

    def test_quatrieme_passage_du_contradicteur(self):
        vente = self.vente
        self._jusqu_au_compromis(vente)  # la date du compromis est dite aux deux
        vente = Vente.objects.get(pk=vente.pk)
        ventes.noter(vente, self.titulaire, "controle", accepte=False, decision="Fonds sans explication")
        vente = ventes.noter(Vente.objects.get(pk=vente.pk), self.titulaire, "echouer", pourquoi="refus_agence")
        for a_qui in ("vendeur", "acheteur"):  # le rendez-vous annoncé est dit annulé
            self.assertIn("est annulé", ventes.message(vente, f"echec:{a_qui}", self.titulaire)[3])

    def test_pas_de_question_a_l_etude_pendant_le_delai(self):
        vente = self._signe(jours=0)
        Vente.objects.filter(pk=vente.pk).update(notaire_vendeur_mel="etude@exemple.fr")
        vente = Vente.objects.get(pk=vente.pk)
        self.assertEqual(ventes.etape(vente), "delai")
        self.assertIsNone(ventes.au_notaire(vente, "delai", self.titulaire))
