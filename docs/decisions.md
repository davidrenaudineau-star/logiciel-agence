# Journal des décisions techniques

## 19 décembre 2026

1. **Python et Django.** Comptes, droits, migrations de la base, écran d'administration et
   tests sont fournis d'origine : moins de code à écrire et à entretenir. Réversible tant
   qu'aucun écran client n'existe.
2. **Base de données : PostgreSQL en réel**, SQLite pour les essais et les tests. Hébergement
   en Europe, à choisir (décision de dépense, à David).
3. **Les noms du code sont en français**, les mêmes que dans le déroulé d'une vente, pour que
   le code se relise contre le document.
4. **Les règles ne vivent pas dans les écrans.** États, verrous et cloisonnement sont des
   fonctions testées, que tous les écrans (site, application, espace agence) appelleront.
5. **Le registre ne se modifie pas et ne s'efface pas**, y compris depuis l'écran
   d'administration. Une erreur se corrige par une nouvelle entrée.
6. **Le verrou sur les messages ne se lève pas.** Les cinq autres se lèvent avec un motif écrit.
7. **Pièces d'identité et justificatifs de fonds ne sont pas stockés** en version 1 : le logiciel
   note ce qui a été vu, par qui et quand.
8. **Durée de rétractation du mandat : 14 jours**, constante dans `models.py`, à confirmer par l'avocat.

## 19 décembre 2026, soir : prêt à être hébergé n'importe où

Étude de l'équipe technique (architecte, sécurité et données, exploitation) : aucun abonnement
avant mi-février 2027, puis une plateforme française clé en main. En attendant, le code ne doit
dépendre d'aucun hébergeur.

9. **Toute la configuration vient de l'environnement** : `DATABASE_URL`, `CLE_SECRETE`, `HOTES`,
   `MODE` (essai ou réel), `CLE_SAUVEGARDE`. Aucun secret dans le dépôt.
10. **Les tests tournent sur PostgreSQL** dans l'intégration continue, comme en réel. SQLite reste
    possible sur un poste, pour aller vite.
11. **Démarrage standard** : `Procfile`, gunicorn, fichiers statiques servis par whitenoise,
    page `/sante/` pour la surveillance.
12. **Sauvegarde chiffrée** (`manage.py sauvegarder`) et **restauration** (`manage.py restaurer --oui`).
    Le test « on sauvegarde, on efface, on restaure, la fiche revient » est rejoué à chaque
    changement. La clé appartient au dirigeant ; sans elle, une sauvegarde est illisible.
13. **Pas encore fait, volontairement** : dépôt des sauvegardes chez un second hébergeur, stockage
    des fichiers (compatible S3), tâches de fond, module d'IA. Ils seront écrits quand un écran en
    aura besoin, derrière des interfaces standard, sans service propre à un fournisseur.
14. **Outils de sauvegarde et base de la même version.** Un `pg_dump` plus récent que la base
    produit un fichier que cette base refuse à la restauration (vu le 19 décembre : outil 17,
    base 16). Les tests tournent donc sur PostgreSQL 17, et l'hébergement devra fournir la même
    version que ses outils.

## 15. Premiers écrans de l'espace agence (19 décembre 2026)

- Les écrans sont des pages Django classiques (gabarits, une feuille de style, très peu de JavaScript) : tout marche sans JavaScript, y compris cocher une tâche.
- Direction « carnet de maison calme » : fond papier, cartes blanches sans ombre, bleu nuit, un seul bleu d'action, titres en Newsreader, texte en Figtree. Les deux polices (licence OFL) sont servies par le logiciel lui-même : aucun appel à un service extérieur.
- Une tâche de rappel porte sa demande : la cocher marque la demande comme répondue ; « Pas joint » la laisse ouverte et reprogramme le rappel ; un appui par erreur s'annule.
- Un négociateur voit ses dossiers et ce qui n'est encore à personne ; le titulaire voit tout. La règle est dans `parcours.a_lui`.
- `manage.py demonstration` crée de faux dossiers (noms inventés, numéros réservés à la fiction, photos d'ambiance Unsplash). La commande est refusée en mode réel.
- À faire avant toute mise en ligne : limiter les tentatives de connexion, ne plus activer le mode de mise au point par défaut, jours fériés dans les heures ouvrées, alerte avant l'échéance d'un rappel.

## 16. Écrans de l'espace agence, version relue (19 décembre 2026)

- Trois tours de relecture (directeur artistique : 7, puis 8, 8,5 et 9 sur 10 ; ergonome mobile : 7 puis 8).
- Les comptes rendus à relire forment une liste de lignes entières à toucher ; les gestes d'une carte (appeler, joint, pas joint, itinéraire) sont dans son pied, sur toute la largeur.
- Après avoir coché, un bandeau « Fait … Annuler » reste en bas d'écran pendant dix minutes.
- Corriger un compte rendu : la lettre est remplacée par un champ au même endroit ; la correction n'est prise en compte que si elle a été demandée.
- Les champs de saisie vont par groupes ; le bouton principal d'une page de saisie est collé en bas de l'écran.
- Apostrophes et espaces typographiques dans tous les textes affichés.

## 17. Fiches, historique et recherche (19 décembre 2026)

- Rubrique Dossiers : recherche par nom, numéro ou adresse (clé de recherche sans accents, enregistrée sur la fiche), trois vues : maisons, vendeurs, acheteurs. Chaque ligne dit où en est le dossier (état du mandat, puis prochaine action).
- Une fiche par maison et par personne, avec ce qui reste à faire et un historique unique : demandes, appels (aboutis ou non), notes, tâches faites, visites, comptes rendus validés.
- « Joint » ouvre un écran : ce qui s'est dit, la suite (rendez-vous, rappel, sans suite). Un rendez-vous fixé fait passer le mandat de « demande » à « rendez-vous ».
- Retour de visite en deux textes : ce que le vendeur lira (sans le nom des visiteurs) et la note de l'agence, jamais montrée. La suite crée le rappel.
- Compte rendu au vendeur : ses sources sont affichées (prix, jours de vente, retours et intérêt de chaque visite) ; une alerte apparaît quand le nombre de visites annoncé diffère des visites enregistrées. Reste à faire : origine des chiffres « demandes » et « vues », contrôle du ton par rapport aux retours.
- Reste noté par le professionnel du métier : échéance du mandat sur la fiche, second téléphone, conjoint, adresse, budget et financement de l'acheteur, courriel à la saisie d'une demande, confirmer ou déplacer une visite depuis sa carte.

## 18. Estimation (19 décembre 2026)

- Les ventes publiques (fichiers DVF) entrent dans la base par `manage.py importer_ventes` : une ligne par vente d'une maison seule, sans doublon. Elles servent de preuves, jamais de prix : la médiane n'est qu'un repère affiché, le prix conseillé est une saisie de l'agent après la visite.
- Comparables : même commune, surface à 30 % près, terrain de la moitié au double s'il reste au moins huit ventes, trois ans glissants. Les prix aberrants sortent d'office du calcul ; l'agent écarte ou reprend les autres d'un toucher.
- Les prix se lisent honoraires inclus ; le net vendeur est calculé à l'euro avec le taux du mandat. Montants saisis en chiffres seulement, entre 50 000 € et 20 M€.
- Remise en deux temps (confirmation), refusée sans vendeur rattaché. À la remise : ventes, repères, taux, net vendeur et nom du vendeur sont copiés dans l'estimation et ne bougent plus ; le dossier passe à « estimée », le prix va sur le futur mandat, le rappel du vendeur se programme à 20 heures ouvrées. Une estimation remise ne se modifie pas : on en ouvre une nouvelle, l'ancienne reste datée.
- Un rendez-vous d'estimation fixé inscrit la tâche « Préparer l'estimation » la veille.
- Restes : dossier d'estimation à montrer et laisser au vendeur ; quartier ou distance plutôt que commune entière (adresse à géolocaliser) ; biens en vente et références propres de l'agence ; avis des confrères ; note sur une vente écartée ; interlocuteur au choix en indivision ; date de remise saisissable ; poids des ventes selon leur ancienneté ; rédaction assistée des points forts et faibles.
