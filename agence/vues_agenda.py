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


def _surtitre(lundi):
    """« 21 – 27 décembre », ou « 28 décembre – 3 janvier » quand la semaine change de mois."""
    from .templatetags.affichage import MOIS
    dimanche = lundi + timedelta(days=6)

    def jour(d):
        return "1er" if d.day == 1 else str(d.day)
    if lundi.month == dimanche.month:
        return f"{jour(lundi)} – {jour(dimanche)} {MOIS[dimanche.month - 1]}"
    return f"{jour(lundi)} {MOIS[lundi.month - 1]} – {jour(dimanche)} {MOIS[dimanche.month - 1]}"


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
        "nombre": nombre, "maintenant": maintenant, "surtitre": _surtitre(lundi),
        "passes": [jour for jour in jours if jour.get("replie") and (jour["lignes"] or jour["taches"])],
        "pour_ajouter": (aujourd_hui if cette_semaine else lundi) + timedelta(days=1 if cette_semaine else 0)})


def flux_du_telephone(request, jeton):
    """Lu par le calendrier du téléphone, sans connexion : seule l'adresse secrète ouvre l'agenda de son agent."""
    from django.http import Http404, HttpResponse
    from . import calendrier
    agent = calendrier.agent_du_jeton(jeton)
    if agent is None:
        raise Http404
    reponse = HttpResponse(calendrier.flux(agent), content_type="text/calendar; charset=utf-8")
    reponse["Cache-Control"] = "private, no-store"
    reponse["X-Robots-Tag"] = "noindex"
    return reponse


@reserve_a_l_agence
def telephone(request):
    """« Faire sonner mon téléphone » : l'adresse à laquelle le calendrier du téléphone s'abonne."""
    from . import calendrier
    if request.method == "POST" and request.POST.get("action") == "changer":
        calendrier.adresse_secrete(request.user, nouvelle=True)
        messages.success(request, "Le lien a changé : l’ancien ne répond plus. Abonnez de nouveau votre téléphone.")
        return redirect("agenda_telephone")
    from django.urls import reverse
    chemin = reverse("agenda_flux", args=[calendrier.adresse_secrete(request.user)])
    return render(request, "agence/agenda_telephone.html", {
        "onglet": "agenda", "lien": request.build_absolute_uri(chemin),
        "abonnement": f"webcal://{request.get_host()}{chemin}"})


@reserve_a_l_agence
def rendez_vous(request, pk):
    """Un rendez-vous à heure fixe : le déplacer (avec ce qui est déjà prévu), ou l'annuler."""
    _propre(request)
    tache = get_object_or_404(_taches_de(request.user).filter(genre="rendez_vous"), pk=pk)
    if tache.vente_id:  # une signature chez le notaire se suit, se déplace et s'annule depuis la vente
        return redirect("vente", tache.vente_id)
    contact, erreur, avertir, annulation = tache.contact, "", False, False
    representant = courriers.represente_par(contact) if contact is not None else ""
    from .models import Personne
    from .parcours import a_lui
    etat = regles.ou_en_est_le_message(tache, utilisateur=request.user)
    a_moi = contact is not None and a_lui(Personne.objects.filter(pk=contact.pk), request.user).exists()
    a_venir = tache.pour_le >= timezone.now()
    ecrire = bool(etat.get("ecrire")) and a_venir  # on ne prépare un message que pour une personne qu'on suit et qu'on peut joindre
    saisi = request.POST.get("quand") or timezone.localtime(tache.pour_le).strftime("%Y-%m-%dT%H:%M")
    proche = regles.proche(tache)
    if request.method == "POST" and tache.faite_le:
        return redirect("rendez_vous", tache.pk)
    if request.method == "POST":
        action, par = request.POST.get("action"), request.POST.get("par", "")
        appeler = f" C’est pour très bientôt : appelez d’abord {contact}." if proche and contact is not None else ""
        try:
            if action == "annuler":
                annulation = True
                regles.annuler(tache, request.user, par)
                if representant:
                    messages.success(request, f"Rendez-vous annulé. Prévenez {representant}, qui représente {contact} : "
                                              "on ne lui écrit pas en direct.")
                    return redirect("fiche_personne", contact.pk) if a_moi else redirect("agenda")
                if ecrire and par == "agence":
                    messages.success(request, f"Rendez-vous annulé.{appeler} Le message d’excuse est prêt, "
                                              "et son rappel est dans votre liste.")
                    return redirect(f"/agence/personnes/{contact.pk}/ecrire/?modele=rendez_vous_annule")
                if ecrire:
                    messages.success(request, f"Rendez-vous annulé. Le message qui le confirme à {contact} est prêt.")
                    return redirect(f"/agence/personnes/{contact.pk}/ecrire/?modele=rendez_vous_renonce")
                if etat.get("suivie_par"):
                    messages.success(request, f"Rendez-vous annulé. {contact} est suivi par {etat['suivie_par']} : "
                                              "c’est à lui de le lui écrire.")
                    return redirect("agenda")
                messages.success(request, "Rendez-vous annulé. Il reste dans l’historique.")
                return redirect("fiche_personne", contact.pk) if a_moi else redirect("agenda")
            quand = _quand(request)
            lieu = request.POST.get("lieu")
            proches, hors = [], ""
            if quand is not None and quand >= timezone.now() and quand != tache.pour_le:
                prevu = type(tache)(personne=contact, maison=tache.maison, demande=tache.demande,
                                    lieu=(lieu if lieu is not None else tache.lieu).strip())
                proches = regles.genants(tache.responsable or request.user, quand, sauf=tache,
                                         commune=regles.commune_de(prevu))
                hors = regles.hors_horaires(quand)
            if contact is not None and quand is not None and quand >= timezone.now() and quand != tache.pour_le \
                    and par not in regles.QUI:
                raise ValidationError("Indiquez qui demande ce changement : le message ne dit pas la même chose.")
            # « Quand même » ne vaut que pour le moment qui a été averti : une autre heure avertit de nouveau.
            if (proches or hors) and request.POST.get("malgre") != request.POST.get("quand"):
                avertir = True
                raise ValidationError(regles.avertissement(proches, hors))
            avant, ou_avant = tache.pour_le, regles.lieu_de(tache)
            tache = regles.deplacer(tache, request.user, quand, par=par, lieu=lieu)
            if tache.pour_le == avant and regles.lieu_de(tache) == ou_avant:
                return redirect("agenda")
            quoi = "Rendez-vous déplacé" if tache.pour_le != avant else "Lieu changé"
            if representant:
                messages.success(request, f"{quoi}. Prévenez {representant}, qui représente {contact} : "
                                          "on ne lui écrit pas en direct.")
            elif ecrire and regles.a_redire(tache):
                messages.success(request, f"{quoi}.{appeler} Le message qui le redit à {contact} est prêt.")
                return redirect(f"/agence/personnes/{contact.pk}/ecrire/?modele=rendez_vous")
            elif etat.get("suivie_par"):
                messages.success(request, f"{quoi}. {contact} est suivi par {etat['suivie_par']} : "
                                          "c’est à lui de le lui redire.")
            else:
                messages.success(request, f"{quoi}.")
            return redirect(f"/agence/agenda/?semaine={regles.lundi_de(timezone.localdate(tache.pour_le)).isoformat()}")
        except ValidationError as non:
            erreur = " ".join(non.messages)
    lieu = regles.lieu_de(tache)
    return render(request, "agence/rendez_vous.html", {
        "onglet": "agenda", "tache": tache, "personne": contact, "erreur": erreur, "avertir": avertir, "quand": saisi,
        "annulation": annulation, "lieu": lieu, "a_moi": a_moi, "lieu_saisi": request.POST.get("lieu", lieu),
        "par": request.POST.get("par", ""), "proche": proche and not tache.faite_le, "ecrire": ecrire,
        "ce_jour": timezone.localdate(tache.pour_le) == timezone.localdate(),
        "deja": visites.deja_prevu(request.user, sauf_rendez_vous=tache),
        "message": regles.ou_en_est_le_message(tache, utilisateur=request.user),
        "hors": regles.hors_horaires(tache.pour_le) if not tache.faite_le else ""})
