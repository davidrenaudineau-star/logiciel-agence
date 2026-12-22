"""Préparer et signer le mandat : ce qui manque, point par point, le numéro au registre, puis la signature.

Le texte du mandat lui-même n'est pas produit ici : il doit d'abord être relu par un avocat. Cet écran tient
la liste de ce que la loi et la prudence demandent avant de signer, et garde la trace de qui a signé et quand.

L'ordre est imposé : d'abord tout ce qui précède la signature, ensuite le numéro au registre (il se reporte sur
l'exemplaire laissé au vendeur), enfin les signatures. Une fois le numéro pris, le prix et les propriétaires
ne changent plus.
"""

from datetime import datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import estimer, registre
from .etats import changer_etat
from .models import Controle, Estimation, Journal, Mandat, Personne, Proprietaire, SignatureMandat, Tache
from .verrous import Verrou

RISQUES = {"faible": "Faible", "moyen": "Moyen", "eleve": "Élevé"}
# Le permis de conduire n'est pas retenu : seuls ces trois titres prouvent l'identité pour le contrôle.
PIECES = {"cni": "Carte d’identité", "passeport": "Passeport", "sejour": "Titre de séjour"}
# Ce qui doit faire monter le niveau de risque. La liste guide l'agent ; la décision reste la sienne.
QUESTIONS = {
    "expose": "Exerce ou a exercé une haute fonction publique ou politique, ou en est un proche",
    "etranger": "Vit, ou encaissera le prix, dans un pays hors de l’Union européenne",
    "inhabituel": "Quelque chose d’inhabituel : grande urgence, prix sans rapport, un tiers qui décide à sa place",
}
QUESTION_SOCIETE = ("societe", "Je n’ai pas pu savoir qui détient plus du quart de la société")
REMIS = {
    "fiche": ("fiche_information_remise_le", "Fiche d’information"),
    "bareme": ("bareme_remis_le", "Barème d’honoraires"),
    "formulaire": ("formulaire_retractation_remis_le", "Formulaire de rétractation"),
}
# Ce qu'il faut avoir vu pour que la personne ait le droit de vendre, selon son titre.
PREUVES = {
    "succession": ("Attestation du notaire vue", "Elle nomme tous les héritiers"),
    "societe": ("Titre, Kbis récent et statuts vus", "Ou la décision des associés qui autorise la vente"),
    "protege": ("Jugement et autorisation du juge pour vendre vus", "Le tuteur signe pour lui"),
    "curatelle": ("Jugement de curatelle vu", "Si c’est son logement : l’autorisation du juge aussi"),
    "conjoint": ("Livret de famille vu", "Il ne possède pas la maison, mais doit donner son accord"),
}
PREUVE_COURANTE = ("Titre de propriété vu", "Ou l’attestation du notaire")
RAPPELS = {"7": ("Dans une semaine", 7), "30": ("Dans un mois", 30), "90": ("Dans trois mois", 90)}


def mandat_de(maison, auteur=None):
    mandat = maison.mandats.order_by("-pk").first()
    if mandat is None:
        mandat = Mandat.objects.create(maison=maison, responsable=maison.responsable or auteur)
    return mandat


def controle_de(proprietaire):
    return Controle.objects.filter(personne=proprietaire.personne, maison=proprietaire.maison).order_by("-pk").first()


def estimation_remise(maison):
    return Estimation.objects.filter(maison=maison, remise_le__isnull=False).order_by("-remise_le", "-pk").first()


def phase(mandat):
    """Où en est le mandat : avant l'estimation, en préparation, à signer, signé, ou arrêté."""
    E = Mandat.Etat
    if mandat.etat == E.SIGNE:
        return "signe"
    if mandat.etat in (E.RETRACTE, E.TERMINE, E.VENDU, E.HORS_SEGMENT):
        return "arrete"
    if mandat.numero:
        return "a_signer" if mandat.etat == E.ESTIMEE else "arrete"
    if mandat.etat == E.ESTIMEE or (mandat.etat == E.A_SUIVRE and estimation_remise(mandat.maison)):
        return "preparation"
    return "avant"


def points(mandat):
    """La liste de ce qu'il faut avant de signer, puis pour signer : chaque ligne dit si c'est fait, et pour qui."""
    signatures = {s.proprietaire_id: s for s in mandat.signatures.all()}
    proprietaires, avant, signer = [], [], []
    for p in mandat.maison.proprietaires.select_related("personne").order_by("pk"):
        controle = controle_de(p)
        preuve = PREUVES.get(p.titre, PREUVE_COURANTE)
        signature = signatures.get(p.pk)
        ligne = {
            "proprietaire": p, "personne": p.personne, "represente": not p.doit_signer,
            "preuve": preuve[0], "preuve_aide": preuve[1], "droit": bool(p.justificatif_vu_le),
            "controle": bool(controle and controle.valide), "refuse": bool(controle and controle.refuse),
            "conjoint": p.titre == "conjoint", "pouvoir_attendu": not p.doit_signer and p.titre != "protege",
            "pouvoir": bool(p.pouvoir_vu_le), "signe": bool(signature), "signature": signature,
            "epoux": p.titre == "epoux", "curateur": p.represente_par if p.titre == "curatelle" else "",
            "signataire": p.represente_par if not p.doit_signer else (
                f"{p.personne} et {p.represente_par}" if p.titre == "curatelle" else str(p.personne))}
        proprietaires.append(ligne)
        if not ligne["droit"]:
            avant.append(f"{preuve[0].removesuffix(' vus').removesuffix(' vue').removesuffix(' vu')} de {p.personne} à voir")
        if ligne["refuse"]:
            avant.append(f"Contrôle d’identité refusé pour {p.personne} : parlez-en au titulaire de la carte")
        elif not ligne["controle"]:
            avant.append(f"Contrôle d’identité de {p.personne}" + (
                f" et de {p.represente_par}" if ligne["represente"] else ""))
        if ligne["pouvoir_attendu"] and not ligne["pouvoir"]:
            avant.append(f"Pouvoir écrit de {p.personne} à voir")
        if not ligne["signe"]:
            signer.append(f"Signature de {ligne['signataire']}" + (f" pour {p.personne}" if ligne["represente"] else ""))
    remis = [{"cle": cle, "nom": nom, "quand": getattr(mandat, champ)} for cle, (champ, nom) in REMIS.items()]
    debut = []
    if not mandat.prix:
        debut.append("Prix du mandat à fixer")
    if not [p for p in proprietaires if not p["conjoint"]]:
        debut.append("Propriétaire à ajouter")
    debut += [f"{r['nom']} à remettre" for r in remis if not r["quand"]]
    avant = debut + avant
    if not mandat.agence_signe_le:
        signer.append("Signature pour l’agence")
    if not mandat.exemplaire_remis_le:
        signer.append("Exemplaire signé à laisser au vendeur")
    return {"proprietaires": proprietaires, "remis": remis, "avant": avant, "signer": signer,
            "restes": avant if not mandat.numero else signer}


def resume(maison):
    """En une ligne pour la fiche de la maison."""
    mandat = maison.mandats.order_by("-pk").first()
    if mandat is None:
        return ""
    ou = phase(mandat)
    if ou == "avant":
        return ""
    if ou == "signe":
        jour = timezone.localdate(mandat.signe_le)
        return f"N° {mandat.numero} · signé le {jour.day}\u00a0{estimer.MOIS_COURTS[jour.month - 1]}"
    if ou == "arrete":
        return f"N° {mandat.numero} · non signé" if mandat.etat == Mandat.Etat.A_SUIVRE else mandat.get_etat_display()
    nombre = len(points(mandat)["restes"])
    if ou == "a_signer":
        return f"N° {mandat.numero} · à signer"
    return "Prêt : prendre le numéro au registre" if not nombre else (
        f"{nombre} point{'s' if nombre > 1 else ''} avant de signer")


def _en_preparation(mandat):
    ou = phase(mandat)
    if ou == "signe":
        raise ValidationError("Ce mandat est signé : il ne se modifie plus que par un avenant.")
    if ou == "a_signer":
        raise ValidationError(f"Le mandat a pris le n° {mandat.numero} au registre : ce point ne se modifie plus.")
    if ou == "arrete":
        raise ValidationError("Ce mandat est arrêté. Préparez-en un nouveau.")
    if ou == "avant":
        raise ValidationError("Remettez d’abord l’estimation au vendeur.")


def _a_signer(mandat):
    ou = phase(mandat)
    if ou == "preparation":
        raise ValidationError("Prenez d’abord le numéro au registre : il doit figurer sur l’exemplaire du vendeur "
                              "avant la signature. Si le mandat a été signé sans numéro, faites-le signer à nouveau.")
    if ou != "a_signer":
        _en_preparation(mandat)


def fixer_le_prix(mandat, prix):
    _en_preparation(mandat)
    if not prix:
        raise ValidationError("Indiquez le prix du mandat, honoraires inclus.")
    mandat.prix = prix
    mandat.save(update_fields=["prix"])


def personnes_connues(maison, utilisateur):
    """Ceux qui ont demandé l'estimation de cette maison et ne sont pas encore dans la liste.

    Jamais un acheteur venu la visiter, ni la fiche d'un collègue.
    """
    from .parcours import a_lui
    deja = set(maison.proprietaires.values_list("personne_id", flat=True))
    connues = Personne.objects.filter(demandes__maison=maison, demandes__objet="estimation")
    return list(a_lui(connues, utilisateur).exclude(pk__in=deja).distinct())


def retirer_proprietaire(mandat, proprietaire, auteur):
    """Une personne ajoutée par erreur sort de la liste. Dès qu'un contrôle existe, seul le titulaire la retire :
    retirer puis recréer quelqu'un ne doit pas servir à effacer un refus."""
    from django.db.models import ProtectedError
    _en_preparation(mandat)
    if controle_de(proprietaire) and auteur.role != auteur.Role.TITULAIRE:
        raise ValidationError("Un contrôle d’identité existe pour cette personne : seul le titulaire de la carte "
                              "peut la retirer de la liste.")
    nom = str(proprietaire.personne)
    try:
        with transaction.atomic():
            proprietaire.delete()
    except ProtectedError:
        raise ValidationError(f"{nom} a déjà signé un mandat pour cette maison : cette ligne ne se retire pas.")
    Journal.objects.create(auteur=auteur, par_ia=False, action="personne retirée du mandat",
                           objet=f"Mandat {mandat.pk}", detail=f"Personne {proprietaire.personne_id}")


@transaction.atomic
def ajouter_proprietaire(mandat, auteur, nom="", prenom="", telephone="", titre="", signe=True, represente_par="",
                         personne=None):
    _en_preparation(mandat)
    if personne is None and not nom.strip():
        raise ValidationError("Indiquez au moins le nom.")
    if titre not in Proprietaire.Titre.values:
        raise ValidationError("Indiquez à quel titre cette personne signe.")
    nom, prenom, telephone = (t.replace("\x00", "").strip() for t in (nom, prenom, telephone))
    represente_par = represente_par.replace("\x00", "")
    if titre in ("societe", "protege"):
        signe = False  # une société ou un majeur sous tutelle ne signe pas lui-même
    if titre == "curatelle":
        signe = True
        if not represente_par.strip():
            raise ValidationError("Indiquez le nom de son curateur : il signe avec lui.")
    if not signe and not represente_par.strip():
        raise ValidationError("Indiquez qui signe pour la société : son dirigeant, en général." if titre == "societe"
                              else "Indiquez qui signe pour lui : il faudra voir son pouvoir écrit.")
    if personne is None:
        personne = Personne.objects.create(nom=nom[:120], prenom=prenom[:80], telephone=telephone[:30],
                                           responsable=mandat.responsable or auteur)
    elif mandat.maison.proprietaires.filter(personne=personne).exists():
        raise ValidationError(f"{personne} est déjà dans la liste.")
    garde = not signe or titre == "curatelle"
    return Proprietaire.objects.create(maison=mandat.maison, personne=personne, titre=titre, doit_signer=signe,
                                       represente_par=represente_par.strip()[:120] if garde else "")


def noter_le_droit(mandat, proprietaire, vu):
    """Le titre de propriété (ou ce qui en tient lieu) a été vu : la date suffit, la pièce n'est pas gardée ici.

    Des époux figurent sur le même titre : le voir pour l'un, c'est le voir pour l'autre.
    """
    _en_preparation(mandat)
    jour = timezone.localdate() if vu else None
    if proprietaire.titre == "epoux":
        mandat.maison.proprietaires.filter(titre="epoux").update(justificatif_vu_le=jour)
    else:
        proprietaire.justificatif_vu_le = jour
        proprietaire.save(update_fields=["justificatif_vu_le"])


def noter_le_pouvoir(mandat, proprietaire, vu):
    _en_preparation(mandat)
    proprietaire.pouvoir_vu_le = timezone.localdate() if vu else None
    proprietaire.save(update_fields=["pouvoir_vu_le"])


def noter_un_document(mandat, lequel, remis, maintenant=None):
    """Fiche d'information, barème, formulaire de rétractation : remis avant la signature, on garde l'heure."""
    _en_preparation(mandat)
    if lequel not in REMIS:
        raise ValidationError("Document inconnu.")
    champ = REMIS[lequel][0]
    setattr(mandat, champ, (maintenant or timezone.now()) if remis else None)
    mandat.save(update_fields=[champ])


def _identite(piece, ne_le, ne_a, de_qui="", majeur=True):
    """La pièce vue et la naissance d'une personne : ce qu'il faut pour chercher dans le registre des gels."""
    if piece not in PIECES:
        raise ValidationError(f"Indiquez la pièce d’identité que vous avez vue{de_qui}.")
    if not ne_le or not ne_a.strip():
        raise ValidationError(f"Notez la date et le lieu de naissance{de_qui} : ils servent à chercher dans le "
                              "registre des gels.")
    aujourd_hui = timezone.localdate()
    age = aujourd_hui.year - ne_le.year - ((aujourd_hui.month, aujourd_hui.day) < (ne_le.month, ne_le.day))
    if ne_le > aujourd_hui or age > 115:
        raise ValidationError(f"La date de naissance{de_qui} n’est pas possible.")
    if majeur and age < 18:
        raise ValidationError(f"D’après sa date de naissance, la personne{de_qui} est mineure : elle ne peut pas "
                              "signer.")


@transaction.atomic
def valider_le_controle(mandat, proprietaire, auteur, piece, ne_le, ne_a, reponses, risque, gel_verifie,
                        decision="", accepte=True, signataire=None, beneficiaires=""):
    """Le contrôle contre le blanchiment : la pièce vue, ce qui guide le risque, le registre des gels, la décision.

    La décision est celle de l'agent, jamais du logiciel. Chaque validation crée une nouvelle ligne : l'ancienne
    reste. La copie de la pièce se range à part (identites.py) ; ici, son type et le jour où elle a été vue.
    Un refus se note à tout moment, même sans pièce. Lever un refus, accepter un risque élevé ou une personne
    exposée : seul le titulaire de la carte le peut, par écrit.
    """
    ou = phase(mandat)
    if ou not in ("preparation", "a_signer") or (accepte and ou != "preparation"):
        _en_preparation(mandat)
    personne = proprietaire.personne
    societe = proprietaire.titre == "societe"
    details = {}
    if not accepte:
        if not decision.strip():
            raise ValidationError("Écrivez en une phrase pourquoi vous refusez.")
    else:
        if societe:
            if not beneficiaires.strip() and not reponses.get("societe"):
                raise ValidationError("Notez qui détient plus du quart de la société, ou cochez que vous n’avez pas "
                                      "pu le savoir.")
        else:
            _identite(piece, ne_le, ne_a, majeur=proprietaire.doit_signer)
        if not proprietaire.doit_signer:
            signataire = signataire or {}
            _identite(signataire.get("piece", ""), signataire.get("ne_le"), signataire.get("ne_a", ""),
                      f" de {proprietaire.represente_par}")
        if risque not in RISQUES:
            raise ValidationError("Indiquez le niveau de risque.")
        oui = [cle for cle, valeur in reponses.items() if valeur]
        if oui and risque == "faible":
            raise ValidationError("Vous avez coché un signal : le risque ne peut pas être « faible ».")
        if not gel_verifie:
            raise ValidationError("Consultez d’abord le registre des gels d’avoirs, puis cochez la case.")
        ancien = controle_de(proprietaire)
        avant = ancien.questions if ancien else {}
        delicat = ("Risque élevé" if risque == "eleve" else "Personne exposée" if reponses.get("expose")
                   else "Détenteurs de la société inconnus" if reponses.get("societe")
                   else "Un refus a été noté" if ancien and ancien.refuse
                   # Ce que le titulaire a tranché, lui seul le reprend : pas de retour à « faible » par un autre.
                   else "Le contrôle précédent demandait le titulaire" if ancien and (
                       ancien.niveau_risque == "eleve" or avant.get("expose") or avant.get("societe")) else "")
        if delicat and not decision.strip():
            raise ValidationError(f"{delicat} : écrivez votre décision et ce qui la motive.")
        if delicat and auteur.role != auteur.Role.TITULAIRE:
            raise ValidationError(f"{delicat} : seul le titulaire de la carte peut accepter ce dossier. "
                                  "Appelez-le avant d’aller plus loin.")
    if accepte and not societe:
        personne.ne_le, personne.ne_a = ne_le, ne_a.strip()[:80]
        personne.save(update_fields=["ne_le", "ne_a"])
    if accepte and not proprietaire.doit_signer:
        details["signataire"] = {"nom": proprietaire.represente_par, "piece": signataire["piece"],
                                 "ne_le": signataire["ne_le"].isoformat(), "ne_a": signataire["ne_a"].strip()[:80]}
    if accepte and societe:
        details["beneficiaires"] = beneficiaires.strip()[:300]
    questions = {cle: bool(valeur) for cle, valeur in reponses.items()}
    if details:
        questions["_details"] = details
    piece = piece if piece in PIECES else ""
    controle = Controle.objects.create(
        personne=personne, maison=proprietaire.maison, piece_type=piece, pieces_vues=PIECES.get(piece, ""),
        niveau_risque=risque if risque in RISQUES else "", questions=questions,
        decision=decision.strip()[:200], refuse=not accepte,
        gel_avoirs_verifie_le=timezone.localdate() if gel_verifie and accepte else None,
        valide_par=auteur, valide_le=timezone.now())
    Journal.objects.create(auteur=auteur, par_ia=False, objet=f"Contrôle {controle.pk}",
                           action="contrôle d'identité " + ("validé" if accepte else "refusé"))
    return controle


def prendre_le_numero(mandat, auteur):
    """Tout ce qui précède la signature est réuni : le mandat prend son numéro au registre."""
    _en_preparation(mandat)
    manque = points(mandat)["avant"]
    if manque:
        raise ValidationError("Il manque encore : " + " ; ".join(manque) + ".")
    with transaction.atomic():
        if mandat.etat == Mandat.Etat.A_SUIVRE:
            changer_etat(mandat, Mandat.Etat.ESTIMEE, auteur)
        entree = registre.prendre_le_numero(mandat)
    Journal.objects.create(auteur=auteur, par_ia=False, action="numéro pris au registre",
                           objet=f"Mandat {mandat.pk}", detail=f"N° {entree.numero}")
    return entree


def _instant(jour, maintenant=None, apres=None):
    """L'instant gardé pour une signature : maintenant, ou midi ce jour-là, jamais avant l'inscription au registre."""
    maintenant = maintenant or timezone.now()
    if jour is None or jour == timezone.localdate(maintenant):
        return maintenant
    instant = timezone.make_aware(datetime.combine(jour, time(12, 0)))
    return max(instant, apres + timedelta(minutes=1)) if apres else instant


def noter_la_signature(mandat, proprietaire, signe, jour=None, maintenant=None):
    """Qui a signé, et quel jour. Le jour ne peut être ni à venir, ni antérieur à l'inscription au registre."""
    _a_signer(mandat)
    if not signe:
        mandat.signatures.filter(proprietaire=proprietaire).delete()
        return
    aujourd_hui = timezone.localdate(maintenant)
    entree = mandat.entrees_registre.filter(nature="mandat").first()
    if jour and jour > aujourd_hui:
        raise ValidationError("Une signature ne se note pas à l’avance.")
    if jour and entree and jour < timezone.localdate(entree.inscrit_le):
        raise ValidationError(
            f"Le numéro a été pris le {timezone.localdate(entree.inscrit_le):%d/%m} : le mandat ne peut pas avoir été "
            "signé avant. S’il a été signé sans numéro, faites-le signer à nouveau, avec le numéro dessus.")
    SignatureMandat.objects.update_or_create(
        mandat=mandat, proprietaire=proprietaire,
        defaults={"signe_le": _instant(jour, maintenant, entree.inscrit_le if entree else None)})


def noter_la_signature_de_l_agence(mandat, signe, maintenant=None):
    """Pour l'agence : le titulaire de la carte, ou le négociateur qui a son attestation d'habilitation."""
    _a_signer(mandat)
    mandat.agence_signe_le = (maintenant or timezone.now()) if signe else None
    mandat.save(update_fields=["agence_signe_le"])


def noter_l_exemplaire(mandat, remis, maintenant=None):
    _a_signer(mandat)
    mandat.exemplaire_remis_le = (maintenant or timezone.now()) if remis else None
    mandat.save(update_fields=["exemplaire_remis_le"])


def conclure(mandat, auteur, lieu=""):
    """Tous ont signé et le vendeur a son exemplaire : le mandat est signé, les délais courent."""
    _a_signer(mandat)
    if any(p["refuse"] for p in points(mandat)["proprietaires"]):
        raise ValidationError("Un contrôle d’identité a été refusé : ce mandat ne peut pas être signé.")
    manque = points(mandat)["signer"]
    if manque:
        raise ValidationError("Il manque encore : " + " ; ".join(manque) + ".")
    if not lieu.strip():
        raise ValidationError("Indiquez la commune où le mandat a été signé.")
    mandat.signe_a = lieu.strip()[:80]
    try:
        with transaction.atomic():
            mandat.save(update_fields=["signe_a"])
            entree = registre.signer_mandat(mandat, auteur)
            _apres_la_signature(mandat)
            return entree
    except Verrou as verrou:
        raise ValidationError("Il manque encore : " + " ; ".join(verrou.raisons) + ".")


def _apres_la_signature(mandat):
    """La relance d'après estimation n'a plus lieu d'être ; la suite se programme d'elle-même."""
    maintenant = timezone.now()
    maison = mandat.maison
    maison.taches.filter(faite_le__isnull=True, genre="appel", titre__contains="après l’estimation").update(
        faite_le=maintenant)
    maison.taches.filter(faite_le__isnull=True, titre__endswith="pour le mandat").update(faite_le=maintenant)
    fin = mandat.fin_retractation
    if fin:
        Tache.objects.create(titre="Délai de rétractation passé\u00a0: préparer la mise en vente", maison=maison,
                             responsable=mandat.responsable, pour_le=fin + timedelta(hours=9))


def commencer_tout_de_suite(mandat, auteur, maintenant=None):
    """Le vendeur a demandé par écrit de commencer avant la fin des quatorze jours."""
    if mandat.etat != Mandat.Etat.SIGNE:
        raise ValidationError("Le mandat n’est pas signé.")
    if not mandat.demande_expresse_le:
        mandat.demande_expresse_le = maintenant or timezone.now()
        mandat.save(update_fields=["demande_expresse_le"])
        Journal.objects.create(auteur=auteur, par_ia=False, action="demande expresse de commencer notée",
                               objet=f"Mandat {mandat.pk}")
    return mandat


@transaction.atomic
def mettre_a_suivre(mandat, auteur, motif, rappel="", maintenant=None):
    """Le vendeur réfléchit, ou n'a finalement pas signé : le dossier reste ouvert, avec la raison et un rappel."""
    ou = phase(mandat)
    if ou not in ("preparation", "a_signer"):
        raise ValidationError("Ce dossier ne peut pas être mis « à suivre » ici.")
    if not motif.strip():
        raise ValidationError("Notez en une phrase pourquoi le mandat ne se signe pas maintenant.")
    if ou == "a_signer":
        motif = f"N° {mandat.numero} non signé : {motif.strip()}"
        mandat.signatures.all().delete()
        mandat.exemplaire_remis_le = mandat.agence_signe_le = None
        mandat.save(update_fields=["exemplaire_remis_le", "agence_signe_le"])
        Journal.objects.create(auteur=auteur, par_ia=False, action="numéro resté sans signature",
                               objet=f"Mandat {mandat.pk}", detail=f"N° {mandat.numero}")
    if mandat.etat != Mandat.Etat.A_SUIVRE:
        changer_etat(mandat, Mandat.Etat.A_SUIVRE, auteur, motif.strip()[:200])
    else:  # déjà à suivre : le dernier motif remplace l'ancien
        mandat.motif_etat = motif.strip()[:200]
        mandat.save(update_fields=["motif_etat"])
    # Un seul rappel à la fois : le nouveau remplace l'ancien.
    mandat.maison.taches.filter(faite_le__isnull=True, titre__endswith="pour le mandat").delete()
    if rappel in RAPPELS:
        premier = mandat.maison.proprietaires.select_related("personne").order_by("pk").first()
        quand = timezone.localtime(maintenant or timezone.now()) + timedelta(days=RAPPELS[rappel][1])
        Tache.objects.create(
            titre=(f"Rappeler {premier.personne} pour le mandat" if premier else "Reprendre le mandat")[:200],
            genre="appel" if premier else "", maison=mandat.maison, personne=premier.personne if premier else None,
            responsable=mandat.responsable or auteur, pour_le=quand.replace(hour=10, minute=0, second=0, microsecond=0))
    return mandat


def nouveau_mandat(maison, auteur):
    """Après un numéro resté sans signature ou une rétractation : un nouveau mandat, qui prendra un nouveau numéro."""
    ancien = maison.mandats.order_by("-pk").first()
    if ancien is None or phase(ancien) != "arrete" or ancien.etat not in (Mandat.Etat.A_SUIVRE, Mandat.Etat.RETRACTE):
        raise ValidationError("Un nouveau mandat ne se prépare qu’après un mandat resté sans suite.")
    return Mandat.objects.create(maison=maison, responsable=ancien.responsable or auteur, etat=Mandat.Etat.ESTIMEE,
                                 prix=ancien.prix, taux_honoraires=ancien.taux_honoraires)


def noter_la_retractation(mandat, auteur, motif, envoyee_le=None, maintenant=None):
    """Le vendeur se rétracte : c'est le jour où il l'a envoyée qui compte, pas le jour où on la reçoit."""
    if mandat.etat != Mandat.Etat.SIGNE or not mandat.dernier_jour_retractation:
        raise ValidationError("Ce mandat ne peut pas être rétracté ici.")
    aujourd_hui = timezone.localdate(maintenant)
    envoyee_le = envoyee_le or aujourd_hui
    dernier = mandat.dernier_jour_retractation
    if envoyee_le > aujourd_hui or envoyee_le < timezone.localdate(mandat.signe_le):
        raise ValidationError("La date d’envoi n’est pas possible.")
    if envoyee_le > dernier:
        raise ValidationError(f"Le dernier jour pour se rétracter était le {dernier.day}\u00a0"
                              f"{estimer.MOIS_COURTS[dernier.month - 1]} : une rétractation envoyée après ne s’impose "
                              "pas. Parlez-en au titulaire de la carte.")
    texte = f"Rétractation envoyée le {envoyee_le:%d/%m/%Y}" + (f" : {motif.strip()}" if motif.strip() else "")
    Journal.objects.create(auteur=auteur, par_ia=False, action="rétractation du vendeur notée",
                           objet=f"Mandat {mandat.pk}", detail=f"N° {mandat.numero}")
    return changer_etat(mandat, Mandat.Etat.RETRACTE, auteur, texte[:200])
