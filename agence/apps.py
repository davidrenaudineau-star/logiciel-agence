from django.apps import AppConfig


class AgenceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "agence"

    def ready(self):
        from . import constats  # noqa: F401  (branche la fermeture des relances à l'enregistrement d'un mandat ou d'une vente)
