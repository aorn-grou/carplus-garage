// Coquille de l'application : fait tourner le logiciel (Python/Django) dans un Web Worker,
// et le service worker lui transmet chaque page demandée par l'iframe.
(function () {
  // Jamais la coquille dans le cadre du logiciel : on renvoie le cadre vers le logiciel
  if (window.top !== window) { location.replace(new URL("app" + location.pathname + location.search, location.origin)); return; }
  const $ = (id) => document.getElementById(id);
  // Démonstration (adresse « ?demo ») : base d'exemple à part, en mémoire, effacée en quittant ; rien n'est envoyé au serveur
  const DEMO = new URLSearchParams(location.search).has("demo");
  if (DEMO) document.title = "CAR SERVICE PLUS — Démo";
  const SIMPLE = (t) => (/^(Téléchargement|Le logiciel n|Navigateur|Erreur)/.test(t) ? t : "Ouverture…");
  const etat = (t, pc, d) => {
    $("etat").textContent = SIMPLE(t); if (pc != null) $("prog").style.width = pc + "%";
    $("detail").textContent = d || ""; $("detail").hidden = !/^(Téléchargement|Le logiciel n|Navigateur|Erreur)/.test(t);
    if (d) console.log("[carplus]", t, d);
  };
  const t0 = performance.now();

  // ---- Installation de l'application (icône sur le bureau / l'écran d'accueil)
  let propositionInstall = null, installee = false;
  window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); propositionInstall = e; });
  window.addEventListener("appinstalled", () => { installee = true; propositionInstall = null; });
  let etatSynchro = { etat: "attente", info: {} };
  window.carplus = {
    synchro() { return etatSynchro; },
    synchroniser() { moteur.postMessage({ type: "synchroniser" }); },
    etat() {
      const ua = navigator.userAgent;
      if (installee || matchMedia("(display-mode: standalone)").matches || navigator.standalone) return "installee";
      if (propositionInstall) return "pret";
      if (/iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)) return "ios";
      if (/Macintosh/.test(ua) && /Safari/.test(ua) && !/Chrome|Chromium|Edg/.test(ua)) return "mac";
      if (/Android/.test(ua)) return "android";
      return "pc";
    },
    async installer() {
      if (!propositionInstall) return "indisponible";
      propositionInstall.prompt();
      const choix = await propositionInstall.userChoice;
      if (choix.outcome === "accepted") installee = true;
      propositionInstall = null;
      return choix.outcome;
    },
  };
  // Fond du cadre de la même couleur que le thème choisi (clair / sombre) : aucun flash entre deux pages
  function fondDuTheme() {
    let t = null; try { t = localStorage.getItem("carplus-theme"); } catch (e) {}
    const sombre = t === "sombre" || (t !== "clair" && matchMedia("(prefers-color-scheme: dark)").matches);
    const f = $("app");
    f.style.background = sombre ? "#0f1216" : "#f2f4f7";
    f.style.colorScheme = document.documentElement.style.colorScheme = sombre ? "dark" : "light";
  }
  // Après chaque page : on recopie exactement le fond de la page (et la colonne du menu) dans le fond du cadre.
  // Pendant le court instant entre deux pages, on voit donc la même image qu'avant, sans flash.
  function fondDeLaPage() {
    const f = $("app");
    try {
      const d = f.contentDocument, side = d && d.querySelector(".side");
      const fond = getComputedStyle(d.body).backgroundColor;
      f.style.colorScheme = document.documentElement.style.colorScheme = getComputedStyle(d.documentElement).colorScheme || "light";
      if (side && side.getBoundingClientRect().right > 0 && getComputedStyle(side).position !== "fixed") {
        const w = Math.round(side.getBoundingClientRect().right), c = getComputedStyle(side).backgroundColor;
        f.style.background = `linear-gradient(to right, ${c} ${w}px, ${fond} ${w}px)`;
      } else f.style.background = fond;
    } catch (e) { fondDuTheme(); }
  }
  fondDuTheme();
  window.addEventListener("storage", fondDuTheme);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", fondDuTheme);
  $("app").addEventListener("load", () => { fondDeLaPage(); setTimeout(fondDeLaPage, 400); });
  window.addEventListener("resize", () => setTimeout(fondDeLaPage, 100));
  const moteur = new Worker("moteur.js");
  let pret = false, attente = [], n = 0, rappels = {};

  function lireCookies() { return document.cookie; }
  function ecrireCookies(liste) {
    for (const c of liste) {
      // on garde nom=valeur ; path et max-age ; pas de HttpOnly (impossible ici, l'appareil est privé)
      const parts = c.split(";").map((s) => s.trim());
      const garder = parts.filter((p, i) => i === 0 || /^(path|max-age|expires|samesite)=/i.test(p));
      document.cookie = garder.join("; ");
    }
  }

  moteur.onmessage = (e) => {
    const m = e.data;
    if (m.type === "progres") etat(m.texte, m.pc, m.detail);
    else if (m.type === "pret") {
      pret = true;
      etat("Prêt", 100, `Démarré en ${((performance.now() - t0) / 1000).toFixed(1)} s`);
      console.log("[carplus] moteur prêt en", ((performance.now() - t0) / 1000).toFixed(1), "s");
      attente.forEach((f) => f()); attente = [];
      if (DEMO) { ouvrirLogiciel("demo/demo/entrer/"); return; }
      if (!m.synchro || !m.synchro.jeton) { configurerAppareil(); return; }   // appareil pas encore relié au garage
      ouvrirLogiciel();
    } else if (m.type === "synchro") {
      etatSynchro = { etat: m.etat, erreur: m.erreur, reussies: m.reussies || 0, info: m.info || {} };
    } else if (m.type === "desinscrit") {
      configurerAppareil();
    } else if (m.type === "inscription") {
      const r = rappels["i" + m.id]; delete rappels["i" + m.id]; r && r(m);
    }
    else if (m.type === "reponse") {
      const r = rappels[m.id]; delete rappels[m.id];
      if (m.cookies && m.cookies.length) ecrireCookies(m.cookies);
      r && r(m);
    } else if (m.type === "erreur") {
      etat("Le logiciel n'a pas pu démarrer", 0, m.texte);
      console.error("[carplus]", m.texte);
    }
  };

  function ouvrirLogiciel(chemin) {
    $("config").hidden = true;
    $("app").src = chemin || "app/";
    $("app").addEventListener("load", () => {
        $("app").style.display = "block"; $("attente").classList.add("fini");
        setTimeout(() => { $("attente").style.display = "none"; }, 260);
      }, { once: true });
  }

  // ---- Premier lancement sur cet appareil : créer le garage ou le rejoindre avec le code du garage
  async function configurerAppareil() {
    $("attente").style.display = "none";
    const c = $("config"); c.hidden = false;
    const msg = (t, err) => { $("cfg-msg").textContent = t; $("cfg-msg").className = err ? "msg err" : "msg"; };
    let garageExiste = null, ouvert = false;
    try {
      const r = await fetch("api/etat", { cache: "no-store" });
      const etatServeur = await r.json();
      garageExiste = etatServeur.garage; ouvert = !!etatServeur.ouvert;
      $("cfg-hors").hidden = true;
    } catch (e) { $("cfg-hors").hidden = false; }
    $("bloc-creer").hidden = garageExiste !== false;
    $("bloc-rejoindre").hidden = garageExiste === false;
    $("cfg-zone-code").hidden = ouvert;                  // période de test : pas de code à taper
    $("cfg-reessayer").onclick = () => configurerAppareil();
    $("cfg-demo").onclick = () => { location.href = "./?demo"; };
    const nomAppareil = () => ($("cfg-nom").value.trim() || (/Android|iPhone|iPad/.test(navigator.userAgent) ? "Tablette / téléphone" : "Ordinateur"));
    const envoyer = (mode) => new Promise((ok) => {
      const id = ++n; rappels["i" + id] = ok;
      moteur.postMessage({ type: "inscrire", id, mode, code: $("cfg-code").value, nom: nomAppareil() });
    });
    const agir = async (mode, bouton) => {
      bouton.disabled = true; msg(mode === "creer" ? "Création du garage…" : "Connexion au garage et récupération des données…");
      const r = await envoyer(mode);
      bouton.disabled = false;
      if (!r.ok) { msg(r.erreur, true); return; }
      msg("C'est fait !"); ouvrirLogiciel();
    };
    $("cfg-creer").onclick = (e) => agir("creer", e.currentTarget);
    $("cfg-rejoindre").onclick = (e) => {
      if (!ouvert && $("cfg-code").value.replace(/[^A-Za-z0-9]/g, "").length < 8) { msg("Tapez le code du garage (8 caractères, ex. 7H4C-5UHF).", true); return; }
      agir("rejoindre", e.currentTarget);
    };
  }

  // Demande venant du service worker (une page, un formulaire, un clic HTMX…)
  navigator.serviceWorker.addEventListener("message", (e) => {
    if (!e.data || e.data.type !== "requete") return;
    const port = e.ports[0];
    const envoyer = () => {
      const id = ++n;
      rappels[id] = (rep) => port.postMessage(rep, rep.corps ? [rep.corps] : []);
      const req = e.data.requete;
      req.cookies = lireCookies();
      moteur.postMessage({ type: "requete", id, requete: req }, req.corps ? [req.corps] : []);
    };
    pret ? envoyer() : attente.push(envoyer);
  });

  // F5 / Ctrl+R : on recharge seulement la page affichée (instantané), sans redémarrer tout le logiciel
  window.carplusRecharger = () => { try { $("app").contentWindow.location.reload(); } catch (e) { location.reload(); } };
  document.addEventListener("keydown", (e) => {
    if (pret && (e.key === "F5" || ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "r")) && !e.shiftKey) { e.preventDefault(); window.carplusRecharger(); }
  });

  // Nouvelle version installée pendant que l'application est ouverte
  let dejaControle = !!navigator.serviceWorker.controller;
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (!dejaControle) { dejaControle = true; return; }      // toute première installation
    if (!pret) { location.reload(); return; }                 // encore sur l'écran d'ouverture : on prend la nouvelle version tout de suite
    const b = document.createElement("div");
    b.id = "maj";
    b.innerHTML = '<span>Une nouvelle version du logiciel est prête.</span><button type="button">Mettre à jour</button>';
    b.querySelector("button").onclick = () => location.reload();
    document.body.appendChild(b);
  });

  async function demarrer() {
    if (!("serviceWorker" in navigator)) { etat("Navigateur trop ancien", 0, "Utilisez Chrome à jour."); return; }
    etat("Préparation…", 3);
    const premiere = !navigator.serviceWorker.controller;
    if (premiere) etat("Téléchargement de l'application…", 5, "Environ 29 Mo, une seule fois. Cela peut prendre quelques minutes selon la connexion.");
    const inscription = await navigator.serviceWorker.register("sw.js");
    inscription.update().catch(() => {});                    // cherche tout de suite une nouvelle version
    setInterval(() => inscription.update().catch(() => {}), 30 * 60 * 1000);
    await navigator.serviceWorker.ready;
    if (!navigator.serviceWorker.controller) {          // première visite : la page doit être contrôlée par le service worker
      await new Promise((ok) => { navigator.serviceWorker.addEventListener("controllerchange", ok, { once: true }); setTimeout(ok, 3000); });
      if (!navigator.serviceWorker.controller) { location.reload(); return; }
    }
    // Les données du garage ne doivent jamais être effacées par le navigateur, même si l'appareil manque de place
    if (!DEMO) try { if (navigator.storage && navigator.storage.persist) navigator.storage.persist().then((ok) => console.log("[carplus] stockage permanent :", ok)); } catch (e) {}
    moteur.postMessage({ type: "demarrer", demo: DEMO });
  }
  demarrer().catch((err) => etat("Erreur au démarrage", 0, String(err)));
})();
