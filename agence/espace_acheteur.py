"""L'espace du client, côté acheteur : sa recherche, ses visites, son offre, puis son achat jusqu'à l'acte.

Même règle que pour le vendeur : il n'y lit que ce qui lui a déjà été dit, dans l'état qu'il connaît. Il ne lit jamais
le nom ni les coordonnées du vendeur, une autre offre que la sienne, ni une note de l'agence.
"""

from datetime import timedelta

from django.db.models import Max
from django.utils import timezone

from . import espace, offres, ventes, visites
from .models import Echange, Offre, Recherche, Reglage, Tache, Vente, Visite

ACTE = "Signature chez le notaire"
FINANCEMENTS = {"comptant": "Sans prêt", "pret": "Avec un prêt", "pret_relais": "Avec un prêt relais",
                "vente_prealable": "Après la vente de votre bien"}


def est_acheteur(personne):
    """A-t-elle un projet d'achat au dossier : une recherche, une visite ou une offre ?"""
    return (personne.recherches.exclude(etat=Recherche.Etat.DESINSCRIT).exists()
            or Offre.objects.filter(acheteur=personne).exists() or personne.visites.exists())


def _su_fini(vente):
    """La vente n'a pas abouti, et il le sait."""
    return ventes.echouee(vente) and bool(_lu(vente, "echec"))


def suivi(personne, maintenant=None):
    """Son projet d'achat se lit-il encore ? Il se referme un mois après l'acte, ou quand elle n'a plus de projet."""
    maintenant = maintenant or timezone.now()
    jour = timezone.localdate(maintenant)
    achats = Vente.objects.filter(offre__acheteur=personne)
    acte = achats.filter(etat=Vente.Etat.ACTE, acte_le__isnull=False).aggregate(dernier=Max("acte_le"))["dernier"]
    if acte is not None and acte + timedelta(days=espace.APRES_L_ACTE_JOURS) >= jour:
        return True
    if any(vente.etat != Vente.Etat.ACTE and not _su_fini(vente) for vente in achats):
        return True
    # Une recherche « a acheté » est finie avec son acte : seule une recherche encore vivante garde l'espace ouvert.
    if personne.recherches.exclude(etat__in=(Recherche.Etat.DESINSCRIT, Recherche.Etat.A_ACHETE)).exists():
        return True
    # Une offre refusée sans qu'on le lui ait encore dit reste « chez le vendeur » pour lui : l'espace ne se ferme pas avant.
    return (Offre.objects.filter(acheteur=personne, close_le__isnull=True,
                                 etat__in=("recue", "transmise", "contre_proposition", "refusee")).exists()
            or personne.visites.filter(annulee_le__isnull=True, creneau__gte=maintenant).exists()
            # Une visite annulée par un autre, pas encore dite : elle se lit toujours dans son espace.
            or any(v.annulee_par != "visiteur" and "visiteur" in visites.annulation_a_dire(v)
                   for v in personne.visites.filter(annulee_le__isnull=False, connu_visiteur__gte=maintenant)))


def _lu(vente, sujet):
    return ventes.lu(vente, "acheteur", sujet)


def _contre_lue(offre):
    """La date limite de la proposition du vendeur, telle qu'il l'a lue."""
    if offre.etat != "contre_proposition":
        return offre.contre_date_dite or offre.contre_jusqu_au
    return offre.contre_date_dite or (None if offre.date_a_redire else offre.contre_jusqu_au)


def _etat_offre(offre, jour):
    """Où en est son offre, telle qu'il le sait : ce qu'il a écrit lui-même, ou ce qu'on lui a répondu."""
    if any(ventes.echouee(v) and _lu(v, "echec") for v in Vente.objects.filter(offre=offre)):
        return "Sans suite", "clos"
    if offre.etat == "retiree":  # c'est lui qui l'a retirée, ou refaite
        return ("Remplacée par votre nouvelle offre" if offre.motif.startswith("Remplacée") else "Retirée"), "clos"
    if offre.etat == "caduque":  # sa propre date est passée sans réponse du vendeur
        return "Arrivée à son terme", "clos"
    if offre.etat == "acceptee" and (offre.suite_le or offre.acheteur_informe_le):
        return "Acceptée", "fait"
    if offre.etat == "refusee":
        if offre.motif.startswith("Contre-proposition restée"):  # personne n'a refusé : le prix proposé a passé sa date
            if offre.acheteur_informe_le:
                return "La proposition du vendeur est arrivée à son terme", "clos"
        elif offre.motif.startswith("Une autre offre"):
            if offre.autre_dit_le:
                return "Non retenue : le vendeur a accepté une autre offre", "clos"
        elif offre.suite_le:
            return "Vous avez décliné la proposition du vendeur", "clos"
        elif offre.acheteur_informe_le:
            return "Refusée par le vendeur", "clos"
    if offre.contre_montant and offre.acheteur_informe_le and offre.etat in ("contre_proposition", "refusee"):
        lue = _contre_lue(offre)
        if lue and lue < jour:  # jugée sur la date qu'il a lue : une prolongation non redite ne la rouvre pas
            return "La proposition du vendeur est arrivée à son terme", "clos"
        return f"Le vendeur vous propose {offres._euros(offre.contre_montant)}", "reponse"
    # Le vendeur a répondu, mais on ne le lui a pas encore dit : rien ne bouge ici, pas même la date qui passe.
    if offre.reponse_le or offre.etat in ("acceptee", "refusee", "contre_proposition"):
        return "Chez le vendeur", "silence"
    # Sa propre date : il l'a écrite, ou prolongée par écrit.
    if offre.valable_jusqu_au and offre.valable_jusqu_au < jour:
        return "Arrivée à son terme", "clos"
    return ("Chez le vendeur" if offre.accuse_le else "Reçue par l’agence"), "attente"


def _a_visite(personne, maison):
    """L'adresse lui a-t-elle été écrite ? On le lit dans les messages partis, pas dans l'état de la visite."""
    if not maison.adresse:
        return False
    if Echange.objects.filter(personne=personne, canal="message", texte__contains=maison.adresse).exists():
        return True
    # Le message de rendez-vous part avec la reconnaissance de visite : sa trace reste, même si la visite est déplacée.
    return maison.visites.filter(visiteurs=personne).exclude(
        adresse_ecrite_le__isnull=True, bon_de_visite_signe_le__isnull=True).exists()


def _lieu(personne, maison):
    return visites._adresse(maison) if _a_visite(personne, maison) else f"Maison à {maison.commune}"


def _offres(personne, maintenant):
    jour, lignes = timezone.localdate(maintenant), []
    for offre in Offre.objects.filter(acheteur=personne).select_related("maison").order_by("-recue_le"):
        if Vente.objects.filter(offre=offre, etat=Vente.Etat.ACTE, acte_le__lt=jour - timedelta(
                days=espace.APRES_L_ACTE_JOURS)).exists():
            continue  # un achat fini depuis plus d'un mois ne se mêle pas au projet d'aujourd'hui
        etat, ton = _etat_offre(offre, jour)
        muet, ton = ton == "silence", "attente" if ton == "silence" else ton
        contre = offre.contre_montant if ton == "reponse" else None
        jusqu = None
        if ton == "reponse":
            jusqu = _contre_lue(offre)
        elif ton == "attente" and (not muet or (offre.valable_jusqu_au and offre.valable_jusqu_au >= jour)):
            jusqu = offre.valable_jusqu_au  # la date qu'il connaît reste affichée tant qu'elle n'est pas passée
        lignes.append({"offre": offre, "maison": offre.maison, "lieu": _lieu(personne, offre.maison),
                       "montant": (offre.prix_convenu or offre.montant) if ton == "fait" else offre.montant,
                       "contre": contre, "jusqu_au": jusqu, "recue_le": offre.recue_le, "etat": etat, "ton": ton,
                       "financement": FINANCEMENTS.get(offre.financement, "")})
    ordre = {"fait": 0, "reponse": 1, "attente": 2, "clos": 3}
    return sorted(lignes, key=lambda l: ordre[l["ton"]])


def _achat(les_offres):
    """L'achat tel qu'il le connaît : la vente née de son offre acceptée, sauf s'il sait qu'elle n'a pas abouti."""
    for ligne in les_offres:
        if ligne["ton"] == "fait":
            vente = Vente.objects.filter(offre=ligne["offre"]).select_related("offre", "mandat").order_by("-pk").first()
            if vente is not None:
                return vente
    return None


def _acte_su(vente):
    from datetime import datetime, time
    su = _lu(vente, "acte_date").split("|")
    if len(su) != 3 or not su[0] or not su[1]:
        return None, ""
    try:
        return timezone.make_aware(datetime.combine(datetime.fromisoformat(su[0]).date(), time.fromisoformat(su[1]))), su[2]
    except ValueError:
        return None, ""


def etapes(vente, maintenant=None):
    su = _lu(vente, "signe").split("|")
    signe = bool(su[0] and vente.compromis_le)
    acte = vente.etat == Vente.Etat.ACTE
    su_le = vente.offre.suite_le or vente.offre.acheteur_informe_le  # le jour où lui l'a su, pas celui du vendeur
    lignes = [("Offre acceptée", True, timezone.localdate(su_le) if su_le else None),
              ("Compromis signé", signe, vente.compromis_le if signe else None)]
    libres = ("Délai de rétractation passé", "Offre de prêt reçue", "Votre bien vendu")
    if signe:
        delai = bool(_lu(vente, "retractation"))
        lignes.append((libres[0], delai, espace._jour(_lu(vente, "retractation")) if delai else None))
        if ventes.a_un_pret(vente):
            pret = bool(_lu(vente, "pret"))
            lignes.append((libres[1], pret, espace._jour(_lu(vente, "pret")) if pret else None))
        if ventes.vend_son_bien(vente):
            # La vente de son bien, c'est lui qui nous l'apprend : rien à attendre d'un message de l'agence.
            bien = bool(vente.condition_levee_le)
            lignes.append((libres[2], bien, vente.condition_levee_le))
    lignes.append((ACTE, acte and signe, vente.acte_le if acte else None))
    resultat, coupe = [], False
    for nom, fait, quand in lignes:
        fait = fait and (not coupe or nom in libres)
        if not fait and nom not in libres:
            coupe = True
        resultat.append({"nom": nom, "fait": fait, "quand": quand if fait else None, "en_cours": False, "prevu": None,
                         "note": ""})
    suivante = next((e for e in resultat if not e["fait"]), None)
    if suivante:
        suivante["en_cours"] = True
    if not acte:
        prevu = _acte_su(vente)[0]
        resultat[-1]["prevu"] = prevu if prevu and prevu >= (maintenant or timezone.now()) else None
    return resultat


def phrase(personne, vente, chemin, les_offres, prochaine, qui, maintenant):
    from .templatetags.affichage import heure, jour_long
    qui = qui or "Votre agent"
    if vente is not None:
        faites = {e["nom"] for e in chemin if e["fait"]}
        if ACTE in faites:
            return "L’achat est signé : vous êtes chez vous. Merci de votre confiance."
        if "Compromis signé" in faites:
            debut = "Le compromis est signé."
            su = _lu(vente, "signe").split("|")
            fin = espace._jour(su[1]) if len(su) > 1 else None
            limite = espace._jour(su[2]) if len(su) > 2 else None
            prevu, _ = _acte_su(vente)
            jour = timezone.localdate(maintenant)
            if "Délai de rétractation passé" not in faites:
                if fin and fin < jour:
                    return (f"{debut} Votre délai de rétractation a pris fin le {jour_long(fin)} : {qui} vous écrit dès "
                            "que le notaire le confirme.")
                jusqu = f" Votre délai de rétractation court jusqu’au {jour_long(fin)}." if fin else ""
                return f"{debut}{jusqu} {qui} vous confirmera qu’il est passé."
            if ventes.a_un_pret(vente) and "Offre de prêt reçue" not in faites:
                if limite and limite < jour:
                    return (f"{debut} La date prévue au compromis pour obtenir votre prêt est passée : appelez {qui} "
                            "aujourd’hui.")
                jusqu = f" avant le {jour_long(limite)}" if limite else ""
                return (f"{debut} Il vous reste à obtenir votre prêt{jusqu} : dès que vous recevez l’offre de prêt, "
                        f"envoyez-la à {qui}.")
            if ventes.vend_son_bien(vente) and "Votre bien vendu" not in faites:
                return f"{debut} L’achat dépend encore de la vente de votre bien : tenez {qui} au courant."
            if prevu and prevu >= maintenant:
                return f"L’achat se signe {jour_long(prevu)} à {heure(prevu)} chez le notaire."
            if prevu:
                return f"{debut} {qui} revient vers vous au sujet de la signature de l’achat."
            return f"{debut} Prochaine étape : la date de signature de l’achat, que les notaires fixent."
        return "Votre offre est acceptée. Prochaine étape : la signature du compromis chez le notaire."
    reponse = next((o for o in les_offres if o["ton"] == "reponse"), None)
    if reponse:
        jusqu = f" Votre réponse est attendue jusqu’au {jour_long(reponse['jusqu_au'])}." if reponse["jusqu_au"] else ""
        return f"Le vendeur vous propose {offres._euros(reponse['contre'])}.{jusqu}"
    attente = next((o for o in les_offres if o["ton"] == "attente"), None)
    if attente:
        if attente["etat"] == "Chez le vendeur":
            jusqu = f" Il a jusqu’au {jour_long(attente['jusqu_au'])} pour répondre." if attente["jusqu_au"] else ""
            return (f"Votre offre de {offres._euros(attente['montant'])} est chez le vendeur.{jusqu} "
                    f"{qui} vous appelle dès qu’il répond.")
        return f"Votre offre de {offres._euros(attente['montant'])} est bien reçue. {qui} la transmet au vendeur."
    if prochaine:
        return f"Votre prochaine visite a lieu {jour_long(prochaine['quand'])} à {heure(prochaine['quand'])}."
    if personne.recherches.exclude(etat__in=(Recherche.Etat.DESINSCRIT, Recherche.Etat.A_ACHETE)).exists():
        return f"Votre recherche est notée. {qui} revient vers vous dès qu’une maison y correspond."
    return f"Vos visites et la suite de votre projet se lisent ici. Une question ? {qui} vous répond."


def a_savoir(vente, chemin, les_offres, qui, maintenant):
    """Ce qui l'engage et ce qu'il lui reste à faire, à l'étape où il en est. Textes à faire relire par l'avocat."""
    from .templatetags.affichage import jour_long
    qui = qui or "votre agent"
    rib = "Vérifiez toujours un RIB par téléphone auprès de l’étude avant de virer."
    if vente is None:
        reponse = next((o for o in les_offres if o["ton"] == "reponse"), None)
        if reponse:
            jusqu = (f"Sans réponse de votre part d’ici le {jour_long(reponse['jusqu_au'])}," if reponse["jusqu_au"]
                     else "Sans réponse de votre part à sa date limite,")
            return ["Votre accord écrit vous engage sur ce prix : vous signez ensuite un compromis chez le notaire, puis "
                    "vous avez encore dix jours pour vous rétracter.",
                    f"{jusqu} la proposition tombe et vous ne devez rien. Pour refuser ou en discuter, appelez {qui}."]
        attente = next((o for o in les_offres if o["ton"] == "attente"), None)
        if attente:
            jusqu = f" jusqu’au {jour_long(attente['jusqu_au'])}" if attente["jusqu_au"] else " jusqu’à sa date limite"
            return [f"Votre offre vous engage{jusqu} : si le vendeur l’accepte d’ici là, vous signez un compromis chez le "
                    "notaire, puis vous avez encore dix jours pour vous rétracter.",
                    f"Sans réponse à cette date, elle s’éteint et vous ne devez rien. Pour y renoncer avant, appelez {qui}."]
        return []
    faites = {e["nom"] for e in chemin if e["fait"]}
    if ACTE in faites:
        return []
    su = _lu(vente, "signe").split("|")
    if "Compromis signé" not in faites:
        return ["Au compromis, le notaire demande en général un dépôt de garantie (souvent 5 à 10 % du prix) : il vous "
                f"en écrit le montant et le jour. {rib}",
                "Vous aurez ensuite dix jours pour vous rétracter, sans avoir à dire pourquoi."]
    jour = timezone.localdate(maintenant)
    depot = ("Déposez vos demandes de prêt sans attendre, dans le délai et aux conditions (montant, durée, taux) écrits "
             "au compromis, et gardez les attestations de dépôt.") if ventes.a_un_pret(vente) and "Offre de prêt reçue" not in faites else ""
    if "Délai de rétractation passé" not in faites:
        fin = espace._jour(su[1]) if len(su) > 1 else None
        if fin and fin < jour:
            return [l for l in (f"{qui.capitalize() if qui == 'votre agent' else qui} vous écrit dès que le notaire "
                                "confirme que le délai de rétractation est passé.", depot) if l]
        jusqu = f"Jusqu’au {jour_long(fin)} inclus" if fin else "Pendant ce délai"
        return [f"{jusqu}, vous pouvez vous rétracter sans donner de raison, par lettre recommandée avec avis de réception "
                "à l’adresse écrite dans le compromis : c’est la date d’envoi qui compte, et votre dépôt de garantie vous est rendu.",
                "Passé ce jour, l’achat vous engage, aux conditions écrites dans le compromis."] + ([depot] if depot else [])
    if ventes.a_un_pret(vente) and "Offre de prêt reçue" not in faites:
        limite = espace._jour(su[2]) if len(su) > 2 else None
        if limite and limite < jour:
            return [f"La date prévue au compromis pour obtenir votre prêt est passée : appelez {qui} aujourd’hui. "
                    "Un délai de plus se décide avec le vendeur et s’écrit chez le notaire.",
                    f"Si une banque a refusé, envoyez sa lettre à {qui} et au notaire sans attendre."]
        avant = f" avant le {jour_long(limite)}" if limite else ""
        return [depot, f"Si une banque refuse, prévenez {qui} tout de suite par écrit{avant}, en joignant sa lettre, et prévenez le notaire.",
                "Si le refus correspond au prêt prévu au compromis, la vente prend fin et votre dépôt de garantie vous est rendu."]
    if ventes.vend_son_bien(vente) and "Votre bien vendu" not in faites:
        return [f"L’achat dépend encore de la vente de votre bien, aux conditions écrites dans le compromis : tenez {qui} "
                "au courant de son avancée."]
    moins = (", moins votre dépôt de garantie et moins votre prêt, que la banque verse directement au notaire : "
             "prévenez-la de la date" if ventes.a_un_pret(vente) else ", moins votre dépôt de garantie")
    return [f"Avant la signature, le notaire vous écrit la somme qui reste à virer et pour quel jour : le prix et les "
            f"frais{moins}. {rib}",
            "Assurez la maison à compter du jour de la signature : le notaire demande l’attestation.",
            f"Une dernière visite de la maison se fait juste avant : voyez le moment avec {qui}."]


def _rendez_vous(personne, vente, maintenant, agent_prenom):
    lignes = []
    # Le moment affiché est le dernier qu'on lui a dit : une visite déplacée reste à l'ancien moment tant qu'on ne le lui a pas redit.
    for visite in personne.visites.filter(connu_visiteur__isnull=False).select_related("maison"):
        # Annulée par lui, il le sait ; annulée par un autre, elle reste affichée tant qu'on ne le lui a pas dit.
        if visite.annulee_le and (visite.annulee_par == "visiteur" or "visiteur" not in visites.annulation_a_dire(visite)):
            continue
        if visite.connu_visiteur >= maintenant:
            lignes.append({"quand": visite.connu_visiteur, "nom": f"Visite à {visite.maison.commune}", "genre": "visite",
                           "lieu": visites._adresse(visite.maison) if _a_visite(personne, visite.maison) else "",
                           "detail": f"Environ {visite.duree} minutes" + (f", avec {agent_prenom}" if agent_prenom else "")})
    for tache in Tache.objects.filter(personne=personne, genre="rendez_vous", faite_le__isnull=True, annulee_le__isnull=True,
                                      confirme_le__isnull=False, vente__isnull=True).exclude(
                                          maison__in=espace.maisons_de(personne)):  # ceux de sa vente se lisent de l'autre côté
        quand = tache.su_pour or tache.pour_le
        if quand >= maintenant:
            lignes.append({"quand": quand, "nom": f"Rendez-vous avec {agent_prenom or 'votre agent'}", "detail": "",
                           "genre": "rendez_vous", "lieu": (tache.su_lieu if tache.su_pour else tache.lieu) or ""})
    if vente is not None:
        su = _lu(vente, "compromis").split("|")
        quand = espace._moment(su[0]) if su[0] else None
        if quand and quand >= maintenant and not _lu(vente, "signe"):
            lignes.append({"quand": quand, "nom": "Signature du compromis", "genre": "signature",
                           "detail": "À apporter : votre pièce d’identité.", "lieu": su[1] if len(su) > 1 else ""})
        quand, lieu = _acte_su(vente)
        if quand and quand >= maintenant and vente.etat != Vente.Etat.ACTE:
            lignes.append({"quand": quand, "nom": "Signature de l’achat", "genre": "signature", "lieu": lieu,
                           "detail": "À apporter : votre pièce d’identité."})
    return sorted(lignes, key=lambda l: l["quand"])


def _visites_faites(personne, maintenant):
    faites = []
    for visite in (personne.visites.filter(annulee_le__isnull=True, connu_visiteur__lt=maintenant, creneau__lt=maintenant)
                   .select_related("maison").order_by("-connu_visiteur")[:12]):
        faites.append({"quand": visite.connu_visiteur, "lieu": _lieu(personne, visite.maison)})
    return faites


def _recherche(personne):
    recherche = personne.recherches.exclude(etat=Recherche.Etat.DESINSCRIT).order_by("-pk").first()
    if recherche is None:
        return None
    criteres = recherche.criteres if isinstance(recherche.criteres, dict) else {}
    financement = visites.financement_de(personne)
    lignes = []
    if recherche.budget_max:
        lignes.append(("Budget", f"Jusqu’à {offres._euros(recherche.budget_max)}"))
    if recherche.communes:
        lignes.append(("Où", recherche.communes))
    voulu = [f"{criteres['chambres']} chambres au moins" if isinstance(criteres.get("chambres"), int) and criteres["chambres"] else "",
             f"{criteres['surface']} m² au moins" if isinstance(criteres.get("surface"), int) and criteres["surface"] else ""]
    if any(voulu):
        lignes.append(("La maison", ", ".join(v for v in voulu if v)))
    if financement is not None:
        lignes.append(("Financement", FINANCEMENTS.get(financement.type, "")
                       + (", justificatif vu" if financement.verifie_le else "")))
    return [l for l in lignes if l[1]]


def _ecrits(personne):
    # Ce qui lui a été écrit pour une maison qu'il vend se lit du côté de sa vente, pas ici.
    # Une ligne sans objet est une trace de l'agence (« Maison proposée… »), pas un message qu'il a reçu.
    ecrits = list(Echange.objects.filter(personne=personne, canal="message").exclude(suite="")
                  .exclude(maison__in=espace.maisons_de(personne)).order_by("-quand")[:espace.MESSAGES_MONTRES])
    for e in ecrits:
        e.objet, e.apercu, e.ia = espace.objet_lisible(e.suite), espace.sans_salut(personne, e.texte), False
    return ecrits


def maison_en_vue(les_offres, rendez_vous_, personne):
    """La maison dont on lui montre la photo : celle de son offre, sinon celle de sa prochaine visite."""
    for ligne in les_offres:
        if ligne["ton"] != "clos":
            return ligne["maison"]
    visite = personne.visites.filter(connu_visiteur__isnull=False).select_related("maison").order_by("-connu_visiteur").first()
    return visite.maison if visite else None


def carnet(personne, maintenant=None):
    """Tout l'écran de l'acheteur."""
    maintenant = maintenant or timezone.now()
    les_offres = _offres(personne, maintenant)
    vente = _achat(les_offres)
    chemin = etapes(vente, maintenant) if vente is not None else []
    faites = [e for e in chemin if e["fait"]]
    recherche = personne.recherches.order_by("-pk").first()
    agent = ((vente.responsable if vente is not None else None) or (recherche.responsable if recherche else None)
             or personne.responsable or next((o["offre"].responsable for o in les_offres if o["offre"].responsable), None))
    prenom = (agent.first_name or agent.get_full_name()) if agent else ""
    rendez_vous_ = _rendez_vous(personne, vente, maintenant, prenom)
    prochaine = next((r for r in rendez_vous_ if r["genre"] == "visite"), None)
    ecrits = _ecrits(personne)
    maison = maison_en_vue(les_offres, rendez_vous_, personne)
    reponse = next((o for o in les_offres if o["ton"] == "reponse"), None) if vente is None else None
    mentions = [Reglage.valeur_de(cle, "") for cle in ("agence_nom", "agence_siege", "agence_carte")]
    return {
        "salut": espace.salut(personne), "maison": maison, "lieu": _lieu(personne, maison) if maison else "",
        "phrase": phrase(personne, vente, chemin, les_offres, prochaine, prenom, maintenant),
        "etapes": chemin, "passees": faites[:-1] if len(faites) > 3 else [],
        "montrees": [e for e in chemin if len(faites) <= 3 or e not in faites[:-1]],
        "rendez_vous": rendez_vous_, "visites_faites": _visites_faites(personne, maintenant),
        "offres": [o for o in les_offres if o["ton"] != "clos"], "offres_closes": [o for o in les_offres if o["ton"] == "clos"],
        "a_repondre": bool(reponse),
        "sujet_offre": f"Réponse à la proposition de {offres._euros(reponse['contre'])}" if reponse else "",
        "achat": vente is not None, "a_savoir": a_savoir(vente, chemin, les_offres, prenom, maintenant),
        "recherche": _recherche(personne) if vente is None and not any(o["ton"] != "clos" for o in les_offres) else None,
        "ecrits": ecrits[:espace.MESSAGES_OUVERTS], "ecrits_avant": ecrits[espace.MESSAGES_OUVERTS:],
        "agent": agent, "agent_nom": (agent.get_full_name() or agent.username) if agent else "",
        "agent_prenom": prenom or "votre agent",
        "agence": Reglage.valeur_de("agence_nom", "") or "Votre agence", "mentions": [m for m in mentions if m],
    }
