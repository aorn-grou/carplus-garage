// Moteur : Python + Django + le logiciel CAR SERVICE PLUS, exécutés dans l'appareil (aucun serveur).
importScripts("pyodide/pyodide.js");
let py = null, gerer = null;
const progres = (texte, pc, detail) => postMessage({ type: "progres", texte, pc, detail });

const PAQUETS_PYODIDE = ["hashlib", "sqlite3", "pillow", "tzdata"];      // fournis avec Pyodide
const ROUES = ["wheels/django-5.2.19-py3-none-any.whl", "wheels/asgiref-3.13.0-py3-none-any.whl",
  "wheels/sqlparse-0.6.1-py3-none-any.whl", "wheels/whitenoise-6.12.0-py3-none-any.whl"];

async function demarrer() {
  const t = performance.now(), ms = () => Math.round(performance.now() - t) + " ms";
  progres("Chargement de Python…", 10);
  py = await loadPyodide({ indexURL: "pyodide/" });
  progres("Chargement des bibliothèques…", 35, ms());
  await py.loadPackage(PAQUETS_PYODIDE);
  await py.loadPackage(ROUES.map((r) => new URL(r, location.href).href));
  progres("Chargement du logiciel…", 60, ms());
  const zip = await (await fetch("app.zip")).arrayBuffer();     // le service worker donne la dernière version (ou la copie hors ligne)
  py.FS.mkdirTree("/app/donnees");
  py.unpackArchive(zip, "zip", { extractDir: "/app" });
  py.FS.mount(py.FS.filesystems.IDBFS, {}, "/app/donnees");      // données gardées dans l'appareil
  await new Promise((ok, ko) => py.FS.syncfs(true, (e) => (e ? ko(e) : ok())));
  progres("Ouverture de la base de données…", 75, ms());
  py.runPython(`
import os, sys, io
sys.path.insert(0, "/app")
os.chdir("/app")
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_navigateur"
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"   # un seul utilisateur à la fois dans l'appareil
import django
django.setup()
from django.core.management import call_command
call_command("migrate", interactive=False, verbosity=0)
call_command("initialiser", verbosity=0)
from django.core.handlers.wsgi import WSGIHandler
_app = WSGIHandler()

def gerer(methode, chemin, requete, entetes, corps, cookies, hote, schema):
    environ = {
        "REQUEST_METHOD": methode, "SCRIPT_NAME": "/app", "PATH_INFO": chemin, "QUERY_STRING": requete,
        "SERVER_NAME": hote.split(":")[0], "SERVER_PORT": (hote.split(":") + ["443" if schema == "https" else "80"])[1], "HTTP_HOST": hote, "SERVER_PROTOCOL": "HTTP/1.1",
        "wsgi.version": (1, 0), "wsgi.url_scheme": schema, "wsgi.input": io.BytesIO(bytes(corps) if corps else b""),
        "wsgi.errors": sys.stderr, "wsgi.multithread": False, "wsgi.multiprocess": False, "wsgi.run_once": False,
        "HTTP_COOKIE": cookies or "",
    }
    for k, v in entetes:
        k = k.upper().replace("-", "_")
        if k == "CONTENT_TYPE": environ["CONTENT_TYPE"] = v
        elif k == "CONTENT_LENGTH": environ["CONTENT_LENGTH"] = v
        elif k not in ("COOKIE", "HOST"): environ["HTTP_" + k] = v
    if corps and "CONTENT_LENGTH" not in environ: environ["CONTENT_LENGTH"] = str(len(corps))
    etat = {}
    def start_response(status, headers, exc_info=None):
        etat["status"], etat["headers"] = status, headers
    morceaux = _app(environ, start_response)
    try:
        sortie = b"".join(morceaux)
    finally:
        if hasattr(morceaux, "close"): morceaux.close()
    return int(etat["status"].split()[0]), [list(h) for h in etat["headers"]], sortie
`);
  gerer = py.globals.get("gerer");
  await sauver();
  progres("Prêt", 100, ms());
  postMessage({ type: "pret" });
}

let sauvegardeEnCours = null;
function sauver() {   // recopie la base (et les photos) dans le stockage permanent de l'appareil
  if (sauvegardeEnCours) return sauvegardeEnCours;
  sauvegardeEnCours = new Promise((ok) => py.FS.syncfs(false, () => { sauvegardeEnCours = null; ok(); }));
  return sauvegardeEnCours;
}

onmessage = async (e) => {
  const m = e.data;
  if (m.type === "demarrer") {
    try { await demarrer(); } catch (err) { postMessage({ type: "erreur", texte: String(err && err.message || err) }); }
    return;
  }
  if (m.type === "requete") {
    const r = m.requete, t = performance.now();
    try {
      const res = gerer(r.methode, r.chemin, r.requete, r.entetes, r.corps ? new Uint8Array(r.corps) : null, r.cookies, r.hote, r.schema);
      const [status, headers, corps] = res.toJs({ create_proxies: false });
      res.destroy();
      const octets = corps.slice ? corps.slice() : new Uint8Array(corps);
      const cookies = headers.filter((h) => h[0].toLowerCase() === "set-cookie").map((h) => h[1]);
      const autres = headers.filter((h) => h[0].toLowerCase() !== "set-cookie");
      autres.push(["X-Carplus-Ms", String(Math.round(performance.now() - t))]);
      if (r.methode !== "GET") await sauver();
      postMessage({ type: "reponse", id: m.id, status, entetes: autres, cookies, corps: octets.buffer }, [octets.buffer]);
    } catch (err) {
      const txt = new TextEncoder().encode("<h1>Erreur</h1><pre>" + String(err && err.message || err) + "</pre>");
      postMessage({ type: "reponse", id: m.id, status: 500, entetes: [["Content-Type", "text/html; charset=utf-8"]], cookies: [], corps: txt.buffer }, [txt.buffer]);
    }
  }
};
