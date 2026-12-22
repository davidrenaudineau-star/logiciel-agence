"""Les offres : reçues par écrit, transmises au vendeur, et ce que chacun lit."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from agence import offres
from agence.models import Echange, Financement, Offre, Personne, Proprietaire, Tache, Vente

from . import test_ecrans


class Offres(test_ecrans.AcheteursEtVisites):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.titulaire)
        self._en_ligne()
        self.acheteur = self._acheteur(budget=990000).personne
        self.acheteur.courriel, self.acheteur.conjoint = "marc@exemple.fr", "Élise Jourdan"
        self.acheteur.save()
        self._passee(self.acheteur, jours=3)
        self.dans = timezone.localdate() + timedelta(days=6)
        self.liste = reverse("offres", args=[self.maison.pk])
        self.nouvelle_offre = reverse("nouvelle_offre", args=[self.maison.pk])

    def _offre(self, montant=850000, acheteur=None, **plus):
        plus.setdefault("apport", 400000)
        return offres.saisir(self.maison, acheteur or self.acheteur, self.titulaire, montant, self.dans, "par courriel",
                             plus.pop("financement", "pret"), **plus)

    def _chez_le_vendeur(self, **plus):
        offre = self._offre(**plus)
        offres.noter(offre, self.titulaire, "transmettre")
        return offres.noter(offre, self.titulaire, "accuse")

    def _messages(self, personne):
        return list(Echange.objects.filter(personne=personne, canal="message").order_by("pk").values_list("texte", flat=True))

    def test_noter_une_offre_ecrite_par_l_ecran(self):
        page = self.client.get(self.nouvelle_offre)
        self.assertContains(page, "Marc Jourdan")
        saisie = {"personne": self.acheteur.pk, "montant": "850 000", "jusqu_au": self.dans.isoformat(),
                  "comment": "par courriel", "financement": "pret", "apport": "400000", "conditions": "Meubles du salon laissés.",
                  "tous": "1"}
        # Une offre dite au téléphone, sans date ou d'un montant absurde ne se note pas.
        for cle, valeur, mot in (("comment", "", "par écrit"), ("jusqu_au", "", "jusqu’à quand"), ("montant", "85000", "vérifiez le montant"),
                                 ("jusqu_au", (timezone.localdate() - timedelta(days=1)).isoformat(), "passée"),
                                 ("financement", "", "finance"), ("tous", "", "de chacun"), ("apport", "900000", "apport")):
            self.assertContains(self.client.post(self.nouvelle_offre, dict(saisie, **{cle: valeur})), mot)
        self.assertEqual(Offre.objects.count(), 0)
        reponse = self.client.post(self.nouvelle_offre, saisie)
        offre = Offre.objects.get()
        self.assertRedirects(reponse, reverse("offre", args=[offre.pk]))
        self.assertEqual((offre.montant, offre.etat, offre.au_nom_de), (850000, "recue", "Marc et Élise Jourdan"))
        self.client.post(self.nouvelle_offre, saisie)  # second appui : pas de doublon
        self.assertEqual(Offre.objects.count(), 1)
        tache = Tache.objects.get(offre=offre, faite_le__isnull=True, genre="")
        self.assertIn("Transmettre au vendeur", tache.titre)
        if timezone.localtime().hour < 21:  # passé 22 h, la tâche « dans deux heures » est pour demain
            self.assertContains(self.client.get(reverse("aujourd_hui")), reverse("offre", args=[offre.pk]))
        self.assertContains(self.client.get(self.liste), "À transmettre au vendeur")
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "1 en cours")

    def test_ce_que_le_vendeur_lit_et_ne_lit_pas(self):
        offre = self._offre(conditions="Meubles du salon laissés.")
        page = self.client.get(reverse("offre", args=[offre.pk]))
        a_qui, _, _, texte = offres.message(offre, "transmettre", self.titulaire)
        self.assertEqual(a_qui, "vendeur")
        self.assertContains(page, "soit 807 500 € pour vous".replace(" ", "\u00a0").replace("soit\u00a0", "soit ").replace("\u00a0pour\u00a0vous", " pour vous"))
        for mot in ("Marc et Élise Jourdan", "850\u00a0000\u00a0€", "807\u00a0500\u00a0€", "45\u00a0000\u00a0€ de moins",
                    "Meubles du salon laissés.", "avec un prêt", "je n’ai pas encore vu de justificatif", "c’est vous qui décidez"):
            self.assertIn(mot, texte)
        # Ni budget, ni apport, ni coordonnées de l'acheteur.
        for interdit in ("990", "400\u00a0000", "400000", "06 39 98 00 55", "marc@exemple.fr"):
            self.assertNotIn(interdit, texte)
        # On ne garde que le texte lu : une empreinte fausse refuse l'envoi.
        refus = self.client.post(reverse("offre", args=[offre.pk]), {"action": "transmettre", "empreinte": "autre"})
        self.assertContains(refus, "Le texte a changé")
        self.client.post(reverse("offre", args=[offre.pk]), {"action": "transmettre", "empreinte": offres.empreinte(texte)})
        offre.refresh_from_db()
        self.assertEqual(offre.etat, "transmise")
        self.assertEqual(self._messages(self.personne), [texte])
        Financement.objects.create(personne=self.acheteur, type="pret", verifie_par=self.titulaire, verifie_le=timezone.now())
        self.assertIn("j’ai vu l’accord de principe", offres.message(self._offre(montant=860000), "transmettre", self.titulaire)[3])

    def test_l_acheteur_sait_ou_en_est_son_offre(self):
        offre = self._offre()
        with self.assertRaises(ValidationError):  # l'accusé dit qu'elle est chez le vendeur : pas avant
            offres.noter(offre, self.titulaire, "accuse")
        offre = offres.noter(offre, self.titulaire, "transmettre")
        texte = offres.message(offre, "accuse", self.titulaire)[3]
        for mot in ("Bonjour Marc et Élise Jourdan,", "connaît donc votre nom", "850\u00a0000\u00a0€", "Je l’ai transmise au vendeur", "Aucune somme", "dix jours",
                    "à la charge du vendeur", offres._jour(self.dans)):
            self.assertIn(mot, texte)
        self.assertNotIn("autre offre", texte)
        offres.noter(offre, self.titulaire, "accuse")
        self.assertEqual(self._messages(self.acheteur), [texte])
        tache = Tache.objects.get(offre=offre, faite_le__isnull=True, genre="")
        self.assertIn("relancer le vendeur", tache.titre)
        self.assertEqual(timezone.localdate(tache.pour_le), offres._jour_travaille(self.dans - timedelta(days=1)))

    def test_le_vendeur_accepte_par_ecrit(self):
        offre = self._chez_le_vendeur()
        adresse = reverse("offre", args=[offre.pk])
        self.assertContains(self.client.post(adresse, {"action": "reponse", "reponse": "acceptee", "tous": "1"}), "par quel écrit")
        self.client.post(adresse, {"action": "reponse", "reponse": "acceptee", "comment": "par SMS", "tous": "1"})
        offre.refresh_from_db()
        self.assertEqual((offre.etat, offre.prix_convenu), ("acceptee", 850000))
        vente = Vente.objects.get(offre=offre)
        self.assertEqual(vente.etat, "offre_acceptee")
        a_l_acheteur = offres.message(offre, None, self.titulaire)
        self.assertEqual(a_l_acheteur[0], "acheteur")
        for mot in ("le vendeur a accepté par écrit", "notaire", "dix jours pour vous rétracter", "Je vous appelle", "identité"):
            self.assertIn(mot, a_l_acheteur[3])
        offres.noter(offre, self.titulaire, "acheteur")
        au_vendeur = offres.message(Offre.objects.get(pk=offre.pk), None, self.titulaire)
        self.assertEqual(au_vendeur[0], "vendeur")
        for mot in ("807\u00a0500\u00a0€ pour vous", "dix", "le prêt obtenu", "Je vous appelle"):
            self.assertIn(mot, au_vendeur[3])
        offres.noter(offre, self.titulaire, "vendeur")
        offre.refresh_from_db()
        self.assertEqual(offres.etape(offre), "")
        # Chaque appel promis est porté par une tâche, un jour où l'agence travaille.
        appels = Tache.objects.filter(genre="appel", titre__contains="notaire", faite_le__isnull=True)
        self.assertEqual({t.personne for t in appels}, {self.acheteur, self.personne})
        self.assertTrue(all(timezone.localtime(t.pour_le).weekday() != 6 for t in appels))
        self.assertContains(self.client.get(self.liste), "Acceptée")
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "Offre acceptée")

    def test_contre_proposition_puis_accord_de_l_acheteur(self):
        offre = self._chez_le_vendeur()
        adresse = reverse("offre", args=[offre.pk])
        base = {"action": "reponse", "reponse": "contre_proposition", "comment": "par courriel", "tous": "1"}
        self.assertContains(self.client.post(adresse, dict(base, montant="840000", jusqu_au=self.dans.isoformat())), "dépasser")
        self.assertContains(self.client.post(adresse, dict(base, montant="875000")), "jusqu’à quand")
        self.client.post(adresse, dict(base, montant="875 000", jusqu_au=self.dans.isoformat()))
        offre.refresh_from_db()
        self.assertEqual((offre.etat, offre.contre_montant), ("contre_proposition", 875000))
        self.assertFalse(Vente.objects.exists())
        texte = offres.message(offre, None, self.titulaire)[3]
        for mot in ("vous propose 875\u00a0000\u00a0€", "par écrit", offres._jour(self.dans)):
            self.assertIn(mot, texte)
        with self.assertRaises(ValidationError):  # il n'a pas encore lu la proposition
            offres.noter(offre, self.titulaire, "suite", reponse="acceptee", comment="par SMS", tous=True)
        offres.noter(offre, self.titulaire, "acheteur")
        self.assertContains(self.client.post(adresse, {"action": "suite", "reponse": "acceptee"}), "par quel écrit")
        self.client.post(adresse, {"action": "suite", "reponse": "acceptee", "comment": "par SMS", "tous": "1"})
        offre.refresh_from_db()
        self.assertEqual((offre.etat, offre.prix_convenu), ("acceptee", 875000))
        self.assertEqual(Vente.objects.get().offre, offre)
        # Le vendeur l'apprend d'abord : l'acheteur ne lit « le vendeur est prévenu » qu'ensuite.
        a_qui, _, _, au_vendeur = offres.message(offre, None, self.titulaire)
        self.assertEqual(a_qui, "vendeur")
        self.assertIn("Marc et Élise Jourdan acceptent par écrit votre proposition", au_vendeur)
        self.assertIn("831\u00a0250\u00a0€ pour vous", au_vendeur)
        offre = offres.noter(offre, self.titulaire, "vendeur")
        a_qui, _, _, texte = offres.message(offre, None, self.titulaire)
        self.assertEqual(a_qui, "acheteur")
        self.assertIn("Le vendeur est prévenu de votre accord", texte)
        self.assertIn("875\u00a0000\u00a0€", texte)
        offre = offres.noter(offre, self.titulaire, "acheteur")
        self.assertEqual(offres.etape(offre), "")

    def test_refus_du_vendeur_puis_de_l_acheteur(self):
        offre = self._chez_le_vendeur()
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="refusee", comment="par SMS", tous=True)
        texte = offres.message(offre, None, self.titulaire)[3]
        self.assertIn("ne la retient pas", texte)
        self.assertIn("nouvelle offre", texte)
        offre = offres.noter(offre, self.titulaire, "acheteur")
        self.assertTrue(offre.close_le)
        self.assertFalse(Tache.objects.filter(offre=offre, faite_le__isnull=True).exists())
        # Une nouvelle offre du même acheteur : contre-proposition, qu'il refuse ; le vendeur le lit.
        seconde = self._chez_le_vendeur(montant=860000)
        seconde = offres.noter(seconde, self.titulaire, "reponse", reponse="contre_proposition", comment="par SMS",
                               tous=True, montant=880000, jusqu_au=self.dans)
        seconde = offres.noter(seconde, self.titulaire, "acheteur")
        seconde = offres.noter(seconde, self.titulaire, "suite", reponse="refusee", comment="par SMS", tous=True)
        a_qui, _, _, texte = offres.message(seconde, None, self.titulaire)
        self.assertEqual(a_qui, "vendeur")
        self.assertIn("ont refusé par écrit votre proposition de 880\u00a0000\u00a0€", texte)
        self.assertIn("leur offre de 860\u00a0000\u00a0€ ne tient plus non plus", texte)
        seconde = offres.noter(seconde, self.titulaire, "vendeur")
        self.assertTrue(seconde.close_le)
        self.assertFalse(Vente.objects.exists())

    def test_deux_offres_personne_n_apprend_celle_de_l_autre(self):
        premiere = self._chez_le_vendeur()
        autre = self._acheteur(nom="Vidal").personne
        self._passee(autre, jours=2)
        seconde = self._offre(montant=870000, acheteur=autre)
        au_vendeur = offres.message(seconde, "transmettre", self.titulaire)[3]
        self.assertIn("Marc et Élise Jourdan (850\u00a0000\u00a0€", au_vendeur)  # le vendeur, lui, voit les deux
        seconde = offres.noter(seconde, self.titulaire, "transmettre")
        accuse = offres.message(seconde, "accuse", self.titulaire)[3]
        self.assertIn("Une autre offre est en cours", accuse)
        for interdit in ("850", "Jourdan"):
            self.assertNotIn(interdit, accuse)
        seconde = offres.noter(seconde, self.titulaire, "accuse")
        seconde = offres.noter(seconde, self.titulaire, "reponse", reponse="acceptee", comment="par courriel", tous=True)
        premiere.refresh_from_db()
        # La première ne peut plus être acceptée, et son acheteur est prévenu sans montant ni nom.
        self.assertEqual(offres.etape(premiere), "autre")
        with self.assertRaises(ValidationError):
            offres.noter(premiere, self.titulaire, "reponse", reponse="acceptee", comment="par SMS", tous=True)
        self.assertIn("Prévenir", Tache.objects.get(offre=premiere, faite_le__isnull=True, genre="").titre)
        texte = offres.message(premiere, None, self.titulaire)[3]
        self.assertIn("a accepté une autre offre", texte)
        for interdit in ("870", "Vidal"):
            self.assertNotIn(interdit, texte)
        premiere = offres.noter(premiere, self.titulaire, "autre")
        self.assertEqual((premiere.etat, bool(premiere.close_le)), ("refusee", True))
        self.assertEqual(Vente.objects.count(), 1)

    def test_delai_passe_prolonge_ou_dit_a_l_acheteur(self):
        offre = self._chez_le_vendeur()
        apres = timezone.now() + timedelta(days=8)
        self.assertEqual(offres.etape(offre, apres), "expiree")
        with self.assertRaises(ValidationError):
            offres.noter(offre, self.titulaire, "reponse", maintenant=apres, reponse="acceptee", comment="par SMS", tous=True)
        with self.assertRaises(ValidationError):  # prolonger demande un écrit
            offres.noter(offre, self.titulaire, "prolonger", maintenant=apres, jusqu_au=apres.date() + timedelta(days=3))
        offre = offres.noter(offre, self.titulaire, "prolonger", maintenant=apres, comment="par SMS", tous=True,
                             jusqu_au=apres.date() + timedelta(days=3))
        # Le vendeur avait lu l'ancienne date : il lit la nouvelle avant de répondre.
        self.assertEqual(offres.etape(offre, apres), "redire")
        a_qui, _, _, texte = offres.message(offre, None, self.titulaire, apres)
        self.assertEqual(a_qui, "vendeur")
        self.assertIn(offres._jour(apres.date() + timedelta(days=3)), texte)
        offre = offres.noter(offre, self.titulaire, "redire", maintenant=apres)
        offre = offres.noter(offre, self.titulaire, "confirmer", maintenant=apres)  # l'acheteur a sa confirmation
        self.assertEqual(offres.etape(offre, apres), "reponse")
        plus_tard = apres + timedelta(days=5)
        texte = offres.message(offre, None, self.titulaire, plus_tard)[3]
        self.assertIn("ne vous engage plus", texte)
        offre = offres.noter(offre, self.titulaire, "expiree", maintenant=plus_tard)
        self.assertEqual((offre.etat, bool(offre.close_le)), ("caduque", True))
        self.assertEqual(self._messages(self.acheteur)[-1], texte)

    def test_offre_retiree_ou_remplacee(self):
        offre = self._chez_le_vendeur()
        offre = offres.noter(offre, self.titulaire, "retirer", comment="par SMS", tous=True)
        self.assertEqual(offres.etape(offre), "vendeur")  # il l'avait lue : il apprend qu'elle est retirée
        self.assertIn("retirent par écrit leur offre", offres.message(offre, None, self.titulaire)[3])
        offre = offres.noter(offre, self.titulaire, "vendeur")
        offre = offres.noter(offre, self.titulaire, "confirmer")
        self.assertTrue(offre.close_le)
        premiere = self._chez_le_vendeur(montant=855000)
        nouvelle = self._offre(montant=865000)
        premiere.refresh_from_db()
        self.assertEqual((premiere.etat, premiere.motif), ("retiree", "Remplacée par une nouvelle offre"))
        self.assertIn("Elle remplace celle de 855\u00a0000\u00a0€", offres.message(nouvelle, "transmettre", self.titulaire)[3])
        self.assertEqual(list(offres.en_cours(self.maison)), [nouvelle])

    def test_plusieurs_vendeurs_ou_un_vendeur_represente(self):
        second = Personne.objects.create(nom="Roche", prenom="Paul", civilite="Monsieur", telephone="06 39 98 00 77")
        Proprietaire.objects.create(maison=self.maison, personne=second)
        Proprietaire.objects.get_or_create(maison=self.maison, personne=self.personne)
        offre = self._chez_le_vendeur()
        self.assertIn("chacun de vous", self._messages(second)[0])
        with self.assertRaises(ValidationError):
            offres.noter(offre, self.titulaire, "reponse", reponse="acceptee", comment="par SMS")
        page = self.client.get(reverse("offre", args=[offre.pk]))
        self.assertContains(page, "Chacun des vendeurs a répondu par écrit")

    def test_cloisonnement_et_adresses_abimees(self):
        offre = self._offre()
        adresse = reverse("offre", args=[offre.pk])
        self.client.force_login(self.nego)
        for chemin in (adresse, self.liste, self.nouvelle_offre):
            self.assertEqual(self.client.get(chemin).status_code, 404)
        self.assertEqual(self.client.post(adresse, {"action": "transmettre"}).status_code, 404)
        offre.refresh_from_db()
        self.assertEqual(offre.etat, "recue")
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.post(adresse, {"action": "nimporte"}), "Ce geste n’existe pas")
        self.assertEqual(self.client.post(adresse, {"action": "reponse", "reponse": "acceptee", "comment": "par SMS",
                                                    "montant": "x" * 500, "jusqu_au": "\x00"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("offre", args=[999999])).status_code, 404)


    def test_chaque_promesse_a_sa_tache_et_rien_de_faux_n_est_ecrit(self):
        offre = self._offre()
        adresse = reverse("offre", args=[offre.pk])
        # Sans l'empreinte du texte lu, rien ne se note.
        self.assertContains(self.client.post(adresse, {"action": "transmettre"}), "Le texte a changé")
        offre = offres.noter(offre, self.titulaire, "transmettre")
        # « Je vous appelle aujourd'hui » : une tâche d'appel au vendeur, pour aujourd'hui.
        appel = Tache.objects.get(genre="appel", personne=self.personne, faite_le__isnull=True)
        self.assertIn(timezone.localdate(appel.pour_le),  # tard le soir, l'appel reste au jour même ou passe au lendemain
                      (timezone.localdate(), timezone.localdate(timezone.now() + timedelta(hours=2))))
        offre = offres.noter(offre, self.titulaire, "accuse")
        # La relance tombe la veille du dernier jour, pas le dernier matin.
        relance = Tache.objects.get(offre=offre, faite_le__isnull=True, genre="")
        veille = offres._jour_travaille(self.dans - timedelta(days=1))  # jamais un dimanche ni un jour férié
        self.assertEqual(timezone.localdate(relance.pour_le), veille)
        self.assertNotEqual(veille.weekday(), 6)
        # Une offre au prix du mandat : on ne dit pas « libre de refuser » avant l'appel.
        au_prix = offres.message(self._offre(montant=895000, acheteur=self._acheteur(nom="Vidal").personne),
                                 "transmettre", self.titulaire)[3]
        self.assertIn("au prix de votre mandat", au_prix)
        self.assertNotIn("libre", au_prix)
        # Le message « une autre offre est acceptée » ne promet aucun rappel que rien ne porte.
        self.assertNotIn("je vous rappelle.", offres.message(offre, "autre", self.titulaire)[3])

    def test_une_date_passee_n_est_jamais_redite_comme_valable(self):
        apres = timezone.now() + timedelta(days=8)
        recue = self._offre()
        self.assertEqual(offres.etape(recue, apres), "expiree")  # jamais transmise : on ne la transmet plus
        offres.noter(recue, self.titulaire, "transmettre", maintenant=apres)  # sans effet
        recue.refresh_from_db()
        self.assertEqual(recue.etat, "recue")
        texte = offres.message(recue, None, self.titulaire, apres)[3]
        self.assertIn("Ce délai est passé", texte)
        # Renouvelée au même prix avec une nouvelle date : c'est une nouvelle offre, pas un doublon avalé.
        nouvelle = offres.saisir(self.maison, self.acheteur, self.titulaire, 850000, apres.date() + timedelta(days=5),
                                 "par courriel", "pret", maintenant=apres)
        self.assertNotEqual(nouvelle.pk, recue.pk)
        self.assertEqual(nouvelle.remplace_id, recue.pk)
        self.assertNotIn("remplace", offres.message(nouvelle, "transmettre", self.titulaire, apres)[3])  # jamais lue par lui
        # Une proposition du vendeur expirée avant d'être dite : on ne l'annonce plus comme valable.
        nouvelle = offres.noter(nouvelle, self.titulaire, "transmettre", maintenant=apres)
        nouvelle = offres.noter(nouvelle, self.titulaire, "accuse", maintenant=apres)
        nouvelle = offres.noter(nouvelle, self.titulaire, "reponse", maintenant=apres, reponse="contre_proposition",
                                comment="par SMS", tous=True, montant=870000, jusqu_au=apres.date() + timedelta(days=2))
        tard = apres + timedelta(days=4)
        self.assertEqual(offres.etape(nouvelle, tard), "expiree")
        a_qui, _, _, texte = offres.message(nouvelle, None, self.titulaire, tard)
        self.assertEqual(a_qui, "vendeur")
        self.assertIn("ce prix ne vous engage plus", texte)

    def test_le_vendeur_est_tenu_par_sa_proposition_et_par_son_oui(self):
        premiere = self._chez_le_vendeur()
        autre = self._acheteur(nom="Vidal").personne
        seconde = self._chez_le_vendeur(montant=870000, acheteur=autre)
        # Le premier acheteur est prévenu qu'une autre offre est arrivée : une tâche le porte.
        self.assertTrue(Tache.objects.filter(genre="appel", personne=self.acheteur, titre__contains="autre offre").exists())
        premiere = offres.noter(premiere, self.titulaire, "reponse", reponse="contre_proposition", comment="par SMS",
                                tous=True, montant=880000, jusqu_au=self.dans, conditions="Signature avant fin mars")
        self.assertIn("Signature avant fin mars", offres.message(premiere, None, self.titulaire)[3])
        self.assertIn("Une autre offre est en cours", offres.message(premiere, None, self.titulaire)[3])
        for reponse in ("acceptee", "contre_proposition"):
            with self.assertRaises(ValidationError):  # il a proposé un prix au premier : il ne peut pas s'engager ailleurs
                offres.noter(seconde, self.titulaire, "reponse", reponse=reponse, comment="par SMS", tous=True,
                             montant=890000, jusqu_au=self.dans)
        page = self.client.get(reverse("offre", args=[seconde.pk]))
        self.assertContains(page, "ce prix le tient")
        self.assertContains(page, "L’autre offre en cours")
        # Une fois une offre acceptée, plus aucune ne se note : ni du même acheteur, ni d'un autre.
        premiere = offres.noter(premiere, self.titulaire, "acheteur")
        offres.noter(premiere, self.titulaire, "suite", reponse="acceptee", comment="par SMS", tous=True)
        for qui in (self.acheteur, autre):
            with self.assertRaises(ValidationError):
                self._offre(montant=890000, acheteur=qui)
        # Si la vente n'aboutit pas, l'offre n'est plus « acceptée » nulle part.
        Vente.objects.update(etat="pret_refuse")
        premiere.refresh_from_db()
        self.assertEqual(offres.statut(premiere)[0], "Vente non aboutie")
        self.assertEqual(offres.etape(premiere), "")
        self.assertIsNone(offres.acceptee_de(self.maison))

    def test_noms_longs_et_mandat_termine(self):
        self.acheteur.prenom, self.acheteur.nom, self.acheteur.conjoint = "P" * 80, "N" * 120, "C" * 120
        self.acheteur.save()
        offre = self._offre()
        self.assertLessEqual(len(offre.au_nom_de), 160)
        from agence.models import Mandat
        Mandat.objects.filter(maison=self.maison).update(etat="termine", motif_etat="fin")
        texte = offres.message(offre, "transmettre", self.titulaire)[3]
        self.assertIn("807\u00a0500\u00a0€ pour vous", texte)  # les chiffres restent ceux du mandat
        self.assertContains(self.client.get(reverse("offre", args=[offre.pk])), "Le mandat n’est plus en cours")
        offre = offres.noter(offre, self.titulaire, "transmettre")
        offre = offres.noter(offre, self.titulaire, "accuse")
        with self.assertRaises(ValidationError):
            offres.noter(offre, self.titulaire, "reponse", reponse="acceptee", comment="par SMS", tous=True)

    # ---- second passage des relecteurs

    def _luc(self):
        personne = self._acheteur(nom="Blanc").personne
        personne.prenom, personne.civilite, personne.conjoint = "Luc", "Monsieur", ""
        personne.save()
        return personne

    def _propose(self, offre, jours=3, maintenant=None):
        jour = timezone.localdate(maintenant) + timedelta(days=jours)
        return offres.noter(offre, self.titulaire, "reponse", reponse="contre_proposition", comment="par SMS", tous=True,
                            montant=880000, jusqu_au=jour, maintenant=maintenant)

    def test_le_vendeur_tenu_par_sa_proposition_le_lit_dans_la_nouvelle_offre(self):
        premiere = self._propose(self._chez_le_vendeur())
        premiere = offres.noter(premiere, self.titulaire, "acheteur")
        seconde = self._offre(acheteur=self._luc(), montant=870000)
        texte = offres.message(seconde, None, self.titulaire)[3]
        self.assertIn("à qui vous avez proposé 880\u00a0000\u00a0€ jusqu’au", texte)
        self.assertIn("ce prix vous tient", texte)
        self.assertIn("vous pouvez seulement refuser cette nouvelle offre, ou attendre", texte)
        self.assertNotIn("libre", texte)
        seconde = offres.noter(seconde, self.titulaire, "transmettre")
        seconde = offres.noter(seconde, self.titulaire, "accuse")
        with self.assertRaises(ValidationError):  # pas deux prix tenus à la fois
            self._propose(seconde)
        # L'acheteur de la première sait, par un appel, qu'une autre offre est arrivée.
        self.assertTrue(Tache.objects.filter(offre=premiere, genre="appel", faite_le__isnull=True,
                                             titre__contains="une autre offre est arrivée").exists())
        # Sa nouvelle offre remplace la première : la proposition du vendeur n'a plus d'objet, et on le lui dit.
        neuve = self._offre(montant=872000)
        self.assertIn("Votre proposition de 880\u00a0000\u00a0€ n’a donc plus d’objet : ce prix ne vous engage plus",
                      offres.message(neuve, None, self.titulaire)[3])

    def test_deux_noms_deux_ecrits_et_la_date_redite_ne_survit_pas(self):
        offre = self._propose(self._chez_le_vendeur())
        offre = offres.noter(offre, self.titulaire, "acheteur")
        with self.assertRaises(ValidationError):  # Marc et Élise : il faut l'écrit de chacun
            offres.noter(offre, self.titulaire, "suite", reponse="acceptee", comment="par SMS")
        with self.assertRaises(ValidationError):
            offres.noter(offre, self.titulaire, "retirer", comment="par SMS")
        autre = self._chez_le_vendeur(acheteur=self._luc(), montant=870000)
        autre = offres.noter(autre, self.titulaire, "prolonger", comment="par SMS",
                             jusqu_au=timezone.localdate() + timedelta(days=9))
        self.assertTrue(autre.date_a_redire)
        autre = offres.noter(autre, self.titulaire, "reponse", reponse="refusee", comment="par SMS", tous=True)
        self.assertFalse(autre.date_a_redire)
        self.assertEqual(offres.etape(autre), "acheteur")
        self.assertIn("votre offre prend fin et ne vous engage plus", offres.message(autre, None, self.titulaire)[3])

    def test_l_acheteur_recoit_la_confirmation_de_ce_qu_il_ecrit(self):
        offre = self._chez_le_vendeur(acheteur=self._luc(), montant=870000)
        jour = timezone.localdate() + timedelta(days=9)
        offre = offres.noter(offre, self.titulaire, "prolonger", comment="par SMS", jusqu_au=jour)
        offre = offres.noter(offre, self.titulaire, "redire")  # au vendeur d'abord
        a_qui, _, _, texte = offres.message(offre, None, self.titulaire)
        self.assertEqual((a_qui, offres.etape(offre)), ("acheteur", "confirmer"))
        self.assertIn("est maintenue jusqu’au", texte)
        offre = offres.noter(offre, self.titulaire, "confirmer")
        self.assertEqual(offres.etape(offre), "reponse")
        offre = offres.noter(offre, self.titulaire, "retirer", comment="par SMS")
        self.assertEqual(offres.etape(offre), "vendeur")
        self.assertNotIn("Aucune offre", offres.resume(self.maison))  # il reste un mot à dire
        self.assertIn("Je vous appelle aujourd’hui pour en parler", offres.message(offre, None, self.titulaire)[3])
        offre = offres.noter(offre, self.titulaire, "vendeur")
        self.assertIsNone(offre.close_le)
        self.assertIn("est retirée, et elle ne vous engage plus", offres.message(offre, None, self.titulaire)[3])
        offre = offres.noter(offre, self.titulaire, "confirmer")
        self.assertTrue(offre.close_le)
        # L'appel promis au vendeur reste dû, rien d'autre.
        restent = list(Tache.objects.filter(offre=offre, faite_le__isnull=True).values_list("genre", flat=True))
        self.assertEqual(restent, ["appel"])

    def test_proposition_expiree_avant_d_etre_dite_l_acheteur_est_prevenu(self):
        offre = self._propose(self._chez_le_vendeur(), jours=1)
        apres = timezone.now() + timedelta(days=3)
        offre = offres.noter(offre, self.titulaire, "expiree", maintenant=apres)
        self.assertIsNone(offre.close_le)  # l'acheteur n'a encore rien lu
        a_qui, _, _, texte = offres.message(offre, None, self.titulaire, apres)
        self.assertEqual(a_qui, "acheteur")
        self.assertIn("Il avait proposé 880\u00a0000\u00a0€ jusqu’au", texte)
        self.assertIn("Votre offre prend fin et ne vous engage plus. Je vous appelle aujourd’hui", texte)
        self.assertNotIn("ne propose pas d’autre prix", texte)
        offre = offres.noter(offre, self.titulaire, "acheteur", maintenant=apres)
        self.assertTrue(offre.close_le)
        self.assertTrue(Tache.objects.filter(offre=offre, genre="appel", personne=self.acheteur,
                                             faite_le__isnull=True).exists())

    def test_les_promesses_du_second_passage(self):
        offre = self._offre(acheteur=self._luc(), montant=870000, financement="pret")
        offre = offres.noter(offre, self.titulaire, "transmettre")
        self.assertTrue(Tache.objects.filter(offre=offre, titre__contains="Accord de banque",
                                             faite_le__isnull=True).exists())
        accuse = offres.message(offre, None, self.titulaire)[3]
        self.assertIn("environ 7 à 8 % du prix", accuse)
        self.assertNotIn("Les autres acheteurs savent", accuse)
        offre = offres.noter(offre, self.titulaire, "accuse")
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="acceptee", comment="par SMS", tous=True)
        texte = offres.message(offre, None, self.titulaire)[3]
        self.assertIn("Ce dépôt vous est rendu en entier si vous vous rétractez dans les dix jours", texte)
        self.assertIn("ou si votre prêt est refusé : cette condition sera écrite dans le compromis", texte)
        for geste in ("acheteur", "vendeur"):
            self.assertNotIn(" ;", offres.message(offre, geste, self.titulaire)[3])
        # Une vente qui échoue : « une autre offre est acceptée » n'est plus à dire.
        autre = Offre.objects.create(maison=self.maison, acheteur=self.acheteur, montant=850000, etat="transmise",
                                     recue_le=timezone.now(), responsable=self.titulaire)
        Tache.objects.create(titre="Prévenir X : une autre offre est acceptée", offre=autre, maison=self.maison,
                             pour_le=timezone.now(), responsable=self.titulaire)
        offres.vente_non_aboutie(Vente.objects.get(offre=offre))
        self.assertFalse(Tache.objects.filter(offre=autre, faite_le__isnull=True,
                                              titre__contains="offre est acceptée").exists())

    # ---- troisième passage des relecteurs

    def test_le_vendeur_lit_toutes_les_offres_avant_de_s_engager(self):
        premiere = self._chez_le_vendeur()
        seconde = self._offre(acheteur=self._luc(), montant=880000)  # reçue, pas encore transmise
        with self.assertRaises(ValidationError):
            offres.noter(premiere, self.titulaire, "reponse", reponse="acceptee", comment="par SMS", tous=True)
        seconde = offres.noter(seconde, self.titulaire, "transmettre")
        seconde = offres.noter(seconde, self.titulaire, "accuse")
        # L'offre retirée : le vendeur lit que l'autre attend toujours sa réponse.
        premiere = offres.noter(premiere, self.titulaire, "retirer", comment="par SMS", tous=True)
        texte = offres.message(premiere, None, self.titulaire)[3]
        self.assertIn("L’offre de Luc Blanc (880\u00a0000\u00a0€, valable jusqu’au", texte)
        self.assertIn("attend toujours votre réponse écrite", texte)
        self.assertNotIn("reste en vente", texte)

    def test_l_offre_remplacee_puis_retiree_le_vendeur_l_apprend(self):
        premiere = self._chez_le_vendeur(montant=855000)
        nouvelle = self._offre(montant=865000)  # remplace, pas encore transmise
        nouvelle = offres.noter(nouvelle, self.titulaire, "retirer", comment="par SMS", tous=True)
        self.assertEqual(offres.etape(nouvelle), "vendeur")
        self.assertIn("retirent par écrit leur offre de 855\u00a0000\u00a0€", offres.message(nouvelle, None, self.titulaire)[3])
        # Même chose si la nouvelle passe sa date sans avoir été transmise.
        autre = self._chez_le_vendeur(acheteur=self._luc(), montant=870000)
        suivante = self._offre(acheteur=autre.acheteur, montant=872000)
        apres = timezone.now() + timedelta(days=12)
        self.assertIn("sans qu’elle ait pu être transmise", offres.message(suivante, None, self.titulaire, apres)[3])
        suivante = offres.noter(suivante, self.titulaire, "expiree", maintenant=apres)
        self.assertEqual(offres.etape(suivante, apres), "vendeur")
        self.assertIn("(870\u00a0000\u00a0€) que je vous avais transmise a pris fin",
                      offres.message(suivante, None, self.titulaire, apres)[3])
        suivante = offres.noter(suivante, self.titulaire, "vendeur", maintenant=apres)
        self.assertTrue(suivante.close_le)

    def test_ce_que_l_acheteur_lit_selon_son_financement_et_ses_noms(self):
        luc = self._luc()
        Financement.objects.create(personne=luc, type="comptant", verifie_le=timezone.now())
        offre = self._offre(acheteur=luc, montant=870000, financement="pret")
        vendeur = offres.message(offre, None, self.titulaire)[3]
        self.assertIn("je n’ai pas encore vu de justificatif de la banque", vendeur)  # des fonds vus ne sont pas un accord de prêt
        offre = offres.noter(offre, self.titulaire, "transmettre")
        self.assertIn("oui vous engage à acheter à ce prix", offres.message(offre, None, self.titulaire)[3])
        comptant = self._offre(acheteur=self._acheteur(nom="Roux").personne, montant=860000, financement="comptant")
        comptant = offres.noter(comptant, self.titulaire, "transmettre")
        comptant = offres.noter(comptant, self.titulaire, "accuse")
        offres.noter(offre, self.titulaire, "accuse")
        comptant = offres.noter(comptant, self.titulaire, "reponse", reponse="acceptee", comment="par SMS", tous=True)
        texte = offres.message(comptant, None, self.titulaire)[3]
        self.assertNotIn("votre prêt", texte)
        self.assertIn("Vous achetez sans prêt", texte)
        for nom in ("Marc & Élise Jourdan", "Marc ET Élise Jourdan", "Jourdan Marc, Jourdan Élise"):
            comptant.au_nom_de = nom
            self.assertTrue(offres.a_plusieurs(comptant), nom)
        comptant.au_nom_de = "SCI Terre et Mer"
        self.assertFalse(offres.a_plusieurs(comptant))

    # ---- quatrième passage : les derniers points du contradicteur

    def test_derniers_verrous(self):
        # Deux noms, quelle que soit l'écriture : l'écrit de chacun, dès la saisie.
        refus = offres.refus_de_saisir(self.maison, self._luc(), 870000, self.dans, "par SMS", "comptant",
                                       au_nom_de="Luc & Anne Blanc", tous=False)
        self.assertIn("deux noms", refus)
        # Une proposition du vendeur pas encore dite ne s'efface pas sous une nouvelle offre du même acheteur.
        offre = self._propose(self._chez_le_vendeur())
        self.assertIn("dites-le-lui d’abord", offres.refus_de_saisir(
            self.maison, self.acheteur, 872000, self.dans, "par SMS", "pret", au_nom_de=offre.au_nom_de))
        offre = offres.noter(offre, self.titulaire, "acheteur")
        # Le vendeur tenu par ce prix : une autre offre retirée ne lui rend pas sa liberté.
        tiers = self._chez_le_vendeur(acheteur=self._luc(), montant=870000)
        attente = self._chez_le_vendeur(acheteur=self._acheteur(nom="Roux").personne, montant=860000)
        tiers = offres.noter(tiers, self.titulaire, "prolonger", comment="par SMS",
                             jusqu_au=timezone.localdate() + timedelta(days=9))
        redit = offres.message(tiers, None, self.titulaire)[3]
        self.assertIn("vous pouvez seulement refuser cette offre, ou attendre", redit)
        self.assertNotIn("un oui écrit vous engage", redit)
        tiers = offres.noter(tiers, self.titulaire, "redire")
        self.assertNotIn("vous engage à acheter", offres.message(tiers, None, self.titulaire)[3])
        tiers = offres.noter(tiers, self.titulaire, "confirmer")
        tiers = offres.noter(tiers, self.titulaire, "retirer", comment="par SMS")
        texte = offres.message(tiers, None, self.titulaire)[3]
        self.assertNotIn("accepter", texte)
        self.assertIn("Je vous appelle aujourd’hui pour en parler", texte)
        # Il ne maintient pas son prix tant qu'une offre reçue ne lui est pas transmise.
        self._offre(acheteur=self._acheteur(nom="Morel").personne, montant=890000)
        with self.assertRaises(ValidationError):
            offres.noter(offre, self.titulaire, "prolonger", comment="par SMS", tous=True,
                         jusqu_au=timezone.localdate() + timedelta(days=6))
        self.assertTrue(attente.pk)


for _nom in dir(test_ecrans.AcheteursEtVisites):  # les essais hérités sont déjà lancés ailleurs : pas deux fois
    if _nom.startswith("test_") and _nom not in vars(Offres):
        setattr(Offres, _nom, None)
