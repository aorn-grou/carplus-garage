#!/bin/bash
# Prépare le dossier public/ à partir du logiciel (/root/carplus) — aucune modification du logiciel.
set -e
cd "$(dirname "$0")"
SRC=/root/carplus
rm -rf build build.zip public/app.zip public/wheels public/logiciel.zip public/static-files && mkdir -p build
cp -r $SRC/config $SRC/garage $SRC/manage.py $SRC/VERSION build/
find build -name __pycache__ -prune -exec rm -rf {} +
(cd build && python3 -c "
import zipfile,os
z=zipfile.ZipFile('../build.zip','w',zipfile.ZIP_DEFLATED,compresslevel=9)
for r,d,f in os.walk('.'):
    for x in f:
        if '/static/' in r+'/' and r.startswith('./garage/static') and x != 'logo_csp_420.webp': continue
        z.write(os.path.join(r,x))
")
(cd $SRC && DJANGO_SETTINGS_MODULE=config.settings python3 -c "
import django,os;django.setup()
from django.conf import settings
from django.core.management import call_command
settings.STATIC_ROOT='/root/navigateur/public/static-files'
call_command('collectstatic',interactive=False,verbosity=0)")
(cd /root/precompil && node precompiler.mjs)       # Django + logiciel précompilés → public/logiciel.zip
# Pour les appareils qui ont encore la toute première version : ils peuvent démarrer une dernière fois avant de se mettre à jour
cp build.zip public/app.zip && rm -rf public/wheels && cp -r wheels public/wheels
VERSION=$(cat $SRC/VERSION)
sed -i "s/^const VERSION = .*/const VERSION = \"$VERSION-$(date +%s)\";/" public/sw.js
du -sh public/logiciel.zip public/static-files
