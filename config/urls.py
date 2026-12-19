from django.contrib import admin
from django.urls import path

from agence.views import sante

urlpatterns = [
    path("sante/", sante),
    path("admin/", admin.site.urls),
]
