"""Ce que l'agence doit dire d'elle-même sur ce qu'elle remet : un seul endroit pour toutes les pages.

Les valeurs sont des réglages, saisis par le titulaire de la carte. La liste exacte des mentions et leur formule
sont à faire valider par l'avocat.
"""

from django.core.exceptions import ValidationError

from django.utils import timezone

from .models import Journal, Reglage

CHAMPS = (
    ("nom", "Nom de l’agence", "tel qu’il figure sur la carte"),
    ("forme", "Forme et capital", "par exemple : SAS au capital de 10 000 €"),
    ("siege", "Siège", "comme il s’écrira : « Siège : 1 rue… »"),
    ("siren", "SIREN", "neuf chiffres"),
    ("rcs", "Greffe d’immatriculation", "la ville, par exemple : Aix-en-Provence"),
    ("carte", "Carte professionnelle", "son numéro et la chambre de commerce qui l’a délivrée"),
    ("fonds", "Fonds des clients", "« Ne détient aucun fonds pour le compte de ses clients », ou le garant et son adresse"),
    ("mediateur", "Médiateur de la consommation", "son nom et son adresse en ligne"),
    ("bareme", "Barème des honoraires", "l’adresse de la page où il se lit"),
    ("telephone", "Téléphone", ""),
    ("courriel", "Courriel", ""),
)
DUES = ("nom", "forme", "siege", "siren", "rcs", "carte", "fonds", "mediateur", "bareme")
ACTIVITE = "Transactions sur immeubles et fonds de commerce"
LONGUEUR = 250


def valeurs():
    return {cle: Reglage.valeur_de(f"agence_{cle}", "") or "" for cle, _, _ in CHAMPS}


def _prefixe(valeur, debut):
    """« Siège : … », « Carte professionnelle … » : le mot est ajouté s'il n'a pas été saisi."""
    from .models import sans_accents
    return valeur if not valeur or sans_accents(valeur).lower().startswith(sans_accents(debut).lower().split()[0]) else f"{debut} {valeur}"


def carte():
    return _prefixe(valeurs()["carte"], "Carte professionnelle")


def lignes():
    """Les mentions à porter au pied de ce que le client lit."""
    v = valeurs()
    societe = ", ".join(m for m in (v["nom"], v["forme"]) if m)
    immatriculation = " ".join(m for m in (f"SIREN {v['siren']}" if v["siren"] else "",
                                           f"RCS {v['rcs']}" if v["rcs"] else "") if m)
    return [m for m in (societe, _prefixe(v["siege"], "Siège :"), immatriculation,
                        f"{carte()}. {ACTIVITE}" if v["carte"] else "", v["fonds"],
                        f"Médiateur de la consommation : {v['mediateur']}" if v["mediateur"] else "",
                        f"Barème des honoraires : {v['bareme']}" if v["bareme"] else "") if m]


def pied_de_courriel(agent=None):
    """Les lignes du bloc à coller dans la signature de sa messagerie : son nom et son numéro, puis les mêmes
    mentions que partout. Tant que le logiciel n'envoie pas lui-même les courriels, c'est la messagerie qui le porte."""
    v = valeurs()
    nom = (agent.get_full_name() if agent else "") or ""
    telephone = (getattr(agent, "telephone", "") or "") or v["telephone"]
    return [m for m in (nom, telephone) if m] + lignes()


BLOC_CHANGE = "bloc au pied des courriels modifié"


def noter_le_changement_du_bloc(auteur):
    Journal.objects.create(auteur=auteur, par_ia=False, action=BLOC_CHANGE, objet="Agence")


def reglees_le():
    """Le jour où le bloc des courriels a changé pour la dernière fois : qui l'a déjà collé voit s'il doit le recoller.
    Un enregistrement qui ne change rien au bloc ne compte pas."""
    dernier = Journal.objects.filter(action=BLOC_CHANGE).order_by("-quand").first()
    return timezone.localdate(dernier.quand) if dernier else None


BLOC_RECOLLE = "bloc au pied des courriels recollé"


def _dernier_changement():
    return Journal.objects.filter(action=BLOC_CHANGE).order_by("-quand").first()


JAMAIS = timezone.datetime(2000, 1, 1, tzinfo=timezone.get_fixed_timezone(0))


def _reference():
    """Le moment depuis lequel chacun doit avoir collé le bloc : son dernier changement ; ou, si les mentions étaient
    déjà complètes avant que le logiciel ne suive ce bloc, depuis toujours (personne ne l'a encore collé)."""
    dernier = _dernier_changement()
    if dernier:
        return dernier.quand
    return None if manquantes() else JAMAIS


def a_recolle(agent):
    """Vrai si cet agent a dit avoir collé le bloc depuis son dernier changement."""
    depuis = _reference()
    return bool(depuis) and Journal.objects.filter(action=BLOC_RECOLLE, auteur=agent, quand__gte=depuis).exists()


def bloc_a_recoller(agent):
    """La date du dernier changement tant que cet agent n'a pas dit l'avoir recollé : le rappel suit la personne,
    pas le calendrier. Rien tant qu'une mention manque : il n'y a alors rien à copier."""
    depuis = _reference()
    if not depuis or manquantes() or a_recolle(agent):
        return None
    return timezone.localdate(depuis)  # l'an 2000 : le bloc n'a jamais été collé, il n'a pas « changé »


def noter_le_recollage(agent):
    if _reference() and not a_recolle(agent):
        Journal.objects.create(auteur=agent, par_ia=False, action=BLOC_RECOLLE, objet="Agence")


def reste_dans_l_equipe(agents):
    """Pour l'écran du jour du titulaire : les noms de ceux qui n'ont pas recollé, tant qu'il y en a."""
    if not _reference() or manquantes():
        return []
    return a_jour(agents)["restent"]


def a_jour(agents):
    """Où en est l'équipe, pour le titulaire : la phrase, et le nom de ceux à qui le rappeler."""
    agents = list(agents)
    restent = [agent.get_full_name() or agent.username for agent in agents if not a_recolle(agent)]
    faits = len(agents) - len(restent)
    if not restent:
        phrase = "Toute l’équipe a ce bloc dans sa messagerie."
    elif not faits:
        phrase = "Personne n’a encore dit l’avoir collé."
    else:
        phrase = f"{faits} sur {len(agents)} dans l’équipe {'a' if faits == 1 else 'ont'} dit l’avoir collé."
    return {"phrase": phrase, "restent": restent}


def manquantes():
    """Ce que la loi attend et qui n'est pas encore réglé."""
    v = valeurs()
    return [nom for cle, nom, _ in CHAMPS if cle in DUES and not v[cle]]


def regler(auteur, saisie):
    if auteur.role != auteur.Role.TITULAIRE:
        raise ValidationError("Seul le titulaire de la carte règle les mentions de l’agence.")
    propre = {cle: " ".join((saisie.get(cle) or "").split()) for cle, _, _ in CHAMPS}
    if not propre["nom"]:
        raise ValidationError("Le nom de l’agence est obligatoire.")
    for cle, nom, _ in CHAMPS:
        if len(propre[cle]) > LONGUEUR:
            raise ValidationError(f"« {nom} » est trop long ({len(propre[cle])} caractères, {LONGUEUR} au plus) : "
                                  "rien n’a été enregistré.")
    if propre["siren"] and (len(propre["siren"].replace(" ", "")) != 9 or not propre["siren"].replace(" ", "").isdigit()):
        raise ValidationError("Le SIREN compte neuf chiffres.")
    if propre["bareme"] and (not propre["bareme"].startswith("https://") or " " in propre["bareme"]
                             or any(c in propre["bareme"] for c in "<>\"'")):
        raise ValidationError("L’adresse du barème commence par https:// et ne contient pas d’espace.")
    for cle, nom, _ in CHAMPS:
        if propre[cle]:
            Reglage.objects.update_or_create(cle=f"agence_{cle}", defaults={"valeur": propre[cle], "explication": nom})
        else:
            Reglage.objects.filter(cle=f"agence_{cle}").delete()
    Journal.objects.create(auteur=auteur, par_ia=False, action="mentions de l'agence réglées", objet="Agence")
