"""Ce que l'agence doit dire d'elle-même sur ce qu'elle remet : un seul endroit pour toutes les pages.

Les valeurs sont des réglages, saisis par le titulaire de la carte. La liste exacte des mentions et leur formule
sont à faire valider par l'avocat.
"""

from django.core.exceptions import ValidationError

from .models import Journal, Reglage

CHAMPS = (
    ("nom", "Nom de l’agence", "tel qu’il figure sur la carte"),
    ("siege", "Siège", "« Siège : » puis l’adresse"),
    ("siren", "SIREN", "neuf chiffres"),
    ("carte", "Carte professionnelle", "numéro et chambre de commerce qui l’a délivrée"),
    ("fonds", "Fonds des clients", "« Ne détient aucun fonds pour le compte de ses clients », ou le garant et son adresse"),
    ("mediateur", "Médiateur de la consommation", "son nom et son adresse en ligne"),
    ("bareme", "Barème des honoraires", "l’adresse de la page où il se lit"),
    ("telephone", "Téléphone", ""),
    ("courriel", "Courriel", ""),
)


def valeurs():
    return {cle: Reglage.valeur_de(f"agence_{cle}", "") or "" for cle, _, _ in CHAMPS}


def lignes():
    """Les mentions à porter au pied de ce que le client lit."""
    v = valeurs()
    return [m for m in (v["nom"], v["siege"], f"SIREN {v['siren']}" if v["siren"] else "", v["carte"], v["fonds"],
                        f"Médiateur de la consommation : {v['mediateur']}" if v["mediateur"] else "",
                        f"Barème des honoraires : {v['bareme']}" if v["bareme"] else "") if m]


def manquantes():
    """Ce que la loi attend et qui n'est pas encore réglé."""
    v = valeurs()
    return [nom for cle, nom, _ in CHAMPS if cle in ("nom", "siege", "siren", "carte", "fonds", "mediateur", "bareme")
            and not v[cle]]


def regler(auteur, saisie):
    if auteur.role != auteur.Role.TITULAIRE:
        raise ValidationError("Seul le titulaire de la carte règle les mentions de l’agence.")
    propre = {cle: " ".join((saisie.get(cle) or "").split())[:120] for cle, _, _ in CHAMPS}
    if not propre["nom"]:
        raise ValidationError("Le nom de l’agence est obligatoire.")
    if propre["bareme"] and not propre["bareme"].startswith("https://"):
        raise ValidationError("L’adresse du barème commence par https://")
    for cle, nom, _ in CHAMPS:
        if propre[cle]:
            Reglage.objects.update_or_create(cle=f"agence_{cle}", defaults={"valeur": propre[cle], "explication": nom})
        else:
            Reglage.objects.filter(cle=f"agence_{cle}").delete()
    Journal.objects.create(auteur=auteur, par_ia=False, action="mentions de l'agence réglées", objet="Agence")
