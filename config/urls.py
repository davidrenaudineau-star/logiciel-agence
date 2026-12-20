from django.contrib import admin
from django.contrib.auth import views as connexion
from django.urls import path
from django.views.generic import RedirectView

from agence import views

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="aujourd_hui")),
    path("connexion/", connexion.LoginView.as_view(template_name="agence/connexion.html"), name="connexion"),
    path("deconnexion/", connexion.LogoutView.as_view(), name="deconnexion"),
    path("agence/", views.aujourd_hui, name="aujourd_hui"),
    path("agence/taches/<int:pk>/faite/", views.tache_faite, name="tache_faite"),
    path("agence/taches/<int:pk>/rouverte/", views.tache_rouverte, name="tache_rouverte"),
    path("agence/taches/<int:pk>/pas-joint/", views.pas_joint, name="pas_joint"),
    path("agence/taches/<int:pk>/joint/", views.appel_abouti, name="appel_abouti"),
    path("agence/taches/nouvelle/", views.nouvelle_tache, name="nouvelle_tache"),
    path("agence/visites/<int:pk>/retour/", views.retour_de_visite, name="retour_de_visite"),
    path("agence/dossiers/", views.dossiers, name="dossiers"),
    path("agence/maisons/<int:pk>/", views.fiche_maison, name="fiche_maison"),
    path("agence/maisons/<int:pk>/estimation/", views.estimation, name="estimation"),
    path("agence/maisons/<int:pk>/estimation/reference/", views.reference, name="reference"),
    path("agence/maisons/<int:pk>/estimation/dossier/", views.dossier_estimation, name="dossier_estimation"),
    path("agence/visites/<int:pk>/modifier/", views.modifier_visite, name="modifier_visite"),
    path("agence/maisons/<int:pk>/pieces/", views.pieces, name="pieces"),
    path("agence/maisons/<int:pk>/pieces/questions/", views.questions_maison, name="questions_maison"),
    path("agence/reglages/termites/", views.reglage_termites, name="reglage_termites"),
    path("agence/maisons/<int:pk>/pieces/rapport/", views.rapport_diagnostics, name="rapport_diagnostics"),
    path("agence/maisons/<int:pk>/pieces/dossier/<slug:pour>/", views.dossier_des_pieces, name="dossier_des_pieces"),
    path("agence/maisons/<int:pk>/pieces/<slug:cle>/", views.piece, name="piece"),
    path("agence/maisons/<int:pk>/pieces/<slug:cle>/fichier/", views.piece_fichier, name="piece_fichier"),
    path("agence/maisons/<int:pk>/pieces/<slug:cle>/fichier/<int:numero>/", views.piece_fichier, name="piece_feuille"),
    path("agence/maisons/<int:pk>/mandat/", views.mandat, name="mandat"),
    path("agence/maisons/<int:pk>/mandat/proprietaire/", views.nouveau_proprietaire, name="nouveau_proprietaire"),
    path("agence/maisons/<int:pk>/mandat/controle/<int:proprietaire>/", views.controle_d_identite,
         name="controle_d_identite"),
    path("agence/personnes/<int:pk>/", views.fiche_personne, name="fiche_personne"),
    path("agence/personnes/<int:pk>/modifier/", views.modifier_personne, name="modifier_personne"),
    path("agence/personnes/<int:pk>/noter/", views.noter, name="noter"),
    path("agence/comptes-rendus/<int:pk>/", views.compte_rendu, name="compte_rendu"),
    path("agence/demandes/", views.demandes, name="demandes"),
    path("agence/demandes/nouvelle/", views.nouvelle_demande, name="nouvelle_demande"),
    path("sante/", views.sante),
    path("admin/", admin.site.urls),
]
