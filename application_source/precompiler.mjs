// Précompile Django + le logiciel CAR SERVICE PLUS avec le même Python que l'application (Pyodide),
// pour un démarrage plus rapide. Produit public/logiciel.zip
import { loadPyodide } from "pyodide";
import fs from "node:fs";
const PUB = "/root/navigateur/public/";
const ROUES = "/root/navigateur/wheels/";
const py = await loadPyodide({ indexURL: PUB + "pyodide/" });
for (const w of ["django-5.2.19-py3-none-any.whl", "asgiref-3.13.0-py3-none-any.whl", "sqlparse-0.6.1-py3-none-any.whl", "whitenoise-6.12.0-py3-none-any.whl"]) {
  py.unpackArchive(new Uint8Array(fs.readFileSync(ROUES + w)), "zip", { extractDir: "/lib/python3.12/site-packages" });
}
py.FS.mkdirTree("/app");
py.unpackArchive(new Uint8Array(fs.readFileSync("/root/navigateur/build.zip")), "zip", { extractDir: "/app" });
py.runPython(`
import compileall, os, shutil, zipfile, re
SP = "/lib/python3.12/site-packages"
# parties de Django jamais utilisées par le logiciel
for d in ["django/contrib/gis", "django/contrib/postgres", "django/contrib/admindocs", "django/contrib/sitemaps",
          "django/contrib/syndication", "django/contrib/redirects", "django/contrib/flatpages", "django/db/backends/mysql",
          "django/db/backends/oracle", "django/db/backends/postgresql"]:
    shutil.rmtree(os.path.join(SP, d), ignore_errors=True)
for base in ["django/conf/locale", "django/contrib/admin/locale", "django/contrib/auth/locale", "django/contrib/contenttypes/locale",
             "django/contrib/humanize/locale", "django/contrib/sessions/locale", "django/contrib/messages/locale"]:
    p = os.path.join(SP, base)
    if os.path.isdir(p):
        for x in os.listdir(p):
            if os.path.isdir(os.path.join(p, x)) and x not in ("fr", "en"):
                shutil.rmtree(os.path.join(p, x))
cibles = [SP + "/django", SP + "/asgiref", SP + "/sqlparse", SP + "/whitenoise", "/app"]
for c in cibles:
    compileall.compile_dir(c, quiet=1, legacy=True, optimize=0)
z = zipfile.ZipFile("/logiciel.zip", "w", zipfile.ZIP_DEFLATED, compresslevel=9)
n = 0
for c in cibles + [SP + "/" + d for d in os.listdir(SP) if d.endswith(".dist-info") and re.match(r"(django|asgiref|sqlparse|whitenoise)-", d, re.I)]:
    for r, ds, fs_ in os.walk(c):
        if "__pycache__" in r: continue
        for f in fs_:
            chemin = os.path.join(r, f)
            if f.endswith(".py") and os.path.exists(chemin + "c"):
                continue                      # on garde seulement la version compilée
            z.write(chemin, chemin.lstrip("/")); n += 1
z.close()
print("fichiers :", n)
`);
fs.writeFileSync(PUB + "logiciel.zip", py.FS.readFile("/logiciel.zip"));
console.log("logiciel.zip :", (fs.statSync(PUB + "logiciel.zip").size / 1e6).toFixed(2), "Mo");
