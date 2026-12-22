"""Mise en règle : ce que la loi demande et que le logiciel ne faisait pas encore."""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse

from agence import mentions, offres, ventes
from agence.models import Offre, Controle, CopiePiece, Journal, Vente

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
        self.assertContains(self.client.get(adresse), "une copie par personne. Il en manque 2")
        self.assertContains(self.client.post(adresse, {}), "Choisissez la photo")
        faux = SimpleUploadedFile("piece.jpg", b"pas une image", content_type="image/jpeg")
        self.assertContains(self.client.post(adresse, {"fichier": faux}), "Seuls un PDF ou une photo")
        photo = SimpleUploadedFile("piece.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, content_type="image/png")
        self.assertRedirects(self.client.post(adresse, {"fichier": photo, "pour": "Marc Jourdan"}), adresse)
        copie = CopiePiece.objects.filter(controle=controle).first()
        self.assertEqual(copie.pour, "Marc Jourdan")
        # Recto et verso de la même personne ne font pas deux pièces ; et il faut dire à qui est la pièce.
        verso = SimpleUploadedFile("verso.png", b"\x89PNG\r\n\x1a\n" + b"2" * 64, content_type="image/png")
        self.assertContains(self.client.post(adresse, {"fichier": verso}), "dites à qui est cette pièce")
        self.client.post(adresse, {"fichier": verso, "pour": "Marc Jourdan"})
        self.assertContains(self.client.get(adresse), "Il en manque 1")
        # Ils achètent à deux : une seule copie ne suffit pas.
        self.assertContains(self.client.get(reverse("offre", args=[offre.pk])), "Il manque la copie")
        seconde = SimpleUploadedFile("piece2.png", b"\x89PNG\r\n\x1a\n" + b"1" * 64, content_type="image/png")
        self.client.post(adresse, {"fichier": seconde, "pour": "Élise Jourdan"})
        self.assertNotContains(self.client.get(reverse("offre", args=[offre.pk])), "Il manque la copie")
        self.assertContains(self.client.get(adresse), "Revenir à l’offre")
        # Revoir puis valider de nouveau le contrôle ne perd pas les copies déjà rangées.
        self.client.post(reverse("offre_controle", args=[offre.pk]), self._saisie())
        self.assertEqual(Controle.objects.filter(personne=self.acheteur).count(), 2)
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


class PiecesAcceptees(SimpleTestCase):
    def test_le_permis_de_conduire_ne_prouve_pas_l_identite(self):
        from agence import mandats
        self.assertEqual(list(mandats.PIECES), ["cni", "passeport", "sejour"])


class MentionsEtAvis(_Socle):
    def test_les_mentions_de_l_agence_se_reglent_une_fois(self):
        adresse = reverse("reglage_agence")
        self.assertContains(self.client.get(adresse), "Encore à remplir")
        saisie = {"nom": "Agence Essai", "siege": "Siège : 1 rue Essai, 13100 Aix-en-Provence", "siren": "123 456 789", "rcs": "Aix-en-Provence", "forme": "SAS au capital de 10 000 €",
                  "carte": "CPI 1310 2027 000 000 001, CCI Aix-Marseille-Provence",
                  "fonds": "Ne détient aucun fonds pour le compte de ses clients",
                  "mediateur": "Médiateur Essai, mediateur.exemple", "bareme": "agence.exemple/honoraires"}
        self.assertContains(self.client.post(adresse, saisie), "commence par https://")
        self.assertRedirects(self.client.post(adresse, dict(saisie, bareme="https://agence.exemple/honoraires")), adresse)
        lignes = "\n".join(mentions.lignes())
        for mot in ("SIREN 123 456 789 RCS Aix-en-Provence", "Agence Essai, SAS au capital", "Transactions sur immeubles", "Ne détient aucun fonds", "Médiateur de la consommation : Médiateur Essai",
                    "Barème des honoraires : https://agence.exemple/honoraires"):
            self.assertIn(mot, lignes)
        self.assertEqual(mentions.manquantes(), [])
        # Le même bloc, prêt à coller dans la signature de la messagerie : il suit chaque courriel.
        page = self.client.get(adresse)
        self.assertContains(page, "Au pied de vos courriels")
        self.assertContains(page, "Copier ce bloc")
        self.assertIn("Ne détient aucun fonds", "\n".join(mentions.pied_de_courriel(self.titulaire)))
        # Le négociateur lit le bloc, avec son nom, et le copie ; régler les mentions reste au titulaire de la carte.
        self.client.force_login(self.nego)
        page = self.client.get(adresse)
        self.assertContains(page, "Signature de vos courriels")
        self.assertContains(page, "Je l’ai recollé")
        self.assertContains(self.client.get(reverse("aujourd_hui")), "bloc à recoller")
        # Le rappel suit la personne : il s'arrête quand elle dit l'avoir recollé, pas avant.
        self.client.post(adresse, {"action": "recolle"})
        self.assertNotContains(self.client.get(reverse("aujourd_hui")), "bloc à recoller")
        self.assertContains(self.client.get(adresse), "Votre signature est à jour")
        self.assertIsNotNone(mentions.bloc_a_recoller(self.titulaire))
        # Le titulaire, une fois à jour lui-même, lit encore sur son écran du jour qui reste à relancer.
        self.client.force_login(self.titulaire)
        self.client.post(adresse, {"action": "recolle"})
        autres = type(self.nego).objects.exclude(role="client").exclude(pk__in=[self.titulaire.pk, self.nego.pk])
        self.assertEqual(self.client.get(reverse("aujourd_hui")).context["bloc_reste"],
                         [a.get_full_name() or a.username for a in autres])
        self.client.force_login(self.nego)
        # Un enregistrement qui ne change rien au bloc ne redate rien.
        self.client.force_login(self.titulaire)
        avant = Journal.objects.filter(action=mentions.BLOC_CHANGE).count()
        self.client.post(adresse, dict(saisie, bareme="https://agence.exemple/honoraires"))
        self.assertEqual(Journal.objects.filter(action=mentions.BLOC_CHANGE).count(), avant)
        self.client.force_login(self.nego)
        self.assertContains(page, "Copier ce bloc")
        self.assertNotContains(page, "Enregistrer")
        self.nego.first_name, self.nego.last_name = "Nina", "Essai"
        self.assertEqual(mentions.pied_de_courriel(self.nego)[0], "Nina Essai")
        self.assertEqual(self.client.post(adresse, saisie).status_code, 403)
        # Tant qu'une mention manque, rien ne se copie : un bloc incomplet partirait dans tous les courriels.
        from agence.models import Reglage
        Reglage.objects.filter(cle="agence_mediateur").delete()
        page = self.client.get(adresse)
        self.assertNotContains(page, "Copier ce bloc")
        self.assertContains(page, "n’a pas fini de remplir")

    def test_des_mentions_deja_completes_invitent_chacun_a_coller_le_bloc_une_premiere_fois(self):
        from agence.models import Reglage
        for cle, _, _ in mentions.CHAMPS:  # remplies avant que le logiciel ne suive ce bloc : rien au journal
            Reglage.objects.update_or_create(cle=f"agence_{cle}", defaults={"valeur": "https://a.exemple/b" if cle == "bareme" else "123456789" if cle == "siren" else "Essai"})
        self.assertEqual(mentions.manquantes(), [])
        self.assertEqual(mentions.bloc_a_recoller(self.nego).year, 2000)
        self.client.force_login(self.nego)
        self.assertContains(self.client.get(reverse("aujourd_hui")), "Un bloc à coller dans votre messagerie")
        self.assertContains(self.client.get(reverse("reglage_agence")), "Je l’ai collé")
        self.client.post(reverse("reglage_agence"), {"action": "recolle"})
        self.assertIsNone(mentions.bloc_a_recoller(self.nego))
        self.assertIsNotNone(mentions.bloc_a_recoller(self.titulaire))

    def test_le_vendeur_est_informe_de_la_vente_avec_preuve(self):
        from datetime import timedelta
        from django.core.exceptions import ValidationError
        from django.utils import timezone
        offre = self._chez_le_vendeur()
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="acceptee", comment="par courriel", tous=True)
        vente = Vente.objects.get(offre=offre)
        self.assertIsNone(ventes.avis_au_vendeur(vente))  # rien à dire tant que le compromis n'est pas signé
        with self.assertRaises(ValidationError):
            ventes.noter_l_avis(vente, self.titulaire, "recommande")
        Vente.objects.filter(pk=vente.pk).update(etat="compromis", compromis_le=timezone.localdate() - timedelta(days=2))
        vente = Vente.objects.get(pk=vente.pk)
        self.assertEqual(ventes.avis_au_vendeur(vente), vente.compromis_le + timedelta(days=8))
        page = self.client.get(reverse("vente", args=[vente.pk]))
        self.assertContains(page, "preuve de remise")
        self.assertContains(page, "Copier le texte de la lettre")
        adresse = reverse("vente", args=[vente.pk])
        self.assertContains(self.client.post(adresse, {"action": "avis"}), "preuve de remise")
        # Un recommandé sans son numéro ne prouve rien.
        self.assertContains(self.client.post(adresse, {"action": "avis", "avis": "recommande"}), "numéro du recommandé")
        # Après une erreur, ce qui a été saisi reste, et le message est dans le bloc.
        page = self.client.post(adresse, {"action": "avis", "avis_reference": "1A 999"})
        self.assertContains(page, 'value="1A 999"')
        self.assertContains(page, 'id="avis" open')
        hier = (timezone.localdate() - timedelta(days=1)).isoformat()
        self.client.post(adresse, {"action": "avis", "avis": "recommande", "avis_le": hier, "avis_reference": "1A 234 567 8901 2"})
        vente = Vente.objects.get(pk=vente.pk)
        self.assertEqual((vente.vendeur_avise_comment, vente.vendeur_avise_le.isoformat(), vente.vendeur_avise_reference),
                         ("recommande", hier, "1A 234 567 8901 2"))
        self.assertIsNone(ventes.avis_au_vendeur(vente))
        page = self.client.get(adresse)
        self.assertNotContains(page, "Noter que le vendeur est informé")
        self.assertContains(page, "1A 234 567 8901 2")
        # Un second appui ne l'écrase pas ; la correction est un geste à part.
        with self.assertRaises(ValidationError):
            ventes.noter_l_avis(vente, self.titulaire, "remis")
        ventes.noter_l_avis(vente, self.titulaire, "remis", corriger=True)
        self.assertEqual(Vente.objects.get(pk=vente.pk).vendeur_avise_comment, "remis")

    def test_le_controle_reste_possible_pendant_une_contre_proposition(self):
        offre = self._chez_le_vendeur()
        Offre.objects.filter(pk=offre.pk).update(etat="contre_proposition")
        ventes.controler_acheteur(Offre.objects.get(pk=offre.pk), self.titulaire, accepte=False, decision="Refuse sa pièce.")
        self.assertTrue(Controle.objects.filter(personne=self.acheteur, refuse=True).exists())

    def test_l_avis_oublie_reste_du_apres_l_acte_mais_pas_sur_une_vente_echouee(self):
        from datetime import timedelta
        from django.core.exceptions import ValidationError
        from django.utils import timezone
        offre = self._chez_le_vendeur()
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="acceptee", comment="par courriel", tous=True)
        vente = Vente.objects.get(offre=offre)
        jour = timezone.localdate() - timedelta(days=40)
        Vente.objects.filter(pk=vente.pk).update(etat="compromis", compromis_le=jour, acte_le=timezone.localdate())
        self.assertEqual(ventes.avis_au_vendeur(Vente.objects.get(pk=vente.pk)), jour + timedelta(days=8))
        self.assertEqual(ventes.avis_au_vendeur(Vente.objects.get(pk=vente.pk), "acte"),
                         timezone.localdate() + timedelta(days=8))
        from agence import etats
        Vente.objects.filter(pk=vente.pk).update(etat=sorted(etats.VENTE_ECHOUEE)[0], acte_le=None)
        vente = Vente.objects.get(pk=vente.pk)
        self.assertIsNone(ventes.avis_au_vendeur(vente))
        self.assertIsNone(ventes.avis_au_vendeur(vente, "acte"))
        with self.assertRaises(ValidationError):
            ventes.noter_l_avis(vente, self.titulaire, "remis")

    def test_apres_un_controle_refuse_seul_le_titulaire_note_l_accord(self):
        from django.core.exceptions import ValidationError
        offre = self._chez_le_vendeur()
        ventes.controler_acheteur(offre, self.titulaire, accepte=False, decision="Refuse de montrer sa pièce.")
        with self.assertRaises(ValidationError):
            offres.noter(offre, self.nego, "reponse", reponse="acceptee", comment="par courriel", tous=True)
        self.assertFalse(Vente.objects.filter(offre=offre).exists())
        offres.noter(offre, self.titulaire, "reponse", reponse="acceptee", comment="par courriel", tous=True)
        self.assertTrue(Vente.objects.filter(offre=offre).exists())

    def test_une_mention_trop_longue_est_refusee_pas_coupee(self):
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            mentions.regler(self.titulaire, {"nom": "Agence Essai", "fonds": "x" * 251})
        with self.assertRaises(ValidationError):
            mentions.regler(self.titulaire, {"nom": "Agence Essai", "siren": "abc"})
        mentions.regler(self.titulaire, {"nom": "Agence Essai", "carte": "CPI 1310 2027 000 000 001"})
        self.assertIn("Carte professionnelle CPI 1310", "\n".join(mentions.lignes()))
        self.assertEqual(mentions.carte(), "Carte professionnelle CPI 1310 2027 000 000 001")
