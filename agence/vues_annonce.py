"""Les écrans de l'annonce : la préparation en cinq points, puis la mise en ligne à la main."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import annonces, courriers, pieces
from . import constats
from .models import Annonce, Journal, Maison, Reglage
from .parcours import a_lui
from .views import _propre, reserve_a_l_agence


def _ouvrir(request, pk):
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    return maison, annonces.annonce_de(maison, request.user)


def _envoi(maison):
    vendeurs = pieces.vendeurs(maison)
    return {"telephones": ",".join(v.telephone.replace(" ", "") for v in vendeurs if v.telephone),
            "courriels": ",".join(v.courriel for v in vendeurs if v.courriel), "sans_destinataire": not vendeurs,
            "representant": "" if vendeurs else next(
                (lien.represente_par for lien in maison.proprietaires.order_by("pk") if lien.represente_par), "")}


@reserve_a_l_agence
def annonce(request, pk):
    maison, fiche = _ouvrir(request, pk)
    erreur = ""
    if fiche is None:
        return render(request, "agence/annonce.html", {"onglet": "dossiers", "maison": maison, "annonce": None})
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "avant_premiere":
                annonces.lancer_l_avant_premiere(fiche, request.user)
                messages.success(request, "Avant-première lancée : la mise en ligne est dans votre liste.")
            elif action == "en_ligne":
                annonces.mettre_en_ligne(fiche, request.user)
                messages.success(request, "L’annonce est en ligne. Notez chaque site où vous la déposez.")
            elif action == "parution":
                annonces.noter_une_parution(fiche, request.user, request.POST.get("site", ""), request.POST.get("lien", ""))
            elif action == "retirer_parution":
                brut = request.POST.get("parution", "")
                annonces.retirer_une_parution(fiche, int(brut) if brut.isascii() and brut.isdigit() and len(brut) < 10 else 0)
            elif action == "suspendre":
                annonces.suspendre(fiche, request.user, request.POST.get("motif", ""))
            elif action == "retirer":
                annonces.retirer(fiche, request.user, request.POST.get("motif", ""))
            elif action == "rouvrir":
                annonces.rouvrir(fiche, request.user)
            else:
                raise ValidationError("Ce geste n’existe pas.")
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect("annonce", maison.pk)
    A = Annonce.Etat
    liste = annonces.points(fiche)
    reste = [p["nom"].lower() for p in liste if not p["fait"]]
    en_cours = annonces.mandat_en_cours(fiche)
    refus = ""
    if en_cours and fiche.etat != A.RETIREE and (not reste or fiche.etat != A.PREPARATION) and annonces.accord_valable(fiche):
        try:
            annonces._verrou(fiche, timezone.now())
        except ValidationError as e:
            refus = e.messages[0]
    tous = annonces.acheteurs_en_avant_premiere(fiche)
    les_siens = annonces.acheteurs_en_avant_premiere(fiche, request.user)
    fin = annonces.fin_de_l_avant_premiere(fiche)
    return render(request, "agence/annonce.html", dict(_envoi(maison), **{
        "onglet": "dossiers", "maison": maison, "annonce": fiche, "erreur": erreur, "points": liste,
        "rappel_constat": constats.a_rappeler_avant_l_annonce(maison),
        "reste": pieces._liste(reste) if reste else "", "refus": refus, "preparation": fiche.etat == A.PREPARATION,
        "seul_l_accord_manque": reste == ["accord du vendeur"] and not annonces.avant_l_accord(fiche),
        "avant_premiere": fiche.etat == A.AVANT_PREMIERE, "en_ligne": fiche.etat == A.EN_LIGNE,
        "suspendue": fiche.etat == A.SUSPENDUE, "retiree": fiche.etat == A.RETIREE,
        "a_revoir": en_cours and annonces.a_revoir(fiche), "mandat_fini": not en_cours,
        "acheteurs": les_siens, "autres_acheteurs": len(tous) - len(les_siens),
        "avec_avant_premiere": annonces.suite_avec_avant_premiere(fiche),
        "parutions": fiche.parutions.filter(retiree_le__isnull=True).order_by("pk") if fiche.etat == A.EN_LIGNE else [],
        "a_enlever": annonces.parutions_a_enlever(maison),
        "titre_a_copier": fiche.titre, "texte_a_copier": annonces.texte_seul(fiche),
        "mentions_a_copier": "\n".join(annonces.mentions(fiche)),
        "mentions_manquantes": __import__("agence.mentions", fromlist=["x"]).manquantes(),
        "courrier": annonces.message_en_ligne(fiche, request.user),
        "photos": maison.photos.count(), "saisie": request.POST if erreur else {},
        "mise_en_ligne_le": fin, "jour_venu": not fin or bool(fiche.en_ligne_le) or timezone.localdate() >= fin}))


@reserve_a_l_agence
def annonce_photos(request, pk):
    maison, fiche = _ouvrir(request, pk)
    if fiche is None:
        raise Http404
    erreur = ""
    if request.method == "POST":
        action, brut = request.POST.get("action", ""), request.POST.get("photo", "")
        numero = int(brut) if brut.isascii() and brut.isdigit() and len(brut) < 10 else 0
        try:
            if action == "ajouter":
                ajoutees = annonces.ajouter_des_photos(maison, request.user, request.FILES.getlist("fichier"))
                if not ajoutees:
                    raise ValidationError("Ces photos sont déjà dans l’annonce.")
            elif action == "premiere":
                annonces.mettre_en_premier(maison, request.user, numero)
            elif action == "avancer":
                annonces.avancer_la_photo(maison, request.user, numero)
            elif action == "retirer":
                annonces.retirer_la_photo(maison, request.user, numero)
            else:
                raise ValidationError("Ce geste n’existe pas.")
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect("annonce_photos", maison.pk)
    photos = list(maison.photos.all())
    return render(request, "agence/annonce_photos.html", {
        "onglet": "dossiers", "maison": maison, "annonce": fiche, "erreur": erreur, "photos": photos,
        "minimum": annonces.PHOTOS_MINIMUM, "conseillees": annonces.PHOTOS_CONSEILLEES,
        "manque": max(0, annonces.PHOTOS_MINIMUM - len(photos)), "accord": annonces.accord_valable(fiche)})


@reserve_a_l_agence
def annonce_photo(request, pk, numero):
    """Une photo : servie ici seulement, après le contrôle des droits."""
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    try:
        contenu, extension, genre = annonces.ouvrir_la_photo(maison, numero)
    except FileNotFoundError:
        raise Http404
    reponse = FileResponse(contenu, content_type=genre)
    reponse["Content-Disposition"] = f'inline; filename="photo-maison-{maison.pk}-{numero}.{extension}"'
    reponse["X-Content-Type-Options"] = "nosniff"
    reponse["Cache-Control"] = "private, max-age=300"
    return reponse


@reserve_a_l_agence
def annonce_photos_zip(request, pk):
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    contenu = annonces.photos_a_joindre(maison)
    if not contenu:
        raise Http404
    Journal.objects.create(auteur=request.user, par_ia=False, action="photos téléchargées", objet=f"Maison {maison.pk}")
    reponse = HttpResponse(contenu, content_type="application/zip")
    reponse["Content-Disposition"] = f'attachment; filename="photos-maison-{maison.pk}.zip"'
    reponse["X-Content-Type-Options"] = "nosniff"
    reponse["Cache-Control"] = "private, no-store"
    return reponse


@reserve_a_l_agence
def annonce_chiffres(request, pk):
    maison, fiche = _ouvrir(request, pk)
    if fiche is None:
        raise Http404
    erreur = ""
    oui_non = lambda nom: {"oui": True, "non": False}.get(request.POST.get(nom))
    if request.method == "POST":
        try:
            annonces.noter_les_chiffres(
                maison, request.user, request.POST.get("surface", ""), request.POST.get("terrain", ""),
                request.POST.get("pieces", ""), request.POST.get("chambres", ""), request.POST.get("etat", ""),
                oui_non("debroussaillement"),
                (request.POST.get("lots", ""), request.POST.get("charges", ""), oui_non("procedure")))
            if oui_non("debroussaillement") is None and maison.debroussaillement is None:
                raise ValidationError("Enregistré. Il reste à répondre sur le débroussaillement.")
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect("annonce", maison.pk)
    p = request.POST if erreur else {}
    return render(request, "agence/annonce_chiffres.html", {
        "onglet": "dossiers", "maison": maison, "annonce": fiche, "erreur": erreur, "etats": annonces.ETATS,
        "surface": p.get("surface", maison.surface_m2 or ""), "terrain": p.get("terrain", maison.terrain_m2 or ""),
        "pieces": p.get("pieces", maison.nombre_pieces or ""), "chambres": p.get("chambres", maison.chambres or ""),
        "etat": p.get("etat", maison.etat_general),
        "debroussaillement": oui_non("debroussaillement") if erreur else maison.debroussaillement,
        "lots": p.get("lots", fiche.copro_lots or ""), "charges": p.get("charges", fiche.copro_charges or ""),
        "procedure": oui_non("procedure") if erreur else fiche.copro_procedure})


@reserve_a_l_agence
def annonce_texte(request, pk):
    maison, fiche = _ouvrir(request, pk)
    if fiche is None:
        raise Http404
    erreur = ""
    if request.method == "POST":
        try:
            annonces.ecrire(maison, request.user, request.POST.get("titre", ""), request.POST.get("texte", ""))
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect("annonce", maison.pk)
    titre = request.POST.get("titre", "") if erreur else (fiche.titre or annonces.titre_propose(maison))
    texte = request.POST.get("texte", "") if erreur else (fiche.texte or annonces.proposer_un_texte(maison))
    return render(request, "agence/annonce_texte.html", {
        "onglet": "dossiers", "maison": maison, "annonce": fiche, "erreur": erreur, "titre_annonce": titre, "texte": texte,
        "propose": not fiche.texte and not erreur, "alertes": annonces.alertes_du_texte(titre, texte, maison) if fiche.texte else [],
        "minimum": annonces.TEXTE_MINIMUM, "mentions": annonces.mentions(fiche), "accord": annonces.accord_valable(fiche)})


@reserve_a_l_agence
def annonce_apercu(request, pk):
    """L'annonce telle qu'un acheteur la verra : photos, prix, texte, étiquettes, mentions."""
    maison, fiche = _ouvrir(request, pk)
    if fiche is None:
        raise Http404
    return render(request, "agence/annonce_apercu.html", {
        "onglet": "dossiers", "maison": maison, "annonce": fiche, "photos": list(maison.photos.all()),
        "mentions": annonces.mentions(fiche)[:-1], "lettres": "ABCDEFG", "reference": annonces.reference(fiche),
        "agence_nom": Reglage.valeur_de("agence_nom", "") or "l’agence",
        "manques": [p["nom"].lower() for p in annonces.points(fiche) if not p["fait"] and p["cle"] != "accord"]})


@reserve_a_l_agence
def annonce_accord(request, pk):
    maison, fiche = _ouvrir(request, pk)
    if fiche is None:
        raise Http404
    erreur = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "envoyee":
                parti = annonces.message_d_accord(fiche, request.user)
                annonces.noter_l_envoi(fiche, request.user)
                courriers.garder(pieces.vendeurs(maison), maison, request.user, "Annonce à valider", parti)
            elif action == "accord":
                annonces.noter_l_accord(fiche, request.user, request.POST.get("comment", ""))
            else:
                raise ValidationError("Ce geste n’existe pas.")
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect("annonce_accord" if action == "envoyee" else "annonce", maison.pk)
    texte = annonces.message_d_accord(fiche, request.user)
    return render(request, "agence/annonce_accord.html", dict(_envoi(maison), **{
        "onglet": "dossiers", "maison": maison, "annonce": fiche, "erreur": erreur, "texte": texte,
        "manques": pieces._liste(annonces.avant_l_accord(fiche)) if annonces.avant_l_accord(fiche) else "",
        "accord": annonces.accord_valable(fiche), "photos": maison.photos.count(), "composition": annonces.composition(maison),
        "diffusee": fiche.etat != Annonce.Etat.PREPARATION, "mandat_fini": not annonces.mandat_en_cours(fiche),
        "sms": pieces.version_courte(maison, "l’annonce de votre maison, à valider avant sa diffusion", request.user)}))
