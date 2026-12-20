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

## 19. Ce que le professionnel du métier attendait, et le dossier du vendeur (19 décembre 2026)

- Fiche personne : second téléphone, « décide avec », adresse postale, logement actuel ; pour un acheteur : budget, communes, financement annoncé, apport, et le justificatif **vu** (ce que c'était, par qui, quand ; la pièce n'est pas gardée). Courriel à la saisie d'une demande.
- Visite à venir : confirmer, déplacer, annuler (qui annule, pourquoi) ; appel du visiteur et du vendeur depuis l'écran. Une visite annulée reste à l'historique et ne demande pas de retour. Le retour de visite note aussi l'avis sur le prix.
- Compte rendu au vendeur : chaque contrôle donne sa propre alerte (visites annoncées ≠ enregistrées, aucun retour saisi, ton enthousiaste sans intérêt fort, financement dit vérifié sans justificatif, prix jugé trop élevé non repris, demandes et vues non relevées par le logiciel). Une alerte ne bloque pas, mais la validation est refusée tant que l'agent n'a pas coché « J'ai vérifié ». Demandes et vues se corrigent avec le texte.
- Mandat : terme à trois mois de date à date, jours restants sur la fiche ; à 30 jours du terme, « Aujourd'hui » propose de prévoir le point avec le vendeur.
- Estimation : références de l'agent en trois états. Seule une vente à l'acte signé entre dans les repères ; « sous compromis » et « à vendre » sont montrés à part. La note de l'agent sur une référence n'est jamais montrée au vendeur. « Pourquoi ce prix » est exigé quand le prix conseillé est en haut ou en bas des repères. La date de présentation se saisit (30 jours en arrière au plus).
- Dossier d'estimation pour le vendeur : page à montrer puis PDF (A4, folioté). Pas de PDF tant que l'estimation est en brouillon (filigrane à l'impression) ni tant que le nom, le siège et la carte professionnelle de l'agence ne sont pas dans les réglages (`agence_nom`, `agence_siege`, `agence_carte`, `agence_telephone`, `agence_courriel`).
- À faire relire par l'avocat avant de remettre un dossier à un vrai client : liste complète des mentions obligatoires (forme sociale, RCS, garantie financière ou non-détention de fonds, médiateur), conditions de réutilisation des ventes publiques dans un document remis (rue, surface, prix), accord des clients pour citer une vente de l'agence, formule « ne sont dus que si la maison se vend » face à la clause d'exclusivité, droit de rétractation d'un mandat signé à domicile, dernier jour exact du mandat.
- Restes notés : filtre des maisons « à vendre » par taille, plusieurs propriétaires nommés sur le dossier, avertissement quand un dossier a plus de trois mois, « à vérifier » sur les tuiles demandes et vues, réglages de l'agence modifiables depuis un écran.

## 20. Préparer et signer le mandat (20 décembre 2026)

- Module `agence/mandats.py`, écran `/agence/maisons/<pk>/mandat/`. L'ordre est imposé : 1) préparation (prix, fiche d'information, barème et formulaire de rétractation remis, personnes qui signent avec leur titre vu et leur contrôle d'identité) ; 2) **numéro pris au registre avant la signature**, pour être reporté sur l'exemplaire du vendeur (prix et personnes figés dès cet instant, même face à une nouvelle estimation) ; 3) signatures de chacun, signature pour l'agence, exemplaire laissé ; 4) « Le mandat est signé ». Un numéro resté sans signature reste au registre, le mandat passe « à suivre » ; un nouveau mandat prend le numéro suivant.
- Rétractation : le jour de la signature ne compte pas, le délai va jusqu'au soir du quatorzième jour, reporté au premier jour ouvrable s'il tombe un samedi, un dimanche ou un jour férié (`horaires.est_ferie`). C'est la date d'envoi qui compte. Les délais partent de la dernière signature, agence comprise. Après la signature, une tâche « Délai de rétractation passé : préparer la mise en vente » est créée au lendemain.
- Contrôle d'identité (lutte contre le blanchiment) : type de pièce et naissance (ni copie ni numéro gardés), trois signaux qui interdisent le risque « faible », lien vers le registre des gels, case jamais précochée. Chaque validation crée une ligne, rien n'est écrasé. Un refus se note à tout moment. Seul le titulaire de la carte lève un refus, accepte un risque élevé, une personne exposée, une société aux détenteurs inconnus, ou reprend un contrôle qu'il avait tranché. Celui qui signe pour un autre (dirigeant, tuteur, mandataire) est contrôlé aussi.
- Titres : seul, époux, indivision, usufruit, succession, société, tutelle, curatelle, conjoint non propriétaire. Une société ou un majeur sous tutelle ne signe pas lui-même ; en curatelle les deux signent. Dès qu'un contrôle existe, seul le titulaire retire une personne.
- Non fait ici : le texte du mandat (avocat), la signature en ligne (dépense, décision de David), la copie des pièces, l'avenant.
- Pour l'avocat : numéro pris avant la signature et mention à porter pour un numéro non signé ; formulaire de rétractation et reçu de remise ; accord du conjoint non propriétaire dès le mandat ; autorisation du juge en tutelle et curatelle ; permis de conduire comme pièce ; conservation d'une copie de la pièce et durée de conservation des contrôles ; société dont les détenteurs restent inconnus ; habilitation de la négociatrice à signer.
- Restes de confort : habilitation familiale et mandat de protection future, forme, siège et RCS d'une société à recopier, noms figés à l'écran après signature, nouveau contrôle exigé pour un nouveau mandat ancien, écran pour lever un verrou avec motif.

## 21. Pièces et diagnostics (20 décembre 2026)

- Module `agence/pieces.py`, écran `/agence/maisons/<pk>/pieces/`. Un catalogue (dix diagnostics, treize papiers) et onze questions sur la maison disent ce qui est dû, pour quand (annonce, compromis, utile) et par qui (diagnostiqueur, vendeur, agence). Les durées de validité sont calculées : performance énergétique dix ans (et rien d'avant le 1er juillet 2021), audit cinq ans, électricité, gaz et fosse trois ans, état des risques et termites six mois, plomb un an s'il y en a, amiante d'avant avril 2013 à refaire. Une pièce périmée redevient un manque ; elle prévient 45 jours avant.
- Par prudence, l'amiante (1997-1999) et le plomb (1949-1950) sont dus quand l'année tombe près de la limite, et se laissent écarter à la main avec un motif.
- **Zones à termites** : réglage de l'agence (débuts de codes postaux), réservé au titulaire de la carte, vide au départ. Le classement de tout le département 13 n'a pas pu être vérifié à la source : c'est au titulaire de le confirmer d'après l'arrêté du préfet. Le réglage l'emporte sur un ancien « non ».
- Les diagnostics se commandent en une fois (refusé tant qu'une question qui les touche est sans réponse, ou pendant le délai de rétractation sans demande écrite) ; le rapport du cabinet se range en une fois, un seul fichier montré par plusieurs lignes. Fichiers : PDF, JPEG ou PNG vérifiés par leurs premiers octets, 15 Mo, nom non devinable, effacés quand plus aucune ligne ne les montre. Dépôt local `depot/` (réglage `DEPOT_PIECES`), à remplacer par un stockage en ligne avant la mise en service.
- Le verrou de l'annonce s'appuie sur ces pièces : performance énergétique, état des risques, audit s'il est dû.
- **Ce que le vendeur reçoit** : demande de documents, accusé de réception, annonce du passage, arrivée des rapports, rappel ; version courte par SMS. Jamais écrit en direct à une personne protégée ni à une société (on nomme le représentant). Échéances en jour ouvré. Un appel promis dans un message devient une tâche. Pour l'instant la négociatrice envoie ces textes depuis son téléphone ; l'envoi par le logiciel viendra avec l'étape « messages ».
- « Transmettre le dossier » : un fichier pour le notaire (toutes les pièces reçues), un pour un visiteur (performance énergétique, audit, état des risques).
- Relecteurs, quatre tours, avec pour la première fois le client de l'agence : expert immobilier praticité 9 et utilité 9 (logiciel entier 4,5 : il manque l'annonce, les acheteurs, les offres) ; directeur artistique 9 ; client vendeur 9 ; contradicteur, tous les bloquants corrigés et testés.
- Qui paie les diagnostics : **le vendeur** (décision de David, 20 décembre 2026). C'est lui qui doit les fournir à l'acheteur (service-public.gouv.fr, fiche F10798). Les messages le disent : devis transmis avant la commande, facture adressée au vendeur par le diagnostiqueur. Pour l'avocat : l'agence commande-t-elle au nom du vendeur sur son accord écrit, et aucune rémunération de l'agence par le diagnostiqueur (indépendance).
- Pour l'avocat : phrase sur le délai de rétractation et la demande écrite dans le message au vendeur ; « cela n'empêche pas la vente » à l'arrivée des rapports ; phrase de confidentialité ; durée de conservation des pièces ; textes d'aide sur les validités.
- Restes de confort : corriger une date sans redéposer le fichier ; numéro du diagnostic de performance énergétique obligatoire ; audit exigé à la première visite plutôt qu'à l'annonce ; un seul PDF pour le visiteur ; validité recalculée à la date du compromis (étape « offres ») ; durée de validité du contrôle de raccordement ; lecture automatique du rapport par l'IA ; échéance repoussée après les fêtes.

## 22. Annonce de la maison (20 décembre 2026)

- Module `agence/annonces.py`, vues `agence/vues_annonce.py`, écrans `/agence/maisons/<pk>/annonce/` (photos, chiffres, texte, aperçu, accord), migrations 0010 et 0011. L'annonce n'existe qu'une fois le mandat signé, au prix du mandat, honoraires à la charge du vendeur.
- Cinq points : photos (5 au moins, 12 conseillées ; chaque photo est refaite à l'import : redressée, réduite à 2 400 px, sans données de prise de vue ni de lieu), la maison en chiffres, titre et texte, mentions obligatoires, accord du vendeur.
- Mentions ajoutées d'office sous le texte, jamais tapées : prix et « honoraires à la charge du vendeur », surface et composition, classes énergie et climat avec leurs chiffres, dépense d'énergie estimée et année de référence, mention des classes F et G, copropriété (lots, quote-part du budget prévisionnel, procédure), obligation de débroussaillement, renvoi à Géorisques, identité de l'agence, référence. Source : service-public.gouv.fr, fiche F32061.
- Contrôle du texte, bloquant : passage entre crochets, téléphone, courriel ou lien, mot propre à la rue du vendeur, mots qui choisissent l'acheteur. Déconseillé seulement : mots d'urgence, majuscules.
- L'accord du vendeur est écrit et vaut pour une version exacte (empreinte du titre, du texte, du prix, des photos et de leur ordre, des chiffres et des mentions). Tout changement le fait retomber, y compris un diagnostic remplacé. La version envoyée est gardée elle aussi : modifiée avant sa réponse, elle est à renvoyer.
- Ce que le vendeur a lu de la suite est gardé à l'envoi et tenu : avant-première de trois jours ouvrés pleins s'il y a des acheteurs inscrits dont le budget (95 % à 150 % du prix) et la commune correspondent, sinon mise en ligne directe. Pas de mise en ligne avant la date donnée, même après une suspension.
- Mise en ligne à la main dans cette version : le logiciel prépare le titre, le texte avec ses mentions et les photos en un fichier ; l'agent note chaque site et son lien. Le dépôt automatique et le choix des portails sont une dépense : décision de David, non posée.
- Annonce modifiée alors qu'elle est diffusée : alerte, tâche dans la liste du jour, les sites gardent la version validée jusqu'au nouvel accord (seules les mentions légales se reportent tout de suite), puis tâche de report. Annonce suspendue ou retirée, mandat qui cesse : chaque site reste noté « à enlever » jusqu'à ce que l'agent dise « c'est enlevé ». Une annonce retirée pendant le mandat peut se préparer de nouveau une fois enlevée des sites.
- Le texte est proposé à partir de la fiche, sans IA pour l'instant : la rédaction par l'IA viendra avec le module IA (plafond, journal, filtre des données personnelles).
- Relecteurs, trois tours, avec le client de l'agence en vendeur et en acheteur : expert immobilier praticité 7,5 / 8,5 / 9 et utilité 8 / 8,5 / 9 (logiciel entier 8,5 selon lui, à prendre avec prudence) ; directeur artistique 8,4 / 8,8 / 9 ; vendeur 7,5 / 8,5 / 9 ; acheteur 6,5 / 8 / 9 ; contradicteur 8, 9 puis 5 bloquants, tous corrigés et testés.
- Pour l'avocat : formule du prix quand les honoraires sont à la charge du vendeur (arrêté du 10 janvier 2017) et phrase de l'aperçu « aucuns frais d'agence à ajouter » ; mention de débroussaillement dans l'annonce ; forme de l'accord écrit du vendeur et durée de sa conservation ; droits sur les photos ; mentions d'identité de l'agence ; mention d'un agent commercial le jour où l'agence en recrute.
- Restes de confort : glisser les photos pour les ranger ; accord noté vendeur par vendeur ; message préparé pour les acheteurs de l'avant-première (étape « acheteurs et visites ») ; lien direct de la tâche vers l'annonce ; message « la nouvelle version est en ligne » ; nom de rue de moins de quatre lettres ; suspension courte sans enlever des sites.

## 23. Acheteurs et visites (20 décembre 2026)

- Module `agence/visites.py`, vues `agence/vues_visites.py`, écrans `/agence/maisons/<pk>/acheteurs/`, `/agence/visites/nouvelle/`, `/agence/visites/<pk>/` (fiche, `modifier/`, `retour/`), migrations 0012 à 0015. Une maison ne se visite qu'avec une annonce validée par le vendeur.
- Acheteurs d'une maison : les acheteurs inscrits dont le budget et les communes correspondent ; un message de proposition n'est préparé que pour ceux qui ont dit oui aux messages, les autres s'appellent. Une demande entrante se rattache à la fiche que son auteur a le droit de voir ; sinon fiche à part et tâche « Même personne ? » pour le seul titulaire.
- Ordre imposé d'une visite : le vendeur donne son accord sur le moment (sans le nom du visiteur) ; puis un seul message au visiteur, avec le rendez-vous, l'adresse, les diagnostics, ce qui sera résumé au vendeur, et la reconnaissance de visite à approuver par « Lu et approuvé » ; confirmation au vendeur avec ses consignes d'accès ; rappel de la veille aux deux. Rien ne part au visiteur avant le oui du vendeur, diagnostics compris.
- Reconnaissance de visite : le texte gardé est celui qui est parti (empreinte de l'écran vérifiée au moment de noter l'envoi) ; ce qui est approuvé par SMS ou courriel est ce texte ; « sur place » ne se note que le jour de la visite ; si la fiche change (nom, accompagnant, prix), le message est à renvoyer ; un autre jour, elle est à refaire approuver. Les diagnostics ne sont attestés que s'ils sont notés comme remis.
- Financement : déclaré à la première visite, sans obligation ; justificatif vu avant une seconde visite (passage en force réservé et tracé).
- Déplacer ou annuler : on indique qui le demande ; chacun lit le dernier moment qu'on lui a réellement dit ; les motifs sont une liste fermée, rien de personnel n'est gardé ; ce qui est écrit au vendeur et au visiteur dit la même chose ; une promesse (« je vous écris d'ici… ») n'est écrite que si une tâche la porte. Deux reports de suite demandés par deux personnes ne sont attribués à personne ; une durée connue du vendeur ne change pas seule. Un rendez-vous à heure fixe trop proche avertit sans bloquer, et l'accord donné pour un moment ne vaut pas pour un autre.
- Retour de visite : intérêt, avis sur le prix, freins, suite et date du rappel ; le texte pour le vendeur est refusé s'il contient le nom du visiteur ou de son accompagnant, son téléphone, son courriel ou son budget, et il est relu au moment de l'envoi. « À ne pas transmettre au vendeur » se note sur la fiche de visite et au retour, et se rappelle en alerte. Le retour ne se réécrit plus une fois envoyé. Merci au visiteur avec la suite.
- « Aujourd'hui » : visites à préparer (geste suivant), retours à saisir, retours à envoyer, rappels de la veille.
- Les messages sont préparés par le logiciel, sans IA pour l'instant, et envoyés par l'agent depuis son téléphone ; l'envoi automatique viendra avec l'étape « messages ».
- Relecteurs, cinq passages, avec le client de l'agence en vendeur et en acheteuse : expert immobilier praticité 9 et utilité 9 (logiciel entier 8,5 selon lui) ; directeur artistique 8,7 puis 9,1 ; vendeur 9 ; acheteuse 8,8 puis 9,1 ; contradicteur : 7 bloquants au quatrième passage, tous corrigés et testés (184 tests).
- Pour l'avocat : valeur du « Lu et approuvé » (SMS, courriel, sur place) et texte de la reconnaissance de visite (« par notre intermédiaire », durée, « si l'agence doit prouver ») ; envoi du dossier des diagnostics (adresse, nom du propriétaire) avant la reconnaissance ; preuve de l'accord aux messages ; appel d'un acheteur sans accord écrit ; mentions de signature ; justificatif de financement ; nom des visiteurs donné au vendeur ; note interne et droit d'accès ; effacement des coordonnées et des notes de recherche ; motifs sensibles.
- Restes de confort : redire dans le merci qu'un point peut rester entre nous (à n'écrire que si le retour n'est pas encore parti) ; phrase sur le retour au vendeur dans la confirmation de seconde visite ; suite annoncée au visiteur quand la maison ne se visite plus ou après une erreur de saisie ; « facultatif » sur la ligne du libellé à 320 px ; adresse tronquée dans la carte du rappel ; champs de date au format du téléphone ; repli du long message ; « propriétaire présent » ; rendez-vous posé sur une visite (étape « agenda ») ; coupure du premier message pour SMS ; message automatique si le retour tarde ; justificatif en liste fermée.

## 24. Messages et envoi du compte rendu (20 décembre 2026)

- Chaque lundi, le logiciel prépare pour chaque mandat signé le point de la semaine écoulée, d'après ce qui est enregistré et rien d'autre : état de l'annonce, acheteurs à qui la maison a été proposée, visites tenues (seulement celles que le vendeur avait acceptées), retours, freins, annulations connues du vendeur, visites à venir, pièces qui manquent. Il ne donne pas de conseil : l'agent ajoute son avis avec « Corriger ». Une semaine manquée est rattrapée ; un mandat arrivé à son terme n'annonce pas de point suivant.
- Le texte suit les faits tant qu'il n'est ni repris ni validé. On ne valide que le texte que l'écran montrait, et on ne note comme envoyé que le message que l'écran montrait (empreinte dans le formulaire) : si un fait ou une correction est arrivé entre-temps, le logiciel refuse et réaffiche. Validé, le point peut se rouvrir ; envoyé, il ne change plus et le texte parti est gardé mot pour mot dans l'historique de la maison et de chaque vendeur, avec le canal (courriel ou SMS).
- Ce que le vendeur ne lit jamais : le nom d'un visiteur ou de son accompagnant, son téléphone, son courriel, son budget (y compris « 950 k€ », « 0,95 M€ »), ni ce que le visiteur a demandé de taire, repris mot pour mot. Le contrôle vaut pour le texte préparé, le texte corrigé à la main, un retour ancien et un message libre. Les mots que le logiciel écrit lui-même (jours, mois, formules) ne bloquent pas un point quand un visiteur s'appelle Dimanche ou Avril, sauf écrits comme un nom en pleine phrase.
- Promesses : chaque point annonce le suivant à sa date (« Prochain point lundi 28 décembre », jour ouvré) ; un retour manquant est promis « au plus tard » à cette date et rappelé à l'agent ; une nouvelle visite sans retour demande d'appeler avant d'envoyer ; l'avis sur le prix n'est chiffré qu'à partir de trois retours ; la liste des pièces n'est pas répétée tant qu'elle n'a pas changé (renvoi au point qui la donnait) ; pour les diagnostics, « rien n'est commandé sans votre accord sur le devis ». Le point est en retard après le mardi.
- Vendeur protégé ou représenté : le point est remis à son représentant, jamais envoyé en direct. Cloisonnement : un négociateur ne voit et n'envoie que les points de ses mandats et maisons.
- « Écrire » depuis la fiche d'une personne : message libre ou modèles (confirmer un rendez-vous, pas joint, après l'estimation, où en est la recherche), avec une porte de sortie ; pas de relance d'un acheteur qui a retiré son accord, pas deux relances dans le mois ; rien ne part avec un passage entre crochets ; tout message noté comme envoyé est gardé et se relit depuis l'historique. Les messages des étapes précédentes (pièces, annonce, visites) y sont gardés aussi.
- Le message de merci au visiteur dit désormais qu'il peut demander qu'un point reste entre l'agence et lui, tant que rien n'est parti chez le vendeur.
- Le logiciel n'envoie toujours rien lui-même : il ouvre le courriel ou le SMS du téléphone, ou copie le texte. L'envoi automatique et la rédaction par l'IA restent à décider (dépense, abonnement).
- Relecteurs, quatre passages, avec le client de l'agence en vendeur et en acheteuse : expert immobilier praticité 8,6 / 9,1 / 9,3, utilité 8,4 / 8,8 / 9,2 (logiciel entier 7,6 selon lui au dernier passage : il manque l'agenda, les offres, le suivi jusqu'à l'acte et les chiffres) ; directeur artistique 8,7 / 8,9 / 9 ; vendeur 7,5 / 8,5 / 8,5 / 9 ; acheteuse 7 / 8 / 8,5 / 9 ; contradicteur 7, 5 puis 3 bloquants, tous corrigés et testés (206 tests), pas de passage supplémentaire.
- Pour l'avocat : relance écrite d'un acheteur sans accord aux messages ; durée de conservation des messages gardés ; message libre au vendeur ; point remis à un représentant (vaut-il information du vendeur ?) ; un visiteur qui fait une offre doit-il être nommé au vendeur ; « Votre mandat est arrivé à son terme » en cas de reconduction ; valeur de preuve du texte gardé quand l'envoi part du téléphone de l'agent.
- À trancher par le fondateur, sans urgence : un frein coché (« les travaux ») est dit au vendeur même si le visiteur a demandé de taire ce sujet, seule l'alerte à cocher protège ; un négociateur peut écrire à une personne sans attribution.
- Restes de confort : « 3 visites, dont une seconde visite » ; forme courte des pièces qui redit « je m'en occupe » ; alerte « à taire » pour les visites des semaines précédentes et consignes de moins de cinq lettres ; « rang » d'une visite qui compte une visite non acceptée ; message libre refusé à tort si un visiteur s'appelle Dimanche ; point validé le lundi et envoyé plus tard sans recontrôle des faits ; retour saisi après l'envoi du point non repris dans le suivant (l'envoi séparé tient la promesse) ; second visiteur d'une visite non contrôlé (aucun écran n'en ajoute) ; double appui simultané sur un message libre ; plus de deux semaines sans ouvrir le logiciel ; numéro des acheteurs dans l'alerte ; « texte long : préférez le courriel » sous le SMS ; lien vers le point suivant après l'envoi ; noms des sites en minuscules ; ancien compte rendu « rédigé par l'IA » de la démonstration ; « Mandat n° 1 » coupé à 320 px ; point médian de la signature sur l'écran « Écrire » ; cumul des visites depuis la mise en vente (étape « chiffres »).
