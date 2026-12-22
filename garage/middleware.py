from django.conf import settings
from django.shortcuts import redirect
from django.urls import get_script_prefix

LIBRES = ("/connexion/", "/static/", "/premier-demarrage/", "/demo/")


class ConnexionObligatoire:
    """Toutes les pages demandent d'être connecté."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # path_info : marche aussi quand le logiciel tourne sous un préfixe (version application / hors ligne)
        if not request.user.is_authenticated and not request.path_info.startswith(LIBRES):
            from django.contrib.auth import get_user_model
            if not get_user_model().objects.filter(is_superuser=True).exists():      # tout premier lancement chez le client
                return redirect(get_script_prefix() + "premier-demarrage/")
            return redirect(f"{get_script_prefix()}connexion/?next={request.path}")
        return self.get_response(request)
