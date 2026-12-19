import os
import tempfile
from unittest import mock, skipUnless

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, TransactionTestCase

from agence.models import Personne
from agence.sauvegarde import ErreurSauvegarde, restaurer, sauvegarder

SUR_POSTGRESQL = connection.vendor == "postgresql"


class Sante(TestCase):
    def test_repond_ok(self):
        reponse = self.client.get("/sante/")
        self.assertEqual((reponse.status_code, reponse.json()), (200, {"etat": "ok"}))

    def test_signale_une_base_injoignable(self):
        with mock.patch("agence.views.connection.cursor", side_effect=RuntimeError):
            self.assertEqual(self.client.get("/sante/").status_code, 503)


class GardeFous(TestCase):
    def test_restauration_exige_une_confirmation(self):
        with self.assertRaises(CommandError):
            call_command("restaurer", "/tmp/inexistant")

    @skipUnless(SUR_POSTGRESQL, "PostgreSQL seulement")
    def test_pas_de_sauvegarde_sans_cle(self):
        with mock.patch.dict(os.environ, {"CLE_SAUVEGARDE": ""}):
            with self.assertRaises(ErreurSauvegarde):
                sauvegarder("/tmp/ne-doit-pas-exister.sauv")
        self.assertFalse(os.path.exists("/tmp/ne-doit-pas-exister.sauv"))


@skipUnless(SUR_POSTGRESQL, "PostgreSQL seulement")
class SauvegardeEtRestauration(TransactionTestCase):
    """On sauvegarde, on efface, on restaure : la fiche doit revenir."""

    def test_une_fiche_effacee_revient(self):
        nom_base = connection.settings_dict["NAME"]
        Personne.objects.create(nom="Témoin", courriel="temoin@exemple.fr")
        with tempfile.TemporaryDirectory() as dossier, mock.patch.dict(os.environ, {"CLE_SAUVEGARDE": "cle-de-test"}):
            chemin = os.path.join(dossier, "base.sauv")
            self.assertGreater(sauvegarder(chemin, nom_base), 0)
            with open(chemin, "rb") as fichier:
                contenu = fichier.read()
            self.assertTrue(contenu.startswith(b"Salted__"))
            self.assertNotIn(b"temoin@exemple.fr", contenu)

            Personne.objects.all().delete()
            self.assertFalse(Personne.objects.exists())
            connection.close()
            restaurer(chemin, nom_base)
            self.assertEqual(Personne.objects.get().courriel, "temoin@exemple.fr")

            with mock.patch.dict(os.environ, {"CLE_SAUVEGARDE": "mauvaise-cle"}):
                connection.close()
                with self.assertRaises(ErreurSauvegarde):
                    restaurer(chemin, nom_base)
