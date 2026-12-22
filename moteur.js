// Moteur : Python + Django + le logiciel CAR SERVICE PLUS, exécutés dans l'appareil (aucun serveur).
importScripts("pyodide/pyodide.js");
let py = null, gerer = null, DEMO = false;
const progres = (texte, pc, detail) => postMessage({ type: "progres", texte, pc, detail });

const PAQUETS_PYODIDE = ["hashlib", "sqlite3", "pillow", "tzdata"];      // fournis avec Pyodide

async function demarrer(demo) {
  DEMO = !!demo;          // démonstration : base en mémoire seulement, jamais enregistrée ni envoyée au serveur
  const t = performance.now(), ms = () => Math.round(performance.now() - t) + " ms";
  progres("Chargement de Python…", 10);
  py = await loadPyodide({ indexURL: "pyodide/" });
  console.log("[carplus] temps : Python", ms());
  progres("Chargement des bibliothèques…", 35, ms());
  const telechargement = fetch("logiciel.zip").then((r) => r.arrayBuffer());   // Django + logiciel précompilés (dernière version, ou copie hors ligne)
  await py.loadPackage(PAQUETS_PYODIDE);
  console.log("[carplus] temps : bibliothèques", ms());
  progres("Chargement du logiciel…", 60, ms());
  py.FS.mkdirTree("/app/donnees");
  py.unpackArchive(await telechargement, "zip", { extractDir: "/" });
  if (!DEMO) {
    py.FS.mount(py.FS.filesystems.IDBFS, {}, "/app/donnees");      // données gardées dans l'appareil
    await new Promise((ok, ko) => py.FS.syncfs(true, (e) => (e ? ko(e) : ok())));
  }
  py.globals.set("_DEMO", DEMO);
  progres("Ouverture de la base de données…", 75, ms());
  console.log("[carplus] temps : fichiers prêts", ms());
  py.runPython(`
import os, sys, io
sys.path.insert(0, "/app")
os.chdir("/app")
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_navigateur"
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"   # un seul utilisateur à la fois dans l'appareil
if _DEMO:
    os.environ["CARPLUS_DEMO"] = "1"                  # démonstration : réglages à part (pas de synchronisation, cookies à part)
_RACINE = "/demo" if _DEMO else "/app"
import time as _t
_t0 = _t.time()
import django
django.setup()
print("[carplus] django.setup", round((_t.time()-_t0)*1000), "ms")
from django.core.management import call_command
# La base n'est vérifiée que si le logiciel a changé (nouvelle version) : démarrage plus rapide
import glob, hashlib
_empreinte = hashlib.sha1("|".join(sorted(glob.glob("/app/garage/migrations/*.py*") + glob.glob("/lib/python3.12/site-packages/django/contrib/*/migrations/*.py*"))).encode() + open("/app/VERSION", "rb").read()).hexdigest()
_marque = "/app/donnees/.base_a_jour"
if not (os.path.exists(_marque) and open(_marque).read() == _empreinte and os.path.exists("/app/donnees/carplus.sqlite3")):
    call_command("migrate", interactive=False, verbosity=0)
    call_command("initialiser", verbosity=0)
    open(_marque, "w").write(_empreinte)
print("[carplus] migrate+initialiser", round((_t.time()-_t0)*1000), "ms")
from django.core.handlers.wsgi import WSGIHandler
_app = WSGIHandler()
from django.conf import settings as _settings
if _settings.SYNCHRO:
    from garage import synchro as _synchro
    _synchro.brancher()        # note chaque modification pour l'envoyer aux autres appareils

def gerer(methode, chemin, requete, entetes, corps, cookies, hote, schema):
    environ = {
        "REQUEST_METHOD": methode, "SCRIPT_NAME": _RACINE, "PATH_INFO": chemin, "QUERY_STRING": requete,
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
  synchro = py.pyimport("garage.synchro");
  console.log("[carplus] temps : Django prêt", ms());
  if (DEMO) {
    progres("Prêt", 100, ms());
    postMessage({ type: "pret", demo: true, synchro: {} });
    return;                // la démo ne se synchronise jamais
  }
  await sauver();
  progres("Prêt", 100, ms());
  postMessage({ type: "pret", synchro: JSON.parse(synchro.etat_json()) });
  annoncer();
  setInterval(() => synchroniser("minuteur"), 20000);
  self.addEventListener("online", () => synchroniser("reseau"));
  synchroniser("demarrage");
}

// ---------------------------------------------------------------- synchronisation avec les autres appareils
const API = new URL("api/", self.location.href).href;
let synchro = null, enCours = false, relancer = false, dernierEtat = "attente", derniereErreur = "", nbReussies = 0;
function annoncer(etat, erreur) {
  if (etat) dernierEtat = etat;
  if (erreur !== undefined) derniereErreur = erreur;
  try { postMessage({ type: "synchro", etat: dernierEtat, erreur: derniereErreur, reussies: nbReussies, info: JSON.parse(synchro.etat_json()) }); } catch (e) {}
}
let minuteurSync = null;
function synchroniserBientot() { clearTimeout(minuteurSync); minuteurSync = setTimeout(() => synchroniser("modification"), 1200); }

async function synchroniser(raison) {
  if (!synchro || DEMO) return;
  if (enCours) { relancer = true; return; }
  const e = JSON.parse(synchro.etat_json());
  if (!e.jeton) { annoncer("non_inscrit"); return; }
  if (self.navigator && navigator.onLine === false) { annoncer("hors_ligne"); return; }
  enCours = true; annoncer("en_cours");
  const h = { Authorization: "Bearer " + e.jeton };
  try {
    // 1. photos nouvelles
    for (const chemin of JSON.parse(synchro.fichiers_a_envoyer_json())) {
      const b = synchro.lire_fichier(chemin);
      if (b) {
        const octets = b.toJs(); b.destroy();
        const r = await fetch(API + "fichier?chemin=" + encodeURIComponent(chemin), { method: "PUT", headers: h, body: octets });
        if (!r.ok) throw new Error("photo " + r.status);
      }
      synchro.fichier_envoye(chemin);
    }
    // 2. envoyer / recevoir, par paquets
    let depuis = e.depuis || 0;
    for (let tour = 0; tour < 100; tour++) {
      const envoi = synchro.preparer(200);
      const r = await fetch(API + "synchro", { method: "POST", headers: { ...h, "Content-Type": "application/json" }, body: '{"depuis":' + depuis + ',"lignes":' + envoi + "}" });
      if (r.status === 401) {          // le serveur ne connaît plus cet appareil : il faudra le relier à nouveau au garage
        synchro.ecrire_etat_json(JSON.stringify({ jeton: null }));
        annoncer("non_inscrit", "Appareil non reconnu par le serveur");
        postMessage({ type: "desinscrit" });
        return;
      }
      if (!r.ok) throw new Error("serveur " + r.status);
      const texte = await r.text();
      synchro.envoyes(envoi);
      const rep = JSON.parse(synchro.appliquer_reponse(texte));
      for (const chemin of rep.manquants) {
        const f = await fetch(API + "fichier?chemin=" + encodeURIComponent(chemin), { headers: h });
        if (f.ok) synchro.ecrire_fichier(chemin, new Uint8Array(await f.arrayBuffer()));
      }
      depuis = rep.seq;
      synchro.ecrire_etat_json(JSON.stringify({ depuis, dernier_ok: Date.now() }));
      if (!rep.encore && synchro.nb_en_attente() === 0) break;
    }
    await sauver();
    nbReussies++;
    annoncer("ok", "");
  } catch (err) {
    annoncer(navigator.onLine === false ? "hors_ligne" : "erreur", String(err && err.message || err));
  } finally {
    enCours = false;
    if (relancer) { relancer = false; synchroniserBientot(); }
  }
}

async function inscrire(m) {
  // Créer le garage (premier appareil) ou rejoindre le garage avec son code
  const r = await fetch(API + (m.mode === "creer" ? "garage/creer" : "garage/rejoindre"), {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code: m.code, nom_appareil: m.nom, nom_garage: "CAR SERVICE PLUS" }) });
  const rep = await r.json().catch(() => ({ erreur: "Réponse illisible du serveur" }));
  if (!r.ok) throw new Error(rep.erreur || ("Erreur " + r.status));
  synchro.inscrire(rep.appareil, rep.jeton, rep.code || String(m.code || "").toUpperCase(), m.mode);
  await sauver();
  await synchroniser("inscription");
  return { ok: true, info: JSON.parse(synchro.etat_json()) };
}

let sauvegardeEnCours = null;
function sauver() {   // recopie la base (et les photos) dans le stockage permanent de l'appareil
  if (DEMO) return Promise.resolve();          // démonstration : rien n'est gardé
  if (sauvegardeEnCours) return sauvegardeEnCours;
  sauvegardeEnCours = new Promise((ok) => py.FS.syncfs(false, () => { sauvegardeEnCours = null; ok(); }));
  return sauvegardeEnCours;
}

onmessage = async (e) => {
  const m = e.data;
  if (m.type === "demarrer") {
    try { await demarrer(m.demo); } catch (err) { postMessage({ type: "erreur", texte: String(err && err.message || err) }); }
    return;
  }
  if (m.type === "inscrire") {
    try { postMessage({ type: "inscription", id: m.id, ...(await inscrire(m)) }); }
    catch (err) { postMessage({ type: "inscription", id: m.id, ok: false, erreur: String(err && err.message || err) }); }
    return;
  }
  if (m.type === "synchroniser") { synchroniser("demande"); return; }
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
      if (r.methode !== "GET") { await sauver(); synchroniserBientot(); }
      postMessage({ type: "reponse", id: m.id, status, entetes: autres, cookies, corps: octets.buffer }, [octets.buffer]);
    } catch (err) {
      const txt = new TextEncoder().encode("<h1>Erreur</h1><pre>" + String(err && err.message || err) + "</pre>");
      postMessage({ type: "reponse", id: m.id, status: 500, entetes: [["Content-Type", "text/html; charset=utf-8"]], cookies: [], corps: txt.buffer }, [txt.buffer]);
    }
  }
};
