"""L'espace de l'acheteur : essais repris du troisième passage du contradicteur."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from agence import espace, espace_acheteur, offres, ventes, visites
from agence.models import Echange, Offre, Recherche, Utilisateur, Vente, Visite

from .test_espace_acheteur import EspaceAcheteur, _propre


class _Socle(EspaceAcheteur):
    pass


for _nom in dir(EspaceAcheteur):
    if _nom.startswith("test_"):
        setattr(_Socle, _nom, None)


class Contra7(_Socle):
    def _a_venir(self, gestes=("vendeur", "accord", "visiteur")):
        self._sans_vente()
        Visite.objects.filter(visiteurs=self.acheteur).delete()
        visite = None
        for jours in range(2, 9):
            try:
                visite = visites.programmer(self.maison, self.acheteur, self._dans(jours), self.titulaire)
                break
            except ValidationError as refus:
                dernier = refus
        self.assertIsNotNone(visite, locals().get("dernier"))
        for geste in gestes:
            visite = visites.noter(visite, self.titulaire, geste)
        return visite

    def test_1_bien_vendu_jamais_dit_a_l_acheteur(self):
        """Il achète après la vente de son bien : condition levée, date de l'acte dite, la page avance-t-elle ?"""
        self._sans_vente()
        vente = self._acceptee(financement="vente_prealable")
        self.vente = vente
        vente = self._signe(vente, jours=14)
        vente = ventes.noter(vente, self.titulaire, "retractation")
        vente = self._dire(vente)
        self.assertEqual(ventes.etape(vente), "condition")
        vente = ventes.noter(vente, self.titulaire, "condition", comment="par SMS")
        vente = self._dire(vente)
        self.assertEqual(ventes.etape(vente), "date_acte")  # plus rien à dire à personne sur son bien
        vente = ventes.noter(vente, self.titulaire, "date_acte", quand=timezone.now() + timedelta(days=30),
                             lieu="Étude Roux, Aix-en-Provence")
        vente = self._dire(vente)
        self.assertTrue(ventes.lu(vente, "acheteur", "acte_date"))
        page = self._vue()
        self.assertNotIn("dépend encore de la vente de votre bien", page)
        self.assertIn("L’achat se signe", page)

    def test_2_visite_annulee_non_dite_ferme_l_espace(self):
        visite = self._a_venir()
        Recherche.objects.filter(personne=self.acheteur).delete()  # venu par une visite, sans recherche notée
        self.assertIn("Visite à", self._vue())
        visite = visites.annuler(visite, self.titulaire, par="vendeur")
        self.assertIn("visiteur", visites.annulation_a_dire(visite))  # rien ne lui est encore dit
        self.assertTrue(espace_acheteur.suivi(self.acheteur))
        self.assertEqual(self.client.get(reverse("espace_achat")).status_code, 200)

    def test_3_vente_echouee_non_dite_fait_tomber_le_lien_tenu(self):
        self._signe(jours=2)
        compte = Utilisateur.objects.get(personne=self.acheteur)
        plus_tard = timezone.now() + timedelta(days=espace.VALIDITE_JOURS + 4)
        self.assertTrue(espace.ouvert(compte, plus_tard))  # tenu par le compromis
        vente = ventes.noter(self.vente, self.titulaire, "echouer", pourquoi="pret_refuse", comment="par courriel",
                             maintenant=plus_tard)
        self.assertFalse(ventes.lu(vente, "acheteur", "echec"))
        self.assertTrue(espace.ouvert(Utilisateur.objects.get(pk=compte.pk), plus_tard))

    def test_5_date_de_l_acte_passee(self):
        vente = self._signe(jours=14)
        vente = ventes.noter(vente, self.titulaire, "retractation")
        vente = self._dire(vente)
        vente = ventes.noter(vente, self.titulaire, "pret", obtenu_le=timezone.localdate(), comment="par courriel")
        vente = self._dire(vente)
        vente = ventes.noter(vente, self.titulaire, "date_acte", quand=timezone.now() + timedelta(days=30),
                             lieu="Étude Roux, Aix-en-Provence")
        vente = self._dire(vente)
        self.assertIn("L’achat se signe", self._vue())
        c = espace_acheteur.carnet(self.acheteur, timezone.now() + timedelta(days=33))
        self.assertIn("revient vers vous au sujet de la signature", c["phrase"])
        self.assertIsNone(c["etapes"][-1]["prevu"])  # « Prévue le » avec une date passée

    def test_6_reconnaissance_envoyee_par_l_ecran(self):
        visite = self._a_venir(("vendeur", "accord", "confirmer"))
        self.assertNotIn(self.maison.adresse, self._vue())
        self.client.logout()
        self.client.force_login(self.titulaire)
        self.client.post(reverse("visite", args=[visite.pk]), {"action": "bon_envoye"})
        self.assertIsNotNone(Visite.objects.get(pk=visite.pk).bon_envoye_le)
        self.assertIn(self.maison.adresse, self._vue())
