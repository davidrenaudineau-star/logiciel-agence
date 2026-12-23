import re
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import constats, espace, estimer, mentions as les_mentions
from .models import (CompteRendu, Demande, Echange, Financement, Maison, Recherche, Reglage, Tache, VenteReelle,
                     Visite)
from datetime import timedelta

from .models import Personne
from django.db.models import Q

from .parcours import (a_lui, terme_si_signe_le, chercher, cocher_tache, corriger_compte_rendu, decocher_tache, demandes_sans_reponse,
                       fin_du_mandat,
                       historique, liste_du_jour, noter_appel_abouti, noter_appel_sans_reponse, rattachement,
                       recevoir_demande, saisir_retour_de_visite, sources_du_compte_rendu, statut_parlant,
                       valider_compte_rendu)
from .templatetags.affichage import JOURS, heure


def _entier(texte):
    """Un identifiant venu de l'adresse ou d'un formulaire : des chiffres ordinaires, pas trop longs. 0 sinon."""
    texte = texte or ""
    return int(texte) if texte.isascii() and texte.isdigit() and len(texte) <= 9 else 0


def sante(request):
    """Page de contrôle : répond « ok » si l’application tourne et si la base répond."""
    try:
        with connection.cursor() as curseur:
            curseur.execute("SELECT 1")
        return JsonResponse({"etat": "ok"})
    except Exception:
        return JsonResponse({"etat": "base injoignable"}, status=503)


def reserve_a_l_agence(vue):
    """L’espace agence : il faut être connecté, et être de l’agence. Un client n’y entre jamais."""

    @wraps(vue)
    @login_required
    def gardee(request, *args, **kwargs):
        if not request.user.est_de_l_agence:
            raise PermissionDenied
        return vue(request, *args, **kwargs)

    return gardee


def _taches_de(utilisateur):
    """Un négociateur ne touche qu’à ses tâches et à celles qui ne sont à personne ; le titulaire les voit toutes."""
    return a_lui(Tache.objects.select_related("demande__personne", "personne", "maison"), utilisateur)


def _accord(nombre, singulier, pluriel):
    return f"{nombre} {singulier if nombre == 1 else pluriel}"


def phrase_du_jour(liste):
    """La phrase qui résume la journée, en haut de l’écran."""
    urgent = []
    rappels = sum(1 for tache in liste["aujourd_hui"] if tache.genre == "appel")
    retours = len(liste.get("retours_a_saisir", []))
    if liste["a_valider"]:
        urgent.append(f"{len(liste['a_valider'])} à valider")
    if liste.get("comptes_rendus_a_envoyer"):
        urgent.append(_accord(len(liste["comptes_rendus_a_envoyer"]), "compte rendu à envoyer", "comptes rendus à envoyer"))
    if liste["en_retard"]:
        urgent.append(f"{len(liste['en_retard'])} en retard")
    if retours:
        urgent.append(_accord(retours, "retour de visite", "retours de visite"))
    if rappels:
        urgent.append(_accord(rappels, "rappel", "rappels"))
    prevu = len(liste["aujourd_hui"]) + len(liste["visites"])
    if urgent:
        return ", ".join(urgent) + "."
    if prevu:
        return "Rien d’urgent. " + _accord(prevu, "chose prévue", "choses prévues") + " aujourd’hui."
    return "Rien à faire pour l’instant."


@reserve_a_l_agence
def aujourd_hui(request):
    from . import chiffres, comptes_rendus
    maintenant = timezone.now()
    comptes_rendus.preparer(maintenant)  # chaque lundi, le point de la semaine écoulée attend sa relecture
    liste = liste_du_jour(request.user, maintenant)
    for cr in liste["comptes_rendus_a_envoyer"]:
        cr.en_retard = comptes_rendus.en_retard(cr, maintenant)
    # Tâches et visites du jour sur une seule ligne de temps.
    programme = [{"quand": t.pour_le, "tache": t} for t in liste["aujourd_hui"]]
    from .vues_visites import geste_du_jour, statut
    for v in liste["visites"]:  # le même mot que sur la fiche de la visite : une seule ligne par visite, le jour même
        v.statut, v.geste = statut(v, maintenant), geste_du_jour(v, maintenant)
    programme += [{"quand": v.creneau, "visite": v} for v in liste["visites"]]
    programme.sort(key=lambda ligne: ligne["quand"])
    # Juste après avoir coché : de quoi revenir en arrière.
    cochee = None
    if _entier(request.GET.get("faite")):
        cochee = _taches_de(request.user).filter(
            pk=_entier(request.GET["faite"]), faite_le__gte=maintenant - timedelta(minutes=10)).first()
    return render(request, "agence/aujourd_hui.html", {
        "onglet": "aujourd_hui", "maintenant": maintenant, "liste": liste, "programme": programme,
        "phrase": phrase_du_jour(liste), "sans_reponse": len(liste["demandes_sans_reponse"]), "cochee": cochee,
        "bloc_change_le": les_mentions.bloc_a_recoller(request.user),
        "bloc_reste": les_mentions.reste_dans_l_equipe(
            get_user_model().objects.filter(is_active=True).exclude(role="client").exclude(pk=request.user.pk))
        if request.user.role == "titulaire" else [],
        "a_surveiller": sum(a["nombre"] for a in chiffres.alertes(request.user, maintenant=maintenant)),
        "ia_resume": _ia_resume() if request.user.role == request.user.Role.TITULAIRE else "",
    })


def _retour(request, **parametres):
    cible = redirect("demandes" if request.POST.get("retour") == "demandes" else "aujourd_hui")
    if parametres:
        cible["Location"] += "?" + "&".join(f"{cle}={valeur}" for cle, valeur in parametres.items())
    return cible


@reserve_a_l_agence
@require_POST
def tache_faite(request, pk):
    tache = get_object_or_404(_taches_de(request.user), pk=pk)
    from . import ventes
    temps = {ventes.AVIS_TACHE: "compromis", ventes.AVIS_TACHE_ACTE: "acte"}.get(tache.titre)
    if temps and tache.vente_id and not tache.faite_le and not ventes.avis_note(tache.vente, temps):
        # Cette tâche se ferme par sa preuve : le mode d'envoi, la date et le numéro du recommandé.
        messages.info(request, "Notez d’abord comment le vendeur a été informé, en bas de cet écran.")
        return redirect(reverse("vente", args=[tache.vente_id]) + f"?avis={temps}#avis" + ("-acte" if temps == "acte" else ""))
    tache = cocher_tache(tache, request.user)
    from . import constats
    constats.apres_une_relance(tache)
    return _retour(request, faite=tache.pk)


@reserve_a_l_agence
@require_POST
def tache_rouverte(request, pk):
    tache = get_object_or_404(_taches_de(request.user), pk=pk)
    if tache.annulee_le:
        messages.error(request, "Ce rendez-vous a été annulé : il ne se rouvre pas. Posez-en un nouveau.")
        return _retour(request)
    if constats.sans_objet(tache):
        messages.error(request, "Cette relance n’a plus d’objet : le logiciel l’a fermée. Elle ne se rouvre pas.")
        return _retour(request)
    decocher_tache(tache, request.user)
    constats.relance_rouverte(tache, request.user)
    return _retour(request)


@reserve_a_l_agence
@require_POST
def pas_joint(request, pk):
    tache = get_object_or_404(_taches_de(request.user).filter(genre="appel", faite_le__isnull=True), pk=pk)
    noter_appel_sans_reponse(tache, request.user)
    quand = timezone.localtime(tache.pour_le)
    jour = "" if quand.date() == timezone.localdate() else f" {JOURS[quand.weekday()]}"
    messages.success(request, f"Noté : {tache.contact} n’a pas répondu. Nouveau rappel{jour} à {heure(quand)}.")
    return _retour(request)


@reserve_a_l_agence
def compte_rendu(request, pk):
    from . import comptes_rendus
    from .parcours import comptes_rendus_de
    _propre(request)
    cr = get_object_or_404(comptes_rendus_de(request.user).select_related("mandat__maison"), pk=pk)
    refus = ""
    action = request.POST.get("action", "") if request.method == "POST" else ""
    if action == "envoye":
        try:
            comptes_rendus.noter_l_envoi(cr, request.user, vu=request.POST.get("vu"),
                                         canal=request.POST.get("canal", ""))
        except ValidationError as non:
            refus = " ".join(non.messages)
        else:
            messages.success(request, "Noté : le vendeur a reçu le point de la semaine. Le texte est gardé dans l’historique.")
            return redirect("aujourd_hui")
    elif action == "rouvrir":
        try:
            comptes_rendus.rouvrir(cr, request.user)
        except ValidationError as non:
            refus = " ".join(non.messages)
        else:
            return redirect("compte_rendu", cr.pk)
    elif action == "refaire" and not cr.valide_par_id:
        cr.chiffres = {cle: valeur for cle, valeur in (cr.chiffres or {}).items() if cle not in ("repris", "base")}
        comptes_rendus.rafraichir(cr, force=True)
        messages.success(request, "Le texte repart de ce qui est enregistré aujourd’hui.")
        return redirect("compte_rendu", cr.pk)
    elif request.method == "POST" and cr.valide_par_id:
        return redirect("compte_rendu", cr.pk)  # validé : il ne se réécrit plus sans être rouvert
    elif request.method == "POST":
        if request.POST.get("corriger"):
            try:
                corriger_compte_rendu(cr, request.user, request.POST.get("texte", ""))
            except ValidationError as non:
                refus = " ".join(non.messages)
            # Demandes et vues ne sont pas encore relevées par le logiciel : l'agent met les vrais chiffres.
            chiffres = dict(cr.chiffres or {})
            for nom in ("demandes", "vues"):
                if nom in request.POST:
                    valeur = estimer.entier(request.POST[nom])
                    if valeur is None:
                        chiffres.pop(nom, None)
                    else:
                        chiffres[nom] = min(valeur, 999_999)
            if chiffres != cr.chiffres:
                chiffres["saisis"] = True
                cr.chiffres = chiffres
                cr.save(update_fields=["chiffres"])
        else:
            comptes_rendus.rafraichir(cr)  # jamais repris : il suit les faits jusqu'à la validation
        # Une alerte ne bloque pas, mais elle ne se passe pas sans le dire : l'agent coche qu'il a vérifié.
        vu = request.POST.get("vu")
        if refus:
            pass
        elif not request.POST.get("corriger") and vu is not None and vu != comptes_rendus.empreinte(cr.texte):
            # Un fait enregistré pendant la lecture a changé le texte : on ne valide que ce qui a été lu.
            refus = ("Le texte a changé pendant que vous le lisiez : un retour ou une visite vient d’être enregistré. "
                     "Relisez-le, puis validez.")
        elif sources_du_compte_rendu(cr)["alertes"] and not request.POST.get("verifie"):
            refus = "Des points restent à vérifier. Corrigez le texte, ou cochez « J’ai vérifié » pour valider."
        else:
            try:
                valider_compte_rendu(cr, request.user)
            except ValidationError as non:
                refus = " ".join(non.messages)
            else:
                messages.success(request, "Compte rendu validé. Il reste à l’envoyer au vendeur : le message est prêt.")
                return redirect("compte_rendu", cr.pk)
    else:
        comptes_rendus.rafraichir(cr)
    chiffres = [(nom, valeur) for nom, valeur in (cr.chiffres or {}).items() if nom in ("visites", "demandes", "vues")]
    a_qui, representant = comptes_rendus.destinataires(cr.mandat.maison)
    directs = [] if representant else a_qui
    sources = sources_du_compte_rendu(cr)
    return render(request, "agence/compte_rendu.html", {
        "cr": cr, "onglet": "aujourd_hui", "sources": sources, "refus": refus, "chiffres": chiffres,
        "message": (comptes_rendus.parti(cr) if cr.envoye_le else "") or (
            comptes_rendus.message(cr, request.user) if cr.valide_par_id else ""),
        "tel": ",".join(v.telephone.replace(" ", "") for v in directs if v.telephone),
        "mel": ",".join(v.courriel for v in directs if v.courriel),
        "titre_du_message": comptes_rendus.titre(cr), "en_retard": comptes_rendus.en_retard(cr),
        "a_lire": comptes_rendus._insecable(cr.texte),
        "saisie": request.POST.get("texte", "") if refus and request.POST.get("corriger") else "",
        "vu": comptes_rendus.empreinte(comptes_rendus.message(cr, request.user) if cr.valide_par_id else cr.texte),
        "a_refaire": any("repartez du texte à jour" in alerte for alerte in sources["alertes"]),
        "representant": representant, "sans_destinataire": not a_qui})


@reserve_a_l_agence
def demandes(request):
    maintenant = timezone.now()
    sans_reponse = list(demandes_sans_reponse(request.user))
    for demande in sans_reponse:
        demande.rappel = demande.taches.filter(faite_le__isnull=True).first()
        demande.en_retard = bool(demande.rappel and demande.rappel.pour_le < maintenant)
    repondues = a_lui(Demande.objects.filter(traitee_le__isnull=False), request.user)
    return render(request, "agence/demandes.html", {
        "onglet": "demandes", "maintenant": maintenant, "sans_reponse_liste": sans_reponse,
        "sans_reponse": len(sans_reponse),
        "repondues": repondues.select_related("personne").order_by("-traitee_le")[:20],
    })


class NouvelleDemande(forms.Form):
    OBJETS = [("estimation", "Estimation"), ("visite", "Visite"), ("question", "Question")]
    CANAUX = [("téléphone", "Téléphone"), ("Instagram", "Instagram"), ("recommandation", "Recommandation"),
              ("rencontre", "Rencontre"), ("courriel", "Courriel")]

    nom = forms.CharField(label="Prénom et nom", max_length=200, widget=forms.TextInput(
        attrs={"autocomplete": "off", "autocapitalize": "words"}))
    telephone = forms.CharField(label="Téléphone", max_length=30, widget=forms.TextInput(
        attrs={"type": "tel", "inputmode": "tel", "autocomplete": "off"}))
    courriel = forms.EmailField(label="Courriel", required=False, max_length=254, widget=forms.EmailInput(
        attrs={"autocomplete": "off", "inputmode": "email"}))
    objet = forms.ChoiceField(label="Sa demande", choices=OBJETS, initial="estimation", widget=forms.RadioSelect)
    adresse = forms.CharField(label="Adresse de la maison", max_length=200, required=False)
    commune = forms.CharField(label="Commune", max_length=80, required=False)
    maison = forms.ModelChoiceField(label="Maison à visiter", queryset=Maison.objects.none(), required=False,
                                    empty_label="Choisir la maison")
    canal = forms.ChoiceField(label="Arrivée par", choices=CANAUX, initial="téléphone")
    texte = forms.CharField(label="Note", required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, utilisateur=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["maison"].queryset = a_lui(Maison.objects.filter(mandats__isnull=False), utilisateur).distinct()
        self.fields["maison"].label_from_instance = lambda maison: maison.lieu

    def clean(self):
        donnees = super().clean()
        if donnees.get("objet") == "visite" and not donnees.get("maison"):
            self.add_error("maison", "Pour une visite, indiquez la maison.")
        return donnees

    def clean_telephone(self):
        telephone = self.cleaned_data["telephone"]
        if sum(c.isdigit() for c in telephone) < 9:
            raise forms.ValidationError("Ce numéro semble incomplet.")
        return telephone


@reserve_a_l_agence
def nouvelle_demande(request):
    formulaire = NouvelleDemande(request.POST or None, utilisateur=request.user)
    if request.method == "POST" and formulaire.is_valid():
        d = formulaire.cleaned_data
        prenom, _, nom = d["nom"].strip().partition(" ")
        if not nom:
            prenom, nom = "", prenom
        # Deux appuis de suite sur « Enregistrer » ne font qu'une demande.
        connue = Personne.doublons_possibles(telephone=d["telephone"])
        if Demande.objects.filter(personne__in=connue, objet=d["objet"], responsable=request.user,
                                  cree_le__gte=timezone.now() - timedelta(minutes=2)).exists():
            return redirect("aujourd_hui")
        demande = recevoir_demande(
            prenom=prenom, nom=nom.strip(), telephone=d["telephone"], courriel=d["courriel"], canal=d["canal"],
            objet=d["objet"],
            texte=d["texte"], adresse=d["adresse"], commune=d["commune"], responsable=request.user,
            maison=d["maison"] if d["objet"] == "visite" else None, auteur=request.user,
        )
        rappel = demande.taches.order_by("pour_le").first()
        quand = timezone.localtime(rappel.pour_le)
        jour = "" if quand.date() == timezone.localdate() else f" {JOURS[quand.weekday()]}"
        deja = ""
        if (demande.personne.nom, demande.personne.prenom) != (nom.strip(), prenom):
            deja = f" Ce numéro est déjà celui de {demande.personne} : la demande est rangée dans sa fiche."
        messages.success(request, f"Demande enregistrée. À rappeler{jour} avant {heure(quand)}.{deja}")
        return redirect("aujourd_hui")
    return render(request, "agence/nouvelle_demande.html", {"formulaire": formulaire, "onglet": "nouvelle_demande"})


def _visites_regles():
    from . import visites
    return visites


def _quand(request, champ="quand"):
    """Lit une date et une heure saisies sur le téléphone, à l'heure de Paris."""
    from datetime import datetime
    try:
        lu = datetime.fromisoformat(request.POST.get(champ, "")[:25])
        if not 2000 <= lu.year <= 2100 or lu.tzinfo is not None:
            return None
        quand = timezone.make_aware(lu)
        return None if quand > timezone.now() + timedelta(days=730) else quand  # au-delà, l'agenda ne le montrerait pas
    except (ValueError, TypeError, OverflowError):
        return None


@reserve_a_l_agence
def appel_abouti(request, pk):
    """« Joint » : ce qui s'est dit, et la suite."""
    _propre(request)
    tache = get_object_or_404(_taches_de(request.user).filter(genre="appel"), pk=pk)
    if tache.faite_le:  # un second appui : l'appel est déjà noté
        return _retour(request)
    erreur, avertir = "", False
    if request.method == "POST":
        suite, quand = request.POST.get("suite", "sans_suite"), _quand(request)
        from . import agenda
        proches = []
        if suite == "rendez_vous" and quand and quand >= timezone.now():
            proches = agenda.genants(tache.responsable or request.user, quand, commune=agenda.commune_de(tache))
        if suite in ("rendez_vous", "relance") and not quand:
            erreur = "Indiquez le jour et l’heure."
        elif suite == "rendez_vous" and quand < timezone.now():
            erreur = "Ce moment est déjà passé : choisissez-en un autre."
        elif suite == "rendez_vous" and (proches or agenda.hors_horaires(quand)) \
                and request.POST.get("malgre") != request.POST.get("quand"):
            # averti une fois : un second appui, à la même heure, le garde
            erreur, avertir = agenda.avertissement(proches, agenda.hors_horaires(quand)), True
        else:
            noter_appel_abouti(tache, request.user, request.POST.get("note", ""), suite, quand)
            suites = {"rendez_vous": "Rendez-vous noté", "relance": "Rappel programmé", "sans_suite": "Appel noté"}
            fin = f" {JOURS[timezone.localtime(quand).weekday()]} à {heure(quand)}" if quand and suite != "sans_suite" else ""
            messages.success(request, f"{suites.get(suite, 'Appel noté')}{fin}.")
            return _retour(request)
    demain = (timezone.localtime() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    return render(request, "agence/appel.html", {
        "tache": tache, "personne": tache.contact, "erreur": erreur, "onglet": "aujourd_hui",
        "propose": request.POST.get("quand") or demain.strftime("%Y-%m-%dT%H:%M"),
        "retour": request.POST.get("retour") or request.GET.get("retour", ""), "avertir": avertir,
        "saisie": request.POST, "deja": _visites_regles().deja_prevu(request.user)})


@reserve_a_l_agence
def retour_de_visite(request, pk):
    _propre(request)
    visite = get_object_or_404(a_lui(Visite.objects.select_related("maison"), request.user), pk=pk)
    erreur = ""
    if request.method == "POST":
        if not request.POST.get("retour", "").strip():
            erreur = "Notez au moins une phrase : c’est ce que lira le vendeur."
        elif visite.annulee_le or visite.creneau > timezone.now():
            erreur = "Le retour se saisit une fois la visite faite."
        elif request.POST.get("suite") not in ("seconde_visite", "relance", "offre", "sans_suite"):
            erreur = "Choisissez la suite : c’est ce qui sera dit au vendeur."
        elif request.POST.get("suite") in ("seconde_visite", "relance", "offre") and not _quand(request):
            erreur = "Indiquez la date du rappel, ou choisissez « Pas de suite »."
        else:
            try:
                saisir_retour_de_visite(visite, request.user, request.POST["retour"], request.POST.get("interet", ""),
                                        note_interne=request.POST.get("note_interne", ""),
                                        suite=request.POST.get("suite", ""), quand=_quand(request),
                                        avis_prix=request.POST.get("avis_prix", ""),
                                        freins=request.POST.getlist("freins"))
            except ValidationError as refus:
                erreur = " ".join(refus.messages)
            else:
                if "a_taire" in request.POST:
                    visite.a_taire = request.POST.get("a_taire", "").strip()[:300]
                    visite.save(update_fields=["a_taire"])
                messages.success(request, "Retour enregistré. Il reste à l’envoyer au vendeur : le message est prêt.")
                return redirect("visite", visite.pk)
    demain = (timezone.localtime() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    coches = request.POST.getlist("freins") if request.method == "POST" else (visite.freins or "").split(",")
    return render(request, "agence/retour_visite.html", {
        "visite": visite, "erreur": erreur, "onglet": "aujourd_hui", "propose": demain.strftime("%Y-%m-%dT%H:%M"),
        "freins": [(cle, nom, cle in coches) for cle, nom in _visites().FREINS_COURTS.items()],
        "saisie": request.POST if request.method == "POST" else (
            {"retour": visite.retour, "note_interne": visite.note_interne, "interet": visite.interet,
             "avis_prix": visite.avis_prix, "suite": visite.suite,
             "quand": timezone.localtime(visite.rappel_le).strftime("%Y-%m-%dT%H:%M") if visite.rappel_le else ""}
            if visite.retour_saisi_le else None)})


@reserve_a_l_agence
def dossiers(request):
    texte = request.GET.get("q", "")
    from .models import Personne
    vue = request.GET.get("vue", "maisons")
    maisons, personnes = [], []
    if vue == "maisons":
        maisons = list(a_lui(Maison.objects.all(), request.user).order_by("-cree_le")[:50])
        for maison in maisons:
            maison.statut = statut_parlant(maison)
            maison.prix_affiche = maison.mandats.order_by("-pk").values_list("prix", flat=True).first()
    else:
        personnes = a_lui(Personne.objects.all(), request.user)
        if vue == "vendeurs":
            personnes = personnes.filter(Q(proprietes__isnull=False) | Q(demandes__objet="estimation"))
        else:
            personnes = personnes.filter(Q(visites__isnull=False) | Q(recherches__isnull=False)
                                         | Q(demandes__objet="visite"))
        personnes = list(personnes.distinct().order_by("nom", "prenom")[:100])
    resultats = chercher(request.user, texte) if texte.strip() else None
    if resultats:
        for maison in resultats["maisons"]:
            maison.statut = statut_parlant(maison)
            maison.prix_affiche = maison.mandats.order_by("-pk").values_list("prix", flat=True).first()
    for personne in list(personnes) + (resultats["personnes"] if resultats else []):
        personne.lien = rattachement(personne, request.user)
    return render(request, "agence/dossiers.html", {
        "onglet": "dossiers", "q": texte, "resultats": resultats, "vue": vue, "maisons": maisons,
        "personnes": personnes})


def _resume_pieces(maison):
    from . import pieces
    return pieces.resume(maison)


def _resume_annonce(maison):
    from . import annonces
    return annonces.resume(maison) if annonces.mandat_de(maison) else ""


def _resume_acheteurs(maison, utilisateur):
    from . import visites
    return visites.resume(maison, utilisateur) if visites.annonce_visitable(maison)[0] else ""


def _vente_de(maison):
    from . import ventes
    vente = ventes.de_la_maison(maison)
    return {"vente": vente, "resume_vente": ventes.resume(maison)} if vente else {}


def _resume_offres(maison):
    from . import offres
    return offres.resume(maison)


def _resume_mandat(maison):
    from . import mandats
    return mandats.resume(maison)


@reserve_a_l_agence
def fiche_maison(request, pk):
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    maintenant = timezone.now()
    mandat = maison.mandats.order_by("-pk").first()
    contacts = {}
    for proprietaire in maison.proprietaires.select_related("personne"):
        contacts[proprietaire.personne_id] = (proprietaire.personne, proprietaire.get_titre_display())
    for demande in maison.demandes.select_related("personne"):
        contacts.setdefault(demande.personne_id, (demande.personne, f"Demande : {demande.objet}"))
    taches = list(_taches_de(request.user).filter(maison=maison, faite_le__isnull=True).order_by("pour_le"))
    for tache in taches:
        tache.en_retard = tache.pour_le < maintenant
    echeance = fin_du_mandat(mandat)
    return render(request, "agence/maison.html", {
        "onglet": "dossiers", "maison": maison, "mandat": mandat, "contacts": list(contacts.values()),
        "taches": taches, "maintenant": maintenant, "statut": statut_parlant(maison),
        "estimation": estimer.resume(maison),
        "resume_mandat": _resume_mandat(maison),
        "resume_pieces": _resume_pieces(maison),
        "resume_constat": (constats.resume(maison).split(" · ", 1) + [""])[:2],
        "resume_annonce": _resume_annonce(maison),
        "resume_acheteurs": _resume_acheteurs(maison, request.user),
        "resume_offres": _resume_offres(maison), **_vente_de(maison),
        "echeance": echeance, "jours_restants": (echeance - timezone.localdate()).days if echeance else None,
        "a_valider": a_lui(CompteRendu.objects.filter(valide_par__isnull=True, mandat__maison=maison),
                           request.user, "mandat__responsable"),
        "a_venir": maison.visites.filter(creneau__gte=maintenant, annulee_le__isnull=True)
        .prefetch_related("visiteurs").order_by("creneau"),
        "historique": historique(maison=maison)})


@reserve_a_l_agence
def estimation(request, pk):
    """Les ventes comparables comme preuves, puis le prix que l'agent fixe après la visite."""
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    fiche = estimer.estimation_de(maison, request.user)
    erreur, a_confirmer = "", False
    if request.method == "POST":
        action = request.POST.get("action", "")
        if fiche.remise_le:
            if action == "nouvelle":
                estimer.nouvelle_version(fiche, request.user)
            return redirect("estimation", maison.pk)
        if action == "maison":
            maison.surface_m2 = estimer.mesure(request.POST.get("surface"))
            maison.terrain_m2 = estimer.mesure(request.POST.get("terrain"))
            maison.save(update_fields=["surface_m2", "terrain_m2"])
            return redirect("estimation", maison.pk)
        if action in ("ecarter", "reprendre"):
            vente = get_object_or_404(VenteReelle, pk=request.POST.get("vente"))
            (fiche.ecartees.add if action == "ecarter" else fiche.ecartees.remove)(vente)
            return redirect(reverse("estimation", args=[maison.pk]) + f"#vente-{vente.pk}")
        if action == "confirmer":
            try:
                jour = None
                if request.POST.get("jour"):
                    from datetime import date
                    jour = date.fromisoformat(request.POST["jour"])
                estimer.remettre(fiche, request.user, jour=jour)
            except (ValidationError, ValueError) as refus:
                messages.error(request, refus.messages[0] if isinstance(refus, ValidationError) else "Date illisible.")
                return redirect("estimation", maison.pk)
            messages.success(request, "Estimation remise. Le rappel du vendeur est programmé.")
            return redirect("fiche_maison", maison.pk)
        if action not in ("enregistrer", "remettre"):
            return redirect("estimation", maison.pk)
        try:
            montants = [estimer.montant(request.POST.get(champ), nom) for champ, nom in (
                ("basse", "La fourchette basse"), ("haute", "La fourchette haute"), ("prix", "Le prix conseillé"),
                ("espere", "Le prix espéré par le vendeur"))]
            estimer.enregistrer(fiche, request.POST.get("points_forts", ""), request.POST.get("points_faibles", ""),
                                *montants, justification=request.POST.get("justification", ""))
            if action == "remettre":
                estimer.verifier(fiche)
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            if action == "remettre":
                a_confirmer = True
            else:
                messages.success(request, "Estimation enregistrée. Rien n’est encore dit au vendeur.")
                return redirect("fiche_maison", maison.pk)
    taux = fiche.preuves.get("taux") or estimer.honoraires_de(maison)
    champs = {"basse": fiche.fourchette_basse, "haute": fiche.fourchette_haute, "prix": fiche.prix_conseille,
              "espere": fiche.prix_espere}
    valeurs = {nom: request.POST.get(nom, "") if erreur else (estimer._milliers(v) if v else "")
               for nom, v in champs.items()}
    textes = {nom: request.POST.get(nom, "") if erreur else getattr(fiche, nom)
              for nom in ("points_forts", "points_faibles", "justification")}
    return render(request, "agence/estimation.html", {
        "onglet": "dossiers", "maison": maison, "fiche": fiche, "erreur": erreur, "a_confirmer": a_confirmer,
        "trouvees": None if fiche.remise_le else estimer.comparables(maison, fiche), "valeurs": valeurs,
        "textes": textes, "aujourd_hui": timezone.localdate().isoformat(), "faute_prix": "prix conseillé" in erreur.lower(), "faute_pourquoi": "dites pourquoi" in erreur, "faute_fourchette": "fourchette" in erreur.lower(),
        "taux": taux, "net": fiche.preuves.get("net") or estimer.net_vendeur(fiche.prix_conseille, taux),
        "vendeur": fiche.preuves.get("vendeur") or estimer.vendeur_de(maison),
        "precedentes": maison.estimations.filter(remise_le__isnull=False).exclude(pk=fiche.pk).order_by("-pk")})


@reserve_a_l_agence
def fiche_personne(request, pk):
    from .models import Personne
    personne = get_object_or_404(a_lui(Personne.objects.all(), request.user), pk=pk)
    maintenant = timezone.now()
    taches = list(_taches_de(request.user).filter(faite_le__isnull=True).filter(
        models_q(personne)).order_by("pour_le"))
    for tache in taches:
        tache.en_retard = tache.pour_le < maintenant
    maisons = {}
    # Une fiche sans responsable est ouverte à tous : on n'y montre que les maisons et les faits de ses propres dossiers.
    les_siennes = set(a_lui(Maison.objects.all(), request.user).values_list("pk", flat=True))
    for proprietaire in personne.proprietes.select_related("maison"):
        if proprietaire.maison_id in les_siennes:
            maisons[proprietaire.maison_id] = (proprietaire.maison, proprietaire.get_titre_display())
    for demande in personne.demandes.select_related("maison"):
        if demande.maison_id in les_siennes:
            maisons.setdefault(demande.maison_id, (demande.maison, f"Demande : {demande.objet}"))
    for visite in personne.visites.select_related("maison"):
        if visite.maison_id in les_siennes:
            maisons.setdefault(visite.maison_id, (visite.maison, "Visitée"))
    return render(request, "agence/personne.html", {
        "onglet": "dossiers", "personne": personne, "taches": taches, "maisons": list(maisons.values()),
        "espace_ouvert": bool(getattr(personne, "compte", None)) and espace.ouvert(personne.compte),
        "espace_vu_le": getattr(getattr(personne, "compte", None), "espace_vu_le", None),
        "maintenant": maintenant, "historique": historique(personne=personne, utilisateur=request.user), "projet": projet_d_achat(personne),
        "a_proposer": _visites().maisons_pour(personne, request.user),
        "messages_ok": bool(_visites().accepte_les_messages(personne)),
        "lapins": a_lui(personne.visites.filter(annulee_par="visiteur", motif_annulation="N’est pas venu"),
                        request.user).select_related("maison").order_by("-creneau")[:3],
        "visites_a_venir": a_lui(personne.visites.filter(creneau__gte=maintenant, annulee_le__isnull=True),
                                 request.user).select_related("maison").order_by("creneau"),
        "demande_de_visite": a_lui(personne.demandes.filter(objet="visite", traitee_le__isnull=True),
                                   request.user).first(),
        "retours": a_lui(personne.visites.filter(creneau__lt=maintenant, retour_saisi_le__isnull=True,
                                                 annulee_le__isnull=True), request.user).select_related("maison"),
        "role": "Propriétaire" if personne.proprietes.exists() else (
            "Acheteur" if personne.visites.exists() or personne.recherches.exists()
            or personne.demandes.filter(objet="visite").exists() else (
                "Vendeur" if personne.demandes.filter(objet="estimation").exists() else "Contact"))})


def _visites():
    from . import visites
    return visites


def models_q(personne):
    from django.db.models import Q
    return Q(personne=personne) | Q(demande__personne=personne)


class NouvelleTache(forms.Form):
    titre = forms.CharField(label="À faire", max_length=200, widget=forms.TextInput(
        attrs={"placeholder": "Rappeler le notaire…", "autocomplete": "off"}))
    dossier = forms.ModelChoiceField(label="Dossier", queryset=Maison.objects.none(), required=False,
                                     empty_label="Aucun")
    avec = forms.ModelChoiceField(label="Avec", queryset=Maison.objects.none(), required=False, empty_label="Personne")
    quand = forms.DateTimeField(label="Pour quand", widget=forms.DateTimeInput(
        attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"), input_formats=["%Y-%m-%dT%H:%M"])
    lieu = forms.CharField(label="Où", max_length=200, required=False, widget=forms.TextInput(
        attrs={"placeholder": "Sinon, l’adresse du dossier", "autocomplete": "off"}))

    def clean_quand(self):
        quand = self.cleaned_data["quand"]
        # Une faute de frappe sur l'année ne doit rien casser, ni poser un rendez-vous que l'agenda ne montrerait pas.
        if quand.year < 2000 or quand.year > 2100 or quand > timezone.now() + timedelta(days=730):
            raise forms.ValidationError("Vérifiez l’année : cette date est trop loin.")
        return quand


@reserve_a_l_agence
def nouvelle_tache(request):
    from .models import Personne
    maison = a_lui(Maison.objects.all(), request.user).filter(pk=_entier(request.GET.get("maison"))).first()
    personne = a_lui(Personne.objects.all(), request.user).filter(pk=_entier(request.GET.get("personne"))).first()
    demain = (timezone.localtime() + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    from datetime import date
    from . import agenda
    try:  # venu de l'agenda : le jour regardé est proposé, à dix heures
        jour = date.fromisoformat(request.GET.get("jour", "")[:10])
        if abs((jour - timezone.localdate()).days) <= 730:
            demain = demain.replace(year=jour.year, month=jour.month, day=jour.day, hour=10)
    except ValueError:
        pass
    genre = request.POST.get("genre", request.GET.get("genre", ""))
    vers_l_agenda = (request.POST.get("retour") or request.GET.get("retour")) == "agenda"
    avertir = False
    formulaire = NouvelleTache(request.POST or None, initial={
        "quand": demain, "titre": request.GET.get("titre", "")[:120], "lieu": agenda.lieu_propose(personne, maison)})
    formulaire.fields["dossier"].queryset = a_lui(Maison.objects.all(), request.user)
    formulaire.fields["dossier"].label_from_instance = lambda m: m.lieu
    formulaire.fields["avec"].queryset = a_lui(Personne.objects.all(), request.user).order_by("nom", "prenom")
    if genre == "rendez_vous":
        formulaire.fields["titre"].label = "Rendez-vous"
        formulaire.fields["titre"].widget.attrs["placeholder"] = "Estimation, signature du mandat…"
    proches, hors = [], ""
    valide = request.method == "POST" and formulaire.is_valid()
    passe = valide and genre == "rendez_vous" and formulaire.cleaned_data["quand"] < timezone.now()
    if valide and genre == "rendez_vous" and not passe:
        prevu = Tache(personne=personne or formulaire.cleaned_data["avec"],
                      maison=maison or formulaire.cleaned_data["dossier"], lieu=formulaire.cleaned_data["lieu"].strip())
        proches = agenda.genants(request.user, formulaire.cleaned_data["quand"], commune=agenda.commune_de(prevu))
        hors = agenda.hors_horaires(formulaire.cleaned_data["quand"])
    if passe:
        formulaire.add_error("quand", "Ce moment est déjà passé : choisissez-en un autre.")
    elif (proches or hors) and request.POST.get("malgre") != request.POST.get("quand"):
        avertir = True  # averti une fois : un second appui, à la même heure, le garde
        formulaire.add_error("quand", agenda.avertissement(proches, hors))
    elif valide:
        maison = maison or formulaire.cleaned_data["dossier"]
        personne = personne or formulaire.cleaned_data["avec"]
        rendez_vous = request.POST.get("genre") == "rendez_vous"
        lieu = formulaire.cleaned_data["lieu"].strip() if rendez_vous else ""
        if rendez_vous and not lieu:
            lieu = agenda.lieu_propose(personne, maison)
        if maison and lieu == maison.lieu:
            lieu = ""  # le lieu du dossier se relit tout seul ; sans dossier, il est figé ici et ne bouge plus seul
        pareil = {"titre": formulaire.cleaned_data["titre"], "pour_le": formulaire.cleaned_data["quand"],
                  "maison": maison, "personne": personne, "responsable": request.user,
                  "genre": "rendez_vous" if rendez_vous else ""}
        if not Tache.objects.filter(faite_le__isnull=True, **pareil).exists():  # un double appui n'en crée pas deux
            Tache.objects.create(lieu=lieu, **pareil)
        messages.success(request, "Rendez-vous ajouté." if rendez_vous else "Tâche ajoutée.")
        if vers_l_agenda:
            lundi = agenda.lundi_de(timezone.localdate(formulaire.cleaned_data["quand"]))
            return redirect(f"/agence/agenda/?semaine={lundi.isoformat()}")
        if maison:
            return redirect("fiche_maison", maison.pk)
        if personne:
            return redirect("fiche_personne", personne.pk)
        return redirect("aujourd_hui")
    return render(request, "agence/nouvelle_tache.html", {
        "formulaire": formulaire, "maison": maison, "personne": personne, "onglet": "aujourd_hui", "genre": genre,
        "avertir": avertir, "vers_l_agenda": vers_l_agenda, "deja": _visites_regles().deja_prevu(request.user)})


class FichePersonne(forms.Form):
    FINANCEMENTS = [("", "Pas encore dit")] + list(Financement.Type.choices)

    civilite = forms.ChoiceField(label="Civilité", required=False,
                                 choices=[("", "Non précisée"), ("Madame", "Madame"), ("Monsieur", "Monsieur")])
    prenom = forms.CharField(label="Prénom", max_length=80, required=False)
    nom = forms.CharField(label="Nom", max_length=120)
    telephone = forms.CharField(label="Téléphone", max_length=30, required=False,
                                widget=forms.TextInput(attrs={"type": "tel", "inputmode": "tel"}))
    telephone_2 = forms.CharField(label="Second téléphone", max_length=30, required=False,
                                  widget=forms.TextInput(attrs={"type": "tel", "inputmode": "tel"}))
    courriel = forms.EmailField(label="Courriel", required=False, max_length=254)
    conjoint = forms.CharField(label="Décide avec", max_length=120, required=False,
                               widget=forms.TextInput(attrs={"placeholder": "Conjoint, frère, sœur…"}))
    adresse = forms.CharField(label="Adresse postale", max_length=250, required=False,
                              widget=forms.Textarea(attrs={"rows": 2}))
    situation = forms.CharField(label="Logement actuel", max_length=160, required=False,
                                widget=forms.TextInput(attrs={"placeholder": "Locataire, propriétaire, bail jusqu’à…"}))
    apport = forms.CharField(label="Apport", max_length=20, required=False,
                             widget=forms.TextInput(attrs={"inputmode": "numeric"}))
    justificatif = forms.CharField(
        label="Justificatif vu", max_length=80, required=False,
        widget=forms.TextInput(attrs={"placeholder": "Accord de banque, relevé"}))
    budget = forms.CharField(label="Budget maximum", max_length=20, required=False,
                             widget=forms.TextInput(attrs={"inputmode": "numeric"}))
    financement = forms.ChoiceField(label="Financement annoncé", choices=FINANCEMENTS, required=False)
    communes = forms.CharField(label="Communes recherchées", max_length=200, required=False)
    chambres = forms.IntegerField(label="Chambres, au moins", min_value=1, max_value=12, required=False,
                                  widget=forms.TextInput(attrs={"inputmode": "numeric"}))
    surface = forms.IntegerField(label="Surface, au moins (m²)", min_value=20, max_value=2000, required=False,
                                 widget=forms.TextInput(attrs={"inputmode": "numeric"}))
    a_savoir = forms.CharField(label="Ce qui compte pour lui", max_length=300, required=False,
                               widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Plain-pied, piscine, école à pied…"}))
    messages_ok = forms.BooleanField(label="Il accepte de recevoir par SMS et courriel les maisons qui correspondent",
                                     required=False)

    def clean_budget(self):
        try:
            return estimer.montant(self.cleaned_data["budget"], "Le budget")
        except ValidationError as refus:
            raise forms.ValidationError(refus.messages[0])

    def clean_apport(self):
        try:
            return estimer.somme(self.cleaned_data["apport"], "L’apport")
        except ValidationError as refus:
            raise forms.ValidationError(refus.messages[0])

    def clean(self):
        donnees = super().clean()
        if donnees.get("justificatif") and not donnees.get("financement"):
            self.add_error("financement", "Indiquez d’abord le financement annoncé.")
        return donnees


def projet_d_achat(personne):
    """Ce que l'acheteur a dit de son projet : budget, financement annoncé (déclaré, pas encore vérifié), communes."""
    recherche = personne.recherches.order_by("-pk").first()
    financement = personne.financements.order_by("-pk").first()
    return {"recherche": recherche, "financement": financement,
            "budget": recherche.budget_max if recherche else None,
            "communes": recherche.communes if recherche else "",
            "type": financement.type if financement else "",
            "apport": financement.apport if financement else None,
            "piece": financement.piece_type if financement and financement.verifie_le else "",
            "verifie": bool(financement and financement.verifie_le)}


@reserve_a_l_agence
def modifier_personne(request, pk):
    personne = get_object_or_404(a_lui(Personne.objects.all(), request.user), pk=pk)
    projet = projet_d_achat(personne)
    simples = ("civilite", "prenom", "nom", "telephone", "telephone_2", "courriel", "conjoint", "adresse", "situation")
    initial = {champ: getattr(personne, champ) for champ in simples}
    initial.update(budget=estimer._milliers(projet["budget"]) if projet["budget"] else "",
                   financement=projet["type"], communes=projet["communes"], justificatif=projet["piece"],
                   apport=estimer._milliers(projet["apport"]) if projet["apport"] else "")
    criteres = (projet["recherche"].criteres if projet["recherche"] else None) or {}
    initial.update(chambres=criteres.get("chambres"), surface=criteres.get("surface"),
                   a_savoir=criteres.get("a_savoir", ""), messages_ok=bool(_visites().accepte_les_messages(personne)))
    formulaire = FichePersonne(request.POST or None, initial=initial)
    if request.method == "POST" and formulaire.is_valid():
        d = formulaire.cleaned_data
        for champ in simples:
            setattr(personne, champ, d[champ])
        if personne.responsable_id is None:  # la fiche revient à celui qui la travaille
            personne.responsable = request.user
        personne.save()
        voulu = {cle: d[cle] for cle in ("chambres", "surface", "a_savoir") if d[cle]}
        if d["budget"] or d["communes"] or voulu or projet["recherche"]:
            recherche = projet["recherche"] or Recherche(personne=personne, responsable=request.user)
            recherche.budget_max, recherche.communes = d["budget"], d["communes"]
            recherche.criteres = {**{cle: valeur for cle, valeur in (recherche.criteres or {}).items()
                                     if cle not in ("chambres", "surface", "a_savoir")}, **voulu}
            if d["financement"] and recherche.etat == Recherche.Etat.NOUVEAU:
                recherche.etat = Recherche.Etat.DECLARE
            recherche.save()
        financement = projet["financement"]
        if d["financement"] and d["financement"] != projet["type"]:
            financement = Financement.objects.create(personne=personne, type=d["financement"])
        if financement and d["financement"]:
            financement.apport = d["apport"]
            # Le justificatif est vu, pas gardé : on note ce que c'était, qui l'a vu et quand.
            if d["justificatif"] and d["justificatif"] != financement.piece_type:
                financement.piece_type, financement.piece_date = d["justificatif"], timezone.localdate()
                financement.verifie_par, financement.verifie_le = request.user, timezone.now()
            elif not d["justificatif"]:
                financement.piece_type, financement.verifie_par, financement.verifie_le = "", None, None
            financement.save()
        _visites().noter_l_accord(personne, request.user, d["messages_ok"])
        messages.success(request, "Fiche mise à jour.")
        return redirect("fiche_personne", personne.pk)
    return render(request, "agence/modifier_personne.html", {
        "formulaire": formulaire, "personne": personne, "onglet": "dossiers"})


@reserve_a_l_agence
def reference(request, pk):
    """Ajouter à l'estimation une vente que l'agent connaît, ou un bien à vendre en ce moment."""
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    erreur = ""
    if request.method == "POST":
        try:
            jour = None
            if request.POST.get("jour"):
                from datetime import date
                jour = date.fromisoformat(request.POST["jour"] + "-01")
            estimer.ajouter_reference(
                maison, request.user, request.POST.get("genre", ""), request.POST.get("voie", ""),
                estimer.mesure(request.POST.get("surface")), estimer.montant(request.POST.get("prix"), "Le prix"),
                estimer.mesure(request.POST.get("terrain")), jour, request.POST.get("note", ""))
        except (ValidationError, ValueError) as refus:
            erreur = refus.messages[0] if isinstance(refus, ValidationError) else "Le mois de la vente est mal écrit."
        else:
            messages.success(request, "Référence ajoutée à l’estimation.")
            return redirect(reverse("estimation", args=[maison.pk]) + "#ventes")
    return render(request, "agence/reference.html", {
        "maison": maison, "erreur": erreur, "saisie": request.POST, "onglet": "dossiers",
        "mois": timezone.localdate().strftime("%Y-%m")})


@reserve_a_l_agence
def dossier_estimation(request, pk):
    """Le dossier à montrer au vendeur, puis à lui laisser : prix, preuves, ce que la visite a montré."""
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    fiche = maison.estimations.filter(remise_le__isnull=False).order_by("-pk").first()
    brouillon = fiche is None
    if brouillon:
        fiche = estimer.estimation_de(maison, request.user)
        preuves = estimer.figer(fiche)
        taux = estimer.honoraires_de(maison)
        preuves.update(taux=str(taux), net=estimer.net_vendeur(fiche.prix_conseille, taux),
                       vendeur=str(estimer.vendeur_de(maison) or ""))
    else:
        preuves = fiche.preuves
    taux = preuves.get("taux") or 5
    agence = {cle: Reglage.valeur_de(f"agence_{cle}", "") for cle in ("nom", "siege", "carte", "telephone", "courriel")}
    import re
    agence["carte"] = re.sub(r"(?<=\d) (?=\d)", "\u00a0", agence["carte"])  # un numéro ne se coupe pas en bout de ligne
    auteur = fiche.responsable or request.user
    return render(request, "agence/dossier_estimation.html", {
        "maison": maison, "fiche": fiche, "preuves": preuves, "brouillon": brouillon, "onglet": "dossiers",
        "net_bas": estimer.net_vendeur(fiche.fourchette_basse, taux),
        "net_haut": estimer.net_vendeur(fiche.fourchette_haute, taux),
        "agence": agence, "sans_mentions": not (agence["nom"] and agence["siege"] and agence["carte"]),
        "agent": auteur.get_full_name() or auteur.username,
        "agent_telephone": auteur.telephone or agence["telephone"]})


@reserve_a_l_agence
def noter(request, pk):
    """Une note libre sur une personne : un appel passé depuis la fiche, une information apprise ailleurs."""
    from .models import Personne
    _propre(request)
    personne = get_object_or_404(a_lui(Personne.objects.all(), request.user), pk=pk)
    erreur = ""
    if request.method == "POST":
        texte = request.POST.get("note", "").strip()
        if not texte:
            erreur = "Écrivez au moins une phrase."
        else:
            Echange.objects.create(personne=personne, auteur=request.user, texte=texte,
                                   canal="téléphone" if request.POST.get("genre") == "appel" else "note")
            messages.success(request, "Note ajoutée à l’historique.")
            return redirect("fiche_personne", personne.pk)
    return render(request, "agence/noter.html", {"personne": personne, "erreur": erreur, "onglet": "dossiers"})


@reserve_a_l_agence
def ecrire(request, pk):
    """Écrire à une personne depuis sa fiche : un message courant ou libre, envoyé du téléphone, puis gardé."""
    from . import courriers
    from .models import Personne
    _propre(request)
    personne = get_object_or_404(a_lui(Personne.objects.all(), request.user), pk=pk)
    les_modeles = courriers.modeles(personne, request.user)
    cles = [cle for cle, _, _ in les_modeles]
    modele = request.POST.get("modele") or request.GET.get("modele") or "libre"
    modele = modele if modele in cles else "libre"
    texte, erreur, pret, canal = courriers.brouillon(personne, request.user, modele), "", False, ""
    if request.method == "POST":
        texte = request.POST.get("texte", "").replace("\r\n", "\n").strip()[:courriers.LONGUEUR + 200]
        action, canal = request.POST.get("action"), request.POST.get("canal", "")
        if action == "corriger":
            pass
        elif action == "envoye":
            # La maison du message : celle dont il est propriétaire, s'il n'y en a qu'une dans les dossiers de l'agent.
            siennes = list(a_lui(Maison.objects.filter(proprietaires__personne=personne), request.user).distinct()[:2])
            from . import espace_acheteur
            achete = espace_acheteur.suivi(personne)  # il vend et il achète : on ne devine pas de quoi parle le message
            try:
                courriers.noter_l_envoi(personne, request.user, texte, canal, modele,
                                        maison=siennes[0] if len(siennes) == 1 and not achete else None)
            except ValidationError as refus:
                erreur, pret = " ".join(refus.messages), True
            else:
                messages.success(request, "Noté : le message est gardé dans l’historique.")
                return redirect("fiche_personne", personne.pk)
        else:
            erreur = courriers.refus(personne, texte)
            pret = not erreur
    return render(request, "agence/ecrire.html", {
        "onglet": "dossiers", "personne": personne, "modeles": les_modeles, "modele": modele, "texte": texte,
        "erreur": erreur, "pret": pret, "canal": canal, "representant": courriers.represente_par(personne),
        "sans_relance": courriers.propositions_refusees(personne),
        "relance_le": courriers.relance_recente(personne) if personne.recherches.exists() else None, "tel": (personne.telephone or "").replace(" ", ""),
        "sujet": Reglage.valeur_de("agence_nom", "") or "Votre agence"})


def _propre(request):
    """Retire des envois l'octet nul, que la base refuse."""
    if request.method == "POST" and any("\x00" in valeur for liste in request.POST.lists() for valeur in liste[1]):
        donnees = request.POST.copy()
        for cle, valeurs in list(donnees.lists()):
            donnees.setlist(cle, [valeur.replace("\x00", "") for valeur in valeurs])
        request.POST = donnees


def _jour(texte):
    """Une date de formulaire, ou rien : 2026-12-21, 21/12/2026, 21.12.2026 ou 21122026."""
    import re
    from datetime import date
    texte = (texte or "").strip()[:12]
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", texte):
            return date.fromisoformat(texte)
        trouve = re.fullmatch(r"(\d{1,2})[/. -]?(\d{1,2})[/. -]?(\d{4})", texte)
        if trouve and (len(texte) == 8 or not texte.isdigit()):
            return date(int(trouve[3]), int(trouve[2]), int(trouve[1]))
    except ValueError:
        pass
    return None


@reserve_a_l_agence
def mandat(request, pk):
    """Ce qu'il faut avant de signer, le numéro au registre, les signatures, puis les délais."""
    _propre(request)
    from . import mandats
    from .models import Mandat
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    fiche = mandats.mandat_de(maison, request.user)
    erreur = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        numero = request.POST.get("proprietaire", "")
        chiffres = len(numero) <= 9 and numero.isascii() and numero.isdigit()
        proprietaire = maison.proprietaires.filter(pk=int(numero)).first() if chiffres else None
        ancre = f"#p-{proprietaire.pk}" if proprietaire else ""
        try:
            if action == "prix":
                mandats.fixer_le_prix(fiche, estimer.montant(request.POST.get("prix"), "Le prix du mandat"))
            elif action in ("droit", "droit_non") and proprietaire:
                mandats.noter_le_droit(fiche, proprietaire, action == "droit")
            elif action == "retirer" and proprietaire:
                nom = str(proprietaire.personne)
                mandats.retirer_proprietaire(fiche, proprietaire, request.user)
                messages.success(request, f"{nom} retiré de la liste.")
                ancre = "#t-proprios"
            elif action in ("pouvoir", "pouvoir_non") and proprietaire:
                mandats.noter_le_pouvoir(fiche, proprietaire, action == "pouvoir")
            elif action in ("remis", "remis_non"):
                mandats.noter_un_document(fiche, request.POST.get("document", ""), action == "remis")
                ancre = "#t-docs"
            elif action == "numero":
                entree = mandats.prendre_le_numero(fiche, request.user)
                messages.success(request, f"N° {entree.numero} pris au registre. Reportez-le sur chaque exemplaire.")
            elif action in ("signe", "signe_non") and proprietaire:
                jour = _jour(request.POST.get("jour"))
                if request.POST.get("jour") and not jour:
                    raise ValidationError("La date de signature n’est pas lisible.")
                mandats.noter_la_signature(fiche, proprietaire, action == "signe", jour)
            elif action in ("agence", "agence_non"):
                mandats.noter_la_signature_de_l_agence(fiche, action == "agence")
                ancre = "#t-signer"
            elif action in ("exemplaire", "exemplaire_non"):
                mandats.noter_l_exemplaire(fiche, action == "exemplaire")
                ancre = "#t-signer"
            elif action == "conclure":
                mandats.conclure(fiche, request.user, request.POST.get("lieu", ""))
                messages.success(request, "Mandat signé. La suite est programmée dans votre liste.")
            elif action == "a_suivre":
                numero_pris = fiche.numero
                mandats.mettre_a_suivre(fiche, request.user, request.POST.get("motif", ""),
                                        request.POST.get("rappel", ""))
                messages.success(request, f"Dossier mis « à suivre ». Le n° {numero_pris} reste au registre, non signé."
                                 if numero_pris else "Dossier mis « à suivre ». Rien n’est perdu.")
                return redirect("fiche_maison", maison.pk)
            elif action == "nouveau":
                mandats.nouveau_mandat(maison, request.user)
            elif action == "commencer":
                mandats.commencer_tout_de_suite(fiche, request.user)
            elif action == "retractation":
                envoyee = _jour(request.POST.get("envoyee"))
                if request.POST.get("envoyee") and not envoyee:
                    raise ValidationError("La date d’envoi n’est pas lisible.")
                mandats.noter_la_retractation(fiche, request.user, request.POST.get("motif", ""), envoyee)
                messages.success(request, "Rétractation notée. Le mandat est arrêté.")
                return redirect("fiche_maison", maison.pk)
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect(reverse("mandat", args=[maison.pk]) + ancre)
    taux = fiche.taux_honoraires
    ou = mandats.phase(fiche)
    net = estimer.net_vendeur(fiche.prix, taux)
    remise = mandats.estimation_remise(maison)
    entree = fiche.entrees_registre.filter(nature="mandat").first()
    return render(request, "agence/mandat.html", {
        "onglet": "dossiers", "maison": maison, "mandat": fiche, "erreur": erreur, "phase": ou,
        "points": mandats.points(fiche), "taux": taux, "net": net,
        "honoraires": fiche.prix - net if fiche.prix and net else None,
        "au_dessus": fiche.prix - remise.prix_conseille if (
            fiche.prix and remise and remise.prix_conseille and fiche.prix > remise.prix_conseille) else None,
        "prix": request.POST.get("prix", "") if erreur and request.POST.get("action") == "prix" else (
            estimer._milliers(fiche.prix) if fiche.prix else ""),
        "echeance": fin_du_mandat(fiche), "en_retractation": ou == "signe" and fiche.en_retractation(),
        "dernier_jour": fiche.dernier_jour_retractation if ou == "signe" else None,
        "entree": entree, "aujourd_hui": timezone.localdate(), "rappels": mandats.RAPPELS.items(),
        "terme_aujourd_hui": terme_si_signe_le(timezone.localdate()),
        "non_signe": ou == "arrete" and fiche.etat == Mandat.Etat.A_SUIVRE})


@reserve_a_l_agence
def controle_d_identite(request, pk, proprietaire):
    """Le contrôle contre le blanchiment d'un propriétaire : ce qui a été vu, et la décision de l'agent."""
    _propre(request)
    from . import identites, mandats
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    lien = get_object_or_404(maison.proprietaires.select_related("personne"), pk=proprietaire)
    fiche = mandats.mandat_de(maison, request.user)
    controle = mandats.controle_de(lien)
    questions = dict(mandats.QUESTIONS)
    if lien.titre == "societe":
        questions[mandats.QUESTION_SOCIETE[0]] = mandats.QUESTION_SOCIETE[1]
    erreur = ""
    societe, represente = lien.titre == "societe", not lien.doit_signer
    if request.method == "POST":
        try:
            mandats.valider_le_controle(
                fiche, lien, request.user, request.POST.get("piece", ""), _jour(request.POST.get("ne_le")),
                request.POST.get("ne_a", ""), {cle: bool(request.POST.get(f"q_{cle}")) for cle in questions},
                request.POST.get("risque", ""), bool(request.POST.get("gel")), request.POST.get("decision", ""),
                accepte=request.POST.get("action") != "refuser",
                signataire={"piece": request.POST.get("s_piece", ""), "ne_le": _jour(request.POST.get("s_ne_le")),
                            "ne_a": request.POST.get("s_ne_a", "")},
                beneficiaires=request.POST.get("beneficiaires", ""))
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            if request.POST.get("action") == "refuser":
                messages.success(request, f"Refus noté pour {lien.personne}. Le mandat ne peut pas être signé.")
            else:
                messages.success(request, f"Contrôle validé pour {lien.personne}.")
            return redirect(reverse("mandat", args=[maison.pk]) + f"#p-{lien.pk}")
    if erreur:
        saisie = {"piece": request.POST.get("piece", ""), "ne_le": request.POST.get("ne_le", ""),
                  "ne_a": request.POST.get("ne_a", ""), "risque": request.POST.get("risque", ""),
                  "decision": request.POST.get("decision", ""), "gel": bool(request.POST.get("gel")),
                  "oui": [cle for cle in questions if request.POST.get(f"q_{cle}")],
                  "s_piece": request.POST.get("s_piece", ""), "s_ne_le": request.POST.get("s_ne_le", ""),
                  "s_ne_a": request.POST.get("s_ne_a", ""), "beneficiaires": request.POST.get("beneficiaires", "")}
    else:
        personne = lien.personne
        saisie = {"piece": controle.piece_type if controle else "",
                  "ne_le": personne.ne_le.strftime("%d/%m/%Y") if personne.ne_le else "", "ne_a": personne.ne_a,
                  "risque": controle.niveau_risque if controle else "",
                  "decision": controle.decision if controle else "",
                  "gel": False,  # le registre se consulte à chaque contrôle : la case ne revient jamais cochée
                  "oui": [cle for cle, valeur in (controle.questions if controle else {}).items()
                          if valeur and not cle.startswith("_")]}
        details = (controle.questions if controle else {}).get("_details", {})
        connu = details.get("signataire", {})
        ne = _jour(connu.get("ne_le", ""))
        saisie.update({"s_piece": connu.get("piece", ""), "s_ne_le": ne.strftime("%d/%m/%Y") if ne else "",
                       "s_ne_a": connu.get("ne_a", ""), "beneficiaires": details.get("beneficiaires", "")})
    return render(request, "agence/controle.html", {
        "onglet": "dossiers", "maison": maison, "lien": lien, "controle": controle, "erreur": erreur,
        "copie_manque": identites.manque(controle),
        "saisie": saisie, "risques": mandats.RISQUES.items(), "pieces": mandats.PIECES.items(),
        "questions": questions.items(), "phase": mandats.phase(fiche), "societe": societe,
        "represente": represente})


@reserve_a_l_agence
def nouveau_proprietaire(request, pk):
    _propre(request)
    from . import mandats
    from .models import Proprietaire
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    fiche = mandats.mandat_de(maison, request.user)
    if mandats.phase(fiche) != "preparation":
        return redirect("mandat", maison.pk)
    connues = mandats.personnes_connues(maison, request.user)
    erreur = ""
    if request.method == "POST":
        choisie = next((p for p in connues if str(p.pk) == request.POST.get("personne", "")), None)
        try:
            lien = mandats.ajouter_proprietaire(
                fiche, request.user, request.POST.get("nom", ""), request.POST.get("prenom", ""),
                request.POST.get("telephone", ""), request.POST.get("titre", ""),
                signe=request.POST.get("signe", "oui") == "oui",
                represente_par=request.POST.get("represente_par", ""), personne=choisie)
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            messages.success(request, f"{lien.personne} ajouté à la liste.")
            return redirect(reverse("mandat", args=[maison.pk]) + f"#p-{lien.pk}")
    return render(request, "agence/proprietaire.html", {
        "onglet": "dossiers", "maison": maison, "erreur": erreur, "saisie": request.POST, "connues": connues,
        "titres": Proprietaire.Titre.choices})


@reserve_a_l_agence
def pieces(request, pk):
    """Les pièces et diagnostics d'une maison : ce qui est là, ce qui manque, et pour quand."""
    from . import pieces as dossier
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    erreur = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        from . import courriers as les_courriers
        a_garder = {"demander_au_vendeur": ("Documents à réunir", lambda: dossier.message_au_vendeur(maison, request.user)),
                    "accuse": ("Accusé de réception", lambda: dossier.accuse_de_reception(maison, request.user)),
                    "passage": ("Passage du diagnostiqueur", lambda: dossier.message_du_passage(maison, request.user)),
                    "rapports": ("Rapports des diagnostics", lambda: dossier.message_des_rapports(
                        maison, request.user, any(v.courriel for v in dossier.vendeurs(maison))))}.get(action)
        parti = (a_garder[0], a_garder[1]()) if a_garder else None  # tel qu'il s'affiche avant l'appui
        try:
            if action == "demander_au_vendeur":
                faites = dossier.demander_au_vendeur(maison, request.user)
                messages.success(request, f"{len(faites)} pièce{'s' if len(faites) > 1 else ''} notée"
                                          f"{'s' if len(faites) > 1 else ''} « demandée ». Relance dans une semaine.")
            elif action == "commander":
                brut = request.POST.get("visite_le", "").strip()
                visite = _jour(brut)
                if brut and not visite:
                    raise ValidationError("Le jour de passage n’est pas lisible : écrivez-le en chiffres, 05/01/2027.")
                heure = _heure(request.POST.get("visite_heure"))
                if request.POST.get("visite_heure", "").strip() and not heure:
                    raise ValidationError("L’heure de passage n’est pas lisible : écrivez 9 h ou 14 h 30.")
                faits = dossier.commander(maison, request.user, request.POST.get("cabinet", ""), visite, heure)
                messages.success(request, f"{len(faits)} diagnostic{'s' if len(faits) > 1 else ''} noté"
                                          f"{'s' if len(faits) > 1 else ''} « commandé{'s' if len(faits) > 1 else ''} ».")
            elif action in ("accuse", "passage", "rapports"):
                dossier.noter_le_vendeur_prevenu(maison, action)
            else:
                raise ValidationError("Ce geste n’existe pas.")
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            if parti:
                les_courriers.garder(dossier.vendeurs(maison), maison, request.user, *parti)
            return redirect("pieces", maison.pk)
    toutes = dossier.lignes(maison)
    vendeurs = dossier.vendeurs(maison)
    courriels = ",".join(v.courriel for v in vendeurs if v.courriel)
    diagnostics = [l for l in toutes if l["ligne"].groupe == "diagnostics"]
    papiers = [l for l in toutes if l["ligne"].groupe == "papiers"]
    attente = lambda groupe: len([l for l in groupe if l["manque"]])
    a_demander = any(l["ligne"].par == "vendeur" and l["etat"] in ("a_demander", "perimee") for l in toutes)
    accuse = dossier.accuse_de_reception(maison, request.user)
    # Personne à qui écrire en direct (personne protégée, société) : on écrit à son représentant.
    representant = "" if vendeurs else next(
        (lien.represente_par for lien in maison.proprietaires.order_by("pk") if lien.represente_par), "")
    # Un long message part par courriel ; le SMS dit seulement qu'il arrive.
    prevus = (
        ("accuse", "Accusé de réception", accuse, "accuse",
         "Vos documents sont bien arrivés", "", ""),
        ("rapports", "Rapports des diagnostics", dossier.message_des_rapports(maison, request.user, bool(courriels)), "rapports",
         "Les diagnostics de votre maison", "", "les rapports des diagnostics de votre maison"),
        ("passage", "Passage du diagnostiqueur", dossier.message_du_passage(maison, request.user), "passage",
         "Passage du diagnostiqueur", "", ""),
        ("demande", "Documents à réunir" if a_demander else "Rappel des documents",
         # l'accusé dit déjà ce qui manque : pas de rappel le même jour
         "" if accuse and not a_demander else dossier.message_au_vendeur(maison, request.user),
         "demander_au_vendeur" if a_demander else "",
         "Documents pour la vente de votre maison",
         "Les pièces passent à « demandé », et une relance s’ajoute à votre liste dans une semaine." if a_demander else "",
         "la liste des documents à réunir pour le notaire"))
    courriers = [{"cle": cle, "titre": titre, "texte": texte, "geste": geste, "objet": objet, "note": note,
                  "sms": dossier.version_courte(maison, court, request.user) if court and courriels else texte}
                 for cle, titre, texte, geste, objet, note, court in prevus if texte]
    refus = dossier.peut_commander(maison)
    commandes = [l["piece"] for l in diagnostics if l["etat"] == "demandee" and l["ligne"].par == "diagnostiqueur"]
    passage = next((p for p in commandes if p.visite_le), None)
    phrase = lambda noms: ", ".join(nom[0].lower() + nom[1:] for nom in noms)
    return render(request, "agence/pieces.html", {
        "onglet": "dossiers", "maison": maison, "erreur": erreur, "diagnostics": diagnostics, "papiers": papiers,
        "attente_diagnostics": attente(diagnostics), "attente_papiers": attente(papiers),
        "avant_annonce": phrase(dossier.manques(maison, "annonce")),
        "avant_compromis": phrase(dossier.manques(maison, "compromis")),
        "questions": dossier.questions_sans_reponse(maison), "refus_commande": refus,
        "a_commander": [] if refus else dossier.a_commander(maison), "commandes": commandes,
        "a_commander_noms": "" if refus else phrase(l["ligne"].nom for l in dossier.a_commander(maison)),
        "avant_commande": phrase(dossier.questions_avant_commande(maison)),
        "cabinet": next((p.cabinet for p in commandes if p.cabinet), ""),
        "commandes_noms": ", ".join(dossier.PAR_CLE[p.cle].nom.split(" (")[0] for p in commandes if p.cle in dossier.PAR_CLE),
        "visite_le": passage.visite_le.strftime("%d/%m/%Y") if passage else "",
        "visite_heure": passage.visite_heure.strftime("%H h %M").replace(" h 00", " h").lstrip("0")
        if passage and passage.visite_heure else "",
        "rapport_possible": bool(dossier.attendus_du_cabinet(maison)), "saisie": request.POST if erreur else {},
        "a_transmettre": any(l["fait"] and l["piece"].fichier for l in toutes),
        "pour_visiteur": any(l["fait"] and l["piece"].fichier and l["ligne"].cle in ("dpe", "audit", "erp") for l in toutes),
        "courriers": courriers, "telephones": ",".join(v.telephone.replace(" ", "") for v in vendeurs if v.telephone),
        "courriels": courriels, "representant": representant, "sans_destinataire": not vendeurs,
        "titulaire": request.user.role == request.user.Role.TITULAIRE})


@reserve_a_l_agence
def reglage_termites(request):
    """Les zones à termites se notent une fois pour toute l'agence. Seul le titulaire de la carte le fait."""
    from . import pieces as dossier
    if request.user.role != request.user.Role.TITULAIRE:
        raise PermissionDenied
    suite = request.GET.get("maison", "")
    connue = suite.isascii() and suite.isdigit() and len(suite) < 10 and a_lui(Maison.objects.all(), request.user).filter(pk=int(suite)).exists()
    retour = reverse("questions_maison", args=[int(suite)]) if connue else reverse("aujourd_hui")
    erreur = ""
    if request.method == "POST":
        try:
            dossier.regler_les_zones_termites(request.user, request.POST.get("zones", ""))
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            messages.success(request, "Zones à termites enregistrées pour toute l’agence.")
            return redirect(retour)
    return render(request, "agence/reglage_termites.html", {
        "onglet": "dossiers", "erreur": erreur, "retour": retour,
        "zones": request.POST.get("zones", "") if erreur else dossier.zones_termites()})


def _ia_resume():
    from . import ia
    return ia.resume()


@reserve_a_l_agence
def pilotage_ia(request):
    """Le tableau de bord de l'IA : allumée ou non, usage par usage, plafond du mois, journal. Réservé au titulaire."""
    from . import ia
    if request.user.role != request.user.Role.TITULAIRE:
        raise PermissionDenied
    erreur = ""
    if request.method == "POST":
        try:
            if request.POST.get("action") == "eteindre":
                ia.eteindre(request.user)
                messages.success(request, f"Tout est arrêté depuis {timezone.localtime():%-H h %M}. Plus rien ne part vers l’IA.")
                return redirect("pilotage_ia")
            else:
                changements = ia.regler(request.user, request.POST)
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            messages.success(request, ("Enregistré : " + " ; ".join(changements) + ".") if changements else "Rien n’a changé.")
            return redirect("pilotage_ia")
    etat = ia.etat()
    if erreur:  # ce qui venait d'être coché ou tapé reste à l'écran
        etat["allumee_saisie"] = request.POST.get("allumee") == "oui"
        for u in etat["usages"]:
            u["saisi"] = request.POST.get(f"usage_{u['usage'].cle}") == "oui"
    else:
        etat["allumee_saisie"] = etat["allumee"]
        for u in etat["usages"]:
            u["saisi"] = u["allume"]
    return render(request, "agence/pilotage_ia.html", {
        "onglet": "aujourd_hui", "erreur": erreur, "etat": etat, "journal": ia.journal(), "recents": ia.reglages_recents(),
        "saisie_plafond": request.POST.get("plafond", "") if erreur else f"{etat['plafond']:.2f}".replace(".00", "").replace(".", ","),
        "plafond_depart": ia.PLAFOND_DEPART})


@reserve_a_l_agence
def reglage_agence(request):
    """Ce que l'agence doit dire d'elle-même partout : réglé une fois, par le titulaire de la carte."""
    from . import mentions
    titulaire = request.user.role == request.user.Role.TITULAIRE
    erreur = ""
    if request.method == "POST" and request.POST.get("action") == "recolle":
        mentions.noter_le_recollage(request.user)
        messages.success(request, "C’est noté : votre signature est à jour.")
        return redirect("reglage_agence")
    if request.method == "POST":
        if not titulaire:  # chacun lit le bloc à coller dans sa messagerie ; seul le titulaire règle les mentions
            raise PermissionDenied
        avant = mentions.pied_de_courriel()
        try:
            mentions.regler(request.user, request.POST)
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            change = avant != mentions.pied_de_courriel()
            if change:
                mentions.noter_le_changement_du_bloc(request.user)
            messages.success(request, "Mentions de l’agence enregistrées." + (
                " Le bloc au pied des courriels a changé : recollez-le. Chaque agent le lit sur son écran du jour."
                if avant and change and not mentions.manquantes() else ""))
            return redirect("reglage_agence")
    valeurs = mentions.valeurs()
    return render(request, "agence/reglage_agence.html", {
        "onglet": "dossiers", "erreur": erreur, "manquantes": mentions.manquantes(), "titulaire": titulaire, "reglees_le": mentions.reglees_le(),
        "a_recoller": mentions.bloc_a_recoller(request.user),
        "equipe": mentions.a_jour(get_user_model().objects.filter(is_active=True).exclude(role="client"))
        if titulaire and not mentions.manquantes() else None,
        "pied": "\n".join(mentions.pied_de_courriel(request.user)) if mentions.lignes() else "",
        "pied_lignes": [re.sub(r"(?<=\d) (?=\d{3} ?€|€)", "\u00a0", ligne)
                        for ligne in mentions.pied_de_courriel(request.user)],
        "champs": [(cle, nom, aide, request.POST.get(cle, "") if erreur else valeurs[cle]) for cle, nom, aide in mentions.CHAMPS]})


@reserve_a_l_agence
def dossier_des_pieces(request, pk, pour):
    """Toutes les pièces reçues en un fichier à joindre : pour le notaire, ou pour un visiteur."""
    from django.http import HttpResponse
    from . import pieces as dossier
    from .models import Journal
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    if pour not in dossier.POUR:
        raise Http404
    contenu = dossier.dossier_a_transmettre(maison, pour)
    if not contenu:
        raise Http404
    Journal.objects.create(auteur=request.user, par_ia=False, action="dossier téléchargé", objet=f"Maison {maison.pk}",
                           detail="Pour le notaire" if pour == "notaire" else "Pour un visiteur")
    reponse = HttpResponse(contenu, content_type="application/zip")
    nom = "dossier-notaire" if pour == "notaire" else "diagnostics-visiteur"
    reponse["Content-Disposition"] = f'attachment; filename="{nom}-maison-{maison.pk}.zip"'
    reponse["X-Content-Type-Options"] = "nosniff"
    reponse["Cache-Control"] = "private, no-store"
    return reponse


def _heure(texte):
    """« 9 », « 9h », « 9 h 30 », « 09:30 » : une heure de rendez-vous, ou rien."""
    import re
    from datetime import time
    trouve = re.fullmatch(r"\s*(\d{1,2})\s*(?:[hH:]\s*(\d{2})?)?\s*", (texte or "")[:10])
    if not trouve or int(trouve[1]) > 23 or int(trouve[2] or 0) > 59:
        return None
    return time(int(trouve[1]), int(trouve[2] or 0))


def _saisie_dpe(request):
    return {champ: request.POST.get(champ, "") for champ in (
        "energie", "climat", "consommation", "emissions", "depense_min", "depense_max", "annee_prix", "numero")}


def _dpe_de_la_maison(maison):
    vide = lambda valeur: "" if valeur is None else str(valeur)
    return {"energie": maison.classe_energie, "climat": maison.classe_climat,
            "consommation": vide(maison.dpe_consommation), "emissions": vide(maison.dpe_emissions),
            "depense_min": vide(maison.dpe_depense_min), "depense_max": vide(maison.dpe_depense_max),
            "annee_prix": vide(maison.dpe_annee_prix), "numero": maison.dpe_numero}


@reserve_a_l_agence
def rapport_diagnostics(request, pk):
    """Le rapport du cabinet : un dépôt, une date, puis les lettres et les conclusions sur un seul écran."""
    from . import pieces as dossier
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    attendus = dossier.attendus_du_cabinet(maison)
    erreur = ""
    if request.method == "POST":
        try:
            fait_le = _jour(request.POST.get("fait_le"))
            if not fait_le:
                raise ValidationError("Indiquez la date du rapport, en chiffres : 14/03/2025.")
            contenus = {l["ligne"].cle: request.POST.get(f"resultat_{l['ligne'].cle}", "") for l in attendus
                        if request.POST.get(f"dans_{l['ligne'].cle}")}
            autre = request.POST.get("fait_le_erp", "").strip()
            if autre and not _jour(autre):
                raise ValidationError("La date de l’état des risques n’est pas lisible : 14/03/2025.")
            noms = dossier.recevoir_le_rapport(maison, request.user, request.FILES.getlist("fichier"), fait_le, contenus,
                                               _saisie_dpe(request), request.POST.get("cabinet", ""),
                                               dates={"erp": _jour(autre)} if autre else None)
            messages.success(request, f"Rapport rangé : {len(noms)} diagnostic{'s' if len(noms) > 1 else ''} "
                                      f"reçu{'s' if len(noms) > 1 else ''}.")
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect("pieces", maison.pk)
    coches = {l["ligne"].cle for l in attendus if request.POST.get(f"dans_{l['ligne'].cle}")} if erreur else \
        {l["ligne"].cle for l in attendus if l["etat"] != "a_preciser"}
    return render(request, "agence/rapport.html", {
        "onglet": "dossiers", "maison": maison, "erreur": erreur,
        "lignes": [{"ligne": l["ligne"], "coche": l["ligne"].cle in coches,
                    "resultats": list(dossier.RESULTATS.get(l["ligne"].cle, {}).items()),
                    "choisi": request.POST.get(f"resultat_{l['ligne'].cle}", "") if erreur else ""} for l in attendus],
        "avec_dpe": any(l["ligne"].cle == "dpe" for l in attendus), "lettres": dossier.LETTRES,
        "dpe": _saisie_dpe(request) if erreur else _dpe_de_la_maison(maison),
        "fait_le": request.POST.get("fait_le", "") if erreur else "",
        "fait_le_erp": request.POST.get("fait_le_erp", "") if erreur else "",
        "cabinet": request.POST.get("cabinet", "") if erreur else next(
            (l["piece"].cabinet for l in attendus if l["piece"] and l["piece"].cabinet), "")})


@reserve_a_l_agence
def piece(request, pk, cle):
    """Une pièce : la déposer, noter sa date et sa conclusion, la voir, la retirer."""
    from . import pieces as dossier
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    if cle not in dossier.PAR_CLE:
        raise Http404
    ligne = dossier.PAR_CLE[cle]
    erreur = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "retirer":
                dossier.retirer(maison, cle, request.user)
                messages.success(request, f"{ligne.nom} : pièce retirée.")
            elif action == "demander":
                dossier.demander(maison, cle, request.user)
            elif action == "retirer_feuille":
                brut = request.POST.get("feuille", "")
                dossier.retirer_une_feuille(maison, cle, int(brut) if brut.isascii() and brut.isdigit() and len(brut) < 12
                                            else 0, request.user)
                messages.success(request, "Fichier retiré.")
                return redirect("piece", maison.pk, cle)
            elif action in ("sans_objet", "avec_objet"):
                dossier.noter_sans_objet(maison, cle, action == "sans_objet", request.POST.get("note", ""))
            elif action == "recevoir":
                fait_le = _jour(request.POST.get("fait_le"))
                if request.POST.get("fait_le", "").strip() and not fait_le:
                    raise ValidationError("La date n’est pas lisible : écrivez-la en chiffres, 14/03/2025.")
                dossier.recevoir(maison, cle, request.user, request.FILES.getlist("fichier"), fait_le,
                                 request.POST.get("resultat", ""), request.POST.get("note", ""), _saisie_dpe(request))
                messages.success(request, f"{ligne.nom} : pièce enregistrée.")
            else:
                raise ValidationError("Ce geste n’existe pas.")
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect(reverse("pieces", args=[maison.pk]) + f"#l-{cle}")
    etat = next(l for l in dossier.lignes(maison) if l["ligne"].cle == cle)
    fiche = etat["piece"]
    if erreur:
        saisie = {champ: request.POST.get(champ, "") for champ in ("fait_le", "resultat", "note")}
        dpe = _saisie_dpe(request)
    else:
        saisie = {"fait_le": fiche.date_document.strftime("%d/%m/%Y") if fiche and fiche.date_document else "",
                  "resultat": fiche.resultat if fiche else "",
                  "note": fiche.note if fiche and fiche.etat == fiche.Etat.RECUE else ""}
        dpe = _dpe_de_la_maison(maison)
    refus_commande = dossier.peut_commander(maison)
    return render(request, "agence/piece.html", {
        "onglet": "dossiers", "maison": maison, "ligne": ligne, "etat": etat, "piece": fiche, "erreur": erreur,
        "feuilles": list(fiche.feuilles.all()) if fiche and fiche.pk else [],
        "saisie": saisie, "dpe": dpe, "resultats": dossier.RESULTATS.get(cle, {}).items(), "lettres": dossier.LETTRES,
        "diagnostic": ligne.groupe == "diagnostics", "refus_commande": refus_commande,
        "peut_demander": etat["etat"] in ("a_demander", "perimee") and not (
            ligne.par == "diagnostiqueur" and refus_commande),
        "ecartable": etat["ecartable"]})


@reserve_a_l_agence
def piece_fichier(request, pk, cle, numero=1):
    """Un fichier d'une pièce : servi ici seulement, après le contrôle des droits."""
    from django.http import FileResponse
    from . import pieces as dossier
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    fiche = maison.pieces.filter(cle=cle).exclude(fichier="").first()
    if fiche is None:
        raise Http404
    try:
        contenu, extension, genre = dossier.ouvrir(fiche, numero)
    except FileNotFoundError:
        raise Http404
    reponse = FileResponse(contenu, content_type=genre)
    reponse["Content-Disposition"] = f'inline; filename="{cle}-maison-{maison.pk}-{numero}.{extension}"'
    reponse["X-Content-Type-Options"] = "nosniff"
    reponse["Cache-Control"] = "private, no-store"
    return reponse


@reserve_a_l_agence
def questions_maison(request, pk):
    """Quelques questions sur la maison : elles disent quels diagnostics et quels papiers sont dus."""
    from . import pieces as dossier
    _propre(request)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=pk)
    erreur = ""
    lue = lambda champ: {"oui": True, "non": False}.get(request.POST.get(champ))
    if request.method == "POST":
        brut = request.POST.get("annee", "").strip()
        try:
            if brut and not (len(brut) == 4 and brut.isascii() and brut.isdigit()):
                raise ValidationError("L’année de construction s’écrit en quatre chiffres : 1987.")
            dossier.repondre(maison, int(brut) if brut else None, {champ: lue(champ) for champ, _, _ in dossier.QUESTIONS})
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect("pieces", maison.pk)
    questions = [(champ, nom, lue(champ) if erreur else getattr(maison, champ), qui)
                 for champ, nom, qui in dossier.QUESTIONS]
    return render(request, "agence/questions_maison.html", {
        "onglet": "dossiers", "maison": maison, "erreur": erreur,
        "annee": request.POST.get("annee", "") if erreur else (maison.annee_construction or ""),
        "au_vendeur": [q for q in questions if q[3] == "vendeur"], "a_l_agence": [q for q in questions if q[3] == "agence"],
        "zone_reglee": dossier.zone_termites_connue(maison), "zones": dossier.zones_termites(),
        "titulaire": request.user.role == request.user.Role.TITULAIRE})
