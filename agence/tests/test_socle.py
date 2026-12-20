from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from agence import acces, verrous
from agence.etats import changer_etat, frise_vendeur
from agence.models import (
    Accord, Annonce, Avenant, Controle, EntreeRegistre, Journal, Maison, Mandat, Offre,
    Personne, Piece, Proprietaire, Rapprochement, Recherche, Reglage, SignatureMandat,
    Utilisateur, Vente, Visite,
)
from agence.registre import inscrire_avenant, signer_mandat
from agence.verrous import Verrou


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.agent = Utilisateur.objects.create_user("agent", role=Utilisateur.Role.TITULAIRE)

    def vendeur(self, nom, maison=None, compte=True):
        personne = Personne.objects.create(nom=nom, courriel=f"{nom.lower()}@exemple.fr")
        maison = maison or Maison.objects.create(adresse=f"1 chemin {nom}", code_postal="13510", commune="Éguilles")
        proprietaire = Proprietaire.objects.create(
            maison=maison, personne=personne, titre="seul", justificatif_vu_le=timezone.localdate()
        )
        utilisateur = Utilisateur.objects.create_user(nom.lower(), personne=personne) if compte else None
        return personne, maison, proprietaire, utilisateur

    def controler(self, personne, maison):
        return Controle.objects.create(
            personne=personne, maison=maison, gel_avoirs_verifie_le=timezone.localdate(),
            valide_par=self.agent, valide_le=timezone.now(),
        )

    def mandat_pret(self, nom="Martin"):
        personne, maison, proprietaire, utilisateur = self.vendeur(nom)
        mandat = Mandat.objects.create(
            maison=maison, etat=Mandat.Etat.ESTIMEE, prix=800000,
            fiche_information_remise_le=timezone.now(), bareme_remis_le=timezone.now(),
        )
        self.controler(personne, maison)
        SignatureMandat.objects.create(mandat=mandat, proprietaire=proprietaire)
        return mandat, personne, maison, utilisateur

    def annonce_complete(self, mandat):
        m = mandat.maison
        m.classe_energie, m.classe_climat, m.depenses_energie = "C", "B", "1 200 à 1 700 € par an"
        m.risques_renseignes, m.debroussaillement = True, True
        m.surface_m2, m.nombre_pieces, m.etat_general = 150, 5, "bon"
        m.save()
        from agence.models import Photo, Piece
        Photo.objects.create(maison=m, fichier="photos/essai.jpg", empreinte="e" * 64)
        for cle in ("dpe", "erp"):
            Piece.objects.create(maison=m, cle=cle, type=cle, etat=Piece.Etat.RECUE, recue_le=timezone.localdate(),
                                 valable_jusqu_au=timezone.localdate() + timedelta(days=150))
        return Annonce.objects.create(
            mandat=mandat, titre="Maison", texte="Maison familiale.", prix_affiche=mandat.prix,
            honoraires_a_la_charge_de="vendeur", validee_par_le_vendeur_le=timezone.now(),
        )


class Doublons(Base):
    def test_meme_telephone_ecrit_autrement(self):
        Personne.objects.create(nom="Durand", telephone="06 12 34 56 78")
        self.assertEqual(Personne.doublons_possibles(telephone="+33 6 12 34 56 78").count(), 1)
        self.assertEqual(Personne.doublons_possibles(telephone="0612345679").count(), 0)

    def test_meme_courriel(self):
        Personne.objects.create(nom="Durand", courriel="Anne.Durand@Exemple.fr")
        self.assertEqual(Personne.doublons_possibles(courriel=" anne.durand@exemple.fr").count(), 1)

    def test_sans_coordonnees_aucun_doublon(self):
        Personne.objects.create(nom="Durand")
        self.assertEqual(Personne.doublons_possibles().count(), 0)


class Registre(Base):
    def test_numeros_qui_se_suivent(self):
        m1, *_ = self.mandat_pret("Un")
        m2, *_ = self.mandat_pret("Deux")
        self.assertEqual(signer_mandat(m1, self.agent).numero, 1)
        self.assertEqual(signer_mandat(m2, self.agent).numero, 2)
        m1.refresh_from_db()
        self.assertEqual((m1.numero, m1.etat), (1, Mandat.Etat.SIGNE))

    def test_ni_modifiable_ni_effacable(self):
        mandat, *_ = self.mandat_pret()
        entree = signer_mandat(mandat, self.agent)
        entree.nature = "autre"
        with self.assertRaises(ValidationError):
            entree.save()
        with self.assertRaises(ValidationError):
            entree.delete()
        self.assertEqual(EntreeRegistre.objects.get().nature, "mandat")


class VerrouMandat(Base):
    def test_bloque_sans_controle(self):
        mandat, personne, maison, _ = self.mandat_pret()
        Controle.objects.all().delete()
        with self.assertRaises(Verrou) as c:
            signer_mandat(mandat, self.agent)
        self.assertIn("contrôle non validé", str(c.exception))
        self.assertFalse(EntreeRegistre.objects.exists())

    def test_bloque_s_il_manque_un_signataire(self):
        mandat, personne, maison, _ = self.mandat_pret()
        second, *_ = self.vendeur("Epoux", maison=maison)
        self.controler(second, maison)
        with self.assertRaises(Verrou) as c:
            signer_mandat(mandat, self.agent)
        self.assertEqual(c.exception.raisons, ["signature manquante : Epoux"])

    def test_bloque_sans_preuve_de_remise(self):
        mandat, *_ = self.mandat_pret()
        mandat.fiche_information_remise_le = None
        mandat.save()
        with self.assertRaises(Verrou):
            signer_mandat(mandat, self.agent)

    def test_levee_exige_un_motif_et_reste_au_journal(self):
        mandat, *_ = self.mandat_pret()
        mandat.bareme_remis_le = None
        mandat.save()
        with self.assertRaises(Verrou):
            signer_mandat(mandat, self.agent, levee_par=self.agent, motif=" ")
        signer_mandat(mandat, self.agent, levee_par=self.agent, motif="Barème remis sur papier, photo au dossier")
        self.assertTrue(Journal.objects.filter(action__startswith="verrou levé").exists())

    def test_un_client_ne_leve_pas_un_verrou(self):
        mandat, _, _, client = self.mandat_pret()
        mandat.bareme_remis_le = None
        mandat.save()
        with self.assertRaises(Verrou):
            verrous.verifier_signature_mandat(mandat, levee_par=client, motif="je veux")


class VerrouRetractation(Base):
    def setUp(self):
        self.mandat, *_ = self.mandat_pret()
        signer_mandat(self.mandat, self.agent)
        self.mandat.refresh_from_db()

    def test_preparation_bloquee_pendant_quatorze_jours(self):
        with self.assertRaises(Verrou):
            verrous.verifier_preparation(self.mandat)
        apres = self.mandat.fin_retractation + timedelta(minutes=1)
        verrous.verifier_preparation(self.mandat, maintenant=apres)

    def test_demande_ecrite_du_vendeur_debloque(self):
        self.mandat.demande_expresse_le = timezone.now()
        self.mandat.save()
        verrous.verifier_preparation(self.mandat)

    def test_mise_en_ligne_bloquee_pendant_le_delai(self):
        annonce = self.annonce_complete(self.mandat)
        with self.assertRaises(Verrou):
            verrous.verifier_mise_en_ligne(annonce)
        verrous.verifier_mise_en_ligne(annonce, maintenant=self.mandat.fin_retractation + timedelta(minutes=1))


class VerrouAnnonce(Base):
    def setUp(self):
        self.mandat, *_ = self.mandat_pret()
        signer_mandat(self.mandat, self.agent)
        self.mandat.refresh_from_db()
        self.apres = self.mandat.fin_retractation + timedelta(minutes=1)

    def test_annonce_incomplete_bloquee(self):
        annonce = Annonce.objects.create(mandat=self.mandat, texte="Maison.")
        with self.assertRaises(Verrou) as c:
            verrous.verifier_mise_en_ligne(annonce, maintenant=self.apres)
        texte = str(c.exception)
        for attendu in ("prix", "étiquettes", "risques", "débroussaillement", "validation de l'annonce"):
            self.assertIn(attendu, texte)

    def test_audit_exige_pour_une_classe_f(self):
        annonce = self.annonce_complete(self.mandat)
        maison = self.mandat.maison
        maison.classe_energie = "F"
        maison.save()
        with self.assertRaises(Verrou) as c:
            verrous.verifier_mise_en_ligne(annonce, maintenant=self.apres)
        self.assertEqual(c.exception.raisons, ["il manque : pièce à jour : Audit énergétique"])
        from agence.models import Piece
        Piece.objects.create(maison=maison, cle="audit", type="audit", etat=Piece.Etat.RECUE,
                             recue_le=timezone.localdate())
        verrous.verifier_mise_en_ligne(annonce, maintenant=self.apres)

    def test_prix_bloque_sans_avenant_signe_et_inscrit(self):
        annonce = self.annonce_complete(self.mandat)
        with self.assertRaises(Verrou):
            verrous.verifier_changement_de_prix(annonce, 760000)
        avenant = Avenant.objects.create(mandat=self.mandat, nouveau_prix=760000)
        with self.assertRaises(Verrou):
            verrous.verifier_changement_de_prix(annonce, 760000)
        with self.assertRaises(ValueError):
            inscrire_avenant(avenant)
        avenant.signe_par_tous_le = timezone.now()
        avenant.save()
        with self.assertRaises(Verrou):
            verrous.verifier_changement_de_prix(annonce, 760000)
        self.assertEqual(inscrire_avenant(avenant).numero, 2)
        verrous.verifier_changement_de_prix(annonce, 760000)
        with self.assertRaises(Verrou):
            verrous.verifier_changement_de_prix(annonce, 700000)


class VerrouNotaireEtMessages(Base):
    def test_dossier_notaire_bloque_sans_controle_de_l_acheteur(self):
        mandat, *_ = self.mandat_pret()
        signer_mandat(mandat, self.agent)
        acheteur = Personne.objects.create(nom="Acheteur")
        offre = Offre.objects.create(maison=mandat.maison, acheteur=acheteur, montant=780000)
        vente = Vente.objects.create(mandat=mandat, offre=offre)
        with self.assertRaises(Verrou):
            verrous.verifier_envoi_au_notaire(vente)
        self.controler(acheteur, mandat.maison)
        verrous.verifier_envoi_au_notaire(vente)

    def test_pas_de_message_sans_accord_pour_ce_canal(self):
        p = Personne.objects.create(nom="Contact")
        with self.assertRaises(Verrou):
            verrous.verifier_envoi_message(p, "sms", "alertes")
        verrous.verifier_envoi_message(p, "sms", "rappel de rendez-vous", de_service=True)
        accord = Accord.objects.create(
            personne=p, canal="courriel", finalite="alertes", source="application", texte_accepte="Oui"
        )
        verrous.verifier_envoi_message(p, "courriel", "alertes")
        with self.assertRaises(Verrou):
            verrous.verifier_envoi_message(p, "sms", "alertes")
        accord.retire_le = timezone.now()
        accord.save()
        with self.assertRaises(Verrou):
            verrous.verifier_envoi_message(p, "courriel", "alertes")


class Etats(Base):
    def test_passage_interdit(self):
        mandat = Mandat.objects.create(maison=Maison.objects.create(adresse="a", code_postal="13100", commune="Aix"))
        with self.assertRaises(ValidationError):
            changer_etat(mandat, Mandat.Etat.VENDU, self.agent)

    def test_sortie_sans_motif_refusee(self):
        mandat = Mandat.objects.create(maison=Maison.objects.create(adresse="a", code_postal="13100", commune="Aix"))
        with self.assertRaises(ValidationError):
            changer_etat(mandat, Mandat.Etat.HORS_SEGMENT, self.agent)
        changer_etat(mandat, Mandat.Etat.HORS_SEGMENT, self.agent, motif="Appartement à Marseille")
        self.assertTrue(Journal.objects.filter(action="changement d'état").exists())

    def test_vente_qui_echoue_le_mandat_continue(self):
        mandat, *_ = self.mandat_pret()
        signer_mandat(mandat, self.agent)
        annonce = self.annonce_complete(mandat)
        changer_etat(annonce, Annonce.Etat.EN_LIGNE, self.agent)
        offre = Offre.objects.create(maison=mandat.maison, acheteur=Personne.objects.create(nom="A"), montant=790000)
        vente = Vente.objects.create(mandat=mandat, offre=offre)
        changer_etat(vente, Vente.Etat.COMPROMIS, self.agent)
        self.assertEqual(frise_vendeur(mandat), "Sous compromis")
        changer_etat(vente, Vente.Etat.PRET_REFUSE, self.agent, motif="Refus de deux banques")
        mandat.refresh_from_db()
        self.assertEqual(mandat.etat, Mandat.Etat.SIGNE)
        self.assertEqual(frise_vendeur(mandat), "En ligne")

    def test_offre_au_prix_signalee(self):
        mandat, *_ = self.mandat_pret()
        signer_mandat(mandat, self.agent)
        acheteur = Personne.objects.create(nom="A")
        self.assertTrue(Offre(maison=mandat.maison, acheteur=acheteur, montant=800000).au_prix_du_mandat())
        self.assertFalse(Offre(maison=mandat.maison, acheteur=acheteur, montant=799999).au_prix_du_mandat())


class Cloisonnement(Base):
    def setUp(self):
        self.mandat_a, self.pers_a, self.maison_a, self.client_a = self.mandat_pret("Alpha")
        self.mandat_b, self.pers_b, self.maison_b, self.client_b = self.mandat_pret("Beta")

    def test_le_vendeur_a_ne_voit_pas_le_dossier_de_b(self):
        self.assertEqual(list(acces.maisons_du_vendeur(self.client_a)), [self.maison_a])
        self.assertEqual(list(acces.mandats_visibles(self.client_a)), [self.mandat_a])
        self.assertEqual(acces.maisons_du_vendeur(self.agent).count(), 2)

    def test_un_compte_sans_personne_ne_voit_rien(self):
        inconnu = Utilisateur.objects.create_user("inconnu")
        self.assertFalse(acces.maisons_du_vendeur(inconnu).exists())
        self.assertFalse(acces.offres_visibles(inconnu).exists())
        self.assertFalse(acces.pieces_visibles(inconnu, self.maison_a).exists())

    def test_pieces_selon_qui_regarde(self):
        Piece.objects.create(maison=self.maison_a, type="note interne")
        Piece.objects.create(maison=self.maison_a, type="titre de propriété", visibilite="vendeur")
        Piece.objects.create(maison=self.maison_a, type="diagnostics", visibilite="acheteur")
        types = lambda u: sorted(p.type for p in acces.pieces_visibles(u, self.maison_a))
        self.assertEqual(types(self.client_a), ["diagnostics", "titre de propriété"])
        self.assertEqual(types(self.client_b), [])
        visite = Visite.objects.create(maison=self.maison_a, creneau=timezone.now())
        visite.visiteurs.add(self.pers_b)
        self.assertEqual(types(self.client_b), ["diagnostics"])
        self.assertEqual(len(types(self.agent)), 3)

    def test_offres_le_vendeur_apres_transmission_l_acheteur_les_siennes(self):
        offre = Offre.objects.create(maison=self.maison_a, acheteur=self.pers_b, montant=750000)
        autre = Personne.objects.create(nom="Tiers")
        Offre.objects.create(maison=self.maison_a, acheteur=autre, montant=760000,
                             transmise_au_vendeur_le=timezone.now())
        self.assertEqual(list(acces.offres_visibles(self.client_b)), [offre])
        self.assertEqual(acces.offres_visibles(self.client_a).count(), 1)
        offre.transmise_au_vendeur_le = timezone.now()
        offre.save()
        self.assertEqual(acces.offres_visibles(self.client_a).count(), 2)

    def test_retours_de_visite_anonymes(self):
        visite = Visite.objects.create(maison=self.maison_a, creneau=timezone.now(), retour="Cuisine à refaire")
        visite.visiteurs.add(self.pers_b)
        retours = acces.retours_de_visite_pour_le_vendeur(self.client_a, self.maison_a)
        self.assertEqual([r["retour"] for r in retours], ["Cuisine à refaire"])
        self.assertNotIn("Beta", str(retours))
        self.assertEqual(acces.retours_de_visite_pour_le_vendeur(self.client_b, self.maison_a), [])

    def test_avant_premiere_reservee_aux_acheteurs_prevenus(self):
        signer_mandat(self.mandat_a, self.agent)
        annonce = self.annonce_complete(self.mandat_a)
        changer_etat(annonce, Annonce.Etat.AVANT_PREMIERE, self.agent)
        self.assertFalse(acces.maisons_ouvertes_a_l_acheteur(self.client_b).exists())
        recherche = Recherche.objects.create(personne=self.pers_b)
        Rapprochement.objects.create(recherche=recherche, maison=self.maison_a)
        self.assertEqual(list(acces.maisons_ouvertes_a_l_acheteur(self.client_b)), [self.maison_a])
        changer_etat(annonce, Annonce.Etat.EN_LIGNE, self.agent)
        tiers = Utilisateur.objects.create_user("tiers")
        self.assertEqual(list(acces.maisons_ouvertes_a_l_acheteur(tiers)), [self.maison_a])


class Reglages(TestCase):
    def test_reglages_de_depart_poses(self):
        self.assertEqual(Reglage.valeur_de("avant_premiere_jours"), "3")
        self.assertEqual(Reglage.valeur_de("point_prix_visites_sans_suite"), "6")
        self.assertEqual(Reglage.valeur_de("inconnu", "x"), "x")
