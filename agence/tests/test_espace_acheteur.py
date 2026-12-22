"""L'espace de l'acheteur : il n'y lit que ce qui lui a été dit, et jamais ce qui regarde le vendeur ou un autre acheteur."""
from datetime import timedelta

from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from agence import espace, offres, ventes
from agence.models import Echange, Offre, Recherche, Utilisateur, Vente, Visite

from . import test_espace


class _Socle(test_espace.Espace):
    pass


for _nom in dir(test_espace.Espace):  # les essais hérités sont déjà lancés ailleurs
    if _nom.startswith("test_"):
        setattr(_Socle, _nom, None)


def _propre(page):
    return page.replace("\u00a0", " ").replace("\u202f", " ")


class EspaceAcheteur(_Socle):
    def setUp(self):
        super().setUp()
        if not self.acheteur.telephone:
            self.acheteur.telephone = "06 39 98 01 44"
            self.acheteur.save()
        self.cle = espace.ouvrir(self.acheteur, self.titulaire)

    def _vue(self):
        self.client.logout()
        self.client.post(reverse("espace_entrer", args=[self.cle]))
        page = self.client.get(reverse("espace_achat"))
        self.assertEqual(page.status_code, 200)
        return _propre(page.content.decode())

    def _sans_vente(self):
        Vente.objects.filter(pk=self.vente.pk).delete()
        Offre.objects.filter(maison=self.maison).delete()

    def test_son_lien_ouvre_son_achat_et_rien_d_autre(self):
        self.client.post(reverse("espace_entrer", args=[self.cle]))
        self.assertRedirects(self.client.get(reverse("espace")), reverse("espace_achat"))
        page = self._vue()
        self.assertIn("Votre offre est acceptée", page)
        self.assertIn("850 000", page)
        # Rien du vendeur : ni son nom, ni ses coordonnées, ni son espace, ni l'agence.
        self.assertNotIn(self.vendeur.nom, page)
        self.assertNotIn(self.vendeur.telephone, page)
        self.assertNotIn("Net vendeur", page)
        self.assertEqual(self.client.get(reverse("espace_maison", args=[self.maison.pk])).status_code, 403)
        for chemin in ("aujourd_hui", "dossiers"):
            self.assertEqual(self.client.get(reverse(chemin)).status_code, 403)
        # Le vendeur, lui, n'a pas de côté « achat ».
        self.client.logout()
        self._entrer()
        self.assertEqual(self.client.get(reverse("espace_achat")).status_code, 404)

    def test_il_ne_lit_que_ce_qu_on_lui_a_dit_de_son_offre(self):
        self._sans_vente()
        offre = self._offre()
        page = self._vue()
        self.assertIn("est bien reçue", page)  # pas encore d'accusé : il ne lit pas « chez le vendeur »
        offre = offres.noter(offre, self.titulaire, "transmettre")
        offre = offres.noter(offre, self.titulaire, "accuse")
        self.assertIn("est chez le vendeur", self._vue())
        # Le vendeur propose un autre prix : tant que l'acheteur ne l'a pas lu, rien ne change chez lui.
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="contre_proposition", comment="par SMS", tous=True,
                             montant=880000, jusqu_au=timezone.localdate() + timedelta(days=3))
        page = self._vue()
        self.assertNotIn("880 000", page)
        self.assertIn("est chez le vendeur", page)
        offre = offres.noter(offre, self.titulaire, "acheteur")
        page = self._vue()
        self.assertIn("Le vendeur vous propose 880 000", page)
        self.assertIn("Vous pouvez accepter ce prix", page)

    def test_refus_et_autre_offre_ne_se_decouvrent_pas(self):
        self._sans_vente()
        offre = self._chez_le_vendeur()
        offre = offres.noter(offre, self.titulaire, "reponse", reponse="refusee", comment="par SMS", tous=True)
        page = self._vue()
        self.assertNotIn("Refusée", page)
        self.assertIn("est chez le vendeur", page)
        while offres.etape(offre):
            offre = offres.noter(offre, self.titulaire, offres.etape(offre))
        self.assertIn("Refusée par le vendeur", self._vue())
        # Jamais l'offre d'un autre acheteur.
        autre = self._acheteur(nom="Durand", budget=990000).personne
        self._passee(autre, jours=2)
        b = self._offre(montant=861000, acheteur=autre)
        offres.noter(b, self.titulaire, "transmettre")
        page = self._vue()
        self.assertNotIn("861 000", page)
        self.assertNotIn("Durand", page)

    def test_son_achat_suit_ce_qu_on_lui_a_dit(self):
        self._signe(jours=2)
        page = self._vue()
        self.assertIn("Le compromis est signé", page)
        self.assertIn("Votre délai de rétractation court jusqu’au", page)
        self.assertNotIn("Délai de rétractation passé<span", page)
        # Un échec non dit ne change rien ; dit, l'offre passe « sans suite ».
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.PRET_REFUSE)
        self.assertIn("Le compromis est signé", self._vue())
        vente = Vente.objects.get(pk=self.vente.pk)
        vente.dits = dict(vente.dits or {}, **{"acheteur:echec": ventes.valeur(vente, "echec")})
        vente.save()
        page = self._vue()
        self.assertNotIn("Le compromis est signé", page)
        self.assertIn("Sans suite", page)

    def test_ses_visites_et_sa_recherche(self):
        self._sans_vente()
        self.assertNotIn("Vos visites", self._vue())  # une visite dont il n'a pas reçu le moment ne se lit pas
        Visite.objects.filter(visiteurs=self.acheteur).update(connu_visiteur=F("creneau"), visiteur_prevenu_le=timezone.now())
        page = self._vue()
        self.assertIn("Vos visites", page)
        self.assertNotIn(self.maison.adresse, page)  # l'adresse ne se lit que si un message parti la lui a écrite
        Echange.objects.create(personne=self.acheteur, canal="message", suite="Votre visite",
                               texte=f"Bonjour, rendez-vous au {self.maison.adresse}.")
        page = self._vue()
        self.assertIn(self.maison.adresse, page)
        self.assertIn("Votre recherche", page)
        self.assertIn("Vos visites", page)
        self.assertNotIn("note_interne", page)
        # Un message écrit à un autre ne se lit pas ici ; le sien, oui, sans titre écrit pour l'agent.
        Echange.objects.create(personne=self.vendeur, canal="message", suite="Compte rendu", texte="Bonjour, secret vendeur.")
        Echange.objects.create(personne=self.acheteur, canal="message", suite="Où en est sa recherche, par SMS",
                               texte="Bonjour, cherchez-vous toujours ?")
        page = self._vue()
        self.assertNotIn("secret vendeur", page)
        self.assertIn("cherchez-vous toujours", page)
        self.assertNotIn("Où en est sa recherche", page)

    def test_l_espace_se_referme(self):
        self._vue()
        Vente.objects.filter(pk=self.vente.pk).update(etat=Vente.Etat.ACTE, acte_le=timezone.localdate() - timedelta(days=45))
        Recherche.objects.filter(personne=self.acheteur).update(etat=Recherche.Etat.A_ACHETE)  # comme le fait le geste de l'acte
        self.assertEqual(self.client.get(reverse("espace_achat")).status_code, 403)
        self.assertEqual(self.client.get(reverse("espace_entrer", args=[self.cle])).status_code, 404)

    def test_l_agent_ouvre_l_espace_d_un_acheteur(self):
        self.client.force_login(self.titulaire)
        ecran = reverse("espace_de", args=[self.acheteur.pk])
        self.assertContains(self.client.get(ecran), "L’acheteur y lit")
        self.assertContains(self.client.get(reverse("espace_apercu", args=[self.acheteur.pk])), "Votre offre est acceptée")
        sans = self._acheteur(nom="Sansrien", budget=700000).personne
        Recherche.objects.filter(personne=sans).update(etat=Recherche.Etat.DESINSCRIT)
        self.assertContains(self.client.get(reverse("espace_de", args=[sans.pk])), "ni maison ni projet")
        self.assertEqual(Utilisateur.objects.filter(personne=sans).count(), 0)
