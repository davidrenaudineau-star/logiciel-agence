"""« Vos droits » : ce que le client peut faire, jusqu'à quand, et à qui s'adresser. Une page de son espace.

Tous ces textes sont des projets, à faire relire par l'avocat avant le premier client. Ils ne disent rien que la
personne ne sache déjà : son mandat, ses dates, les règles qui valent pour tous.
"""

from django.utils import timezone

from . import espace, espace_acheteur, mentions, offres
from .templatetags.affichage import jour_long as _jour_long
from .models import Mandat
from .parcours import fin_du_mandat


def jour_long(jour):
    """« vendredi 13 novembre 2026 » : sur une page de droits, une date porte son année."""
    return f"{_jour_long(jour)} {jour.year}"


def _vendeur(maison, prenom, maintenant, ambre):
    """Les sections propres à une maison qu'il vend : rétractation, mandat, honoraires."""
    mandat = maison.mandats.filter(etat=Mandat.Etat.SIGNE).order_by("-pk").first()
    if mandat is None or not mandat.signe_le:
        return []
    v = mentions.valeurs()
    sections, dernier, jour = [], mandat.dernier_jour_retractation, timezone.localdate(maintenant)
    if dernier and mandat.en_retractation(maintenant):
        adresse = (f"à : {v['nom']}, {v['siege'].split(':', 1)[-1].strip()}" if v["nom"] and v["siege"]
                   else "à l’adresse de l’agence écrite sur votre mandat")
        courriel = f" Un courriel à {v['courriel']} vaut aussi." if v["courriel"] else ""
        lignes = [f"Jusqu’au {jour_long(dernier)} inclus, vous pouvez renoncer à ce mandat, sans donner de raison et sans "
                  "rien payer.",
                  "Envoyez le formulaire de rétractation remis à la signature, ou tout écrit qui dit clairement que vous "
                  f"vous rétractez, {adresse}.{courriel}",
                  "Gardez une preuve de votre envoi : la lettre recommandée avec avis de réception est la plus sûre. "
                  "C’est la date d’envoi qui compte.",
                  f"Vous ne retrouvez pas le formulaire ? {prenom.capitalize() if prenom == 'votre agent' else prenom} vous le renvoie."]
        if mandat.demande_expresse_le:
            lignes.append(f"Vous avez demandé par écrit, le {jour_long(timezone.localdate(mandat.demande_expresse_le))}, "
                          "que le travail commence sans attendre la fin de ce délai. Vous gardez le droit de vous rétracter.")
        else:
            lignes.append("D’ici là, l’agence ne commande aucun diagnostic et ne publie aucune annonce, sauf si vous le "
                          "demandez par écrit.")
        sections.append({"cle": "retractation", "titre": "Vous pouvez encore changer d’avis", "attend": ambre,
                         "lignes": lignes})
    fin = fin_du_mandat(mandat)
    genre = "exclusif" if mandat.exclusif else "simple"
    lignes = [f"Mandat {genre}{f' n° {mandat.numero}' if mandat.numero else ''}, signé le "
              f"{jour_long(timezone.localdate(mandat.signe_le))}."]
    if mandat.exclusif and fin and fin >= jour:
        lignes.append(f"Il confie la vente à l’agence seule jusqu’au {jour_long(fin)}. Pendant ce temps, toute personne "
                      "intéressée par votre maison passe par l’agence.")
        lignes.append("Passé cette date, vous pouvez y mettre fin quand vous voulez, par lettre recommandée avec avis de "
                      f"réception envoyée quinze jours avant. Avant cette date, parlez-en avec {prenom}.")
    elif mandat.exclusif:
        lignes.append("Ses trois premiers mois sont passés : vous pouvez y mettre fin quand vous voulez, par lettre "
                      "recommandée avec avis de réception envoyée quinze jours avant.")
    lignes.append("Les conditions exactes sont écrites dans votre exemplaire du mandat : c’est lui qui fait foi.")
    if dernier and not mandat.en_retractation(maintenant):
        lignes.append(f"Votre délai de rétractation a pris fin le {jour_long(dernier)}.")
    sections.append({"cle": "mandat", "titre": "Votre mandat", "lignes": lignes})
    taux = float(mandat.taux_honoraires)
    exemple = (f" : {offres._euros(round(mandat.prix * taux / 100))} si la maison se vend au prix du mandat, "
               f"{offres._euros(mandat.prix)}" if mandat.prix else "")
    lignes = [f"{taux:g}".replace(".", ",") + f" % du prix auquel la maison est vendue, toutes taxes comprises, à votre "
              f"charge{exemple}.",
              "Ils ne sont dus que si la vente est signée chez le notaire, et se paient ce jour-là."]
    if mandat.exclusif:
        lignes.append("Une seule exception : si l’exclusivité n’est pas respectée (vente sans l’agence, ou à un acheteur "
                      "qu’elle vous a présenté), l’indemnité écrite dans votre mandat s’applique.")
    sections.append({"cle": "honoraires", "titre": "Les honoraires de l’agence", "lien_bareme": True, "lignes": lignes})
    return sections


def _acheteur(prenom):
    return [
        {"cle": "visite", "titre": "Visiter et faire une offre", "lignes": [
            "Visiter ne vous engage à rien et ne vous coûte rien.",
            "Les honoraires de l’agence sont à la charge du vendeur : ils sont compris dans le prix affiché. Les frais de "
            "notaire s’y ajoutent.",
            "Une offre se fait par écrit, avec une date limite. Aucune somme ne peut vous être demandée à ce stade. Si le "
            "vendeur l’accepte, vous signez ensuite un compromis : le premier contrat avec le vendeur, avant l’acte "
            "chez le notaire."]},
        {"cle": "dix_jours", "titre": "Dix jours pour changer d’avis après le compromis", "lignes": [
            "Après la signature du compromis, vous avez dix jours pour y renoncer, sans donner de raison et sans rien "
            "payer : la somme versée au compromis vous est rendue.",
            "Le délai part du lendemain du jour où vous recevez le compromis, en main propre ou par lettre recommandée. "
            "S’il finit un samedi, un dimanche ou un jour férié, il va jusqu’au jour ouvrable suivant.",
            "La rétractation s’envoie par lettre recommandée avec avis de réception, à l’adresse écrite dans le "
            f"compromis. La date exacte de fin du délai s’affiche dans votre espace, et {prenom} vous la donne par écrit."]},
        {"cle": "identite", "titre": "Votre pièce d’identité", "lignes": [
            "La loi oblige l’agence à vérifier l’identité de l’acheteur : elle le fait pour chacun, dès l’offre, et garde "
            "la copie de la pièce cinq ans après la fin du dossier.",
            "Le vendeur lit votre nom, votre offre et votre mode de financement, jamais votre pièce d’identité. Sa copie "
            "n’est consultée que par le responsable de l’agence et par l’agent chargé de la maison ; chaque consultation "
            "est enregistrée, avec le nom et la date."]},
    ]


def _pour_tous(prenom, vendeur):
    v = mentions.valeurs()
    ecrire = f"écrivez à {v['courriel']}" if v["courriel"] else f"demandez-le à {prenom}"
    donnees = ["Vos coordonnées, nos échanges"
               + (" et les pièces de votre maison" if vendeur else ", votre recherche et vos visites")
               + " : l’agence les garde pour suivre votre dossier.",
               "Elle ne les transmet qu’au notaire, aux prestataires qui travaillent pour elle (hébergement, signature "
               "en ligne, diagnostics) et aux autorités quand la loi l’exige.",
               "Vous pouvez demander à les lire, à les faire corriger, à vous opposer à leur usage ou, quand la loi le "
               f"permet, à les faire effacer : {ecrire}. L’agence répond sous un mois. Vous pouvez aussi vous adresser à "
               "la CNIL (cnil.fr), à tout moment."]
    if vendeur:
        donnees.insert(2, "La copie de votre pièce d’identité est gardée cinq ans après la fin du dossier, comme la loi "
                          "contre le blanchiment d’argent le demande. Elle n’est consultée que par le responsable de "
                          "l’agence et par l’agent chargé de votre maison ; chaque consultation est enregistrée.")
    desaccord = [f"Dites-le d’abord à {prenom}" + (f", ou écrivez à {v['courriel']}" if v["courriel"] else "")
                 + " : l’agence vous répond par écrit."]
    if v["mediateur"]:
        desaccord.append("Si votre réclamation écrite ne trouve pas de solution, vous pouvez faire appel gratuitement au "
                         f"médiateur de la consommation, dans l’année qui suit : {v['mediateur']}.")
    else:
        desaccord.append("Si votre réclamation écrite ne trouve pas de solution, vous pouvez faire appel gratuitement à un "
                         f"médiateur de la consommation : {prenom} vous donne son nom et son adresse.")
    return [{"cle": "donnees", "titre": "Ce que l’agence garde sur vous", "lignes": donnees},
            {"cle": "desaccord", "titre": "En cas de désaccord", "lignes": desaccord}]


def concerne(personne, maintenant=None):
    """Vrai si la page a quelque chose à lui dire : une maison ouverte, ou un achat suivi."""
    return bool(espace.maisons_ouvertes(personne, maintenant)) or espace_acheteur.suivi(personne)


def page(personne, maintenant=None):
    """Tout l'écran « Vos droits » : ce qui vaut pour sa vente, pour son achat, puis pour tous."""
    maintenant = maintenant or timezone.now()
    maisons = espace.maisons_ouvertes(personne, maintenant)
    achete = espace_acheteur.suivi(personne)
    agent = None
    for maison in maisons:
        mandat = maison.mandats.order_by("-pk").first()
        agent = agent or maison.responsable or (mandat.responsable if mandat else None)
    if agent is None and achete:
        agent = espace_acheteur.carnet(personne)["agent"]
    prenom = (agent.first_name if agent else "") or "votre agent"
    ventes, ambre = [], True
    for maison in maisons:
        sections = _vendeur(maison, prenom, maintenant, ambre)
        if sections:
            ventes.append({"maison": maison, "sections": sections})
            ambre = ambre and not any(s.get("attend") for s in sections)  # une seule carte ambre par écran
    lignes = [m for m in mentions.lignes() if not m.startswith("Barème des honoraires")]
    return {"salut": espace.salut(personne), "ventes": ventes, "plusieurs": len(ventes) > 1,
            "achat": _acheteur(prenom) if achete else [], "vend_et_achete": bool(ventes) and achete,
            "communs": _pour_tous(prenom, bool(maisons)), "agence": mentions.valeurs()["nom"] or "Votre agence",
            "mentions": lignes, "bareme": mentions.valeurs()["bareme"], "agent_prenom": prenom}
