// ---- « Installer l'application » : seulement quand le logiciel tourne dans l'application en ligne (coquille)
(function () {
  var c = null;
  try { c = window.parent !== window && window.parent.carplus; } catch (e) { c = null; }
  var boutons = Array.prototype.slice.call(document.querySelectorAll("[data-installer]"));
  if (!c || !boutons.length) return;
  // F5 / Ctrl+R dans l'application : recharge seulement cette page (instantané)
  document.addEventListener("keydown", function (e) {
    if ((e.key === "F5" || ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "r")) && !e.shiftKey) { e.preventDefault(); location.reload(); }
  });
  var f = document.getElementById("fenetre-install"), t = document.getElementById("texte-install");
  function maj() { var cache = c.etat() === "installee"; boutons.forEach(function (x) { x.hidden = cache; }); }
  maj(); setInterval(maj, 2000);
  var AIDE = {
    ios: "<ol><li>Appuyez sur le bouton <b>Partager</b> (le carré avec une flèche vers le haut), en bas ou en haut de Safari.</li><li>Choisissez <b>« Sur l'écran d'accueil »</b>.</li><li>Appuyez sur <b>Ajouter</b>.</li></ol><p class='small muted'>Sur iPhone et iPad, il faut utiliser Safari.</p>",
    mac: "<ol><li>Dans Safari, ouvrez le menu <b>Fichier</b> (ou le bouton Partager).</li><li>Choisissez <b>« Ajouter au Dock »</b>.</li></ol><p class='small muted'>Avec Chrome sur Mac : cliquez sur l'icône d'installation à droite de la barre d'adresse.</p>",
    android: "<ol><li>Appuyez sur le menu <b>⋮</b> de Chrome, en haut à droite.</li><li>Choisissez <b>« Installer l'application »</b> ou <b>« Ajouter à l'écran d'accueil »</b>.</li></ol>",
    pc: "<ol><li>Dans Chrome ou Edge, cliquez sur l'icône <b>Installer</b> (un écran avec une flèche) à droite de la barre d'adresse.</li><li>Cliquez sur <b>Installer</b>.</li></ol><p class='small muted'>L'icône CAR SERVICE PLUS apparaît sur le bureau : un double-clic suffit ensuite.</p>"
  };
  var dernier = null;
  boutons.forEach(function (b) { b.addEventListener("click", function (ev) {
    ev.preventDefault(); dernier = b;
    var e = c.etat();
    if (e === "pret") { c.installer(); return; }
    t.innerHTML = AIDE[e] || AIDE.pc; f.hidden = false;
    document.getElementById("fermer-install").focus();
  }); });
  document.getElementById("fermer-install").addEventListener("click", function () { f.hidden = true; if (dernier) dernier.focus(); });
  f.addEventListener("click", function (ev) { if (ev.target === f) f.hidden = true; });
})();

// ---- Voyant de synchronisation entre appareils (application en ligne seulement)
(function () {
  var c = null;
  try { c = window.parent !== window && window.parent.carplus; } catch (e) { c = null; }
  var v = document.getElementById("voyant-sync");
  if (!c || !v || !c.synchro) return;
  function depuis(ms) {
    var m = Math.round((Date.now() - ms) / 60000);
    if (m < 1) return "à l'instant"; if (m < 60) return "il y a " + m + " min";
    var h = Math.round(m / 60); if (h < 48) return "il y a " + h + " h";
    return "il y a " + Math.round(h / 24) + " jours";
  }
  function maj() {
    var s = c.synchro(), i = s.info || {}, att = i.attente || 0, dernier = i.dernier_ok;
    if (!i.jeton) { v.hidden = true; return; }
    v.hidden = false;
    var classe = "ok", texte = "Synchronisé", titre = "Toutes les données sont partagées avec les autres appareils.";
    if (s.etat === "en_cours") { classe = "en_cours"; texte = "Synchronisation…"; }
    else if (att > 0) { classe = "attente"; texte = "En attente (" + att + ")"; titre = att + " modification(s) seront envoyées dès que possible."; }
    if (s.etat === "hors_ligne" || s.etat === "erreur") { classe = att > 0 ? "attente" : "hors_ligne"; texte = (att > 0 ? "Hors ligne · " + att + " en attente" : "Hors ligne"); titre = "Pas d'Internet : vous pouvez continuer à travailler, tout sera envoyé au retour de la connexion."; }
    if (s.etat === "refuse") { classe = "alerte"; texte = "Appareil non reconnu"; titre = s.erreur || ""; }
    if (dernier && Date.now() - dernier > 48 * 3600 * 1000 && s.etat !== "ok") {
      classe = "alerte"; texte = "Pas synchronisé depuis " + depuis(dernier).replace("il y a ", "");
      titre = "Plus de 48 h sans synchronisation : connectez cet appareil à Internet dès que possible.";
    }
    v.className = "voyant-sync " + classe; v.querySelector("span").textContent = texte;
    v.title = titre + (dernier ? " Dernière synchronisation : " + depuis(dernier) + "." : "");
  }
  maj(); setInterval(maj, 1500);
  v.addEventListener("click", function () { c.synchroniser(); setTimeout(maj, 300); });
})();
