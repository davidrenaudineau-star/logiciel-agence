"""L'écran du constat de la maison : la liste de prises de vue, ce qui reste ou part, puis le scellé."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from . import constats
from .models import Constat, Maison, ObjetConstat
from .parcours import a_lui
from .views import _propre, reserve_a_l_agence


def _entier(brut):
    brut = brut or ""
    return int(brut) if brut.isascii() and brut.isdigit() and len(brut) < 10 else 0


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
    elif action == "sceller":
        if "remarques" in request.POST:  # les notes encore à l'écran partent avec le scellé : rien de tapé n'est perdu
            constats.noter(fiche, request.POST.get("compteurs", ""), request.POST.get("remarques", ""),
                           request.POST.get("cles", ""), request.POST.get("relue_avec", ""),
                           request.POST.get("relue_qualite", ""))
        constats.sceller(fiche, request.user)
        messages.success(request, "Constat scellé : il ne changera plus.")
        return ""
    elif action == "remettre":
        constats.remettre(fiche, request.user)
        messages.success(request, "Constat remis : le vendeur le lit dans son espace.")
        return "#remise"
    elif action == "lu":
        constats.lire_les_remarques(fiche, request.user)
        return "#remise"
    elif action == "annonce":
        constats.vers_l_annonce(fiche, request.user, _entier(request.POST.get("vue")))
        messages.success(request, "Photo ajoutée à l’annonce.")
    else:
        raise ValidationError("Ce geste n’existe pas.")
    return ancre


def _reponses(fiche):
    from . import espace
    lignes = constats.reponses(fiche)
    for ligne in lignes:
        compte = getattr(ligne["personne"], "compte", None)
        ligne["ouvert"] = bool(compte and espace.ouvert(compte))
    return lignes


@reserve_a_l_agence
def constat(request, pk, numero=None):
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    fiche = constats.courant(maison)
    ancien = None
    if numero is not None:  # un constat d'avant : il se relit, il ne se touche plus
        ancien = get_object_or_404(maison.constats.filter(scelle_le__isnull=False), pk=numero)
        if request.method == "POST" or ancien == fiche:
            return redirect("constat", maison.pk)
    erreur, ancre = "", ""
    discret = request.headers.get("X-Requested-With") == "fetch"  # un lieu noté sans recharger l'écran
    if request.method == "POST":
        zone = request.POST.get("zone", "")
        try:
            ancre = _geste(request, maison, fiche)
        except ValidationError as refus:
            erreur = refus.messages[0]
            if discret:
                return JsonResponse({"erreur": erreur}, status=400)
            fiche = constats.courant(maison)
            ancre = "" if fiche is None or fiche.scelle_le else ({"objet": "objets", "noter": "notes"}.get(
                request.POST.get("action", ""), f"zone-{zone}" if zone in constats.NOMS else ""))
        else:
            if discret:
                return JsonResponse({"fait": True})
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
        "objets": list(montre.objets.all()) if montre else [], "sorts": ObjetConstat.Sort.choices,
        "propositions": constats.propositions(montre) if montre and not montre.scelle_le else [],
        "intact": constats.intact(montre, relire=False) if montre and montre.scelle_le else None,
        "pas_vues": sum(1 for z in lignes if z["pas_vue"]), "plus_tard": sum(1 for o in (montre.objets.all() if montre else []) if o.sort == "a_voir"),
        "anciens": [{"constat": c, "adresse": reverse("constat", args=[maison.pk]) if c == fiche else
                     reverse("constat_ancien", args=[maison.pk, c.pk])} for c in maison.constats.all() if c != montre],
        "saisie": request.POST if erreur else {},
        "qualites": Constat._meta.get_field("relue_qualite").choices,
        "reponses": _reponses(montre) if montre and montre.remis_le else [],
        "en_attente": bool(montre and montre.remis_le and any(
            not r["exact"] and not r["remarques"] for r in constats.reponses(montre))),
        "message_remise": constats.message_de_remise(request.user) if montre and montre.remis_le else "",
        "a_lire": bool(montre and montre.remis_le and montre.avis.filter(exact=False, lu_le__isnull=True).exists())})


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
