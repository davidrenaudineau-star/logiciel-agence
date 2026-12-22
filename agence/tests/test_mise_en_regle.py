"""Mise en règle : ce que la loi demande et que le logiciel ne faisait pas encore."""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from agence import offres, ventes
from agence.models import Controle, CopiePiece, Journal, Vente

from . import test_offres


class _Socle(test_offres.Offres):
    pass


for _nom in dir(test_offres.Offres):
    if _nom.startswith("test_"):
        setattr(_Socle, _nom, None)


class ControleDesLOffre(_Socle):
    def _saisie(self, **plus):
        return dict({"action": "controle", "piece": "cni", "ne_le": "02051980", "ne_a": "Lyon", "risque": "faible",
                     "gel": "1", "second": "1"}, **plus)

    def test_l_identite_de_l_acheteur_se_verifie_des_l_offre(self):
        offre = self._offre()
        page = self.client.get(reverse("offre", args=[offre.pk]))
        self.assertContains(page, "Vérifier l’identité de l’acheteur")
        adresse = reverse("offre_controle", args=[offre.pk])
        self.assertContains(self.client.get(adresse), "dès que l’acheteur fait une offre")
        # Les mêmes garde-fous que sur la vente : registre des gels, signal coché, second acheteur.
        self.assertContains(self.client.post(adresse, self._saisie(gel="")), "registre des gels")
        self.assertContains(self.client.post(adresse, self._saisie(q_fonds="1")), "ne peut pas être")
        self.assertFalse(Controle.objects.filter(personne=self.acheteur).exists())
        reponse = self.client.post(adresse, self._saisie())
        controle = Controle.objects.get(personne=self.acheteur, maison=self.maison)
        self.assertTrue(controle.valide)
        self.assertRedirects(reponse, reverse("copies_identite", args=[controle.pk]))  # la copie se joint dans la foulée
        page = self.client.get(reverse("offre", args=[offre.pk]))
        self.assertContains(page, "Identité de l’acheteur vérifiée")
        self.assertContains(page, "Il manque la copie de la pièce")

    def test_la_copie_de_la_piece_est_gardee_et_protegee(self):
        offre = self._offre()
        self.client.post(reverse("offre_controle", args=[offre.pk]), self._saisie())
        controle = Controle.objects.get(personne=self.acheteur)
        adresse = reverse("copies_identite", args=[controle.pk])
        self.assertContains(self.client.get(adresse), "Aucune copie rangée")
        self.assertContains(self.client.post(adresse, {}), "Choisissez la photo")
        faux = SimpleUploadedFile("piece.jpg", b"pas une image", content_type="image/jpeg")
        self.assertContains(self.client.post(adresse, {"fichier": faux}), "Seuls un PDF ou une photo")
        photo = SimpleUploadedFile("piece.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, content_type="image/png")
        self.assertRedirects(self.client.post(adresse, {"fichier": photo, "pour": "Marc Jourdan"}), adresse)
        copie = CopiePiece.objects.get(controle=controle)
        self.assertEqual(copie.pour, "Marc Jourdan")
        self.assertNotContains(self.client.get(reverse("offre", args=[offre.pk])), "Il manque la copie")
        # La lecture est servie après contrôle des droits, et notée au journal.
        reponse = self.client.get(reverse("copie_identite", args=[copie.pk]))
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse["Cache-Control"], "private, no-store")
        self.assertTrue(Journal.objects.filter(action="copie de pièce d'identité consultée", auteur=self.titulaire).exists())
        # Un négociateur qui ne suit pas la maison ne voit ni la page ni le fichier ; le client non plus.
        self.maison.responsable = self.titulaire
        self.maison.save()
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(adresse).status_code, 404)
        self.assertEqual(self.client.get(reverse("copie_identite", args=[copie.pk])).status_code, 404)
        self.client.logout()
        self.assertNotEqual(self.client.get(reverse("copie_identite", args=[copie.pk])).status_code, 200)

    def test_le_controle_fait_a_l_offre_n_est_pas_redemande_a_la_vente(self):
        offre = self._chez_le_vendeur()
        self.client.post(reverse("offre_controle", args=[offre.pk]), self._saisie())
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="acceptee", comment="par courriel", tous=True)
        vente = Vente.objects.get(offre=offre)
        for _ in range(4):  # l'accord se dit aux deux
            if ventes.etape(vente) != "offre":
                break
            offre = offres.noter(offre, self.titulaire, offres.etape(offre))
            vente = Vente.objects.get(pk=vente.pk)
        vente = ventes.noter(vente, self.titulaire, "notaires", vendeur="Maître Roux, Aix-en-Provence", meme=True)
        self.assertEqual(ventes.etape(vente), "dossier")  # pas de second contrôle
        # Une fois l'offre acceptée, le contrôle se suit sur la vente.
        self.assertRedirects(self.client.get(reverse("offre_controle", args=[offre.pk])), reverse("vente", args=[vente.pk]))

    def test_un_refus_des_l_offre_est_garde_et_reserve_au_titulaire(self):
        offre = self._offre()
        adresse = reverse("offre_controle", args=[offre.pk])
        self.assertContains(self.client.post(adresse, self._saisie(action="refuser")), "pourquoi vous refusez")
        self.client.post(adresse, self._saisie(action="refuser", decision="Pièce illisible"))
        self.assertTrue(Controle.objects.get(personne=self.acheteur).refuse)
        self.assertContains(self.client.get(reverse("offre", args=[offre.pk])), "Contrôle d’identité refusé")
        # Un négociateur ne passe pas outre un refus.
        self.client.force_login(self.nego)
        self.maison.responsable = self.nego
        self.maison.save()
        self.assertContains(self.client.post(adresse, self._saisie(decision="Pièce revue")), "seul le titulaire")
