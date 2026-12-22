"""Les offres d'achat : reçues par écrit, transmises au vendeur, et sa réponse dite à l'acheteur.

Quatre règles tiennent tout le module :
- une offre est un écrit de l'acheteur, et la réponse du vendeur aussi : rien ne se note sur une parole ;
- toute offre écrite est transmise au vendeur, même basse : c'est lui qui décide, jamais l'agence ;
- le vendeur lit le nom de l'acheteur, son prix et son mode de financement ; jamais son budget, son apport ni ses
  coordonnées. Un acheteur n'apprend jamais le montant ni le nom d'une autre offre ;
- ce que chacun sait est noté sur l'offre (qui a lu quoi, et quand), pas déduit des messages partis.
"""
import hashlib
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import courriers, pieces, visites
from .etats import VENTE_ECHOUEE
from .models import Controle, Journal, Mandat, Offre, Recherche, Tache, Vente

ECRITS = ["par courriel", "par SMS", "sur papier signé"]
FINANCEMENTS = {"comptant": "Sans prêt", "pret": "Avec un prêt", "pret_relais": "Avec un prêt relais",
                "vente_prealable": "Après la vente de leur bien"}
EN_COURS = ("recue", "transmise", "contre_proposition")
ETATS = {"recue": "Reçue", "transmise": "Chez le vendeur", "contre_proposition": "Contre-proposition",
         "acceptee": "Acceptée", "refusee": "Refusée", "retiree": "Retirée", "caduque": "Expirée"}
VALIDITE_MAX = 30  # jours : au-delà, ce n'est plus une offre, c'est une intention
BAS, HAUT = 0.4, 1.3  # hors de ces bornes autour du prix du mandat, c'est une faute de frappe


def _euros(nombre):
    return f"{int(nombre):,}".replace(",", "\u00a0") + "\u00a0€"


def _jour(jour):
    return pieces._jour_long(jour).replace("\u00a0", " ")


def mandat_de(maison):
    return maison.mandats.filter(etat=Mandat.Etat.SIGNE).order_by("-pk").first()


def honoraires(montant, mandat):
    return int(round(montant * float(mandat.taux_honoraires) / 100)) if mandat else 0


def net_vendeur(montant, mandat):
    """Ce qui revient au vendeur : le prix, moins les honoraires de l'agence, qui sont à sa charge."""
    return montant - honoraires(montant, mandat)


def nom_de(offre):
    return offre.au_nom_de or str(offre.acheteur)


def _ils(offre, seul, plusieurs):
    """Le verbe s'accorde : une offre à deux noms se lit au pluriel."""
    return plusieurs if a_plusieurs(offre) else seul


def nom_propose(personne):
    """« Marc et Élise Jourdan » : l'offre d'un couple porte les deux noms, si la fiche les connaît."""
    conjoint = (personne.conjoint or "").strip()
    if not conjoint:
        return str(personne)
    if personne.prenom and personne.nom and conjoint.lower().endswith(" " + personne.nom.lower()):
        return f"{personne.prenom} et {conjoint}"[:160]
    return f"{personne} et {conjoint}"[:160]


def deux_noms(nom):
    """Deux personnes, pas une société dont le nom contient « et » (SCI Terre et Mer)."""
    import re
    nom = (nom or "").strip()
    if not nom or nom.split()[0].upper().rstrip(".") in ("SCI", "SARL", "SAS", "SASU", "EURL", "SA", "SNC"):
        return False
    return bool(re.search(r"\s(et|&)\s|,|\s/\s", nom, re.I))


def a_plusieurs(offre):
    return deux_noms(nom_de(offre))


def mandat_des_chiffres(maison):
    """Le mandat signé ; à défaut le dernier, pour que les chiffres d'une offre passée restent justes."""
    return mandat_de(maison) or maison.mandats.exclude(prix__isnull=True).order_by("-pk").first()


def vente_echouee(offre):
    vente = getattr(offre, "vente", None) if offre.etat == "acceptee" else None
    return bool(vente and vente.etat in VENTE_ECHOUEE)


def contre_en_cours(maison, sauf=None, maintenant=None):
    """La proposition de prix du vendeur qui court encore : elle le tient, il ne peut pas en accepter une autre."""
    jour = timezone.localdate(maintenant)
    for offre in en_cours(maison).filter(etat="contre_proposition"):
        if (sauf is None or offre.pk != sauf.pk) and offre.contre_jusqu_au and offre.contre_jusqu_au >= jour:
            return offre
    return None


def acceptee_de(maison):
    """L'offre acceptée dont la vente suit son cours, s'il y en a une."""
    return (Offre.objects.filter(maison=maison, etat="acceptee").exclude(vente__etat__in=VENTE_ECHOUEE)
            .order_by("-pk").first())


def en_cours(maison):
    return Offre.objects.filter(maison=maison, etat__in=EN_COURS, close_le__isnull=True).order_by("recue_le", "pk")


def expiree(offre, maintenant=None):
    """L'offre, ou la contre-proposition du vendeur, a passé sa date sans réponse écrite."""
    jour = timezone.localdate(maintenant)
    if offre.close_le:
        return False
    if offre.etat in ("recue", "transmise"):
        return bool(offre.valable_jusqu_au and offre.valable_jusqu_au < jour)
    if offre.etat == "contre_proposition":
        return bool(offre.contre_jusqu_au and offre.contre_jusqu_au < jour)
    return False


def depassee(offre):
    """Une autre offre a été acceptée sur cette maison : celle-ci ne peut plus l'être."""
    autre = acceptee_de(offre.maison)
    return autre if autre and autre.pk != offre.pk and offre.etat in EN_COURS and not offre.close_le else None


def autres_en_cours(offre, maintenant=None):
    """Les autres offres qui courent vraiment : une date passée ne compte plus."""
    return [o for o in en_cours(offre.maison) if o.pk != offre.pk and not expiree(o, maintenant)]


def connue(offre):
    """L'offre que le vendeur a lue : celle-ci, ou celle qu'elle remplace (de proche en proche)."""
    vue = offre
    while vue is not None and not vue.transmise_au_vendeur_le:
        vue = vue.remplace if vue.remplace_id else None
    return vue


def justificatif_vu(offre):
    """Un justificatif vu ne vaut que pour le mode de financement de l'offre."""
    vu = visites.financement_de(offre.acheteur)
    return bool(vu and vu.verifie_le and vu.type == offre.financement)


def signataires(maison):
    """Tous les propriétaires signent, même celui à qui l'on n'écrit pas (société, personne protégée)."""
    return max(maison.proprietaires.count(), len(pieces.vendeurs(maison)))


def a_visite(offre):
    return visites._tenues(offre.acheteur, offre.maison).filter(creneau__lte=offre.recue_le).order_by("-creneau").first()


def visiteurs_de(maison):
    """Ceux qui ont visité la maison : les premiers à qui penser quand une offre arrive."""
    vus, liste = set(), []
    for visite in maison.visites.filter(annulee_le__isnull=True, creneau__lte=timezone.now()).order_by("-creneau"):
        for personne in visite.visiteurs.all():
            if personne.pk not in vus:
                vus.add(personne.pk)
                liste.append(personne)
    return liste


# Noter une offre

def refus_de_saisir(maison, acheteur, montant, jusqu_au, comment, financement, maintenant=None, apport=None,
                    au_nom_de="", tous=True):
    jour = timezone.localdate(maintenant)
    mandat = mandat_de(maison)
    if mandat is None or not mandat.prix:
        return "Cette maison n’a pas de mandat signé en cours : aucune offre ne se note ici."
    if acceptee_de(maison):
        return ("Une offre est déjà acceptée sur cette maison : le vendeur ne peut plus en accepter une autre. Gardez "
                "cet écrit et prévenez l’acheteur ; si la vente n’aboutit pas, vous noterez son offre ici.")
    if acheteur is None:
        return "Choisissez la personne qui fait l’offre."
    if deux_noms((au_nom_de or "").strip() or nom_propose(acheteur)) and not tous:
        return "L’offre porte deux noms : il faut l’écrit, ou la confirmation écrite, de chacun."
    ancienne = en_cours(maison).filter(acheteur=acheteur, etat="contre_proposition", acheteur_informe_le__isnull=True).first()
    if ancienne and not expiree(ancienne, maintenant):
        return (f"Le vendeur a proposé {_euros(ancienne.contre_montant)} à cet acheteur, qui ne le sait pas encore : "
                "dites-le-lui d’abord, depuis son offre.")
    if pieces.vendeurs(maison) and acheteur in pieces.vendeurs(maison):
        return "Cette personne est le vendeur de la maison."
    if comment not in ECRITS:
        return "Indiquez sous quelle forme l’offre est arrivée. Une offre dite au téléphone n’en est pas une : demandez-la par écrit."
    if not montant:
        return "Notez le prix proposé, en euros."
    if not BAS * mandat.prix <= montant <= HAUT * mandat.prix:
        return (f"{_euros(montant)} pour une maison au mandat à {_euros(mandat.prix)} : vérifiez le montant, "
                "honoraires de l’agence inclus.")
    if apport and montant and apport > montant:
        return "L’apport dépasse le prix proposé : vérifiez les deux montants."
    if jusqu_au is None:
        return "Notez jusqu’à quand l’offre est valable. Si elle ne le dit pas, demandez-le à l’acheteur par écrit."
    if jusqu_au < jour:
        return "Cette date est passée : l’offre n’est plus valable. Demandez à l’acheteur de la renouveler par écrit."
    if jusqu_au > jour + timedelta(days=VALIDITE_MAX):
        return f"Une offre ne reste pas ouverte plus de {VALIDITE_MAX} jours : vérifiez la date."
    if financement not in FINANCEMENTS:
        return "Indiquez comment l’acheteur finance son achat : le vendeur le demandera."
    return ""


@transaction.atomic
def saisir(maison, acheteur, auteur, montant, jusqu_au, comment, financement, au_nom_de="", apport=None,
           conditions="", maintenant=None, tous=True):
    """L'offre écrite est notée. Rien n'est encore dit au vendeur : c'est le geste suivant."""
    maintenant = maintenant or timezone.now()
    refus = refus_de_saisir(maison, acheteur, montant, jusqu_au, comment, financement, maintenant, apport, au_nom_de, tous)
    if refus:
        raise ValidationError(refus)
    meme = en_cours(maison).filter(acheteur=acheteur, montant=montant, valable_jusqu_au=jusqu_au).first()
    if meme and not expiree(meme, maintenant):  # deux appuis : la même offre ne se note pas deux fois
        return meme
    remplacee = None
    for ancienne in en_cours(maison).filter(acheteur=acheteur).select_for_update():
        remplacee = ancienne  # sa nouvelle offre remplace la précédente : une seule court par acheteur
        ancienne.close_le, ancienne.motif = maintenant, "Remplacée par une nouvelle offre"
        # Le vendeur qui a lu l'ancienne apprend la nouvelle par le message de transmission, qui le dit.
        ancienne.etat = "retiree"
        ancienne.save()
        _fermer_les_taches(ancienne, maintenant, appels=True)
    offre = Offre.objects.create(
        maison=maison, acheteur=acheteur, responsable=maison.responsable or auteur, montant=montant,
        valable_jusqu_au=jusqu_au, recue_comment=comment, financement=financement, apport=apport or None,
        conditions=(conditions or "").strip()[:2000],
        au_nom_de=((au_nom_de or "").strip() or nom_propose(acheteur))[:160],
        recue_le=maintenant, rang=en_cours(maison).count() + 1, remplace=remplacee)
    Recherche.objects.filter(personne=acheteur).exclude(etat__in=("a_achete", "desinscrit", "compromis")).update(
        etat=Recherche.Etat.OFFRE)
    Journal.objects.create(auteur=auteur, action="offre reçue", objet=f"Offre {offre.pk}",
                           detail=f"{nom_de(offre)}, {_euros(montant)}, {comment}, valable jusqu’au {jusqu_au:%d/%m/%Y}")
    _tache(offre, auteur, maintenant)
    return offre


# Où en est une offre : un seul geste à la fois

def etape(offre, maintenant=None):
    """Le prochain geste : transmettre, accuse, reponse, acheteur, suite, vendeur, autre, expiree, ou rien."""
    if offre.close_le or vente_echouee(offre):
        return ""
    if depassee(offre):
        return "autre"  # avant tout : cet acheteur ne doit pas attendre une réponse qui ne viendra plus
    if expiree(offre, maintenant):
        return "expiree"  # aucun message ne redit comme valable une date passée
    if offre.etat == "recue":
        return "transmettre"
    if offre.etat == "transmise":
        if not offre.accuse_le:
            return "accuse"
        if offre.date_a_redire:
            return "redire"
        return "confirmer" if offre.a_confirmer else "reponse"
    if offre.etat == "contre_proposition":
        if not offre.acheteur_informe_le:
            return "acheteur"
        return "redire" if offre.date_a_redire else "suite"
    if offre.etat == "acceptee":
        if offre.suite_le:  # l'acheteur a dit oui à la proposition : le vendeur l'apprend d'abord
            if not offre.vendeur_informe_le:
                return "vendeur"
            return "" if offre.acheteur_informe_le else "acheteur"
        if not offre.acheteur_informe_le:
            return "acheteur"
        return "" if offre.vendeur_informe_le else "vendeur"
    if offre.etat == "refusee":
        if offre.suite_le:  # c'est l'acheteur qui a dit non à la contre-proposition : le vendeur doit le lire
            return "" if offre.vendeur_informe_le else "vendeur"
        return "" if offre.acheteur_informe_le else "acheteur"
    if offre.etat == "retiree":
        if (connue(offre) and not offre.vendeur_informe_le and not offre.motif.startswith("Remplacée")
                and pieces.vendeurs(offre.maison)):
            return "vendeur"
        return "confirmer" if offre.a_confirmer else ""
    if offre.etat == "caduque":  # elle remplaçait une offre que le vendeur a lue : il apprend qu'il n'y a plus rien
        return "vendeur" if connue(offre) and not offre.vendeur_informe_le and pieces.vendeurs(offre.maison) else ""
    return ""


GESTES = {"transmettre": "À transmettre au vendeur", "accuse": "Accusé de réception à envoyer",
          "reponse": "Réponse du vendeur attendue", "acheteur": "Acheteur à informer",
          "suite": "Réponse de l’acheteur attendue", "vendeur": "Vendeur à informer",
          "autre": "Acheteur à prévenir", "expiree": "Délai passé", "redire": "Nouvelle date à dire",
          "confirmer": "Écrit de l’acheteur à confirmer"}


def statut(offre, maintenant=None):
    """(mot, presse) pour la pastille : l'état, ou le geste qui attend."""
    maintenant = maintenant or timezone.now()
    geste = etape(offre, maintenant)
    if vente_echouee(offre):
        return "Vente non aboutie", False
    # L'ambre dit le retard, pas le travail normal : il ne vient que si le geste a dépassé son heure.
    presse = geste == "expiree" or (bool(geste) and Tache.objects.filter(
        offre=offre, faite_le__isnull=True, pour_le__lt=maintenant).exclude(genre="suivi").exists())
    if offre.etat == "acceptee":
        return ("Acceptée" if not geste else f"Acceptée · {GESTES[geste][0].lower()}{GESTES[geste][1:]}"), presse
    if not geste:
        if offre.etat == "refusee" and offre.motif.startswith("Une autre offre"):
            return "Non retenue", False
        return ETATS.get(offre.etat, offre.etat), False
    return GESTES[geste], presse


def a_faire(offre, maintenant=None):
    """Vrai si c'est à l'agent d'agir (et non au vendeur ou à l'acheteur de répondre)."""
    return etape(offre, maintenant) in ("transmettre", "accuse", "acheteur", "vendeur", "autre", "expiree", "redire",
                                       "confirmer")


def points(offre, maintenant=None):
    """Le fil de l'offre, dans l'ordre : ce qui est fait, ce qui attend."""
    geste = etape(offre, maintenant)

    def le(moment, comment=""):
        return f"le {_jour(timezone.localdate(moment))}" + (f", {comment}" if comment else "") if moment else ""

    lignes = [{"cle": "recue", "nom": "Offre écrite reçue", "fait": True, "detail": le(offre.recue_le, offre.recue_comment)},
              {"cle": "transmettre", "nom": "Transmise au vendeur", "fait": bool(offre.transmise_au_vendeur_le),
               "detail": le(offre.transmise_au_vendeur_le) or "le jour même, quel que soit le prix"},
              {"cle": "accuse", "nom": "Accusé de réception à l’acheteur", "fait": bool(offre.accuse_le),
               "detail": le(offre.accuse_le) or "il sait qu’elle est chez le vendeur, et jusqu’à quand"}]
    if offre.etat == "retiree":
        lignes.append({"cle": "retiree", "nom": "Retirée par l’acheteur" if offre.motif != "Remplacée par une nouvelle offre"
                       else "Remplacée par une nouvelle offre", "fait": True, "detail": le(offre.close_le or offre.suite_le)})
        if offre.transmise_au_vendeur_le and offre.motif != "Remplacée par une nouvelle offre":
            lignes.append({"cle": "vendeur", "nom": "Vendeur informé", "fait": bool(offre.vendeur_informe_le),
                           "detail": le(offre.vendeur_informe_le) or "il n’a plus à y répondre"})
        return lignes
    if offre.etat == "caduque" or geste == "expiree" and offre.etat in ("recue", "transmise"):
        lignes.append({"cle": "expiree", "nom": "Délai passé sans réponse du vendeur", "fait": offre.etat == "caduque",
                       "detail": le(offre.close_le) or f"elle valait jusqu’au {_jour(offre.valable_jusqu_au)}"})
        return lignes
    reponse = {"acceptee": "Le vendeur accepte", "refusee": "Le vendeur refuse",
               "contre_proposition": f"Le vendeur propose {_euros(offre.contre_montant or 0)}"}
    if offre.reponse_le:
        mot = "contre_proposition" if offre.contre_montant else ("refusee" if offre.etat == "refusee" else "acceptee")
        lignes.append({"cle": "reponse", "nom": reponse[mot], "fait": True, "detail": le(offre.reponse_le, offre.reponse_comment)})
    elif geste == "autre" or (offre.motif.startswith("Une autre offre") and not offre.reponse_le):
        lignes.append({"cle": "autre", "nom": "Une autre offre a été acceptée", "fait": bool(offre.autre_dit_le),
                       "detail": le(offre.autre_dit_le) or "à dire à cet acheteur, sans montant ni nom"})
        return lignes
    else:
        if geste == "redire":
            lignes.append({"cle": "redire", "nom": "Nouvelle date à dire au vendeur", "fait": False,
                           "detail": f"l’offre est maintenue jusqu’au {_jour(offre.valable_jusqu_au)}"})
        lignes.append({"cle": "reponse", "nom": "Réponse écrite du vendeur", "fait": False,
                       "detail": f"attendue au plus tard le {_jour(offre.valable_jusqu_au)}" if offre.valable_jusqu_au else ""})
        return lignes
    if offre.contre_montant:
        dite = bool(offre.acheteur_informe_le or offre.suite_le)
        lignes.append({"cle": "acheteur", "nom": "Proposition dite à l’acheteur", "fait": dite,
                       "detail": f"valable jusqu’au {_jour(offre.contre_jusqu_au)}"})
        if offre.suite_le:
            lignes.append({"cle": "suite", "nom": "L’acheteur accepte" if offre.etat == "acceptee" else "L’acheteur refuse",
                           "fait": True, "detail": le(offre.suite_le, offre.suite_comment)})
        elif geste == "autre" or offre.motif.startswith("Une autre offre"):
            lignes.append({"cle": "autre", "nom": "Une autre offre a été acceptée", "fait": bool(offre.autre_dit_le),
                           "detail": le(offre.autre_dit_le) or "à dire à cet acheteur, sans montant ni nom"})
            return lignes
        elif offre.motif.startswith("Contre-proposition restée") or geste == "expiree":
            lignes.append({"cle": "expiree", "nom": "Délai de la proposition passé", "fait": bool(offre.close_le),
                           "detail": le(offre.close_le) or f"elle valait jusqu’au {_jour(offre.contre_jusqu_au)}"})
            return lignes
        else:
            if geste == "redire":
                lignes.append({"cle": "redire", "nom": "Nouvelle date à dire à l’acheteur", "fait": False,
                               "detail": f"le vendeur maintient son prix jusqu’au {_jour(offre.contre_jusqu_au)}"})
            lignes.append({"cle": "suite", "nom": "Réponse écrite de l’acheteur", "fait": False,
                           "detail": f"attendue au plus tard le {_jour(offre.contre_jusqu_au)}"})
            return lignes
        lignes.append({"cle": "vendeur", "nom": "Vendeur informé", "fait": bool(offre.vendeur_informe_le),
                       "detail": le(offre.vendeur_informe_le) or "il apprend la réponse de l’acheteur"})
        if offre.etat == "acceptee":
            lignes.append({"cle": "acheteur", "nom": "Suite confirmée à l’acheteur", "fait": bool(offre.acheteur_informe_le),
                           "detail": le(offre.acheteur_informe_le) or "notaire, compromis, délai de rétractation"})
        return lignes
    lignes.append({"cle": "acheteur", "nom": "Réponse dite à l’acheteur", "fait": bool(offre.acheteur_informe_le),
                   "detail": le(offre.acheteur_informe_le)})
    if offre.etat == "acceptee":
        lignes.append({"cle": "vendeur", "nom": "Suite confirmée au vendeur", "fait": bool(offre.vendeur_informe_le),
                       "detail": le(offre.vendeur_informe_le) or "notaire, compromis, délai de l’acheteur"})
    return lignes


# Les messages : ce que l'acheteur et le vendeur lisent

def _vous(maison):
    """« chacun de vous » quand ils sont plusieurs à devoir répondre."""
    return len(pieces.vendeurs(maison)) > 1


def _financement(offre):
    """Ce que le vendeur lit du financement : le mode, et si l'agence a vu un justificatif. Jamais un montant."""
    vu = justificatif_vu(offre)
    preuve = ("j’ai vu l’accord de principe de la banque ; ce n’est pas encore un prêt accordé" if vu else
              "je n’ai pas encore vu de justificatif de la banque, je le demande")
    leur = _ils(offre, "son", "leur")
    return {"comptant": "sans prêt" + ("" if not vu else " ; j’ai vu un justificatif des fonds"),
            "pret": f"avec un prêt ; {preuve}",
            "pret_relais": f"avec un prêt relais, en attendant la vente de {leur} bien actuel ; {preuve}",
            "vente_prealable": f"l’achat dépend de la vente de {leur} bien actuel"}.get(offre.financement, "à préciser")


def _ecart(montant, mandat):
    if not mandat or not mandat.prix or montant == mandat.prix:
        return "C’est le prix du mandat."
    if montant > mandat.prix:
        return f"C’est {_euros(montant - mandat.prix)} de plus que le prix du mandat ({_euros(mandat.prix)})."
    return f"C’est {_euros(mandat.prix - montant)} de moins que le prix du mandat ({_euros(mandat.prix)})."


def _prix_pour_le_vendeur(montant, mandat):
    return (f"{_euros(montant)}, honoraires de l’agence inclus, soit {_euros(net_vendeur(montant, mandat))} pour vous")


def _maison_pour_l_acheteur(maison):
    return f"la maison {visites._de(maison.commune)}" if maison.commune else "la maison"


def _prochain_jour(maintenant):
    """Le prochain jour où l'agence appelle : ni dimanche ni férié."""
    return timezone.localdate(visites.jour_ouvre_suivant(maintenant or timezone.now()))


def _appel_promis(maintenant):
    """« lundi 28 décembre » : le jour de l'appel promis, que porte une tâche."""
    return _jour(_prochain_jour(maintenant))


def _bonjour(offre):
    """Une offre à deux noms salue les deux."""
    if a_plusieurs(offre):
        return f"Bonjour {nom_de(offre)},"
    return visites._salut(offre.acheteur)


def _conditions_du_pret(offre):
    if offre.financement in ("pret", "pret_relais"):
        return (" Vous achetez avec un prêt : s’il vous est refusé, la vente s’annule sans frais pour vous. Cette "
                "condition sera écrite dans le compromis.")
    return ""


def au_prix_du_mandat(offre):
    mandat = mandat_des_chiffres(offre.maison)
    return bool(mandat and mandat.prix and offre.montant >= mandat.prix)


def message(offre, geste=None, agent=None, maintenant=None):
    """(à qui, titre, objet du courriel, texte) du message que demande le geste en cours, ou None."""
    maintenant = maintenant or timezone.now()
    geste = geste if geste is not None else etape(offre, maintenant)
    maison, mandat = offre.maison, mandat_des_chiffres(offre.maison)
    bonjour_acheteur, signature = _bonjour(offre), pieces._signature(agent)
    la_maison = _maison_pour_l_acheteur(maison)
    plusieurs_vendeurs = _vous(maison)
    le_vendeur, il = ("Les vendeurs", "ils") if plusieurs_vendeurs else ("Le vendeur", "il")

    def v(seul, plusieurs):
        return plusieurs if plusieurs_vendeurs else seul

    ils = _ils(offre, "il", "ils")
    autres = autres_en_cours(offre, maintenant)
    sous_mandat = mandat_de(maison) is not None
    if geste in ("transmettre", "vendeur", "redire") and not pieces.vendeurs(maison) and not (
            geste == "redire" and offre.etat == "contre_proposition"):
        return None
    if geste == "transmettre":
        visite = a_visite(offre)
        connues = [o for o in autres if o.transmise_au_vendeur_le and not expiree(o, maintenant)]
        remplace = offre.remplace if offre.remplace_id else None
        while remplace is not None and not remplace.transmise_au_vendeur_le:  # la dernière que le vendeur a lue
            remplace = remplace.remplace if remplace.remplace_id else None
        tenu = contre_en_cours(maison, offre, maintenant)
        debut = "J’ai reçu une offre d’achat écrite pour votre maison"
        if timezone.localdate(offre.recue_le) == timezone.localdate(maintenant):
            debut = "J’ai reçu aujourd’hui une offre d’achat écrite pour votre maison"
        debut += ", que je vous joins telle que je l’ai reçue"
        if remplace:
            debut += f". Elle remplace celle de {_euros(remplace.montant)} que je vous avais transmise"
            if remplace.contre_montant and not remplace.suite_le:
                debut += (f". Votre proposition de {_euros(remplace.contre_montant)} n’a donc plus d’objet : ce prix ne "
                          "vous engage plus")
        elif connues:
            def dite(o):
                if o.etat == "contre_proposition":
                    return (f"{nom_de(o)} ({_euros(o.montant)}, à qui vous avez proposé {_euros(o.contre_montant)} "
                            f"jusqu’au {_jour(o.contre_jusqu_au)})")
                return f"{nom_de(o)} ({_euros(o.montant)}, valable jusqu’au {_jour(o.valable_jusqu_au)})"
            debut += (". C’est une nouvelle offre : celle de " + pieces._liste([dite(o) for o in connues])
                      + (" reste en cours" if len(connues) == 1 else " restent en cours"))
        a, n_a = _ils(offre, "a", "ont"), _ils(offre, "n’a", "n’ont")
        lignes = [f"• De : {nom_de(offre)}" + (f", qui {a} visité la maison le {_jour(timezone.localdate(visite.creneau))}"
                                                if visite else f", qui {n_a} pas encore visité la maison"),
                  f"• Prix proposé : {_prix_pour_le_vendeur(offre.montant, mandat)}. {_ecart(offre.montant, mandat)}",
                  f"• Financement : {_financement(offre)}."]
        if offre.conditions:
            lignes.append(f"• Autres demandes de l’offre : {offre.conditions}")
        lignes.append(f"• Valable jusqu’au {_jour(offre.valable_jusqu_au)} inclus.")
        vous = "chacun de vous" if plusieurs_vendeurs else "vous"
        if not sous_mandat:
            fin = ("Notre mandat a pris fin : je vous transmets cette offre parce que je l’ai reçue, mais je ne peux plus "
                   "recueillir votre accord. Je vous appelle aujourd’hui pour voir avec vous la suite à lui donner.")
        elif tenu:
            fin = (f"Vous avez proposé {_euros(tenu.contre_montant)} à {nom_de(tenu)} jusqu’au "
                   f"{_jour(tenu.contre_jusqu_au)} : ce prix vous tient. D’ici leur réponse ou cette date, vous pouvez "
                   "seulement refuser cette nouvelle offre, ou attendre. Je vous appelle aujourd’hui pour en parler."
                   ).replace("D’ici leur réponse", "D’ici sa réponse" if not a_plusieurs(tenu) else "D’ici leur réponse")
        elif au_prix_du_mandat(offre):
            fin = ("Cette offre est au prix de votre mandat. Je vous appelle aujourd’hui : ne répondez pas avant que "
                   "nous en ayons parlé.")
        else:
            fin = ("Vous êtes libre d’accepter, de refuser ou de proposer un autre prix : c’est vous qui décidez. "
                   "Je vous appelle aujourd’hui pour en parler.")
        if sous_mandat:
            fin += (f" Votre réponse compte quand elle est écrite : un SMS ou un courriel de {vous} suffit. Attention : "
                "un oui écrit vous engage à vendre à ce prix, et vous ne pourrez plus accepter une autre offre, même "
                "plus élevée. Un autre prix proposé par écrit vous engage de la même façon, jusqu’à la date que vous "
                "fixez ; c’est aussi refuser l’offre telle qu’elle est : si l’acheteur dit non, son offre ne tient plus. "
                f"Sans réponse écrite le {_jour(offre.valable_jusqu_au)} au soir, l’offre prend fin.")
        return ("vendeur", "Au vendeur : l’offre reçue", "Une offre d’achat pour votre maison",
                "\n\n".join([pieces._salut(maison), debut + ".", "\n".join(lignes), fin, signature]))
    if geste == "accuse":
        corps = (f"J’ai bien reçu, {offre.recue_comment}, votre offre d’achat de {_euros(offre.montant)} pour {la_maison}. "
                 "Ce prix comprend les honoraires de l’agence, qui sont à la charge du vendeur : vous n’avez rien à y "
                 "ajouter, hors frais de notaire (environ 7 à 8 % du prix).")
        suite = (f"Je l’ai transmise {v('au vendeur', 'aux vendeurs')}, qui {v('connaît', 'connaissent')} donc votre nom, "
                 f"votre prix et votre mode de financement. Elle est valable jusqu’au {_jour(offre.valable_jusqu_au)} "
                 f"inclus : je vous donne la réponse dès que je l’ai, qu’{il} {v('accepte', 'acceptent')}, qu’{il} "
                 f"{v('refuse', 'refusent')} ou qu’{il} {v('propose', 'proposent')} un autre prix. Sans réponse écrite ce "
                 "jour-là au soir, votre offre prend fin et je vous le confirme par écrit.")
        if autres:
            suite += (" Une autre offre est en cours sur cette maison. Je ne dis à aucun acheteur le nom ni le montant "
                      "de l’offre d’un autre : je dis seulement qu’une autre offre existe.")
        regles = (f"Si {v('le vendeur accepte', 'les vendeurs acceptent')} par écrit avant cette date, {v('son', 'leur')} "
                  "oui vous engage à acheter à ce prix, et la vente se poursuit par un compromis signé chez le notaire ; "
                  "vous aurez alors dix jours pour vous rétracter, sans avoir à dire pourquoi. Aucune somme n’est à "
                  "verser à ce stade." + _conditions_du_pret(offre))
        if not sous_mandat:
            suite = (f"Je l’ai transmise {v('au vendeur', 'aux vendeurs')}, qui {v('connaît', 'connaissent')} donc votre "
                     "nom, votre prix et votre mode de financement. Je dois vous dire que le mandat de vente de l’agence "
                     "a pris fin : je ne peux plus recueillir sa réponse. Je vous écris dès que je sais comment la vente "
                     f"peut se poursuivre, et au plus tard le {_jour(offre.valable_jusqu_au)}.")
            regles = "Tant que rien n’est signé de part et d’autre, votre offre ne vous engage à rien de plus."
        return ("acheteur", "À l’acheteur : offre bien reçue", "Votre offre d’achat",
                "\n\n".join([bonjour_acheteur, corps, suite, regles, signature]))
    if geste == "acheteur":
        jour = _appel_promis(maintenant)
        if offre.etat == "acceptee":
            if offre.suite_le:
                debut = (f"{v('Le vendeur est prévenu', 'Les vendeurs sont prévenus')} de votre accord : vous êtes d’accord, "
                         f"{v('lui', 'eux')} et vous, sur le prix de {_euros(offre.prix_convenu)}, honoraires de l’agence "
                         "inclus. Cet accord sera repris dans le compromis.")
            else:
                debut = (f"Bonne nouvelle : {v('le vendeur a accepté', 'les vendeurs ont accepté')} par écrit votre offre "
                         f"de {_euros(offre.prix_convenu)} pour {la_maison}. Vous êtes donc d’accord sur le prix, et cet "
                         "accord sera repris dans le compromis.")
            suite = (f"La suite se passe chez le notaire : il prépare le compromis, que vous signez avec "
                     f"{v('le vendeur', 'les vendeurs')}. Vous aurez ensuite dix jours pour vous rétracter, à compter du "
                     "lendemain du jour où le compromis signé vous est remis. Aucune somme n’est à verser avant le "
                     "compromis ; à sa signature, le notaire vous demandera un dépôt, en général 5 à 10 % du prix. "
                     + {"pret": "Ce dépôt vous est rendu en entier si vous vous rétractez dans les dix jours, ou si votre "
                                "prêt est refusé : cette condition sera écrite dans le compromis.",
                        "pret_relais": "Ce dépôt vous est rendu en entier si vous vous rétractez dans les dix jours, ou si "
                                       "votre prêt est refusé : cette condition sera écrite dans le compromis.",
                        "comptant": "Ce dépôt vous est rendu en entier si vous vous rétractez dans les dix jours. Vous "
                                    "achetez sans prêt : le compromis le dira, et un refus de prêt ne pourra pas annuler "
                                    "la vente."}.get(offre.financement,
                                                     "Ce dépôt vous est rendu en entier si vous vous rétractez dans les "
                                                     "dix jours.")
                     + (" Votre achat dépend de la vente de votre bien actuel : cette condition et son délai seront "
                        "écrits dans le compromis." if offre.financement in ("pret_relais", "vente_prealable") else ""))
            a_faire_ = (f"Je vous appelle {jour} pour deux choses : le nom de votre notaire, si vous en avez un (sinon celui "
                        f"{v('du vendeur', 'des vendeurs')} peut s’occuper des deux), et la date qui vous convient pour "
                        "signer. La loi me demande aussi de vérifier votre identité avant le compromis : gardez une pièce "
                        "d’identité à portée de main.")
            return ("acheteur", "À l’acheteur : offre acceptée", "Votre offre est acceptée",
                    "\n\n".join([bonjour_acheteur, debut, suite, a_faire_, signature]))
        if offre.etat == "contre_proposition":
            corps = (f"{le_vendeur} {v('a', 'ont')} étudié votre offre de {_euros(offre.montant)} pour {la_maison}. "
                     f"{il.capitalize()} ne {v('la retient', 'la retiennent')} pas à ce prix, et vous "
                     f"{v('propose', 'proposent')} {_euros(offre.contre_montant)}, honoraires de l’agence inclus.")
            if offre.contre_conditions:
                corps += f" {il.capitalize()} {v('demande', 'demandent')} aussi : {offre.contre_conditions}"
                corps += "" if corps.endswith(".") else "."
                corps += " Rien d’autre ne change dans votre offre."
            else:
                corps += " Rien d’autre ne change dans votre offre."
            suite = (f"Cette proposition est valable jusqu’au {_jour(offre.contre_jusqu_au)} inclus. Vous êtes libre de "
                     "dire oui, non, ou de proposer un autre prix : répondez-moi par écrit, un SMS ou un courriel suffit. "
                     "Un oui écrit de votre part vous engage à acheter à ce prix ; vous garderez vos dix jours de "
                     "rétractation après le compromis. Sans réponse écrite ce jour-là au soir, la proposition prend fin. "
                     f"Votre offre de {_euros(offre.montant)} ne tient plus : si vous dites non, il faudra m’en écrire "
                     "une nouvelle.")
            if autres:
                suite += (" Une autre offre est en cours sur cette maison ; je ne dis à aucun acheteur le montant de "
                          "l’offre d’un autre.")
            return ("acheteur", "À l’acheteur : un autre prix est proposé", "La réponse à votre offre",
                    "\n\n".join([bonjour_acheteur, corps, suite, signature]))
        corps = (f"{le_vendeur} {v('a', 'ont')} étudié votre offre de {_euros(offre.montant)} pour {la_maison}. "
                 f"{il.capitalize()} ne {v('la retient', 'la retiennent')} pas et ne {v('propose', 'proposent')} pas "
                 "d’autre prix : votre offre prend fin et ne vous engage plus.")
        if offre.contre_montant:  # un prix avait été proposé, et son délai est passé avant d'être dit
            corps = (f"{le_vendeur} {v('n’a', 'n’ont')} pas retenu votre offre de {_euros(offre.montant)} pour "
                     f"{la_maison}. {il.capitalize()} {v('avait', 'avaient')} proposé {_euros(offre.contre_montant)} "
                     f"jusqu’au {_jour(offre.contre_jusqu_au)} : ce délai est passé, et cette proposition ne tient plus. "
                     "Votre offre prend fin et ne vous engage plus. Je vous appelle aujourd’hui pour en parler.")
        suite = ("Si vous souhaitez présenter une nouvelle offre, écrivez-la-moi : je la transmets de la même "
                 "façon. Sinon, je reste à votre disposition pour la suite de votre recherche.")
        return ("acheteur", "À l’acheteur : offre non retenue", "La réponse à votre offre",
                "\n\n".join([bonjour_acheteur, corps, suite, signature]))
    if geste == "vendeur":
        bonjour, jour = pieces._salut(maison), _appel_promis(maintenant)
        attendent = [o for o in autres if o.etat == "transmise"]
        if acceptee_de(maison) or not sous_mandat or contre_en_cours(maison, offre, maintenant):
            reste = "Je vous appelle aujourd’hui pour en parler."
        elif attendent:
            un = len(attendent) == 1
            reste = (("L’offre de " if un else "Les offres de ") + pieces._liste(
                [f"{nom_de(o)} ({_euros(o.montant)}, valable jusqu’au {_jour(o.valable_jusqu_au)})" for o in attendent])
                + (" attend" if un else " attendent") + " toujours votre réponse écrite : vous pouvez "
                + ("de nouveau " if offre.contre_montant else "") + ("l’accepter, la refuser" if un else
                                                                     "en accepter une, les refuser")
                + " ou proposer un autre prix. Je vous appelle aujourd’hui pour en parler.")
        else:
            reste = "Votre maison reste en vente, et les visites continuent. Je vous appelle aujourd’hui pour en parler."
        lue = connue(offre) or offre
        if offre.etat == "acceptee":
            if offre.suite_le:
                debut = (f"{nom_de(offre)} {_ils(offre, 'accepte', 'acceptent')} par écrit votre proposition : vous êtes "
                         f"d’accord sur le prix de {_prix_pour_le_vendeur(offre.prix_convenu, mandat)}.")
            else:
                debut = (f"Je transmets votre accord à {nom_de(offre)} : vous êtes d’accord sur le prix de "
                         f"{_prix_pour_le_vendeur(offre.prix_convenu, mandat)}.")
            reserves = "une fois ce délai passé"
            if offre.financement in ("pret", "pret_relais"):
                reserves += ", et le prêt obtenu"
            if offre.financement in ("pret_relais", "vente_prealable"):
                reserves = reserves.replace(", et le prêt", ", le prêt") + f" et {_ils(offre, 'son', 'leur')} bien actuel vendu"
            suite = ("La suite se passe chez le notaire, qui prépare le compromis. Après la signature, l’acheteur a dix "
                     f"jours pour se rétracter : la vente ne sera donc sûre qu’{reserves}. Vous recevez le prix le "
                     "jour de l’acte définitif, en général deux à trois mois après le compromis. À la signature du compromis, "
                     "l’acheteur verse un dépôt chez le notaire, en général 5 à 10 % du prix.")
            if autres:
                suite += (" Je préviens " + ("l’autre acheteur que son offre n’est pas retenue"
                                             if len(autres) == 1 else "les autres acheteurs que leur offre n’est pas retenue")
                          + ".")
            suite += (" D’ici le compromis, je garde le contact avec les personnes intéressées, sans organiser de "
                      "nouvelle visite sauf si vous me le demandez.")
            a_faire_ = f"Je vous appelle {jour} pour le nom de votre notaire et la date qui vous convient pour signer."
            return ("vendeur", "Au vendeur : la suite de la vente", "Offre acceptée : la suite",
                    "\n\n".join([bonjour, debut, suite, a_faire_, signature]))
        if offre.etat == "retiree":
            retire = _ils(offre, "retire par écrit son", "retirent par écrit leur")
            if lue.contre_montant:
                corps = (f"{nom_de(offre)} {retire} offre de {_euros(lue.montant)}. Votre proposition de "
                         f"{_euros(lue.contre_montant)} n’a donc plus d’objet : ce prix ne vous engage plus. "
                         + reste)
            else:
                corps = (f"{nom_de(offre)} {retire} offre de {_euros(lue.montant)}. Vous n’avez donc plus à y "
                         "répondre. " + reste)
            return ("vendeur", "Au vendeur : offre retirée", "L’offre est retirée",
                    "\n\n".join([bonjour, corps, signature]))
        if offre.etat == "caduque":
            corps = (f"L’offre de {nom_de(offre)} ({_euros(lue.montant)}) que je vous avais transmise a pris fin : vous "
                     "n’avez plus à y répondre. " + (f"Votre proposition de {_euros(lue.contre_montant)} ne vous engage "
                                                     "plus. " if lue.contre_montant else "") + reste)
            return ("vendeur", "Au vendeur : l’offre a pris fin", "L’offre a pris fin",
                    "\n\n".join([bonjour, corps, signature]))
        if offre.etat == "contre_proposition":  # délai de sa proposition passé
            corps = (f"Votre proposition de {_euros(offre.contre_montant)} à {nom_de(offre)} valait jusqu’au "
                     f"{_jour(offre.contre_jusqu_au)}. Ce délai est passé sans accord écrit de l’acheteur : elle a pris "
                     "fin, et ce prix ne vous engage plus. " + reste)
            return ("vendeur", "Au vendeur : proposition restée sans suite", "Votre proposition a pris fin",
                    "\n\n".join([bonjour, corps, signature]))
        corps = (f"{nom_de(offre)} {_ils(offre, 'a refusé', 'ont refusé')} par écrit votre proposition de "
                 f"{_euros(offre.contre_montant)} : ce prix ne vous engage plus, et {_ils(offre, 'son', 'leur')} offre de "
                 f"{_euros(offre.montant)} ne tient plus non plus. " + reste)
        return ("vendeur", "Au vendeur : proposition refusée", "La réponse à votre proposition",
                "\n\n".join([bonjour, corps, signature]))
    if geste == "redire":
        if offre.etat == "contre_proposition":
            corps = (f"{le_vendeur} {v('maintient', 'maintiennent')} par écrit {v('sa', 'leur')} proposition de "
                     f"{_euros(offre.contre_montant)} pour {la_maison} jusqu’au {_jour(offre.contre_jusqu_au)} inclus. "
                     "Répondez-moi par écrit d’ici là : oui, non, ou un autre prix.")
            return ("acheteur", "À l’acheteur : la proposition est maintenue", "La proposition est maintenue",
                    "\n\n".join([bonjour_acheteur, corps, signature]))
        vous = "la réponse écrite de chacun de vous" if plusieurs_vendeurs else "votre réponse écrite"
        corps = (f"{nom_de(offre)} {_ils(offre, 'maintient', 'maintiennent')} par écrit "
                 f"{_ils(offre, 'son', 'leur')} offre de {_euros(offre.montant)} jusqu’au "
                 f"{_jour(offre.valable_jusqu_au)} inclus. J’attends {vous} d’ici là : oui, non, "
                 "ou un autre prix. Comme pour la première date, un oui écrit vous engage à vendre à ce prix ; sans "
                 f"réponse écrite le {_jour(offre.valable_jusqu_au)} au soir, l’offre prend fin.")
        tenu = contre_en_cours(maison, offre, maintenant)
        if not sous_mandat or tenu:
            corps = corps.split(" J’attends ")[0] + (
                " Notre mandat a pris fin : je ne peux plus recueillir votre accord." if not sous_mandat else
                f" Tant que votre proposition de {_euros(tenu.contre_montant)} à {nom_de(tenu)} court, vous pouvez "
                "seulement refuser cette offre, ou attendre.")
        return ("vendeur", "Au vendeur : l’offre est maintenue", "L’offre est maintenue",
                "\n\n".join([pieces._salut(maison), corps, signature]))
    if geste == "confirmer":
        su = v("Le vendeur en est informé", "Les vendeurs en sont informés")
        if offre.etat == "retiree":
            corps = (f"J’ai bien reçu votre écrit : votre offre de {_euros(offre.montant)} pour {la_maison} est retirée, "
                     "et elle ne vous engage plus. " + (su + ". " if offre.vendeur_informe_le else "")
                     + "Si une autre maison vous intéresse, écrivez-moi : je vous réponds dans la journée.")
            return ("acheteur", "À l’acheteur : retrait bien reçu", "Votre offre est retirée",
                    "\n\n".join([bonjour_acheteur, corps, signature]))
        corps = (f"J’ai bien reçu votre écrit : votre offre de {_euros(offre.montant)} pour {la_maison} est maintenue "
                 f"jusqu’au {_jour(offre.valable_jusqu_au)} inclus.{' ' + su + '.' if pieces.vendeurs(maison) else ''} "
                 + (f"Jusqu’à cette date, un oui écrit de {v('sa', 'leur')} part vous engage à acheter à ce prix. "
                    if sous_mandat and not contre_en_cours(maison, offre, maintenant) else "")
                 + "Je vous écris dès que j’ai une réponse, et au plus tard le lendemain de cette date.")
        return ("acheteur", "À l’acheteur : nouvelle date bien reçue", "Votre offre est maintenue",
                "\n\n".join([bonjour_acheteur, corps, signature]))
    if geste == "expiree":
        if offre.etat == "contre_proposition":
            return _message_brut(offre, "vendeur", agent, maintenant)
        corps = (f"Votre offre de {_euros(offre.montant)} pour {la_maison} valait jusqu’au "
                 f"{_jour(offre.valable_jusqu_au)}. Ce délai est passé sans réponse écrite "
                 f"{v('du vendeur', 'des vendeurs')} : elle a pris fin, et ne vous engage plus.")
        if offre.etat == "recue":
            corps = (f"Votre offre de {_euros(offre.montant)} pour {la_maison} valait jusqu’au "
                     f"{_jour(offre.valable_jusqu_au)}. Ce délai est passé sans qu’elle ait pu être transmise "
                     f"{v('au vendeur', 'aux vendeurs')} : elle a pris fin, et ne vous engage plus.")
        suite = ("Si la maison vous intéresse toujours, vous pouvez m’écrire une nouvelle offre : je la transmets "
                 "aussitôt.")
        return ("acheteur", "À l’acheteur : offre restée sans réponse", "Votre offre a pris fin",
                "\n\n".join([bonjour_acheteur, corps, suite, signature]))
    if geste == "autre":
        corps = (f"{v('Le vendeur', 'Les vendeurs')} de {la_maison} {v('a', 'ont')} accepté une autre offre. " + (
                     "La proposition de prix qui vous était faite ne tient donc plus, et votre offre prend fin : elle ne "
                     "vous engage plus." if offre.etat == "contre_proposition" and offre.acheteur_informe_le else
                     f"Votre offre de {_euros(offre.montant)} ne peut donc pas être retenue ; elle prend fin et ne vous "
                     "engage plus."))
        suite = ("Un vendeur choisit selon le prix, mais aussi le financement et le calendrier ; je ne peux pas vous "
                 "dire le montant de l’autre offre, comme je ne dis pas le vôtre. Une vente n’est sûre qu’après le "
                 "compromis et le délai de rétractation : si vous voulez que je vous rappelle au cas où celle-ci "
                 "n’irait pas au bout, ou que je continue de chercher pour vous, dites-le-moi d’un mot. Je vous appelle "
                 "aujourd’hui pour en parler.")
        return ("acheteur", "À l’acheteur : offre non retenue", "Votre offre",
                "\n\n".join([bonjour_acheteur, corps, suite, signature]))
    return None


_message_brut = message


def message(offre, geste=None, agent=None, maintenant=None):  # noqa: F811
    prevu = _message_brut(offre, geste, agent, maintenant)
    if prevu is None:
        return None
    return prevu[0], prevu[1], prevu[2], prevu[3].replace(" ; ", "\u00a0; ")


def empreinte(texte):
    return hashlib.sha256((texte or "").encode()).hexdigest()[:16]


# Les tâches : chaque geste qui attend en porte une, qui mène à l'écran de l'offre

def _fermer_les_taches(offre, maintenant, appels=False):
    """Les appels promis restent ouverts d'un geste à l'autre ; ils ne se ferment qu'avec l'offre."""
    taches = Tache.objects.filter(offre=offre, faite_le__isnull=True)
    if not appels:
        taches = taches.exclude(genre="appel").exclude(genre="suivi")
    else:  # l'appel promis dans le dernier message reste dû
        taches = taches.exclude(genre="appel", titre__contains="suite de l’offre").exclude(
            genre="appel", titre__contains="n’est pas retenue")
    taches.update(faite_le=maintenant)


def vente_non_aboutie(vente, maintenant=None):
    """À appeler quand une vente échoue : « une autre offre est acceptée » n'est plus vrai, ces tâches tombent."""
    maintenant = maintenant or timezone.now()
    Tache.objects.filter(offre__maison=vente.offre.maison, faite_le__isnull=True, genre="").exclude(
        offre=vente.offre).filter(titre__contains="offre est acceptée").update(faite_le=maintenant)


def _jour_travaille(jour):
    """Ni dimanche ni férié : on recule au dernier jour où l'agence travaille."""
    from .horaires import est_ferie
    while jour.weekday() == 6 or est_ferie(jour):
        jour -= timedelta(days=1)
    return jour


def _le_matin(jour, maintenant):
    matin = timezone.make_aware(timezone.datetime.combine(jour, timezone.datetime.min.time())) + timedelta(hours=10)
    return max(matin, maintenant)


def _tache(offre, auteur, maintenant):
    """Ferme la tâche du geste fait, et pose celle du geste suivant."""
    _fermer_les_taches(offre, maintenant, appels=bool(offre.close_le) and offre.etat != "acceptee")
    geste, qui = etape(offre, maintenant), nom_de(offre)
    vite = maintenant + timedelta(hours=2)  # à faire dans la foulée : en retard seulement si cela traîne
    titres = {"transmettre": (f"Transmettre au vendeur l’offre de {qui}", vite),
              "accuse": (f"Accuser réception de l’offre de {qui}", vite),
              # La veille du dernier jour : il reste le temps de relancer avant que l'offre prenne fin.
              "reponse": (f"Offre de {qui} : relancer le vendeur",
                          _le_matin(_jour_travaille(offre.valable_jusqu_au - timedelta(days=1)), vite)
                          if offre.valable_jusqu_au else vite),
              "redire": (f"Offre de {qui} : dire la nouvelle date", vite),
              "confirmer": (f"Confirmer à {qui} son écrit", vite),
              "acheteur": (f"Dire à {qui} la réponse du vendeur", vite),
              "suite": (f"Proposition du vendeur : relancer {qui}",
                        _le_matin(_jour_travaille(offre.contre_jusqu_au - timedelta(days=1)), vite)
                        if offre.contre_jusqu_au else vite),
              "vendeur": (f"Dire au vendeur la suite de l’offre de {qui}", vite),
              "autre": (f"Prévenir {qui} : une autre offre est acceptée", vite),
              "expiree": (f"Offre de {qui} : délai passé, le dire", vite)}
    if geste == "reponse" and mandat_de(offre.maison) is None:
        return
    if geste in titres:
        titre, quand = titres[geste]
        Tache.objects.create(titre=titre[:200], pour_le=quand, maison=offre.maison, offre=offre,
                             responsable=offre.responsable or auteur)


def _appel(offre, auteur, personne, maintenant, pourquoi="notaire et date du compromis", aujourd_hui=False):
    """L'appel promis dans le message : une tâche le porte, le jour dit."""
    if personne is None:
        return
    if aujourd_hui:  # « aujourd'hui » reste aujourd'hui, même tard le soir
        soir = timezone.localtime(maintenant).replace(hour=23, minute=59, second=0, microsecond=0)
        quand = min(maintenant + timedelta(hours=2), soir)
    else:
        jour = _prochain_jour(maintenant)
        quand = timezone.make_aware(timezone.datetime.combine(jour, timezone.datetime.min.time())) + timedelta(hours=18)
    Tache.objects.create(titre=f"Appeler {personne} : {pourquoi}"[:200], genre="appel", pour_le=quand, offre=offre,
                         maison=offre.maison, personne=personne, responsable=offre.responsable or auteur)


# Les gestes

def _ecrit(comment):
    if comment not in ECRITS:
        raise ValidationError("Indiquez par quel écrit : c’est cet écrit qui fait foi, pas un appel.")
    return comment


def _accord(offre, auteur, prix, maintenant):
    """Les deux sont d'accord par écrit sur le prix : la vente commence, et les autres offres ne peuvent plus aboutir."""
    mandat = mandat_de(offre.maison)
    if mandat is None:
        raise ValidationError("Le mandat n’est plus en cours : cette offre ne peut pas être acceptée ici.")
    dernier = Controle.objects.filter(personne=offre.acheteur, maison=offre.maison).order_by("-pk").first()
    if dernier and dernier.refuse and auteur.role != auteur.Role.TITULAIRE:
        raise ValidationError("Le contrôle d’identité de cet acheteur a été refusé : seul le titulaire de la carte "
                              "peut noter cet accord. Appelez-le.")
    offre.etat, offre.prix_convenu = "acceptee", prix
    offre.save()
    Vente.objects.create(mandat=mandat, offre=offre, responsable=offre.responsable or auteur)
    Journal.objects.create(auteur=auteur, action="offre acceptée", objet=f"Offre {offre.pk}",
                           detail=f"{nom_de(offre)}, {_euros(prix)}")
    for autre in en_cours(offre.maison).exclude(pk=offre.pk):
        _tache(autre, auteur, maintenant)


@transaction.atomic
def noter(offre, auteur, quoi, maintenant=None, vu=None, **dit):
    """Un geste de l'agent sur une offre. « vu » est l'empreinte du texte affiché : on ne garde que ce qui est parti."""
    maintenant = maintenant or timezone.now()
    offre = Offre.objects.select_for_update().get(pk=offre.pk)
    geste, etat_avant = etape(offre, maintenant), offre.etat
    vendeurs_ = pieces.vendeurs(offre.maison)

    def parti(attendu):
        prevu = message(offre, attendu, auteur, maintenant)
        if prevu is None:
            return None
        if vu is not None and vu != empreinte(prevu[3]):
            raise ValidationError("Le texte a changé depuis l’affichage : relisez le message ci-dessous, renvoyez-le, "
                                  "puis notez l’envoi.")
        a_qui = [offre.acheteur] if prevu[0] == "acheteur" else pieces.vendeurs(offre.maison)
        courriers.garder(a_qui, offre.maison, auteur, prevu[1].split(" : ", 1)[-1].capitalize(), prevu[3], maintenant)
        return prevu

    if quoi in ("transmettre", "accuse", "acheteur", "vendeur", "autre", "expiree", "redire", "confirmer") and quoi != geste:
        if quoi == "accuse" and geste == "transmettre":
            raise ValidationError("Transmettez d’abord l’offre au vendeur : l’accusé de réception dit qu’elle est chez lui.")
        return offre  # second appui, ou écran resté ouvert : le geste est déjà fait
    if quoi == "transmettre":
        parti("transmettre")
        offre.etat, offre.transmise_au_vendeur_le = "transmise", maintenant
        vendeurs = pieces.vendeurs(offre.maison)
        # « Je vous appelle aujourd'hui » : une tâche porte l'appel.
        _appel(offre, auteur, vendeurs[0] if vendeurs else None, maintenant, f"offre de {nom_de(offre)}", True)
        for autre in autres_en_cours(offre):  # chacun sait qu'il n'est plus seul, sans nom ni montant
            _appel(autre, auteur, autre.acheteur, maintenant,
                   "une autre offre est arrivée", True)  # sans nom ni montant ; la sienne se maintient ou se modifie par écrit
        if offre.financement in ("pret", "pret_relais") and not justificatif_vu(offre):
            # « je le demande » : une tâche le porte, jusqu'au compromis
            Tache.objects.create(titre=f"Accord de banque : {offre.acheteur}"[:200], genre="suivi",
                                 pour_le=maintenant + timedelta(days=2), maison=offre.maison, personne=offre.acheteur,
                                 offre=offre, responsable=offre.responsable or auteur)
    elif quoi == "redire":
        parti("redire")
        offre.date_a_redire = False
        if offre.etat != "contre_proposition":
            offre.date_dite = None  # la nouvelle date est lue : c'est elle qui vaut désormais
        else:
            offre.contre_date_dite = None
    elif quoi == "confirmer":
        parti("confirmer")
        offre.a_confirmer = ""
        if offre.etat == "retiree":
            offre.close_le = offre.close_le or maintenant
    elif quoi == "accuse":
        parti("accuse")
        offre.accuse_le = maintenant
    elif quoi == "reponse":
        if expiree(offre, maintenant) and offre.etat == "transmise":
            raise ValidationError("Le délai de l’offre est passé : l’acheteur doit d’abord la prolonger par écrit.")
        if geste not in ("reponse", "redire") or offre.etat != "transmise":
            raise ValidationError("Cette offre n’attend pas de réponse du vendeur.")
        reponse = dit.get("reponse", "")
        if reponse not in ("acceptee", "refusee", "contre_proposition"):
            raise ValidationError("Choisissez la réponse du vendeur.")
        comment = _ecrit(dit.get("comment", ""))
        if signataires(offre.maison) > 1 and not dit.get("tous"):
            raise ValidationError("Ils sont plusieurs à vendre : il faut la réponse écrite de chacun.")
        if reponse == "acceptee" and acceptee_de(offre.maison):
            raise ValidationError("Une autre offre est déjà acceptée sur cette maison.")
        if reponse != "refusee" and mandat_de(offre.maison) is None:
            raise ValidationError("Le mandat n’est plus en cours : le vendeur ne peut que refuser cette offre ici.")
        pas_lue = next((o for o in autres_en_cours(offre, maintenant) if o.etat == "recue"), None)
        if pas_lue and reponse != "refusee":
            raise ValidationError(f"L’offre de {nom_de(pas_lue)} n’est pas encore transmise au vendeur : il doit l’avoir "
                                  "lue avant de s’engager sur celle-ci.")
        tenu = contre_en_cours(offre.maison, offre, maintenant)
        if tenu and reponse != "refusee":
            raise ValidationError(
                f"Le vendeur a proposé {_euros(tenu.contre_montant)} à {nom_de(tenu)} jusqu’au {_jour(tenu.contre_jusqu_au)} : "
                "ce prix le tient. Il ne peut ni accepter une autre offre ni proposer un autre prix avant la réponse "
                "de cet acheteur ou la fin de ce délai.")
        offre.reponse_le, offre.reponse_comment = maintenant, comment
        if reponse == "contre_proposition":
            montant, jusqu_au, mandat = dit.get("montant"), dit.get("jusqu_au"), mandat_de(offre.maison)
            jour = timezone.localdate(maintenant)
            if not montant or montant <= offre.montant:
                raise ValidationError("Le prix proposé par le vendeur doit dépasser celui de l’offre : sinon, il l’accepte.")
            if mandat and mandat.prix and montant > HAUT * mandat.prix:
                raise ValidationError("Ce prix paraît trop élevé : vérifiez le montant.")
            if jusqu_au is None or jusqu_au < jour or jusqu_au > jour + timedelta(days=VALIDITE_MAX):
                raise ValidationError("Notez jusqu’à quand le vendeur maintient son prix : une date à venir, à moins "
                                      f"de {VALIDITE_MAX} jours.")
            offre.etat, offre.contre_montant, offre.contre_jusqu_au = "contre_proposition", montant, jusqu_au
            offre.contre_conditions = (dit.get("conditions") or "").strip()[:1000]
        elif reponse == "refusee":
            offre.etat = "refusee"
        else:
            offre.save()
            _accord(offre, auteur, offre.montant, maintenant)
        Journal.objects.create(auteur=auteur, action="réponse du vendeur", objet=f"Offre {offre.pk}",
                               detail=f"{ETATS[offre.etat]} {comment}")
    elif quoi == "acheteur":
        parti("acheteur")
        offre.acheteur_informe_le = maintenant
        if offre.etat == "refusee" and offre.contre_montant:
            offre.save()
            _appel(offre, auteur, offre.acheteur, maintenant, f"suite de l’offre sur {offre.maison}", True)
        if offre.etat == "refusee":
            offre.close_le, offre.motif = maintenant, "Refusée par le vendeur"
        elif offre.etat == "acceptee":
            _appel(offre, auteur, offre.acheteur, maintenant)
    elif quoi == "suite":
        if geste not in ("suite", "redire") or offre.etat != "contre_proposition":
            if geste == "expiree":
                raise ValidationError("Le délai de la proposition est passé : le vendeur doit d’abord la maintenir par écrit.")
            raise ValidationError("Cette offre n’attend pas de réponse de l’acheteur.")
        suite = dit.get("reponse", "")
        if suite not in ("acceptee", "refusee"):
            raise ValidationError("Choisissez la réponse de l’acheteur. S’il propose un autre prix, notez une nouvelle offre.")
        offre.suite_le, offre.suite_comment = maintenant, _ecrit(dit.get("comment", ""))
        if a_plusieurs(offre) and not dit.get("tous"):
            raise ValidationError("L’offre porte deux noms : il faut la réponse écrite de chacun.")
        offre.vendeur_informe_le = None
        if suite == "acceptee":
            if acceptee_de(offre.maison):
                raise ValidationError("Une autre offre est déjà acceptée sur cette maison.")
            offre.acheteur_informe_le = None  # il reçoit la confirmation, avec les prochaines étapes
            offre.save()
            _accord(offre, auteur, offre.contre_montant, maintenant)
        else:
            offre.etat = "refusee"
    elif quoi == "vendeur":
        parti("vendeur")
        offre.vendeur_informe_le = maintenant
        if offre.etat == "acceptee":
            _appel(offre, auteur, vendeurs_[0] if vendeurs_ else None, maintenant)
        else:
            offre.save()
            _appel(offre, auteur, vendeurs_[0] if vendeurs_ else None, maintenant, f"suite de l’offre de {nom_de(offre)}", True)
            if offre.etat != "retiree":  # un retrait se confirme encore à l'acheteur
                offre.close_le = offre.close_le or maintenant
            offre.motif = offre.motif or "Contre-proposition refusée par l’acheteur"
    elif quoi == "autre":
        parti("autre")
        offre.save()
        _appel(offre, auteur, offre.acheteur, maintenant, "son offre n’est pas retenue", True)
        offre.autre_dit_le, offre.close_le, offre.etat = maintenant, maintenant, "refusee"
        offre.motif = "Une autre offre a été acceptée"
    elif quoi == "expiree":
        parti("expiree")
        if offre.etat == "contre_proposition":
            offre.vendeur_informe_le, offre.motif = maintenant, "Contre-proposition restée sans réponse"
            offre.etat = "refusee"
            if offre.acheteur_informe_le:
                offre.close_le = maintenant  # sinon l'acheteur, qui n'a rien lu, apprend d'abord que son offre n'est pas retenue
            _appel(offre, auteur, vendeurs_[0] if vendeurs_ else None, maintenant, f"suite de l’offre de {nom_de(offre)}", True)
        else:
            jamais = offre.etat == "recue"
            offre.etat, offre.motif = "caduque", "Sans réponse du vendeur dans le délai"
            if jamais and connue(offre):
                offre.vendeur_informe_le = None  # il croit encore tenir l'offre que celle-ci remplaçait
            else:
                offre.close_le = maintenant
    elif quoi == "prolonger":
        if offre.close_le or offre.etat not in EN_COURS:
            raise ValidationError("Cette offre ne court plus : notez-en une nouvelle.")
        jusqu_au, jour = dit.get("jusqu_au"), timezone.localdate(maintenant)
        _ecrit(dit.get("comment", ""))
        plusieurs = signataires(offre.maison) > 1 if offre.etat == "contre_proposition" else a_plusieurs(offre)
        if offre.etat == "contre_proposition" and mandat_de(offre.maison) is None:
            raise ValidationError("Le mandat n’est plus en cours : la proposition du vendeur ne se prolonge pas ici.")
        if plusieurs and not dit.get("tous"):
            raise ValidationError("Ils sont plusieurs : il faut l’écrit de chacun.")
        if offre.etat == "contre_proposition" and contre_en_cours(offre.maison, offre, maintenant):
            raise ValidationError("Le vendeur a proposé un prix à un autre acheteur : il ne peut pas en maintenir deux.")
        if offre.etat == "contre_proposition" and any(o.etat == "recue" for o in autres_en_cours(offre, maintenant)):
            raise ValidationError("Une offre reçue n’est pas encore transmise au vendeur : il doit l’avoir lue avant de "
                                  "maintenir son prix.")
        if jusqu_au is None or jusqu_au < jour or jusqu_au > jour + timedelta(days=VALIDITE_MAX):
            raise ValidationError(f"Notez la nouvelle date : à venir, à moins de {VALIDITE_MAX} jours.")
        if offre.etat == "contre_proposition":
            if offre.acheteur_informe_le and not offre.date_a_redire:
                offre.contre_date_dite = offre.contre_jusqu_au  # ce que l'acheteur a lu : son espace s'y tient
            offre.contre_jusqu_au = jusqu_au
            offre.date_a_redire = bool(offre.acheteur_informe_le)
        else:
            if offre.transmise_au_vendeur_le and not offre.date_a_redire:
                offre.date_dite = offre.valable_jusqu_au  # ce que le vendeur a lu : son espace s'y tient
            offre.valable_jusqu_au = jusqu_au
            offre.date_a_redire = bool(offre.transmise_au_vendeur_le)
            offre.a_confirmer = "date" if offre.accuse_le else ""
        offre.prolongee_le = maintenant
        Journal.objects.create(auteur=auteur, action="offre prolongée", objet=f"Offre {offre.pk}",
                               detail=f"jusqu’au {jusqu_au:%d/%m/%Y}, {dit.get('comment')}")
    elif quoi == "retirer":
        if offre.close_le or offre.etat not in EN_COURS:
            raise ValidationError("Cette offre ne court plus.")
        if depassee(offre):
            raise ValidationError("Une autre offre est acceptée : prévenez cet acheteur, son offre prend fin ainsi.")
        if a_plusieurs(offre) and not dit.get("tous"):
            raise ValidationError("L’offre porte deux noms : il faut l’écrit de chacun.")
        offre.suite_comment = _ecrit(dit.get("comment", ""))
        offre.etat, offre.motif, offre.vendeur_informe_le = "retiree", "Retirée par l’acheteur", None
        offre.suite_le, offre.a_confirmer = maintenant, "retrait"
        Journal.objects.create(auteur=auteur, action="offre retirée", objet=f"Offre {offre.pk}",
                               detail=f"{nom_de(offre)}, {offre.suite_comment}")
    else:
        raise ValidationError("Ce geste n’existe pas.")
    if offre.etat != etat_avant:
        offre.date_a_redire = False  # la nouvelle date n'a plus d'objet : la suite se dit autrement
        if offre.etat != "retiree":
            offre.a_confirmer = ""
    offre.save()
    _tache(offre, auteur, maintenant)
    if offre.etat == "acceptee" and not etape(offre, maintenant):
        from . import ventes  # l'accord est dit aux deux : la vente prend le relais, avec sa première tâche
        ventes.demarrer(offre, auteur, maintenant)
    return offre


# Les lignes des listes

def resume(maison):
    """Une ligne pour la fiche de la maison ; vide tant qu'aucun mandat n'est signé."""
    if mandat_de(maison) is None and not maison.offres.exists():
        return ""
    acceptee = acceptee_de(maison)
    if acceptee:
        geste = etape(acceptee)
        return f"Acceptée à {_euros(acceptee.prix_convenu)}" + (f" · {GESTES[geste][0].lower()}{GESTES[geste][1:]}" if geste else "")
    courantes = list(en_cours(maison))
    if not courantes:
        reste = next((o for o in maison.offres.filter(close_le__isnull=True) if etape(o)), None)
        if reste:  # plus d'offre qui court, mais quelqu'un attend encore un mot
            return statut(reste)[0]
        return "Aucune offre en cours" if maison.offres.exists() else "Aucune offre reçue"
    presse = [statut(o)[0] for o in courantes if a_faire(o)]
    if len(courantes) == 1:
        mot = presse[0] if presse else statut(courantes[0])[0]
        return f"1 en cours · {mot[0].lower()}{mot[1:]}"
    return f"{len(courantes)} en cours" + (f" · {len(presse)} à traiter" if presse else "")
