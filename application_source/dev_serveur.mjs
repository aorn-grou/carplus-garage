// Serveur de test local : imite Cloudflare Pages (fichiers + functions/api) avec une base D1 simulée (SQLite)
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
const RACINE = process.argv[2] || "/root/navigateur/public";
const PORT = +(process.argv[3] || 8090);
const BASE = process.argv[4] || "/tmp/carplus_d1.sqlite";
const sql = new DatabaseSync(BASE);
sql.exec(`CREATE TABLE IF NOT EXISTS garage (id INTEGER PRIMARY KEY CHECK (id = 1), nom TEXT, code_hash TEXT NOT NULL, cree TEXT NOT NULL, ouvert INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS appareils (id INTEGER PRIMARY KEY AUTOINCREMENT, nom TEXT, jeton_hash TEXT NOT NULL UNIQUE, cree TEXT NOT NULL, vu TEXT);
CREATE TABLE IF NOT EXISTS lignes (t TEXT NOT NULL, pk INTEGER NOT NULL, donnees TEXT, m INTEGER NOT NULL DEFAULT 0, seq INTEGER NOT NULL, appareil INTEGER, PRIMARY KEY (t, pk));
CREATE INDEX IF NOT EXISTS lignes_seq ON lignes (seq);
CREATE TABLE IF NOT EXISTS fichiers (chemin TEXT PRIMARY KEY, contenu BLOB NOT NULL, taille INTEGER, cree TEXT);`);
const conv = (v) => (v instanceof ArrayBuffer ? new Uint8Array(v) : v);
class Stmt {
  constructor(q) { this.q = q; this.a = []; }
  bind(...a) { this.a = a.map(conv); return this; }
  async all() { return { results: sql.prepare(this.q).all(...this.a) }; }
  async first() { const r = sql.prepare(this.q).get(...this.a); return r === undefined ? null : r; }
  async run() { const r = sql.prepare(this.q).run(...this.a); return { meta: { changes: r.changes } }; }
  _run() { return sql.prepare(this.q).all(...this.a); }
}
const DB = { prepare: (q) => new Stmt(q), async batch(st) { sql.exec("BEGIN"); try { const r = st.map((s) => ({ results: s._run() })); sql.exec("COMMIT"); return r; } catch (e) { sql.exec("ROLLBACK"); throw e; } } };
const api = await import(path.join(RACINE, "functions/api/[[route]].js"));
const TYPES = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json", ".webmanifest": "application/manifest+json", ".png": "image/png", ".wasm": "application/wasm", ".zip": "application/zip", ".whl": "application/zip", ".svg": "image/svg+xml", ".webp": "image/webp", ".woff2": "font/woff2" };
let horsLigne = false;
http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost:" + PORT);
  if (url.pathname === "/__coupure") { horsLigne = url.searchParams.get("etat") === "1"; res.end("ok " + horsLigne); return; }
  if (url.pathname.startsWith("/api/")) {
    if (horsLigne) { req.socket.destroy(); return; }
    const corps = await new Promise((ok) => { const c = []; req.on("data", (d) => c.push(d)); req.on("end", () => ok(Buffer.concat(c))); });
    const request = new Request(url, { method: req.method, headers: req.headers, body: ["GET", "HEAD"].includes(req.method) ? undefined : corps });
    const r = await api.onRequest({ request, env: { DB }, params: { route: url.pathname.slice(5).split("/") } });
    res.writeHead(r.status, Object.fromEntries(r.headers)); res.end(Buffer.from(await r.arrayBuffer())); return;
  }
  let f = path.join(RACINE, decodeURIComponent(url.pathname));
  if (f.endsWith("/")) f += "index.html";
  if (!fs.existsSync(f) || fs.statSync(f).isDirectory()) f = path.join(RACINE, "index.html");
  res.writeHead(200, { "Content-Type": TYPES[path.extname(f)] || "application/octet-stream", "Cache-Control": "no-cache" });
  fs.createReadStream(f).pipe(res);
}).listen(PORT, () => console.log("serveur de test sur", PORT));
