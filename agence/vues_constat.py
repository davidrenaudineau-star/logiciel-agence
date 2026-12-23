"""L'écran du constat de la maison : la liste de prises de vue, ce qui reste ou part, puis le scellé."""

from datetime import date

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from . import constats, pieces_constat, releves_constat
from .models import Constat, Maison, ObjetConstat
from .parcours import a_lui
from .views import _propre, reserve_a_l_agence


def _entier(brut):
    brut = brut or ""
    return int(brut) if brut.isascii() and brut.isdigit() and len(brut) < 10 else 0


AVEC_LE_VENDEUR = ("remettre", "suite", "autrement", "signer", "signature_effacer")  # ces gestes valent aussi sur un constat d'avant


def _avec_le_vendeur(request, maison, fiche):
    """Ce qui se passe entre l'agent et le vendeur autour d'un constat scellé : il ne change pas le constat."""
    action = request.POST.get("action", "")
    if action == "signer":
        releves_constat.signer(fiche, request.user, request.POST.get("role", ""), request.POST.get("nom", ""),
                               request.POST.get("trace", ""), request.POST.get("reserve", ""))
        return "#signatures"
    if action == "signature_effacer":
        releves_constat.effacer_une_signature(fiche, request.user, _entier(request.POST.get("signature")))
        return "#signatures"
    if action == "remettre":
        if constats.remettre(fiche, request.user).vient_d_etre_remis:
            messages.success(request, "Constat remis : le vendeur le lit dans son espace. Prévenez-le.")
    elif action == "suite":
        constats.donner_suite(fiche, request.user, _entier(request.POST.get("avis")), request.POST.get("suite", ""))
        if request.POST.get("puis") == "suivant":
            courant = constats.courant(maison)
            if courant is None or courant.scelle_le:
                constats.commencer(maison, request.user)
            return "suivant"
    elif action == "autrement":
        personne = next((lien.personne for lien in constats.inscrits(maison)
                         if lien.personne_id == _entier(request.POST.get("personne"))), None)
        if personne is None:
            raise ValidationError("Cette personne n’est pas inscrite sur la maison.")
        try:
            dit_le = date.fromisoformat(request.POST.get("dit_le", ""))
        except ValueError:
            dit_le = None
        constats.repondre(fiche, personne, True, note_par=request.user, moyen=request.POST.get("moyen", ""),
                          dit_le=dit_le)
    return "#remise"


def _geste(request, maison, fiche):
    """Un geste de l'écran. Rend l'ancre où revenir ; lève ValidationError avec le message à montrer."""
    action, zone = request.POST.get("action", ""), request.POST.get("zone", "")
    ancre = f"#zone-{zone}" if zone in constats.NOMS else ""
    if action in ("commencer", "nouveau"):
        if action == "nouveau" and fiche and not fiche.scelle_le:
            raise ValidationError("Le constat en cours n’est pas scellé : terminez-le d’abord.")
        if action == "commencer" and fiche and fiche.scelle_le:  # un vieil écran resté ouvert
            raise ValidationError("Cette maison a déjà un constat scellé. Pour le compléter, ouvrez un constat suivant.")
        constats.commencer(maison, request.user)
        return ""
    if fiche is None:
        raise ValidationError("Commencez d’abord le constat.")
    if action in AVEC_LE_VENDEUR:
        return _avec_le_vendeur(request, maison, fiche)
    if action == "ajouter":
        if not constats.ajouter(fiche, request.user, zone, request.FILES.getlist("fichier")):
            raise ValidationError("Ces vues sont déjà dans le constat.")
    elif action == "retirer":
        constats.retirer(fiche, request.user, _entier(request.POST.get("vue")))
    elif action == "legende":
        constats.legender(fiche, _entier(request.POST.get("vue")), request.POST.get("legende", ""))
    elif action in ("absente", "presente"):
        constats.marquer(fiche, zone, absente=action == "absente")
    elif action == "vu_depuis":
        constats.lever(fiche, zone)
    elif action == "pas_vue":
        constats.passer(fiche, zone, request.POST.get("motif", ""))
    elif action == "noter":
        constats.noter(fiche, request.POST.get("compteurs", ""), request.POST.get("remarques", ""),
                       request.POST.get("cles", ""), request.POST.get("relue_avec", ""),
                       request.POST.get("relue_qualite", ""))
        return "#notes"
    elif action == "objet":
        constats.ajouter_un_objet(fiche, request.POST.get("nom", ""), request.POST.get("sort", ""))
        return "#objets"
    elif action in ("objet_sort", "objet_retirer"):
        constats.changer_un_objet(fiche, _entier(request.POST.get("objet")), sort=request.POST.get("sort", ""),
                                  retirer=action == "objet_retirer")
        return "#objets"
    elif action == "pieces_proposer":
        pieces_constat.proposer(fiche)
        return "#pieces"
    elif action == "piece":
        pieces_constat.ajouter(fiche, request.POST.get("genre", ""))
        return "#pieces"
    elif action == "moment":
        releves_constat.dire_le_moment(fiche, request.POST.get("moment", ""))
        return "#moment"
    elif action == "releve":
        releves_constat.relever(fiche, request.POST.get("genre", ""), request.POST.get("emplacement", ""),
                                request.POST.get("numero", ""), request.POST.get("index", ""), request.POST.get("index2", ""))
        return "#compteurs"
    elif action == "releve_retirer":
        releves_constat.retirer_un_releve(fiche, _entier(request.POST.get("releve")))
        return "#compteurs"
    elif action == "cles":
        releves_constat.ajouter_des_cles(fiche, request.POST.get("acces", ""), request.POST.get("genre", ""),
                                         _entier(request.POST.get("nombre")), _entier(request.POST.get("confiees")))
        return "#cles"
    elif action == "cles_retirer":
        releves_constat.retirer_des_cles(fiche, _entier(request.POST.get("cle")))
        return "#cles"
    elif action == "sceller":
        if "remarques" in request.POST:  # les notes encore à l'écran partent avec le scellé : rien de tapé n'est perdu
            constats.noter(fiche, request.POST.get("compteurs", ""), request.POST.get("remarques", ""),
                           request.POST.get("cles", ""), request.POST.get("relue_avec", ""),
                           request.POST.get("relue_qualite", ""))
        constats.sceller(fiche, request.user)
        messages.success(request, "Constat scellé : il ne changera plus. Reste à le remettre au vendeur.")
        return "#remise"
    elif action == "annonce":
        constats.vers_l_annonce(fiche, request.user, _entier(request.POST.get("vue")))
        messages.success(request, "Photo ajoutée à l’annonce.")
    else:
        raise ValidationError("Ce geste n’existe pas.")
    return ancre


def _reponses(fiche, agent):
    from . import espace
    lignes = constats.reponses(fiche)
    for ligne in lignes:
        compte = getattr(ligne["personne"], "compte", None)
        ligne["ouvert"] = bool(compte and espace.ouvert(compte))
        ligne["sans_reponse"] = not ligne["exact"] and not ligne["remarques"]
        ligne["message"] = constats.message_de_remise(agent, ligne["personne"])
    return lignes


def _apercu(maison, fiche):
    """L'adresse de « voir ce qu'il verra », pour la première personne inscrite sur la maison."""
    lien = next(iter(constats.inscrits(maison)), None)
    if lien is None or fiche is None or not fiche.scelle_le:
        return ""
    return reverse("espace_apercu_constat_ancien", args=[lien.personne_id, maison.pk, fiche.pk])


@reserve_a_l_agence
def constat_preuve(request, pk, numero):
    """Le constat scellé et ce que le vendeur en a répondu, sur une page à imprimer ou à enregistrer en PDF."""
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    fiche = get_object_or_404(maison.constats.filter(scelle_le__isnull=False), pk=numero)
    lignes = [z for z in constats.zones(fiche) if z["vues"] or z["absente"] or z["pas_vue"] or z["pas_reprise"]]
    return render(request, "agence/constat_preuve.html", {
        "maison": maison, "constat": fiche, "zones": lignes, "objets": list(fiche.objets.all()),
        "pieces": releves_constat.pieces(fiche), **_releves(fiche),
        "reponses": constats.reponses(fiche) if fiche.remis_le else [], "intact": constats.intact(fiche),
        "maintenant": timezone.now(), "nombre": sum(len(z["vues"]) for z in lignes),
        "complete_par": constats.complete_par(fiche), "relances": constats.relances_faites(maison, fiche),
        "sans_reponse": [r for r in constats.reponses(fiche) if r["inscrit"] and not r["exact"] and not r["remarques"]],
        "meme_jour": timezone.localdate(fiche.commence_le) == timezone.localdate(fiche.scelle_le)})


@reserve_a_l_agence
def constat(request, pk, numero=None):
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    fiche = constats.courant(maison)
    ancien = None
    if numero is not None:  # un constat d'avant : il se relit, il ne se touche plus
        ancien = get_object_or_404(maison.constats.filter(scelle_le__isnull=False), pk=numero)
        if ancien == fiche or (request.method == "POST" and request.POST.get("action") not in AVEC_LE_VENDEUR):
            return redirect("constat", maison.pk)
    erreur, ancre = "", ""
    discret = request.headers.get("X-Requested-With") == "fetch"  # un lieu noté sans recharger l'écran
    if request.method == "POST":
        zone = request.POST.get("zone", "")
        try:
            ancre = _avec_le_vendeur(request, maison, ancien) if ancien else _geste(request, maison, fiche)
        except ValidationError as refus:
            erreur = refus.messages[0]
            if discret:
                return JsonResponse({"erreur": erreur}, status=400)
            fiche = constats.courant(maison)
            ancre = ("signatures" if request.POST.get("action") in ("signer", "signature_effacer") else
                     "remise" if request.POST.get("action") in AVEC_LE_VENDEUR else
                     "" if fiche is None or fiche.scelle_le else ({"objet": "objets", "noter": "notes", "piece": "pieces", "pieces_proposer": "pieces",
                                                              "releve": "compteurs", "moment": "moment",
                                                              "releve_retirer": "compteurs", "cles": "cles", "cles_retirer": "cles"}.get(
                         request.POST.get("action", ""), f"zone-{zone}" if zone in constats.NOMS else "")))
        else:
            if discret:
                return JsonResponse({"fait": True})
            if ancre == "suivant":
                return redirect("constat", maison.pk)
            return redirect(request.path + ancre)
    montre = ancien or fiche
    lignes = constats.zones(montre) if montre else []
    manques = constats.manques(montre) if montre and not montre.scelle_le else []
    a_refaire = sum(z["a_refaire"] for z in lignes)
    return render(request, "agence/constat.html", {
        "onglet": "dossiers", "maison": maison, "constat": montre, "ancien": ancien, "erreur": erreur, "zones": lignes,
        "ancre_erreur": ancre, "manques": manques, "nombre": sum(len(z["vues"]) for z in lignes),
        "reste": sum(1 for z in lignes if z["manque"]), "a_refaire": a_refaire,
        "zone_a_refaire": next((z["cle"] for z in lignes if z["a_refaire"]), ""),
        "zone_a_faire": next((z["cle"] for z in lignes if z["manque"]), ""),
        "pieces": releves_constat.pieces(montre) if montre else [], "types_de_pieces": pieces_constat.groupes(),
        **(_releves(montre) if montre else {}),
        "objets": list(montre.objets.all()) if montre else [], "sorts": ObjetConstat.Sort.choices,
        "propositions": constats.propositions(montre) if montre and not montre.scelle_le else [],
        "intact": constats.intact(montre, relire=False) if montre and montre.scelle_le else None,
        "pas_vues": sum(1 for z in lignes if z["pas_vue"]), "plus_tard": sum(1 for o in (montre.objets.all() if montre else []) if o.sort == "a_voir"),
        "anciens": [{"constat": c, "adresse": reverse("constat", args=[maison.pk]) if c == fiche else
                     reverse("constat_ancien", args=[maison.pk, c.pk])} for c in maison.constats.all() if c != montre],
        "saisie": request.POST if erreur else {},
        "qualites": Constat._meta.get_field("relue_qualite").choices,
        "reponses": _reponses(montre, request.user) if montre and montre.remis_le else [],
        "a_lire": bool(montre and montre.remis_le and montre.avis.filter(exact=False, lu_le__isnull=True).exists()),
        "dernier_remis": bool(montre and montre.remis_le and constats.remis(maison)[0].pk == montre.pk),
        "ailleurs": [a for a in constats.a_lire(maison) if montre is None or a.constat_id != montre.pk][:1],
        "relances_finies": bool(montre and montre.remis_le) and len(
            constats.relances_faites(maison, montre)) >= constats.RELANCES_MAXIMUM,
        "en_attente": bool(montre and montre.remis_le and any(
            not r["exact"] and not r["remarques"] for r in constats.reponses(montre))),
        "courant_pk": fiche.pk if fiche else None,
        "premiere_a_lire": next((a.pk for a in (montre.avis.filter(exact=False, lu_le__isnull=True) if montre else [])), None),
        "moyens": constats.MOYENS.items(), "aujourd_hui": timezone.localdate(),
        "complete_par": constats.complete_par(montre) if montre and montre.scelle_le else None, "vendeur_apercu": _apercu(maison, montre),
        "liste_notaire": constats.liste_pour_le_notaire(montre) if montre and montre.scelle_le else ""})


@reserve_a_l_agence
def constat_vue(request, pk, vue):
    """Une vue d'un constat de la maison : servie ici seulement, après le contrôle des droits."""
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    try:
        contenu, la_vue = constats.ouvrir(maison, vue)
    except FileNotFoundError:
        raise Http404
    genre = constats.type_de(la_vue)
    reponse = FileResponse(contenu, content_type=genre)
    reponse["Content-Disposition"] = f'inline; filename="constat-{maison.pk}-{la_vue.pk}.{la_vue.fichier.rsplit(".", 1)[-1]}"'
    reponse["X-Content-Type-Options"] = "nosniff"
    reponse["Cache-Control"] = "private, max-age=300"
    return reponse


def _releves(fiche):
    """Compteurs, clés, signatures et écarts d'un constat, pour l'écran, la page à imprimer et l'espace du vendeur."""
    notes = {l["releve"].genre for l in releves_constat.releves(fiche)}
    return {"releves": releves_constat.releves(fiche), "trousseau": releves_constat.trousseau(fiche),
            "compteurs_a_ajouter": [c for c in releves_constat.COMPTEURS if c[0] not in notes],
            "genres_de_cles": releves_constat.GENRES_DE_CLES, "ecarts": releves_constat.ecarts(fiche),
            "consommations": releves_constat.consommations(fiche), "synthese": releves_constat.synthese(fiche),
            "signatures": releves_constat.signatures(fiche) if fiche.scelle_le else [],
            "a_signer": releves_constat.attendues(fiche) if fiche.scelle_le else [],
            "moments": [m for m in Constat._meta.get_field("moment").choices if m[0] != "mandat"],
            "sans_geste": fiche.moment == "acte"}


def _saisie(request, piece):
    """Ce que l'écran d'une pièce envoie : l'état et la remarque de chaque élément."""
    etats, remarques = {}, {}
    for element in piece.elements.all():
        if f"etat_{element.pk}" in request.POST:
            etats[element.pk] = request.POST.get(f"etat_{element.pk}", "")
        if f"remarque_{element.pk}" in request.POST:
            remarques[element.pk] = request.POST.get(f"remarque_{element.pk}", "")
    return etats, remarques


def _geste_de_piece(request, maison, fiche, piece):
    """Un geste de l'écran d'une pièce. Rend l'adresse où aller ensuite."""
    action = request.POST.get("action", "")
    ici = reverse("constat_piece", args=[maison.pk, piece.pk])
    etats, remarques = _saisie(request, piece)
    note = request.POST.get("note") if "note" in request.POST else None
    if request.POST.get("toujours"):
        action = "toujours"
    if action == "inchangee" and any(etats.values()):
        action = "regler"  # des états sont cochés : la pièce se décrit, elle n'est pas « inchangée »
    if action == "photo":
        pieces_constat.regler(fiche, piece.pk, etats, remarques, note=note, strict=False)  # rien de coché n'est perdu
        if not pieces_constat.photographier(fiche, request.user, piece.pk, request.FILES.getlist("fichier")):
            raise ValidationError("Ces photos sont déjà dans le constat.")
        return ici + "#photos"
    if action == "brouillon":
        pieces_constat.regler(fiche, piece.pk, etats, remarques, note=note, strict=False)
        return ici
    if action in ("regler", "rien"):
        pieces_constat.regler(fiche, piece.pk, etats, remarques, rien=True if action == "rien" else None, non_vue="",
                              note=note)
        suivante = pieces_constat.voisines(fiche, piece)[1]
        return (reverse("constat_piece", args=[maison.pk, suivante.pk]) if suivante
                else reverse("constat", args=[maison.pk]) + "#pieces")
    if action == "inchangee":
        pieces_constat.regler(fiche, piece.pk, etats, remarques, note=note, strict=False)  # la note tapée se garde
        releves_constat.inchangee(fiche, piece.pk)
        suivante = pieces_constat.voisines(fiche, piece)[1]
        return (reverse("constat_piece", args=[maison.pk, suivante.pk]) if suivante
                else reverse("constat", args=[maison.pk]) + "#pieces")
    if action == "toujours":  # un défaut déjà signalé, toujours là : son état et sa remarque sont repris
        element = piece.elements.filter(pk=_entier(request.POST.get("toujours"))).first()
        ancien = pieces_constat.signales_avant(piece).get(element.nom) if element else None
        if ancien is None:
            raise ValidationError("Cet élément n’était pas signalé au constat précédent.")
        etats[element.pk], remarques[element.pk] = ancien.etat, remarques.get(element.pk) or ancien.remarque
        pieces_constat.regler(fiche, piece.pk, etats, remarques, note=note, strict=False)
        return ici + "#elements"
    if action == "non_vue":
        motif = " ".join(request.POST.get("motif", "").split())
        if not motif:
            raise ValidationError("Dites pourquoi vous n’avez pas pu voir cette pièce.")
        pieces_constat.regler(fiche, piece.pk, etats, remarques, rien=False, non_vue=motif, note=note, strict=False)
        return reverse("constat", args=[maison.pk]) + "#pieces"
    if action == "vue":
        pieces_constat.regler(fiche, piece.pk, non_vue="", strict=False)
        return ici
    if action == "renommer":
        pieces_constat.renommer(fiche, piece.pk, request.POST.get("nom", ""))
        return ici
    if action == "dupliquer":
        copie = pieces_constat.dupliquer(fiche, piece.pk)
        return reverse("constat_piece", args=[maison.pk, copie.pk])
    if action == "retirer":
        pieces_constat.retirer(fiche, piece.pk)
        return reverse("constat", args=[maison.pk]) + "#pieces"
    if action == "element":
        pieces_constat.regler(fiche, piece.pk, etats, remarques, note=note, strict=False)
        pieces_constat.ajouter_un_element(fiche, piece.pk, request.POST.get("nom", ""), request.POST.get("echelle", ""))
        return ici + "#elements"
    raise ValidationError("Ce geste n’existe pas.")


@reserve_a_l_agence
def constat_piece(request, pk, piece):
    """Une pièce de la maison dans le constat : ses photos, ses éléments et leur état."""
    from .models import PieceConstat
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    la_piece = get_object_or_404(PieceConstat.objects.select_related("constat"), pk=piece, constat__maison=maison)
    fiche = la_piece.constat
    erreur, saisie = "", {}
    discret = request.headers.get("X-Requested-With") == "fetch"
    if request.method == "POST":
        try:
            suite = _geste_de_piece(request, maison, fiche, la_piece)
        except ValidationError as refus:
            erreur, saisie = refus.messages[0], request.POST
            if discret:
                return JsonResponse({"erreur": erreur}, status=400)
            if not PieceConstat.objects.filter(pk=la_piece.pk).exists() or Constat.objects.get(pk=fiche.pk).scelle_le:
                return redirect("constat", maison.pk)
            if request.POST.get("action") in ("regler", "rien", "inchangee"):  # ce qui est coché se garde malgré le refus
                etats, remarques = _saisie(request, la_piece)
                try:
                    pieces_constat.regler(fiche, la_piece.pk, etats, remarques, strict=False,
                                          note=request.POST.get("note") if "note" in request.POST else None)
                except ValidationError:
                    pass
        else:
            if discret:
                return JsonResponse({"fait": True})
            return redirect(suite)
    fiche.refresh_from_db()
    ligne = next(p for p in releves_constat.pieces(fiche) if p["piece"].pk == la_piece.pk)
    avant, apres, rang, total = pieces_constat.voisines(fiche, la_piece)
    decrite = pieces_constat.decrite(la_piece) if fiche.suite_de_id else None
    rappel = pieces_constat.derniere(la_piece) if fiche.suite_de_id else None
    if rappel:  # au second passage, chaque élément rappelle ce qui en avait été dit : un défaut connu, ou une parole
        connus = pieces_constat.signales_avant(la_piece)
        anciens = {e.nom: e for e in rappel.elements.all()}
        for element in ligne["elements"]:
            ancien = connus.get(element.nom) or anciens.get(element.nom)
            utile = ancien is not None and ancien.etat in pieces_constat.A_EXPLIQUER
            element.a_redire = element.nom in connus and not element.etat
            element.repare = (element.nom in connus and element.etat not in pieces_constat.SANS_REPONSE
                              and element.etat not in pieces_constat.A_SIGNALER)
            element.avant = pieces_constat.LIBELLES.get(ancien.etat, "") if utile else ""
            element.avant_remarque = ancien.remarque if utile else ""
            element.avant_le = ancien.piece.constat.scelle_le if utile else None
    attend = any(getattr(e, "a_redire", False) for e in ligne["elements"])
    courant = constats.courant(maison)
    return render(request, "agence/constat_piece.html", {"attend": attend,
        "onglet": "dossiers", "maison": maison, "constat": fiche, "p": ligne, "piece": ligne["piece"], "erreur": erreur,
        "saisie": saisie, "decrite": decrite, "sans_geste": fiche.moment == "acte", "avant": avant, "apres": apres, "rang": rang, "total": total,
        "ancien": courant is None or courant.pk != fiche.pk, "echelles": (
            ("visible", "Ce qui se voit (sol, murs…)"), ("equipement", "Un équipement (fonctionne ou non)"),
            ("technique", "Un point technique (défaut visible ou non)"))})
