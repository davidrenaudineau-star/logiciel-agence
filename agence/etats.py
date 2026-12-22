"""Les trois lignes d'états : le mandat, l'annonce, la vente.

Une seule ligne ne suffit pas : une vente peut échouer alors que le mandat continue.
Chaque sortie et chaque retour en arrière porte un motif, et tout changement va au journal.
"""

from django.core.exceptions import ValidationError

from .models import Annonce, Journal, Mandat, Vente

M, A, V = Mandat.Etat, Annonce.Etat, Vente.Etat

PASSAGES = {
    Mandat: {
        M.DEMANDE: {M.RENDEZ_VOUS, M.HORS_SEGMENT, M.A_SUIVRE},
        M.RENDEZ_VOUS: {M.ESTIMEE, M.A_SUIVRE, M.HORS_SEGMENT},
        M.ESTIMEE: {M.SIGNE, M.A_SUIVRE},
        M.A_SUIVRE: {M.RENDEZ_VOUS, M.ESTIMEE, M.SIGNE},
        M.SIGNE: {M.RETRACTE, M.TERMINE, M.VENDU},
        M.RETRACTE: set(),
        M.TERMINE: {M.VENDU},  # l'acte d'une vente née pendant le mandat
        M.VENDU: set(),
        M.HORS_SEGMENT: set(),
    },
    Annonce: {
        A.PREPARATION: {A.AVANT_PREMIERE, A.EN_LIGNE, A.RETIREE},
        A.AVANT_PREMIERE: {A.EN_LIGNE, A.SUSPENDUE, A.RETIREE},
        A.EN_LIGNE: {A.SUSPENDUE, A.RETIREE},
        A.SUSPENDUE: {A.EN_LIGNE, A.RETIREE},
        A.RETIREE: {A.PREPARATION},  # rouverte, tant que le mandat court : tout est à revalider
    },
    Vente: {
        V.OFFRE_ACCEPTEE: {V.COMPROMIS, V.OFFRE_ABANDONNEE, V.ANNULEE},
        V.COMPROMIS: {V.ACTE, V.RETRACTATION, V.PRET_REFUSE, V.PREEMPTION, V.ANNULEE},
        V.ACTE: set(),
        V.OFFRE_ABANDONNEE: set(),
        V.RETRACTATION: set(),
        V.PRET_REFUSE: set(),
        V.PREEMPTION: set(),
        V.ANNULEE: set(),
    },
}

MOTIF_OBLIGATOIRE = {
    M.RETRACTE, M.TERMINE, M.A_SUIVRE, M.HORS_SEGMENT,
    A.SUSPENDUE, A.RETIREE,
    V.OFFRE_ABANDONNEE, V.RETRACTATION, V.PRET_REFUSE, V.PREEMPTION, V.ANNULEE,
}

VENTE_ECHOUEE = {V.OFFRE_ABANDONNEE, V.RETRACTATION, V.PRET_REFUSE, V.PREEMPTION, V.ANNULEE}


def changer_etat(fiche, nouvel_etat, auteur, motif=""):
    """Change l'état d'un mandat, d'une annonce ou d'une vente, si le passage est permis."""
    permis = PASSAGES[type(fiche)][fiche.etat]
    if nouvel_etat not in permis:
        raise ValidationError(f"Passage impossible de « {fiche.etat} » à « {nouvel_etat} ».")
    if nouvel_etat in MOTIF_OBLIGATOIRE and not motif.strip():
        raise ValidationError("Ce changement demande un motif.")
    ancien = fiche.etat
    fiche.etat = nouvel_etat
    fiche.motif_etat = motif
    fiche.save(update_fields=["etat", "motif_etat"])
    Journal.objects.create(
        auteur=auteur,
        action="changement d'état",
        objet=f"{type(fiche).__name__} {fiche.pk}",
        detail=f"{ancien} → {nouvel_etat}. {motif}".strip(),
    )
    if isinstance(fiche, Mandat) and ancien == M.SIGNE and nouvel_etat != M.SIGNE:
        from . import annonces  # ici pour éviter un import en rond
        annonces.quand_le_mandat_cesse(fiche, auteur)
    return fiche


def frise_vendeur(mandat):
    """La frise unique que voit le vendeur, calculée à partir des trois lignes."""
    vente = mandat.ventes.exclude(etat__in=VENTE_ECHOUEE).order_by("-pk").first()
    if vente:
        return vente.get_etat_display()
    if mandat.etat == M.SIGNE:
        annonce = getattr(mandat, "annonce", None)
        if annonce:
            return annonce.get_etat_display()
    return mandat.get_etat_display()
