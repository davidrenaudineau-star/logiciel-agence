from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import CompteRendu, Demande, Tache
from datetime import timedelta

from .models import Personne
from .parcours import (a_lui, cocher_tache, corriger_compte_rendu, decocher_tache, demandes_sans_reponse,
                       liste_du_jour, noter_appel_sans_reponse, recevoir_demande, valider_compte_rendu)
from .templatetags.affichage import JOURS, heure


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
    return a_lui(Tache.objects.select_related("demande__personne", "maison"), utilisateur)


def _accord(nombre, singulier, pluriel):
    return f"{nombre} {singulier if nombre == 1 else pluriel}"


def phrase_du_jour(liste):
    """La phrase qui résume la journée, en haut de l’écran."""
    urgent = []
    if liste["a_valider"]:
        urgent.append(_accord(len(liste["a_valider"]), "compte rendu à valider", "comptes rendus à valider"))
    if liste["en_retard"]:
        urgent.append(_accord(len(liste["en_retard"]), "tâche en retard", "tâches en retard"))
    rappels = sum(1 for tache in liste["aujourd_hui"] if tache.demande_id)
    if rappels:
        urgent.append(_accord(rappels, "rappel à passer", "rappels à passer"))
    prevu = len(liste["aujourd_hui"]) + len(liste["visites"])
    if urgent:
        return ", ".join(urgent) + "."
    if prevu:
        return "Rien d’urgent. " + _accord(prevu, "chose prévue", "choses prévues") + " aujourd’hui."
    return "Rien à faire pour l’instant."


@reserve_a_l_agence
def aujourd_hui(request):
    maintenant = timezone.now()
    liste = liste_du_jour(request.user, maintenant)
    # Tâches et visites du jour sur une seule ligne de temps.
    programme = [{"quand": t.pour_le, "tache": t} for t in liste["aujourd_hui"]]
    programme += [{"quand": v.creneau, "visite": v} for v in liste["visites"]]
    programme.sort(key=lambda ligne: ligne["quand"])
    # Juste après avoir coché : de quoi revenir en arrière.
    cochee = None
    if request.GET.get("faite", "").isdigit():
        cochee = _taches_de(request.user).filter(
            pk=request.GET["faite"], faite_le__gte=maintenant - timedelta(minutes=10)).first()
    return render(request, "agence/aujourd_hui.html", {
        "onglet": "aujourd_hui", "maintenant": maintenant, "liste": liste, "programme": programme,
        "phrase": phrase_du_jour(liste), "sans_reponse": len(liste["demandes_sans_reponse"]), "cochee": cochee,
    })


def _retour(request, **parametres):
    cible = redirect("demandes" if request.POST.get("retour") == "demandes" else "aujourd_hui")
    if parametres:
        cible["Location"] += "?" + "&".join(f"{cle}={valeur}" for cle, valeur in parametres.items())
    return cible


@reserve_a_l_agence
@require_POST
def tache_faite(request, pk):
    tache = cocher_tache(get_object_or_404(_taches_de(request.user), pk=pk), request.user)
    return _retour(request, faite=tache.pk)


@reserve_a_l_agence
@require_POST
def tache_rouverte(request, pk):
    decocher_tache(get_object_or_404(_taches_de(request.user), pk=pk), request.user)
    return _retour(request)


@reserve_a_l_agence
@require_POST
def pas_joint(request, pk):
    tache = get_object_or_404(_taches_de(request.user).filter(demande__isnull=False, faite_le__isnull=True), pk=pk)
    noter_appel_sans_reponse(tache, request.user)
    quand = timezone.localtime(tache.pour_le)
    jour = "" if quand.date() == timezone.localdate() else f" {JOURS[quand.weekday()]}"
    messages.success(request, f"Noté : {tache.demande.personne} n’a pas répondu. Nouveau rappel{jour} à {heure(quand)}.")
    return _retour(request)


@reserve_a_l_agence
def compte_rendu(request, pk):
    visibles = a_lui(CompteRendu.objects.select_related("mandat__maison"), request.user, "mandat__responsable")
    cr = get_object_or_404(visibles, pk=pk)
    if request.method == "POST":
        if request.POST.get("corriger"):
            corriger_compte_rendu(cr, request.user, request.POST.get("texte", ""))
        valider_compte_rendu(cr, request.user)
        messages.success(request, "Compte rendu validé. L’envoi au vendeur n’est pas encore branché.")
        return redirect("aujourd_hui")
    return render(request, "agence/compte_rendu.html", {"cr": cr, "onglet": "aujourd_hui"})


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
    objet = forms.ChoiceField(label="Sa demande", choices=OBJETS, initial="estimation", widget=forms.RadioSelect)
    adresse = forms.CharField(label="Adresse de la maison", max_length=200, required=False)
    commune = forms.CharField(label="Commune", max_length=80, required=False)
    canal = forms.ChoiceField(label="Arrivée par", choices=CANAUX, initial="téléphone")
    texte = forms.CharField(label="Note", required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def clean_telephone(self):
        telephone = self.cleaned_data["telephone"]
        if sum(c.isdigit() for c in telephone) < 9:
            raise forms.ValidationError("Ce numéro semble incomplet.")
        return telephone


@reserve_a_l_agence
def nouvelle_demande(request):
    formulaire = NouvelleDemande(request.POST or None)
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
            prenom=prenom, nom=nom.strip(), telephone=d["telephone"], canal=d["canal"], objet=d["objet"],
            texte=d["texte"], adresse=d["adresse"], commune=d["commune"], responsable=request.user,
        )
        rappel = demande.taches.order_by("pour_le").first()
        quand = timezone.localtime(rappel.pour_le)
        jour = "" if quand.date() == timezone.localdate() else f" {JOURS[quand.weekday()]}"
        deja = ""
        if (demande.personne.nom, demande.personne.prenom) != (nom.strip(), prenom):
            deja = f" Ce numéro est déjà celui de {demande.personne} : la demande est rangée dans sa fiche."
        messages.success(request, f"Demande enregistrée. À rappeler{jour} avant {heure(quand)}.{deja}")
        return redirect("aujourd_hui")
    return render(request, "agence/nouvelle_demande.html", {"formulaire": formulaire, "onglet": "aujourd_hui"})
