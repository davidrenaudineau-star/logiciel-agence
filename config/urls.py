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
    path("agence/comptes-rendus/<int:pk>/", views.compte_rendu, name="compte_rendu"),
    path("agence/demandes/", views.demandes, name="demandes"),
    path("agence/demandes/nouvelle/", views.nouvelle_demande, name="nouvelle_demande"),
    path("sante/", views.sante),
    path("admin/", admin.site.urls),
]
