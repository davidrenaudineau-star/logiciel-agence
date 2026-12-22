"""L'espace du vendeur : il s'ouvre par un lien personnel, et ne montre que ce qui lui a déjà été dit."""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from agence import espace, offres, ventes
from agence.models import Echange, Maison, Offre, Personne, Proprietaire, Utilisateur, Visite

from . import test_ventes


class _Socle(test_ventes.Ventes):
    pass


for _nom in dir(test_ventes.Ventes):  # les essais hérités sont déjà lancés ailleurs
    if _nom.startswith("test_"):
        setattr(_Socle, _nom, None)


class Espace(_Socle):
    def setUp(self):
        super().setUp()
        lien = self.maison.proprietaires.order_by("pk").first()
        if lien is None:
            vendeur = Personne.objects.create(civilite="Monsieur", prenom="Bernard", nom="Castellan",
                                              telephone="06 39 98 01 31", responsable=self.titulaire)
            lien = Proprietaire.objects.create(maison=self.maison, personne=vendeur, titre=Proprietaire.Titre.SEUL)
        self.vendeur = lien.personne
        if not self.vendeur.telephone:
            self.vendeur.telephone = "06 39 98 01 31"
            self.vendeur.save()
        self.secret = espace.ouvrir(self.vendeur, self.titulaire)
        self.entree = reverse("espace_entrer", args=[self.secret])
        self.client.logout()

    def _entrer(self, secret=None):
        return self.client.post(reverse("espace_entrer", args=[secret or self.secret]))

    def _page(self):
        page = self.client.get(reverse("espace"))
        self.assertEqual(page.status_code, 200)
        return page.content.decode()

    def test_le_lien_ouvre_l_espace_et_rien_d_autre(self):
        self.assertEqual(self.client.get(reverse("espace")).status_code, 403)  # sans lien, rien
        self.assertContains(self.client.get(self.entree), "Ouvrir mon espace")
        self.assertEqual(self.client.get(reverse("espace")).status_code, 403)  # lire le lien ne suffit pas : on confirme
        self.assertRedirects(self._entrer(), reverse("espace"))
        self.assertIn(self.maison.adresse, self._page())
        for chemin in ("aujourd_hui", "dossiers", "chiffres"):  # un client n'entre jamais dans l'espace agence
            self.assertEqual(self.client.get(reverse(chemin)).status_code, 403)
        self.assertEqual(self.client.get(reverse("fiche_maison", args=[self.maison.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("espace_entrer", args=["x" * 43])).status_code, 404)
        self.assertEqual(self.client.post(reverse("espace_entrer", args=["x" * 43])).status_code, 404)
        compte = self.vendeur.compte
        self.assertFalse(compte.has_usable_password())
        self.assertNotEqual(compte.jeton_espace, self.secret)  # seule l'empreinte est gardée
        self.assertIsNotNone(Utilisateur.objects.get(pk=compte.pk).espace_vu_le)

    def test_refaire_fermer_et_laisser_echoir_le_lien(self):
        self._entrer()
        nouveau = espace.ouvrir(self.vendeur, self.titulaire)
        self.assertEqual(Utilisateur.objects.filter(personne=self.vendeur).count(), 1)
        self.assertEqual(self.client.get(self.entree).status_code, 404)  # l'ancien lien ne répond plus
        self.assertRedirects(self._entrer(nouveau), reverse("espace"))
        espace.fermer(self.vendeur, self.titulaire)
        self.assertEqual(self.client.get(reverse("espace")).status_code, 403)  # la visite en cours se ferme aussi
        self.assertEqual(self.client.get(reverse("espace_entrer", args=[nouveau])).status_code, 404)
        dernier = espace.ouvrir(self.vendeur, self.titulaire)
        self._entrer(dernier)
        Utilisateur.objects.filter(personne=self.vendeur).update(espace_jusqu_au=timezone.localdate() - timedelta(days=1))
        self.assertEqual(self.client.get(reverse("espace")).status_code, 403)
        self.assertEqual(self.client.get(reverse("espace_entrer", args=[dernier])).status_code, 404)

    def test_chacun_sa_maison(self):
        autre = Maison.objects.create(adresse="3 rue des Autres", code_postal="13100", commune="Aix-en-Provence",
                                      responsable=self.titulaire)
        voisin = Personne.objects.create(prenom="Luc", nom="Voisin", telephone="06 39 98 02 02", responsable=self.titulaire)
        Proprietaire.objects.create(maison=autre, personne=voisin, titre=Proprietaire.Titre.SEUL)
        self._entrer()
        self.assertEqual(self.client.get(reverse("espace_maison", args=[autre.pk])).status_code, 404)
        self.assertNotIn("rue des Autres", self._page())
        self.client.post(reverse("espace_quitter"))
        self.assertEqual(self.client.get(reverse("espace")).status_code, 403)
        self._entrer(espace.ouvrir(voisin, self.titulaire))
        page = self._page()
        self.assertIn("3 rue des Autres", page)
        self.assertNotIn(self.maison.adresse, page)

    def test_il_ne_lit_que_ce_qu_on_lui_a_dit(self):
        self._entrer()
        page = self._page()
        self.assertIn("Vous avez accepté une offre", page)  # il a répondu lui-même
        self.assertNotIn(self.acheteur.telephone or "06 00", page)
        self.assertNotIn("400", page.replace("\u00a0", ""))  # l'apport de l'acheteur n'est jamais dit
        self.assertNotIn("Signature du compromis", page)
        # Le rendez-vous de compromis est pris, mais pas encore dit au vendeur : il n'apparaît pas.
        from agence.models import Vente
        Vente.objects.filter(pk=self.vente.pk).update(compromis_prevu_le=timezone.now() + timedelta(days=5),
                                                      compromis_lieu="Étude Roux, Aix")
        self.assertNotIn("Signature du compromis", self._page())
        vente = Vente.objects.get(pk=self.vente.pk)
        vente.dits = dict(vente.dits or {}, **{"vendeur:compromis": ventes.valeur(vente, "compromis")})
        vente.save()
        page = self._page()
        self.assertIn("Signature du compromis", page)
        self.assertIn("Étude Roux, Aix", page)
        # Un retour de visite saisi n'est lu qu'une fois donné au vendeur.
        visite = Visite.objects.filter(maison=self.maison).first()
        Visite.objects.filter(pk=visite.pk).update(retour="Ils ont aimé le jardin.", vendeur_informe_le=None)
        self.assertNotIn("Ils ont aimé le jardin.", self._page())
        Visite.objects.filter(pk=visite.pk).update(vendeur_informe_le=timezone.now(), note_interne="Budget serré")
        page = self._page()
        self.assertIn("Ils ont aimé le jardin.", page)
        self.assertNotIn("Budget serré", page)
        self.assertNotIn(self.acheteur.nom + " a visité", page)
        # Une offre pas encore transmise ne se découvre pas ici.
        Offre.objects.create(maison=self.maison, acheteur=self.acheteur, montant=123456, responsable=self.titulaire,
                             au_nom_de="Marc Jourdan", financement="comptant")
        self.assertNotIn("123", self._page().replace("\u00a0", "").replace("\u202f", ""))
        # Seuls ses messages : ni les notes, ni ce qui est écrit à l'acheteur.
        Echange.objects.create(personne=self.vendeur, maison=self.maison, canal="note", texte="Vendeur pressé, à ménager.")
        Echange.objects.create(personne=self.acheteur, maison=self.maison, canal="message", texte="Message pour l’acheteur seul.")
        Echange.objects.create(personne=self.vendeur, maison=self.maison, canal="message", texte="Bonjour, voici le point.")
        page = self._page()
        self.assertIn("voici le point", page)
        self.assertNotIn("à ménager", page)
        self.assertNotIn("acheteur seul", page)

    def test_la_vente_non_aboutie_ne_se_decouvre_pas_ici(self):
        from agence.models import Vente
        self._entrer()
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.PRET_REFUSE)
        self.assertIn("Vous avez accepté une offre", self._page())  # pas encore dit : rien ne change
        vente = Vente.objects.get(pk=self.vente.pk)
        vente.dits = dict(vente.dits or {}, **{"vendeur:echec": ventes.valeur(vente, "echec")})
        vente.save()
        self.assertIn("Votre maison est en vente", self._page())

    def test_l_agent_donne_le_lien(self):
        self.client.force_login(self.titulaire)
        ecran = reverse("espace_de", args=[self.vendeur.pk])
        self.assertContains(self.client.get(ecran), "Son espace est ouvert")
        page = self.client.post(ecran, {"action": "creer"})
        self.assertContains(page, "/espace/entrer/")
        self.assertIn("no-store", page["Cache-Control"])
        self.assertFalse(Echange.objects.filter(texte__contains="/espace/entrer/").exists())  # le secret n'est gardé nulle part
        self.assertContains(self.client.get(reverse("fiche_personne", args=[self.vendeur.pk])), "Son espace")
        self.client.post(ecran, {"action": "fermer"})
        self.assertContains(self.client.get(ecran), "Lui ouvrir son espace")
        # Un acheteur n'a pas d'espace pour l'instant ; un négociateur n'ouvre pas celui d'un dossier d'un collègue.
        self.assertContains(self.client.get(reverse("espace_de", args=[self.acheteur.pk])), "réservé aux vendeurs")
        self.assertEqual(Utilisateur.objects.filter(personne=self.acheteur).count(), 0)
        self.client.post(reverse("espace_de", args=[self.acheteur.pk]), {"action": "creer"})
        self.assertEqual(Utilisateur.objects.filter(personne=self.acheteur).count(), 0)
        self.client.force_login(self.nego)
        self.assertEqual(self.client.get(ecran).status_code, 404)
        # Un agent qui ouvre l'adresse de l'espace revient chez lui.
        self.assertRedirects(self.client.get(reverse("espace")), reverse("aujourd_hui"))
