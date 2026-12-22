"""Réglages quand le logiciel tourne dans le navigateur (application installable, hors ligne).
Tout le reste est identique à la version locale."""
from .settings import *  # noqa

MEDIA_URL = "media/"          # relatif : suit le préfixe /app/
STATIC_URL = "static/"
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = False
MIDDLEWARE = [m for m in MIDDLEWARE if "whitenoise" not in m]   # les fichiers statiques sont servis par l'application
PASSWORD_HASHERS = ["django.contrib.auth.hashers.PBKDF2PasswordHasher"]
X_FRAME_OPTIONS = "SAMEORIGIN"     # la coquille de l'application affiche le logiciel dans un cadre
# Les erreurs s'affichent dans la console du navigateur (pour le dépannage)
LOGGING = {"version": 1, "disable_existing_loggers": False,
           "handlers": {"console": {"class": "logging.StreamHandler"}},
           "loggers": {"django.request": {"handlers": ["console"], "level": "ERROR"}}}

# Plusieurs appareils (PC, tablette, téléphones) partagent les mêmes données, même hors ligne
SYNCHRO = True

NAVIGATEUR = True
# Démonstration : base d'exemple gardée seulement en mémoire, jamais envoyée au serveur, effacée en quittant.
# Elle a ses propres cookies de session : elle ne touche pas à la session du vrai garage.
import os as _os
DEMO = _os.environ.get("CARPLUS_DEMO") == "1"
if DEMO:
    SYNCHRO = False
    SESSION_COOKIE_NAME = "carplus_demo_session"
    CSRF_COOKIE_NAME = "carplus_demo_csrf"

# Dans le navigateur (Python WebAssembly), Django croit que l'année n'est pas complétée par des zéros et remplace « %Y »
# par « %04Y », que ce Python ne comprend pas : les champs date restaient vides (« %04Y-12-22 »). Les années du logiciel
# ont toujours 4 chiffres : on garde le format tel quel.
from django.utils import formats as _formats
_formats.sanitize_strftime_format = lambda fmt: fmt
