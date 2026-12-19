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
