# Logiciel de l'agence (nom provisoire)

Le logiciel de gestion de l'agence : une seule base pour le site, l'application des clients
et l'espace agence. Ce dépôt contient pour l'instant le **socle** : les fiches, les règles
et leurs tests. Il n'y a encore aucun écran pour les clients.

## Ce qui est là

| Fichier | Rôle |
| --- | --- |
| `agence/models.py` | Les fiches : personne, maison, propriétaire, mandat, registre, contrôle, annonce, visite, offre, vente… |
| `agence/etats.py` | Les trois lignes d'états (mandat, annonce, vente) et la frise que voit le vendeur |
| `agence/verrous.py` | Les six verrous, et leur levée motivée, inscrite au journal |
| `agence/registre.py` | Signature du mandat et inscription au registre, numéros qui se suivent |
| `agence/acces.py` | Le cloisonnement : chaque client ne voit que son dossier |
| `agence/migrations/0002_…` | Les réglages de départ |
| `agence/sauvegarde.py` | Sauvegarde chiffrée de la base et restauration |
| `Procfile`, `config/settings.py` | Démarrage standard, configuration par variables d'environnement |
| `agence/tests/` | Les tests rejoués à chaque changement |
| `docs/decisions.md` | Le journal des décisions techniques |

La référence métier est le document « Du premier contact à l'acte : déroulé d'une vente et contenu du CRM ».

## Lancer

```
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py test
.venv/bin/python manage.py createsuperuser   # puis runserver, et /admin pour voir les fiches
```

## Ce qui manque encore au socle

Envoi des courriels et des SMS, import des ventes publiques, branchement de l'IA avec son
plafond et son journal, stockage des fichiers, dépôt des sauvegardes chez un second hébergeur.
Aucun hébergement n'est souscrit : décision du 19 décembre 2026, voir `docs/decisions.md`.
