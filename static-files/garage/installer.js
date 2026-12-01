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
