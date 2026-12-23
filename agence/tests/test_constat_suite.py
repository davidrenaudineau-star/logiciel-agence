"""La suite du constat : le son retiré des vidéos, la remise au vendeur dans son espace, et sa réponse."""
import struct

from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import ProtectedError
from django.urls import reverse

from agence import constats, espace
from agence.models import AvisConstat, Constat, Journal, Personne, Proprietaire, Tache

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
        self.assertContains(self.client.get(self.ecran), "Remettre au vendeur dans son espace")
        self.assertIn("à remettre au vendeur", constats.resume(self.maison))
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
                        "Tout est exact", constat.empreinte[:16], "sans le son"):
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
        self.assertContains(page, "Vous avez dit ce constat exact le")
        self.assertNotContains(page, "Tout est exact</button>")
        self.assertContains(self.client.post(self.chez_lui, {"action": "exact"}), "déjà dit ce constat exact",
                            status_code=400)
        self.assertEqual(AvisConstat.objects.count(), 1)
        self.assertContains(self.client.get(reverse("espace")), "Vous l’avez dit exact le")
        with self.assertRaises(ProtectedError):
            avis.delete()
        self.assertEqual(Journal.objects.filter(action="constat dit exact par le vendeur").count(), 1)
        self.assertFalse(Tache.objects.filter(titre=constats.TITRE_REMARQUE).exists())
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(self.ecran), "A dit le constat exact le")
        self.assertIn("dit exact par le vendeur", constats.resume(self.maison))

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
        self.assertIn("remarque du vendeur à lire", constats.resume(self.maison))
        page = self.client.get(self.ecran)
        self.assertContains(page, "Le four part avec nous")
        self.assertContains(page, "J’ai lu sa remarque")
        self.client.post(self.ecran, {"action": "lu"})
        self.assertFalse(Tache.objects.filter(titre=constats.TITRE_REMARQUE, faite_le__isnull=True).exists())
        self.assertNotContains(self.client.get(self.ecran), "J’ai lu sa remarque")
        self.assertTrue(constats.intact(Constat.objects.get(pk=constat.pk)))
        # Après en avoir parlé, il peut encore dire le constat exact.
        constats.repondre(constat, self.vendeur, True)
        self.assertTrue(constats.reponse_de(constat, self.vendeur)["exact"])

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
        constats.remettre(constat, self.titulaire)
        apercu = reverse("espace_apercu_constat", args=[self.vendeur.pk, self.maison.pk])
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
