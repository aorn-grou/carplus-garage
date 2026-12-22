// Service worker : garde l'application dans l'appareil (marche sans Internet)
// et transmet chaque page du logiciel (/app/...) au moteur qui tourne dans la coquille.
const VERSION = "1.16-1797938706";
const CACHE = "carplus-" + VERSION;
const COQUILLE = ["./", "index.html", "coquille.js", "moteur.js", "manifest.webmanifest", "logo_csp.png", "icone512.png", "logiciel.zip",
  "pyodide/pyodide.js", "pyodide/pyodide.asm.js", "pyodide/pyodide.asm.wasm", "pyodide/python_stdlib.zip", "pyodide/pyodide-lock.json",
  "pyodide/openssl-1.1.1w.zip", "pyodide/hashlib-1.0.0-cp312-cp312-pyodide_2024_0_wasm32.whl", "pyodide/sqlite3-1.0.0-cp312-cp312-pyodide_2024_0_wasm32.whl", "pyodide/pillow-10.2.0-cp312-cp312-pyodide_2024_0_wasm32.whl",
  "pyodide/tzdata-2024.1-py2.py3-none-any.whl"];

const CHANGEANTS = ["./", "index.html", "coquille.js", "moteur.js", "manifest.webmanifest", "logiciel.zip"];
self.addEventListener("install", (e) => {
  // Nouvelle version : on ne retélécharge que le logiciel ; Python et les bibliothèques (qui ne changent pas) sont repris de l'appareil
  e.waitUntil((async () => {
    const c = await caches.open(CACHE);
    await Promise.all(COQUILLE.map(async (f) => {
      if (!CHANGEANTS.includes(f)) {
        const deja = await caches.match(f);
        if (deja) { await c.put(f, deja); return; }
      }
      const rep = await fetch(f, { cache: "no-cache" });
      if (!rep.ok) throw new Error(f + " " + rep.status);
      await c.put(f, rep);
    }));
    await self.skipWaiting();
  })());
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k.startsWith("carplus-") && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

// La fenêtre qui fait tourner le bon moteur : le vrai garage (/app/) ou la démonstration (/demo/, fenêtre « ?demo »).
// Les deux ne se mélangent jamais, même ouverts en même temps dans deux onglets.
async function coquille(demo) {
  const fenetres = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  return fenetres.find((c) => {
    const u = new URL(c.url);
    return !u.pathname.includes("/app/") && !u.pathname.includes("/demo/") && u.searchParams.has("demo") === demo;
  });
}

async function versLeMoteur(request, base, demo) {
  const url = new URL(request.url);
  const chemin = url.pathname.slice(base.length - 1);          // « /app/clients/ » → « /clients/ »
  const corps = ["GET", "HEAD"].includes(request.method) ? null : await request.arrayBuffer();
  const entetes = [];
  request.headers.forEach((v, k) => entetes.push([k, v]));
  const c = await coquille(demo);
  if (!c) return new Response("Ouvrez l'application depuis son icône.", { status: 503, headers: { "Content-Type": "text/plain; charset=utf-8" } });
  const rep = await new Promise((ok) => {
    const canal = new MessageChannel();
    canal.port1.onmessage = (e) => ok(e.data);
    c.postMessage({ type: "requete", requete: { methode: request.method, chemin, requete: url.search.slice(1), entetes, corps, hote: url.host, schema: url.protocol.replace(":", "") } },
      [canal.port2].concat(corps ? [corps] : []));
  });
  const h = new Headers();
  for (const [k, v] of rep.entetes) {
    if (k.toLowerCase() === "location") h.set(k, new URL(v, url).href);
    else h.append(k, v);
  }
  if (rep.status >= 300 && rep.status < 400 && h.get("location")) return Response.redirect(h.get("location"), rep.status === 301 ? 301 : 302);
  return new Response([204, 304].includes(rep.status) ? null : rep.corps, { status: rep.status, headers: h });
}

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (url.origin !== location.origin) return;
  if (url.pathname.includes("/api/")) return;                       // serveur de synchronisation : jamais en cache
  const base = new URL("./", self.registration.scope).pathname;     // ex. « / » ou « /carplus/ »
  const app = base + "app/", demo = base + "demo/";
  const racine = url.pathname.startsWith(demo) ? demo : app;
  if (url.pathname.startsWith(racine + "static/")) {                 // fichiers du design : servis directement
    const f = base + "static-files/" + url.pathname.slice((racine + "static/").length);
    e.respondWith(caches.match(f).then((r) => r || fetch(f).then((rep) => { const copie = rep.clone(); caches.open(CACHE).then((c) => c.put(f, copie)); return rep; })));
    return;
  }
  if (url.pathname.startsWith(app)) { e.respondWith(versLeMoteur(e.request, app, false)); return; }
  if (url.pathname.startsWith(demo)) { e.respondWith(versLeMoteur(e.request, demo, true)); return; }
  // Un lien du logiciel qui sortirait de /app/ (adresse écrite en dur) : on le remet dans le logiciel
  if (e.request.mode === "navigate" && e.request.destination === "iframe") {
    e.respondWith(Response.redirect(app + url.pathname.slice(base.length) + url.search, 302));
    return;
  }
  const nom = url.pathname.slice(base.length);
  if (["", "index.html", "coquille.js", "moteur.js", "logiciel.zip", "manifest.webmanifest"].includes(nom)) {
    e.respondWith(reseauPuisCache(e.request));     // le logiciel : toujours la dernière version s'il y a Internet
    return;
  }
  e.respondWith(caches.match(e.request, { ignoreSearch: true }).then((r) => r || fetch(e.request)));   // Python, bibliothèques : ne changent pas
});

async function reseauPuisCache(request) {
  try {
    const controle = new AbortController();
    const minuterie = setTimeout(() => controle.abort(), 6000);       // connexion trop lente : on prend la copie de l'appareil
    const rep = await fetch(request, { cache: "no-cache", signal: controle.signal });
    clearTimeout(minuterie);
    if (rep.ok) { const copie = rep.clone(); caches.open(CACHE).then((c) => c.put(request, copie)); return rep; }
    throw new Error(rep.status);
  } catch (err) {
    return (await caches.match(request, { ignoreSearch: true })) || Response.error();
  }
}
