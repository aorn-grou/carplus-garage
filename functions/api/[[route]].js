// Serveur de synchronisation CAR SERVICE PLUS (Cloudflare Pages Functions + base D1 « DB »).
// Chaque appareil envoie ses modifications et reçoit celles des autres. Le serveur donne les numéros officiels.
const TABLES = new Set(["auth.user", "garage.parametres", "garage.systeme", "garage.typeentretien", "garage.client", "garage.vehicule",
  "garage.changementproprietaire", "garage.ordrereparation", "garage.notevisite", "garage.pointage", "garage.entretien",
  "garage.ligneordre", "garage.photodegat", "garage.paiement", "garage.depense", "garage.rappel", "garage.contactclient", "garage.journal",
  "garage.listechoix", "garage.achat", "garage.facture", "garage.mouvementcaisse"]);
const PAGE = 300;

const json = (obj, status = 200) => new Response(JSON.stringify(obj), { status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } });
const erreur = (message, status = 400) => json({ erreur: message }, status);
const maintenant = () => new Date().toISOString();

async function empreinte(texte) {
  const h = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(texte));
  return [...new Uint8Array(h)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
function aleatoire(n, alphabet) {
  const o = crypto.getRandomValues(new Uint8Array(n));
  return [...o].map((b) => alphabet[b % alphabet.length]).join("");
}
const normaliserCode = (c) => String(c || "").toUpperCase().replace(/[^A-Z0-9]/g, "");

async function appareilDe(request, db) {
  const m = /^Bearer\s+(\S+)$/.exec(request.headers.get("Authorization") || "");
  if (!m) return null;
  return await db.prepare("SELECT id FROM appareils WHERE jeton_hash = ?").bind(await empreinte(m[1])).first();
}

async function nouvelAppareil(db, nom) {
  const jeton = aleatoire(40, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789");
  const r = await db.prepare("INSERT INTO appareils (nom, jeton_hash, cree, vu) VALUES (?, ?, ?, ?) RETURNING id")
    .bind(String(nom || "Appareil").slice(0, 80), await empreinte(jeton), maintenant(), maintenant()).first();
  return { appareil: r.id, jeton };
}

// ---------------------------------------------------------------- numéros officiels (jamais de doublon)
const SEQ = "(SELECT COALESCE(MAX(seq), 0) + 1 FROM lignes)";
async function numeroter(db, recues) {
  const st = [];
  // seulement les lignes qui viennent d'arriver et qui attendent un numéro (économise les lectures de la base)
  const besoin = (t, test) => recues.filter((l) => l.t === t && l.d && l.d.fields && test(l.d.fields)).map((l) => ({ pk: l.pk }));
  const att = (v) => typeof v === "string" && v.startsWith("ATT-");
  const candidats = {
    client: besoin("garage.client", (f) => !f.numero).sort((a, b) => (a.pk >= 1e9) - (b.pk >= 1e9)),
    or: besoin("garage.ordrereparation", (f) => att(f.numero)),
    bon: besoin("garage.depense", (f) => att(f.numero_bon)),
    fac: besoin("garage.ordrereparation", (f) => att(f.numero_facture)),
  };
  const aFaire = async (sql) => {
    if (/garage\.client/.test(sql)) return candidats.client;
    if (/numero_bon/.test(sql)) return candidats.bon;
    if (/numero_facture/.test(sql)) return candidats.fac;
    return candidats.or;
  };
  // ID client
  for (const r of await aFaire(`SELECT pk FROM lignes WHERE t = 'garage.client' AND donnees IS NOT NULL
      AND COALESCE(json_extract(donnees, '$.fields.numero'), '') = '' ORDER BY (pk >= 1000000000), seq`)) {
    st.push(db.prepare(`UPDATE lignes SET donnees = json_set(donnees, '$.fields.numero', CASE WHEN pk < 1000000000 THEN printf('CLI-%06d', pk)
        ELSE printf('CLI-%06d', (SELECT COALESCE(MAX(CAST(substr(json_extract(l2.donnees, '$.fields.numero'), 5) AS INTEGER)), 0)
        FROM lignes l2 WHERE l2.t = 'garage.client' AND json_extract(l2.donnees, '$.fields.numero') LIKE 'CLI-%') + 1) END), seq = ${SEQ}
        WHERE t = 'garage.client' AND pk = ? AND COALESCE(json_extract(donnees, '$.fields.numero'), '') = ''`).bind(r.pk));
  }
  // N° de réparation (par année)
  for (const r of await aFaire(`SELECT pk FROM lignes WHERE t = 'garage.ordrereparation' AND json_extract(donnees, '$.fields.numero') LIKE 'ATT-%' ORDER BY seq`)) {
    st.push(db.prepare(`UPDATE lignes SET donnees = json_set(donnees, '$.fields.numero', (
        SELECT a || '-' || printf('%05d', COALESCE(MAX(CAST(substr(json_extract(l2.donnees, '$.fields.numero'), 6) AS INTEGER)), 0) + 1)
        FROM (SELECT substr(json_extract(donnees, '$.fields.date_reception'), 1, 4) AS a FROM lignes WHERE t = 'garage.ordrereparation' AND pk = ?1)
        LEFT JOIN lignes l2 ON l2.t = 'garage.ordrereparation' AND json_extract(l2.donnees, '$.fields.numero') LIKE a || '-%')), seq = ${SEQ}
        WHERE t = 'garage.ordrereparation' AND pk = ?1 AND json_extract(donnees, '$.fields.numero') LIKE 'ATT-%'`).bind(r.pk));
  }
  // Bon de dépense (par année)
  for (const r of await aFaire(`SELECT pk FROM lignes WHERE t = 'garage.depense' AND json_extract(donnees, '$.fields.numero_bon') LIKE 'ATT-%' ORDER BY seq`)) {
    st.push(db.prepare(`UPDATE lignes SET donnees = json_set(donnees, '$.fields.numero_bon', (
        SELECT 'BI' || a || '-' || printf('%04d', COALESCE(MAX(CAST(substr(json_extract(l2.donnees, '$.fields.numero_bon'), 8) AS INTEGER)), 0) + 1)
        FROM (SELECT substr(json_extract(donnees, '$.fields.date'), 1, 4) AS a FROM lignes WHERE t = 'garage.depense' AND pk = ?1)
        LEFT JOIN lignes l2 ON l2.t = 'garage.depense' AND json_extract(l2.donnees, '$.fields.numero_bon') LIKE 'BI' || a || '-%')), seq = ${SEQ}
        WHERE t = 'garage.depense' AND pk = ?1 AND json_extract(donnees, '$.fields.numero_bon') LIKE 'ATT-%'`).bind(r.pk));
  }
  // Facture : FAC-0000xx à la suite (au moins le « prochain numéro » des paramètres du garage)
  const MAXFAC = `MAX(COALESCE((SELECT MAX(CAST(substr(json_extract(l2.donnees, '$.fields.numero_facture'), 5) AS INTEGER)) FROM lignes l2
      WHERE l2.t = 'garage.ordrereparation' AND json_extract(l2.donnees, '$.fields.numero_facture') LIKE 'FAC-%'), 0),
      COALESCE((SELECT CAST(json_extract(donnees, '$.fields.prochain_numero_facture') AS INTEGER) - 1 FROM lignes WHERE t = 'garage.parametres' ORDER BY pk LIMIT 1), 0))`;
  const factures = await aFaire(`SELECT pk FROM lignes WHERE t = 'garage.ordrereparation' AND json_extract(donnees, '$.fields.numero_facture') LIKE 'ATT-%' ORDER BY seq`);
  for (const r of factures) {
    st.push(db.prepare(`UPDATE lignes SET donnees = json_set(donnees, '$.fields.numero_facture', printf('FAC-%06d', ${MAXFAC} + 1)), seq = ${SEQ}
        WHERE t = 'garage.ordrereparation' AND pk = ? AND json_extract(donnees, '$.fields.numero_facture') LIKE 'ATT-%'`).bind(r.pk));
  }
  if (factures.length) {   // les paramètres affichent le bon « prochain numéro de facture » sur tous les appareils
    st.push(db.prepare(`UPDATE lignes SET donnees = json_set(donnees, '$.fields.prochain_numero_facture', ${MAXFAC} + 1), seq = ${SEQ}
        WHERE t = 'garage.parametres' AND pk = (SELECT pk FROM lignes WHERE t = 'garage.parametres' ORDER BY pk LIMIT 1)`));
  }
  // Références de la gestion financière : REC- / PAY- (paiements reçus / payés), DEP-, ACH-, CAI- … par année, ex. ACH-2026-0007
  const REFS = [["garage.paiement", (f) => (f.sens === "paye" ? "PAY" : "REC")], ["garage.depense", () => "DEP"],
    ["garage.achat", () => "ACH"], ["garage.mouvementcaisse", () => "CAI"]];
  for (const [t, prefixe] of REFS) {
    for (const l of recues.filter((x) => x.t === t && x.d && x.d.fields && att(x.d.fields.reference))) {
      st.push(db.prepare(`UPDATE lignes SET donnees = json_set(donnees, '$.fields.reference', (
          SELECT p || '-' || a || '-' || printf('%04d', COALESCE(MAX(CAST(substr(json_extract(l2.donnees, '$.fields.reference'), 10) AS INTEGER)), 0) + 1)
          FROM (SELECT ?2 AS p, substr(json_extract(donnees, '$.fields.date'), 1, 4) AS a FROM lignes WHERE t = ?3 AND pk = ?1)
          LEFT JOIN lignes l2 ON l2.t = ?3 AND json_extract(l2.donnees, '$.fields.reference') LIKE p || '-' || a || '-%')), seq = ${SEQ}
          WHERE t = ?3 AND pk = ?1 AND json_extract(donnees, '$.fields.reference') LIKE 'ATT-%'`).bind(l.pk, prefixe(l.d.fields), t));
    }
  }
  if (st.length) await db.batch(st);
}

// ---------------------------------------------------------------- routes
export async function onRequest({ request, env, params }) {
  const db = env.DB;
  if (!db) return erreur("Base de données non reliée", 500);
  const route = "/" + [].concat(params.route || []).join("/");
  const url = new URL(request.url);
  try {
    if (route === "/etat" && request.method === "GET") {
      const g = await db.prepare("SELECT nom, COALESCE(ouvert, 0) AS ouvert FROM garage WHERE id = 1").first();
      return json({ garage: !!g, nom: g ? g.nom : null, ouvert: !!(g && g.ouvert), heure: maintenant() });
    }
    if (route === "/garage/creer" && request.method === "POST") {
      const b = await request.json().catch(() => ({}));
      const code = aleatoire(8, "ABCDEFGHJKMNPQRSTUVWXYZ23456789");
      try {
        await db.prepare("INSERT INTO garage (id, nom, code_hash, cree) VALUES (1, ?, ?, ?)")
          .bind(String(b.nom_garage || "CAR SERVICE PLUS").slice(0, 120), await empreinte(code), maintenant()).run();
      } catch (e) { return erreur("Un garage existe déjà : utilisez « Rejoindre le garage » avec le code du garage.", 409); }
      const a = await nouvelAppareil(db, b.nom_appareil);
      return json({ ...a, code: code.slice(0, 4) + "-" + code.slice(4) });
    }
    if (route === "/garage/rejoindre" && request.method === "POST") {
      const b = await request.json().catch(() => ({}));
      const g = await db.prepare("SELECT code_hash, COALESCE(ouvert, 0) AS ouvert FROM garage WHERE id = 1").first();
      if (!g) return erreur("Aucun garage n'est encore créé.", 404);
      // « ouvert » (période de test) : pas besoin du code du garage pour relier un appareil
      if (!g.ouvert && g.code_hash !== await empreinte(normaliserCode(b.code))) return erreur("Code du garage incorrect.", 403);
      return json(await nouvelAppareil(db, b.nom_appareil));
    }

    const app = await appareilDe(request, db);
    if (!app) return erreur("Appareil non reconnu : rejoignez le garage avec le code du garage.", 401);

    if (route === "/synchro" && request.method === "POST") {
      const b = await request.json();
      const depuis = Math.max(0, parseInt(b.depuis || 0, 10) || 0);
      const lignes = Array.isArray(b.lignes) ? b.lignes : [];
      const st = [db.prepare("UPDATE appareils SET vu = ? WHERE id = ?").bind(maintenant(), app.id)];
      for (const l of lignes) {
        if (!TABLES.has(l.t) || !Number.isSafeInteger(l.pk)) continue;
        st.push(db.prepare(`INSERT INTO lignes (t, pk, donnees, m, seq, appareil) VALUES (?, ?, ?, ?, ${SEQ}, ?)
            ON CONFLICT (t, pk) DO UPDATE SET donnees = excluded.donnees, m = excluded.m, seq = excluded.seq, appareil = excluded.appareil
            WHERE excluded.m >= lignes.m`).bind(l.t, l.pk, l.d == null ? null : JSON.stringify(l.d), Number(l.m) || 0, app.id));
      }
      await db.batch(st);
      if (lignes.length) await numeroter(db, lignes);
      const r = (await db.prepare("SELECT t, pk, donnees, m, seq FROM lignes WHERE seq > ? ORDER BY seq LIMIT ?").bind(depuis, PAGE).all()).results || [];
      const dernier = r.length ? r[r.length - 1].seq : depuis;
      const corps = '{"seq":' + dernier + ',"encore":' + (r.length === PAGE) + ',"recus":' + lignes.length + ',"lignes":[' +
        r.map((x) => '{"t":' + JSON.stringify(x.t) + ',"pk":' + x.pk + ',"m":' + x.m + ',"d":' + (x.donnees == null ? "null" : x.donnees) + "}").join(",") + "]}";
      return new Response(corps, { headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } });
    }
    if (route === "/fichier") {
      const chemin = url.searchParams.get("chemin") || "";
      if (!/^[\w./-]{1,200}$/.test(chemin) || chemin.includes("..")) return erreur("Chemin invalide");
      if (request.method === "PUT") {
        const contenu = await request.arrayBuffer();
        if (contenu.byteLength > 5 * 1024 * 1024) return erreur("Fichier trop gros", 413);
        await db.prepare("INSERT OR REPLACE INTO fichiers (chemin, contenu, taille, cree) VALUES (?, ?, ?, ?)")
          .bind(chemin, contenu, contenu.byteLength, maintenant()).run();
        return json({ ok: true });
      }
      if (request.method === "GET") {
        const f = await db.prepare("SELECT contenu FROM fichiers WHERE chemin = ?").bind(chemin).first();
        if (!f) return erreur("Fichier absent", 404);
        return new Response(f.contenu instanceof ArrayBuffer ? f.contenu : new Uint8Array(f.contenu), { headers: { "Content-Type": "application/octet-stream", "Cache-Control": "private, max-age=31536000" } });
      }
    }
    return erreur("Adresse inconnue", 404);
  } catch (e) {
    return erreur("Erreur du serveur : " + (e && e.message || e), 500);
  }
}
