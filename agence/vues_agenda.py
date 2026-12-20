"""Les écrans de l'agenda : la semaine, et le rendez-vous qu'on déplace ou qu'on annule."""
from datetime import date, timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import agenda as regles
from . import courriers, visites
from .views import _propre, _quand, _taches_de, reserve_a_l_agence


def _lundi(texte, aujourd_hui):
    """Le lundi demandé dans l'adresse, ou celui de cette semaine. Borné à deux ans autour d'aujourd'hui."""
    try:
        jour = date.fromisoformat((texte or "")[:10])
    except ValueError:
        jour = aujourd_hui
    if abs((jour - aujourd_hui).days) > 730:
        jour = aujourd_hui
    return regles.lundi_de(jour)


@reserve_a_l_agence
def agenda(request):
    maintenant = timezone.now()
    aujourd_hui = timezone.localdate(maintenant)
    lundi = _lundi(request.GET.get("semaine"), aujourd_hui)
    jours = regles.semaine(request.user, lundi, maintenant)
    cette_semaine = lundi == regles.lundi_de(aujourd_hui)
    if cette_semaine:  # les jours passés de la semaine en cours se replient : on regarde d'abord ce qui vient
        for jour in jours:
            jour["replie"] = jour["passe"]
    nombre = sum(len(jour["lignes"]) for jour in jours)
    return render(request, "agence/agenda.html", {
        "onglet": "agenda", "jours": jours, "lundi": lundi, "dimanche": lundi + timedelta(days=6),
        "avant": lundi - timedelta(days=7), "apres": lundi + timedelta(days=7), "cette_semaine": cette_semaine,
        "nombre": nombre, "maintenant": maintenant,
        "passes": [jour for jour in jours if jour.get("replie") and (jour["lignes"] or jour["taches"])],
        "pour_ajouter": (aujourd_hui if cette_semaine else lundi) + timedelta(days=1 if cette_semaine else 0)})


@reserve_a_l_agence
def rendez_vous(request, pk):
    """Un rendez-vous à heure fixe : le déplacer (avec ce qui est déjà prévu), ou l'annuler."""
    _propre(request)
    tache = get_object_or_404(_taches_de(request.user).filter(genre="rendez_vous"), pk=pk)
    contact, erreur, avertir = tache.contact, "", False
    saisi = request.POST.get("quand") or timezone.localtime(tache.pour_le).strftime("%Y-%m-%dT%H:%M")
    if request.method == "POST" and tache.faite_le:
        return redirect("rendez_vous", tache.pk)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "annuler":
                regles.annuler(tache, request.user, request.POST.get("par", ""))
                if contact is not None and request.POST.get("par") == "agence" and (contact.telephone or contact.courriel):
                    messages.success(request, f"Rendez-vous annulé. Prévenez {contact} : le message est prêt, "
                                              "et son rappel est dans votre liste.")
                    return redirect(f"/agence/personnes/{contact.pk}/ecrire/?modele=rendez_vous_annule")
                messages.success(request, "Rendez-vous annulé. Il reste dans l’historique.")
                return redirect("fiche_personne", contact.pk) if contact is not None else redirect("agenda")
            quand = _quand(request)
            proches = regles.genants(tache.responsable or request.user, quand, sauf=tache)
            # « Quand même » ne vaut que pour le moment qui a été averti : une autre heure avertit de nouveau.
            hors = regles.hors_horaires(quand)
            if (proches or hors) and request.POST.get("malgre") != request.POST.get("quand") and quand != tache.pour_le \
                    and quand is not None and quand >= timezone.now():
                avertir = True
                raise ValidationError(regles.avertissement(proches, hors))
            avant = tache.pour_le
            tache = regles.deplacer(tache, request.user, quand)
            if tache.pour_le == avant:
                return redirect("agenda")
            if contact is not None and (contact.telephone or contact.courriel):
                messages.success(request, f"Rendez-vous déplacé. Redites le nouveau moment à {contact} : le message est prêt.")
                return redirect(f"/agence/personnes/{contact.pk}/ecrire/?modele=rendez_vous")
            messages.success(request, "Rendez-vous déplacé.")
            return redirect(f"/agence/agenda/?semaine={regles.lundi_de(timezone.localdate(tache.pour_le)).isoformat()}")
        except ValidationError as non:
            erreur = " ".join(non.messages)
    return render(request, "agence/rendez_vous.html", {
        "onglet": "agenda", "tache": tache, "personne": contact, "erreur": erreur, "avertir": avertir, "quand": saisi,
        "deja": visites.deja_prevu(request.user), "confirme_le": regles._confirme(tache) if not tache.faite_le else None,
        "hors": regles.hors_horaires(tache.pour_le) if not tache.faite_le else ""})
