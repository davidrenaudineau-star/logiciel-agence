"""Le constat de la maison à la prise de mandat : des vues datées, zone par zone, puis un scellé."""
import io
import struct
from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from agence import constats
from agence.models import Constat, Journal, VueConstat


def boite(genre, contenu=b""):
    return struct.pack(">I4s", 8 + len(contenu), genre) + contenu


def video(marque=b"mp42", lieu=True, film=True, rang=0):
    """Une vidéo de téléphone en miniature : son en-tête, son film (avec le lieu de prise de vue), ses images."""
    ou = b"+43.5263+005.4454/"
    media = boite(b"mdia", boite(b"mdhd", b"\x00" * 8) + (boite(b"udta", ou) if lieu else b""))
    piste = boite(b"trak", boite(b"tkhd", b"\x00" * 8) + media + (boite(b"meta", ou) if lieu else b""))
    corps = boite(b"mvhd", b"\x00" * 8) + piste + (boite(b"udta", ou) if lieu else b"")
    brut = boite(b"ftyp", marque + b"\x00\x00\x00\x00" + marque) + (boite(b"moov", corps) if film else b"") \
        + boite(b"mdat", bytes([rang]) * 64) + (boite(b"uuid", ou) + boite(b"udta", ou) if lieu else b"")
    return SimpleUploadedFile("tour.mov", brut, content_type="video/quicktime")

from . import test_ecrans


class _Socle(test_ecrans.PiecesEtDiagnostics):
    pass


for _nom in dir(test_ecrans.PiecesEtDiagnostics):  # les essais hérités sont déjà lancés ailleurs
    if _nom.startswith("test_"):
        setattr(_Socle, _nom, None)


class ConstatDeLaMaison(_Socle):
    def setUp(self):
        super().setUp()
        self.ecran = reverse("constat", args=[self.maison.pk])

    def _photo(self, rang, cote=(1600, 1200), teinte=None, date=None, lieu=False):
        """Une vraie photo, nette (un damier) et claire, différente à chaque rang."""
        from PIL import Image, ImageDraw
        image = Image.new("RGB", cote, teinte or (200, 190, 170))
        if teinte is None:
            trait = ImageDraw.Draw(image)
            pas = 40 + rang
            for x in range(0, cote[0], pas * 2):
                for y in range(0, cote[1], pas * 2):
                    trait.rectangle([x, y, x + pas, y + pas], fill=(40, 40 + rang, 60))
        exif = Image.Exif()
        if date:
            exif[306] = date
        if lieu:
            exif[0x8825] = {1: "N", 2: (43.0, 31.0, 0.0), 3: "E", 4: (5.0, 27.0, 0.0)}
        tampon = io.BytesIO()
        image.save(tampon, "JPEG", exif=exif)
        return SimpleUploadedFile(f"photo-{rang}.jpg", tampon.getvalue(), content_type="image/jpeg")

    def _commencer(self):
        self.client.post(self.ecran, {"action": "commencer"})
        return Constat.objects.get(maison=self.maison)

    def _complet(self):
        constat = self._commencer()
        rang = 0
        for cle in constats.NOMS:
            if cle in constats.FACULTATIVES:
                constats.marquer(constat, cle)
            else:
                rang += 1
                constats.ajouter(constat, self.titulaire, cle, [self._photo(rang)])
        constat.refresh_from_db()
        return constat

    def test_l_ecran_explique_puis_guide_zone_par_zone(self):
        page = self.client.get(self.ecran)
        self.assertContains(page, "Commencer le constat")
        self._signer()
        self.assertContains(self.client.get(reverse("fiche_maison", args=[self.maison.pk])), "Constat de la maison")
        self._commencer()
        self.client.post(self.ecran, {"action": "commencer"})  # deux fois : un seul constat
        self.assertEqual(Constat.objects.count(), 1)
        page = self.client.get(self.ecran)
        for nom in constats.NOMS.values():
            self.assertContains(page, nom)
        self.assertContains(page, "Sceller le constat")
        self.assertContains(page, "Avant de sceller, il reste")
        self.assertContains(page, 'href="#zone-sejour"')
        self.assertTrue(Journal.objects.filter(action="constat de la maison commencé").exists())

    def test_une_photo_est_datee_rangee_et_jamais_prise_deux_fois(self):
        constat = self._commencer()
        photo = self._photo(1, date="2026:12:21 10:42:00", lieu=True)
        brut = photo.read()
        photo.seek(0)
        reponse = self.client.post(self.ecran, {"action": "ajouter", "zone": "sejour", "fichier": [photo, self._photo(2)]})
        self.assertRedirects(reponse, self.ecran + "#zone-sejour", fetch_redirect_response=False)
        vues = list(constat.vues.order_by("pk"))
        self.assertEqual([v.zone for v in vues], ["sejour", "sejour"])
        self.assertEqual(vues[0].prise_le.replace(tzinfo=None) if vues[0].prise_le.tzinfo is None else
                         vues[0].prise_le.astimezone().replace(tzinfo=None), datetime(2026, 12, 21, 10, 42))
        self.assertIsNone(vues[1].prise_le)
        self.assertEqual(vues[0].alertes, "")
        # La même photo, renvoyée : ignorée, et l'écran le dit.
        page = self.client.post(self.ecran, {"action": "ajouter", "zone": "cuisine",
                                             "fichier": SimpleUploadedFile("encore.jpg", brut, content_type="image/jpeg")})
        self.assertContains(page, "déjà dans le constat")
        self.assertEqual(constat.vues.count(), 2)
        # La vue se relit, sans le lieu de prise de vue.
        from PIL import Image
        servie = self.client.get(reverse("constat_vue", args=[self.maison.pk, vues[0].pk]))
        self.assertEqual(servie["Content-Type"], "image/jpeg")
        image = Image.open(io.BytesIO(b"".join(servie.streaming_content)))
        self.assertFalse(image.getexif().get_ifd(0x8825))
        page = self.client.get(self.ecran)
        self.assertContains(page, "Date de l’appareil : <span class=\"insecable\">21 déc. 2026</span>, <span class=\"insecable\">10 h 42</span>")
        self.assertContains(page, "Déposée le")

    def test_une_photo_sombre_ou_trop_petite_est_signalee_sur_place(self):
        constat = self._commencer()
        self.client.post(self.ecran, {"action": "ajouter", "zone": "cuisine",
                                      "fichier": [self._photo(1, teinte=(8, 8, 8)), self._photo(2, cote=(640, 480))]})
        alertes = sorted(constat.vues.values_list("alertes", flat=True))
        self.assertTrue(any("sombre" in a for a in alertes))
        self.assertTrue(any("petite" in a for a in alertes))
        page = self.client.get(self.ecran)
        self.assertContains(page, "À refaire ?")
        self.assertContains(page, "2 photos à refaire ?")
        self.assertContains(page, 'href="#zone-cuisine"')

    def test_un_fichier_qui_n_est_ni_photo_ni_video_est_refuse_en_bloc(self):
        constat = self._commencer()
        page = self.client.post(self.ecran, {"action": "ajouter", "zone": "entree", "fichier": [
            self._photo(1), SimpleUploadedFile("note.jpg", b"pas une image", content_type="image/jpeg")]})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'role="alert"')
        self.assertEqual(constat.vues.count(), 0)
        page = self.client.post(self.ecran, {"action": "ajouter", "zone": "grenier", "fichier": [self._photo(1)]})
        self.assertContains(page, "Choisissez la zone")

    def test_une_video_se_range_sans_son_lieu_de_prise_de_vue(self):
        constat = self._commencer()
        self.client.post(self.ecran, {"action": "ajouter", "zone": "jardin", "fichier": video()})
        vue = constat.vues.get()
        self.assertEqual((vue.genre, vue.fichier[-4:]), ("video", ".mp4"))
        servie = self.client.get(reverse("constat_vue", args=[self.maison.pk, vue.pk]))
        self.assertEqual(servie["Content-Type"], "video/mp4")
        gardee = b"".join(servie.streaming_content)
        for trace in (b"udta", b"meta", b"uuid", b"43.5263"):  # où qu'il soit écrit, le lieu est effacé
            self.assertNotIn(trace, gardee)
        self.assertEqual(gardee.count(b"free"), 5)
        self.assertIn(b"mdat" + bytes([0]) * 64, gardee)  # les images, elles, sont intactes
        self.assertEqual(len(gardee), video().size)  # rien ne s'est décalé dans le fichier
        # Un film d'iPhone garde son type.
        self.client.post(self.ecran, {"action": "ajouter", "zone": "jardin", "fichier": video(b"qt  ", rang=1)})
        mov = constat.vues.order_by("pk").last()
        self.assertEqual(self.client.get(reverse("constat_vue", args=[self.maison.pk, mov.pk]))["Content-Type"],
                         "video/quicktime")
        # Une vidéo ne part pas dans l'annonce.
        page = self.client.post(self.ecran, {"action": "annonce", "vue": vue.pk})
        self.assertContains(page, "n’est plus dans le constat")

    def test_ce_qui_n_est_pas_une_video_de_telephone_est_refuse(self):
        constat = self._commencer()
        for fichier, mot in ((video(b"heic"), "HEIC"), (video(b"zzzz"), "n’est pas lue"), (video(film=False), "abîmée"),
                             (SimpleUploadedFile("x.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\xff" * 40), "abîmée")):
            page = self.client.post(self.ecran, {"action": "ajouter", "zone": "jardin", "fichier": fichier})
            self.assertContains(page, mot)
            self.assertContains(page, 'href="#zone-jardin"')
        self.assertEqual(constat.vues.count(), 0)

    def test_la_maison_n_a_pas_de_piscine(self):
        constat = self._commencer()
        self.client.post(self.ecran, {"action": "absente", "zone": "piscine"})
        constat.refresh_from_db()
        self.assertIn("piscine", constats.absentes(constat))
        self.assertNotIn("zone-piscine", [ancre for _, ancre in constats.manques(constat)])
        # Une zone que toute maison possède ne se déclare pas absente.
        page = self.client.post(self.ecran, {"action": "absente", "zone": "sejour"})
        self.assertContains(page, "prenez-la en photo")
        # Une photo déposée dans la zone la fait revenir.
        self.client.post(self.ecran, {"action": "ajouter", "zone": "piscine", "fichier": self._photo(3)})
        constat.refresh_from_db()
        self.assertNotIn("piscine", constats.absentes(constat))
        page = self.client.post(self.ecran, {"action": "absente", "zone": "piscine"})
        self.assertContains(page, "retirez-les d’abord")

    def test_ce_qui_reste_et_ce_qui_part(self):
        constat = self._complet()
        page = self.client.get(self.ecran)
        self.assertContains(page, "Poêle ou insert")  # proposé : un toucher suffit
        self.client.post(self.ecran, {"action": "objet", "nom": "Poêle ou insert", "sort": "reste"})
        self.client.post(self.ecran, {"action": "objet", "nom": "  Les   rideaux du séjour ", "sort": "a_voir"})
        self.assertEqual(list(constat.objets.values_list("nom", "sort")),
                         [("Poêle ou insert", "reste"), ("Les rideaux du séjour", "a_voir")])
        self.assertNotIn("Poêle ou insert", constats.propositions(constat))
        # La même ligne redite change de sort, sans doublon.
        self.client.post(self.ecran, {"action": "objet", "nom": "poêle ou insert", "sort": "part"})
        self.assertEqual(constat.objets.get(nom="Poêle ou insert").sort, "part")
        page = self.client.post(self.ecran, {"action": "objet", "nom": " ", "sort": "part"})
        self.assertContains(page, "Écrivez ce dont il s’agit")
        rideaux = constat.objets.get(nom="Les rideaux du séjour")
        self.client.post(self.ecran, {"action": "objet_retirer", "objet": rideaux.pk})
        self.assertEqual(constat.objets.count(), 1)
        # « Plus tard » n'empêche pas de sceller : au mandat, le vendeur ne sait pas toujours.
        self.client.post(self.ecran, {"action": "objet", "nom": "Luminaires", "sort": "a_voir"})
        self.client.post(self.ecran, {"action": "sceller"})
        constat.refresh_from_db()
        self.assertIsNotNone(constat.scelle_le)
        self.assertContains(self.client.get(self.ecran), "À décider plus tard")

    def test_une_zone_qu_on_n_a_pas_pu_voir_se_dit_avec_son_motif(self):
        constat = self._commencer()
        for motif in (" ", "x", "\u200b\u200b\u200b\u200b\u200b\u200b"):
            page = self.client.post(self.ecran, {"action": "pas_vue", "zone": "technique", "motif": motif})
            self.assertContains(page, "Dites en quelques mots")
        page = self.client.post(self.ecran, {"action": "pas_vue", "zone": "defauts", "motif": "Pas regardé"})
        self.assertContains(page, "Choisissez la zone")
        self.client.post(self.ecran, {"action": "pas_vue", "zone": "technique", "motif": "Local fermé à clé"})
        constat.refresh_from_db()
        self.assertEqual(constat.pas_vues, {"technique": "Local fermé à clé"})
        self.assertNotIn("zone-technique", [ancre for _, ancre in constats.manques(constat)])
        self.assertContains(self.client.get(self.ecran), "Pas vue ce jour : Local fermé à clé")
        # Une partie seulement : la zone a des vues, et dit quand même ce qui n'a pas été vu.
        self.client.post(self.ecran, {"action": "ajouter", "zone": "annexes", "fichier": self._photo(7)})
        self.client.post(self.ecran, {"action": "pas_vue", "zone": "annexes", "motif": "Combles, pas de trappe"})
        self.assertContains(self.client.get(self.ecran), "Pas vu ce jour dans cette zone : Combles, pas de trappe")
        self.client.post(self.ecran, {"action": "presente", "zone": "annexes"})
        constat.refresh_from_db()
        self.assertEqual(constat.pas_vues, {"technique": "Local fermé à clé"})

    def test_un_constat_ne_se_scelle_pas_sans_une_seule_vue(self):
        constat = self._commencer()
        for cle in constats.NOMS:
            if cle in constats.FACULTATIVES:
                constats.marquer(constat, cle)
            else:
                constats.passer(constat, cle, "Maison fermée ce jour")
        constat.refresh_from_db()
        self.assertEqual([texte for texte, _ in constats.manques(constat)], ["Au moins une vue de la maison"])
        self.assertIn("1 point à régler", constats.resume(self.maison))
        with self.assertRaises(ValidationError):
            constats.sceller(constat, self.titulaire)

    def test_un_constat_scelle_ne_se_supprime_pas(self):
        from django.db.models import ProtectedError
        constat = self._complet()
        constat = constats.sceller(constat, self.titulaire)
        with self.assertRaises(ProtectedError):
            constat.delete()
        with self.assertRaises(ProtectedError):
            Constat.objects.filter(pk=constat.pk).delete()
        self.assertTrue(constats.intact(Constat.objects.get(pk=constat.pk)))

    def test_la_liste_relue_avec_le_vendeur_est_ecrite_au_scelle(self):
        constat = self._complet()
        self.assertContains(self.client.get(self.ecran), "liste non relue avec le vendeur")
        self.client.post(self.ecran, {"action": "noter", "relue_avec": "M. et Mme Durand", "cles": "2 clés"})
        self.assertNotContains(self.client.get(self.ecran), "liste non relue avec le vendeur")
        # Ce qui est encore à l'écran au moment de sceller part avec le scellé : rien de tapé n'est perdu.
        self.client.post(self.ecran, {"action": "sceller", "relue_avec": "M. et Mme Durand", "cles": "3 clés",
                                      "remarques": "Toiture refaite en 2019, dit le vendeur.", "compteurs": ""})
        page = self.client.get(self.ecran)
        self.assertContains(page, "Liste relue à voix haute avec M. et Mme Durand")
        self.assertContains(page, "3 clés")
        self.assertContains(page, "Toiture refaite en 2019")
        self.assertContains(page, "Aucun compteur relevé")
        self.assertTrue(constats.intact(Constat.objects.get(pk=constat.pk)))
        Constat.objects.filter(pk=constat.pk).update(relue_avec="")
        self.assertFalse(constats.intact(Constat.objects.get(pk=constat.pk)))

    def test_un_defaut_photographie_dit_ou_il_se_trouve(self):
        constat = self._complet()
        self.client.post(self.ecran, {"action": "ajouter", "zone": "defauts", "fichier": self._photo(30)})
        vue = constat.vues.get(zone="defauts")
        page = self.client.post(self.ecran, {"action": "sceller"})
        self.assertContains(page, "où se trouve le défaut")
        page = self.client.post(self.ecran, {"action": "legende", "zone": "defauts", "vue": vue.pk, "legende": ""})
        self.assertContains(page, "Dites où se trouve ce défaut")
        self.client.post(self.ecran, {"action": "legende", "zone": "defauts", "vue": vue.pk, "legende": "Pignon nord, sous la gouttière"})
        self.client.post(self.ecran, {"action": "sceller"})
        constat.refresh_from_db()
        self.assertIsNotNone(constat.scelle_le)
        self.assertContains(self.client.get(self.ecran), "Pignon nord, sous la gouttière")

    def test_un_lieu_se_note_sans_recharger_l_ecran(self):
        constat = self._commencer()
        self.client.post(self.ecran, {"action": "ajouter", "zone": "defauts", "fichier": self._photo(30)})
        vue = constat.vues.get()
        geste = {"action": "legende", "zone": "defauts", "vue": vue.pk}
        reponse = self.client.post(self.ecran, {**geste, "legende": "Chambre 2"}, headers={"X-Requested-With": "fetch"})
        self.assertEqual((reponse.status_code, reponse.json()), (200, {"fait": True}))
        self.assertEqual(constat.vues.get().legende, "Chambre 2")
        reponse = self.client.post(self.ecran, {**geste, "legende": ""}, headers={"X-Requested-With": "fetch"})
        self.assertEqual(reponse.status_code, 400)
        # Une photo d'une zone technique ne part pas dans l'annonce, même par un envoi fabriqué.
        page = self.client.post(self.ecran, {"action": "annonce", "vue": vue.pk})
        self.assertContains(page, "ne va pas dans une annonce")

    def test_on_ne_scelle_pas_un_constat_incomplet(self):
        constat = self._commencer()
        page = self.client.get(self.ecran)
        self.assertContains(page, "disabled")
        page = self.client.post(self.ecran, {"action": "sceller"})
        self.assertContains(page, "Il manque encore")
        constat.refresh_from_db()
        self.assertIsNone(constat.scelle_le)

    def test_un_constat_scelle_ne_change_plus(self):
        constat = self._complet()
        self.client.post(self.ecran, {"action": "noter", "compteurs": "Eau 1 204 m³", "remarques": "Fissure fine au pignon nord."})
        self.client.post(self.ecran, {"action": "objet", "nom": "La cuisinière", "sort": "reste"})
        self.client.post(self.ecran, {"action": "sceller"})
        constat.refresh_from_db()
        self.assertIsNotNone(constat.scelle_le)
        self.assertEqual(constat.scelle_par, self.titulaire)
        self.assertTrue(constats.intact(constat))
        self.assertTrue(Journal.objects.filter(action="constat de la maison scellé", detail=constat.empreinte[:16]).exists())
        page = self.client.get(self.ecran)
        self.assertContains(page, "correspond à l’empreinte prise au scellé")
        self.assertContains(page, "Fissure fine au pignon nord.")
        self.assertNotContains(page, "Sceller le constat")
        self.assertNotContains(page, "Retirer cette vue")
        vue = constat.vues.first()
        for geste in ({"action": "ajouter", "zone": "sejour", "fichier": self._photo(40)},
                      {"action": "retirer", "vue": vue.pk}, {"action": "noter", "remarques": "autre"},
                      {"action": "objet", "nom": "Le four", "sort": "part"},
                      {"action": "absente", "zone": "piscine"}, {"action": "sceller"}):
            page = self.client.post(self.ecran, geste)
            self.assertContains(page, "Ce constat est scellé", msg_prefix=geste["action"])
        with self.assertRaises(ValidationError):
            constats.changer_un_objet(constat, constat.objets.get().pk, sort="part")
        self.assertTrue(constats.intact(Constat.objects.get(pk=constat.pk)))
        # Une main dans la base se voit.
        constat.objets.update(sort="part")
        self.assertFalse(constats.intact(constat))
        self.assertContains(self.client.get(self.ecran), "ne correspond plus à son scellé")

    def test_le_scelle_voit_une_date_ou_un_fichier_change(self):
        from django.core.files.storage import default_storage
        constat = self._complet()
        self.client.post(self.ecran, {"action": "sceller"})
        constat.refresh_from_db()
        self.assertTrue(constats.intact(constat))
        vue = constat.vues.first()
        for champ, valeur in (("deposee_le", vue.deposee_le - timedelta(days=30)), ("prise_le", vue.deposee_le),
                              ("zone", "cuisine"), ("legende", "ailleurs")):
            ancienne = getattr(vue, champ)
            VueConstat.objects.filter(pk=vue.pk).update(**{champ: valeur})
            self.assertFalse(constats.intact(Constat.objects.get(pk=constat.pk)), champ)
            VueConstat.objects.filter(pk=vue.pk).update(**{champ: ancienne})
        self.assertTrue(constats.intact(Constat.objects.get(pk=constat.pk)))
        Constat.objects.filter(pk=constat.pk).update(scelle_le=constat.scelle_le - timedelta(days=1))
        self.assertFalse(constats.intact(Constat.objects.get(pk=constat.pk)))
        Constat.objects.filter(pk=constat.pk).update(scelle_le=constat.scelle_le)
        # Le fichier gardé, remplacé sur le disque.
        with default_storage.open(vue.fichier, "wb") as fichier:
            fichier.write(self._photo(99).read())
        self.assertFalse(constats.intact(Constat.objects.get(pk=constat.pk)))
        default_storage.delete(vue.fichier)
        self.assertFalse(constats.intact(Constat.objects.get(pk=constat.pk)))
        page = self.client.post(self.ecran, {"action": "annonce", "vue": vue.pk})
        self.assertContains(page, "introuvable")

    def test_une_copie_perimee_ne_contourne_pas_le_scelle(self):
        constat = self._complet()
        perimee = Constat.objects.get(pk=constat.pk)  # chargée avant le scellé, comme une requête concurrente
        scelle = constats.sceller(constat, self.titulaire)
        vue = scelle.vues.first()
        for geste in (lambda: constats.noter(perimee, "", "autre"), lambda: constats.ajouter_un_objet(perimee, "Four", "part"),
                      lambda: constats.retirer(perimee, self.titulaire, vue.pk), lambda: constats.marquer(perimee, "piscine"),
                      lambda: constats.passer(perimee, "technique", "fermé"), lambda: constats.legender(perimee, vue.pk, "x"),
                      lambda: constats.ajouter(perimee, self.titulaire, "sejour", [self._photo(77)]),
                      lambda: constats.sceller(perimee, self.nego)):
            with self.assertRaises(ValidationError):
                geste()
        frais = Constat.objects.get(pk=constat.pk)
        self.assertEqual((frais.scelle_par, frais.scelle_le), (self.titulaire, scelle.scelle_le))
        self.assertTrue(constats.intact(frais))

    def test_la_maison_a_change_le_constat_suivant_ne_reprend_que_ce_qui_a_change(self):
        constat = self._complet()
        constats.ajouter_un_objet(constat, "Four", "reste")
        constats.marquer(constat, "annexes", absente=False)
        constats.passer(constat, "annexes", "Cave fermée à clé")
        page = self.client.post(self.ecran, {"action": "nouveau"})
        self.assertContains(page, "n’est pas scellé")
        self.client.post(self.ecran, {"action": "sceller"})
        vue = constat.vues.first()
        self.client.post(self.ecran, {"action": "nouveau"})
        self.client.post(self.ecran, {"action": "nouveau"})  # deux appuis : un seul constat de plus
        self.assertIn("Dire à quel moment ce constat est fait", [t for t, _ in constats.manques(constats.courant(self.maison))])
        self.client.post(self.ecran, {"action": "moment", "moment": "suivi"})
        self.assertEqual(Constat.objects.filter(maison=self.maison).count(), 2)
        suivant = constats.courant(self.maison)
        self.assertEqual(suivant.suite_de_id, constat.pk)
        self.assertEqual(list(suivant.objets.values_list("nom", "sort")), [("Four", "reste")])
        self.assertEqual(suivant.pas_vues, {})  # rien n'est dit « ce jour » que personne n'a dit ce jour-là
        page = self.client.get(self.ecran)
        self.assertContains(page, "Pas reprise ce jour")
        self.assertContains(page, "Pas vu au constat du")  # jamais vue : elle ne devient pas « vue »
        self.assertContains(page, ": Cave fermée à clé.")
        # Une photo du garage ne dit rien de la cave : la réserve reste écrite, jusqu'à « Vu aujourd'hui ».
        page = self.client.post(self.ecran, {"action": "vu_depuis", "zone": "annexes"})
        self.assertContains(page, "Prenez d’abord en photo")
        self.client.post(self.ecran, {"action": "ajouter", "zone": "annexes", "fichier": self._photo(60)})
        page = self.client.get(self.ecran)
        self.assertContains(page, ": Cave fermée à clé.")
        self.assertContains(page, "Vu aujourd’hui")
        zone = next(z for z in constats.zones(Constat.objects.get(pk=suivant.pk)) if z["cle"] == "annexes")
        self.assertEqual((zone["deja_pas_vue"], zone["deja_au"].pk), ("Cave fermée à clé", constat.pk))
        self.client.post(self.ecran, {"action": "vu_depuis", "zone": "annexes"})
        self.assertNotContains(self.client.get(self.ecran), "Cave fermée à clé")
        constats.retirer(Constat.objects.get(pk=suivant.pk), self.titulaire, suivant.vues.get(zone="annexes").pk)
        Constat.objects.filter(pk=suivant.pk).update(pas_vues={})
        page = self.client.get(self.ecran)
        self.assertNotContains(page, "Pas vue ce jour")
        self.assertContains(page, "Dire ce qui a changé")
        self.assertIn("1 point à régler", constats.resume(self.maison))
        # Un vieil écran « Commencer » resté ouvert n'ouvre pas un troisième constat.
        constats.noter(suivant, "", "Le poêle a été déposé.")
        self.assertEqual(constats.manques(Constat.objects.get(pk=suivant.pk)), [])  # une remarque suffit
        constats.noter(suivant, "", "")
        # L'ancien reste entier, consultable, ses fichiers aussi.
        ancien = reverse("constat_ancien", args=[self.maison.pk, constat.pk])
        self.assertContains(page, ancien)
        page = self.client.get(ancien)
        self.assertContains(page, "correspond à l’empreinte prise au scellé")
        self.assertNotContains(page, "La maison a changé depuis")
        self.assertEqual(self.client.get(reverse("constat_vue", args=[self.maison.pk, vue.pk])).status_code, 200)
        self.client.post(ancien, {"action": "retirer", "vue": vue.pk})
        self.assertTrue(constats.intact(Constat.objects.get(pk=constat.pk)))
        # Une seule vue de ce qui a changé suffit à sceller le suivant.
        self.client.post(self.ecran, {"action": "ajouter", "zone": "sejour", "fichier": self._photo(50)})
        self.client.post(self.ecran, {"action": "sceller"})
        suivant.refresh_from_db()
        self.assertIsNotNone(suivant.scelle_le)
        self.assertTrue(constats.intact(suivant))
        page = self.client.post(self.ecran, {"action": "commencer"})
        self.assertContains(page, "déjà un constat scellé")
        self.assertEqual(Constat.objects.count(), 2)
        # Le suivant est lié au précédent : réécrire l'un se voit dans l'autre.
        Constat.objects.filter(pk=constat.pk).update(empreinte="0" * 64)
        self.assertFalse(constats.intact(Constat.objects.get(pk=suivant.pk)))
        Constat.objects.filter(pk=constat.pk).update(empreinte=constat.__class__.objects.get(pk=suivant.pk).suite_de.empreinte)
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(ancien).status_code, 404)

    def test_retirer_une_vue_tant_que_le_constat_est_ouvert(self):
        constat = self._commencer()
        self.client.post(self.ecran, {"action": "ajouter", "zone": "facade", "fichier": self._photo(1)})
        vue = constat.vues.get()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.ecran, {"action": "retirer", "vue": vue.pk, "zone": "facade"})
        self.assertEqual(constat.vues.count(), 0)
        self.assertEqual(self.client.get(reverse("constat_vue", args=[self.maison.pk, vue.pk])).status_code, 404)
        self.assertEqual(list(Journal.objects.filter(action__contains="constat").values_list("action", flat=True).order_by("pk"))[-2:],
                         ["vues ajoutées au constat", "vue retirée du constat"])

    def test_une_photo_du_constat_va_dans_l_annonce_une_seule_fois(self):
        constat = self._commencer()
        self.client.post(self.ecran, {"action": "ajouter", "zone": "facade", "fichier": self._photo(1)})
        vue = constat.vues.get()
        self.client.post(self.ecran, {"action": "annonce", "vue": vue.pk, "zone": "facade"})
        self.assertEqual(self.maison.photos.count(), 1)
        page = self.client.post(self.ecran, {"action": "annonce", "vue": vue.pk, "zone": "facade"})
        self.assertContains(page, "déjà dans l’annonce")
        self.assertEqual(self.maison.photos.count(), 1)

    def test_le_constat_d_un_collegue_et_le_client_restent_dehors(self):
        constat = self._commencer()
        self.client.post(self.ecran, {"action": "ajouter", "zone": "facade", "fichier": self._photo(1)})
        vue = reverse("constat_vue", args=[self.maison.pk, constat.vues.get().pk])
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(self.ecran).status_code, 404)
        self.assertEqual(self.client.get(vue).status_code, 404)
        self.assertEqual(self.client.post(self.ecran, {"action": "sceller"}).status_code, 404)
        self.client.force_login(self.client_final)
        self.assertNotEqual(self.client.get(self.ecran).status_code, 200)
        self.assertNotEqual(self.client.get(vue).status_code, 200)
        self.client.logout()
        self.assertNotEqual(self.client.get(vue).status_code, 200)
