"""L'écran d'une vente, de l'offre acceptée à l'acte."""

from datetime import datetime

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import identites, mandats, offres, pieces, ventes
from .models import Maison, Vente
from .parcours import a_lui
from .views import _jour, _propre, reserve_a_l_agence
from .vues_visites import _personne, _vendeurs

CHAMPS = ("vendeur", "acheteur", "meme", "quand", "lieu", "signe_le", "notifie_le", "pret_avant", "acte_avant",
          "obtenu_le", "comment", "acte_le", "pourquoi", "par", "tous", "piece", "ne_le", "ne_a", "risque", "gel",
          "decision", "vendeur_tel", "vendeur_mel", "acheteur_tel", "acheteur_mel", "second", "motif")


def _moment(texte):
    try:
        return timezone.make_aware(datetime.fromisoformat(texte))
    except (ValueError, TypeError):
        return None


def _perimes(maison, jour):
    noms = [nom[0].lower() + nom[1:] for nom in ventes.perimes_le(maison, jour)]
    if not noms:
        return ""
    un = len(noms) == 1
    return (f"Le {ventes._jour(jour)}, {'ce diagnostic ne sera plus valable' if un else 'ces diagnostics ne seront plus valables'}"
            f"\u00a0: {pieces._liste(noms)}. À faire refaire avant la signature.")


@reserve_a_l_agence
def vente(request, pk):
    """Une vente : son fil, et le seul geste qui attend."""
    _propre(request)
    fiche = get_object_or_404(Vente.objects.select_related("offre__acheteur", "mandat__maison"), pk=pk)
    maison = get_object_or_404(a_lui(Maison.objects.all(), request.user), pk=fiche.mandat.maison_id)
    maintenant = timezone.now()
    erreur, saisie = "", {}
    if request.method == "POST":
        action = request.POST.get("action", "")
        saisie = {cle: request.POST.get(cle, "").strip() for cle in CHAMPS}
        saisie["oui"] = [cle for cle in ventes.QUESTIONS if request.POST.get(f"q_{cle}")]
        try:
            if action in ("avis", "avis_corriger"):
                if request.POST.get("avis_le", "").strip() and not _jour(request.POST.get("avis_le", "").strip()):
                    raise ValidationError("La date d’envoi n’est pas lisible : écrivez-la comme 21/12/2026.")
                ventes.noter_l_avis(fiche, request.user, request.POST.get("avis", ""),
                                    le=_jour(request.POST.get("avis_le", "").strip()) or None,
                                    reference=request.POST.get("avis_reference", ""), corriger=action == "avis_corriger",
                                    temps=request.POST.get("avis_temps", "compromis"))
            elif action == "dire":
                ventes.noter(fiche, request.user, "dire", vu=request.POST.get("empreinte", ""))
            elif action in ("controle", "refuser"):
                ventes.noter(fiche, request.user, "controle", piece=saisie["piece"], ne_le=_jour(saisie["ne_le"]),
                             ne_a=saisie["ne_a"], reponses={cle: cle in saisie["oui"] for cle in ventes.QUESTIONS},
                             risque=saisie["risque"], gel=bool(saisie["gel"]), decision=saisie["decision"],
                             accepte=action == "controle", second=bool(saisie["second"]))
            elif action in ("notaires", "dossier", "date_compromis", "signer", "retractation", "pret", "date_acte",
                            "acter", "echouer", "remise", "corriger", "condition"):
                ventes.noter(fiche, request.user, action, vendeur=saisie["vendeur"], acheteur=saisie["acheteur"],
                             meme=bool(saisie["meme"]), quand=_moment(saisie["quand"]), lieu=saisie["lieu"],
                             signe_le=_jour(saisie["signe_le"]), notifie_le=_jour(saisie["notifie_le"]),
                             pret_avant=_jour(saisie["pret_avant"]), acte_avant=_jour(saisie["acte_avant"]),
                             obtenu_le=_jour(saisie["obtenu_le"]), comment=saisie["comment"],
                             acte_le=_jour(saisie["acte_le"]), pourquoi=saisie["pourquoi"], par=saisie["par"],
                             tous=bool(saisie["tous"]), motif=saisie["motif"],
                             **{cle: saisie[cle] for cle in ("vendeur_tel", "vendeur_mel", "acheteur_tel", "acheteur_mel")})
            else:
                raise ValidationError("Ce geste n’existe pas.")
        except ValidationError as refus:
            erreur = refus.messages[0]
        else:
            return redirect("vente", fiche.pk)
        fiche.refresh_from_db()
    geste = ventes.etape(fiche, maintenant)
    courrier = ventes.message(fiche, geste, request.user, maintenant) if ":" in geste else None
    statut, presse = ventes.statut(fiche, maintenant)
    mandat = offres.mandat_des_chiffres(maison)
    prix = ventes.prix(fiche)
    vendeurs = pieces.vendeurs(maison)
    acheteur = fiche.offre.acheteur
    controle = ventes.controle_de(fiche)
    echecs = ventes.echecs_possibles(fiche)
    sujet, detail = geste.split(":")[0], ""
    if sujet == "delai" and fiche.fin_retractation_acheteur:
        detail = f"l’acheteur peut se rétracter jusqu’au {ventes._jour(fiche.fin_retractation_acheteur)} inclus"
    elif sujet == "pret" and fiche.pret_avant:
        detail = f"offre de prêt attendue au plus tard le {ventes._jour(fiche.pret_avant)}"
    elif sujet == "signer":
        detail = f"rendez-vous {ventes._moment(fiche.compromis_prevu_le)}"
    elif sujet == "acter":
        detail = f"rendez-vous {ventes._moment(ventes._acte_a(fiche))}"
    detail = detail[:1].upper() + detail[1:]
    points = ventes.points(fiche, maintenant)
    faits = [p for p in points if p["fait"]]
    notaire = ventes.pour_le_notaire(fiche, request.user) if geste == "dossier" else None
    signature = ventes.jour_de_signature(fiche)
    if not saisie:
        saisie = {"vendeur": fiche.notaire_vendeur, "acheteur": fiche.notaire_acheteur, "meme": fiche.meme_notaire,
                  "vendeur_tel": fiche.notaire_vendeur_tel, "vendeur_mel": fiche.notaire_vendeur_mel,
                  "acheteur_tel": fiche.notaire_acheteur_tel, "acheteur_mel": fiche.notaire_acheteur_mel,
                  "lieu": (fiche.acte_lieu or fiche.compromis_lieu or fiche.notaire_vendeur) if geste == "date_acte"
                  else (fiche.compromis_lieu or fiche.notaire_vendeur),
                  "piece": controle.piece_type if controle else "",
                  "ne_le": acheteur.ne_le.strftime("%d/%m/%Y") if acheteur.ne_le else "", "ne_a": acheteur.ne_a,
                  "risque": controle.niveau_risque if controle else "", "oui": []}
    from . import constats
    return render(request, "agence/vente.html", {
        "rappels_constat": [] if fiche.compromis_le else constats.a_rappeler_pour_la_vente(maison),
        "onglet": "dossiers", "maison": maison, "vente": fiche, "offre": fiche.offre, "erreur": erreur, "saisie": saisie,
        "geste": geste, "sujet": sujet, "detail": detail, "points": [p for p in points if not p["fait"]] if len(faits) >= 3 else points,
        "faits": faits if len(faits) >= 3 else [], "notaire": notaire,
        "court": ventes.court(fiche, geste, request.user, maintenant),
        "perimes": _perimes(maison, signature) if signature and not fiche.close_le else "",
        "signature": signature, "tel_notaire": fiche.notaire_vendeur_tel, "pret_en_retard": ventes.pret_en_retard(fiche, maintenant),
        "confirmation": ventes.confirmation_du_delai(fiche) if fiche.fin_retractation_acheteur else None,
        "corrigeable": fiche.etat == "compromis" and bool(fiche.compromis_notifie_le) and not fiche.close_le,
        "conjoint": acheteur.conjoint, "vend_son_bien": ventes.vend_son_bien(fiche),
        "empreinte_geste": offres.empreinte(geste),
        "compromis_a_venir": bool(fiche.compromis_prevu_le and maintenant < fiche.compromis_prevu_le),
        "acte_a_venir": bool(ventes._acte_a(fiche) and maintenant < ventes._acte_a(fiche)), "question": ventes.au_notaire(fiche, geste, request.user),
        "acte_par_defaut": min(fiche.acte_prevu_le, timezone.localdate()).isoformat() if fiche.acte_prevu_le else "", "statut": statut,
        "presse": presse, "a_faire": ventes.a_faire(fiche, maintenant), "qui": offres.nom_de(fiche.offre),
        "courrier": courrier, "empreinte": offres.empreinte(courrier[3]) if courrier else "",
        "envoi": (_personne(acheteur) if courrier[0] == "acheteur" else _vendeurs(maison)) if courrier else {},
        "prix": prix, "net": offres.net_vendeur(prix, mandat) if mandat else None,
        "vendeur": vendeurs[0] if vendeurs else None, "pret": ventes.a_un_pret(fiche),
        "financement": offres.FINANCEMENTS.get(fiche.offre.financement, ""),
        "manques": ventes.manques_au_notaire(maison) if fiche.etat == "offre_acceptee" else [],
        "ecrits": offres.ECRITS, "echecs": [(cle, ventes.ECHECS[cle]) for cle in echecs],
        "deux_noms": offres.a_plusieurs(fiche.offre), "plusieurs": offres.signataires(maison) > 1,
        "risques": mandats.RISQUES.items(), "pieces_identite": mandats.PIECES.items(),
        "questions": ventes.QUESTIONS.items(), "controle": controle, "copie_manque": identites.manque(controle),
        "avis_blocs": (blocs := _avis(request, fiche, erreur)), "avis_choix": ventes.AVIS.items(),
        "avis_erreur": any(bloc["erreur"] for bloc in blocs),  # sinon l'erreur se lit en tête d'écran
        "aujourd_hui_iso": timezone.localdate().isoformat(),
        "aujourd_hui": timezone.localdate().isoformat(),
        "maintenant": timezone.localtime(maintenant).strftime("%Y-%m-%dT%H:%M"),
        "fin": fiche.fin_retractation_acheteur, "terminee": bool(fiche.close_le),
        "deplacable": fiche.etat == "offre_acceptee" and bool(fiche.compromis_prevu_le) and geste != "date_compromis",
        "acte_deplacable": fiche.etat == "compromis" and bool(fiche.acte_heure) and geste != "date_acte",
        "compromis_a": timezone.localtime(fiche.compromis_prevu_le).strftime("%Y-%m-%dT%H:%M") if fiche.compromis_prevu_le else "",
    })


def _avis(request, fiche, erreur):
    """Les blocs « informer le vendeur » : lequel est ouvert, ce qui vient d'être saisi, l'erreur à sa place."""
    saisi_pour = request.POST.get("avis_temps", "compromis") if request.POST.get("action") in ("avis", "avis_corriger") else ""
    blocs = ventes.avis_blocs(fiche, request.user)
    for bloc in blocs:
        ici = saisi_pour == bloc["temps"]
        bloc["saisi"] = ({cle: request.POST.get(cle, "").strip() for cle in ("avis", "avis_le", "avis_reference")}
                         if ici else {})
        bloc["erreur"] = erreur if ici else ""
        reste = (bloc["avant"] - timezone.localdate()).days if bloc["avant"] else None
        bloc["en_retard"] = reste is not None and reste < 0
        bloc["ouvert"] = bool(bloc["erreur"]) or (reste is not None and (
            ici or request.GET.get("avis") in (bloc["temps"], "1") or reste <= 3))
    return blocs
