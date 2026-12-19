from django.db import connection
from django.http import JsonResponse


def sante(request):
    """Page de contrôle : répond « ok » si l'application tourne et si la base répond."""
    try:
        with connection.cursor() as curseur:
            curseur.execute("SELECT 1")
        return JsonResponse({"etat": "ok"})
    except Exception:
        return JsonResponse({"etat": "base injoignable"}, status=503)
