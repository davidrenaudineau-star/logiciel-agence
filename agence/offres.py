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
from .models import Journal, Mandat, Offre, Recherche, Tache, Vente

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
    return plusieurs if " et " in nom_de(offre) else seul


def nom_propose(personne):
    """« Marc Jourdan et Élise Jourdan » : l'offre d'un couple porte les deux noms, si la fiche les connaît."""
    return f"{personne} et {personne.conjoint}" if personne.conjoint else str(personne)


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

def refus_de_saisir(maison, acheteur, montant, jusqu_au, comment, financement, maintenant=None):
    jour = timezone.localdate(maintenant)
    mandat = mandat_de(maison)
    if mandat is None or not mandat.prix:
        return "Cette maison n’a pas de mandat signé en cours : aucune offre ne se note ici."
    if acheteur is None:
        return "Choisissez la personne qui fait l’offre."
    if pieces.vendeurs(maison) and acheteur in pieces.vendeurs(maison):
        return "Cette personne est le vendeur de la maison."
    if comment not in ECRITS:
        return "Indiquez sous quelle forme l’offre est arrivée. Une offre dite au téléphone n’en est pas une : demandez-la par écrit."
    if not montant:
        return "Notez le prix proposé, en euros."
    if not BAS * mandat.prix <= montant <= HAUT * mandat.prix:
        return (f"{_euros(montant)} pour une maison au mandat à {_euros(mandat.prix)} : vérifiez le montant, "
                "honoraires de l’agence inclus.")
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
           conditions="", maintenant=None):
    """L'offre écrite est notée. Rien n'est encore dit au vendeur : c'est le geste suivant."""
    maintenant = maintenant or timezone.now()
    refus = refus_de_saisir(maison, acheteur, montant, jusqu_au, comment, financement, maintenant)
    if refus:
        raise ValidationError(refus)
    meme = en_cours(maison).filter(acheteur=acheteur, montant=montant).first()
    if meme:  # deux appuis, ou un retour en arrière : la même offre ne se note pas deux fois
        return meme
    remplacee = None
    for ancienne in en_cours(maison).filter(acheteur=acheteur).select_for_update():
        remplacee = ancienne  # sa nouvelle offre remplace la précédente : une seule court par acheteur
        ancienne.close_le, ancienne.motif = maintenant, "Remplacée par une nouvelle offre"
        # Le vendeur qui a lu l'ancienne apprend la nouvelle par le message de transmission, qui le dit.
        ancienne.etat = "retiree"
        ancienne.save()
        _fermer_les_taches(ancienne, maintenant)
    offre = Offre.objects.create(
        maison=maison, acheteur=acheteur, responsable=maison.responsable or auteur, montant=montant,
        valable_jusqu_au=jusqu_au, recue_comment=comment, financement=financement, apport=apport or None,
        conditions=(conditions or "").strip()[:2000], au_nom_de=(au_nom_de or "").strip()[:160] or nom_propose(acheteur),
        recue_le=maintenant, rang=en_cours(maison).count() + 1)
    offre.remplace = remplacee
    Recherche.objects.filter(personne=acheteur).exclude(etat__in=("a_achete", "desinscrit", "compromis")).update(
        etat=Recherche.Etat.OFFRE)
    Journal.objects.create(auteur=auteur, action="offre reçue", objet=f"Offre {offre.pk}",
                           detail=f"{nom_de(offre)}, {_euros(montant)}, {comment}, valable jusqu’au {jusqu_au:%d/%m/%Y}")
    _tache(offre, auteur, maintenant)
    return offre


# Où en est une offre : un seul geste à la fois

def etape(offre, maintenant=None):
    """Le prochain geste : transmettre, accuse, reponse, acheteur, suite, vendeur, autre, expiree, ou rien."""
    if offre.close_le:
        return ""
    if depassee(offre):
        return "autre"  # avant tout : cet acheteur ne doit pas attendre une réponse qui ne viendra plus
    if offre.etat == "recue":
        return "transmettre"
    if offre.etat == "transmise":
        if not offre.accuse_le:
            return "accuse"
        return "expiree" if expiree(offre, maintenant) else "reponse"
    if offre.etat == "contre_proposition":
        if not offre.acheteur_informe_le:
            return "acheteur"
        return "expiree" if expiree(offre, maintenant) else "suite"
    if offre.etat == "acceptee":
        if not offre.acheteur_informe_le:
            return "acheteur"
        return "" if offre.vendeur_informe_le else "vendeur"
    if offre.etat == "refusee":
        if offre.suite_le:  # c'est l'acheteur qui a dit non à la contre-proposition : le vendeur doit le lire
            return "" if offre.vendeur_informe_le else "vendeur"
        return "" if offre.acheteur_informe_le else "acheteur"
    if offre.etat == "retiree":
        return "" if offre.vendeur_informe_le or not offre.transmise_au_vendeur_le else "vendeur"
    return ""


GESTES = {"transmettre": "À transmettre au vendeur", "accuse": "Accusé de réception à envoyer",
          "reponse": "Réponse du vendeur attendue", "acheteur": "Réponse à dire à l’acheteur",
          "suite": "Réponse de l’acheteur attendue", "vendeur": "Suite à dire au vendeur",
          "autre": "Acheteur à prévenir", "expiree": "Délai passé"}


def statut(offre, maintenant=None):
    """(mot, presse) pour la pastille : l'état, ou le geste qui attend."""
    geste = etape(offre, maintenant)
    if offre.etat == "acceptee":
        return ("Acceptée" if not geste else f"Acceptée · {GESTES[geste][0].lower()}{GESTES[geste][1:]}"), False
    if not geste:
        return ETATS.get(offre.etat, offre.etat), False
    return GESTES[geste], geste in ("transmettre", "accuse", "acheteur", "vendeur", "autre", "expiree")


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
            lignes.append({"cle": "vendeur", "nom": "Dit au vendeur", "fait": bool(offre.vendeur_informe_le),
                           "detail": le(offre.vendeur_informe_le)})
        return lignes
    if offre.etat == "caduque" or geste == "expiree" and offre.etat == "transmise":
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
        lignes.append({"cle": "reponse", "nom": "Réponse écrite du vendeur", "fait": False,
                       "detail": f"attendue au plus tard le {_jour(offre.valable_jusqu_au)}" if offre.valable_jusqu_au else ""})
        return lignes
    if offre.contre_montant:
        dite = bool(offre.acheteur_informe_le or offre.suite_le)
        lignes.append({"cle": "acheteur", "nom": "Contre-proposition dite à l’acheteur", "fait": dite,
                       "detail": "" if dite else f"valable jusqu’au {_jour(offre.contre_jusqu_au)}"})
        if offre.suite_le:
            lignes.append({"cle": "suite", "nom": "L’acheteur accepte" if offre.etat == "acceptee" else "L’acheteur refuse",
                           "fait": True, "detail": le(offre.suite_le, offre.suite_comment)})
        elif geste == "autre" or offre.motif.startswith("Une autre offre"):
            lignes.append({"cle": "autre", "nom": "Une autre offre a été acceptée", "fait": bool(offre.autre_dit_le),
                           "detail": le(offre.autre_dit_le) or "à dire à cet acheteur, sans montant ni nom"})
            return lignes
        elif offre.motif.startswith("Contre-proposition restée") or geste == "expiree":
            lignes.append({"cle": "expiree", "nom": "Délai passé sans réponse de l’acheteur", "fait": bool(offre.close_le),
                           "detail": le(offre.close_le) or f"elle valait jusqu’au {_jour(offre.contre_jusqu_au)}"})
            return lignes
        else:
            lignes.append({"cle": "suite", "nom": "Réponse écrite de l’acheteur", "fait": False,
                           "detail": f"attendue au plus tard le {_jour(offre.contre_jusqu_au)}"})
            return lignes
        if offre.etat == "acceptee":
            lignes.append({"cle": "acheteur", "nom": "Accord confirmé à l’acheteur", "fait": bool(offre.acheteur_informe_le),
                           "detail": le(offre.acheteur_informe_le) or "avec les prochaines étapes"})
        lignes.append({"cle": "vendeur", "nom": "Dit au vendeur", "fait": bool(offre.vendeur_informe_le),
                       "detail": le(offre.vendeur_informe_le)})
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
    vu = visites.financement_de(offre.acheteur)
    vu = bool(vu and vu.verifie_le)
    preuve = ("j’ai vu l’accord de principe de la banque" if vu else
              "je n’ai pas encore vu de justificatif de la banque, je le demande")
    return {"comptant": "sans prêt" + ("" if not vu else " ; j’ai vu un justificatif des fonds"),
            "pret": f"avec un prêt ; {preuve}",
            "pret_relais": f"avec un prêt relais, en attendant la vente de leur bien actuel ; {preuve}",
            "vente_prealable": "leur achat dépend de la vente de leur bien actuel"}.get(offre.financement, "à préciser")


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


def message(offre, geste=None, agent=None, maintenant=None):
    """(à qui, titre, objet du courriel, texte) du message que demande le geste en cours, ou None."""
    maintenant = maintenant or timezone.now()
    geste = geste if geste is not None else etape(offre, maintenant)
    maison, mandat, acheteur = offre.maison, mandat_de(offre.maison), offre.acheteur
    bonjour_acheteur, signature = visites._salut(acheteur), pieces._signature(agent)
    la_maison = _maison_pour_l_acheteur(maison)
    if geste == "transmettre":
        if not pieces.vendeurs(maison):
            return None
        visite = a_visite(offre)
        autres = [o for o in en_cours(maison) if o.pk != offre.pk and o.transmise_au_vendeur_le]
        remplace = (Offre.objects.filter(maison=maison, acheteur=acheteur, motif="Remplacée par une nouvelle offre",
                                         transmise_au_vendeur_le__isnull=False, pk__lt=offre.pk).order_by("-pk").first())
        debut = "J’ai reçu une offre d’achat écrite pour votre maison"
        if timezone.localdate(offre.recue_le) == timezone.localdate(maintenant):
            debut = "J’ai reçu aujourd’hui une offre d’achat écrite pour votre maison"
        if remplace:
            debut += f". Elle remplace celle de {_euros(remplace.montant)} que je vous avais transmise"
        elif autres:
            debut += (". C’est une nouvelle offre : celle de " + pieces._liste(
                [f"{nom_de(o)} ({_euros(o.montant)}, valable jusqu’au {_jour(o.valable_jusqu_au)})" for o in autres])
                + (" reste en cours" if len(autres) == 1 else " restent en cours"))
        a, n_a = ("ont", "n’ont") if " et " in nom_de(offre) else ("a", "n’a")
        lignes = [f"De : {nom_de(offre)}" + (f", qui {a} visité la maison le {_jour(timezone.localdate(visite.creneau))}"
                                              if visite else f", qui {n_a} pas encore visité la maison"),
                  f"Prix proposé : {_prix_pour_le_vendeur(offre.montant, mandat)}. {_ecart(offre.montant, mandat)}",
                  f"Financement : {_financement(offre)}."]
        if offre.conditions:
            lignes.append(f"Ce que l’offre demande en plus : {offre.conditions}")
        lignes.append(f"Valable jusqu’au {_jour(offre.valable_jusqu_au)} inclus.")
        vous = "chacun de vous" if _vous(maison) else "vous"
        fin = ("Vous êtes libre d’accepter, de refuser ou de proposer un autre prix : c’est vous qui décidez. "
               "Je vous appelle aujourd’hui pour en parler. Votre réponse compte quand elle est écrite : "
               f"un SMS ou un courriel de {vous} suffit. Sans réponse écrite le {_jour(offre.valable_jusqu_au)} au soir, "
               "l’offre prend fin.")
        return ("vendeur", "Au vendeur : l’offre reçue", "Une offre d’achat pour votre maison",
                "\n\n".join([pieces._salut(maison), debut + ".", "\n".join(lignes), fin, signature]))
    if geste == "accuse":
        autres = [o for o in en_cours(maison) if o.pk != offre.pk]
        corps = (f"J’ai bien reçu, {offre.recue_comment}, votre offre d’achat de {_euros(offre.montant)} pour {la_maison}. "
                 "Ce prix comprend les honoraires de l’agence, qui sont à la charge du vendeur : vous n’avez rien à y "
                 "ajouter, hors frais de notaire.")
        suite = (f"Je l’ai transmise au vendeur. Elle est valable jusqu’au {_jour(offre.valable_jusqu_au)} inclus : je vous "
                 "donne sa réponse dès que je l’ai, qu’il accepte, qu’il refuse ou qu’il propose un autre prix. "
                 "Sans réponse écrite de sa part ce jour-là au soir, votre offre prend fin et je vous le confirme par écrit.")
        if autres:
            suite += (" Une autre offre est en cours sur cette maison. Je ne dis à aucun acheteur le montant de l’offre "
                      "d’un autre : la vôtre reste entre le vendeur et vous.")
        regles = ("Aucune somme n’est à verser à ce stade. Si le vendeur accepte, la vente se poursuit par un compromis "
                  "signé chez le notaire ; vous aurez ensuite dix jours pour vous rétracter, sans avoir à dire pourquoi.")
        return ("acheteur", "À l’acheteur : offre bien reçue", "Votre offre d’achat",
                "\n\n".join([bonjour_acheteur, corps, suite, regles, signature]))
    if geste == "acheteur":
        jour = _appel_promis(maintenant)
        if offre.etat == "acceptee":
            if offre.suite_le:
                debut = (f"J’ai transmis votre accord au vendeur : la vente se fait à {_euros(offre.prix_convenu)}, "
                         "honoraires de l’agence inclus.")
            else:
                debut = (f"Bonne nouvelle : le vendeur a accepté par écrit votre offre de {_euros(offre.prix_convenu)} "
                         f"pour {la_maison}.")
            suite = ("La suite se passe chez le notaire : il prépare le compromis, que vous signez avec le vendeur. "
                     "Après la signature, vous aurez dix jours pour vous rétracter. Aucune somme n’est à verser avant "
                     "le compromis.")
            a_faire = (f"Je vous appelle {jour} pour deux choses : le nom de votre notaire, si vous en avez un (sinon celui "
                       "du vendeur peut s’occuper des deux), et la date qui vous convient pour signer. La loi me demande "
                       "aussi de vérifier votre identité avant le compromis : gardez une pièce d’identité à portée de main.")
            return ("acheteur", "À l’acheteur : offre acceptée", "Votre offre est acceptée",
                    "\n\n".join([bonjour_acheteur, debut, suite, a_faire, signature]))
        if offre.etat == "contre_proposition":
            corps = (f"Le vendeur a étudié votre offre de {_euros(offre.montant)} pour {la_maison}. Il ne la retient pas à ce "
                     f"prix, et vous propose {_euros(offre.contre_montant)}, honoraires de l’agence inclus, aux mêmes "
                     "conditions pour le reste.")
            suite = (f"Sa proposition est valable jusqu’au {_jour(offre.contre_jusqu_au)} inclus. Vous êtes libre de dire "
                     "oui, non, ou de proposer un autre prix : répondez-moi par écrit, un SMS ou un courriel suffit. "
                     "Sans réponse écrite ce jour-là au soir, sa proposition prend fin.")
            return ("acheteur", "À l’acheteur : le vendeur propose un autre prix", "La réponse du vendeur à votre offre",
                    "\n\n".join([bonjour_acheteur, corps, suite, signature]))
        corps = (f"Le vendeur a étudié votre offre de {_euros(offre.montant)} pour {la_maison}. Il ne la retient pas, "
                 "et ne propose pas d’autre prix pour l’instant.")
        suite = ("Si vous souhaitez présenter une nouvelle offre, écrivez-la-moi : je la lui transmets de la même "
                 "façon. Sinon, je reste à votre disposition pour la suite de votre recherche.")
        return ("acheteur", "À l’acheteur : offre non retenue", "La réponse du vendeur à votre offre",
                "\n\n".join([bonjour_acheteur, corps, suite, signature]))
    if geste == "vendeur":
        if not pieces.vendeurs(maison):
            return None
        bonjour, jour = pieces._salut(maison), _appel_promis(maintenant)
        if offre.etat == "acceptee":
            if offre.suite_le:
                debut = (f"{nom_de(offre)} {_ils(offre, 'accepte', 'acceptent')} par écrit votre proposition : la vente se fait à "
                         f"{_prix_pour_le_vendeur(offre.prix_convenu, mandat)}.")
            else:
                debut = (f"J’ai transmis votre accord à {nom_de(offre)} : la vente se fait à "
                         f"{_prix_pour_le_vendeur(offre.prix_convenu, mandat)}.")
            suite = ("La suite se passe chez le notaire, qui prépare le compromis. Après la signature, l’acheteur a dix "
                     "jours pour se rétracter : la vente n’est donc sûre qu’une fois ce délai passé"
                     + (", et le prêt obtenu" if offre.financement in ("pret", "pret_relais") else "") + ". "
                     "D’ici là, je garde le contact avec les autres personnes intéressées, sans organiser de nouvelle "
                     "visite sauf si vous me le demandez.")
            a_faire = (f"Je vous appelle {jour} pour le nom de votre notaire et la date qui vous convient pour signer.")
            return ("vendeur", "Au vendeur : la suite de la vente", "Offre acceptée : la suite",
                    "\n\n".join([bonjour, debut, suite, a_faire, signature]))
        if offre.etat == "retiree":
            corps = (f"{nom_de(offre)} {_ils(offre, 'retire par écrit son', 'retirent par écrit leur')} offre de {_euros(offre.montant)}. Vous n’avez donc plus à y "
                     "répondre. Votre maison reste en vente, et les visites continuent.")
            return ("vendeur", "Au vendeur : offre retirée", "L’offre est retirée",
                    "\n\n".join([bonjour, corps, signature]))
        if offre.etat == "contre_proposition":  # délai passé sans réponse de l'acheteur
            corps = (f"{nom_de(offre)} {_ils(offre, 'n’a', 'n’ont')} pas répondu par écrit à votre proposition de {_euros(offre.contre_montant)}, qui "
                     f"valait jusqu’au {_jour(offre.contre_jusqu_au)}. Elle a donc pris fin : vous n’êtes plus tenu par ce "
                     "prix. Votre maison reste en vente, et les visites continuent.")
            return ("vendeur", "Au vendeur : proposition restée sans réponse", "Votre proposition a pris fin",
                    "\n\n".join([bonjour, corps, signature]))
        corps = (f"{nom_de(offre)} {_ils(offre, 'ne donne', 'ne donnent')} pas suite à votre proposition de {_euros(offre.contre_montant)}. "
                 "Votre maison reste en vente, et les visites continuent. Je vous en reparle lors de notre prochain point.")
        return ("vendeur", "Au vendeur : proposition refusée", "La réponse à votre proposition",
                "\n\n".join([bonjour, corps, signature]))
    if geste == "expiree":
        if offre.etat == "contre_proposition":
            return message(offre, "vendeur", agent, maintenant)
        corps = (f"Le vendeur ne m’a pas donné de réponse écrite à votre offre de {_euros(offre.montant)} pour {la_maison} "
                 f"avant le {_jour(offre.valable_jusqu_au)} au soir. Elle a donc pris fin : elle ne vous engage plus.")
        suite = ("Si la maison vous intéresse toujours, vous pouvez m’écrire une nouvelle offre, ou me dire de "
                 "prolonger celle-ci : je la lui transmets aussitôt.")
        return ("acheteur", "À l’acheteur : offre restée sans réponse", "Votre offre a pris fin",
                "\n\n".join([bonjour_acheteur, corps, suite, signature]))
    if geste == "autre":
        quoi = (f"sa proposition de {_euros(offre.contre_montant)}" if offre.etat == "contre_proposition"
                else f"votre offre de {_euros(offre.montant)}")
        corps = (f"Le vendeur de {la_maison} a accepté une autre offre. " + (
            "Sa proposition ne tient donc plus, et votre offre prend fin : elle ne vous engage plus."
            if offre.etat == "contre_proposition" else
            f"Il ne peut donc pas retenir {quoi}, qui prend fin : elle ne vous engage plus."))
        suite = ("Une vente n’est sûre qu’après le compromis et le délai de rétractation. Si celle-ci n’allait pas au "
                 "bout, je vous rappelle. En attendant, je continue de chercher pour vous.")
        return ("acheteur", "À l’acheteur : une autre offre est acceptée", "Votre offre",
                "\n\n".join([bonjour_acheteur, corps, suite, signature]))
    return None


def empreinte(texte):
    return hashlib.sha256((texte or "").encode()).hexdigest()[:16]


# Les tâches : chaque geste qui attend en porte une, qui mène à l'écran de l'offre

def _fermer_les_taches(offre, maintenant):
    Tache.objects.filter(offre=offre, faite_le__isnull=True).update(faite_le=maintenant)


def _le_matin(jour, maintenant):
    matin = timezone.make_aware(timezone.datetime.combine(jour, timezone.datetime.min.time())) + timedelta(hours=10)
    return max(matin, maintenant)


def _tache(offre, auteur, maintenant):
    """Ferme la tâche du geste fait, et pose celle du geste suivant."""
    _fermer_les_taches(offre, maintenant)
    geste, qui = etape(offre, maintenant), nom_de(offre)
    vite = maintenant + timedelta(hours=2)  # à faire dans la foulée : en retard seulement si cela traîne
    titres = {"transmettre": (f"Transmettre au vendeur l’offre de {qui}", vite),
              "accuse": (f"Accuser réception de l’offre de {qui}", vite),
              "reponse": (f"Offre de {qui} : réponse écrite du vendeur attendue",
                          _le_matin(offre.valable_jusqu_au, maintenant) if offre.valable_jusqu_au else maintenant),
              "acheteur": (f"Dire à {qui} la réponse du vendeur", vite),
              "suite": (f"Contre-proposition : réponse écrite de {qui} attendue",
                        _le_matin(offre.contre_jusqu_au, maintenant) if offre.contre_jusqu_au else maintenant),
              "vendeur": (f"Dire au vendeur la suite de l’offre de {qui}", vite),
              "autre": (f"Prévenir {qui} : une autre offre est acceptée", vite),
              "expiree": (f"Offre de {qui} : délai passé, le dire", vite)}
    if geste in titres:
        titre, quand = titres[geste]
        Tache.objects.create(titre=titre[:200], pour_le=quand, maison=offre.maison, offre=offre,
                             responsable=offre.responsable or auteur)


def _appel(offre, auteur, personne, maintenant):
    """L'appel promis dans le message : une tâche le porte, le prochain jour où l'agence appelle."""
    if personne is None:
        return
    jour = _prochain_jour(maintenant)
    quand = timezone.make_aware(timezone.datetime.combine(jour, timezone.datetime.min.time())) + timedelta(hours=18)
    Tache.objects.create(titre=f"Appeler {personne} : notaire et date du compromis"[:200], genre="appel", pour_le=quand,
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
    geste = etape(offre, maintenant)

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

    if quoi in ("transmettre", "accuse", "acheteur", "vendeur", "autre", "expiree") and quoi != geste:
        if quoi == "accuse" and geste == "transmettre":
            raise ValidationError("Transmettez d’abord l’offre au vendeur : l’accusé de réception dit qu’elle est chez lui.")
        return offre  # second appui, ou écran resté ouvert : le geste est déjà fait
    if quoi == "transmettre":
        parti("transmettre")
        offre.etat, offre.transmise_au_vendeur_le = "transmise", maintenant
    elif quoi == "accuse":
        parti("accuse")
        offre.accuse_le = maintenant
    elif quoi == "reponse":
        if geste not in ("reponse", "expiree") or offre.etat != "transmise":
            raise ValidationError("Cette offre n’attend pas de réponse du vendeur.")
        if expiree(offre, maintenant):
            raise ValidationError("Le délai de l’offre est passé : l’acheteur doit d’abord la prolonger par écrit.")
        reponse = dit.get("reponse", "")
        if reponse not in ("acceptee", "refusee", "contre_proposition"):
            raise ValidationError("Choisissez la réponse du vendeur.")
        comment = _ecrit(dit.get("comment", ""))
        if _vous(offre.maison) and not dit.get("tous"):
            raise ValidationError("Ils sont plusieurs à vendre : il faut la réponse écrite de chacun.")
        if reponse == "acceptee" and acceptee_de(offre.maison):
            raise ValidationError("Une autre offre est déjà acceptée sur cette maison.")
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
        if offre.etat == "refusee":
            offre.close_le, offre.motif = maintenant, "Refusée par le vendeur"
        elif offre.etat == "acceptee":
            _appel(offre, auteur, offre.acheteur, maintenant)
    elif quoi == "suite":
        if geste != "suite":
            if geste == "expiree":
                raise ValidationError("Le délai de la proposition est passé : le vendeur doit d’abord la maintenir par écrit.")
            raise ValidationError("Cette offre n’attend pas de réponse de l’acheteur.")
        suite = dit.get("reponse", "")
        if suite not in ("acceptee", "refusee"):
            raise ValidationError("Choisissez la réponse de l’acheteur. S’il propose un autre prix, notez une nouvelle offre.")
        offre.suite_le, offre.suite_comment = maintenant, _ecrit(dit.get("comment", ""))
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
            vendeurs = pieces.vendeurs(offre.maison)
            _appel(offre, auteur, vendeurs[0] if vendeurs else None, maintenant)
        else:
            offre.close_le = offre.close_le or maintenant
            offre.motif = offre.motif or "Contre-proposition refusée par l’acheteur"
    elif quoi == "autre":
        parti("autre")
        offre.autre_dit_le, offre.close_le, offre.etat = maintenant, maintenant, "refusee"
        offre.motif = "Une autre offre a été acceptée"
    elif quoi == "expiree":
        parti("expiree")
        if offre.etat == "contre_proposition":
            offre.vendeur_informe_le, offre.motif = maintenant, "Contre-proposition restée sans réponse"
            offre.etat = "refusee"
        else:
            offre.etat, offre.motif = "caduque", "Sans réponse du vendeur dans le délai"
        offre.close_le = maintenant
    elif quoi == "prolonger":
        if offre.close_le or offre.etat not in EN_COURS:
            raise ValidationError("Cette offre ne court plus : notez-en une nouvelle.")
        jusqu_au, jour = dit.get("jusqu_au"), timezone.localdate(maintenant)
        _ecrit(dit.get("comment", ""))
        if jusqu_au is None or jusqu_au < jour or jusqu_au > jour + timedelta(days=VALIDITE_MAX):
            raise ValidationError(f"Notez la nouvelle date : à venir, à moins de {VALIDITE_MAX} jours.")
        if offre.etat == "contre_proposition":
            offre.contre_jusqu_au = jusqu_au
        else:
            offre.valable_jusqu_au = jusqu_au
        offre.prolongee_le = maintenant
        Journal.objects.create(auteur=auteur, action="offre prolongée", objet=f"Offre {offre.pk}",
                               detail=f"jusqu’au {jusqu_au:%d/%m/%Y}, {dit.get('comment')}")
    elif quoi == "retirer":
        if offre.close_le or offre.etat not in EN_COURS:
            raise ValidationError("Cette offre ne court plus.")
        offre.suite_comment = _ecrit(dit.get("comment", ""))
        offre.etat, offre.motif, offre.vendeur_informe_le = "retiree", "Retirée par l’acheteur", None
        if not offre.transmise_au_vendeur_le or not pieces.vendeurs(offre.maison):
            offre.close_le = maintenant
        offre.suite_le = maintenant
        Journal.objects.create(auteur=auteur, action="offre retirée", objet=f"Offre {offre.pk}",
                               detail=f"{nom_de(offre)}, {offre.suite_comment}")
    else:
        raise ValidationError("Ce geste n’existe pas.")
    offre.save()
    _tache(offre, auteur, maintenant)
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
        return "Aucune offre en cours" if maison.offres.exists() else "Aucune offre reçue"
    presse = next((statut(o)[0] for o in courantes if statut(o)[1]), "")
    nombre = "1 offre en cours" if len(courantes) == 1 else f"{len(courantes)} offres en cours"
    return f"{nombre} · {presse[0].lower()}{presse[1:]}" if presse else f"{nombre} · {statut(courantes[0])[0].lower()}"
