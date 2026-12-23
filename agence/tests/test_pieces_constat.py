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
        chauffage = sejour.elements.get(nom="Chauffage")
        page = self.client.get(self._page(sejour))
        self.assertContains(page, "Rien de visible à signaler")
        self.assertContains(page, "Très bon")
        self.assertContains(page, "Marche")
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
        self.assertNotContains(page, "Rien de visible à signaler")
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
        self.assertContains(page, "L’acquéreur signe le constat fait avant le compromis ou avant l’acte")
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
        self.assertContains(page, "ce n’est pas une signature électronique certifiée")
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
        self.client.post(self.ecran, {"action": "nouveau"})
        suite = constats.courant(self.maison)
        self.assertEqual(list(suite.pieces.values_list("nom", flat=True)), ["Séjour", "Cuisine"])
        self.assertEqual(suite.releves.get().index, "")  # le compteur est repris, pas son index
        self.assertEqual(suite.trousseau.get().confiees, 1)
        self.client.post(self.ecran, {"action": "moment", "moment": "acte"})
        suite.refresh_from_db()
        self.assertIn("Index à lire : eau", [t for t, _ in constats.manques(suite)])
        nouveau_sejour = suite.pieces.get(nom="Séjour")
        nouveau_sol = nouveau_sejour.elements.get(nom="Sol")
        self.assertContains(self.client.get(reverse("constat_piece", args=[self.maison.pk, nouveau_sejour.pk])), "Rien n’a changé depuis le")
        self.client.post(reverse("constat_piece", args=[self.maison.pk, nouveau_sejour.pk]), {
            "action": "regler", f"etat_{nouveau_sol.pk}": "a_reprendre", f"remarque_{nouveau_sol.pk}": "Tache devant la cheminée"})
        self.client.post(reverse("constat_piece", args=[self.maison.pk, nouveau_sejour.pk]), {"action": "photo", "fichier": [self._photo(91)]})
        cuisine2 = suite.pieces.get(nom="Cuisine")
        page = self.client.post(reverse("constat_piece", args=[self.maison.pk, cuisine2.pk]), {"action": "inchangee"})
        self.assertContains(page, "prenez une photo de la pièce aujourd’hui")
        self.client.post(reverse("constat_piece", args=[self.maison.pk, cuisine2.pk]), {"action": "photo", "fichier": [self._photo(92)]})
        self.client.post(reverse("constat_piece", args=[self.maison.pk, cuisine2.pk]), {"action": "inchangee"})
        self.assertTrue(suite.pieces.get(nom="Cuisine").inchangee)
        self.assertFalse(suite.pieces.get(nom="Séjour").inchangee)
        self.client.post(self.ecran, {"action": "releve", "genre": "eau", "emplacement": "Regard devant le portail", "index": "1 310"})
        self.assertEqual(releves_constat.ecarts(suite), [("Séjour", "Sol", "Bon état", "Abîmé, à signaler", "Tache devant la cheminée")])
        self.assertEqual(releves_constat.consommations(suite)[0]["avant"], "1 204")
        self.assertEqual(constats.manques(suite), [])
        constats.sceller(suite, self.titulaire)
        suite.refresh_from_db()
        self.client.post(self.ecran, {"action": "signer", "role": "acquereur", "nom": "Marc Jourdan", "trace": _trace()})
        self.assertEqual(suite.signatures.get().role, "acquereur")
        page = self.client.get(reverse("constat_preuve", args=[self.maison.pk, suite.pk]))
        self.assertContains(page, "Ce qui a changé depuis le constat du")
        self.assertContains(page, "Tache devant la cheminée")
        self.assertContains(page, "rien de visible n’a changé")
        self.assertContains(page, "Les équipements n’ont pas été remis en marche")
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


class CorrectionsDuContradicteur(_Socle):
    def _suite(self):
        constat = self._complet()
        self.sejour, self.cuisine = pieces_constat.ajouter(constat, "sejour"), pieces_constat.ajouter(constat, "cuisine")
        volets = self.sejour.elements.get(nom="Volets")
        pieces_constat.regler(constat, self.sejour.pk, {volets.pk: "a_reprendre"}, {volets.pk: "Lame cassée"})
        pieces_constat.photographier(constat, self.titulaire, self.sejour.pk, [self._photo(60)])
        pieces_constat.regler(constat, self.cuisine.pk, rien=True)
        constats.sceller(constat, self.titulaire)
        self.client.post(self.ecran, {"action": "nouveau"})
        return constats.courant(self.maison)

    def _page(self, piece):
        return reverse("constat_piece", args=[self.maison.pk, piece.pk])

    def test_rien_n_a_change_ne_masque_jamais_un_etat_coche(self):
        suite = self._suite()
        sejour = suite.pieces.get(nom="Séjour")
        sol = sejour.elements.get(nom="Sol")
        self.client.post(self._page(sejour), {"action": "photo", "fichier": [self._photo(61)]})
        # Sans script, le bouton du bas vaut « inchangée » : ce qui est coché l'emporte.
        self.client.post(self._page(sejour), {"action": "inchangee", f"etat_{sol.pk}": "a_reprendre", f"remarque_{sol.pk}": "Tache"})
        sejour.refresh_from_db()
        self.assertFalse(sejour.inchangee)
        self.assertEqual(sol.__class__.objects.get(pk=sol.pk).etat, "a_reprendre")
        with self.assertRaises(ValidationError):
            releves_constat.inchangee(suite, sejour.pk)  # des éléments sont décrits

    def test_la_comparaison_suit_la_piece_meme_renommee_et_dit_tout_ce_qui_bouge(self):
        suite = self._suite()
        sejour, cuisine = suite.pieces.get(nom="Séjour"), suite.pieces.get(nom="Cuisine")
        with self.assertRaisesMessage(ValidationError, "elle garde son nom"):  # un défaut connu y est attaché
            pieces_constat.renommer(suite, sejour.pk, "Salon")
        pieces_constat.renommer(suite, cuisine.pk, "Cuisine ouverte")
        volets = sejour.elements.get(nom="Volets")
        sol = sejour.elements.get(nom="Sol")
        # Sans réponse du jour sur le volet, rien ne s'écrit « plus signalé » : la pièce attend sa réponse.
        pieces_constat.regler(suite, sejour.pk, {sol.pk: "bon"})
        self.assertEqual([e for e in releves_constat.ecarts(suite) if e[1] == "Volets"], [])
        self.assertEqual(pieces_constat.situation(suite.pieces.get(pk=sejour.pk)), ("technique", "Reste à dire : volets"))
        with self.assertRaises(ValidationError):
            pieces_constat.regler(suite, sejour.pk, {sol.pk: "bon"}, rien=True)
        # Réparé : l'agent le dit, et l'écart s'écrit avec l'état du jour.
        with self.assertRaisesMessage(ValidationError, "dites ce qui a été fait"):
            pieces_constat.regler(suite, sejour.pk, {sol.pk: "bon", volets.pk: "bon"})
        pieces_constat.regler(suite, sejour.pk, {sol.pk: "bon", volets.pk: "bon"}, {volets.pk: "Lame remplacée"})
        self.assertEqual(releves_constat.ecarts(suite)[0], ("Séjour", "Volets", "Abîmé, à signaler", "Bon état", "Lame remplacée"))
        self.assertEqual(len([e for e in releves_constat.ecarts(suite) if e[1] == "Sol"]), 0)
        pieces_constat.retirer(suite, cuisine.pk)
        self.assertIn(("Cuisine", "", "Dans la liste", "Retirée de la liste ce jour", ""), releves_constat.ecarts(suite))
        # Une pièce neuve qui prend le nom d'une ancienne n'est pas « la même » : rien à quoi la dire inchangée.
        neuve = pieces_constat.ajouter(suite, "cuisine")
        self.assertEqual(neuve.nom, "Cuisine")
        pieces_constat.photographier(suite, self.titulaire, neuve.pk, [self._photo(62)])
        with self.assertRaises(ValidationError):
            releves_constat.inchangee(suite, neuve.pk)

    def test_une_piece_decrite_ne_se_dit_pas_non_vue_et_un_etat_decoche_s_efface(self):
        constat = self._commencer()
        sejour = pieces_constat.ajouter(constat, "sejour")
        sol = sejour.elements.get(nom="Sol")
        self.client.post(self._page(sejour), {"action": "brouillon", f"etat_{sol.pk}": "a_reprendre"}, headers={"X-Requested-With": "fetch"})
        page = self.client.post(self._page(sejour), {"action": "non_vue", "motif": "Fermée"})
        self.assertContains(page, "la pièce a donc été vue")
        self.client.post(self._page(sejour), {"action": "brouillon", f"etat_{sol.pk}": ""}, headers={"X-Requested-With": "fetch"})
        self.assertEqual(sol.__class__.objects.get(pk=sol.pk).etat, "")
        self.assertContains(self.client.get(self._page(sejour)), f'<input type="hidden" name="etat_{sol.pk}" value="">')

    def test_toiture_et_chaufferie_demandent_une_reponse_par_point_technique(self):
        constat = self._commencer()
        toit = pieces_constat.ajouter(constat, "facades")
        page = self.client.get(self._page(toit))
        self.assertNotContains(page, 'name="action" value="rien"')
        self.assertContains(page, "chaque point technique et chaque équipement reçoit une réponse")
        page = self.client.post(self._page(toit), {"action": "rien"})
        self.assertContains(page, "Ici, un geste ne suffit pas")
        enduit = toit.elements.get(nom="Enduit")
        pieces_constat.regler(constat, toit.pk, {enduit.pk: "bon"})
        self.assertEqual(_situation(toit)[0], "technique")
        pieces_constat.regler(constat, toit.pk, {e.pk: "rien" for e in toit.elements.filter(echelle="technique")})
        self.assertEqual(_situation(toit)[0], "dite")
        # Un point signalé, avec remarque et photo, ne dispense pas de répondre aux autres.
        piscine = pieces_constat.ajouter(constat, "piscine")
        pompe = piscine.elements.get(nom="Filtration et pompe")
        pieces_constat.regler(constat, piscine.pk, {pompe.pk: "hs"}, {pompe.pk: "Ne démarre pas"})
        pieces_constat.photographier(constat, self.titulaire, piscine.pk, [self._photo(70)])
        self.assertEqual(_situation(piscine)[0], "technique")
        pieces_constat.regler(constat, piscine.pk, {e.pk: "absent" for e in piscine.elements.exclude(echelle="visible").exclude(pk=pompe.pk)})
        self.assertEqual(_situation(piscine), ("signale", "1 point à signaler"))
        # « Il n'y en a pas » ne s'imprime pas.
        ligne = [l for l in pieces_constat.pieces(constat) if l["piece"].pk == piscine.pk][0]
        self.assertEqual([e.nom for e in ligne["decrits"]], ["Filtration et pompe"])

    def test_selon_le_vendeur_demande_ce_qu_il_dit_et_la_reserve_s_imprime(self):
        constat = self._complet()
        local = pieces_constat.ajouter(constat, "sejour")
        chauffage = local.elements.get(nom="Chauffage")
        with self.assertRaises(ValidationError):
            pieces_constat.regler(constat, local.pk, {chauffage.pk: "declare"})
        pieces_constat.regler(constat, local.pk, {chauffage.pk: "declare"}, {chauffage.pk: "Chaudière révisée en 2025"})
        page = self.client.post(self.ecran, {"action": "releve", "genre": "eau", "emplacement": "Regard, code 4589"})
        self.assertContains(page, "N’écrivez jamais un code ici")
        constats.sceller(constat, self.titulaire)
        self.client.post(self.ecran, {"action": "signer", "role": "vendeur", "nom": "Paul Castel", "trace": _trace(),
                                      "reserve": "Le portail est en cours de réparation."})
        page = self.client.get(reverse("constat_preuve", args=[self.maison.pk, constat.pk]))
        self.assertContains(page, "Chaudière révisée en 2025")
        self.assertContains(page, "Le portail est en cours de réparation.")
        self.assertTrue(releves_constat.signatures(Constat.objects.get(pk=constat.pk))[0]["intacte"])
        SignatureConstat.objects.update(reserve="Aucune")
        self.assertFalse(releves_constat.signatures(Constat.objects.get(pk=constat.pk))[0]["intacte"])

    def test_une_piece_inchangee_garde_ses_defauts_dans_le_rapport_et_sa_photo_du_jour(self):
        suite = self._suite()
        sejour = suite.pieces.get(nom="Séjour")
        page_sejour = self._page(sejour)
        # La photo du constat précédent, redéposée, ne vaut pas photo du jour.
        self.client.post(page_sejour, {"action": "photo", "fichier": [self._photo(60)]})
        page = self.client.post(page_sejour, {"action": "inchangee", "note": "Vu avec M. Castel"})
        self.assertContains(page, "prenez une photo de la pièce aujourd’hui")
        self.client.post(page_sejour, {"action": "photo", "fichier": [self._photo(63)]})
        self.client.post(page_sejour, {"action": "inchangee", "note": "Vu avec M. Castel"})
        sejour.refresh_from_db()
        self.assertTrue(sejour.inchangee)
        self.assertEqual(sejour.note, "Vu avec M. Castel")  # la note tapée part avec le geste
        # Le défaut relevé au mandat reste écrit, daté, dans la synthèse du second constat.
        bref = releves_constat.synthese(suite)["signales"]
        self.assertEqual([(b[0], b[1], b[2], b[3]) for b in bref], [("Séjour", "Volets", "Abîmé, à signaler", "Lame cassée")])
        self.assertIsNotNone(bref[0][4])
        # La photo du jour retirée : la pièce n'est plus réglée.
        constats.retirer(suite, self.titulaire, suite.vues.get(empreinte=suite.vues.order_by("-pk").first().empreinte).pk)
        self.assertEqual(_situation(sejour), ("photo", "Une photo du jour manque"))
        self.assertIn("2 pièces à régler dans « Pièce par pièce »", [t for t, _ in constats.manques(suite)])

    def test_un_etat_dit_dans_une_piece_pas_vue_leve_le_motif_et_avant_l_acte_la_chaufferie_se_redecrit(self):
        constat = self._complet()
        chambre = pieces_constat.ajouter(constat, "chambre")
        local = pieces_constat.ajouter(constat, "local_technique")
        pieces_constat.regler(constat, local.pk, {e.pk: "absent" for e in local.elements.all()})
        pieces_constat.regler(constat, chambre.pk, non_vue="Fermée", strict=False)
        sol = chambre.elements.get(nom="Sol")
        self.client.post(self._page(chambre), {"action": "brouillon", f"etat_{sol.pk}": "a_reprendre"}, headers={"X-Requested-With": "fetch"})
        chambre.refresh_from_db()
        self.assertEqual(chambre.non_vue, "")
        self.assertEqual(_situation(chambre)[0], "remarque")
        pieces_constat.regler(constat, chambre.pk, {sol.pk: "bon"})
        constats.sceller(constat, self.titulaire)
        self.client.post(self.ecran, {"action": "nouveau"})
        suite = constats.courant(self.maison)
        self.assertEqual(suite.moment, "")  # le moment se dit, il ne se devine pas
        self.client.post(self.ecran, {"action": "moment", "moment": "acte"})
        suite.refresh_from_db()
        local2 = suite.pieces.get(nom="Chaufferie")
        pieces_constat.photographier(suite, self.titulaire, local2.pk, [self._photo(71)])
        with self.assertRaises(ValidationError):
            releves_constat.inchangee(suite, local2.pk)
        self.assertNotContains(self.client.get(self._page(local2)), 'value="inchangee"')
        # Avant l'acte, un index sans chiffre ne vaut pas relevé.
        releves_constat.relever(suite, "eau", index="?")
        self.assertIn("Index à lire : eau", [t for t, _ in constats.manques(suite)])

    def test_un_defaut_deja_signale_se_reprend_d_un_geste(self):
        suite = self._suite()
        sejour = suite.pieces.get(nom="Séjour")
        volets = sejour.elements.get(nom="Volets")
        page = self.client.get(self._page(sejour))
        self.assertContains(page, f'name="toujours" value="{volets.pk}"')
        self.client.post(self._page(sejour), {"toujours": volets.pk, "action": "brouillon"})
        volets.refresh_from_db()
        self.assertEqual((volets.etat, volets.remarque), ("a_reprendre", "Lame cassée"))
        self.assertNotContains(self.client.get(self._page(sejour)), 'name="toujours"')
        self.assertEqual([e for e in releves_constat.ecarts(suite) if e[1] == "Volets"], [])
        # Sur un élément qui n'était pas signalé, le geste est refusé.
        sol = sejour.elements.get(nom="Sol")
        self.client.post(self._page(sejour), {"toujours": sol.pk, "action": "brouillon"})
        self.assertEqual(sol.__class__.objects.get(pk=sol.pk).etat, "")

    def test_une_remarque_seule_compte_comme_une_description(self):
        suite = self._suite()
        cuisine = suite.pieces.get(nom="Cuisine")
        sol = cuisine.elements.get(nom="Sol")
        pieces_constat.photographier(suite, self.titulaire, cuisine.pk, [self._photo(63)])
        releves_constat.inchangee(suite, cuisine.pk)
        pieces_constat.regler(suite, cuisine.pk, {}, {sol.pk: "Carreau fendu sous la fenêtre"}, strict=False)
        cuisine.refresh_from_db()
        self.assertFalse(cuisine.inchangee)  # la remarque tapée ne peut pas disparaître derrière « inchangée »
        with self.assertRaises(ValidationError):
            pieces_constat.regler(suite, cuisine.pk, {}, {sol.pk: "Carreau fendu sous la fenêtre"}, non_vue="Fermée")
        ligne = next(l for l in releves_constat.pieces(suite) if l["piece"].pk == cuisine.pk)
        self.assertEqual(ligne["situation"], "dite")

    def test_un_element_ajoute_leve_inchangee(self):
        suite = self._suite()
        cuisine = suite.pieces.get(nom="Cuisine")
        pieces_constat.photographier(suite, self.titulaire, cuisine.pk, [self._photo(64)])
        releves_constat.inchangee(suite, cuisine.pk)
        pieces_constat.ajouter_un_element(suite, cuisine.pk, "Verrière")
        cuisine.refresh_from_db()
        self.assertFalse(cuisine.inchangee)

    def test_avant_l_acte_les_pieces_exigeantes_se_redecrivent(self):
        constat = self._complet()
        chaufferie = pieces_constat.ajouter(constat, "local_technique")
        etats = {e.pk: pieces_constat.ECHELLES[e.echelle][0][0] for e in chaufferie.elements.all()}
        pieces_constat.regler(constat, chaufferie.pk, etats)
        pieces_constat.photographier(constat, self.titulaire, chaufferie.pk, [self._photo(65)])
        constats.sceller(constat, self.titulaire)
        self.client.post(self.ecran, {"action": "nouveau"})
        suite = constats.courant(self.maison)
        piece = suite.pieces.get(reprise_de=chaufferie)
        self.assertTrue(pieces_constat.exigeante(piece))
        # Un constat suivant fait de vieilles données : « inchangée » posée avant de dire « avant l'acte ».
        piece.inchangee = True
        piece.save(update_fields=["inchangee"])
        suite.moment = "acte"
        self.assertEqual(pieces_constat.situation(piece, acte=True)[1], "À décrire de nouveau avant l’acte")
        releves_constat.dire_le_moment(suite, "acte")
        piece.refresh_from_db()
        self.assertFalse(piece.inchangee)

    def test_les_declarations_se_disent_partout_et_sans_il_n_y_en_a_pas(self):
        constat = self._commencer()
        jardin = pieces_constat.ajouter(constat, "jardin")
        declaration = jardin.elements.filter(echelle=pieces_constat.DECLARATION).first()
        self.assertIsNotNone(declaration)
        self.assertNotIn("absent", [c for c, _ in pieces_constat.ECHELLES[pieces_constat.DECLARATION]])
        autres = {e.pk: pieces_constat.ECHELLES[e.echelle][0][0] for e in jardin.elements.exclude(pk=declaration.pk)}
        pieces_constat.regler(constat, jardin.pk, autres)
        self.assertEqual(pieces_constat.situation(constat.pieces.get(pk=jardin.pk))[0], "technique")
        with self.assertRaisesMessage(ValidationError, "écrivez ce que dit le vendeur"):
            pieces_constat.regler(constat, jardin.pk, {**autres, declaration.pk: "declare"})
        self.assertIn("assainissement", pieces_constat.MAISON_TYPE)

    def test_avant_l_acte_une_cuve_se_lit_en_mots_et_un_compteur_en_chiffres(self):
        suite = self._suite()
        releves_constat.dire_le_moment(suite, "acte")
        releves_constat.relever(suite, "cuve", index="Aux trois quarts")
        releves_constat.relever(suite, "eau", index="illisible")
        suite.refresh_from_db()
        self.assertEqual(releves_constat.manques(suite), [("Index à lire : eau", "compteurs")])

    def test_un_defaut_connu_ne_s_efface_ni_par_pas_vue_ni_par_retrait(self):
        suite = self._suite()
        sejour = suite.pieces.get(nom="Séjour")
        with self.assertRaisesMessage(ValidationError, "ne se retire pas"):
            pieces_constat.retirer(suite, sejour.pk)
        copie = pieces_constat.dupliquer(suite, sejour.pk)
        with self.assertRaises(ValidationError):
            pieces_constat.retirer(suite, sejour.pk)
        pieces_constat.retirer(suite, copie.pk)
        # Pas vue au deuxième constat, puis « rien à signaler » d'un geste au troisième : refusé, le volet attend.
        pieces_constat.regler(suite, sejour.pk, non_vue="Fermé à clé", strict=False)
        releves_constat.dire_le_moment(suite, "suivi")
        for piece in suite.pieces.exclude(pk=sejour.pk):
            if piece.reprise_de_id and not pieces_constat.exigeante(piece):
                pieces_constat.photographier(suite, self.titulaire, piece.pk, [self._photo(70 + piece.pk)])
                releves_constat.inchangee(suite, piece.pk)
        suite.refresh_from_db()
        self.assertEqual(constats.manques(suite), [])
        constats.sceller(suite, self.titulaire)
        self.client.post(self.ecran, {"action": "nouveau"})
        troisieme = constats.courant(self.maison)
        sejour3 = troisieme.pieces.get(nom="Séjour")
        with self.assertRaises(ValidationError):
            pieces_constat.regler(troisieme, sejour3.pk, rien=True)
        volets = sejour3.elements.get(nom="Volets")
        self.assertContains(self.client.get(self._page(sejour3)), f'name="toujours" value="{volets.pk}"')
        pieces_constat.regler(troisieme, sejour3.pk, {volets.pk: "a_reprendre"}, {volets.pk: "Lame toujours cassée"})
        ligne = [e for e in releves_constat.ecarts(troisieme) if e[1] == "Volets"]
        self.assertEqual(ligne, [])  # même état qu'au dernier vrai relevé : pas un écart
        sol = sejour3.elements.get(nom="Sol")
        pieces_constat.regler(troisieme, sejour3.pk, {sol.pk: "a_reprendre"}, {sol.pk: "Tache"})
        self.assertIn(("Séjour", "Sol", "Pas vue au constat précédent", "Abîmé, à signaler", "Tache"), releves_constat.ecarts(troisieme))

    def test_le_moment_d_un_constat_suivant_se_dit_avant_de_sceller(self):
        suite = self._suite()
        self.assertIn(("Dire à quel moment ce constat est fait", "moment"), constats.manques(suite))
        page = self.client.get(self.ecran)
        self.assertNotContains(page, 'checked required')
        self.client.post(self.ecran, {"action": "moment", "moment": "acte"})
        suite.refresh_from_db()
        self.assertNotIn(("Dire à quel moment ce constat est fait", "moment"), constats.manques(suite))

    def _clore(self, suite, sauf=()):
        """Règle les autres pièces reprises et scelle : pour arriver au constat d'après."""
        releves_constat.dire_le_moment(suite, "suivi")
        for piece in suite.pieces.all():
            if piece.pk not in sauf and piece.reprise_de_id and not pieces_constat.exigeante(piece):
                pieces_constat.photographier(suite, self.titulaire, piece.pk, [self._photo(80 + piece.pk)])
                releves_constat.inchangee(suite, piece.pk)
        suite.refresh_from_db()
        self.assertEqual(constats.manques(suite), [])
        constats.sceller(suite, self.titulaire)
        self.client.post(self.ecran, {"action": "nouveau"})
        return constats.courant(self.maison)

    def test_un_defaut_repare_sans_un_mot_ne_se_scelle_pas_meme_par_l_ecran(self):
        suite = self._suite()
        sejour = suite.pieces.get(nom="Séjour")
        volets = sejour.elements.get(nom="Volets")
        # L'enregistrement discret garde « bon » sans remarque : c'est le scellé qui l'arrête.
        self.client.post(self._page(sejour), {"action": "brouillon", f"etat_{volets.pk}": "bon"}, headers={"X-Requested-With": "fetch"})
        self.assertEqual(volets.__class__.objects.get(pk=volets.pk).etat, "bon")
        page = self.client.post(self._page(sejour), {"action": "regler", f"etat_{volets.pk}": "bon"}, follow=True)
        self.assertContains(page, "dites ce qui a été fait")
        self.assertContains(self.client.get(self._page(sejour)), "Ce qui a été fait, et par qui")
        self.assertEqual(pieces_constat.situation(suite.pieces.get(pk=sejour.pk)), ("remarque", "Dire ce qui a été fait : volets"))
        releves_constat.dire_le_moment(suite, "suivi")
        suite.refresh_from_db()
        self.assertTrue(constats.manques(suite))
        with self.assertRaises(ValidationError):
            constats.sceller(suite, self.titulaire)
        self.client.post(self._page(sejour), {"action": "brouillon", f"etat_{volets.pk}": "bon", f"remarque_{volets.pk}": "Lame remplacée par le vendeur"},
                         headers={"X-Requested-With": "fetch"})
        self.assertEqual(pieces_constat.situation(suite.pieces.get(pk=sejour.pk))[0], "dite")

    def test_un_defaut_connu_survit_a_non_vu_sur_l_element_et_s_imprime_quand_on_ne_le_revoit_pas(self):
        suite = self._suite()
        sejour = suite.pieces.get(nom="Séjour")
        volets = sejour.elements.get(nom="Volets")
        pieces_constat.regler(suite, sejour.pk, {volets.pk: "non_vu"}, {volets.pk: "Volets fermés, pièce occupée"})
        ligne = next(l for l in releves_constat.pieces(suite) if l["piece"].pk == sejour.pk)
        self.assertEqual([(e.nom, e.remarque) for e in ligne["connus"]], [("Volets", "Lame cassée")])
        self.assertIn("Volets", [s[1] for s in releves_constat.synthese(suite)["signales"]])
        troisieme = self._clore(suite, sauf=(sejour.pk,))
        sejour3 = troisieme.pieces.get(nom="Séjour")
        with self.assertRaises(ValidationError):  # « rien à signaler » d'un geste : le volet attend toujours
            pieces_constat.regler(troisieme, sejour3.pk, rien=True)
        volets3 = sejour3.elements.get(nom="Volets")
        self.client.post(self._page(sejour3), {"toujours": volets3.pk, "action": "brouillon"})
        volets3.refresh_from_db()
        self.assertEqual((volets3.etat, volets3.remarque), ("a_reprendre", "Lame cassée"))
        # Inchangée au troisième : le rapport garde le volet, daté de son premier relevé.
        volets3.etat = volets3.remarque = ""
        volets3.save()
        pieces_constat.photographier(troisieme, self.titulaire, sejour3.pk, [self._photo(99)])
        releves_constat.inchangee(troisieme, sejour3.pk)
        ligne = next(l for l in releves_constat.pieces(troisieme) if l["piece"].pk == sejour3.pk)
        self.assertEqual([e.nom for e in ligne["connus"]], ["Volets"])
        self.assertEqual(ligne["situation"], "inchangee_signale")

    def test_une_piece_pas_vue_garde_ses_defauts_connus_dans_le_rapport(self):
        suite = self._suite()
        sejour = suite.pieces.get(nom="Séjour")
        pieces_constat.regler(suite, sejour.pk, non_vue="Fermé à clé", strict=False)
        en_bref = releves_constat.synthese(suite)
        self.assertEqual([(s[0], s[1], s[3]) for s in en_bref["signales"]], [("Séjour", "Volets", "Lame cassée")])
        self._clore(suite, sauf=(sejour.pk,))
        page = self.client.get(reverse("constat_preuve", args=[self.maison.pk, suite.pk]))
        self.assertContains(page, "Déjà signalé, pas revu ce jour")
        self.assertContains(page, "Lame cassée")

    def test_le_rapport_ne_se_contredit_pas_sur_un_defaut_pas_revu(self):
        suite = self._suite()
        sejour = suite.pieces.get(nom="Séjour")
        volets = sejour.elements.get(nom="Volets")
        pieces_constat.regler(suite, sejour.pk, {volets.pk: "non_vu"})  # « non vu » se note sans exiger un mot de réparation
        self.assertTrue(all(s[5] for s in releves_constat.synthese(suite)["signales"] if s[1] == "Volets"))
        troisieme = self._clore(suite, sauf=(sejour.pk,))
        page = self.client.get(reverse("constat_preuve", args=[self.maison.pk, suite.pk]))
        self.assertContains(page, "pas revu ce jour")
        self.assertNotContains(page, "revu inchangé ce jour")
        # Réparé au troisième : l'écart se compare au défaut connu, pas au « non vu » de la veille.
        sejour3 = troisieme.pieces.get(nom="Séjour")
        volets3 = sejour3.elements.get(nom="Volets")
        pieces_constat.regler(troisieme, sejour3.pk, {volets3.pk: "bon"}, {volets3.pk: "Lame remplacée"})
        ecart = [e for e in releves_constat.ecarts(troisieme) if e[1] == "Volets"]
        self.assertEqual(len(ecart), 1)
        self.assertIn("pas revu depuis", ecart[0][2])
        self.assertEqual(ecart[0][3:], ("Bon état", "Lame remplacée"))
        # Toujours là : ce n'est pas une panne nouvelle, donc pas un écart.
        pieces_constat.regler(troisieme, sejour3.pk, {volets3.pk: "a_reprendre"}, {volets3.pk: "Lame cassée"})
        self.assertEqual([e for e in releves_constat.ecarts(troisieme) if e[1] == "Volets"], [])

