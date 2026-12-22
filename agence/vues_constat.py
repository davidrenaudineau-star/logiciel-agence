"""L'écran du constat de la maison : la liste de prises de vue, ce qui reste ou part, puis le scellé."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render

from . import constats
from .models import Maison, ObjetConstat
from .parcours import a_lui
from .views import _propre, reserve_a_l_agence


def _entier(brut):
    brut = brut or ""
    return int(brut) if brut.isascii() and brut.isdigit() and len(brut) < 10 else 0


@reserve_a_l_agence
def constat(request, pk):
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    fiche = constats.courant(maison)
    erreur, ancre = "", ""
    if request.method == "POST":
        action, zone = request.POST.get("action", ""), request.POST.get("zone", "")
        ancre = f"#zone-{zone}" if zone in constats.NOMS else ""
        try:
            if action in ("commencer", "nouveau"):
                if action == "nouveau" and fiche and not fiche.scelle_le:
                    raise ValidationError("Le constat en cours n’est pas scellé : terminez-le d’abord.")
                constats.commencer(maison, request.user)
            elif fiche is None:
                raise ValidationError("Commencez d’abord le constat.")
            elif action == "ajouter":
                if not constats.ajouter(fiche, request.user, zone, request.FILES.getlist("fichier")):
                    raise ValidationError("Ces vues sont déjà dans le constat.")
            elif action == "retirer":
                constats.retirer(fiche, request.user, _entier(request.POST.get("vue")))
            elif action in ("absente", "presente"):
                constats.marquer(fiche, zone, absente=action == "absente")
            elif action == "noter":
                constats.noter(fiche, request.POST.get("compteurs", ""), request.POST.get("remarques", ""))
                ancre = "#notes"
            elif action == "objet":
                constats.ajouter_un_objet(fiche, request.POST.get("nom", ""), request.POST.get("sort", ""))
                ancre = "#objets"
            elif action in ("objet_sort", "objet_retirer"):
                constats.changer_un_objet(fiche, _entier(request.POST.get("objet")), sort=request.POST.get("sort", ""),
                                          retirer=action == "objet_retirer")
                ancre = "#objets"
            elif action == "sceller":
                constats.sceller(fiche, request.user)
                messages.success(request, "Constat scellé : il ne changera plus.")
                ancre = ""
            elif action == "annonce":
                constats.vers_l_annonce(fiche, request.user, _entier(request.POST.get("vue")))
                messages.success(request, "Photo ajoutée à l’annonce.")
            else:
                raise ValidationError("Ce geste n’existe pas.")
        except ValidationError as refus:
            erreur = refus.messages[0]
            if fiche is None or fiche.scelle_le:  # l'écran n'a plus de zone où l'écrire : en tête
                ancre = ""
        else:
            return redirect(request.path + ancre)
    lignes = constats.zones(fiche) if fiche else []
    return render(request, "agence/constat.html", {
        "onglet": "dossiers", "maison": maison, "constat": fiche, "erreur": erreur, "zones": lignes,
        "ancre_erreur": ancre.lstrip("#"),
        "manques": constats.manques(fiche) if fiche and not fiche.scelle_le else [],
        "nombre": sum(len(z["vues"]) for z in lignes), "a_refaire": sum(z["a_refaire"] for z in lignes),
        "objets": list(fiche.objets.all()) if fiche else [], "sorts": ObjetConstat.Sort.choices,
        "intact": constats.intact(fiche) if fiche and fiche.scelle_le else None,
        "saisie": request.POST if erreur else {}, "annonce_ouverte": bool(fiche),
        "reste": sum(1 for z in lignes if z["manque"]),
        "indecis": fiche.objets.filter(sort="a_voir").count() if fiche else 0})


@reserve_a_l_agence
def constat_vue(request, pk, vue):
    """Une vue du constat : servie ici seulement, après le contrôle des droits."""
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    fiche = constats.courant(maison)
    try:
        if fiche is None:
            raise FileNotFoundError
        contenu, la_vue = constats.ouvrir(fiche, vue)
    except FileNotFoundError:
        raise Http404
    video = la_vue.genre == "video"
    reponse = FileResponse(contenu, content_type="video/mp4" if video else "image/jpeg")
    reponse["Content-Disposition"] = f'inline; filename="constat-{maison.pk}-{la_vue.pk}.{"mp4" if video else "jpg"}"'
    reponse["X-Content-Type-Options"] = "nosniff"
    reponse["Cache-Control"] = "private, max-age=300"
    return reponse
