"""L'état des lieux pièce par pièce dans le constat de la maison."""
from django.core.exceptions import ValidationError
from django.urls import reverse

from agence import constats, pieces_constat, releves_constat
from agence.models import Constat, ElementConstat, PieceConstat, SignatureConstat

from . import test_constat

class _Socle(test_constat.ConstatDeLaMaison):
    pass


for _nom in dir(test_constat.ConstatDeLaMaison):  # les essais hérités sont déjà lancés ailleurs
    if _nom.startswith("test_"):
        setattr(_Socle, _nom, None)


def _situation(piece):
    return pieces_constat.situation(PieceConstat.objects.get(pk=piece.pk))


class PieceParPiece(_Socle):
    def _page(self, piece):
        return reverse("constat_piece", args=[self.maison.pk, piece.pk])

    def test_les_pieces_se_proposent_s_ajoutent_et_se_nomment(self):
        constat = self._commencer()
        self.assertContains(self.client.get(self.ecran), "Proposer les pièces")
        self.client.post(self.ecran, {"action": "pieces_proposer"})
        noms = list(constat.pieces.values_list("nom", flat=True))
        self.assertEqual(noms[:5], ["Accès", "Façades et toiture", "Entrée", "Séjour", "Cuisine"])
        self.assertIn("Chambre 3", noms)
        self.client.post(self.ecran, {"action": "pieces_proposer"})  # deux fois : rien de plus
        self.assertEqual(constat.pieces.count(), len(pieces_constat.MAISON_TYPE))
        self.client.post(self.ecran, {"action": "piece", "genre": "piscine"})
        piscine = constat.pieces.get(nom="Piscine")
        self.assertIn("Filtration et pompe", piscine.elements.values_list("nom", flat=True))
        self.assertEqual(piscine.elements.get(nom="Filtration et pompe").echelle, "equipement")
        page = self.client.post(self.ecran, {"action": "piece", "genre": "donjon"})
        self.assertContains(page, "Ce type de pièce n’existe pas.")
        chambre = constat.pieces.get(nom="Chambre")
        self.client.post(self._page(chambre), {"action": "renommer", "nom": "  Chambre   des parents "})
        self.assertTrue(constat.pieces.filter(nom="Chambre des parents").exists())
        page = self.client.post(self._page(chambre), {"action": "renommer", "nom": "Chambre 2"})
        self.assertContains(page, "Une autre pièce porte déjà ce nom.")
        reponse = self.client.post(self._page(constat.pieces.get(nom="Chambre 2")), {"action": "dupliquer"})
        copie = constat.pieces.order_by("-pk").first()
        self.assertEqual(copie.nom, "Chambre")  # le nom libéré par le renommage
        self.assertRedirects(reponse, self._page(copie), fetch_redirect_response=False)
        self.client.post(self._page(copie), {"action": "retirer"})
        self.assertFalse(PieceConstat.objects.filter(pk=copie.pk).exists())
        page = self.client.get(self.ecran)
        self.assertContains(page, "Chambre des parents")
        self.assertContains(page, "À faire")

    def test_un_etat_se_dit_d_un_geste_et_ce_qui_cloche_demande_remarque_et_photo(self):
        constat = self._commencer()
        sejour = pieces_constat.ajouter(constat, "sejour")
        cuisine = pieces_constat.ajouter(constat, "cuisine")
        sol, volets = sejour.elements.get(nom="Sol"), sejour.elements.get(nom="Volets")
        chauffage = sejour.elements.get(nom="Chauffage et climatisation")
        page = self.client.get(self._page(sejour))
        self.assertContains(page, "Rien à signaler dans cette pièce")
        self.assertContains(page, "Très bon")
        self.assertContains(page, "Fonctionne")
        self.assertNotContains(page, "Neuf")
        # Un état qui n'existe pas dans l'échelle de l'élément : refusé.
        page = self.client.post(self._page(sejour), {"action": "regler", f"etat_{chauffage.pk}": "bon"})
        self.assertContains(page, "cet état n’existe pas")
        # « À reprendre » sans remarque : refusé, mais ce qui est coché est gardé.
        page = self.client.post(self._page(sejour), {"action": "regler", f"etat_{sol.pk}": "bon",
                                                     f"etat_{volets.pk}": "a_reprendre"})
        self.assertContains(page, "« Volets » : dites en quelques mots ce que vous voyez, et où.")
        self.assertEqual(ElementConstat.objects.get(pk=sol.pk).etat, "bon")
        self.assertEqual(_situation(sejour)[0], "remarque")
        reponse = self.client.post(self._page(sejour), {
            "action": "regler", f"etat_{volets.pk}": "a_reprendre", f"remarque_{volets.pk}": "Lame cassée, baie sud"})
        self.assertRedirects(reponse, self._page(cuisine), fetch_redirect_response=False)
        self.assertEqual(_situation(sejour)[0], "photo")
        self.assertIn("2 pièces à régler dans « Pièce par pièce »", [t for t, _ in constats.manques(constat)])
        # Avec un point à signaler, la pièce ne peut pas être « rien à signaler ».
        page = self.client.post(self._page(sejour), {"action": "rien"})
        self.assertContains(page, "Un élément est à signaler")
        self.client.post(self._page(sejour), {"action": "photo", "fichier": [self._photo(41)]})
        vue = constat.vues.get()
        self.assertEqual((vue.zone, vue.piece_id, vue.legende), ("sejour", sejour.pk, "Séjour"))
        self.assertEqual(_situation(sejour), ("signale", "1 point à signaler"))
        # La cuisine : rien à signaler, d'un geste ; dernière pièce, retour au constat.
        reponse = self.client.post(self._page(cuisine), {"action": "rien"})
        self.assertRedirects(reponse, self.ecran + "#pieces", fetch_redirect_response=False)
        self.assertEqual(_situation(cuisine)[0], "rien")
        self.assertEqual(pieces_constat.manques(constat), [])
        page = self.client.get(self.ecran)
        self.assertContains(page, "1 point à signaler · 1 photo")
        # Un enregistrement en cours de saisie ne refuse rien et répond sans recharger.
        four = cuisine.elements.get(nom="Hotte")
        reponse = self.client.post(self._page(cuisine), {"action": "brouillon", f"etat_{four.pk}": "hs"},
                                   headers={"X-Requested-With": "fetch"})
        self.assertEqual(reponse.json(), {"fait": True})
        cuisine.refresh_from_db()
        self.assertFalse(cuisine.rien)  # un élément en panne : la pièce n'est plus « rien à signaler »
        self.assertEqual(_situation(cuisine)[0], "remarque")

    def test_une_piece_pas_vue_s_ecrit_avec_son_motif(self):
        constat = self._commencer()
        combles = pieces_constat.ajouter(constat, "combles")
        page = self.client.post(self._page(combles), {"action": "non_vue", "motif": " "})
        self.assertContains(page, "Dites pourquoi")
        self.client.post(self._page(combles), {"action": "non_vue", "motif": "Pas de trappe"})
        self.assertEqual(_situation(combles), ("non_vue", "Pas pu la voir : Pas de trappe"))
        self.assertEqual(pieces_constat.manques(constat), [])
        self.client.post(self._page(combles), {"action": "vue"})
        self.assertEqual(_situation(combles)[0], "a_faire")

    def test_le_scelle_exige_les_pieces_reglees_et_les_protege(self):
        constat = self._complet()
        sejour = pieces_constat.ajouter(constat, "sejour")
        with self.assertRaises(ValidationError):
            constats.sceller(constat, self.titulaire)
        sol = sejour.elements.get(nom="Sol")
        pieces_constat.regler(constat, sejour.pk, {sol.pk: "usage"}, {sol.pk: "Rayures devant la baie"})
        constats.sceller(constat, self.titulaire)
        constat.refresh_from_db()
        self.assertTrue(constats.intact(constat))
        for geste in ({"action": "regler", f"etat_{sol.pk}": "tres_bon"}, {"action": "rien"}, {"action": "retirer"},
                      {"action": "renommer", "nom": "Salon"}, {"action": "dupliquer"},
                      {"action": "element", "nom": "Verrière"}, {"action": "photo", "fichier": [self._photo(77)]}):
            self.client.post(self._page(sejour), geste)
        self.assertEqual(ElementConstat.objects.get(pk=sol.pk).etat, "usage")
        self.assertEqual(constat.pieces.count(), 1)
        page = self.client.get(self._page(sejour))
        self.assertContains(page, "Rayures devant la baie")
        self.assertContains(page, "État d’usage")
        self.assertNotContains(page, "Rien à signaler dans cette pièce")
        self.assertContains(self.client.get(reverse("constat_ancien", args=[self.maison.pk, constat.pk]), follow=True),
                            "Pièce par pièce")
        # Un état changé en base après le scellé : l'empreinte ne correspond plus.
        ElementConstat.objects.filter(pk=sol.pk).update(etat="tres_bon")
        self.assertFalse(constats.intact(constat))

    def test_un_constat_sans_piece_garde_son_empreinte_d_avant(self):
        constat = self._complet()
        avant = constats._empreinte(constat)
        piece = pieces_constat.ajouter(constat, "wc")
        self.assertNotEqual(constats._empreinte(constat), avant)
        pieces_constat.retirer(constat, piece.pk)
        self.assertEqual(constats._empreinte(constat), avant)

    def test_la_piece_d_une_autre_maison_ne_s_ouvre_pas(self):
        constat = self._commencer()
        piece = pieces_constat.ajouter(constat, "sejour")
        self.assertEqual(self.client.get(reverse("constat_piece", args=[self.maison.pk + 999, piece.pk])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self._page(piece)).status_code, 302)


def _trace(largeur=400):
    import json
    return json.dumps([[[100 + i * largeur // 20, 200 + (i % 3) * 20] for i in range(20)]])


class CompteursClesSignatures(_Socle):
    def _scelle(self):
        constat = self._complet()
        constats.sceller(constat, self.titulaire)
        constat.refresh_from_db()
        return constat

    def test_les_compteurs_et_les_cles_se_notent_ligne_par_ligne(self):
        constat = self._complet()
        self.client.post(self.ecran, {"action": "releve", "genre": "electricite"})
        self.client.post(self.ecran, {"action": "releve", "genre": "electricite", "emplacement": "Coffret au portail",
                                      "numero": "09 123 456 789 012", "index": "45 210", "index2": "12 004"})
        releve = constat.releves.get()
        self.assertEqual((releve.emplacement, releve.index, releve.index2), ("Coffret au portail", "45 210", "12 004"))
        self.client.post(self.ecran, {"action": "releve", "genre": "eau", "index": "1 204", "index2": "9"})
        self.assertEqual(constat.releves.get(genre="eau").index2, "")  # l'eau n'a qu'un index
        self.assertContains(self.client.post(self.ecran, {"action": "releve", "genre": "vapeur"}), "Choisissez le compteur.")
        page = self.client.post(self.ecran, {"action": "cles", "acces": "Portail code 4589", "genre": "cle", "nombre": "2", "confiees": "1"})
        self.assertContains(page, "N’écrivez jamais un code ici")
        page = self.client.post(self.ecran, {"action": "cles", "acces": "Portail", "genre": "telecommande", "nombre": "2", "confiees": "3"})
        self.assertContains(page, "plus qu’il n’en existe")
        self.client.post(self.ecran, {"action": "cles", "acces": "Portail", "genre": "telecommande", "nombre": "2", "confiees": "1"})
        page = self.client.get(self.ecran)
        self.assertContains(page, "2 télécommandes")
        self.assertContains(page, "dont 1 confiée à l’agence")
        self.assertContains(page, "45 210 kWh")
        avant = constats._empreinte(constat)
        self.client.post(self.ecran, {"action": "cles_retirer", "cle": constat.trousseau.get().pk})
        self.assertFalse(constat.trousseau.exists())
        self.assertNotEqual(constats._empreinte(constat), avant)
        constats.sceller(constat, self.titulaire)
        self.client.post(self.ecran, {"action": "releve", "genre": "gaz"})
        self.assertEqual(constat.releves.count(), 2)  # scellé : plus rien ne s'ajoute

    def test_une_signature_se_trace_sur_un_constat_scelle_et_garde_son_empreinte(self):
        constat = self._complet()
        page = self.client.post(self.ecran, {"action": "signer", "role": "vendeur", "nom": "Paul Castel", "trace": _trace()})
        self.assertContains(page, "Scellez d’abord le constat")
        constats.sceller(constat, self.titulaire)
        constat.refresh_from_db()
        for trace, refus in (("", "Signez dans le cadre"), ("[[[1,2]]]", "trop courte"), (_trace(40).replace("200", "2000"), "Signez dans le cadre"),
                             ('[[["a",2]]]', "Signez dans le cadre"), ("[" * 5000, "Signez dans le cadre")):
            page = self.client.post(self.ecran, {"action": "signer", "role": "vendeur", "nom": "Paul Castel", "trace": trace})
            self.assertContains(page, refus)
        page = self.client.post(self.ecran, {"action": "signer", "role": "acquereur", "nom": "Marc Jourdan", "trace": _trace()})
        self.assertContains(page, "L’acquéreur signe le constat fait avant l’acte")
        reponse = self.client.post(self.ecran, {"action": "signer", "role": "vendeur", "nom": "Paul Castel", "trace": _trace()})
        self.assertRedirects(reponse, self.ecran + "#signatures", fetch_redirect_response=False)
        page = self.client.post(self.ecran, {"action": "signer", "role": "vendeur", "nom": "paul castel", "trace": _trace()})
        self.assertContains(page, "a déjà signé ce constat")
        signature = constat.signatures.get()
        self.assertEqual(signature.empreinte, constat.empreinte)
        ligne = releves_constat.signatures(constat)[0]
        self.assertTrue(ligne["intacte"])
        self.assertTrue(ligne["chemin"].startswith("M100 200 L120 220"))
        self.assertTrue(constats.intact(constat))  # signer ne touche pas au scellé
        page = self.client.get(reverse("constat_preuve", args=[self.maison.pk, constat.pk]))
        self.assertContains(page, "Paul Castel")
        self.assertContains(page, "Ce n’est pas une signature électronique certifiée")
        # Un tracé modifié en base se voit.
        SignatureConstat.objects.filter(pk=signature.pk).update(nom="Paul Castellan")
        self.assertFalse(releves_constat.signatures(constat)[0]["intacte"])
        # Elle s'efface dans les dix minutes, pas après.
        from datetime import timedelta
        from django.utils import timezone
        with self.assertRaises(ValidationError):
            releves_constat.effacer_une_signature(constat, self.titulaire, signature.pk, timezone.now() + timedelta(minutes=11))
        self.client.post(self.ecran, {"action": "signature_effacer", "signature": signature.pk})
        self.assertFalse(constat.signatures.exists())

    def test_le_passage_d_avant_l_acte_repart_des_pieces_et_dit_ce_qui_a_change(self):
        constat = self._complet()
        sejour, cuisine = pieces_constat.ajouter(constat, "sejour"), pieces_constat.ajouter(constat, "cuisine")
        sol = sejour.elements.get(nom="Sol")
        pieces_constat.regler(constat, sejour.pk, {sol.pk: "bon"})
        pieces_constat.regler(constat, cuisine.pk, rien=True)
        releves_constat.relever(constat, "eau", "Regard devant le portail", "D12", "1 204")
        releves_constat.ajouter_des_cles(constat, "Porte d’entrée", "cle", 3, 1)
        constats.sceller(constat, self.titulaire)
        with self.assertRaises(ValidationError):
            releves_constat.inchangees(Constat.objects.get(pk=constat.pk))
        self.client.post(self.ecran, {"action": "nouveau"})
        suite = constats.courant(self.maison)
        self.assertEqual(list(suite.pieces.values_list("nom", flat=True)), ["Séjour", "Cuisine"])
        self.assertEqual(suite.releves.get().index, "")  # le compteur est repris, pas son index
        self.assertEqual(suite.trousseau.get().confiees, 1)
        self.client.post(self.ecran, {"action": "moment", "avant_l_acte": "oui"})
        suite.refresh_from_db()
        self.assertIn("Index à lire : eau", [t for t, _ in constats.manques(suite)])
        page = self.client.get(self.ecran)
        self.assertContains(page, "Rien n’a changé dans les pièces")
        nouveau_sejour = suite.pieces.get(nom="Séjour")
        nouveau_sol = nouveau_sejour.elements.get(nom="Sol")
        self.assertContains(self.client.get(reverse("constat_piece", args=[self.maison.pk, nouveau_sejour.pk])), "Rien n’a changé depuis le")
        self.client.post(reverse("constat_piece", args=[self.maison.pk, nouveau_sejour.pk]), {
            "action": "regler", f"etat_{nouveau_sol.pk}": "a_reprendre", f"remarque_{nouveau_sol.pk}": "Tache devant la cheminée"})
        self.client.post(reverse("constat_piece", args=[self.maison.pk, nouveau_sejour.pk]), {"action": "photo", "fichier": [self._photo(91)]})
        self.client.post(self.ecran, {"action": "pieces_inchangees"})
        self.assertTrue(suite.pieces.get(nom="Cuisine").inchangee)
        self.assertFalse(suite.pieces.get(nom="Séjour").inchangee)
        self.client.post(self.ecran, {"action": "releve", "genre": "eau", "emplacement": "Regard devant le portail", "index": "1 310"})
        self.assertEqual(releves_constat.ecarts(suite), [("Séjour", "Sol", "Bon état", "À reprendre", "Tache devant la cheminée")])
        self.assertEqual(releves_constat.consommations(suite)[0]["avant"], "1 204")
        self.assertEqual(constats.manques(suite), [])
        constats.sceller(suite, self.titulaire)
        suite.refresh_from_db()
        self.client.post(self.ecran, {"action": "signer", "role": "acquereur", "nom": "Marc Jourdan", "trace": _trace()})
        self.assertEqual(suite.signatures.get().role, "acquereur")
        page = self.client.get(reverse("constat_preuve", args=[self.maison.pk, suite.pk]))
        self.assertContains(page, "Ce qui a changé depuis le constat du")
        self.assertContains(page, "Tache devant la cheminée")
        self.assertContains(page, "Rien n’a changé depuis le constat précédent.")
        self.assertContains(page, "1 310 m³")

    def test_une_photo_deja_deposee_par_zone_se_rattache_a_la_piece(self):
        constat = self._commencer()
        constats.ajouter(constat, self.titulaire, "cuisine", [self._photo(5)])
        cuisine = pieces_constat.ajouter(constat, "cuisine")
        self.client.post(reverse("constat_piece", args=[self.maison.pk, cuisine.pk]), {"action": "photo", "fichier": [self._photo(5)]})
        self.assertEqual(constat.vues.count(), 1)
        self.assertEqual(constat.vues.get().piece_id, cuisine.pk)
        page = self.client.post(reverse("constat_piece", args=[self.maison.pk, cuisine.pk]), {"action": "photo", "fichier": [self._photo(5)]})
        self.assertContains(page, "Ces photos sont déjà dans le constat.")
