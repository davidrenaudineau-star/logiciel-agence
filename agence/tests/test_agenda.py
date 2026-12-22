"""L'agenda : la semaine de l'agent, « Déjà prévu » quand on pose un rendez-vous, déplacer et annuler."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from agence import agenda, courriers
from agence.models import Echange, Journal, Personne, Tache, Visite

from . import test_ecrans


class Agenda(test_ecrans.AcheteursEtVisites):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.titulaire)
        self.adresse = reverse("agenda")

    def _moment(self, jours=3, heure=10, minute=0):
        """Un moment à venir, jamais un dimanche : dans « jours » jours ouvrés environ."""
        quand = (timezone.localtime() + timedelta(days=jours)).replace(hour=heure, minute=minute, second=0, microsecond=0)
        from agence.horaires import est_ferie
        while quand.weekday() == 6 or est_ferie(quand.date()):
            quand += timedelta(days=1)
        return quand

    def _rendez_vous(self, quand, titre="Rendez-vous d’estimation", responsable=None, personne=None, **plus):
        return Tache.objects.create(titre=titre, pour_le=quand, genre="rendez_vous", personne=personne or self.personne,
                                    responsable=responsable or self.titulaire, **plus)

    def _visite_le(self, quand, nom="Jourdan", responsable=None):
        visite = Visite.objects.create(maison=self.maison, responsable=responsable or self.titulaire, creneau=quand,
                                       vendeur_d_accord_le=timezone.now())
        visite.visiteurs.set([self._acheteur(nom=nom).personne])
        return visite

    def _semaine(self, quand):
        return f"{self.adresse}?semaine={agenda.lundi_de(timezone.localdate(quand)).isoformat()}"

    def test_la_semaine_montre_visites_et_rendez_vous_dans_l_ordre(self):
        quand = self._moment(3, 10)
        self._rendez_vous(quand.replace(hour=16), titre="Signature du mandat")
        self._visite_le(quand)
        Tache.objects.create(titre="Relancer le notaire", pour_le=quand.replace(hour=9), responsable=self.titulaire)
        page = self.client.get(self._semaine(quand))
        texte = page.content.decode()
        self.assertContains(page, "Visite avec Marc Jourdan")
        self.assertLess(texte.index("Visite avec Marc Jourdan"), texte.index("Signature du mandat"))
        self.assertContains(page, "1 chose à faire ce jour-là")
        self.assertContains(page, "Relancer le notaire")
        self.assertContains(page, 'aria-current="page"')
        self.assertContains(self.client.get(reverse("aujourd_hui")), reverse("agenda"))  # l'onglet est dans la barre
        # Une adresse abîmée, ou trop lointaine, ramène à cette semaine sans planter.
        for abime in ("n-importe-quoi", "9999-12-31", "0001-01-01", "2026-02-30"):
            self.assertContains(self.client.get(f"{self.adresse}?semaine={abime}"), "Cette semaine")
        self.assertContains(self.client.get(f"{self.adresse}?semaine=2027-05-03"), "jour férié")  # le 8 mai 2027
        self.assertNotContains(self.client.get(f"{self.adresse}?semaine=2027-05-03"), "Visite avec")

    def test_deux_moments_trop_proches_sont_signales_dans_l_agenda(self):
        quand = self._moment(3, 10)
        self._visite_le(quand)
        self._rendez_vous(quand.replace(hour=10, minute=45), titre="Signature du mandat")
        self._rendez_vous(quand.replace(hour=16), titre="Estimation à Rognes")
        page = self.client.get(self._semaine(quand))
        self.assertContains(page, "Trop près de 10 h 45 : Signature du mandat")
        self.assertContains(page, "Trop près de 10 h : Visite avec Marc Jourdan")
        self.assertEqual(page.content.decode().count("Trop près de"), 2)  # celui de 16 h est tranquille

    def test_chacun_son_agenda(self):
        quand = self._moment(3, 10)
        rendez_vous = self._rendez_vous(quand, titre="Estimation du titulaire")
        self._visite_le(quand.replace(hour=15))
        self.client.force_login(self.nego)
        page = self.client.get(self._semaine(quand))
        self.assertNotContains(page, "Estimation du titulaire")
        self.assertNotContains(page, "Visite avec")
        self.assertEqual(self.client.get(reverse("rendez_vous", args=[rendez_vous.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("rendez_vous", args=[rendez_vous.pk]),
                                          {"action": "annuler", "par": "agence"}).status_code, 404)
        # Le rendez-vous d'un collègue ne gêne pas le sien : pas d'avertissement.
        self.assertEqual(agenda.genants(self.nego, quand), [])
        self.client.force_login(self.client_final)
        self.assertEqual(self.client.get(self.adresse).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.adresse).status_code, 302)
        # Le titulaire voit l'agenda de tous, avec le prénom de celui qui y va.
        self._rendez_vous(quand.replace(hour=17), titre="Estimation de la négociatrice", responsable=self.nego)
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(self._semaine(quand)), "Estimation de la négociatrice")

    def test_poser_un_rendez_vous_dit_ce_qui_est_deja_prevu_et_previent(self):
        quand = self._moment(3, 10)
        self._visite_le(quand)
        nouvelle = reverse("nouvelle_tache") + "?genre=rendez_vous&retour=agenda&jour=" + quand.date().isoformat()
        page = self.client.get(nouvelle)
        self.assertContains(page, "Déjà prévu")
        self.assertContains(page, "Nouveau rendez-vous")
        self.assertContains(page, quand.strftime("%Y-%m-%dT10:00"))  # le jour regardé dans l'agenda est proposé
        saisie = {"titre": "Estimation à Rognes", "quand": quand.strftime("%Y-%m-%dT10:30"), "genre": "rendez_vous",
                  "retour": "agenda"}
        page = self.client.post(nouvelle, saisie)
        self.assertContains(page, "ce rendez-vous tombe trop près")
        self.assertContains(page, "Ajouter quand même")
        self.assertFalse(Tache.objects.filter(titre="Estimation à Rognes").exists())
        # « Quand même » ne vaut que pour l'heure avertie : une autre heure trop proche avertit de nouveau.
        autre = dict(saisie, quand=quand.strftime("%Y-%m-%dT10:15"), malgre=saisie["quand"])
        self.assertContains(self.client.post(nouvelle, autre), "ce rendez-vous tombe trop près")
        self.assertRedirects(self.client.post(nouvelle, dict(saisie, malgre=saisie["quand"])), self._semaine(quand))
        self.assertTrue(Tache.objects.filter(titre="Estimation à Rognes", genre="rendez_vous").exists())
        # Avec qui : la personne choisie est rattachée, et celle d'un collègue ne peut pas l'être.
        autre = Personne.objects.create(nom="Secret", prenom="Luc", responsable=self.titulaire)
        libre = dict(saisie, titre="Estimation avec la vendeuse", quand=quand.strftime("%Y-%m-%dT19:30"), avec=self.personne.pk)
        self.client.post(nouvelle, libre)
        self.assertEqual(Tache.objects.get(titre="Estimation avec la vendeuse").personne, self.personne)
        self.client.force_login(self.nego)
        self.client.post(nouvelle, dict(libre, titre="Chez un autre", avec=autre.pk))
        self.assertFalse(Tache.objects.filter(titre="Chez un autre").exists())
        self.client.force_login(self.titulaire)
        # Une simple tâche à la même heure ne prévient pas, et un moment libre non plus.
        self.client.post(nouvelle, {"titre": "Appeler le notaire", "quand": saisie["quand"], "genre": ""})
        self.assertTrue(Tache.objects.filter(titre="Appeler le notaire", genre="").exists())
        self.client.post(nouvelle, {"titre": "Signature", "quand": quand.strftime("%Y-%m-%dT16:00"), "genre": "rendez_vous"})
        self.assertTrue(Tache.objects.filter(titre="Signature").exists())

    def test_joint_previent_aussi_et_garde_la_saisie(self):
        quand = self._moment(3, 10)
        self._rendez_vous(quand, titre="Signature du mandat")
        appel = Tache.objects.create(titre="Rappeler", pour_le=timezone.now(), genre="appel", personne=self.personne,
                                     responsable=self.titulaire)
        joint = reverse("appel_abouti", args=[appel.pk])
        self.assertContains(self.client.get(joint), "Déjà prévu")
        saisie = {"note": "Veut vendre avant l’été.", "suite": "rendez_vous", "quand": quand.strftime("%Y-%m-%dT11:00")}
        page = self.client.post(joint, saisie)
        self.assertContains(page, "« Signature du mandat » à 10 h")
        self.assertContains(page, "Veut vendre avant l’été.")  # la note n'est pas perdue
        self.assertContains(page, "Enregistrer quand même")
        appel.refresh_from_db()
        self.assertIsNone(appel.faite_le)
        # Un rappel à la même heure n'est pas un rendez-vous : il ne prévient pas.
        self.assertRedirects(self.client.post(joint, dict(saisie, suite="relance")), reverse("aujourd_hui"))

    def test_deplacer_un_rendez_vous_et_le_redire(self):
        quand = self._moment(3, 10)
        rendez_vous = self._rendez_vous(quand, maison=self.maison)
        self._visite_le(quand.replace(hour=15))
        fiche = reverse("rendez_vous", args=[rendez_vous.pk])
        page = self.client.get(fiche)
        Personne.objects.filter(pk=self.personne.pk).update(telephone="06 39 98 00 11")
        self.personne.refresh_from_db()
        page = self.client.get(fiche)
        for attendu in ("Déplacer le rendez-vous", "Déjà prévu", "Confirmer par message", "Annuler ce rendez-vous"):
            self.assertContains(page, attendu)
        # Dans le passé, ou sans heure : refusé.
        self.assertContains(self.client.post(fiche, {"action": "deplacer", "quand": "2020-01-06T10:00"}), "déjà passé")
        self.assertContains(self.client.post(fiche, {"action": "deplacer", "quand": "demain"}), "Indiquez le jour")
        # Trop près de la visite : averti, puis gardé au second appui.
        vers = quand.replace(hour=15, minute=30).strftime("%Y-%m-%dT%H:%M")
        self.assertContains(self.client.post(fiche, {"action": "deplacer", "quand": vers}), "Indiquez qui demande")
        page = self.client.post(fiche, {"action": "deplacer", "quand": vers, "par": "agence"})
        self.assertContains(page, "une visite à 15 h")
        self.assertContains(page, "Déplacer quand même")
        ecrire = reverse("ecrire", args=[self.personne.pk]) + "?modele=rendez_vous"
        self.assertRedirects(self.client.post(fiche, {"action": "deplacer", "quand": vers, "malgre": vers, "par": "agence"}), ecrire)
        rendez_vous.refresh_from_db()
        self.assertEqual(timezone.localtime(rendez_vous.pour_le).strftime("%H:%M"), "15:30")
        self.assertTrue(Journal.objects.filter(action="rendez-vous déplacé", objet=f"Tâche {rendez_vous.pk}").exists())
        # Le message prêt dit que le moment a changé, et laisse la personne refuser.
        page = self.client.get(ecrire)
        self.assertContains(page, "Je dois déplacer notre rendez-vous du")  # l'agence déplace : elle s'excuse
        self.assertContains(page, "je vous prie de m’en excuser")
        self.assertContains(page, "à 10 h, et")  # l'ancien moment est rappelé
        self.assertContains(page, "à 15 h 30")
        self.assertContains(page, "Si ce moment ne vous convient pas")
        # Une fois le message noté comme envoyé, l'agenda le dit.
        self.assertContains(self.client.get(self._semaine(quand)), "Dire le changement")
        texte = courriers.brouillon(self.personne, self.titulaire, "rendez_vous")
        courriers.noter_l_envoi(self.personne, self.titulaire, texte, "sms", "rendez_vous")
        self.assertContains(self.client.get(self._semaine(quand)), "Confirmé par message")
        self.assertNotContains(self.client.get(fiche), "pas encore confirmé par écrit")
        # Le rendez-vous qu'on déplace n'est pas dans « Déjà prévu » : seule la visite y est.
        self.assertNotContains(self.client.get(fiche), "· Rendez-vous d’estimation")
        # Redit une fois, le modèle redevient une confirmation ; à la demande de la personne, pas d'excuse.
        self.assertIn("Je vous confirme notre rendez-vous", courriers.brouillon(self.personne, self.titulaire, "rendez_vous"))
        plus_tard = (quand + timedelta(days=1)).replace(hour=9)
        while plus_tard.weekday() == 6:
            plus_tard += timedelta(days=1)
        vers = plus_tard.strftime("%Y-%m-%dT%H:%M")
        self.client.post(fiche, {"action": "deplacer", "quand": vers, "malgre": vers, "par": "client"})
        texte = courriers.brouillon(self.personne, self.titulaire, "rendez_vous")
        self.assertIn("Comme vous me l’avez demandé", texte)
        self.assertNotIn("excuser", texte)

    def test_la_confirmation_ne_revit_pas(self):
        """Le dernier mot dit à la personne fait foi : un aller-retour, ou une annulation, remet tout à zéro."""
        Personne.objects.filter(pk=self.personne.pk).update(telephone="06 39 98 00 11")
        self.personne.refresh_from_db()

        def envoi(cle="rendez_vous"):
            courriers.noter_l_envoi(self.personne, self.titulaire, courriers.brouillon(self.personne, self.titulaire, cle),
                                    "sms", cle)
        a, b = self._moment(3, 10), self._moment(5, 15)
        rendez_vous = self._rendez_vous(a)
        envoi()
        self.assertIsNotNone(agenda._confirme(rendez_vous))
        rendez_vous = agenda.deplacer(rendez_vous, self.titulaire, b, par="agence")
        envoi()
        self.assertIsNotNone(agenda._confirme(rendez_vous))
        rendez_vous = agenda.deplacer(rendez_vous, self.titulaire, a, par="client")
        self.assertIsNone(agenda._confirme(rendez_vous))  # la personne a lu « B » en dernier
        self.assertContains(self.client.get(self._semaine(a)), "Dire le changement")
        envoi()
        self.assertIsNotNone(agenda._confirme(rendez_vous))
        # Annulé, puis reposé au même moment : il faut le redire.
        agenda.annuler(rendez_vous, self.titulaire, "agence")
        envoi("rendez_vous_annule")
        neuf = self._rendez_vous(a)
        self.assertIsNone(agenda._confirme(neuf))
        # Sans dire qui demande, le déplacement d'un rendez-vous avec quelqu'un est refusé.
        with self.assertRaises(ValidationError):
            agenda.deplacer(neuf, self.titulaire, b)

    def test_un_rendez_vous_annule_ne_se_rouvre_pas(self):
        rendez_vous = self._rendez_vous(self._moment(3, 10))
        agenda.annuler(rendez_vous, self.titulaire, "agence")
        suite = self.client.post(reverse("tache_rouverte", args=[rendez_vous.pk]), follow=True)
        self.assertContains(suite, "il ne se rouvre pas")
        rendez_vous.refresh_from_db()
        self.assertIsNotNone(rendez_vous.faite_le)
        self.assertContains(self.client.get(reverse("rendez_vous", args=[rendez_vous.pk])), "Rendez-vous · annulé")
        # Une tâche cochée par erreur, elle, se rouvre toujours.
        tache = Tache.objects.create(titre="Relancer", pour_le=timezone.now(), responsable=self.titulaire,
                                     faite_le=timezone.now())
        self.client.post(reverse("tache_rouverte", args=[tache.pk]))
        tache.refresh_from_db()
        self.assertIsNone(tache.faite_le)

    def test_personne_representee_rien_ne_lui_est_ecrit(self):
        from agence.models import Proprietaire
        Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre="protege", represente_par="Maître Roux")
        self.assertTrue(courriers.represente_par(self.personne))
        Personne.objects.filter(pk=self.personne.pk).update(telephone="06 39 98 00 11")
        a = self._moment(3, 10)
        rendez_vous = self._rendez_vous(a)
        fiche = reverse("rendez_vous", args=[rendez_vous.pk])
        for page in (self.client.get(self._semaine(a)), self.client.get(fiche)):
            self.assertNotContains(page, "modele=rendez_vous")
            self.assertContains(page, "Maître Roux")
        vers = self._moment(5, 11).strftime("%Y-%m-%dT%H:%M")
        suite = self.client.post(fiche, {"action": "deplacer", "quand": vers, "par": "agence"}, follow=True)
        self.assertNotContains(suite, "est prêt")
        self.assertContains(suite, "Prévenez Maître Roux")
        suite = self.client.post(fiche, {"action": "annuler", "par": "agence"}, follow=True)
        self.assertNotContains(suite, "est prêt")
        self.assertContains(suite, "Prévenez Maître Roux")

    def test_une_annee_absurde_ne_plante_pas(self):
        nouvelle = reverse("nouvelle_tache")
        for quand in ("0001-01-01T00:00", "9999-12-31T23:59", "2150-06-01T10:00"):
            for genre in ("", "rendez_vous"):
                with self.subTest(quand=quand, genre=genre):
                    page = self.client.post(nouvelle, {"titre": "x", "quand": quand, "genre": genre, "malgre": quand})
                    self.assertEqual(page.status_code, 200)
        self.assertFalse(Tache.objects.filter(titre="x").exists())
        self.assertEqual(self.client.get(self.adresse).status_code, 200)
        # Un double appui sur « Ajouter » ne crée pas deux rendez-vous.
        saisie = {"titre": "Estimation en double", "quand": self._moment(4, 10).strftime("%Y-%m-%dT%H:%M"),
                  "genre": "rendez_vous"}
        self.client.post(nouvelle, saisie)
        self.client.post(nouvelle, saisie)
        self.assertEqual(Tache.objects.filter(titre="Estimation en double").count(), 1)

    def test_le_lieu_du_rendez_vous(self):
        """Sans dossier rattaché, le lieu vient de la demande de la personne ; écrit à la main, il prime."""
        from agence.models import Demande, Maison
        chez_elle = Maison.objects.create(adresse="3 chemin de la Source", commune="Éguilles", code_postal="13510",
                                          responsable=self.titulaire)
        vendeuse = Personne.objects.create(nom="Fabregat", prenom="Hélène", civilite="Madame", telephone="06 39 98 00 12",
                                           responsable=self.titulaire)
        Demande.objects.create(personne=vendeuse, maison=chez_elle, canal="site", objet="estimation",
                               responsable=self.titulaire)
        quand = self._moment(3, 10)
        rendez_vous = self._rendez_vous(quand, personne=vendeuse)
        self.assertEqual(agenda.lieu_de(rendez_vous), "3 chemin de la Source, Éguilles")
        page = self.client.get(self._semaine(quand))
        self.assertContains(page, "chemin de la Source, Éguilles")
        self.assertContains(page, "Itinéraire")
        self.assertContains(self.client.get(reverse("rendez_vous", args=[rendez_vous.pk])), "Itinéraire")
        texte = courriers.brouillon(vendeuse, self.titulaire, "rendez_vous")
        for attendu in ("chez vous, 3 chemin de la Source à Éguilles", "pour l’estimation de votre maison",
                        "Comptez environ une heure et demie", "si vous préférez y renoncer", "cela ne vous engage à rien"):
            self.assertIn(attendu, texte)
        # Proposé d'office quand on pose un rendez-vous avec elle ; un autre lieu écrit à la main est gardé et redit.
        nouvelle = reverse("nouvelle_tache") + f"?genre=rendez_vous&personne={vendeuse.pk}"
        self.assertContains(self.client.get(nouvelle), 'value="3 chemin de la Source, Éguilles"')
        fiche = reverse("rendez_vous", args=[rendez_vous.pk])
        self.client.post(fiche, {"action": "deplacer", "quand": quand.strftime("%Y-%m-%dT%H:%M"),
                                 "lieu": "Café du Cours, Aix-en-Provence"})
        rendez_vous.refresh_from_db()
        self.assertEqual(rendez_vous.lieu, "Café du Cours, Aix-en-Provence")
        texte = courriers.brouillon(vendeuse, self.titulaire, "rendez_vous")
        self.assertIn("Nouvelle adresse : Café du Cours, Aix-en-Provence.", texte)
        self.assertNotIn("chez vous", texte)

    def test_le_trajet_compte_une_demi_heure_hors_de_la_commune(self):
        """Une estimation finie à 14 h 15 est trop près d'une visite à 14 h 30 dans une autre commune."""
        quand = self._moment(3, 14, 30)
        self._visite_le(quand)
        midi = quand.replace(hour=12, minute=45)
        self.assertTrue(agenda.genants(self.titulaire, midi, commune="Ailleurs"))
        self.assertTrue(agenda.genants(self.titulaire, midi))  # lieu inconnu : on compte large
        self.assertFalse(agenda.genants(self.titulaire, midi, commune=self.maison.commune))
        self.assertFalse(agenda.genants(self.titulaire, quand.replace(hour=12, minute=30)))
        # Dans l'autre sens : la visite qu'on pose près d'un rendez-vous au lieu inconnu avertit aussi.
        from agence import visites
        self._rendez_vous(quand.replace(hour=16, minute=0) + timedelta(days=1), personne=self._acheteur(nom="Seul").personne)
        self.assertTrue(visites.rendez_vous_genants(self.maison, self.titulaire, quand.replace(hour=15) + timedelta(days=1), 45))

    def test_le_rappel_promis_saute_les_jours_feries(self):
        jeudi = timezone.make_aware(timezone.datetime(2026, 12, 24, 15, 0))
        promis = timezone.localtime(agenda.rappel_au_plus_tard(jeudi))
        self.assertEqual((promis.month, promis.day), (12, 26))  # ni le 25, férié
        samedi = timezone.make_aware(timezone.datetime(2026, 12, 26, 17, 0))
        self.assertEqual(timezone.localtime(agenda.rappel_au_plus_tard(samedi)).weekday(), 0)
        # Le message dit le jour réel du rappel, pas « demain soir ».
        Personne.objects.filter(pk=self.personne.pk).update(telephone="06 39 98 00 11")
        rendez_vous = self._rendez_vous(self._moment(3, 10))
        agenda.annuler(rendez_vous, self.titulaire, "agence")
        rappel = Tache.objects.get(genre="appel", personne=self.personne, faite_le__isnull=True)
        from agence import pieces
        texte = courriers.brouillon(self.personne, self.titulaire, "rendez_vous_annule")
        if (timezone.localdate(rappel.pour_le) - timezone.localdate()).days > 1:
            self.assertIn(f"au plus tard {pieces._jour_long(timezone.localdate(rappel.pour_le))}", texte)
        else:
            self.assertTrue("Je vous rappelle aujourd’hui" in texte or "au plus tard demain, " in texte, texte)
        self.assertNotIn("demain soir", texte)

    def test_annuler_un_rendez_vous(self):
        quand = self._moment(3, 10)
        Personne.objects.filter(pk=self.personne.pk).update(telephone="06 39 98 00 11")
        rendez_vous = self._rendez_vous(quand)
        fiche = reverse("rendez_vous", args=[rendez_vous.pk])
        self.assertContains(self.client.post(fiche, {"action": "annuler"}), "Indiquez qui annule")
        rendez_vous.refresh_from_db()
        self.assertIsNone(rendez_vous.faite_le)
        # L'agence annule : la note reste, le message d'excuse est prêt, et le rappel promis est dans la liste.
        ecrire = reverse("ecrire", args=[self.personne.pk]) + "?modele=rendez_vous_annule"
        self.assertRedirects(self.client.post(fiche, {"action": "annuler", "par": "agence"}), ecrire)
        self.assertTrue(Echange.objects.filter(personne=self.personne, suite="Rendez-vous annulé",
                                               texte__endswith="par l’agence.").exists())
        page = self.client.get(ecrire)
        self.assertContains(page, "Je dois annuler notre rendez-vous du")
        self.assertContains(page, "je vous prie de m’en excuser")
        rappel = Tache.objects.get(genre="appel", personne=self.personne, faite_le__isnull=True)
        self.assertIn("pour un nouveau rendez-vous", rappel.titre)
        self.assertLess(rappel.pour_le, timezone.now() + timedelta(days=3))
        self.assertNotContains(self.client.get(self._semaine(quand)), "Confirmer par message")
        # Fait ou annulé, il ne bouge plus ; un second appui ne crée pas un second rappel.
        self.client.post(fiche, {"action": "annuler", "par": "agence"})
        self.client.post(fiche, {"action": "deplacer", "quand": quand.strftime("%Y-%m-%dT17:00")})
        self.assertEqual(Tache.objects.filter(genre="appel", personne=self.personne).count(), 1)
        with self.assertRaises(ValidationError):
            agenda.deplacer(rendez_vous, self.titulaire, quand + timedelta(hours=2))
        # La personne annule : pas de message d'excuse ni de rappel, seulement la trace.
        autre = self._rendez_vous(quand.replace(hour=16), titre="Signature")
        self.assertRedirects(self.client.post(reverse("rendez_vous", args=[autre.pk]), {"action": "annuler", "par": "client"}),
                             reverse("ecrire", args=[self.personne.pk]) + "?modele=rendez_vous_renonce")
        self.assertTrue(Echange.objects.filter(suite="Rendez-vous annulé", texte__endswith="à sa demande.").exists())
        self.assertEqual(Tache.objects.filter(genre="appel", personne=self.personne).count(), 1)

    def test_la_personne_renonce_on_le_lui_confirme(self):
        Personne.objects.filter(pk=self.personne.pk).update(telephone="06 39 98 00 11")
        rendez_vous = self._rendez_vous(self._moment(3, 10))
        ecrire = reverse("ecrire", args=[self.personne.pk]) + "?modele=rendez_vous_renonce"
        self.assertRedirects(self.client.post(reverse("rendez_vous", args=[rendez_vous.pk]),
                                              {"action": "annuler", "par": "client"}), ecrire)
        page = self.client.get(ecrire)
        for attendu in ("J’ai bien noté votre demande", "est bien annulé, vous n’avez pas à", "rien à justifier"):
            self.assertContains(page, attendu)
        self.assertFalse(Tache.objects.filter(genre="appel", personne=self.personne).exists())  # aucune relance créée

    def test_le_message_parle_du_moment_que_la_personne_connait(self):
        """Deux déplacements sans message : l'excuse cite le premier moment, le seul que la personne a lu."""
        Personne.objects.filter(pk=self.personne.pk).update(telephone="06 39 98 00 11")
        self.personne.refresh_from_db()
        a, b, c = self._moment(3, 10), self._moment(5, 11), self._moment(7, 16)
        rendez_vous = self._rendez_vous(a, titre="Rendez-vous d’estimation")
        rendez_vous = agenda.deplacer(rendez_vous, self.titulaire, b, par="agence")
        rendez_vous = agenda.deplacer(rendez_vous, self.titulaire, c, par="client")
        texte = courriers.brouillon(self.personne, self.titulaire, "rendez_vous")
        self.assertIn(f"Je dois déplacer notre rendez-vous du {agenda._dit(a)}", texte)  # l'excuse de l'agence reste due
        self.assertNotIn(agenda._dit(b), texte)
        self.assertIn(f"Je vous propose {agenda._dit(c)}", texte)
        self.assertIn("toujours pour l’estimation de votre maison", texte)
        self.assertIn("si vous préférez y renoncer", texte)
        # Annulé sans que le changement ait été dit : la note et l'excuse citent le moment connu.
        agenda.annuler(rendez_vous, self.titulaire, "agence")
        self.assertIn(f"notre rendez-vous du {agenda._dit(a)}",
                      courriers.brouillon(self.personne, self.titulaire, "rendez_vous_annule"))
        # Le lieu seul change après une confirmation : il faut le redire, et le message donne la nouvelle adresse.
        autre = self._rendez_vous(self._moment(9, 10), titre="Signature du mandat")
        courriers.noter_l_envoi(self.personne, self.titulaire,
                                courriers.brouillon(self.personne, self.titulaire, "rendez_vous"), "sms", "rendez_vous")
        self.assertIsNotNone(agenda._confirme(autre))
        agenda.deplacer(autre, self.titulaire, autre.pour_le, lieu="Café du Cours, Aix-en-Provence")
        self.assertIsNone(agenda._confirme(autre))
        texte = courriers.brouillon(self.personne, self.titulaire, "rendez_vous")
        self.assertIn("change de lieu. Nouvelle adresse : Café du Cours, Aix-en-Provence.", texte)
        # Un texte préparé avant le changement de lieu, envoyé après, ne confirme rien : il ne dit pas le bon endroit.
        agenda.deplacer(autre, self.titulaire, autre.pour_le, lieu="Étude de Maître Roux, Aix-en-Provence")
        courriers.noter_l_envoi(self.personne, self.titulaire, texte, "sms", "rendez_vous")
        self.assertIsNone(agenda._confirme(autre))
        texte = courriers.brouillon(self.personne, self.titulaire, "rendez_vous")
        # Un message de déplacement ne confirme pas un autre rendez-vous posé à l'ancien moment.
        courriers.noter_l_envoi(self.personne, self.titulaire, texte, "sms", "rendez_vous")
        second = self._rendez_vous(self._moment(11, 10), titre="Remise de l’estimation")
        self.assertIsNone(agenda._confirme(second))

    def test_l_adresse_du_vendeur_ne_part_pas_au_visiteur(self):
        """« Joint » après une demande de visite : le rendez-vous ne porte pas la maison du vendeur."""
        from agence.parcours import noter_appel_abouti, recevoir_demande
        demande = recevoir_demande(nom="Curieux", prenom="Luc", telephone="06 39 98 00 44", canal="site", objet="visite",
                                   maison=self.maison, responsable=self.titulaire)
        appel = demande.taches.get()
        quand = self._moment(3, 10)
        noter_appel_abouti(appel, self.titulaire, "Veut en parler", "rendez_vous", quand)
        rendez_vous = Tache.objects.get(genre="rendez_vous", personne=demande.personne)
        self.assertIsNone(rendez_vous.maison)
        texte = courriers.brouillon(demande.personne, self.titulaire, "rendez_vous")
        self.assertNotIn(self.maison.adresse, texte)
        self.assertNotIn("chez vous", texte)
        # Même posé à la main sur le dossier du vendeur, le message à un visiteur ne donne pas l'adresse.
        autre = self._rendez_vous(self._moment(5, 10), personne=self._acheteur(nom="Passant").personne, maison=self.maison)
        Personne.objects.filter(pk=autre.personne.pk).update(telephone="06 39 98 00 45")
        self.assertNotIn(self.maison.adresse, courriers.brouillon(autre.personne, self.titulaire, "rendez_vous"))

    def test_dans_plus_de_deux_ans_c_est_refuse(self):
        loin = (timezone.localtime() + timedelta(days=800)).strftime("%Y-%m-%dT10:00")
        page = self.client.post(reverse("nouvelle_tache"), {"titre": "Trop loin", "quand": loin, "genre": "rendez_vous",
                                                            "malgre": loin})
        self.assertContains(page, "Vérifiez l’année")
        self.assertFalse(Tache.objects.filter(titre="Trop loin").exists())
        rendez_vous = self._rendez_vous(self._moment(3, 10))
        self.client.post(reverse("rendez_vous", args=[rendez_vous.pk]),
                         {"action": "deplacer", "quand": loin, "malgre": loin, "par": "agence"})
        avant = rendez_vous.pour_le
        rendez_vous.refresh_from_db()
        self.assertEqual(rendez_vous.pour_le, avant)
        with self.assertRaises(ValidationError):
            agenda.deplacer(rendez_vous, self.titulaire, timezone.now() + timedelta(days=800), par="agence")
        # Un texte périmé « du A… je vous propose B », envoyé après le retour à A, ne confirme pas A.
        Personne.objects.filter(pk=self.personne.pk).update(telephone="06 39 98 00 11")
        self.personne.refresh_from_db()
        a, b = rendez_vous.pour_le, self._moment(6, 15)
        agenda.deplacer(rendez_vous, self.titulaire, b, par="agence")
        perime = courriers.brouillon(self.personne, self.titulaire, "rendez_vous")
        agenda.deplacer(rendez_vous, self.titulaire, a, par="agence")
        Tache.objects.filter(pk=rendez_vous.pk).update(su_pour=b)  # elle a lu B entre-temps
        courriers.noter_l_envoi(self.personne, self.titulaire, perime, "sms", "rendez_vous")
        self.assertIsNone(agenda._confirme(rendez_vous))

    def test_le_lieu_fige_et_la_maison_d_un_autre(self):
        """Le lieu ne bouge pas tout seul, et l'adresse d'un vendeur n'est pas proposée à qui a demandé une visite."""
        from agence.models import Demande, Maison
        acheteur = self._acheteur(nom="Curieux").personne
        Demande.objects.create(personne=acheteur, maison=self.maison, canal="site", objet="visite", responsable=self.titulaire)
        self.assertEqual(agenda.lieu_propose(acheteur), "")
        chez_elle = Maison.objects.create(adresse="3 chemin de la Source", commune="Éguilles", code_postal="13510",
                                          responsable=self.titulaire)
        vendeuse = Personne.objects.create(nom="Fabregat", civilite="Madame", telephone="06 39 98 00 12",
                                           responsable=self.titulaire)
        Demande.objects.create(personne=vendeuse, maison=chez_elle, canal="site", objet="estimation", responsable=self.titulaire)
        nouvelle = reverse("nouvelle_tache") + f"?genre=rendez_vous&personne={vendeuse.pk}"
        self.client.post(nouvelle, {"titre": "Estimation", "quand": self._moment(3, 10).strftime("%Y-%m-%dT%H:%M"),
                                    "genre": "rendez_vous", "lieu": ""})
        rendez_vous = Tache.objects.get(titre="Estimation")
        self.assertEqual(rendez_vous.lieu, "3 chemin de la Source, Éguilles")  # figé le jour où il est pris
        Demande.objects.create(personne=vendeuse, maison=self.maison, canal="site", objet="visite", responsable=self.titulaire)
        self.assertEqual(agenda.lieu_de(rendez_vous), "3 chemin de la Source, Éguilles")
        self.assertIn("chez vous", courriers.brouillon(vendeuse, self.titulaire, "rendez_vous"))

    def test_on_n_ecrit_qu_a_une_personne_qu_on_suit_et_qu_on_peut_joindre(self):
        quand = self._moment(3, 10)
        Personne.objects.filter(pk=self.personne.pk).update(telephone="", telephone_normalise="", courriel="")
        rendez_vous = self._rendez_vous(quand)
        page = self.client.get(self._semaine(quand))
        self.assertNotContains(page, "modele=rendez_vous")
        self.assertContains(page, "Ni téléphone ni courriel")
        # Le rendez-vous est au négociateur, la personne au titulaire : pas de lien qui mènerait à une page introuvable.
        Personne.objects.filter(pk=self.personne.pk).update(telephone="06 39 98 00 11", responsable=self.titulaire)
        Tache.objects.filter(pk=rendez_vous.pk).update(responsable=self.nego)
        self.client.force_login(self.nego)
        fiche = reverse("rendez_vous", args=[rendez_vous.pk])
        for page in (self.client.get(self._semaine(quand)), self.client.get(fiche)):
            self.assertNotContains(page, "modele=rendez_vous")
        vers = self._moment(5, 11).strftime("%Y-%m-%dT%H:%M")
        suite = self.client.post(fiche, {"action": "deplacer", "quand": vers, "par": "agence"}, follow=True)
        self.assertEqual(suite.status_code, 200)
        self.assertContains(suite, "c’est à lui de le lui redire")
        # Une personne représentée n'a aucun modèle de message à son nom.
        from agence.models import Proprietaire
        Proprietaire.objects.create(maison=self.maison, personne=self.personne, titre="protege", represente_par="Maître Roux")
        self.assertEqual([cle for cle, _, _ in courriers.modeles(self.personne, self.titulaire)], ["libre"])

    def test_un_moment_passe_un_dimanche_ou_un_jour_ferie_fait_hesiter(self):
        nouvelle = reverse("nouvelle_tache") + "?genre=rendez_vous"
        self.assertContains(self.client.post(nouvelle, {"titre": "Estimation", "quand": "2020-01-06T10:00",
                                                        "genre": "rendez_vous"}), "déjà passé")
        dimanche = self._moment(7, 10)
        dimanche += timedelta(days=(6 - dimanche.weekday()) % 7)
        saisie = {"titre": "Estimation du dimanche", "quand": dimanche.strftime("%Y-%m-%dT%H:%M"), "genre": "rendez_vous"}
        page = self.client.post(nouvelle, saisie)
        self.assertContains(page, "C’est un dimanche.")
        self.assertFalse(Tache.objects.filter(titre="Estimation du dimanche").exists())
        self.client.post(nouvelle, dict(saisie, malgre=saisie["quand"]))
        self.assertTrue(Tache.objects.filter(titre="Estimation du dimanche").exists())
        self.assertEqual(agenda.hors_horaires(timezone.make_aware(timezone.datetime(2027, 5, 8, 10, 0))), "C’est un jour férié.")
        self.assertIn("hors des heures habituelles", agenda.hors_horaires(timezone.make_aware(timezone.datetime(2027, 5, 10, 6, 0))))
        self.assertEqual(agenda.hors_horaires(timezone.make_aware(timezone.datetime(2027, 5, 10, 10, 0))), "")
        # « Joint » : un rendez-vous dans le passé est refusé, la tâche reste à faire.
        appel = Tache.objects.create(titre="Rappeler", pour_le=timezone.now(), genre="appel", personne=self.personne,
                                     responsable=self.titulaire)
        self.assertContains(self.client.post(reverse("appel_abouti", args=[appel.pk]),
                                             {"suite": "rendez_vous", "quand": "2020-01-06T10:00"}), "déjà passé")

    def test_confirmation_a_la_bonne_heure_et_rappel_de_la_veille(self):
        Personne.objects.filter(pk=self.personne.pk).update(telephone="06 39 98 00 11")
        self.personne.refresh_from_db()
        demain = (timezone.localtime() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        rendez_vous = self._rendez_vous(demain)

        def cles():
            return [cle for cle, _, _ in courriers.modeles(self.personne, self.titulaire)]
        # Pris pour demain, jamais confirmé : pas de rappel seul, mais la confirmation entière, tournée pour demain.
        self.assertNotIn("rendez_vous_veille", cles())
        page = self.client.get(self._semaine(demain))
        self.assertContains(page, "modele=rendez_vous")
        self.assertNotContains(page, "modele=rendez_vous_veille")
        texte = courriers.brouillon(self.personne, self.titulaire, "rendez_vous")
        for attendu in ("notre rendez-vous de demain", "Comptez environ une heure et demie", "appelez-moi", "À demain."):
            self.assertIn(attendu, texte)
        self.assertNotIn("un simple message suffit", texte)  # la veille, un message peut être lu trop tard
        courriers.noter_l_envoi(self.personne, self.titulaire, texte, "sms", "rendez_vous")
        self.assertIsNotNone(agenda._confirme(rendez_vous))
        page = self.client.get(self._semaine(demain))
        self.assertContains(page, "Confirmé par message")
        self.assertNotContains(page, "modele=rendez_vous")  # confirmé aujourd'hui pour demain : rien de plus à écrire
        # Confirmé pour 10 h : si le rendez-vous passe à 10 h 30, la confirmation ne vaut plus.
        agenda.deplacer(rendez_vous, self.titulaire, demain.replace(minute=30), par="client")
        self.assertIsNone(agenda._confirme(rendez_vous))
        # Un texte retouché qui ne cite plus le bon moment ne confirme rien.
        courriers.noter_l_envoi(self.personne, self.titulaire, "Bonjour,\n\nÀ demain 10 h comme convenu, bien à vous.\n\nCamille",
                                "sms", "rendez_vous")
        self.assertIsNone(agenda._confirme(rendez_vous))
        # Confirmé un jour plus tôt : la veille, seul le rappel est proposé ; parti, l'agenda le dit.
        Tache.objects.filter(pk=rendez_vous.pk).update(su_pour=None, confirme_le=timezone.now() - timedelta(days=2))
        self.assertIn("rendez_vous_veille", cles())
        page = self.client.get(self._semaine(demain))
        self.assertContains(page, "modele=rendez_vous_veille")
        self.assertNotContains(page, 'modele=rendez_vous"')
        rappel = courriers.brouillon(self.personne, self.titulaire, "rendez_vous_veille")
        self.assertIn("En cas d’empêchement, appelez-moi", rappel)
        self.assertNotIn("renoncer", rappel)
        courriers.noter_l_envoi(self.personne, self.titulaire, rappel, "sms", "rendez_vous_veille")
        page = self.client.get(self._semaine(demain))
        self.assertNotContains(page, "modele=rendez_vous")
        self.assertContains(page, "Rappelé par message")
        self.assertContains(self.client.get(reverse("rendez_vous", args=[rendez_vous.pk])), "Rappelé par message")
        # Déplacé à une autre heure le même jour : le rappel d'avant ne vaut plus, il faut redire le changement.
        agenda.deplacer(rendez_vous, self.titulaire, demain.replace(hour=11, minute=0), par="agence")
        self.assertContains(self.client.get(self._semaine(demain)), "Dire le changement")
        # Dans une semaine, pas de rappel de la veille.
        Tache.objects.filter(pk=rendez_vous.pk).update(pour_le=demain + timedelta(days=7))
        self.assertNotIn("rendez_vous_veille", cles())
        # Une remise d'estimation ne redemande pas les pièces ; un rendez-vous sans objet reconnu n'annonce pas de durée.
        Tache.objects.filter(pk=rendez_vous.pk).update(titre="Remise de l’estimation", su_pour=None)
        texte = courriers.brouillon(self.personne, self.titulaire, "rendez_vous")
        self.assertIn("pour vous remettre l’estimation de votre maison. Comptez environ une heure. ", texte)
        self.assertNotIn("taxe foncière", texte)
        Tache.objects.filter(pk=rendez_vous.pk).update(titre="Point chez le notaire")
        self.assertNotIn("Comptez", courriers.brouillon(self.personne, self.titulaire, "rendez_vous"))

    def test_le_telephone_s_abonne_a_l_agenda(self):
        """Le calendrier du téléphone lit l'agenda de son agent par une adresse secrète, avec deux alarmes."""
        quand = self._moment(3, 10)
        self._rendez_vous(quand, titre="Estimation ; chez M. Durand, à 10 h")
        annule = self._rendez_vous(self._moment(4, 10), titre="Rendez-vous annulé")
        agenda.annuler(annule, self.titulaire, "client")
        self._visite_le(self._moment(5, 15))
        self._rendez_vous(self._moment(6, 10), titre="Celui du collègue", responsable=self.nego)
        page = self.client.get(reverse("agenda_telephone"))
        self.assertContains(page, "webcal://")
        self.titulaire.refresh_from_db()
        jeton = self.titulaire.jeton_agenda
        self.assertGreaterEqual(len(jeton), 40)
        self.assertContains(self.client.get(self.adresse), reverse("agenda_telephone"))
        self.client.logout()  # le téléphone n'a pas de session : seule l'adresse secrète ouvre
        flux = self.client.get(reverse("agenda_flux", args=[jeton]))
        self.assertEqual(flux.status_code, 200)
        self.assertEqual(flux["Content-Type"], "text/calendar; charset=utf-8")
        texte = flux.content.decode()
        self.assertTrue(texte.startswith("BEGIN:VCALENDAR\r\n") and texte.endswith("END:VCALENDAR\r\n"))
        self.assertEqual(texte.count("BEGIN:VEVENT"), 2)  # ni l'annulé, ni celui du collègue
        self.assertEqual(texte.count("TRIGGER:-P1D"), 2)
        self.assertEqual(texte.count("TRIGGER:-PT1H"), 2)
        deplie = texte.replace("\r\n ", "")
        self.assertIn("SUMMARY:Estimation \\; chez M. Durand\\, à 10 h", deplie)
        self.assertIn("SUMMARY:Visite avec Marc Jourdan", deplie)
        self.assertIn("DTSTART:" + quand.astimezone(__import__("datetime").timezone.utc).strftime("%Y%m%dT%H%M%SZ"), deplie)
        self.assertNotIn("06 39", deplie)  # aucun téléphone
        self.assertTrue(all(len(ligne.encode()) <= 75 for ligne in texte.split("\r\n")))
        # Une adresse fausse, vide ou d'un compte client ne donne rien.
        for faux in ("x" * 43, jeton[:-1] + ("a" if jeton[-1] != "a" else "b"), "\x00"):
            self.assertEqual(self.client.get(f"/agenda/{faux}.ics").status_code, 404)
        from agence.models import Utilisateur
        Utilisateur.objects.filter(pk=self.client_final.pk).update(jeton_agenda="c" * 43)
        self.assertEqual(self.client.get(reverse("agenda_flux", args=["c" * 43])).status_code, 404)
        self.assertEqual(self.client.get(reverse("agenda_telephone")).status_code, 302)  # l'écran, lui, demande la connexion
        # Changer le lien : l'ancien ne répond plus.
        self.client.force_login(self.titulaire)
        self.client.post(reverse("agenda_telephone"), {"action": "changer"})
        self.titulaire.refresh_from_db()
        self.assertNotEqual(self.titulaire.jeton_agenda, jeton)
        self.assertEqual(self.client.get(reverse("agenda_flux", args=[jeton])).status_code, 404)
        self.assertEqual(self.client.get(reverse("agenda_flux", args=[self.titulaire.jeton_agenda])).status_code, 200)

    def test_un_texte_abime_ne_plante_pas(self):
        rendez_vous = self._rendez_vous(self._moment(3, 10))
        fiche = reverse("rendez_vous", args=[rendez_vous.pk])
        for quand in ("\x00", "2026-13-45T99:99", "x" * 5000):
            self.assertEqual(self.client.post(fiche, {"action": "deplacer", "quand": quand}).status_code, 200)
        self.assertEqual(self.client.post(fiche, {"action": "annuler", "par": "x" * 5000}).status_code, 200)


# Les essais hérités des étapes précédentes tournent déjà dans leur propre fichier : ici, seulement ceux de cette étape.
for _nom in dir(test_ecrans.AcheteursEtVisites):
    if _nom.startswith("test_") and _nom not in vars(Agenda):
        setattr(Agenda, _nom, None)
