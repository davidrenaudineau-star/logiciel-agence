"""Les écrans des visites et des acheteurs d'une maison."""

from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import annonces, courriers, pieces, visites
from .models import Demande, Maison, Personne, Recherche, Visite
from .parcours import QUI_ANNULE, a_lui, recevoir_demande
from .views import _entier, _propre, _quand, projet_d_achat, reserve_a_l_agence


def _vendeurs(maison):
    vendeurs = pieces.vendeurs(maison)
    return {"tel": ",".join(v.telephone.replace(" ", "") for v in vendeurs if v.telephone),
            "mel": ",".join(v.courriel for v in vendeurs if v.courriel)}


def _personne(personne):
    return {"tel": (personne.telephone or "").replace(" ", ""), "mel": personne.courriel or ""} if personne else {}


def _etape(visite, passee, visiteur, maintenant):
    """Le prochain geste avant la visite : un seul à la fois, dans l'ordre."""
    if visite.annulee_le or visite.retour_saisi_le or passee:
        return ""
    if not visite.vendeur_prevenu_le:
        return "vendeur"
    if not visite.vendeur_d_accord_le:
        return "accord"
    if visiteur is None:
        return ""
    if not visite.visiteur_prevenu_le or visites.bon_a_renvoyer(visite):
        return "visiteur"
    if not visite.confirmee_le:
        return "reponse"
    # Le vendeur apprend la confirmation et chacun a son rappel même si la reconnaissance ne s'approuve que sur place.
    if not visite.vendeur_confirme_le:
        return "vendeur_confirme"
    if visites.rappel_a_faire(visite, maintenant):
        return "rappel"
    return "" if visite.bon_de_visite_signe_le else "bon"


# Le libellé de la pastille, et s'il presse (ambre) : il ne presse que la veille ou le jour même.
ETATS = {"vendeur": "Accord du vendeur à demander", "accord": "Accord du vendeur attendu",
         "visiteur": "Visiteur à prévenir", "reponse": "Réponse du visiteur attendue",
         "bon": "Confirmée · reconnaissance à approuver", "vendeur_confirme": "Confirmée · à dire au vendeur",
         "rappel": "Confirmée · rappel à envoyer", "": "Prête"}
POINT = {"accord": "vendeur", "reponse": "visiteur", "vendeur_confirme": "", "rappel": ""}


def statut(visite, maintenant=None):
    """Le statut d'une visite à venir, en entier, pour les listes : le même mot que sur sa fiche."""
    maintenant = maintenant or timezone.now()
    if visite.annulee_le:
        return "annulée"
    if visite.retour_saisi_le:
        return "faite"
    if visite.creneau <= maintenant:
        return "retour à saisir"
    if visites.annonce_visitable(visite.maison)[1]:
        return "à annuler"
    etat = ETATS[_etape(visite, False, visite.visiteurs.order_by("pk").first(), maintenant)]
    return etat[0].lower() + etat[1:]


def geste_du_jour(visite, maintenant=None):
    """Le mot du bouton, sur la carte de la visite dans « Aujourd'hui »."""
    maintenant = maintenant or timezone.now()
    if visites.annonce_visitable(visite.maison)[1]:
        return "Annuler"
    etape = _etape(visite, visite.creneau <= maintenant, visite.visiteurs.order_by("pk").first(), maintenant)
    return {"vendeur": "Accord", "accord": "Accord", "visiteur": "Confirmer", "reponse": "Confirmer",
            "vendeur_confirme": "Prévenir", "rappel": "Rappeler", "bon": "À approuver"}.get(etape, "Préparer")


def _dit(refus):
    return " ".join(refus.messages)


def _messages_du_geste(visite, agent, geste):
    """Les messages que ce geste note comme envoyés, tels qu'ils s'affichent avant l'appui : (à qui, titre, texte)."""
    vendeurs, visiteur = pieces.vendeurs(visite.maison), visite.visiteurs.order_by("pk").first()
    le_visiteur = [visiteur] if visiteur else []
    if geste == "vendeur":
        return [(vendeurs, "Visite : le moment proposé", visites.message_au_vendeur(visite, agent))]
    if geste == "visiteur":
        return [(le_visiteur, "Visite : le rendez-vous, à approuver", visites.message_au_visiteur(visite, agent))]
    if geste == "bon_envoye":
        return [(le_visiteur, "Reconnaissance de visite", visites.message_du_bon(visite, agent))]
    if geste == "vendeur_confirme":
        return [(vendeurs, "Visite confirmée", visites.message_de_confirmation(visite, agent))]
    if geste == "rappel":
        au_vendeur, au_visiteur = visites.messages_de_rappel(visite, agent)
        return [(vendeurs, "Rappel de la veille", au_vendeur), (le_visiteur, "Rappel de la veille", au_visiteur)]
    if geste == "retour":
        return [(vendeurs, "Retour de visite", visites.message_du_retour(visite, agent))]
    if geste == "merci":
        return [(le_visiteur, "Après la visite", visites.message_de_merci(visite, agent))]
    if geste == "annulation":
        a_dire = visites.annulation_a_dire(visite)
        return [(vendeurs if qui == "vendeur" else le_visiteur, "Visite annulée",
                 visites.message_au_vendeur(visite, agent) if qui == "vendeur" else visites.message_au_visiteur(visite, agent))
                for qui in a_dire]
    return []


@reserve_a_l_agence
def visite(request, pk):
    """Une visite, du rendez-vous pris au retour donné au vendeur : chaque message, et ce qui est parti."""
    _propre(request)
    la_visite = get_object_or_404(a_lui(Visite.objects.select_related("maison"), request.user), pk=pk)
    erreur = erreur_financement = ""
    if request.method == "POST":
        try:
            if request.POST.get("action") == "consignes":
                la_visite.maison.consignes_visite = request.POST.get("consignes", "").strip()[:300]
                la_visite.maison.save(update_fields=["consignes_visite"])
                messages.success(request, "Consignes enregistrées : elles serviront à chaque visite de cette maison.")
                return redirect("visite", la_visite.pk)
            if request.POST.get("action") == "a_taire":
                la_visite.a_taire = request.POST.get("a_taire", "").strip()[:300]
                la_visite.save(update_fields=["a_taire"])
                messages.success(request, "Noté : ce point ne sera pas transmis au vendeur. L’écran du retour vous le rappellera.")
                return redirect("visite", la_visite.pk)
            if request.POST.get("action") == "financement":
                visiteur = la_visite.visiteurs.order_by("pk").first()
                if visiteur is None:
                    raise ValidationError("Cette visite n’a pas de visiteur.")
                try:
                    visites.noter_le_financement(visiteur, request.user, request.POST.get("type", ""),
                                                 request.POST.get("apport", ""), request.POST.get("justificatif", ""))
                except ValidationError:
                    erreur_financement = "oui"  # le volet se rouvre, avec ce qui a été saisi
                    raise
                messages.success(request, "Financement noté.")
                return redirect("visite", la_visite.pk)
            partis = _messages_du_geste(la_visite, request.user, request.POST.get("action", ""))
            with transaction.atomic():
                fait = visites.noter(la_visite, request.user, request.POST.get("action", ""),
                                     comment=request.POST.get("comment", ""), reponse=request.POST.get("reponse", ""),
                                     vu=request.POST.get("empreinte"))
                if fait:  # ce qui vient d'être noté comme envoyé est gardé, mot pour mot, dans l'historique
                    for personnes, titre, texte in partis:
                        courriers.garder(personnes, la_visite.maison, request.user, titre, texte)
        except ValidationError as refus:
            erreur = _dit(refus)
        else:
            if fait:
                messages.success(request, {
                    "vendeur": "Noté : le moment est proposé au vendeur. Reste son accord.",
                    "accord": "Noté : le vendeur est d’accord. Vous pouvez confirmer au visiteur.",
                    "visiteur": "Noté : le visiteur a reçu le rendez-vous et la reconnaissance de visite. Reste sa réponse.",
                    "confirmer": "Visite confirmée. Reste la reconnaissance de visite.",
                    "annulation": "Noté : l’annulation est dite.",
                    "bon_envoye": "Noté : la reconnaissance de visite est partie. Reste sa réponse.",
                    "diagnostics": "Noté : le visiteur a les diagnostics. La reconnaissance de visite le dira.",
                    "bon": "Reconnaissance de visite approuvée : elle est gardée avec sa date.",
                    "vendeur_confirme": "Noté : le vendeur sait que la visite est confirmée.",
                    "rappel": "Noté : le rappel est parti.",
                    "retour": "Noté : le vendeur a reçu le retour de la visite.",
                    "merci": "Noté : le visiteur a reçu la suite."}[request.POST["action"]])
            return redirect("visite", la_visite.pk)
    maintenant = timezone.now()
    maison, visiteur = la_visite.maison, la_visite.visiteurs.order_by("pk").first()
    passee = la_visite.creneau <= maintenant
    annonce = annonces.annonce_de(maison, creer=False)
    plus_visitable = "" if passee or la_visite.annulee_le else visites.annonce_visitable(maison)[1]
    etape = "" if plus_visitable else _etape(la_visite, passee, visiteur, maintenant)
    presse = bool(etape) and etape != "vendeur_confirme" and la_visite.creneau - maintenant <= timedelta(days=1)
    rappel_vendeur, rappel_visiteur = visites.messages_de_rappel(la_visite, request.user, maintenant)
    from .models import Financement
    return render(request, "agence/visite.html", {
        "etape": etape, "etat": (ETATS[etape], presse), "etape_point": POINT.get(etape, etape),
        "a_renvoyer": visites.bon_a_renvoyer(la_visite), "confirmation": visites.message_de_confirmation(
            la_visite, request.user, maintenant), "rappel_vendeur": rappel_vendeur, "rappel_visiteur": rappel_visiteur,
        "diagnostics": visites.diagnostics_prets(maison), "diagnostics_a_remettre": visites.diagnostics_a_remettre(la_visite),
        "empreinte": visites.empreinte(la_visite) if visiteur else "", "erreur_financement": erreur_financement, "saisie_financement": request.POST if erreur_financement else None,
        "jour_j": timezone.localdate(la_visite.creneau) <= timezone.localdate(maintenant),
        "titre_annulation": "Au vendeur : c’est noté" if la_visite.annulee_par == "vendeur" else "Au vendeur : la visite n’a pas lieu",
        "freins": pieces._liste(visites.freins_dits(la_visite)) if la_visite.freins else "", "types": Financement.Type.choices,
        "financement": visites.financement_de(visiteur) if visiteur else None, "duree": visites.DUREES.get(la_visite.duree),
        "onglet": "dossiers", "visite": la_visite, "maison": maison, "visiteur": visiteur, "erreur": erreur,
        "vendeur": (pieces.vendeurs(maison) or [None])[0], "passee": passee, "rang": visites.rang(la_visite),
        "points": visites.points(la_visite, maintenant), "projet": projet_d_achat(visiteur) if visiteur else None,
        "au_vendeur": visites.message_au_vendeur(la_visite, request.user, maintenant),
        "au_visiteur": visites.message_au_visiteur(la_visite, request.user, maintenant),
        "a_dire": visites.annulation_a_dire(la_visite),
        "bon": visites.message_du_bon(la_visite, request.user) if visiteur else "",
        "plus_visitable": plus_visitable, "visitable": not visites.annonce_visitable(maison)[1],
        "retour": visites.message_du_retour(la_visite, request.user),
        "merci": visites.message_de_merci(la_visite, request.user),
        "dossier": visites.dossier_du_visiteur(maison), "envoi_vendeur": _vendeurs(maison),
        "envoi_visiteur": _personne(visiteur), "reference": annonces.reference(annonce) if annonce else "",
        "qui_annule": QUI_ANNULE.get(la_visite.annulee_par, ""), "suite": visites.SUITES.get(la_visite.suite, "")})


@reserve_a_l_agence
def modifier_visite(request, pk):
    """Déplacer ou annuler une visite à venir (ou noter que le visiteur n'est pas venu)."""
    _propre(request)
    la_visite = get_object_or_404(a_lui(Visite.objects.select_related("maison"), request.user), pk=pk)
    if la_visite.annulee_le or la_visite.retour_saisi_le:  # un second appui, ou une page restée ouverte
        return redirect("visite", la_visite.pk)
    erreur, avertir = "", False
    maintenant = timezone.now()
    passee = la_visite.creneau <= maintenant
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "deplacer":
                quand, duree = _quand(request), _entier(request.POST.get("duree")) or la_visite.duree
                if request.POST.get("qui", "") not in visites.QUI_DEPLACE:
                    raise ValidationError("Indiquez qui demande ce report : le visiteur, le vendeur ou l’agence.")
                genants = visites.rendez_vous_genants(la_visite.maison, request.user, quand, duree,
                                                      responsable=la_visite.responsable)
                # « Quand même » ne vaut que pour le moment qui a été averti : une autre heure avertit de nouveau.
                if genants and request.POST.get("malgre") != request.POST.get("quand") and quand != la_visite.creneau:
                    avertir = True
                    raise ValidationError(visites.avertissement_d_agenda(genants))
                visites.deplacer(la_visite, request.user, quand, par=request.POST.get("qui", ""), duree=duree)
                messages.success(request, "Visite déplacée. Le nouveau moment est à redire au vendeur et au visiteur."
                                 if quand != la_visite.creneau else "Durée changée.")
            elif action == "annuler":
                visites.annuler(la_visite, request.user, request.POST.get("par", ""), request.POST.get("motif", ""))
                messages.success(request, "Visite annulée. Elle reste dans l’historique de la maison.")
            return redirect("visite", la_visite.pk)
        except ValidationError as refus:
            erreur = _dit(refus)
    saisie = request.POST if request.method == "POST" else {}
    visitable = not visites.annonce_visitable(la_visite.maison)[1]
    motifs = [{"nom": motif, "pour": " ".join(f"pour-{qui}" for qui, liste in visites.MOTIFS_PAR.items() if motif in liste)}
              for motif in visites.MOTIFS_ANNULATION if (motif == "N’est pas venu") == passee or motif == "Erreur de saisie"
              or (passee and motif in ("Empêchement", "Maison indisponible"))]
    return render(request, "agence/modifier_visite.html", {
        "visite": la_visite, "erreur": erreur, "onglet": "dossiers", "passee": passee, "avertir": avertir,
        "motifs": motifs, "visitable": visitable, "saisie": saisie,
        "par": saisie.get("par") or ("visiteur" if passee else ""), "qui": saisie.get("qui", ""),
        "motif": saisie.get("motif") if "motif" in saisie else ("N’est pas venu" if passee else ""),
        "durees": [(minutes, nom.capitalize(), minutes == (_entier(saisie.get("duree")) or la_visite.duree))
                   for minutes, nom in visites.DUREES.items()],
        "deja": visites.deja_prevu(request.user, maintenant, sauf=la_visite),
        "ancien": bool(la_visite.connu_vendeur or la_visite.connu_visiteur),
        "creneau": saisie.get("quand") or timezone.localtime(la_visite.creneau).strftime("%Y-%m-%dT%H:%M")})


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
    if demande and not a_lui(Personne.objects.filter(pk=demande.personne_id), request.user).exists():
        demande = None  # la fiche est suivie par un collègue : rien n'en sort ici
    if demande:
        personne = personne or demande.personne
        maison = maison or next((m for m in les_maisons if m.pk == demande.maison_id), None)
    maison_refusee = ""
    if maison is None and _entier(source.get("maison")):
        voulue = a_lui(Maison.objects.all(), request.user).filter(pk=_entier(source.get("maison"))).first()
        maison_refusee = visites.annonce_visitable(voulue)[1] if voulue else ""
    elif maison is None and demande and demande.maison_id:
        maison_refusee = visites.annonce_visitable(demande.maison)[1]
    erreur, saisie, avertir = "", {}, False
    if request.method == "POST":
        quand = _quand(request)
        saisie = {cle: request.POST.get(cle, "").strip()
                  for cle in ("civilite", "prenom", "nom", "telephone", "courriel", "accompagne", "derogation", "duree")}
        duree = _entier(saisie["duree"]) or None
        genants = visites.rendez_vous_genants(maison, request.user, quand, duree or 45) if maison else []
        courriel = saisie["courriel"]
        if courriel:
            from django.core.validators import validate_email
            try:
                validate_email(courriel)
            except ValidationError:
                courriel = None
        if maison is None:
            erreur = maison_refusee or "Choisissez la maison à visiter."
        elif personne is None and not (saisie["nom"] and saisie["telephone"]):
            erreur = "Choisissez la personne, ou notez son nom et son téléphone."
        elif personne is None and sum(c.isdigit() for c in saisie["telephone"]) < 9:
            erreur = "Ce téléphone paraît incomplet : sans lui, impossible de confirmer la visite."
        elif personne is None and saisie["civilite"] not in ("Madame", "Monsieur"):
            erreur = "Indiquez Madame ou Monsieur : c’est ainsi que les messages lui seront adressés."
        elif personne is None and (courriel is None or len(saisie["courriel"]) > 254):
            erreur = "Ce courriel paraît incomplet : corrigez-le, ou laissez la case vide."
        elif genants and request.POST.get("malgre") != request.POST.get("quand"):
            erreur, avertir = visites.avertissement_d_agenda(genants), True
        else:
            try:
                with transaction.atomic():  # un refus n'enregistre rien, pas même la nouvelle personne
                    recue, rattachee = demande, ""
                    if personne is None:
                        # Un téléphone déjà connu chez un collègue ne dit rien et ne rattache rien : la règle est
                        # dans recevoir_demande, qui ne regarde que les fiches que cet agent a le droit de voir.
                        recue = recevoir_demande(nom=saisie["nom"], prenom=saisie["prenom"],
                                                 telephone=saisie["telephone"], courriel=courriel or "",
                                                 canal="téléphone", objet="visite", maison=maison,
                                                 responsable=request.user, auteur=request.user)
                        trouvee = recue.personne
                        if visites._mots(trouvee.nom) != visites._mots(saisie["nom"]):
                            rattachee = f" Ce téléphone était déjà celui de {trouvee} : la visite est sur sa fiche."
                        elif not trouvee.civilite:
                            trouvee.civilite = saisie["civilite"]
                            trouvee.save(update_fields=["civilite"])
                    la_visite = visites.programmer(maison, personne or recue.personne, quand, request.user, demande=recue,
                                                   accompagne=saisie["accompagne"], derogation=saisie["derogation"],
                                                   duree=duree)
            except ValidationError as refus:
                erreur = _dit(refus)
            else:
                messages.success(request, "Visite programmée. Demandez maintenant l’accord du vendeur." + rattachee)
                return redirect("visite", la_visite.pk)
    demain = (timezone.localtime() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    rang = (visites._tenues(personne, maison).count() + 1) if personne and maison else 1
    financement = visites.financement_de(personne) if personne else None
    acheteurs = [] if personne else [l["personne"] for l in visites.acheteurs_pour(maison, request.user)
                                     if l["etat"] != "ecartee"] if maison else []
    return render(request, "agence/nouvelle_visite.html", {
        "onglet": "dossiers", "maison": maison, "personne": personne, "demande": demande, "erreur": erreur,
        "maisons": [] if maison else les_maisons, "acheteurs": acheteurs, "saisie": saisie,
        "avertir": avertir, "maison_refusee": maison_refusee, "quand": request.POST.get("quand") or demain.strftime("%Y-%m-%dT%H:%M"),
        "financement": financement,
        "rang": rang,
        "accompagne": saisie.get("accompagne") if request.method == "POST" else (personne.conjoint if personne else ""),
        "outre": rang > 1 and not (financement and financement.verifie_le), "derogations": visites.MOTIFS_DEROGATION,
        "durees": [(minutes, nom.capitalize(), minutes == (_entier(saisie.get("duree")) or (90 if rang > 1 else 45)))
                   for minutes, nom in visites.DUREES.items()],
        "deja": visites.deja_prevu(request.user),
        "lapins": a_lui(personne.visites.filter(annulee_par="visiteur", motif_annulation="N’est pas venu"),
                        request.user).order_by("-creneau")[:3] if personne else []})


def _avec_statut(visite):
    visite.statut = statut(visite)
    return visite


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
        "a_prevenir": any(l["etat"] == "a_prevenir" for l in lignes),
        "avant_premiere": bool(annonce and annonce.etat == annonce.Etat.AVANT_PREMIERE),
        "a_venir": [_avec_statut(v) for v in maison.visites.filter(creneau__gte=timezone.now(), annulee_le__isnull=True)
                    .select_related("maison").prefetch_related("visiteurs").order_by("creneau")],
        "faites": maison.visites.filter(creneau__lt=timezone.now(), annulee_le__isnull=True)
        .prefetch_related("visiteurs").order_by("-creneau")[:10]})
