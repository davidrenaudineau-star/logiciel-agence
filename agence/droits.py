"""« Vos droits » : ce que le client peut faire, jusqu'à quand, et à qui s'adresser. Une page de son espace.

Tous ces textes sont des projets, à faire relire par l'avocat avant le premier client. Ils ne disent rien que la
personne ne sache déjà : son mandat, ses dates, les règles qui valent pour tous.
"""

from django.utils import timezone

from . import espace, espace_acheteur, mentions
from .templatetags.affichage import jour_long as _jour_long
from .models import Mandat
from .parcours import fin_du_mandat


def jour_long(jour):
    """« vendredi 13 novembre 2026 » : sur une page de droits, une date porte son année."""
    return f"{_jour_long(jour)} {jour.year}"


def _vendeur(maison, prenom, maintenant):
    """Les sections propres à une maison qu'il vend : rétractation, mandat, honoraires."""
    mandat = maison.mandats.filter(etat=Mandat.Etat.SIGNE).order_by("-pk").first()
    if mandat is None or not mandat.signe_le:
        return []
    sections, dernier = [], mandat.dernier_jour_retractation
    if dernier and mandat.en_retractation(maintenant):
        lignes = [f"Jusqu’au {jour_long(dernier)} inclus, vous pouvez renoncer à ce mandat, sans donner de raison et sans "
                  "rien payer.",
                  "Envoyez le formulaire de rétractation remis à la signature, ou une lettre qui dit clairement que vous "
                  "vous rétractez, à l’adresse de l’agence écrite en bas de cette page. Une lettre recommandée avec avis "
                  "de réception vous en garde la preuve. C’est la date d’envoi qui compte."]
        if mandat.demande_expresse_le:
            lignes.append(f"Vous avez demandé par écrit, le {jour_long(timezone.localdate(mandat.demande_expresse_le))}, "
                          "que le travail commence sans attendre la fin de ce délai. Vous gardez le droit de vous rétracter.")
        else:
            lignes.append("D’ici là, l’agence ne commande rien et ne diffuse rien, sauf si vous le demandez par écrit.")
        sections.append({"cle": "retractation", "titre": "Vous pouvez encore changer d’avis", "attend": True,
                         "lignes": lignes})
    fin = fin_du_mandat(mandat)
    lignes = [f"Mandat exclusif{f' n° {mandat.numero}' if mandat.numero else ''}, signé le "
              f"{jour_long(timezone.localdate(mandat.signe_le))}."]
    if fin:
        lignes.append(f"Il confie la vente à l’agence seule jusqu’au {jour_long(fin)}. Pendant ce temps, toute personne "
                      "intéressée par votre maison passe par l’agence.")
        lignes.append(f"Pour ce qui se passe après cette date, ou pour arrêter avant, parlez-en avec {prenom} : les "
                      "conditions exactes sont écrites dans votre exemplaire du mandat.")
    if dernier and not mandat.en_retractation(maintenant):
        lignes.append(f"Votre délai de rétractation de quatorze jours a pris fin le {jour_long(dernier)}.")
    sections.append({"cle": "mandat", "titre": "Votre mandat", "lignes": lignes})
    taux = f"{float(mandat.taux_honoraires):g}".replace(".", ",")
    sections.append({"cle": "honoraires", "titre": "Les honoraires de l’agence", "lien_bareme": True, "lignes": [
        f"{taux} % du prix de vente, toutes taxes comprises, à votre charge. Ils sont payés chez le notaire, le jour de "
        "la signature de l’acte.", "Tant que la vente n’est pas signée chez le notaire, vous ne devez rien à l’agence."]})
    return sections


def _acheteur(prenom):
    return [
        {"cle": "visite", "titre": "Visiter et faire une offre", "lignes": [
            "Visiter ne vous engage à rien et ne vous coûte rien. Les honoraires de l’agence sont à la charge du vendeur : "
            "ils sont compris dans le prix affiché.",
            "Une offre se fait par écrit. Ce qu’elle vous engage à faire est expliqué dans votre espace, au moment où "
            "vous la faites."]},
        {"cle": "dix_jours", "titre": "Dix jours pour changer d’avis après le compromis", "lignes": [
            "Après la signature du compromis, vous avez dix jours pour vous rétracter, sans donner de raison. Le délai "
            "part du lendemain du jour où le compromis vous est remis ou notifié.",
            "La rétractation s’envoie par lettre recommandée avec avis de réception, à l’adresse écrite dans le "
            f"compromis. La date exacte de fin du délai s’affiche dans votre espace, et {prenom} vous la donne par écrit."]},
        {"cle": "identite", "titre": "Votre pièce d’identité", "lignes": [
            "La loi contre le blanchiment d’argent oblige l’agence à vérifier l’identité de chaque acheteur dès son offre, "
            "et à garder la copie de sa pièce cinq ans après la fin de la relation.",
            "Cette copie n’est lue que par le responsable de l’agence et par votre agent. Chaque lecture est notée."]},
    ]


def _pour_tous(prenom, vendeur):
    v = mentions.valeurs()
    ecrire = f"écrivez à {v['courriel']}" if v["courriel"] else f"demandez-le à {prenom}"
    donnees = ["Vos coordonnées, nos échanges"
               + (", les pièces de votre maison" if vendeur else ", votre recherche et vos visites")
               + " : l’agence les garde pour suivre votre dossier, et ne les donne qu’au notaire et aux personnes que la "
                 "vente rend nécessaires.",
               f"Vous pouvez demander à les lire, à les faire corriger ou, quand la loi le permet, à les faire effacer : {ecrire}. "
               "Si la réponse ne vous convient pas, vous pouvez vous adresser à la CNIL (cnil.fr)."]
    if vendeur:
        donnees.insert(1, "La copie de votre pièce d’identité est gardée cinq ans après la fin de la relation, comme la loi "
                          "contre le blanchiment d’argent le demande. Elle n’est lue que par le responsable de l’agence et "
                          "par votre agent.")
    desaccord = [f"Dites-le d’abord à {prenom}" + (f", ou écrivez à {v['courriel']}" if v["courriel"] else "")
                 + " : l’agence vous répond par écrit."]
    if v["mediateur"]:
        desaccord.append("Si aucune solution n’est trouvée, vous pouvez saisir gratuitement le médiateur de la consommation : "
                         f"{v['mediateur']}.")
    return [{"cle": "donnees", "titre": "Ce que l’agence garde sur vous", "lignes": donnees},
            {"cle": "desaccord", "titre": "En cas de désaccord", "lignes": desaccord}]


def page(personne, maintenant=None):
    """Tout l'écran « Vos droits » : ce qui vaut pour sa vente, pour son achat, puis pour tous."""
    maintenant = maintenant or timezone.now()
    maisons = espace.maisons_ouvertes(personne, maintenant)
    achete = espace_acheteur.suivi(personne)
    agent = (maisons[0].responsable if maisons else None) or (espace_acheteur.carnet(personne)["agent"] if achete else None)
    prenom = (agent.first_name if agent else "") or "votre agent"
    ventes = [{"maison": m, "sections": _vendeur(m, prenom, maintenant)} for m in maisons]
    ventes = [v for v in ventes if v["sections"]]
    return {"salut": espace.salut(personne), "ventes": ventes, "plusieurs": len(ventes) > 1,
            "achat": _acheteur(prenom) if achete else [], "vend_et_achete": bool(ventes) and achete,
            "communs": _pour_tous(prenom, bool(ventes)), "agence": mentions.valeurs()["nom"] or "Votre agence",
            "mentions": mentions.lignes(), "bareme": mentions.valeurs()["bareme"], "agent_prenom": prenom,
            "attend": any(s.get("attend") for v in ventes for s in v["sections"])}
