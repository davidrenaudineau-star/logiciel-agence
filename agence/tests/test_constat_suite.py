"""La suite du constat : le son retiré des vidéos, la remise au vendeur dans son espace, et sa réponse."""
import struct
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import ProtectedError
from django.urls import reverse

from agence import constats, espace
from agence.models import AvisConstat, Constat, Journal, Mandat, Personne, Proprietaire, Tache

from . import test_constat
from .test_constat import boite


def _piste(genre, departs):
    table = boite(b"stco", b"\x00" * 4 + struct.pack(f">I{len(departs)}I", len(departs), *departs))
    media = boite(b"hdlr", b"\x00" * 8 + genre + b"\x00" * 12) + boite(b"minf", boite(b"stbl", table))
    return boite(b"trak", boite(b"tkhd", b"\x00" * 8) + boite(b"mdia", media))


def video_parlante(morcelee=False):
    """Un film avec son image (« I ») et son son (« S ») mêlés dans les données, comme un téléphone les écrit."""
    tete = boite(b"ftyp", b"mp42" + b"\x00\x00\x00\x00" + b"mp42")
    donnees = b"I" * 40 + b"S" * 30 + b"I" * 20 + b"S" * 10
    debut = len(tete) + 8
    film = boite(b"moov", boite(b"mvhd", b"\x00" * 8) + _piste(b"vide", [debut, debut + 70])
                 + _piste(b"soun", [debut + 40, debut + 90]))
    brut = tete + boite(b"mdat", donnees) + film + (boite(b"moof", b"\x00" * 8) if morcelee else b"")
    return SimpleUploadedFile("salon.mp4", brut, content_type="video/mp4")


class _Socle(test_constat.ConstatDeLaMaison):
    pass


for _nom in dir(test_constat.ConstatDeLaMaison):  # les essais hérités sont déjà lancés ailleurs
    if _nom.startswith("test_"):
        setattr(_Socle, _nom, None)


class ConstatRemisAuVendeur(_Socle):
    def setUp(self):
        super().setUp()
        lien = self.maison.proprietaires.order_by("pk").first()
        if lien is None:
            lien = Proprietaire.objects.create(maison=self.maison, personne=self.personne,
                                               titre=Proprietaire.Titre.SEUL)
        self.vendeur = lien.personne
        if not self.vendeur.telephone:
            self.vendeur.telephone = "06 39 98 01 31"
            self.vendeur.save()
        self.chez_lui = reverse("espace_constat", args=[self.maison.pk])

    def _scelle(self):
        constat = self._complet()
        constats.ajouter_un_objet(constat, "Four", "reste")
        constats.ajouter_un_objet(constat, "Luminaires", "a_voir")
        constats.legender(constat, constat.vues.filter(zone="facade").first().pk, "Façade sud")
        constats.noter(constat, "", "Fissure fine au garage.", "2 clés", "Mme Durand", "conjoint")
        return constats.sceller(constat, self.titulaire)

    def _vendeur_entre(self, personne=None):
        secret = espace.ouvrir(personne or self.vendeur, self.titulaire)
        self.client.logout()
        self.client.post(reverse("espace_entrer", args=[secret]))

    def test_une_video_est_gardee_sans_le_son(self):
        constat = self._commencer()
        constats.ajouter(constat, self.titulaire, "sejour", [video_parlante()])
        vue = constat.vues.get()
        with default_storage.open(vue.fichier) as garde:
            brut = garde.read()
        self.assertEqual(len(brut), vue_taille := len(video_parlante().read()))
        self.assertNotIn(b"S" * 10, brut)  # la voix n'est plus dans le fichier, pas seulement cachée
        self.assertIn(b"I" * 40, brut)
        self.assertIn(b"I" * 20, brut)
        self.assertNotIn(b"soun", brut)
        self.assertEqual(brut.count(b"trak"), 1)
        self.assertEqual(vue_taille, len(brut))

    def test_un_film_en_morceaux_dont_le_son_ne_peut_pas_partir_est_refuse(self):
        constat = self._commencer()
        with self.assertRaises(ValidationError) as refus:
            constats.ajouter(constat, self.titulaire, "sejour", [video_parlante(morcelee=True)])
        self.assertIn("son de cette vidéo", refus.exception.messages[0])
        self.assertFalse(constat.vues.exists())

    def test_un_son_qui_pointe_hors_des_donnees_est_refuse(self):
        tete = boite(b"ftyp", b"mp42" + b"\x00\x00\x00\x00" + b"mp42")
        film = boite(b"moov", boite(b"mvhd", b"\x00" * 8) + _piste(b"soun", [4]))
        constat = self._commencer()
        with self.assertRaises(ValidationError):
            constats.ajouter(constat, self.titulaire, "sejour",
                             [SimpleUploadedFile("x.mp4", tete + boite(b"mdat", b"I" * 40) + film)])

    def test_le_vendeur_ne_lit_le_constat_qu_une_fois_remis(self):
        constat = self._scelle()
        self.assertContains(self.client.get(self.ecran), ">Remettre au vendeur</button>")
        self.assertTrue(constats.resume(self.maison).startswith("À remettre au vendeur · scellé le"))
        vue = constat.vues.filter(zone="facade").first()
        image = reverse("espace_constat_vue", args=[self.maison.pk, vue.pk])
        self._vendeur_entre()
        self.assertEqual(self.client.get(self.chez_lui).status_code, 404)
        self.assertEqual(self.client.get(image).status_code, 404)
        self.assertNotContains(self.client.get(reverse("espace")), "Le constat de votre maison")
        constats.remettre(constat, self.titulaire)
        self.assertContains(self.client.get(reverse("espace")), "À relire : dites-nous s’il est exact")
        page = self.client.get(self.chez_lui)
        for attendu in ("Le constat de votre maison", "Façade sud", "Four", "À décider plus tard", "2 clés",
                        "Fissure fine au garage.", "Liste relue à voix haute avec Mme Durand (conjoint du propriétaire)",
                        "Tout est exact", constat.empreinte[:8], "sans le son", "ni une signature",
                        "rien n’est considéré comme accepté"):
            self.assertContains(page, attendu)
        self.assertEqual(self.client.get(image).status_code, 200)
        self.assertEqual(Journal.objects.filter(action="constat de la maison remis au vendeur").count(), 1)
        constats.remettre(constat, self.titulaire)  # une seconde fois ne change ni la date ni le journal
        self.assertEqual(Journal.objects.filter(action="constat de la maison remis au vendeur").count(), 1)

    def test_un_constat_ouvert_ne_se_remet_pas(self):
        constat = self._complet()
        reponse = self.client.post(self.ecran, {"action": "remettre"})
        self.assertContains(reponse, "Scellez d’abord le constat")
        self.assertIsNone(Constat.objects.get(pk=constat.pk).remis_le)

    def test_un_autre_client_ne_lit_ni_le_constat_ni_ses_photos(self):
        constat = self._scelle()
        self.client.post(self.ecran, {"action": "remettre"})
        vue = constat.vues.first()
        autre = Personne.objects.create(prenom="Luc", nom="Voisin", telephone="06 39 98 02 02",
                                        responsable=self.titulaire)
        ailleurs = self.maison.__class__.objects.create(adresse="3 rue du Puits", commune="Éguilles",
                                                         responsable=self.titulaire)
        Proprietaire.objects.create(maison=ailleurs, personne=autre, titre=Proprietaire.Titre.SEUL)
        self._vendeur_entre(autre)
        self.assertEqual(self.client.get(self.chez_lui).status_code, 404)
        self.assertEqual(self.client.get(reverse("espace_constat", args=[ailleurs.pk])).status_code, 404)
        for maison in (self.maison.pk, ailleurs.pk):
            self.assertEqual(self.client.get(reverse("espace_constat_vue", args=[maison, vue.pk])).status_code, 404)
        self.assertEqual(self.client.post(self.chez_lui, {"action": "exact"}).status_code, 404)
        self.assertFalse(AvisConstat.objects.exists())
        self.client.logout()
        self.assertNotEqual(self.client.get(self.chez_lui).status_code, 200)

    def test_le_vendeur_dit_le_constat_exact_une_fois(self):
        constat = self._scelle()
        constats.remettre(constat, self.titulaire)
        self._vendeur_entre()
        suite = self.client.post(self.chez_lui, {"action": "exact"})
        self.assertRedirects(suite, self.chez_lui + "#reponse", fetch_redirect_response=False)
        avis = AvisConstat.objects.get()
        self.assertTrue(avis.exact)
        self.assertEqual((avis.personne, avis.empreinte), (self.vendeur, constat.empreinte))
        page = self.client.get(self.chez_lui)
        self.assertContains(page, "Vous avez dit ce constat <b>exact</b> le")
        self.assertNotContains(page, "Tout est exact</button>")
        self.assertContains(self.client.post(self.chez_lui, {"action": "exact"}), "déjà dit ce constat exact",
                            status_code=400)
        self.assertEqual(AvisConstat.objects.count(), 1)
        self.assertContains(self.client.get(reverse("espace")), "Dit exact le")
        with self.assertRaises(ProtectedError):
            avis.delete()
        avis.remarque = "réécrite"
        with self.assertRaises(ProtectedError):
            avis.save()
        journal = Journal.objects.get(action="constat dit exact par le vendeur")
        self.assertIn(str(self.vendeur), journal.detail)
        self.assertFalse(Tache.objects.filter(titre=constats.TITRE_REMARQUE).exists())
        # Il remarque autre chose le lendemain : la voie écrite reste ouverte, et l'agent est prévenu.
        self.assertContains(page, "Ajouter une remarque")
        self.client.post(self.chez_lui, {"action": "remarque", "remarque": "J’ai oublié : le portail est en panne."})
        self.assertEqual(Tache.objects.filter(titre=constats.TITRE_REMARQUE, faite_le__isnull=True).count(), 1)
        self.client.force_login(self.titulaire)
        page = self.client.get(self.ecran)
        self.assertContains(page, "A dit le constat exact dans son espace")
        self.assertContains(page, "le portail est en panne")
        self.assertEqual(constats.etat_chez_le_vendeur(self.maison), constats.A_LIRE)

    def test_sa_remarque_arrive_a_l_agent_et_rien_ne_se_perd(self):
        constat = self._scelle()
        constats.remettre(constat, self.titulaire)
        self._vendeur_entre()
        court = self.client.post(self.chez_lui, {"action": "remarque", "remarque": "non"})
        self.assertContains(court, "Écrivez en quelques mots", status_code=400)
        self.assertContains(court, ">non</textarea>", status_code=400)
        self.assertFalse(AvisConstat.objects.exists())
        self.client.post(self.chez_lui, {"action": "remarque", "remarque": "Le four part avec nous, pas l’inverse."})
        self.client.post(self.chez_lui, {"action": "remarque", "remarque": "Et la photo du garage est celle du voisin."})
        self.assertEqual(Tache.objects.filter(titre=constats.TITRE_REMARQUE, faite_le__isnull=True).count(), 1)
        self.assertContains(self.client.get(self.chez_lui), "Le four part avec nous")
        self.assertContains(self.client.get(reverse("espace")), "Votre remarque est partie")
        self.assertEqual(Constat.objects.get(pk=constat.pk).empreinte, constat.empreinte)
        self.client.force_login(self.titulaire)
        self.assertTrue(constats.resume(self.maison).startswith(constats.A_LIRE))
        page = self.client.get(self.ecran)
        self.assertContains(page, "Le four part avec nous")
        self.assertContains(page, "Noter la suite donnée")
        un, deux = AvisConstat.objects.order_by("pk")
        sans = self.client.post(self.ecran, {"action": "suite", "avis": un.pk, "suite": ""})
        self.assertContains(sans, "Écrivez en une ligne ce qui a été convenu")
        self.assertTrue(Tache.objects.filter(titre=constats.TITRE_REMARQUE, faite_le__isnull=True).exists())
        self.client.post(self.ecran, {"action": "suite", "avis": un.pk,
                                      "suite": "Appelé le 22 : le four part, l’acheteur sera prévenu."})
        # Chaque remarque reçoit sa propre suite : la seconde attend encore, la tâche aussi.
        self.assertEqual(AvisConstat.objects.get(pk=deux.pk).suite, "")
        self.assertTrue(Tache.objects.filter(titre=constats.TITRE_REMARQUE, faite_le__isnull=True).exists())
        self.assertContains(self.client.post(self.ecran, {"action": "suite", "avis": un.pk, "suite": "Encore une fois."}),
                            "déjà reçu sa suite")
        # Ni l'avis d'une autre maison, ni un « exact », ne reçoivent de suite d'ici.
        ailleurs = self.maison.__class__.objects.create(adresse="3 rue du Puits", commune="Éguilles",
                                                         responsable=self.titulaire)
        Proprietaire.objects.create(maison=ailleurs, personne=self.vendeur, titre=Proprietaire.Titre.SEUL)
        autre = Constat.objects.create(maison=ailleurs, commence_par=self.titulaire, scelle_le=constat.scelle_le,
                                       scelle_par=self.titulaire, remis_le=constat.scelle_le, empreinte="x")
        etranger = AvisConstat.objects.create(constat=autre, personne=self.vendeur, exact=False, remarque="Ailleurs.",
                                              empreinte="x")
        self.assertContains(self.client.post(self.ecran, {"action": "suite", "avis": etranger.pk, "suite": "Pas ici."}),
                            "n’est pas sur ce constat")
        self.assertEqual(AvisConstat.objects.get(pk=etranger.pk).suite, "")
        self.client.post(self.ecran, {"action": "suite", "avis": deux.pk, "suite": "Photo du garage refaite jeudi."})
        self.assertFalse(Tache.objects.filter(titre=constats.TITRE_REMARQUE, faite_le__isnull=True).exists())
        page = self.client.get(self.ecran)
        self.assertNotContains(page, "Noter la suite donnée")
        self.assertContains(page, "le four part, l’acheteur sera prévenu")
        self.assertEqual(constats.etat_chez_le_vendeur(self.maison), f"Suite notée, attend le « exact » de {self.vendeur}")
        self.assertIn("Convenu le", constats.liste_pour_le_notaire(constat))
        self.assertIn("Le four part avec nous", constats.liste_pour_le_notaire(constat))
        self.assertTrue(Journal.objects.filter(action="suite donnée à la remarque du vendeur",
                                               auteur=self.titulaire).exists())
        self.assertTrue(constats.intact(Constat.objects.get(pk=constat.pk)))
        self._vendeur_entre()
        page = self.client.get(self.chez_lui)
        self.assertContains(page, "le four part, l’acheteur sera prévenu")  # le vendeur lit la suite donnée
        self.assertContains(page, "Finalement, tout est exact")
        self.assertContains(self.client.get(reverse("espace")), "a répondu à votre remarque")
        # Après en avoir parlé, il peut encore dire le constat exact.
        self.client.post(self.chez_lui, {"action": "exact"})
        self.assertTrue(constats.reponse_de(constat, self.vendeur)["exact"])

    def test_une_remarque_ne_se_perd_pas_quand_le_constat_suivant_s_ouvre(self):
        constat = self._scelle()
        constats.remettre(constat, self.titulaire)
        constats.repondre(constat, self.vendeur, False, "L’abri de jardin reste.")
        suivant = constats.commencer(self.maison, self.titulaire)  # l'agent corrige avant d'avoir noté la suite
        Constat.objects.filter(pk=suivant.pk).update(moment="suivi")
        suivant.refresh_from_db()
        self.assertEqual(constats.resume(self.maison), constats.A_LIRE + " · constat suivant en cours")
        page = self.client.get(self.ecran)
        ancien = reverse("constat_ancien", args=[self.maison.pk, constat.pk])
        self.assertContains(page, "Une remarque du vendeur attend sur le constat du")
        self.assertContains(page, ancien + "#remise")
        self.assertContains(self.client.get(ancien), "Noter la suite donnée")
        self.assertIn("un constat suivant est ouvert, pas encore scellé", constats.a_rappeler_pour_la_vente(self.maison))
        self.client.post(ancien, {"action": "suite", "avis": AvisConstat.objects.get().pk,
                                  "suite": "Corrigé dans le constat suivant."})
        self.assertFalse(constats.a_lire(self.maison))
        self.assertFalse(Tache.objects.filter(titre=constats.TITRE_REMARQUE, faite_le__isnull=True).exists())
        # Un autre geste sur un constat d'avant reste sans effet.
        self.client.post(ancien, {"action": "noter", "cles": "9 clés"})
        self.assertEqual(Constat.objects.get(pk=constat.pk).cles, "2 clés")
        self.assertTrue(constats.intact(Constat.objects.get(pk=constat.pk)))
        self.assertFalse(suivant.scelle_le)

    def test_noter_la_suite_peut_ouvrir_le_constat_suivant(self):
        constat = self._scelle()
        constats.remettre(constat, self.titulaire)
        constats.repondre(constat, self.vendeur, False, "L’abri de jardin reste.")
        suite = self.client.post(self.ecran, {"action": "suite", "avis": AvisConstat.objects.get().pk,
                                              "suite": "Il a raison, je corrige.", "puis": "suivant"})
        self.assertRedirects(suite, self.ecran, fetch_redirect_response=False)
        self.assertEqual(constats.courant(self.maison).suite_de, constat)

    def test_le_suivant_se_remet_avec_celui_qu_il_complete_et_on_repond_au_dernier(self):
        premier = self._scelle()
        suivant = constats.commencer(self.maison, self.titulaire)
        Constat.objects.filter(pk=suivant.pk).update(moment="suivi")
        suivant.refresh_from_db()
        constats.ajouter(suivant, self.titulaire, "facade", [self._photo(40)])
        suivant = constats.sceller(suivant, self.titulaire)
        vue = premier.vues.first()
        self._vendeur_entre()
        self.assertEqual(self.client.get(reverse("espace_constat_vue", args=[self.maison.pk, vue.pk])).status_code, 404)
        constats.remettre(suivant, self.titulaire)
        self.assertIsNotNone(Constat.objects.get(pk=premier.pk).remis_le)
        self.assertContains(self.client.get(self.chez_lui), reverse("espace_constat_ancien",
                                                                    args=[self.maison.pk, premier.pk]))
        ancien = reverse("espace_constat_ancien", args=[self.maison.pk, premier.pk])
        self.assertContains(self.client.get(ancien), "c’est à celui-là que l’on répond")
        self.assertContains(self.client.post(ancien, {"action": "exact"}), "plus récent", status_code=400)
        self.assertFalse(AvisConstat.objects.exists())
        self.assertEqual(self.client.get(reverse("espace_constat_vue", args=[self.maison.pk, vue.pk])).status_code, 200)

    def test_l_agent_note_une_reponse_donnee_autrement_et_l_ecran_le_dit(self):
        constat = self._scelle()
        constats.remettre(constat, self.titulaire)
        from django.utils import timezone
        jour = timezone.localdate()
        refus = self.client.post(self.ecran, {"action": "autrement", "personne": self.vendeur.pk, "moyen": "pigeon",
                                              "dit_le": jour.isoformat()})
        self.assertContains(refus, "Dites comment il vous a répondu")
        for faux in ("", "demain", (jour + timedelta(days=1)).isoformat(), (jour - timedelta(days=3)).isoformat()):
            refus = self.client.post(self.ecran, {"action": "autrement", "personne": self.vendeur.pk,
                                                  "moyen": "telephone", "dit_le": faux})
            self.assertContains(refus, "Donnez le jour où il vous l’a dit")
        self.client.post(self.ecran, {"action": "autrement", "personne": self.vendeur.pk, "moyen": "telephone",
                                      "dit_le": jour.isoformat()})
        avis = AvisConstat.objects.get()
        self.assertEqual((avis.note_par, avis.moyen, avis.exact, avis.dit_le), (self.titulaire, "telephone", True, jour))
        self.assertContains(self.client.get(self.ecran), "Dit exact au téléphone")
        self.assertContains(self.client.get(self.ecran), "noté par")
        preuve = self.client.get(reverse("constat_preuve", args=[self.maison.pk, constat.pk]))
        self.assertContains(preuve, "pas par le vendeur lui-même")
        self.assertContains(preuve, constat.empreinte)
        self._vendeur_entre()
        self.assertContains(self.client.get(self.chez_lui), "a noté que vous avez dit ce constat")
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(reverse("constat_preuve", args=[self.maison.pk, constat.pk])).status_code, 404)
        self.assertEqual(self.client.post(self.ecran, {"action": "autrement", "personne": self.vendeur.pk,
                                                       "moyen": "papier"}).status_code, 404)

    def test_une_relance_attend_sept_jours_et_se_ferme_a_la_reponse(self):
        constat = self._scelle()
        remis = constats.remettre(constat, self.titulaire)
        tache = Tache.objects.get(titre__startswith=constats.TITRE_RELANCE)
        self.assertIn(str(self.vendeur), tache.titre)  # la relance dit qui appeler
        self.assertEqual((tache.pour_le - remis.remis_le).days, 7)
        self.assertIsNone(tache.faite_le)
        self.assertIn("sans réponse", constats.resume(self.maison))
        # Remettre une seconde fois ne crée rien ; cocher la relance sans réponse la fait revenir dans sept jours.
        self.client.post(self.ecran, {"action": "remettre"})
        self.assertEqual(Tache.objects.filter(titre__startswith=constats.TITRE_RELANCE).count(), 1)
        self.client.post(reverse("tache_faite", args=[tache.pk]))
        self.assertIsNotNone(Tache.objects.get(pk=tache.pk).faite_le)
        tache = Tache.objects.get(titre__startswith=constats.TITRE_RELANCE, faite_le__isnull=True)
        self.assertContains(self.client.get(reverse("constat_preuve", args=[self.maison.pk, constat.pk])),
                            "notée par l’agent le")
        self.client.post(reverse("tache_rouverte", args=[tache.pk]))  # décochée : pas deux relances ouvertes
        self.assertEqual(Tache.objects.filter(titre__startswith=constats.TITRE_RELANCE, faite_le__isnull=True).count(), 1)
        # Trois rappels cochés sans réponse : le logiciel n'en recrée plus.
        for _ in range(3):
            ouverte = Tache.objects.filter(titre__startswith=constats.TITRE_RELANCE, faite_le__isnull=True).first()
            if ouverte:
                self.client.post(reverse("tache_faite", args=[ouverte.pk]))
        self.assertFalse(Tache.objects.filter(titre__startswith=constats.TITRE_RELANCE, faite_le__isnull=True).exists())
        self.assertEqual(len(constats.relances_faites(self.maison, remis)), 3)
        self.assertContains(self.client.get(self.ecran), "relancé trois fois")
        tache = Tache.objects.filter(titre__startswith=constats.TITRE_RELANCE).first()
        self.assertIn(f"{self.vendeur} n’a pas dit le constat exact", constats.a_rappeler_pour_la_vente(self.maison))
        self.assertIn("une ligne reste à décider (luminaires)", constats.a_rappeler_pour_la_vente(self.maison))
        constats.repondre(constat, self.vendeur, True)
        self.assertIsNotNone(Tache.objects.get(pk=tache.pk).faite_le)
        self.assertIn("Constat dit exact par", constats.liste_pour_le_notaire(constat))
        self.assertEqual(constats.a_rappeler_pour_la_vente(self.maison), ["une ligne reste à décider (luminaires)"])
        self.assertIn("Reste dans la maison : Four.", constats.liste_pour_le_notaire(constat))

    def test_ce_qui_est_convenu_avec_l_un_ne_part_pas_chez_l_autre(self):
        constat = self._scelle()
        autre = Personne.objects.create(prenom="Zoé", nom="Martin", telephone="06 39 98 03 03", responsable=self.titulaire)
        Proprietaire.objects.create(maison=self.maison, personne=autre, titre=Proprietaire.Titre.INDIVISION)
        constats.remettre(constat, self.titulaire)
        self.assertIn(" et ", Tache.objects.get(titre__startswith=constats.TITRE_RELANCE).titre)
        sien = constats.repondre(constat, self.vendeur, False, "Le four part avec nous.")
        relance = Tache.objects.get(titre__startswith=constats.TITRE_RELANCE, faite_le__isnull=True)
        self.assertEqual(relance.titre, f"{constats.TITRE_RELANCE}{autre}, sans réponse")  # il ne reste qu'elle
        constats.repondre(constat, autre, False, "La fissure du garage est ancienne.")
        self.assertIsNotNone(Tache.objects.get(pk=relance.pk).faite_le)
        self.client.post(self.ecran, {"action": "suite", "avis": sien.pk, "suite": "Vu avec lui au téléphone : le four part."})
        self._vendeur_entre(autre)
        page = self.client.get(self.chez_lui)
        self.assertContains(page, "La fissure du garage est ancienne.")
        self.assertNotContains(page, "le four part")
        self.assertNotContains(page, "Le four part avec nous.")
        constats.donner_suite(constat, self.titulaire, constat.avis.get(personne=autre).pk, "Noté, merci.")
        constats.repondre(constat, autre, True)
        self.assertEqual(constats.etat_chez_le_vendeur(self.maison), f"Dit exact par 1 sur 2, attend {self.vendeur}")
        # Retirée de la maison ensuite, sa réponse reste lisible par l'agent.
        Proprietaire.objects.filter(personne=autre).delete()
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(self.ecran), "N’est plus inscrit sur la maison")
        constats.repondre(constat, self.vendeur, True)  # elle ne compte plus : l'état ne l'attend pas
        self.assertEqual(constats.etat_chez_le_vendeur(self.maison), "Dit exact par le vendeur")

    def test_on_ne_remet_pas_un_constat_sans_proprietaire_inscrit(self):
        constat = self._scelle()
        Proprietaire.objects.filter(maison=self.maison).delete()
        self.assertContains(self.client.post(self.ecran, {"action": "remettre"}), "inscrivez d’abord le vendeur")
        self.assertIsNone(Constat.objects.get(pk=constat.pk).remis_le)

    def test_le_texte_du_vendeur_est_echappe_et_ses_remarques_plafonnees(self):
        constat = self._scelle()
        constats.remettre(constat, self.titulaire)
        constats.repondre(constat, self.vendeur, False, "<script>alert(1)</script> le four\x00")
        self.assertNotIn("\x00", AvisConstat.objects.get().remarque)
        self.assertNotContains(self.client.get(self.ecran), "<script>alert(1)")
        for rang in range(constats.REMARQUES_MAXIMUM - 1):
            constats.repondre(constat, self.vendeur, False, f"Remarque numéro {rang}")
        with self.assertRaises(ValidationError):
            constats.repondre(constat, self.vendeur, False, "Encore une remarque")

    def test_un_espace_ferme_ne_lit_plus_le_constat(self):
        constat = self._scelle()
        constats.remettre(constat, self.titulaire)
        self._vendeur_entre()
        espace.fermer(self.vendeur, self.titulaire)
        self.assertEqual(self.client.get(self.chez_lui).status_code, 403)
        self.assertEqual(self.client.post(self.chez_lui, {"action": "exact"}).status_code, 403)
        self.assertFalse(AvisConstat.objects.exists())

    def test_la_qualite_de_la_personne_qui_a_relu_la_liste_fait_partie_du_scelle(self):
        constat = self._scelle()
        self.assertEqual(constat.relue_qualite, "conjoint")
        self.assertTrue(constats.intact(constat))
        Constat.objects.filter(pk=constat.pk).update(relue_qualite="proprietaire")
        self.assertFalse(constats.intact(Constat.objects.get(pk=constat.pk)))

    def test_une_qualite_sans_nom_ne_se_garde_pas(self):
        constat = self._complet()
        self.client.post(self.ecran, {"action": "noter", "relue_avec": "", "relue_qualite": "conjoint"})
        self.assertEqual(Constat.objects.get(pk=constat.pk).relue_qualite, "")
        self.client.post(self.ecran, {"action": "noter", "relue_avec": "M. Durand", "relue_qualite": "roi"})
        self.assertEqual(Constat.objects.get(pk=constat.pk).relue_qualite, "")

    def test_l_agent_voit_ce_que_le_vendeur_verra_sans_rien_y_changer(self):
        constat = self._scelle()
        apercu = reverse("espace_apercu_constat", args=[self.vendeur.pk, self.maison.pk])
        self.assertContains(self.client.get(apercu), "Fissure fine au garage.")  # avant de remettre, il vérifie
        self.assertContains(self.client.get(self.ecran), "Voir ce qu’il verra")
        constats.remettre(constat, self.titulaire)
        page = self.client.get(apercu)
        self.assertContains(page, "Aperçu : le constat tel que")
        self.assertContains(page, "disabled>Tout est exact")
        self.client.post(apercu, {"action": "exact"})
        self.assertFalse(AvisConstat.objects.exists())
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(apercu).status_code, 404)

    def test_le_rappel_avant_l_annonce_ne_bloque_rien(self):
        self.assertIn("n’est pas fait", constats.a_rappeler_avant_l_annonce(self.maison))
        constat = self._complet()
        self.assertIn("n’est pas scellé", constats.a_rappeler_avant_l_annonce(self.maison))
        constats.sceller(constat, self.titulaire)
        self.assertEqual(constats.a_rappeler_avant_l_annonce(self.maison), "")
        self.assertEqual(constats.a_rappeler_pour_la_vente(self.maison), ["le constat n’est pas remis au vendeur"])

    def test_une_video_fabriquee_pour_tromper_est_refusee(self):
        tete = boite(b"ftyp", b"mp42" + b"\x00\x00\x00\x00" + b"mp42")
        debut = len(tete) + 8
        donnees = boite(b"mdat", b"I" * 40 + b"S" * 30)
        trop_de_blocs = boite(b"mdat", b"") * 40 + boite(b"moov", _piste(b"soun", [debut]))
        sans_table = boite(b"trak", boite(b"mdia", boite(b"hdlr", b"\x00" * 8 + b"soun" + b"\x00" * 12)))
        deux_genres = boite(b"trak", boite(b"mdia", boite(b"hdlr", b"\x00" * 8 + b"soun" + b"\x00" * 12)
                                           + boite(b"hdlr", b"\x00" * 8 + b"vide" + b"\x00" * 12)
                                           + boite(b"minf", boite(b"stbl", boite(b"stco", b"\x00" * 4
                                                                                 + struct.pack(">II", 1, debut + 40))))))
        enorme = boite(b"stco", b"\x00" * 4 + struct.pack(">I", constats.MORCEAUX_MAXIMUM + 1)
                       + b"\x00" * 4 * (constats.MORCEAUX_MAXIMUM + 1))
        deux_tables = boite(b"trak", boite(b"mdia", boite(b"hdlr", b"\x00" * 8 + b"soun" + b"\x00" * 12) + boite(
            b"minf", boite(b"stbl", boite(b"stco", b"\x00" * 4 + struct.pack(">II", 1, debut + 40)) * 2))))
        cas = {"trop de blocs": trop_de_blocs, "deux tables": boite(b"moov", _piste(b"vide", [debut]) + deux_tables),
               "trop de pistes": boite(b"moov", _piste(b"soun", [debut + 40]) * (constats.PISTES_MAXIMUM + 1)),
               "sans table": boite(b"moov", _piste(b"vide", [debut]) + sans_table),
               "même départ": boite(b"moov", _piste(b"vide", [debut]) + _piste(b"soun", [debut])),
               "table énorme": boite(b"moov", boite(b"trak", boite(b"mdia", boite(b"hdlr", b"\x00" * 8 + b"soun" + b"\x00" * 12)
                                                                 + boite(b"minf", boite(b"stbl", enorme)))))}
        constat = self._commencer()
        for nom, film in cas.items():
            with self.assertRaises(ValidationError, msg=nom):
                constats.ajouter(constat, self.titulaire, "sejour", [SimpleUploadedFile("x.mp4", tete + donnees + film)])
        # Deux genres annoncés : le premier compte, le son part.
        constats.ajouter(constat, self.titulaire, "sejour", [SimpleUploadedFile("y.mp4", tete + donnees + boite(
            b"moov", _piste(b"vide", [debut]) + deux_genres))])
        with default_storage.open(constat.vues.get().fichier) as garde:
            self.assertNotIn(b"S" * 30, garde.read())

    def test_la_preuve_n_ecrit_que_les_relances_cochees_pour_ce_constat(self):
        constat = self._scelle()
        constats.remettre(constat, self.titulaire)
        constats.repondre(constat, self.vendeur, False, "L’abri de jardin reste.")  # la relance se ferme d'office
        self.assertFalse(Tache.objects.filter(titre__startswith=constats.TITRE_RELANCE).exists())
        self.assertEqual(constats.relances_faites(self.maison, constat), [])
        suivant = constats.commencer(self.maison, self.titulaire)
        Constat.objects.filter(pk=suivant.pk).update(moment="suivi")
        suivant.refresh_from_db()
        constats.ajouter(suivant, self.titulaire, "facade", [self._photo(40)])
        suivant = constats.remettre(constats.sceller(suivant, self.titulaire), self.titulaire)
        preuve = reverse("constat_preuve", args=[self.maison.pk, suivant.pk])
        self.client.force_login(self.titulaire)
        self.assertNotContains(self.client.get(preuve), "notée par l’agent le")
        relance = Tache.objects.get(titre__startswith=constats.TITRE_RELANCE, faite_le__isnull=True)  # elle revient
        # Enregistrer le mandat ne déplace pas le rappel ; cochée par erreur puis décochée, la relance garde sa date.
        prevue = relance.pour_le
        for mandat in self.maison.mandats.all():
            mandat.save()
        self.client.post(reverse("tache_faite", args=[relance.pk]))
        self.client.post(reverse("tache_rouverte", args=[relance.pk]))
        relance = Tache.objects.get(titre__startswith=constats.TITRE_RELANCE, faite_le__isnull=True)
        self.assertEqual(relance.pour_le, prevue)
        self.assertNotContains(self.client.get(preuve), "notée par l’agent le")
        self.client.post(reverse("tache_faite", args=[relance.pk]))
        self.assertContains(self.client.get(preuve), f"Relance de {self.vendeur} notée par l’agent le")
        self.assertEqual(constats.relances_faites(self.maison, constat), [])  # pas sur la preuve du premier
        # Le mandat finit : la relance revenue se ferme d'office, sans passer pour un rappel de plus.
        for mandat in self.maison.mandats.all():
            mandat.etat = Mandat.Etat.TERMINE
            mandat.save()
        self.assertFalse(Tache.objects.filter(titre__startswith=constats.TITRE_RELANCE, faite_le__isnull=True).exists())
        self.assertEqual(len(constats.relances_faites(self.maison, suivant)), 1)
        close = Tache.objects.filter(titre__startswith=constats.TITRE_RELANCE_CLOSE).latest("pk")
        self.client.post(reverse("tache_rouverte", args=[close.pk]))  # une relance sans objet ne se rouvre pas
        self.assertIsNotNone(Tache.objects.get(pk=close.pk).faite_le)
        for mandat in self.maison.mandats.all():  # le mandat reprend : la relance revient d'elle-même
            mandat.etat = Mandat.Etat.SIGNE
            mandat.save()
        self.assertTrue(Tache.objects.filter(titre__startswith=constats.TITRE_RELANCE, faite_le__isnull=True).exists())
