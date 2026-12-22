from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from agence import ventes
from agence.models import Maison, Mandat, Offre, Personne, Proprietaire, Tache, Vente

from .test_espace import Espace


def _propre(page):
    return page.replace("\u00a0", " ").replace("\u202f", " ")


class Suite(Espace):
    """Ce que le deuxième passage du contradicteur a montré : chaque essai garde un défaut corrigé."""

    def test_a_apercu_d_un_vendeur_du_collegue(self):
        """La fiche de la personne n'est à personne, sa maison est au titulaire : le négociateur lit-il l'aperçu ?"""
        Personne.objects.filter(pk=self.vendeur.pk).update(responsable=None)
        Maison.objects.filter(pk=self.maison.pk).update(responsable=self.titulaire)
        Mandat.objects.filter(maison=self.maison).update(responsable=self.titulaire)
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(reverse("fiche_maison", args=[self.maison.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("espace_apercu", args=[self.vendeur.pk])).status_code, 404)

    def test_a2_lien_refait_par_un_collegue(self):
        Personne.objects.filter(pk=self.vendeur.pk).update(responsable=None)
        Maison.objects.filter(pk=self.maison.pk).update(responsable=self.titulaire)
        self.client.force_login(self.nego)
        avant = self.vendeur.compte.jeton_espace
        self.assertEqual(self.client.get(reverse("espace_de", args=[self.vendeur.pk])).status_code, 404)
        self.client.post(reverse("espace_de", args=[self.vendeur.pk]), {"action": "creer"})
        self.vendeur.compte.refresh_from_db()
        self.assertEqual(self.vendeur.compte.jeton_espace, avant)

    def test_b_tout_est_pret_sans_la_condition(self):
        """L'offre dépend de la vente du bien de l'acheteur : la condition n'est pas levée."""
        Offre.objects.filter(pk=self.vente.offre_id).update(financement="vente_prealable")
        self.vente = Vente.objects.get(pk=self.vente.pk)
        self._signe(jours=20)
        vente = Vente.objects.get(pk=self.vente.pk)
        self.assertIsNone(vente.condition_levee_le)
        jour = timezone.localdate() + timedelta(days=40)
        vente.dits = dict(vente.dits or {}, **{"vendeur:retractation": str(vente.fin_retractation_acheteur),
                                               "vendeur:acte_date": f"{jour}|14:30:00|Étude Roux"})
        vente.save()
        self._entrer()
        page = self._page()
        self.assertNotIn("Tout est prêt", page)
        self.assertNotIn("La vente se signe", page)
        self.assertIn("dépend encore de celle du bien", page)
        self.assertIn("Bien de l’acheteur vendu", page)

    def test_d_offre_encore_acceptee_apres_l_echec_dit(self):
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.PRET_REFUSE)
        vente = Vente.objects.get(pk=self.vente.pk)
        vente.dits = dict(vente.dits or {}, **{"vendeur:echec": ventes.valeur(vente, "echec")})
        vente.save()
        self._entrer()
        page = self._page()
        self.assertIn("Votre maison est en vente", page)
        self.assertNotIn("Acceptée", page)

    def test_d2_echec_par_le_vrai_geste(self):
        """L'échec noté et dit par l'écran de la vente : que lit le vendeur de son offre ?"""
        ventes.noter(self.vente, self.titulaire, "echouer", pourquoi="offre_abandonnee", par="acheteur",
                     comment="par SMS", tous=True)
        self._dire()
        vente = Vente.objects.get(pk=self.vente.pk)
        self._entrer()
        page = self._page()
        self.assertNotIn("Acceptée", page)
        nom = Offre.objects.get(pk=vente.offre_id).au_nom_de or "Jourdan"
        # Le message que l'agent lui a écrit garde le nom ; la liste des offres, non.
        self.assertNotIn(nom, page.split('id="t-ecrits"')[0])

    def test_e_deux_maisons_la_vendue_reste_lisible(self):
        autre = Maison.objects.create(adresse="3 rue des Autres", code_postal="13100", commune="Aix-en-Provence",
                                      responsable=self.titulaire)
        Proprietaire.objects.create(maison=autre, personne=self.vendeur, titre=Proprietaire.Titre.SEUL)
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.ACTE,
                                                      acte_le=timezone.localdate() - timedelta(days=45))
        self._entrer()
        page = self.client.get(reverse("espace_maison", args=[self.maison.pk]))
        self.assertNotEqual(page.status_code, 200)  # 45 jours après l'acte, cette maison ne se lit plus

    def test_g_titre_du_rendez_vous(self):
        dans = timezone.now() + timedelta(days=3)
        Tache.objects.create(titre=f"Rendez-vous de signature du mandat avec {self.vendeur}", pour_le=dans,
                             genre="rendez_vous", personne=self.vendeur, maison=self.maison, responsable=self.titulaire,
                             confirme_le=timezone.now())
        self._entrer()
        page = self._page()
        self.assertNotIn(f"avec {self.vendeur}", page)

    def test_h_l_offre_qui_attend_se_lit_en_haut(self):
        """Une offre transmise attend sa réponse : c'est la première phrase, avec le geste pour répondre."""
        Vente.objects.filter(pk=self.vente.pk).delete()
        Offre.objects.filter(maison=self.maison).update(etat="recue", reponse_le=None, suite_le=None, vendeur_informe_le=None,
                                                        transmise_au_vendeur_le=timezone.now())
        self._entrer()
        page = _propre(self._page())
        self.assertIn("Vous avez reçu une offre à", page)
        self.assertIn("1 offre reçue", page)

    def test_i_le_lien_tient_du_compromis_a_l_acte(self):
        """Le lien de 90 jours ne tombe pas entre le compromis et un mois après l'acte."""
        from agence.models import Utilisateur
        self._signe(jours=20)
        Utilisateur.objects.filter(personne=self.vendeur).update(espace_jusqu_au=timezone.localdate() - timedelta(days=1))
        self.assertEqual(self.client.get(reverse("espace_entrer", args=[self.secret])).status_code, 200)
