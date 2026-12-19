"""Sauvegarde chiffrée de la base, et restauration.

La sauvegarde est un fichier PostgreSQL chiffré avec une clé que seul le dirigeant détient
(variable CLE_SAUVEGARDE). Elle est faite pour être déposée chaque nuit chez un second
hébergeur. Une sauvegarde qu'on n'a jamais restaurée ne vaut rien : la restauration est
testée automatiquement à chaque changement du code.
"""

import os
import subprocess

from django.conf import settings


class ErreurSauvegarde(Exception):
    pass


def _base():
    base = settings.DATABASES["default"]
    if "postgresql" not in base["ENGINE"]:
        raise ErreurSauvegarde("La sauvegarde ne fonctionne qu'avec PostgreSQL.")
    return base


def _environnement(base):
    if not os.environ.get("CLE_SAUVEGARDE"):
        raise ErreurSauvegarde("CLE_SAUVEGARDE manque : pas de sauvegarde sans chiffrement.")
    env = dict(os.environ)
    env["PGPASSWORD"] = base.get("PASSWORD") or ""
    return env


def _connexion(base, nom=None):
    args = ["--host", base.get("HOST") or "localhost", "--username", base["USER"], "--dbname", nom or base["NAME"]]
    if base.get("PORT"):
        args += ["--port", str(base["PORT"])]
    return args


CHIFFRER = ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-pass", "env:CLE_SAUVEGARDE"]


def _enchainer(premiere, seconde, env, entree=None, sortie=None):
    p1 = subprocess.Popen(premiere, stdin=entree, stdout=subprocess.PIPE, env=env)
    p2 = subprocess.Popen(seconde, stdin=p1.stdout, stdout=sortie, env=env)
    p1.stdout.close()
    if p2.wait() != 0 or p1.wait() != 0:
        raise ErreurSauvegarde(f"Échec : {premiere[0]} ou {seconde[0]}.")


def sauvegarder(chemin, nom_base=None):
    base = _base()
    env = _environnement(base)
    try:
        with open(chemin, "wb") as sortie:
            _enchainer(["pg_dump", "--format=custom", "--no-owner", *_connexion(base, nom_base)], CHIFFRER, env, sortie=sortie)
    except ErreurSauvegarde:
        if os.path.exists(chemin):
            os.remove(chemin)
        raise
    return os.path.getsize(chemin)


def restaurer(chemin, nom_base=None):
    """Restaure dans la base indiquée, en remplaçant ce qu'elle contient."""
    base = _base()
    env = _environnement(base)
    with open(chemin, "rb") as entree:
        _enchainer(
            [*CHIFFRER, "-d"],
            ["pg_restore", "--clean", "--if-exists", "--no-owner", "--exit-on-error", *_connexion(base, nom_base)],
            env, entree=entree,
        )
