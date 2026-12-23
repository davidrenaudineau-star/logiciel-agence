"""Les fiches du logiciel de l'agence.

Chaque classe correspond à une fiche du document « Du premier contact à l'acte ».
Les règles (états, verrous, cloisonnement) sont dans etats.py, verrous.py et acces.py.
"""

import re

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

DELAI_RETRACTATION_MANDAT_JOURS = 14


def normaliser_telephone(numero):
    chiffres = re.sub(r"\D", "", numero or "")
    if chiffres.startswith("0033"):
        chiffres = chiffres[4:]
    elif chiffres.startswith("33") and len(chiffres) == 11:
        chiffres = chiffres[2:]
    elif chiffres.startswith("0"):
        chiffres = chiffres[1:]
    return chiffres


def sans_accents(texte):
    """« Éguilles » et « eguilles » doivent se trouver l'un l'autre."""
    import unicodedata
    decompose = unicodedata.normalize("NFKD", (texte or "").lower())
    return "".join(c for c in decompose if not unicodedata.combining(c))


def normaliser_courriel(adresse):
    return (adresse or "").strip().lower()


def cle_de_commune(nom):
    """« Aix-en-Provence », « AIX EN PROVENCE » et « aix en provence » sont la même commune."""
    return " ".join(sans_accents(nom or "").replace("-", " ").split())


class Utilisateur(AbstractUser):
    class Role(models.TextChoices):
        TITULAIRE = "titulaire", "Titulaire de la carte"
        NEGOCIATEUR = "negociateur", "Négociateur"
        CLIENT = "client", "Client"

    role = models.CharField(max_length=20, choices=Role.choices, default=Role.CLIENT)
    telephone = models.CharField(max_length=30, blank=True)  # le numéro que le client appelle
    # Le secret de l'adresse où le téléphone de l'agent relit son agenda (vide tant qu'il ne l'a pas demandé).
    jeton_agenda = models.CharField(max_length=64, blank=True, db_index=True)
    # L'espace d'un client s'ouvre par un lien personnel : on n'en garde que l'empreinte, et sa date de fin.
    jeton_espace = models.CharField(max_length=64, blank=True, db_index=True)
    espace_jusqu_au = models.DateField(null=True, blank=True)
    espace_vu_le = models.DateTimeField(null=True, blank=True)  # sa dernière visite
    personne = models.OneToOneField(
        "Personne", null=True, blank=True, on_delete=models.SET_NULL, related_name="compte"
    )

    @property
    def est_de_l_agence(self):
        return self.role in (self.Role.TITULAIRE, self.Role.NEGOCIATEUR)


class AvecResponsable(models.Model):
    """Chaque fiche porte son responsable dès la version 1."""

    responsable = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class Personne(AvecResponsable):
    """Une personne n'a pas de rôle : elle peut vendre une maison et en acheter une autre."""

    civilite = models.CharField(max_length=10, blank=True)  # « Monsieur », « Madame » : pour écrire au client
    prenom = models.CharField(max_length=80, blank=True)
    nom = models.CharField(max_length=120)
    courriel = models.EmailField(blank=True)
    telephone = models.CharField(max_length=30, blank=True)
    courriel_normalise = models.CharField(max_length=254, blank=True, db_index=True, editable=False)
    telephone_normalise = models.CharField(max_length=20, blank=True, db_index=True, editable=False)
    origine = models.CharField(max_length=40, blank=True)
    telephone_2 = models.CharField(max_length=30, blank=True)
    conjoint = models.CharField(max_length=120, blank=True)  # prénom et nom de la personne qui décide avec elle
    situation = models.CharField(max_length=160, blank=True)  # locataire, propriétaire, bail jusqu'à…
    adresse = models.CharField(max_length=250, blank=True)  # où lui écrire : pas forcément la maison à vendre
    ne_le = models.DateField(null=True, blank=True)  # pour le contrôle d'identité et le texte du mandat
    ne_a = models.CharField(max_length=80, blank=True)
    cle_recherche = models.CharField(max_length=460, blank=True, editable=False)

    def save(self, *args, **kwargs):
        self.courriel_normalise = normaliser_courriel(self.courriel)
        self.telephone_normalise = normaliser_telephone(self.telephone)[:20]
        self.cle_recherche = sans_accents(f"{self.prenom} {self.nom} {self.courriel} {self.conjoint}")[:460]
        super().save(*args, **kwargs)

    @classmethod
    def doublons_possibles(cls, courriel="", telephone=""):
        """Les fiches qui ont le même courriel ou le même téléphone : « même personne ? »"""
        filtre = models.Q(pk__in=[])
        if normaliser_courriel(courriel):
            filtre |= models.Q(courriel_normalise=normaliser_courriel(courriel))
        if normaliser_telephone(telephone):
            filtre |= models.Q(telephone_normalise=normaliser_telephone(telephone))
        return cls.objects.filter(filtre)

    def __str__(self):
        return f"{self.prenom} {self.nom}".strip()


class Accord(models.Model):
    """Ce qu'une personne a accepté de recevoir, par quel canal, et quand elle l'a retiré."""

    class Canal(models.TextChoices):
        COURRIEL = "courriel", "Courriel"
        SMS = "sms", "SMS"
        TELEPHONE = "telephone", "Téléphone"

    personne = models.ForeignKey(Personne, on_delete=models.CASCADE, related_name="accords")
    finalite = models.CharField(max_length=40)  # alertes, chiffres de la commune, avis...
    canal = models.CharField(max_length=20, choices=Canal.choices)
    donne_le = models.DateTimeField(default=timezone.now)
    source = models.CharField(max_length=80)
    texte_accepte = models.TextField()
    retire_le = models.DateTimeField(null=True, blank=True)


class Maison(AvecResponsable):
    adresse = models.CharField(max_length=200)
    code_postal = models.CharField(max_length=5)
    commune = models.CharField(max_length=80)
    surface_m2 = models.PositiveIntegerField(null=True, blank=True)
    terrain_m2 = models.PositiveIntegerField(null=True, blank=True)
    description = models.TextField(blank=True)
    classe_energie = models.CharField(max_length=1, blank=True)
    classe_climat = models.CharField(max_length=1, blank=True)
    depenses_energie = models.CharField(max_length=80, blank=True)
    risques_renseignes = models.BooleanField(default=False)
    debroussaillement = models.BooleanField(null=True, blank=True)  # None = question pas encore posée
    audit_energetique_fourni = models.BooleanField(default=False)
    points_douteux = models.TextField(blank=True)
    photo = models.CharField(max_length=300, blank=True)  # emplacement de la photo principale
    # Ce qui dit quels diagnostics sont dus. None = la question n'a pas encore été posée au vendeur.
    annee_construction = models.PositiveSmallIntegerField(null=True, blank=True)
    electricite_ancienne = models.BooleanField(null=True, blank=True)  # installation de plus de quinze ans
    gaz_ancien = models.BooleanField(null=True, blank=True)  # installation de gaz de plus de quinze ans
    assainissement_individuel = models.BooleanField(null=True, blank=True)  # fosse, pas de tout-à-l'égout
    zone_termites = models.BooleanField(null=True, blank=True)  # commune visée par un arrêté préfectoral
    consignes_visite = models.CharField(max_length=300, blank=True)  # clés, alarme, chien, vendeur présent ou non
    piscine = models.BooleanField(null=True, blank=True)
    lotissement = models.BooleanField(null=True, blank=True)  # règlement, cahier des charges, association
    copropriete = models.BooleanField(null=True, blank=True)  # parties communes et charges : un autre dossier
    travaux_recents = models.BooleanField(null=True, blank=True)  # gros travaux de moins de dix ans
    panneaux_solaires = models.BooleanField(null=True, blank=True)
    forage = models.BooleanField(null=True, blank=True)  # forage ou puits
    cuve = models.BooleanField(null=True, blank=True)  # cuve à fioul ou citerne de gaz
    # Ce que le DPE dit en chiffres : l'annonce et les sites d'annonces les demandent.
    dpe_consommation = models.PositiveSmallIntegerField(null=True, blank=True)  # kWh par m² et par an
    dpe_emissions = models.PositiveSmallIntegerField(null=True, blank=True)  # kg de CO2 par m² et par an
    dpe_depense_min = models.PositiveIntegerField(null=True, blank=True)  # euros par an
    dpe_depense_max = models.PositiveIntegerField(null=True, blank=True)
    dpe_annee_prix = models.PositiveSmallIntegerField(null=True, blank=True)  # année des prix de l'énergie retenus
    dpe_numero = models.CharField(max_length=20, blank=True)  # numéro du DPE à l'ADEME
    # Ce que l'annonce doit dire du bien : sa composition et son état.
    nombre_pieces = models.PositiveSmallIntegerField(null=True, blank=True)
    chambres = models.PositiveSmallIntegerField(null=True, blank=True)
    etat_general = models.CharField(max_length=20, blank=True)  # voir annonces.ETATS
    cle_recherche = models.CharField(max_length=300, blank=True, editable=False)

    def save(self, *args, **kwargs):
        self.cle_recherche = sans_accents(f"{self.adresse} {self.code_postal} {self.commune}")
        super().save(*args, **kwargs)

    @property
    def audit_energetique_requis(self):
        return self.classe_energie.upper() in ("E", "F", "G")

    @property
    def lieu(self):
        return ", ".join(morceau for morceau in (self.adresse, self.commune) if morceau)

    def __str__(self):
        return self.lieu


class Proprietaire(models.Model):
    """Une ligne par propriétaire : à quel titre, doit-il signer, pièce qui le prouve."""

    class Titre(models.TextChoices):
        SEUL = "seul", "Seul propriétaire"
        EPOUX = "epoux", "Époux"
        INDIVISION = "indivision", "Indivision (pacsés, concubins, famille)"
        USUFRUIT = "usufruit", "Usufruit ou nue-propriété"
        SUCCESSION = "succession", "Succession"
        SOCIETE = "societe", "Société"
        PROTEGE = "protege", "Majeur sous tutelle"
        CURATELLE = "curatelle", "Majeur sous curatelle"
        CONJOINT = "conjoint", "Conjoint non propriétaire (logement de la famille)"

    maison = models.ForeignKey(Maison, on_delete=models.CASCADE, related_name="proprietaires")
    personne = models.ForeignKey(Personne, on_delete=models.PROTECT, related_name="proprietes")
    titre = models.CharField(max_length=20, choices=Titre.choices)
    part = models.CharField(max_length=40, blank=True)
    doit_signer = models.BooleanField(default=True)
    justificatif_vu_le = models.DateField(null=True, blank=True)
    # S'il ne signe pas lui-même : qui signe pour lui, et le jour où le pouvoir écrit a été vu.
    represente_par = models.CharField(max_length=120, blank=True)
    pouvoir_vu_le = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["maison", "personne"], name="un_lien_par_personne")]


class Demande(AvecResponsable):
    personne = models.ForeignKey(Personne, on_delete=models.CASCADE, related_name="demandes")
    maison = models.ForeignKey(Maison, null=True, blank=True, on_delete=models.SET_NULL, related_name="demandes")
    canal = models.CharField(max_length=40)  # site, application, Google, Instagram, téléphone...
    objet = models.CharField(max_length=40)  # estimation, visite, question
    texte = models.TextField(blank=True)
    recue_le = models.DateTimeField(default=timezone.now)
    traitee_le = models.DateTimeField(null=True, blank=True)


class Estimation(AvecResponsable):
    maison = models.ForeignKey(Maison, on_delete=models.CASCADE, related_name="estimations")
    fourchette_basse = models.PositiveIntegerField(null=True, blank=True)
    fourchette_haute = models.PositiveIntegerField(null=True, blank=True)
    prix_conseille = models.PositiveIntegerField(null=True, blank=True)  # fixé par l'agent après visite
    remise_le = models.DateField(null=True, blank=True)
    points_forts = models.TextField(blank=True)
    points_faibles = models.TextField(blank=True)
    ecartees = models.ManyToManyField("VenteReelle", blank=True, related_name="+")  # comparables refusées par l'agent
    prix_espere = models.PositiveIntegerField(null=True, blank=True)  # ce que le vendeur a en tête, dit au rendez-vous
    justification = models.TextField(blank=True)  # pourquoi ce prix : lu par le vendeur dans le dossier
    preuves = models.JSONField(default=dict, blank=True)  # ventes et repères figés le jour de la remise


class VenteReelle(models.Model):
    """Une vente publique d'une maison seule (fichiers DVF de l'État). Une preuve de marché, jamais un prix."""

    reference = models.CharField(max_length=40, unique=True)  # identifiant de la mutation dans le fichier public
    date = models.DateField()
    prix = models.PositiveIntegerField()
    surface_m2 = models.PositiveIntegerField()
    pieces = models.PositiveSmallIntegerField(null=True, blank=True)
    terrain_m2 = models.PositiveIntegerField(default=0)
    voie = models.CharField(max_length=120, blank=True)
    code_postal = models.CharField(max_length=5, blank=True)
    commune = models.CharField(max_length=80)
    cle_commune = models.CharField(max_length=80, db_index=True, editable=False)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    # « public » : fichier de l'État. « agence » : vente que l'agent connaît. « en_vente » : bien à vendre aujourd'hui,
    # montré à part et jamais compté dans les repères (un prix affiché n'est pas un prix vendu).
    source = models.CharField(max_length=10, default="public")
    note = models.CharField(max_length=200, blank=True)
    ajoutee_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")

    class Meta:
        ordering = ["-date"]

    def save(self, *args, **kwargs):
        self.cle_commune = cle_de_commune(self.commune)
        super().save(*args, **kwargs)

    @property
    def prix_m2(self):
        return round(self.prix / self.surface_m2) if self.surface_m2 else 0

    def __str__(self):
        return f"{self.voie.title()}, {self.commune} ({self.date:%m/%Y})"


class Mandat(AvecResponsable):
    class Etat(models.TextChoices):
        DEMANDE = "demande", "Demande"
        RENDEZ_VOUS = "rendez_vous", "Rendez-vous pris"
        ESTIMEE = "estimee", "Estimée"
        SIGNE = "signe", "Mandat signé"
        RETRACTE = "retracte", "Rétracté"
        TERMINE = "termine", "Terminé sans vente"
        VENDU = "vendu", "Vendu"
        A_SUIVRE = "a_suivre", "À suivre"
        HORS_SEGMENT = "hors_segment", "Hors segment"

    maison = models.ForeignKey(Maison, on_delete=models.PROTECT, related_name="mandats")
    etat = models.CharField(max_length=20, choices=Etat.choices, default=Etat.DEMANDE)
    motif_etat = models.CharField(max_length=200, blank=True)
    numero = models.PositiveIntegerField(null=True, blank=True, unique=True)  # numéro au registre
    prix = models.PositiveIntegerField(null=True, blank=True)
    taux_honoraires = models.DecimalField(max_digits=4, decimal_places=2, default=5)
    exclusif = models.BooleanField(default=True)
    signe_hors_etablissement = models.BooleanField(default=True)  # agence sans local
    fiche_information_remise_le = models.DateTimeField(null=True, blank=True)
    bareme_remis_le = models.DateTimeField(null=True, blank=True)
    exemplaire_remis_le = models.DateTimeField(null=True, blank=True)
    formulaire_retractation_remis_le = models.DateTimeField(null=True, blank=True)
    signe_a = models.CharField(max_length=80, blank=True)  # la commune où le mandat a été signé
    agence_signe_le = models.DateTimeField(null=True, blank=True)  # signé pour l'agence, par qui en a le droit
    signe_le = models.DateTimeField(null=True, blank=True)  # date de la dernière signature
    demande_expresse_le = models.DateTimeField(null=True, blank=True)  # commencer avant la fin du délai

    @property
    def dernier_jour_retractation(self):
        """Le dernier jour où le vendeur peut envoyer sa rétractation.

        Le jour de la signature ne compte pas ; le délai va jusqu'au soir du quatorzième jour, et jusqu'au
        premier jour ouvrable suivant s'il tombe un samedi, un dimanche ou un jour férié.
        """
        if not self.signe_le or not self.signe_hors_etablissement:
            return None
        from .horaires import est_ferie
        jour = timezone.localdate(self.signe_le) + timezone.timedelta(days=DELAI_RETRACTATION_MANDAT_JOURS)
        while jour.weekday() >= 5 or est_ferie(jour):
            jour += timezone.timedelta(days=1)
        return jour

    @property
    def fin_retractation(self):
        """L'instant où le délai est passé : minuit, à la fin du dernier jour."""
        jour = self.dernier_jour_retractation
        if jour is None:
            return None
        lendemain = timezone.datetime.combine(jour + timezone.timedelta(days=1), timezone.datetime.min.time())
        return timezone.make_aware(lendemain)

    def en_retractation(self, maintenant=None):
        fin = self.fin_retractation
        return bool(fin and (maintenant or timezone.now()) < fin)

    def signataires_manquants(self):
        signes = set(self.signatures.values_list("proprietaire_id", flat=True))
        # Chacun a sa ligne de signature : la sienne, ou celle de la personne qui signe pour lui.
        return [p for p in self.maison.proprietaires.all() if p.pk not in signes]


class SignatureMandat(models.Model):
    mandat = models.ForeignKey(Mandat, on_delete=models.CASCADE, related_name="signatures")
    proprietaire = models.ForeignKey(Proprietaire, on_delete=models.PROTECT)
    signe_le = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["mandat", "proprietaire"], name="une_signature_par_proprietaire")]


class Avenant(AvecResponsable):
    mandat = models.ForeignKey(Mandat, on_delete=models.PROTECT, related_name="avenants")
    numero = models.PositiveIntegerField(null=True, blank=True, unique=True)
    nouveau_prix = models.PositiveIntegerField(null=True, blank=True)
    objet = models.CharField(max_length=200, default="Baisse de prix")
    signe_par_tous_le = models.DateTimeField(null=True, blank=True)


class EntreeRegistre(models.Model):
    """Le registre des mandats : numéros qui se suivent, rien de modifiable ni d'effaçable."""

    numero = models.PositiveIntegerField(unique=True, editable=False)
    inscrit_le = models.DateTimeField(default=timezone.now, editable=False)
    nature = models.CharField(max_length=20)  # mandat, avenant, clôture
    mandat = models.ForeignKey(Mandat, on_delete=models.PROTECT, related_name="entrees_registre")
    contenu = models.JSONField(default=dict)  # copie figée de ce qui a été signé

    class Meta:
        ordering = ["numero"]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Une entrée du registre ne se modifie pas.")
        with transaction.atomic():
            derniere = EntreeRegistre.objects.select_for_update().order_by("-numero").first()
            self.numero = (derniere.numero if derniere else 0) + 1
            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Une entrée du registre ne s'efface pas.")


class Controle(models.Model):
    """Contrôle contre le blanchiment. La décision est toujours humaine."""

    personne = models.ForeignKey(Personne, on_delete=models.PROTECT, related_name="controles")
    maison = models.ForeignKey(Maison, on_delete=models.PROTECT, related_name="controles")
    pieces_vues = models.TextField(blank=True)  # ce qui a été vu, et où la copie est gardée
    niveau_risque = models.CharField(max_length=20, blank=True)
    gel_avoirs_verifie_le = models.DateField(null=True, blank=True)
    piece_type = models.CharField(max_length=30, blank=True)  # le type de pièce vue ; sa copie est dans CopiePiece
    questions = models.JSONField(default=dict, blank=True)  # les réponses qui guident le niveau de risque
    refuse = models.BooleanField(default=False)  # l'agent a refusé d'aller plus loin
    decision = models.CharField(max_length=200, blank=True)
    valide_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    valide_le = models.DateTimeField(null=True, blank=True)

    @property
    def valide(self):
        return bool(self.valide_par_id and self.valide_le and self.gel_avoirs_verifie_le and not self.refuse)


class CopiePiece(models.Model):
    """La copie de la pièce d'identité vue au contrôle : la loi demande de la garder cinq ans. Jamais montrée au client."""

    controle = models.ForeignKey(Controle, on_delete=models.PROTECT, related_name="copies")
    fichier = models.CharField(max_length=200)
    genre = models.CharField(max_length=10)
    empreinte = models.CharField(max_length=64)
    pour = models.CharField(max_length=80, blank=True)  # à qui est la pièce, quand ils sont plusieurs
    deposee_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    deposee_le = models.DateTimeField()


class Piece(models.Model):
    class Visibilite(models.TextChoices):
        AGENCE = "agence", "Agence seulement"
        VENDEUR = "vendeur", "Agence et vendeur"
        ACHETEUR = "acheteur", "Agence, vendeur et acheteurs en visite"

    class Etat(models.TextChoices):
        A_DEMANDER = "a_demander", "À demander"
        DEMANDEE = "demandee", "Demandée"
        RECUE = "recue", "Reçue"
        SANS_OBJET = "sans_objet", "Sans objet"

    maison = models.ForeignKey(Maison, on_delete=models.CASCADE, related_name="pieces")
    type = models.CharField(max_length=60)
    cle = models.CharField(max_length=30, blank=True, db_index=True)  # la ligne de la liste (agence/pieces.py)
    etat = models.CharField(max_length=20, choices=Etat.choices, default=Etat.RECUE)
    fichier = models.CharField(max_length=300, blank=True)  # emplacement dans le stockage
    nom_fichier = models.CharField(max_length=120, blank=True)
    demandee_le = models.DateField(null=True, blank=True)
    recue_le = models.DateField(null=True, blank=True)
    date_document = models.DateField(null=True, blank=True)  # le jour où le diagnostic a été fait
    resultat = models.CharField(max_length=20, blank=True)  # absence, présence, anomalies…
    note = models.CharField(max_length=200, blank=True)
    ajoutee_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    valable_jusqu_au = models.DateField(null=True, blank=True)
    visibilite = models.CharField(max_length=20, choices=Visibilite.choices, default=Visibilite.AGENCE)
    deposee_par = models.ForeignKey(Personne, null=True, blank=True, on_delete=models.SET_NULL)
    cabinet = models.CharField(max_length=80, blank=True)  # le diagnostiqueur à qui c'est commandé
    visite_le = models.DateField(null=True, blank=True)  # le jour où il passe chez le vendeur
    visite_heure = models.TimeField(null=True, blank=True)
    vendeur_prevenu_le = models.DateField(null=True, blank=True)  # accusé de réception, ou date de passage annoncée

    class Meta:
        constraints = [models.UniqueConstraint(fields=["maison", "cle"], condition=~models.Q(cle=""),
                                               name="une_piece_par_ligne")]


class Feuille(models.Model):
    """Un fichier d'une pièce : un PDF entier, ou la photo d'une page. Une pièce peut en avoir plusieurs."""
    piece = models.ForeignKey(Piece, on_delete=models.CASCADE, related_name="feuilles")
    fichier = models.CharField(max_length=300)  # emplacement dans le stockage
    nom = models.CharField(max_length=120, blank=True)
    empreinte = models.CharField(max_length=64, blank=True)  # pour ne pas ranger deux fois le même fichier
    ajoutee_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pk"]


class Annonce(AvecResponsable):
    class Etat(models.TextChoices):
        PREPARATION = "preparation", "En préparation"
        AVANT_PREMIERE = "avant_premiere", "En avant-première"
        EN_LIGNE = "en_ligne", "En ligne"
        SUSPENDUE = "suspendue", "Suspendue"
        RETIREE = "retiree", "Retirée"

    mandat = models.OneToOneField(Mandat, on_delete=models.PROTECT, related_name="annonce")
    etat = models.CharField(max_length=20, choices=Etat.choices, default=Etat.PREPARATION)
    motif_etat = models.CharField(max_length=200, blank=True)
    texte = models.TextField(blank=True)
    prix_affiche = models.PositiveIntegerField(null=True, blank=True)
    honoraires_a_la_charge_de = models.CharField(max_length=20, blank=True)  # vendeur ou acheteur
    validee_par_le_vendeur_le = models.DateTimeField(null=True, blank=True)
    titre = models.CharField(max_length=90, blank=True)
    envoyee_au_vendeur_le = models.DateTimeField(null=True, blank=True)
    accord_comment = models.CharField(max_length=120, blank=True)  # par quel écrit le vendeur a dit oui
    empreinte_validee = models.CharField(max_length=64, blank=True)  # ce que le vendeur a validé, exactement
    avant_premiere_le = models.DateTimeField(null=True, blank=True)
    en_ligne_le = models.DateTimeField(null=True, blank=True)
    avec_avant_premiere = models.BooleanField(null=True, blank=True)  # ce qui a été écrit au vendeur de la suite
    empreinte_envoyee = models.CharField(max_length=64, blank=True)  # la version qui lui a été envoyée
    # Maison en copropriété : trois mentions de plus.
    copro_lots = models.PositiveIntegerField(null=True, blank=True)
    copro_charges = models.PositiveIntegerField(null=True, blank=True)  # euros par an
    copro_procedure = models.BooleanField(null=True, blank=True)

    def mentions_manquantes(self):
        maison = self.mandat.maison
        manques = []
        if not self.texte:
            manques.append("texte de l'annonce")
        if not self.titre:
            manques.append("titre de l'annonce")
        if not maison.photos.exists():
            manques.append("photos")
        if not (maison.surface_m2 and maison.nombre_pieces and maison.etat_general):
            manques.append("surface, nombre de pièces et état de la maison")
        if maison.copropriete and (self.copro_lots is None or self.copro_charges is None or self.copro_procedure is None):
            manques.append("mentions de copropriété (lots, charges, procédure)")
        if not self.prix_affiche:
            manques.append("prix")
        if not self.honoraires_a_la_charge_de:
            manques.append("qui paie les honoraires")
        from . import pieces
        manques += [f"pièce à jour : {nom}" for nom in pieces.manques(maison, "annonce")]
        if not maison.classe_energie or not maison.classe_climat:
            manques.append("étiquettes énergie et climat")
        if not maison.depenses_energie:
            manques.append("estimation des dépenses d'énergie")
        if maison.debroussaillement is None:
            manques.append("réponse sur l'obligation de débroussaillement")
        if not self.validee_par_le_vendeur_le:
            manques.append("validation de l'annonce par le vendeur")
        return manques


class Photo(models.Model):
    """Une photo de la maison pour l'annonce. La première dans l'ordre est la photo principale."""

    maison = models.ForeignKey(Maison, on_delete=models.CASCADE, related_name="photos")
    fichier = models.CharField(max_length=300)
    nom = models.CharField(max_length=120, blank=True)
    empreinte = models.CharField(max_length=64)
    ordre = models.PositiveIntegerField(default=0)
    ajoutee_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["ordre", "pk"]
        constraints = [models.UniqueConstraint(fields=["maison", "empreinte"], name="une_fois_chaque_photo")]


class Parution(models.Model):
    annonce = models.ForeignKey(Annonce, on_delete=models.CASCADE, related_name="parutions")
    site = models.CharField(max_length=60)
    parue_le = models.DateField()
    lien = models.URLField(blank=True)
    prix_affiche = models.PositiveIntegerField()
    retiree_le = models.DateField(null=True, blank=True)


class Recherche(AvecResponsable):
    class Etat(models.TextChoices):
        NOUVEAU = "nouveau", "Nouveau"
        DECLARE = "declare", "Projet et financement déclarés"
        VERIFIE = "verifie", "Financement vérifié"
        EN_VISITES = "en_visites", "En visites"
        OFFRE = "offre", "Offre en cours"
        COMPROMIS = "compromis", "Sous compromis"
        A_ACHETE = "a_achete", "A acheté"
        DESINSCRIT = "desinscrit", "Désinscrit"

    personne = models.ForeignKey(Personne, on_delete=models.CASCADE, related_name="recherches")
    etat = models.CharField(max_length=20, choices=Etat.choices, default=Etat.NOUVEAU)
    budget_max = models.PositiveIntegerField(null=True, blank=True)
    communes = models.TextField(blank=True)
    criteres = models.JSONField(default=dict, blank=True)


class Financement(models.Model):
    class Type(models.TextChoices):
        COMPTANT = "comptant", "Comptant"
        PRET = "pret", "Prêt"
        PRET_RELAIS = "pret_relais", "Prêt relais"
        VENTE_PREALABLE = "vente_prealable", "Vente d'un autre bien d'abord"

    personne = models.ForeignKey(Personne, on_delete=models.CASCADE, related_name="financements")
    type = models.CharField(max_length=20, choices=Type.choices)
    montant = models.PositiveIntegerField(null=True, blank=True)
    # La pièce est vue, pas gardée (version 1) : on note ce qu'elle était.
    piece_type = models.CharField(max_length=80, blank=True)
    piece_emetteur = models.CharField(max_length=120, blank=True)
    piece_date = models.DateField(null=True, blank=True)
    apport = models.PositiveIntegerField(null=True, blank=True)
    verifie_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    verifie_le = models.DateTimeField(null=True, blank=True)


class Rapprochement(models.Model):
    recherche = models.ForeignKey(Recherche, on_delete=models.CASCADE, related_name="rapprochements")
    maison = models.ForeignKey(Maison, on_delete=models.CASCADE, related_name="rapprochements")
    etat = models.CharField(max_length=20, default="proposee")  # proposee, vue, ecartee
    motif = models.CharField(max_length=200, blank=True)
    propose_le = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["recherche", "maison"], name="un_rapprochement_par_maison")]


class Visite(AvecResponsable):
    maison = models.ForeignKey(Maison, on_delete=models.CASCADE, related_name="visites")
    visiteurs = models.ManyToManyField(Personne, related_name="visites")
    creneau = models.DateTimeField()
    bon_de_visite_signe_le = models.DateTimeField(null=True, blank=True)
    retour = models.TextField(blank=True)  # montré au vendeur sans le nom du visiteur
    retour_saisi_le = models.DateTimeField(null=True, blank=True)
    interet = models.CharField(max_length=10, blank=True)  # fort, moyen, faible
    note_interne = models.TextField(blank=True)  # pour l'agence seulement, jamais montrée au vendeur
    confirmee_le = models.DateTimeField(null=True, blank=True)  # le visiteur a confirmé sa venue
    annulee_le = models.DateTimeField(null=True, blank=True)
    motif_annulation = models.CharField(max_length=160, blank=True)
    annulee_par = models.CharField(max_length=10, blank=True)  # visiteur, vendeur ou agence
    avis_prix = models.CharField(max_length=10, blank=True)  # ce que le visiteur dit du prix : correct, cher, bas
    # Ce qui a été dit à chacun, et quand : rien n'est supposé, tout est noté par l'agent.
    vendeur_prevenu_le = models.DateTimeField(null=True, blank=True)  # il connaît le jour et l'heure
    visiteur_prevenu_le = models.DateTimeField(null=True, blank=True)  # il a reçu le jour, l'heure et l'adresse
    connu_vendeur = models.DateTimeField(null=True, blank=True)  # le dernier moment réellement dit au vendeur
    connu_visiteur = models.DateTimeField(null=True, blank=True)  # le dernier moment réellement dit au visiteur
    annulation_dite_le = models.DateTimeField(null=True, blank=True)  # l'autre partie sait que la visite n'a pas lieu
    bon_envoye_le = models.DateTimeField(null=True, blank=True)  # la reconnaissance de visite est partie
    bon_comment = models.CharField(max_length=40, blank=True)  # par SMS, par courriel
    vendeur_informe_le = models.DateTimeField(null=True, blank=True)  # il a reçu le retour de la visite
    visiteur_remercie_le = models.DateTimeField(null=True, blank=True)  # le visiteur a reçu la suite
    suite = models.CharField(max_length=20, blank=True)  # seconde_visite, relance, sans_suite : dit au vendeur
    vendeur_d_accord_le = models.DateTimeField(null=True, blank=True)  # il a dit oui à ce moment-là
    vendeur_confirme_le = models.DateTimeField(null=True, blank=True)  # il sait que les visiteurs ont confirmé
    rappele_le = models.DateTimeField(null=True, blank=True)  # le rappel de la veille est parti
    duree = models.PositiveSmallIntegerField(default=45)  # en minutes : 45, 60 ou 90
    freins = models.CharField(max_length=200, blank=True)  # ce qui a freiné, en liste fermée : dit au vendeur
    diagnostics_remis_le = models.DateTimeField(null=True, blank=True)  # dossier parti par courriel, ou remis sur place
    a_taire = models.CharField(max_length=300, blank=True)  # ce que le visiteur a demandé de ne pas dire au vendeur
    deplacee_par = models.CharField(max_length=10, blank=True)  # qui a demandé le dernier report : visiteur, vendeur, agence
    accompagne = models.CharField(max_length=160, blank=True)  # qui vient avec le visiteur : repris dans la reconnaissance
    derogation = models.CharField(max_length=200, blank=True)  # seconde visite sans justificatif vu : pourquoi
    rappel_le = models.DateTimeField(null=True, blank=True)  # le jour dit au vendeur et au visiteur pour la suite
    bon_texte = models.TextField(blank=True)  # la reconnaissance telle qu'elle a été approuvée
    adresse_ecrite_le = models.DateTimeField(null=True, blank=True)  # le visiteur a reçu l'adresse par écrit : ne s'efface plus
    bon_reponse = models.CharField(max_length=200, blank=True)  # la réponse du visiteur, mot pour mot


class CompteRendu(models.Model):
    mandat = models.ForeignKey(Mandat, on_delete=models.CASCADE, related_name="comptes_rendus")
    semaine_du = models.DateField()
    chiffres = models.JSONField(default=dict)
    texte = models.TextField()
    ecrit_par_ia = models.BooleanField(default=False)  # vrai seulement quand l'IA a rédigé le texte
    valide_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    valide_le = models.DateTimeField(null=True, blank=True)
    envoye_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["mandat", "semaine_du"], name="un_compte_rendu_par_semaine")]


class Offre(AvecResponsable):
    maison = models.ForeignKey(Maison, on_delete=models.PROTECT, related_name="offres")
    acheteur = models.ForeignKey(Personne, on_delete=models.PROTECT, related_name="offres")
    montant = models.PositiveIntegerField()
    conditions = models.TextField(blank=True)
    recue_le = models.DateTimeField(default=timezone.now)
    transmise_au_vendeur_le = models.DateTimeField(null=True, blank=True)
    valable_jusqu_au = models.DateField(null=True, blank=True)
    rang = models.PositiveSmallIntegerField(default=1)
    # recue, transmise, contre_proposition (le vendeur propose un autre prix), acceptee, refusee, retiree
    etat = models.CharField(max_length=20, default="recue")
    au_nom_de = models.CharField(max_length=160, blank=True)  # qui signe l'offre : c'est ce nom que le vendeur lit
    recue_comment = models.CharField(max_length=40, blank=True)  # par courriel, sur papier signé : toujours un écrit
    financement = models.CharField(max_length=20, blank=True)  # comptant, pret, pret_relais, vente_prealable
    apport = models.PositiveIntegerField(null=True, blank=True)  # pour l'agence : jamais écrit au vendeur
    # Ce qui a été dit à chacun, et quand : l'état se lit ici, pas dans les textes partis.
    accuse_le = models.DateTimeField(null=True, blank=True)  # l'acheteur sait que son offre est reçue et transmise
    reponse_le = models.DateTimeField(null=True, blank=True)  # le vendeur a répondu par écrit
    reponse_comment = models.CharField(max_length=40, blank=True)
    contre_montant = models.PositiveIntegerField(null=True, blank=True)  # le prix que le vendeur propose en retour
    contre_jusqu_au = models.DateField(null=True, blank=True)
    acheteur_informe_le = models.DateTimeField(null=True, blank=True)  # il a lu la réponse du vendeur
    suite_le = models.DateTimeField(null=True, blank=True)  # l'acheteur a répondu par écrit à la contre-proposition
    suite_comment = models.CharField(max_length=40, blank=True)
    vendeur_informe_le = models.DateTimeField(null=True, blank=True)  # il sait la suite : accord confirmé, refus, retrait
    prix_convenu = models.PositiveIntegerField(null=True, blank=True)  # le prix sur lequel les deux se sont accordés
    close_le = models.DateTimeField(null=True, blank=True)  # l'offre ne court plus
    motif = models.CharField(max_length=160, blank=True)
    prolongee_le = models.DateTimeField(null=True, blank=True)  # la date de validité a été repoussée, par écrit
    autre_dit_le = models.DateTimeField(null=True, blank=True)  # l'acheteur sait qu'une autre offre a été acceptée
    remplace = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    contre_conditions = models.TextField(blank=True)  # ce que le vendeur demande en plus de son prix
    a_confirmer = models.CharField(max_length=10, blank=True)  # « date » ou « retrait » : l'écrit de l'acheteur reste à confirmer
    date_a_redire = models.BooleanField(default=False)  # le délai a été repoussé : l'autre partie ne le sait pas encore
    contre_date_dite = models.DateField(null=True, blank=True)  # de même pour l'acheteur et la date de la proposition du vendeur
    date_dite = models.DateField(null=True, blank=True)  # la date de validité que le vendeur a lue, tant que la nouvelle reste à redire

    def au_prix_du_mandat(self):
        mandat = self.maison.mandats.filter(etat=Mandat.Etat.SIGNE).first()
        return bool(mandat and mandat.prix and self.montant >= mandat.prix)


class Vente(AvecResponsable):
    class Etat(models.TextChoices):
        OFFRE_ACCEPTEE = "offre_acceptee", "Offre acceptée"
        COMPROMIS = "compromis", "Sous compromis"
        ACTE = "acte", "Acte signé"
        OFFRE_ABANDONNEE = "offre_abandonnee", "Offre abandonnée"
        RETRACTATION = "retractation", "Rétractation de l'acheteur"
        PRET_REFUSE = "pret_refuse", "Prêt refusé"
        PREEMPTION = "preemption", "Préemption"
        ANNULEE = "annulee", "Vente arrêtée avec le notaire"

    mandat = models.ForeignKey(Mandat, on_delete=models.PROTECT, related_name="ventes")
    offre = models.OneToOneField(Offre, on_delete=models.PROTECT, related_name="vente")
    etat = models.CharField(max_length=20, choices=Etat.choices, default=Etat.OFFRE_ACCEPTEE)
    motif_etat = models.CharField(max_length=200, blank=True)
    notaire_vendeur = models.CharField(max_length=120, blank=True)
    notaire_acheteur = models.CharField(max_length=120, blank=True)
    compromis_le = models.DateField(null=True, blank=True)
    fin_retractation_acheteur = models.DateField(null=True, blank=True)
    depot_demandes_pret_avant = models.DateField(null=True, blank=True)
    pret_avant = models.DateField(null=True, blank=True)
    acte_prevu_le = models.DateField(null=True, blank=True)
    acte_le = models.DateField(null=True, blank=True)
    dossier_notaire_envoye_le = models.DateTimeField(null=True, blank=True)
    meme_notaire = models.BooleanField(default=False)  # un seul notaire pour les deux
    compromis_prevu_le = models.DateTimeField(null=True, blank=True)  # le rendez-vous de signature
    compromis_lieu = models.CharField(max_length=200, blank=True)
    # Le jour où le compromis signé est remis à l'acheteur, ou la lettre présentée : le délai court du lendemain.
    compromis_notifie_le = models.DateField(null=True, blank=True)
    retractation_passee_le = models.DateTimeField(null=True, blank=True)  # le notaire l'a confirmé
    pret_obtenu_le = models.DateField(null=True, blank=True)
    acte_heure = models.TimeField(null=True, blank=True)
    acte_lieu = models.CharField(max_length=200, blank=True)
    # Le vendeur est informé de la vente conclue par un écrit dont on garde la preuve de remise, sous huit jours.
    vendeur_avise_le = models.DateField(null=True, blank=True)
    vendeur_avise_comment = models.CharField(max_length=60, blank=True)
    vendeur_avise_reference = models.CharField(max_length=60, blank=True)  # numéro du recommandé : c'est lui la preuve
    # La même information, redite dans les huit jours de l'acte : le texte ne dit pas lequel des deux est « l'opération ».
    vendeur_avise_acte_le = models.DateField(null=True, blank=True)
    vendeur_avise_acte_comment = models.CharField(max_length=60, blank=True)
    vendeur_avise_acte_reference = models.CharField(max_length=60, blank=True)
    # Ce que chacun a lu en dernier : « vendeur:compromis » → le moment dit, tel que le message l'a écrit.
    dits = models.JSONField(default=dict, blank=True)
    close_le = models.DateTimeField(null=True, blank=True)  # tout est dit aux deux : plus rien à faire ici
    # L'étude se joint souvent : son téléphone et son courriel, pour l'agent et pour le message à l'acheteur.
    notaire_vendeur_tel = models.CharField(max_length=30, blank=True)
    notaire_vendeur_mel = models.CharField(max_length=120, blank=True)
    notaire_acheteur_tel = models.CharField(max_length=30, blank=True)
    notaire_acheteur_mel = models.CharField(max_length=120, blank=True)
    condition_levee_le = models.DateField(null=True, blank=True)  # l'acheteur a vendu son bien, si l'offre en dépendait


class Reclamation(AvecResponsable):
    personne = models.ForeignKey(Personne, on_delete=models.PROTECT, related_name="reclamations")
    recue_le = models.DateField(default=timezone.localdate)
    objet = models.TextField()
    reponse = models.TextField(blank=True)
    repondue_le = models.DateField(null=True, blank=True)


class Tache(AvecResponsable):
    titre = models.CharField(max_length=200)
    pour_le = models.DateTimeField()
    faite_le = models.DateTimeField(null=True, blank=True)
    maison = models.ForeignKey(Maison, null=True, blank=True, on_delete=models.CASCADE, related_name="taches")
    # Une tâche de rappel porte la demande : la cocher, c'est avoir répondu.
    demande = models.ForeignKey("Demande", null=True, blank=True, on_delete=models.CASCADE, related_name="taches")
    essais = models.PositiveSmallIntegerField(default=0)  # appels restés sans réponse
    # Pour un rendez-vous ou une relance : la personne concernée.
    personne = models.ForeignKey(Personne, null=True, blank=True, on_delete=models.CASCADE, related_name="taches")
    genre = models.CharField(max_length=20, blank=True)  # appel, rendez_vous, ou rien pour une tâche simple
    # La tâche d'une offre mène à son écran, et se ferme quand le geste y est fait.
    offre = models.ForeignKey("Offre", null=True, blank=True, on_delete=models.CASCADE, related_name="taches")
    vente = models.ForeignKey("Vente", null=True, blank=True, on_delete=models.CASCADE, related_name="taches")
    lieu = models.CharField(max_length=200, blank=True)  # où se tient le rendez-vous, s'il n'est pas à la maison du dossier
    annulee_le = models.DateTimeField(null=True, blank=True)  # un rendez-vous annulé n'est pas « fait » : il ne se rouvre pas
    # Ce que la personne a lu en dernier. « su_pour » vide : elle connaît le moment et le lieu actuels.
    su_pour = models.DateTimeField(null=True, blank=True)  # le moment qu'elle connaît encore, s'il a changé depuis
    su_lieu = models.CharField(max_length=200, blank=True)
    a_excuser = models.BooleanField(default=False)  # un changement non encore redit vient de l'agence
    confirme_le = models.DateTimeField(null=True, blank=True)  # dernier message gardé qui redit ce moment
    rappele_le = models.DateTimeField(null=True, blank=True)  # rappel de la veille parti

    @property
    def contact(self):
        """La personne à appeler ou à rencontrer, s'il y en a une."""
        return self.demande.personne if self.demande_id else self.personne

    class Meta:
        ordering = ["pour_le"]


class Echange(models.Model):
    """Ce qui s'est dit avec une personne : un appel, un rendez-vous, un message. C'est l'historique du dossier."""

    personne = models.ForeignKey(Personne, on_delete=models.CASCADE, related_name="echanges")
    maison = models.ForeignKey(Maison, null=True, blank=True, on_delete=models.SET_NULL, related_name="echanges")
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    quand = models.DateTimeField(default=timezone.now)
    canal = models.CharField(max_length=20, default="téléphone")
    texte = models.TextField(blank=True)
    suite = models.CharField(max_length=160, blank=True)  # rendez-vous fixé, à relancer, sans suite

    class Meta:
        ordering = ["-quand"]


class Journal(models.Model):
    """Qui a fait quoi, y compris ce que l'IA a écrit et qui l'a validé."""

    quand = models.DateTimeField(default=timezone.now)
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    par_ia = models.BooleanField(default=False)
    action = models.CharField(max_length=80)
    objet = models.CharField(max_length=120, blank=True)  # par exemple « Mandat 12 »
    detail = models.TextField(blank=True)

    class Meta:
        ordering = ["-quand"]


class Reglage(models.Model):
    """Les réglages de départ, modifiables sans développement."""

    cle = models.CharField(max_length=60, unique=True)
    valeur = models.CharField(max_length=250)
    explication = models.CharField(max_length=200, blank=True)

    @classmethod
    def valeur_de(cls, cle, defaut=None):
        reglage = cls.objects.filter(cle=cle).first()
        return reglage.valeur if reglage else defaut


class AppelIA(models.Model):
    """Chaque demande faite à l'IA, aboutie ou non : l'usage, l'issue, les tailles, le coût estimé. Jamais le texte."""

    quand = models.DateTimeField(default=timezone.now, db_index=True)
    usage = models.CharField(max_length=40)
    issue = models.CharField(max_length=20)
    auteur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    objet = models.CharField(max_length=120, blank=True)  # par exemple « Mandat 12 », jamais un nom
    jetons_lus = models.PositiveIntegerField(default=0)
    jetons_ecrits = models.PositiveIntegerField(default=0)
    cout = models.DecimalField(max_digits=9, decimal_places=4, default=0)  # euros, estimation
    masques = models.PositiveIntegerField(default=0)  # combien de coordonnées ont été masquées
    ecarts = models.CharField(max_length=200, blank=True)  # les mots qui ont fait écarter la réponse, jamais le texte
    duree_ms = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-quand", "-pk"]


class Constat(models.Model):
    """Ce que l'agent a vu de la maison le jour où il la prend en mandat : des vues datées, zone par zone, et la liste
    de ce qui reste ou part avec la vente. Une fois scellé, il ne change plus : on en ouvre un autre."""

    maison = models.ForeignKey(Maison, on_delete=models.PROTECT, related_name="constats")
    commence_le = models.DateTimeField(default=timezone.now)
    commence_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    # Après un premier constat scellé, le suivant ne reprend que ce qui a changé : le reste renvoie à celui-ci.
    suite_de = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="suites")
    # Le moment de la vente où ce constat est fait : la prise de mandat, le compromis, ou juste avant l'acte.
    moment = models.CharField(max_length=10, default="mandat", blank=True, choices=[
        ("mandat", "prise de mandat"), ("suivi", "en cours de mandat"), ("compromis", "avant le compromis"),
        ("acte", "avant l’acte")])
    sans_objet = models.CharField(max_length=300, blank=True)  # les zones que la maison n'a pas, séparées par des virgules
    pas_vues = models.JSONField(default=dict, blank=True)  # zone -> pourquoi elle n'a pas pu être vue ce jour-là
    compteurs = models.CharField(max_length=200, blank=True)  # les relevés lus ce jour-là, si on les a lus
    cles = models.CharField(max_length=120, blank=True)  # les clés et télécommandes confiées à l'agence
    relue_avec = models.CharField(max_length=120, blank=True)  # avec qui la liste de ce qui reste ou part a été relue
    # À quel titre cette personne décide de ce qui reste : si ce n'est pas le propriétaire, il confirme lui-même.
    relue_qualite = models.CharField(max_length=20, blank=True, choices=[
        ("proprietaire", "Propriétaire"), ("conjoint", "Conjoint du propriétaire"),
        ("representant", "Représentant du propriétaire")])
    remarques = models.TextField(blank=True)  # les défauts visibles, dits par écrit
    scelle_le = models.DateTimeField(null=True, blank=True)
    scelle_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="+")
    empreinte = models.CharField(max_length=64, blank=True)  # de tout le constat, au moment du scellé
    # Le vendeur ne le lit dans son espace qu'une fois que l'agent le lui a remis.
    remis_le = models.DateTimeField(null=True, blank=True)
    remis_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name="+")

    class Meta:
        ordering = ["-pk"]
        constraints = [models.UniqueConstraint(fields=["maison"], condition=models.Q(scelle_le__isnull=True),
                                               name="un_seul_constat_ouvert")]

    @property
    def avant_l_acte(self):
        return self.moment == "acte"

    def delete(self, *args, **kwargs):
        if self.scelle_le:
            raise models.ProtectedError("Un constat scellé ne se supprime pas.", {self})
        return super().delete(*args, **kwargs)


class AvisConstat(models.Model):
    """Ce qu'un propriétaire a répondu au constat remis : « c'est exact », ou ce qui ne l'est pas. Rien ne s'efface."""

    constat = models.ForeignKey(Constat, on_delete=models.PROTECT, related_name="avis")
    personne = models.ForeignKey(Personne, on_delete=models.PROTECT, related_name="avis_de_constat")
    quand = models.DateTimeField(default=timezone.now)
    exact = models.BooleanField()
    remarque = models.TextField(blank=True)
    empreinte = models.CharField(max_length=64)  # celle du constat qu'il avait sous les yeux
    lu_le = models.DateTimeField(null=True, blank=True)  # une remarque attend que l'agent l'ait lue
    lu_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                               related_name="+")
    suite = models.TextField(blank=True)  # ce qui a été convenu après la remarque : le vendeur le lit
    # Une réponse donnée autrement que dans l'espace : c'est l'agent qui la note, et l'écran le dit.
    note_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="+")
    moyen = models.CharField(max_length=20, blank=True, choices=[
        ("telephone", "au téléphone"), ("sur_place", "de vive voix, devant l’agent"), ("courriel", "par courriel"),
        ("papier", "sur papier signé")])
    dit_le = models.DateField(null=True, blank=True)  # le jour où il l'a dit, qui n'est pas toujours celui où on le note

    class Meta:
        ordering = ["pk"]

    def save(self, *args, **kwargs):
        if self.pk and not kwargs.get("force_insert"):
            raise models.ProtectedError("La réponse d'un vendeur à un constat ne se réécrit pas.", {self})
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise models.ProtectedError("La réponse d'un vendeur à un constat ne se supprime pas.", {self})


class VueConstat(models.Model):
    class Genre(models.TextChoices):
        PHOTO = "photo", "Photo"
        VIDEO = "video", "Vidéo"

    constat = models.ForeignKey(Constat, on_delete=models.PROTECT, related_name="vues")
    zone = models.CharField(max_length=30)
    piece = models.ForeignKey("PieceConstat", null=True, blank=True, on_delete=models.SET_NULL, related_name="vues")
    genre = models.CharField(max_length=10, choices=Genre.choices, default=Genre.PHOTO)
    fichier = models.CharField(max_length=300)
    nom = models.CharField(max_length=120, blank=True)
    empreinte = models.CharField(max_length=64)  # du fichier tel qu'il a été déposé
    rangee = models.CharField(max_length=64)  # du fichier tel qu'il est gardé : c'est elle que le scellé vérifie
    legende = models.CharField(max_length=60, blank=True)  # où c'est dans la maison : pignon nord, chambre 2
    deposee_le = models.DateTimeField(default=timezone.now)
    prise_le = models.DateTimeField(null=True, blank=True)  # la date écrite par l'appareil, quand il en donne une
    alertes = models.CharField(max_length=60, blank=True)  # sombre, petite, floue : à refaire peut-être

    class Meta:
        ordering = ["pk"]
        constraints = [models.UniqueConstraint(fields=["constat", "empreinte"], name="une_fois_chaque_vue")]


class PieceConstat(models.Model):
    """Une pièce réelle de la maison dans un constat : « Chambre 2 », « Terrasse sud »."""

    constat = models.ForeignKey(Constat, on_delete=models.PROTECT, related_name="pieces")
    genre = models.CharField(max_length=30)  # le type choisi : il donne ses éléments et la zone de ses photos
    nom = models.CharField(max_length=60)
    rang = models.PositiveSmallIntegerField(default=0)  # l'ordre de la visite
    rien = models.BooleanField(default=False)  # « rien à signaler » pour toute la pièce
    inchangee = models.BooleanField(default=False)  # dans un constat suivant : « rien n'a changé depuis le précédent »
    # la même pièce dans le constat précédent : la comparaison la suit, même renommée
    reprise_de = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    non_vue = models.CharField(max_length=120, blank=True)  # pourquoi elle n'a pas pu être vue
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["rang", "pk"]
        constraints = [models.UniqueConstraint(fields=["constat", "nom"], name="un_nom_par_piece")]

    def __str__(self):
        return self.nom


class ElementConstat(models.Model):
    """Un élément d'une pièce (sol, murs, volets, chaudière) et l'état que l'agent lui a vu."""

    piece = models.ForeignKey(PieceConstat, on_delete=models.PROTECT, related_name="elements")
    nom = models.CharField(max_length=60)
    echelle = models.CharField(max_length=12)  # visible, technique ou équipement : ce qu'on a le droit d'en dire
    etat = models.CharField(max_length=20, blank=True)
    remarque = models.CharField(max_length=200, blank=True)
    rang = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["rang", "pk"]


class ReleveConstat(models.Model):
    """Un compteur de la maison : où il est, son numéro, et l'index lu ce jour-là."""

    constat = models.ForeignKey(Constat, on_delete=models.PROTECT, related_name="releves")
    genre = models.CharField(max_length=20)
    emplacement = models.CharField(max_length=80, blank=True)
    numero = models.CharField(max_length=40, blank=True)
    index = models.CharField(max_length=20, blank=True)
    index2 = models.CharField(max_length=20, blank=True)  # les heures creuses, quand il y en a

    class Meta:
        ordering = ["pk"]
        constraints = [models.UniqueConstraint(fields=["constat", "genre"], name="un_releve_par_compteur")]


class CleConstat(models.Model):
    """Les clés, télécommandes et badges d'un accès : combien existent, combien sont confiés à l'agence."""

    constat = models.ForeignKey(Constat, on_delete=models.PROTECT, related_name="trousseau")
    acces = models.CharField(max_length=60)
    genre = models.CharField(max_length=15)
    nombre = models.PositiveSmallIntegerField(default=1)
    confiees = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["pk"]


class SignatureConstat(models.Model):
    """Une signature tracée sur l'écran, au bas d'un constat scellé."""

    constat = models.ForeignKey(Constat, on_delete=models.PROTECT, related_name="signatures")
    role = models.CharField(max_length=10)
    nom = models.CharField(max_length=80)
    trace = models.TextField()  # les traits, en points : [[[x, y], …], …]
    reserve = models.CharField(max_length=200, blank=True)  # ce que la personne a tenu à faire écrire en signant
    signee_le = models.DateTimeField()
    recueillie_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    empreinte = models.CharField(max_length=64)  # celle du constat signé
    sceau = models.CharField(max_length=64)  # la signature elle-même : qui, quoi, quand, quel tracé

    class Meta:
        ordering = ["pk"]
        constraints = [models.UniqueConstraint(fields=["constat", "role", "nom"], name="une_signature_par_personne")]


class ObjetConstat(models.Model):
    class Sort(models.TextChoices):
        RESTE = "reste", "Reste dans la maison"
        PART = "part", "Part avec le vendeur"
        A_VOIR = "a_voir", "À décider plus tard"

    constat = models.ForeignKey(Constat, on_delete=models.PROTECT, related_name="objets")
    nom = models.CharField(max_length=80)
    sort = models.CharField(max_length=10, choices=Sort.choices, default=Sort.A_VOIR)

    class Meta:
        ordering = ["pk"]
