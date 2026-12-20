"""Les écrans des visites et des acheteurs d'une maison."""

from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import annonces, pieces, visites
from .models import Demande, Maison, Personne, Recherche, Visite
from .parcours import QUI_ANNULE, a_lui, recevoir_demande
from .views import _propre, _quand, projet_d_achat, reserve_a_l_agence


def _vendeurs(maison):
    vendeurs = pieces.vendeurs(maison)
    return {"tel": ",".join(v.telephone.replace(" ", "") for v in vendeurs if v.telephone),
            "mel": ",".join(v.courriel for v in vendeurs if v.courriel)}


def _personne(personne):
    return {"tel": (personne.telephone or "").replace(" ", ""), "mel": personne.courriel or ""} if personne else {}


def _entier(texte):
    """Un identifiant venu de l'adresse ou d'un formulaire : des chiffres ordinaires, pas trop longs."""
    texte = texte or ""
    return int(texte) if texte.isascii() and texte.isdigit() and len(texte) <= 9 else 0


def _etape(visite, passee, visiteur):
    """Le prochain geste avant la visite : un seul à la fois, dans l'ordre."""
    if visite.annulee_le or visite.retour_saisi_le or passee:
        return ""
    if not visite.vendeur_prevenu_le:
        return "vendeur"
    if not visite.vendeur_d_accord_le:
        return "accord"
    if visiteur is None:
        return ""
    if not visite.visiteur_prevenu_le:
        return "visiteur"
    if not visite.confirmee_le:
        return "confirmer"
    if not visite.bon_envoye_le:
        return "bon_envoye"
    return "" if visite.bon_de_visite_signe_le else "bon"


ETATS = {"vendeur": ("Accord du vendeur à demander", True), "accord": ("Accord du vendeur attendu", True),
         "visiteur": ("Visiteur à prévenir", True), "confirmer": ("Confirmation attendue", True),
         "bon_envoye": ("Confirmée", False), "bon": ("Confirmée", False), "": ("Prête", False)}


def _dit(refus):
    return " ".join(refus.messages)


@reserve_a_l_agence
def visite(request, pk):
    """Une visite, du rendez-vous pris au retour donné au vendeur : chaque message, et ce qui est parti."""
    _propre(request)
    la_visite = get_object_or_404(a_lui(Visite.objects.select_related("maison"), request.user), pk=pk)
    erreur = ""
    if request.method == "POST":
        try:
            if request.POST.get("action") == "consignes":
                la_visite.maison.consignes_visite = request.POST.get("consignes", "").strip()[:300]
                la_visite.maison.save(update_fields=["consignes_visite"])
                messages.success(request, "Consignes enregistrées : elles serviront à chaque visite de cette maison.")
                return redirect("visite", la_visite.pk)
            fait = visites.noter(la_visite, request.user, request.POST.get("action", ""),
                                 comment=request.POST.get("comment", ""), reponse=request.POST.get("reponse", ""))
        except ValidationError as refus:
            erreur = _dit(refus)
        else:
            if fait:
                messages.success(request, {
                    "vendeur": "Noté : le moment est proposé au vendeur. Reste son accord.",
                    "accord": "Noté : le vendeur est d’accord. Vous pouvez confirmer au visiteur.",
                    "visiteur": "Noté : le visiteur a reçu le rendez-vous. Reste sa confirmation.",
                    "confirmer": "Visite confirmée.", "annulation": "Noté : l’annulation est dite.",
                    "bon_envoye": "Noté : la reconnaissance de visite est partie.",
                    "bon": "Reconnaissance de visite approuvée : elle est gardée avec sa date.",
                    "retour": "Noté : le vendeur a reçu le retour de la visite.",
                    "merci": "Noté : le visiteur a reçu la suite."}[request.POST["action"]])
            return redirect("visite", la_visite.pk)
    maintenant = timezone.now()
    maison, visiteur = la_visite.maison, la_visite.visiteurs.order_by("pk").first()
    passee = la_visite.creneau <= maintenant
    annonce = annonces.annonce_de(maison, creer=False)
    etape = _etape(la_visite, passee, visiteur)
    return render(request, "agence/visite.html", {
        "etape": etape, "etat": ETATS[etape],
        "etape_point": {"accord": "vendeur", "confirmer": "visiteur", "bon_envoye": "bon"}.get(etape, etape),
        "onglet": "dossiers", "visite": la_visite, "maison": maison, "visiteur": visiteur, "erreur": erreur,
        "vendeur": (pieces.vendeurs(maison) or [None])[0], "passee": passee, "rang": visites.rang(la_visite),
        "points": visites.points(la_visite, maintenant), "projet": projet_d_achat(visiteur) if visiteur else None,
        "au_vendeur": visites.message_au_vendeur(la_visite, request.user, maintenant),
        "au_visiteur": visites.message_au_visiteur(la_visite, request.user, maintenant),
        "a_dire": visites.annulation_a_dire(la_visite),
        "bon": visites.message_du_bon(la_visite, request.user) if visiteur else "",
        "plus_visitable": "" if passee or la_visite.annulee_le else visites.annonce_visitable(maison)[1],
        "retour": visites.message_du_retour(la_visite, request.user),
        "merci": visites.message_de_merci(la_visite, request.user),
        "dossier": visites.dossier_du_visiteur(maison), "envoi_vendeur": _vendeurs(maison),
        "envoi_visiteur": _personne(visiteur), "reference": annonces.reference(annonce) if annonce else "",
        "qui_annule": QUI_ANNULE.get(la_visite.annulee_par, ""), "suite": visites.SUITES.get(la_visite.suite, "")})


@reserve_a_l_agence
def modifier_visite(request, pk):
    """Déplacer ou annuler une visite à venir (ou noter que le visiteur n'est pas venu)."""
    _propre(request)
    la_visite = get_object_or_404(a_lui(Visite.objects.select_related("maison"), request.user).filter(
        annulee_le__isnull=True, retour_saisi_le__isnull=True), pk=pk)
    erreur = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "deplacer":
                visites.deplacer(la_visite, request.user, _quand(request))
                messages.success(request, "Visite déplacée. Le nouveau moment est à redire au vendeur et au visiteur.")
            elif action == "annuler":
                visites.annuler(la_visite, request.user, request.POST.get("par", ""), request.POST.get("motif", ""))
                messages.success(request, "Visite annulée. Elle reste dans l’historique de la maison.")
            return redirect("visite", la_visite.pk)
        except ValidationError as refus:
            erreur = _dit(refus)
    return render(request, "agence/modifier_visite.html", {
        "visite": la_visite, "erreur": erreur, "onglet": "dossiers", "passee": la_visite.creneau <= timezone.now(),
        "motifs": [m for m in visites.MOTIFS_ANNULATION
                   if (m == "N’est pas venu") == (la_visite.creneau <= timezone.now()) or m == "Erreur de saisie"],
        "creneau": timezone.localtime(la_visite.creneau).strftime("%Y-%m-%dT%H:%M")})


@reserve_a_l_agence
def nouvelle_visite(request):
    """Programmer une visite : une maison qui se visite, une personne, un moment."""
    _propre(request)
    source = request.POST if request.method == "POST" else request.GET
    les_maisons = visites.maisons_visitables(request.user)
    maison = next((m for m in les_maisons if str(m.pk) == source.get("maison", "")), None)
    personne = a_lui(Personne.objects.all(), request.user).filter(pk=_entier(source.get("personne"))).first()
    demande = a_lui(Demande.objects.filter(objet="visite", traitee_le__isnull=True), request.user).filter(
        pk=_entier(source.get("demande"))).select_related("personne", "maison").first()
    if demande:
        personne = personne or demande.personne
        maison = maison or next((m for m in les_maisons if m.pk == demande.maison_id), None)
    maison_refusee = ""
    if maison is None and _entier(source.get("maison")):
        voulue = a_lui(Maison.objects.all(), request.user).filter(pk=_entier(source.get("maison"))).first()
        maison_refusee = visites.annonce_visitable(voulue)[1] if voulue else ""
    elif maison is None and demande and demande.maison_id:
        maison_refusee = visites.annonce_visitable(demande.maison)[1]
    erreur, saisie = "", {}
    if request.method == "POST":
        quand = _quand(request)
        saisie = {cle: request.POST.get(cle, "").strip()
                  for cle in ("civilite", "prenom", "nom", "telephone", "accompagne", "derogation")}
        if maison is None:
            erreur = maison_refusee or "Choisissez la maison à visiter."
        elif personne is None and not (saisie["nom"] and saisie["telephone"]):
            erreur = "Choisissez la personne, ou notez son nom et son téléphone."
        elif personne is None and saisie["civilite"] not in ("Madame", "Monsieur"):
            erreur = "Indiquez Madame ou Monsieur : c’est ainsi que les messages lui seront adressés."
        else:
            try:
                with transaction.atomic():  # un refus n'enregistre rien, pas même la nouvelle personne
                    recue, rattachee = demande, ""
                    if personne is None:
                        recue = recevoir_demande(nom=saisie["nom"][:120], prenom=saisie["prenom"][:80],
                                                   telephone=saisie["telephone"][:30], canal="téléphone",
                                                   objet="visite", maison=maison, responsable=request.user)
                        trouvee = recue.personne
                        if not a_lui(Personne.objects.filter(pk=trouvee.pk), request.user).exists():
                            raise ValidationError("Ce téléphone est déjà celui d’une personne suivie par un collègue : "
                                                  "voyez avec lui avant de programmer la visite.")
                        if visites._mots(trouvee.nom) != visites._mots(saisie["nom"]):
                            rattachee = f" Ce téléphone était déjà celui de {trouvee} : la visite est sur sa fiche."
                        elif not trouvee.civilite:
                            trouvee.civilite = saisie["civilite"]
                            trouvee.save(update_fields=["civilite"])
                    la_visite = visites.programmer(maison, personne or recue.personne, quand, request.user, demande=recue,
                                                   accompagne=saisie["accompagne"], derogation=saisie["derogation"])
            except ValidationError as refus:
                erreur = _dit(refus)
            else:
                messages.success(request, "Visite programmée. Demandez maintenant l’accord du vendeur." + rattachee)
                return redirect("visite", la_visite.pk)
    demain = (timezone.localtime() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    acheteurs = [] if personne else [l["personne"] for l in visites.acheteurs_pour(maison, request.user)
                                     if l["etat"] != "ecartee"] if maison else []
    return render(request, "agence/nouvelle_visite.html", {
        "onglet": "dossiers", "maison": maison, "personne": personne, "demande": demande, "erreur": erreur,
        "maisons": [] if maison else les_maisons, "acheteurs": acheteurs, "saisie": saisie,
        "maison_refusee": maison_refusee, "quand": request.POST.get("quand") or demain.strftime("%Y-%m-%dT%H:%M"),
        "financement": visites.financement_de(personne) if personne else None,
        "rang": (visites._tenues(personne, maison).count() + 1) if personne and maison else 1,
        "accompagne": saisie.get("accompagne") if request.method == "POST" else (personne.conjoint if personne else ""),
        "outre": "justificatif" in erreur or bool(saisie.get("derogation"))})


@reserve_a_l_agence
def acheteurs(request, pk):
    """Les acheteurs inscrits pour qui cette maison est possible : qui prévenir, qui a visité, qui a dit non."""
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    annonce, raison = visites.annonce_visitable(maison)
    erreur, ouvert = "", request.GET.get("ouvert", "")
    if request.method == "POST":
        recherche = a_lui(Recherche.objects.all(), request.user, "personne__responsable").filter(
            pk=_entier(request.POST.get("recherche"))).first()
        action = request.POST.get("action", "")
        if recherche is None:
            return redirect("acheteurs", maison.pk)
        ouvert = str(recherche.pk)
        try:
            if action in ("propose", "appele"):
                visites.noter_la_proposition(maison, recherche, request.user,
                                             canal="appel" if action == "appele" else "message")
                messages.success(request, f"Noté : la maison a été proposée à {recherche.personne}.")
            elif action == "stop":
                visites.noter_l_accord(recherche.personne, request.user, False)
                messages.success(request, f"Noté : {recherche.personne} ne reçoit plus de message. Vous pouvez l’appeler.")
            elif action == "ecarter":
                visites.ecarter(maison, recherche, request.user, request.POST.get("motif", ""))
                messages.success(request, f"Noté : cette maison n’est pas pour {recherche.personne}.")
            return redirect("acheteurs", maison.pk)
        except ValidationError as refus:
            erreur = _dit(refus)
    lignes = visites.acheteurs_pour(maison, request.user) if annonce else []
    for ligne in lignes:
        ligne["texte"] = visites.message_de_proposition(maison, ligne["personne"], request.user)
        ligne["envoi"] = _personne(ligne["personne"])
        ligne["ouvert"] = str(ligne["recherche"].pk) == ouvert
    return render(request, "agence/acheteurs.html", {
        "onglet": "dossiers", "maison": maison, "annonce": annonce, "raison": raison, "lignes": lignes,
        "erreur": erreur, "motifs": visites.MOTIFS_ECART,
        "avant_premiere": bool(annonce and annonce.etat == annonce.Etat.AVANT_PREMIERE),
        "a_venir": maison.visites.filter(creneau__gte=timezone.now(), annulee_le__isnull=True)
        .prefetch_related("visiteurs").order_by("creneau"),
        "faites": maison.visites.filter(creneau__lt=timezone.now(), annulee_le__isnull=True)
        .prefetch_related("visiteurs").order_by("-creneau")[:10]})
