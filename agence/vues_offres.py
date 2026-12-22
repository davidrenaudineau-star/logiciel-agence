"""Les écrans des offres d'achat d'une maison."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import identites, offres, pieces, visites
from .models import Maison, Offre, Personne
from .parcours import a_lui
from .views import _entier, _jour, _propre, reserve_a_l_agence
from .vues_visites import _personne, _vendeurs


def _maison(request, pk):
    return get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)


def _ligne(offre, maintenant):
    offre.statut, offre.presse = offres.statut(offre, maintenant)
    offre.a_faire = offres.a_faire(offre, maintenant)
    offre.qui = offres.nom_de(offre)
    return offre


def _compare(offre, mandat):
    """Une ligne pour comparer : ce que le vendeur toucherait, le financement, la date."""
    offre.qui = offres.nom_de(offre)
    offre.net = offres.net_vendeur(offre.montant, mandat) if mandat else None
    offre.finance = offres.FINANCEMENTS.get(offre.financement, "")
    vu = visites.financement_de(offre.acheteur)
    offre.justificatif = offres.justificatif_vu(offre)
    return offre


def _dernier_controle(offre):
    from . import ventes
    return ventes.controle_de_l_offre(offre)


def _identite(offre):
    """Où en est le contrôle de l'acheteur : il se fait dès l'offre, sans attendre l'accord du vendeur."""
    from . import ventes
    dernier = ventes.controle_de_l_offre(offre)
    return "refuse" if dernier and dernier.refuse else "faite" if dernier and dernier.valide else "a_faire"


@reserve_a_l_agence
def liste(request, pk):
    """Les offres reçues pour une maison : celles qui courent, puis les autres."""
    maison = _maison(request, pk)
    maintenant = timezone.now()
    mandat = offres.mandat_de(maison)
    toutes = [_ligne(o, maintenant) for o in maison.offres.select_related("acheteur").order_by("-recue_le", "-pk")]
    ouvertes = [o for o in toutes if not o.close_le and not offres.vente_echouee(o)]
    if mandat is None and not toutes:
        raise Http404
    return render(request, "agence/offres.html", {
        "onglet": "dossiers", "maison": maison, "mandat": mandat, "ouvertes": ouvertes,
        "passees": [o for o in toutes if o not in ouvertes], "acceptee": offres.acceptee_de(maison),
        "net": offres.net_vendeur(mandat.prix, mandat) if mandat and mandat.prix else None})


@reserve_a_l_agence
def nouvelle(request, pk):
    """Noter une offre écrite : qui, combien, jusqu'à quand, avec quel financement."""
    _propre(request)
    maison = _maison(request, pk)
    mandat = offres.mandat_de(maison)
    if mandat is None or not mandat.prix:
        raise Http404
    source = request.POST if request.method == "POST" else request.GET
    connus = set(a_lui(Personne.objects.all(), request.user).values_list("pk", flat=True))
    visiteurs = [v for v in offres.visiteurs_de(maison) if v.pk in connus]  # pas la fiche suivie par un collègue
    choisie = a_lui(Personne.objects.all(), request.user).filter(pk=_entier(source.get("personne"))).first()
    if choisie is None and len(visiteurs) == 1 and request.method != "POST":
        choisie = visiteurs[0]
    if choisie is not None and choisie not in visiteurs:
        visiteurs = [choisie] + visiteurs
    erreur, saisie = "", {}
    if request.method == "POST":
        saisie = {cle: request.POST.get(cle, "").strip()
                  for cle in ("montant", "jusqu_au", "comment", "financement", "apport", "conditions", "au_nom_de", "tous")}
        try:
            offre = offres.saisir(maison, choisie, request.user, _entier(saisie["montant"].replace(" ", "").replace("\u00a0", "").replace("€", "")),
                                  _jour(saisie["jusqu_au"]), saisie["comment"], saisie["financement"],
                                  au_nom_de=saisie["au_nom_de"], apport=_entier(saisie["apport"].replace(" ", "")),
                                  conditions=saisie["conditions"], tous=bool(saisie["tous"]))
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect("offre", offre.pk)
    financement = visites.financement_de(choisie) if choisie else None
    if choisie and request.method != "POST":  # il change son prix : le reste de son offre est repris, à vérifier
        derniere = maison.offres.filter(acheteur=choisie).order_by("-pk").first()
        if derniere:
            saisie = {"comment": derniere.recue_comment, "financement": derniere.financement,
                      "apport": derniere.apport or "", "conditions": derniere.conditions, "au_nom_de": derniere.au_nom_de}
    return render(request, "agence/nouvelle_offre.html", {
        "onglet": "dossiers", "maison": maison, "mandat": mandat, "visiteurs": visiteurs, "choisie": choisie,
        "erreur": erreur, "saisie": saisie, "ecrits": offres.ECRITS,
        "financements": [(cle, nom, (saisie.get("financement") or (financement.type if financement else "")) == cle)
                         for cle, nom in offres.FINANCEMENTS.items()],
        "jusqu_au": saisie.get("jusqu_au", ""), "aujourd_hui": timezone.localdate().isoformat(),
        "acceptee": offres.acceptee_de(maison)})


@reserve_a_l_agence
def controle(request, pk):
    """Le contrôle d'identité de l'acheteur, dès son offre."""
    from . import mandats, ventes
    _propre(request)
    fiche = get_object_or_404(Offre.objects.select_related("maison", "acheteur"), pk=pk)
    maison = _maison(request, fiche.maison_id)
    if getattr(fiche, "vente", None) is not None:  # une fois l'offre acceptée, le contrôle se suit sur la vente
        return redirect("vente", fiche.vente.pk)
    acheteur, dernier = fiche.acheteur, ventes.controle_de_l_offre(fiche)
    erreur, saisie = "", {}
    if request.method == "POST":
        action = request.POST.get("action", "")
        saisie = {cle: request.POST.get(cle, "").strip() for cle in ("piece", "ne_le", "ne_a", "risque", "gel", "decision", "second")}
        saisie["oui"] = [cle for cle in ventes.QUESTIONS if request.POST.get(f"q_{cle}")]
        try:
            if action not in ("controle", "refuser"):
                raise ValidationError("Ce geste n’existe pas.")
            with transaction.atomic():
                ventes.controler_acheteur(
                    fiche, request.user, piece=saisie["piece"], ne_le=_jour(saisie["ne_le"]), ne_a=saisie["ne_a"],
                    reponses={cle: cle in saisie["oui"] for cle in ventes.QUESTIONS}, risque=saisie["risque"],
                    gel=bool(saisie["gel"]), decision=saisie["decision"], accepte=action == "controle",
                    second=bool(saisie["second"]))
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            messages.success(request, "Noté : l’identité de l’acheteur est vérifiée." if action == "controle"
                             else "Noté : contrôle refusé. Appelez le titulaire de la carte.")
            if action == "controle":  # la copie de la pièce se joint dans la foulée
                return redirect("copies_identite", ventes.controle_de_l_offre(fiche).pk)
            return redirect("offre", fiche.pk)
    if not saisie:
        saisie = {"piece": dernier.piece_type if dernier else "",
                  "ne_le": acheteur.ne_le.strftime("%d/%m/%Y") if acheteur.ne_le else "", "ne_a": acheteur.ne_a,
                  "risque": dernier.niveau_risque if dernier else "", "oui": []}
    return render(request, "agence/offre_controle.html", {
        "onglet": "dossiers", "maison": maison, "offre": fiche, "controle": dernier, "erreur": erreur, "saisie": saisie,
        "qui": offres.nom_de(fiche), "pieces_identite": mandats.PIECES.items(), "questions": ventes.QUESTIONS.items(),
        "risques": mandats.RISQUES.items(), "deux_noms": offres.a_plusieurs(fiche),
        "conjoint": acheteur.conjoint, "copie_manque": identites.manque(dernier)})


@reserve_a_l_agence
def offre(request, pk):
    """Une offre : son fil, et le seul geste qui attend."""
    _propre(request)
    fiche = get_object_or_404(Offre.objects.select_related("maison", "acheteur"), pk=pk)
    maison = _maison(request, fiche.maison_id)
    maintenant = timezone.now()
    erreur, saisie = "", {}
    if request.method == "POST":
        action = request.POST.get("action", "")
        saisie = {cle: request.POST.get(cle, "").strip()
                  for cle in ("reponse", "comment", "montant", "jusqu_au", "tous", "conditions")}
        try:
            if action in ("transmettre", "accuse", "acheteur", "vendeur", "autre", "expiree", "redire", "confirmer"):
                offres.noter(fiche, request.user, action, vu=request.POST.get("empreinte", ""))
            elif action in ("reponse", "suite", "prolonger", "retirer"):
                offres.noter(fiche, request.user, action, reponse=saisie["reponse"], comment=saisie["comment"],
                             montant=_entier(saisie["montant"].replace(" ", "").replace("\u00a0", "").replace("€", "")), jusqu_au=_jour(saisie["jusqu_au"]),
                             tous=bool(saisie["tous"]), conditions=saisie["conditions"])
            else:
                raise ValidationError("Ce geste n’existe pas.")
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            if action == "retirer":
                messages.success(request, "Noté : l’offre est retirée.")
            return redirect("offre", fiche.pk)
        fiche.refresh_from_db()
    mandat = offres.mandat_des_chiffres(maison)
    geste = offres.etape(fiche, maintenant)
    courrier = offres.message(fiche, geste, request.user, maintenant) if geste else None
    statut, presse = offres.statut(fiche, maintenant)
    vendeurs = pieces.vendeurs(maison)
    visite = offres.a_visite(fiche)
    financement = visites.financement_de(fiche.acheteur)
    prix = fiche.prix_convenu or fiche.montant
    return render(request, "agence/offre.html", {
        "onglet": "dossiers", "maison": maison, "offre": fiche, "mandat": mandat, "erreur": erreur, "saisie": saisie,
        "geste": geste, "points": offres.points(fiche, maintenant), "statut": statut, "presse": presse,
        "qui": offres.nom_de(fiche), "courrier": courrier,
        "empreinte": offres.empreinte(courrier[3]) if courrier else "",
        "envoi": (_personne(fiche.acheteur) if courrier[0] == "acheteur" else _vendeurs(maison)) if courrier else {},
        "sans_vendeur": not vendeurs, "plusieurs": offres.signataires(maison) > 1, "vendeur": vendeurs[0] if vendeurs else None,
        "ecrits": offres.ECRITS, "prix": prix, "deux_noms": offres.a_plusieurs(fiche), "net": offres.net_vendeur(prix, mandat) if mandat else None,
        "ecart": (prix - mandat.prix) if mandat and mandat.prix else None,
        "ecart_abs": abs(prix - mandat.prix) if mandat and mandat.prix else None,
        "financement": offres.FINANCEMENTS.get(fiche.financement, ""), "justificatif": offres.justificatif_vu(fiche),
        "visite": visite, "expiree": offres.expiree(fiche, maintenant),
        "au_prix": offres.au_prix_du_mandat(fiche) and fiche.etat in ("recue", "transmise"),
        "a_faire": offres.a_faire(fiche, maintenant), "sans_mandat": offres.mandat_de(maison) is None,
        "tenu": offres.contre_en_cours(maison, fiche, maintenant),
        "en_cours": fiche.etat in offres.EN_COURS and not fiche.close_le,
        "aujourd_hui": timezone.localdate().isoformat(), "vente": getattr(fiche, "vente", None),
        "identite": _identite(fiche), "controle_acheteur": _dernier_controle(fiche),
        "copie_manque": identites.manque(_dernier_controle(fiche)),
        "autres": [_compare(o, mandat) for o in offres.autres_en_cours(fiche, maintenant)]})
