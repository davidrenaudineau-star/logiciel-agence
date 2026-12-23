from django.apps import apps
from django.contrib import admin

from .models import AppelIA, EntreeRegistre, Journal


class LectureSeule(admin.ModelAdmin):
    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(EntreeRegistre, LectureSeule)
admin.site.register(Journal, LectureSeule)
admin.site.register(AppelIA, LectureSeule)
for modele in apps.get_app_config("agence").get_models():
    if not admin.site.is_registered(modele):
        admin.site.register(modele)
