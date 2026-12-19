from datetime import datetime
from zoneinfo import ZoneInfo

from django.test import TestCase

from agence.horaires import ajouter_heures_ouvrees
from agence.models import CompteRendu, Demande, Maison, Mandat, Personne, Tache, Utilisateur
from agence.parcours import liste_du_jour, recevoir_demande

PARIS = ZoneInfo("Europe/Paris")


def le(jour, heure, minute=0):
    # janvier 2027 : le 4 est un lundi, le 9 un samedi, le 10 un dimanche
    return datetime(2027, 1, jour, heure, minute, tzinfo=PARIS)


class HeuresOuvrees(TestCase):
    def test_en_pleine_journee(self):
        self.assertEqual(ajouter_heures_ouvrees(le(4, 10), 2), le(4, 12))

    def test_le_soir_reporte_au_lendemain(self):
        self.assertEqual(ajouter_heures_ouvrees(le(4, 18), 2), le(5, 10))
        self.assertEqual(ajouter_heures_ouvrees(le(4, 21, 30), 2), le(5, 11))

    def test_avant_l_ouverture(self):
        self.assertEqual(ajouter_heures_ouvrees(le(5, 6), 2), le(5, 11))

    def test_le_samedi_soir_saute_le_dimanche(self):
        self.assertEqual(ajouter_heures_ouvrees(le(9, 18, 30), 2), le(11, 10, 30))
        self.assertEqual(ajouter_heures_ouvrees(le(10, 15), 2), le(11, 11))

    def test_juste_a_la_fermeture(self):
        self.assertEqual(ajouter_heures_ouvrees(le(4, 17), 2), le(4, 19))
        self.assertEqual(ajouter_heures_ouvrees(le(4, 19), 2), le(5, 11))


class ArriveeDemande(TestCase):
    def test_estimation_cree_fiche_maison_dossier_et_rappel(self):
        demande = recevoir_demande(
            nom="Martin", prenom="Claire", courriel="claire@exemple.fr", canal="site", objet="estimation",
            adresse="12 chemin des Pins", code_postal="13510", commune="Éguilles", recue_le=le(4, 10),
        )
        self.assertEqual(demande.personne.origine, "site")
        self.assertEqual(demande.maison.mandats.get().etat, Mandat.Etat.DEMANDE)
        tache = Tache.objects.get()
        self.assertEqual(tache.pour_le, le(4, 12))
        self.assertIn("Claire Martin", tache.titre)

    def test_meme_personne_par_un_autre_canal_pas_de_doublon(self):
        recevoir_demande(nom="Martin", telephone="06 12 34 56 78", canal="téléphone", objet="estimation")
        recevoir_demande(nom="MARTIN", telephone="+33612345678", canal="Instagram", objet="question")
        self.assertEqual(Personne.objects.count(), 1)
        self.assertEqual(Demande.objects.count(), 2)
        self.assertEqual(Personne.objects.get().origine, "téléphone")

    def test_plusieurs_fiches_semblables_l_agent_tranche(self):
        Personne.objects.create(nom="Durand", courriel="famille@exemple.fr")
        Personne.objects.create(nom="Durand", telephone="0612345678")
        recevoir_demande(nom="Durand", courriel="famille@exemple.fr", telephone="0612345678",
                         canal="site", objet="visite")
        self.assertEqual(Personne.objects.count(), 3)
        self.assertTrue(Tache.objects.filter(titre__startswith="Même personne ?").exists())

    def test_sans_coordonnees_toujours_une_nouvelle_fiche(self):
        recevoir_demande(nom="Inconnu", canal="téléphone", objet="question")
        recevoir_demande(nom="Inconnu", canal="téléphone", objet="question")
        self.assertEqual(Personne.objects.count(), 2)

    def test_question_sans_adresse_ne_cree_pas_de_maison(self):
        recevoir_demande(nom="Martin", canal="site", objet="question")
        self.assertFalse(Maison.objects.exists())


class ListeDuJour(TestCase):
    def setUp(self):
        self.titulaire = Utilisateur.objects.create_user("t", role=Utilisateur.Role.TITULAIRE)
        self.nego = Utilisateur.objects.create_user("n", role=Utilisateur.Role.NEGOCIATEUR)

    def test_classement_par_urgence(self):
        Tache.objects.create(titre="demain", pour_le=le(5, 10))
        Tache.objects.create(titre="tout à l'heure", pour_le=le(4, 16))
        Tache.objects.create(titre="en retard", pour_le=le(4, 9))
        Tache.objects.create(titre="déjà faite", pour_le=le(4, 8), faite_le=le(4, 8, 30))
        liste = liste_du_jour(self.titulaire, maintenant=le(4, 12))
        self.assertEqual([t.titre for t in liste["en_retard"]], ["en retard"])
        self.assertEqual([t.titre for t in liste["aujourd_hui"]], ["tout à l'heure"])

    def test_le_negociateur_ne_voit_que_ses_taches(self):
        Tache.objects.create(titre="à lui", pour_le=le(4, 16), responsable=self.nego)
        Tache.objects.create(titre="à un autre", pour_le=le(4, 16), responsable=self.titulaire)
        self.assertEqual([t.titre for t in liste_du_jour(self.nego, le(4, 12))["aujourd_hui"]], ["à lui"])
        self.assertEqual(len(liste_du_jour(self.titulaire, le(4, 12))["aujourd_hui"]), 2)

    def test_a_valider_et_demandes_sans_reponse(self):
        recevoir_demande(nom="Martin", canal="site", objet="estimation", adresse="1 rue A",
                         code_postal="13100", commune="Aix-en-Provence", recue_le=le(4, 10))
        mandat = Mandat.objects.get()
        CompteRendu.objects.create(mandat=mandat, semaine_du=le(4, 0).date(), texte="Semaine calme.")
        liste = liste_du_jour(self.titulaire, maintenant=le(4, 11))
        self.assertEqual(len(liste["a_valider"]), 1)
        self.assertEqual(len(liste["demandes_sans_reponse"]), 1)
