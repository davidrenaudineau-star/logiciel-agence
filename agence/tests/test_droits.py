"""« Vos droits » : une page de l'espace du client, avec ses dates à lui."""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from agence import droits, mentions
from agence.models import Mandat

from . import test_espace


class _Socle(test_espace.Espace):
    pass


for _nom in dir(test_espace.Espace):  # les essais hérités sont déjà lancés ailleurs
    if _nom.startswith("test_"):
        setattr(_Socle, _nom, None)


class VosDroits(_Socle):
    def _mandat(self, jours):
        mandat = Mandat.objects.filter(maison=self.maison, etat=Mandat.Etat.SIGNE).order_by("-pk").first()
        Mandat.objects.filter(pk=mandat.pk).update(signe_le=timezone.now() - timedelta(days=jours),
                                                   signe_hors_etablissement=True, demande_expresse_le=None)
        return Mandat.objects.get(pk=mandat.pk)

    def test_le_vendeur_lit_son_delai_tant_qu_il_court(self):
        mandat = self._mandat(3)
        self._entrer()
        page = self.client.get(reverse("espace_droits"))
        self.assertContains(page, "Vous pouvez encore changer d’avis")
        self.assertContains(page, droits.jour_long(mandat.dernier_jour_retractation))
        self.assertContains(page, "ne commande aucun diagnostic et ne publie aucune annonce")
        self.assertContains(page, "Votre mandat")
        # Le lien est au pied de son espace.
        self.assertContains(self.client.get(reverse("espace")), reverse("espace_droits"))

    def test_une_fois_le_delai_passe_la_page_le_dit_sans_alarme(self):
        mandat = self._mandat(40)
        self._entrer()
        page = self.client.get(reverse("espace_droits"))
        self.assertNotContains(page, "Vous pouvez encore changer d’avis")
        self.assertContains(page, "a pris fin le " + droits.jour_long(mandat.dernier_jour_retractation))
        self.assertContains(page, "5\u00a0% du prix auquel la maison est vendue")

    def test_mediateur_et_donnees_viennent_des_reglages(self):
        mentions.regler(self.titulaire, {"nom": "Agence Essai", "mediateur": "Médiateur Essai, mediateur.exemple",
                                         "courriel": "bonjour@agence.exemple", "bareme": "https://agence.exemple/honoraires"})
        self._mandat(40)
        self._entrer()
        page = self.client.get(reverse("espace_droits"))
        for mot in ("Médiateur Essai, mediateur.exemple", "bonjour@agence.exemple", "cnil.fr",
                    "https://agence.exemple/honoraires"):
            self.assertContains(page, mot)

    def test_la_page_est_fermee_a_qui_n_a_pas_d_espace(self):
        self.assertEqual(self.client.get(reverse("espace_droits")).status_code, 403)
        # L'agent la relit par l'aperçu.
        self.client.force_login(self.titulaire)
        self.assertContains(self.client.get(reverse("espace_apercu_droits", args=[self.vendeur.pk])), "Vos droits")

    def test_l_adresse_de_retractation_garde_le_siege_entier(self):
        from agence.models import Reglage
        self._mandat(4)
        Reglage.objects.update_or_create(cle="agence_nom", defaults={"valeur": "Agence Essai"})
        for siege, attendu in (("Siège : 1 rue A, bât : B, 13100 Aix", "1 rue A, bât : B, 13100 Aix"),
                               ("Siège social 2 rue C, 13100 Aix", "2 rue C, 13100 Aix"), ("3 rue D", "3 rue D")):
            Reglage.objects.update_or_create(cle="agence_siege", defaults={"valeur": siege})
            texte = " ".join(droits.page(self.vendeur)["ventes"][0]["sections"][0]["lignes"])
            self.assertIn(f"Agence Essai, {attendu}.", texte)

    def test_un_mandat_dont_les_trois_mois_sont_passes_ne_dit_plus_de_date_au_present(self):
        self._mandat(120)
        self._entrer()
        page = self.client.get(reverse("espace_droits"))
        self.assertNotContains(page, "à l’agence seule jusqu’au")
        self.assertContains(page, "Ses trois premiers mois sont passés")

    def test_un_vendeur_sans_mandat_signe_reste_un_vendeur(self):
        Mandat.objects.filter(maison=self.maison).update(etat=Mandat.Etat.TERMINE)
        contenu = droits.page(self.vendeur)
        self.assertEqual(contenu["ventes"], [])
        texte = " ".join(ligne for s in contenu["communs"] for ligne in s["lignes"])
        self.assertIn("les pièces de votre maison", texte)
        self.assertNotIn("votre recherche", texte)

    def test_un_mandat_simple_n_est_pas_dit_exclusif(self):
        mandat = self._mandat(5)
        Mandat.objects.filter(pk=mandat.pk).update(exclusif=False)
        texte = " ".join(l for v in droits.page(self.vendeur)["ventes"] for s in v["sections"] for l in s["lignes"])
        self.assertIn("Mandat simple", texte)
        self.assertNotIn("exclusi", texte)

    def test_un_acheteur_lit_ses_dix_jours_et_pas_de_mandat(self):
        from agence import espace
        secret = espace.ouvrir(self.acheteur, self.titulaire)
        self.client.post(reverse("espace_entrer", args=[secret]))
        page = self.client.get(reverse("espace_droits"))
        self.assertContains(page, "Dix jours pour changer d’avis après le compromis")
        self.assertContains(page, "Votre pièce d’identité")
        self.assertNotContains(page, "Votre mandat")
