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
