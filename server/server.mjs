// Production server for rent-open: everything (site, bundled listings, photos, API) sits
// behind a username/password login. No dependencies; Node 22+.
//
// Environment:
//   AUTH_USERNAME, AUTH_PASSWORD   required; the server refuses to start without them
//   PUBLIC_ORIGIN                  required, e.g. https://rent.example.com
//   SITE_DIR, PHOTOS_DIR, DATA_DIR default /srv/site, /srv/photos, /srv/data
//   PORT                           default 8080
//   SESSION_DAYS                   default 30
//
// Routes:
//   GET  /login                 login page (the only page served without a session)
//   POST /api/login             form post; sets the session cookie, 303 to /
//   POST /api/logout            ends the session
//   GET  /api/bookmarks         bookmarks document
//   POST /api/bookmarks/changes change some items or categories (validated); answers the new document
//   GET  /api/bookmarks/events  event stream: the whole document now and after every change
//   GET  /data/listing-photos/* photos
//   GET  /*                     built site (dist/)

import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, realpathSync, renameSync, statSync, writeFileSync, createReadStream } from "node:fs";
import http from "node:http";
import path from "node:path";

export const COOKIE_NAME = "__Host-rent_open_session";
const LOGIN_BODY_BYTES = 4 * 1024;
const FAILURE_WINDOW_MS = 15 * 60 * 1000;
const MAX_FAILURES_PER_CLIENT = 5;
const MAX_FAILURES_GLOBAL = 20;
const FAILURE_DELAY_MS = 400;
const MAX_SESSIONS = 50;
const API_HEADER = "x-rent-open-request";
const CHANGES_BODY_BYTES = 64 * 1024;
const MAX_EVENT_STREAMS = 20;
const HEARTBEAT_MS = 25_000; // under Cloudflare's 100 s idle cut

const CONTENT_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".gif": "image/gif",
  ".svg": "image/svg+xml",
  ".ico": "image/x-icon",
  ".woff2": "font/woff2",
};

const CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'", // Leaflet positions tiles with style attributes
  "img-src 'self' data: https:", // map tiles and photos not yet downloaded
  "connect-src 'self'",
  "font-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

const sha256 = (value) => createHash("sha256").update(value).digest();
const sameSecret = (given, expected) => timingSafeEqual(sha256(given), sha256(expected));

export function loadConfig(env = process.env) {
  const config = {
    username: env.AUTH_USERNAME ?? "",
    password: env.AUTH_PASSWORD ?? "",
    publicOrigin: env.PUBLIC_ORIGIN ?? "",
    siteDir: env.SITE_DIR ?? "/srv/site",
    photosDir: env.PHOTOS_DIR ?? "/srv/photos",
    dataDir: env.DATA_DIR ?? "/srv/data",
    port: Number(env.PORT ?? 8080),
    sessionMs: Number(env.SESSION_DAYS ?? 30) * 24 * 60 * 60 * 1000,
  };
  if (!config.username) throw new Error("AUTH_USERNAME is required");
  if (config.password.length < 12) throw new Error("AUTH_PASSWORD must be at least 12 characters");
  let origin;
  try {
    origin = new URL(config.publicOrigin);
  } catch {
    throw new Error("PUBLIC_ORIGIN must be an absolute URL such as https://rent.example.com");
  }
  if (origin.origin !== config.publicOrigin) throw new Error("PUBLIC_ORIGIN must be scheme://host[:port] with no path");
  if (!(config.sessionMs > 0)) throw new Error("SESSION_DAYS must be positive");
  return config;
}

// Sessions live on the server (only a SHA-256 of each token is stored), so logout and a
// password change really end them. Persisted so a container restart keeps people logged in.
class SessionStore {
  constructor(file, ttlMs, credentialsTag) {
    this.file = file;
    this.ttlMs = ttlMs;
    this.credentialsTag = credentialsTag;
    this.sessions = new Map();
    try {
      const saved = JSON.parse(readFileSync(file, "utf8"));
      if (saved.credentialsTag === credentialsTag) {
        for (const [id, s] of Object.entries(saved.sessions ?? {})) this.sessions.set(id, s);
      }
    } catch {
      // no file yet, or unreadable: start empty
    }
    this.prune();
  }

  create() {
    const token = randomBytes(32).toString("base64url");
    const now = Date.now();
    this.sessions.set(sha256(token).toString("hex"), { createdAt: now, expiresAt: now + this.ttlMs });
    this.prune();
    this.save();
    return token;
  }

  valid(token) {
    if (typeof token !== "string" || !/^[A-Za-z0-9_-]{43}$/.test(token)) return false;
    const session = this.sessions.get(sha256(token).toString("hex"));
    return Boolean(session && session.expiresAt > Date.now());
  }

  destroy(token) {
    if (typeof token !== "string") return;
    if (this.sessions.delete(sha256(token).toString("hex"))) this.save();
  }

  prune() {
    const now = Date.now();
    for (const [id, s] of this.sessions) if (!(s.expiresAt > now)) this.sessions.delete(id);
    const byAge = [...this.sessions].sort((a, b) => a[1].createdAt - b[1].createdAt);
    while (byAge.length > MAX_SESSIONS) this.sessions.delete(byAge.shift()[0]);
  }

  save() {
    writeAtomic(this.file, JSON.stringify({ credentialsTag: this.credentialsTag, sessions: Object.fromEntries(this.sessions) }), 0o600);
  }
}

// Failed logins per client and overall. The global cap stops a password spray spread over
// many addresses; the cost is that a flood also locks us out for one window.
class LoginLimiter {
  constructor() {
    this.failures = new Map();
    this.global = [];
  }

  #recent(list) {
    const cutoff = Date.now() - FAILURE_WINDOW_MS;
    while (list.length && list[0] < cutoff) list.shift();
    return list;
  }

  retryAfterSeconds(client) {
    const own = this.#recent(this.failures.get(client) ?? []);
    const global = this.#recent(this.global);
    const blocking = own.length >= MAX_FAILURES_PER_CLIENT ? own : global.length >= MAX_FAILURES_GLOBAL ? global : null;
    if (!blocking) return 0;
    return Math.max(1, Math.ceil((blocking[0] + FAILURE_WINDOW_MS - Date.now()) / 1000));
  }

  fail(client) {
    const now = Date.now();
    const own = this.failures.get(client) ?? [];
    own.push(now);
    this.failures.set(client, own);
    this.global.push(now);
    if (this.failures.size > 10000) this.failures.clear();
  }

  succeed(client) {
    this.failures.delete(client);
  }
}

function writeAtomic(file, text, mode = 0o644) {
  const tmp = `${file}.${process.pid}.${randomBytes(4).toString("hex")}.tmp`;
  writeFileSync(tmp, text, { mode });
  renameSync(tmp, file);
}

function parseCookies(header) {
  const cookies = {};
  for (const part of String(header ?? "").split(";")) {
    const at = part.indexOf("=");
    if (at > 0) cookies[part.slice(0, at).trim()] = part.slice(at + 1).trim();
  }
  return cookies;
}

// Bookmarks: rebuild the document from known fields only, with size limits.
const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/;
const shortText = (value, max) => typeof value === "string" && value.length <= max;

export function validateBookmarks(doc) {
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) throw new Error("document must be an object");
  if (doc.version !== 1) throw new Error("version must be 1");
  if (!Array.isArray(doc.categories) || doc.categories.length > 50) throw new Error("categories must be an array of at most 50");
  const categories = doc.categories.map((c) => {
    if (!c || !ID_PATTERN.test(c.id) || !shortText(c.name, 40)) throw new Error("bad category");
    return { id: c.id, name: c.name };
  });
  if (!doc.items || typeof doc.items !== "object" || Array.isArray(doc.items)) throw new Error("items must be an object");
  const entries = Object.entries(doc.items);
  if (entries.length > 5000) throw new Error("too many items");
  const items = {};
  for (const [id, b] of entries) {
    if (!ID_PATTERN.test(id) || id === "__proto__") throw new Error("bad item id");
    if (!b || typeof b !== "object") throw new Error("bad item");
    if (!(b.categoryId === "" || ID_PATTERN.test(b.categoryId))) throw new Error("bad categoryId");
    if (!shortText(b.note, 4000) || !shortText(b.updatedAt, 40)) throw new Error("bad item fields");
    items[id] = { categoryId: b.categoryId, note: b.note, updatedAt: b.updatedAt };
  }
  return { version: 1, categories, items };
}

// One change from a browser: { items: { <listingId>: Bookmark | null }, categories: Category[] }.
// null deletes an item; categories are added or renamed, never removed. The server stamps
// updatedAt itself, so a phone with a wrong clock cannot make its change lose or win.
export function validateChanges(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) throw new Error("changes must be an object");
  const itemsIn = body.items ?? {};
  if (typeof itemsIn !== "object" || Array.isArray(itemsIn)) throw new Error("items must be an object");
  const entries = Object.entries(itemsIn);
  if (entries.length > 200) throw new Error("too many items");
  const items = {};
  for (const [id, b] of entries) {
    if (!ID_PATTERN.test(id) || id === "__proto__") throw new Error("bad item id");
    if (b === null) {
      items[id] = null;
      continue;
    }
    if (!b || typeof b !== "object") throw new Error("bad item");
    if (!(b.categoryId === "" || ID_PATTERN.test(b.categoryId))) throw new Error("bad categoryId");
    if (!shortText(b.note, 4000)) throw new Error("bad note");
    items[id] = { categoryId: b.categoryId, note: b.note };
  }
  const categoriesIn = body.categories ?? [];
  if (!Array.isArray(categoriesIn) || categoriesIn.length > 50) throw new Error("categories must be an array of at most 50");
  const categories = categoriesIn.map((c) => {
    if (!c || !ID_PATTERN.test(c.id) || !shortText(c.name, 40)) throw new Error("bad category");
    return { id: c.id, name: c.name };
  });
  return { items, categories };
}

export function applyChanges(doc, changes, now = new Date().toISOString()) {
  const items = { ...doc.items };
  for (const [id, b] of Object.entries(changes.items)) {
    if (b === null) delete items[id];
    else items[id] = { categoryId: b.categoryId, note: b.note, updatedAt: now };
  }
  const categories = doc.categories.map((c) => ({ ...c }));
  for (const c of changes.categories) {
    const existing = categories.find((x) => x.id === c.id);
    if (existing) existing.name = c.name;
    else categories.push({ ...c });
  }
  return validateBookmarks({ version: 1, categories, items });
}

// bookmarks.json plus the browsers listening for changes. Node runs one request at a time
// between awaits, so read-change-write here never interleaves.
export class BookmarkStore {
  constructor(file) {
    this.file = file;
    this.streams = new Set();
  }

  read() {
    if (!existsSync(this.file)) return { version: 1, categories: [], items: {} };
    return JSON.parse(readFileSync(this.file, "utf8"));
  }

  change(changes) {
    const doc = applyChanges(this.read(), changes);
    writeAtomic(this.file, JSON.stringify(doc, null, 2) + "\n");
    const message = event(doc);
    for (const stream of this.streams) stream.write(message);
    return doc;
  }

  // Server-sent events. `stillAllowed` is checked at each heartbeat: a logged-out session stops hearing.
  // At the cap the oldest stream is closed (a tab that vanished behind the tunnel may never say goodbye);
  // a live tab reconnects by itself.
  subscribe(res, stillAllowed = () => true) {
    if (this.streams.size >= MAX_EVENT_STREAMS) this.streams.values().next().value.end();
    res.statusCode = 200;
    res.setHeader("Content-Type", "text/event-stream; charset=utf-8");
    res.setHeader("X-Accel-Buffering", "no");
    res.write(`retry: 3000\n${event(this.read())}`);
    const heartbeat = setInterval(() => (stillAllowed() ? res.write(": ping\n\n") : res.end()), HEARTBEAT_MS);
    this.streams.add(res);
    res.on("close", () => {
      clearInterval(heartbeat);
      this.streams.delete(res);
    });
  }
}

const event = (doc) => `event: bookmarks\ndata: ${JSON.stringify(doc)}\n\n`;

const LOGIN_PAGE = (message, next = "") => `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow"><title>Sign in · rent-open</title>
<style>
:root{color-scheme:light dark;--bg:#f4f5f7;--card:#fff;--text:#1d2125;--muted:#5e6670;--accent:#0b6bcb;--error:#b42318}
@media (prefers-color-scheme:dark){:root{--bg:#16181b;--card:#22262b;--text:#e8eaed;--muted:#a2a9b1;--accent:#5aa7f0;--error:#f97066}}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,sans-serif}
form{background:var(--card);padding:28px 24px;border-radius:12px;width:min(320px,calc(100vw - 32px));box-sizing:border-box;box-shadow:0 2px 12px #0002}
h1{font-size:20px;margin:0 0 16px}label{display:block;font-size:14px;color:var(--muted);margin:12px 0 4px}
input{width:100%;box-sizing:border-box;padding:10px;border:1px solid #8886;border-radius:8px;font:inherit;background:transparent;color:inherit}
button{margin-top:20px;width:100%;padding:10px;border:0;border-radius:8px;background:var(--accent);color:#fff;font:inherit;cursor:pointer}
p{color:var(--error);font-size:14px;margin:12px 0 0}
</style></head><body>
<form method="post" action="/api/login">
${next ? `<input type="hidden" name="next" value="${next}">` : ""}
<h1>rent-open</h1>
<label for="username">Username</label><input id="username" name="username" autocomplete="username" required maxlength="200" autofocus>
<label for="password">Password</label><input id="password" name="password" type="password" autocomplete="current-password" required maxlength="200">
<button type="submit">Sign in</button>
${message ? `<p role="alert">${message}</p>` : ""}
</form></body></html>`;

// A shared listing link ("/?listing=<id>" or "...&view=detail") is the only place a login
// returns to; anything else goes to "/" (no open redirect, nothing reflected unchecked).
export function shareTarget(value) {
  const match = /^\/\?listing=([A-Za-z0-9_-]{1,120})(&view=detail)?$/.exec(String(value ?? ""));
  return match ? `/?listing=${match[1]}${match[2] ?? ""}` : "";
}

// The session cookie is SameSite=Strict, so a link opened from another site (LINE, Messages)
// arrives without it. This page re-requests the same URL from our own origin, which does
// send the cookie; a meta refresh needs no script, so the CSP stays "script-src 'self'".
const BOUNCE_PAGE = (target) => `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="robots" content="noindex, nofollow">
<meta http-equiv="refresh" content="0;url=${target}"><title>rent-open</title></head>
<body><a href="${target}">Open rent-open</a></body></html>`;

const LOGIN_MESSAGES = { failed: "Wrong username or password.", locked: "Too many attempts; try again later.", bad: "Please sign in again." };

export function createServer(config) {
  const siteRoot = realpathSync(config.siteDir);
  const photosRoot = realpathSync(config.photosDir);
  mkdirSync(config.dataDir, { recursive: true });
  const bookmarks = new BookmarkStore(path.join(config.dataDir, "bookmarks.json"));
  const credentialsTag = sha256(`rent-open|${config.username}|${config.password}`).toString("hex");
  const sessions = new SessionStore(path.join(config.dataDir, "sessions.json"), config.sessionMs, credentialsTag);
  const limiter = new LoginLimiter();

  function baseHeaders(res) {
    res.setHeader("Content-Security-Policy", CSP);
    res.setHeader("X-Content-Type-Options", "nosniff");
    res.setHeader("X-Frame-Options", "DENY");
    res.setHeader("Referrer-Policy", "strict-origin-when-cross-origin");
    res.setHeader("Cross-Origin-Opener-Policy", "same-origin");
    res.setHeader("Cross-Origin-Resource-Policy", "same-origin");
    res.setHeader("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
    res.setHeader("X-Robots-Tag", "noindex, nofollow");
    if (config.publicOrigin.startsWith("https:")) res.setHeader("Strict-Transport-Security", "max-age=31536000");
    // "private" keeps Cloudflare's edge cache from storing anything (it would bypass the login).
    res.setHeader("Cache-Control", "private, no-store");
  }

  function send(res, status, body = "", type = "text/plain; charset=utf-8", extra = {}) {
    res.statusCode = status;
    for (const [k, v] of Object.entries(extra)) res.setHeader(k, v);
    if (body !== "" || status !== 204) res.setHeader("Content-Type", type);
    res.end(body);
  }

  const json = (res, status, value, extra) => send(res, status, JSON.stringify(value), "application/json; charset=utf-8", extra);
  const redirect = (res, location, extra = {}) => send(res, 303, "", "text/plain; charset=utf-8", { Location: location, ...extra });

  function sessionCookie(token, maxAgeSeconds) {
    // __Host- prefix: Secure, Path=/, no Domain, so no other subdomain can set or read it.
    // Browsers accept Secure cookies on http://localhost, so local testing still works.
    return [`${COOKIE_NAME}=${token}`, "Path=/", "HttpOnly", "Secure", "SameSite=Strict", `Max-Age=${maxAgeSeconds}`].join("; ");
  }

  // Browsers send Origin on every POST/PUT; anything else (missing, "null", other site) is refused.
  const sameOrigin = (req) => req.headers.origin === config.publicOrigin;

  // Behind cloudflared the TCP peer is the tunnel; Cloudflare sets CF-Connecting-IP itself.
  const clientOf = (req) => String(req.headers["cf-connecting-ip"] ?? req.socket.remoteAddress ?? "unknown").slice(0, 64);

  function readBody(req, limit) {
    return new Promise((resolve, reject) => {
      // Too large: answer 413 at once, then discard the rest (requestTimeout bounds a slow sender).
      const tooLarge = () => {
        req.resume();
        reject(Object.assign(new Error("body too large"), { status: 413, close: true }));
      };
      if (Number(req.headers["content-length"] ?? 0) > limit) return tooLarge();
      const chunks = [];
      let size = 0;
      let over = false;
      req.on("data", (chunk) => {
        if (over) return;
        size += chunk.length;
        if (size > limit) {
          over = true;
          chunks.length = 0;
          tooLarge();
        } else chunks.push(chunk);
      });
      req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
      req.on("error", reject);
    });
  }

  async function handleLogin(req, res) {
    if (!sameOrigin(req)) return redirect(res, "/login?error=bad");
    const client = clientOf(req);
    const wait = limiter.retryAfterSeconds(client);
    if (wait) return redirect(res, "/login?error=locked", { "Retry-After": String(wait) });
    const type = String(req.headers["content-type"] ?? "").split(";")[0].trim().toLowerCase();
    if (type !== "application/x-www-form-urlencoded") return redirect(res, "/login?error=bad");
    const form = new URLSearchParams(await readBody(req, LOGIN_BODY_BYTES));
    const next = shareTarget(form.get("next"));
    const loginPage = (error) => `/login?error=${error}${next ? `&next=${encodeURIComponent(next)}` : ""}`;
    const username = form.get("username") ?? "";
    const password = form.get("password") ?? "";
    // Compare both (no short circuit) so timing does not reveal which one was wrong.
    const userOk = sameSecret(username, config.username);
    const passwordOk = sameSecret(password, config.password);
    if (!(userOk & passwordOk)) {
      limiter.fail(client);
      await new Promise((r) => setTimeout(r, FAILURE_DELAY_MS));
      return redirect(res, loginPage("failed"));
    }
    limiter.succeed(client);
    const old = parseCookies(req.headers.cookie)[COOKIE_NAME];
    sessions.destroy(old);
    const token = sessions.create();
    return redirect(res, next || "/", { "Set-Cookie": sessionCookie(token, Math.floor(config.sessionMs / 1000)) });
  }

  async function handleBookmarks(req, res, pathname, token) {
    if (pathname === "/api/bookmarks") {
      if (req.method !== "GET" && req.method !== "HEAD") return json(res, 405, { error: "method not allowed" }, { Allow: "GET" });
      return send(res, 200, req.method === "HEAD" ? "" : JSON.stringify(bookmarks.read()), "application/json; charset=utf-8");
    }
    if (pathname === "/api/bookmarks/events") {
      if (req.method !== "GET") return json(res, 405, { error: "method not allowed" }, { Allow: "GET" });
      return bookmarks.subscribe(res, () => sessions.valid(token));
    }
    if (pathname !== "/api/bookmarks/changes") return json(res, 404, { error: "not found" });
    if (req.method !== "POST") return json(res, 405, { error: "method not allowed" }, { Allow: "POST" });
    if (!sameOrigin(req) || req.headers[API_HEADER] !== "1") return json(res, 403, { error: "forbidden" });
    const type = String(req.headers["content-type"] ?? "").split(";")[0].trim().toLowerCase();
    if (type !== "application/json") return json(res, 415, { error: "content type must be application/json" });
    let changes;
    try {
      changes = validateChanges(JSON.parse(await readBody(req, CHANGES_BODY_BYTES)));
    } catch (error) {
      if (error.close) res.setHeader("Connection", "close");
      return json(res, error.status ?? 400, { error: error.status ? "body too large" : "invalid changes" });
    }
    return json(res, 200, bookmarks.change(changes));
  }

  // Map a URL path to a file inside root, or null. Rejects traversal, dotfiles, symlink escapes.
  function resolveFile(root, relative) {
    if (relative.includes("\0") || relative.includes("\\")) return null;
    const segments = relative.split("/").filter(Boolean);
    if (segments.some((s) => s.startsWith("."))) return null;
    const candidate = path.resolve(root, ...segments);
    if (candidate !== root && !candidate.startsWith(root + path.sep)) return null;
    try {
      const real = realpathSync(candidate);
      if (!real.startsWith(root + path.sep)) return null;
      if (!statSync(real).isFile()) return null;
      return real;
    } catch {
      return null;
    }
  }

  function serveStatic(req, res, pathname) {
    let file;
    let cache = "private, no-cache";
    if (pathname.startsWith("/data/listing-photos/")) {
      file = resolveFile(photosRoot, pathname.slice("/data/listing-photos/".length));
      cache = "private, max-age=86400";
    } else {
      file = resolveFile(siteRoot, pathname === "/" ? "index.html" : pathname.slice(1));
      if (pathname.startsWith("/assets/")) cache = "private, max-age=31536000, immutable";
    }
    const type = file && CONTENT_TYPES[path.extname(file).toLowerCase()];
    if (!type) return send(res, 404, "not found");
    res.statusCode = 200;
    res.setHeader("Content-Type", type);
    res.setHeader("Cache-Control", cache);
    res.setHeader("Content-Length", statSync(file).size);
    if (req.method === "HEAD") return res.end();
    createReadStream(file).on("error", () => res.destroy()).pipe(res);
  }

  async function route(req, res) {
    baseHeaders(res);
    if (!["GET", "HEAD", "POST", "PUT"].includes(req.method)) return send(res, 405, "method not allowed");
    if (!String(req.url).startsWith("/")) return send(res, 400, "bad request");
    let pathname;
    try {
      pathname = decodeURIComponent(new URL(req.url, "http://internal").pathname);
    } catch {
      return send(res, 400, "bad request");
    }

    const token = parseCookies(req.headers.cookie)[COOKIE_NAME];
    const authed = sessions.valid(token);

    if (pathname === "/login") {
      if (req.method !== "GET" && req.method !== "HEAD") return send(res, 405, "method not allowed");
      const params = new URL(req.url, "http://internal").searchParams;
      const next = shareTarget(params.get("next"));
      if (authed) return redirect(res, next || "/");
      return send(res, 200, LOGIN_PAGE(LOGIN_MESSAGES[params.get("error")] ?? "", next), "text/html; charset=utf-8");
    }
    if (pathname === "/api/login") {
      if (req.method !== "POST") return send(res, 405, "method not allowed");
      return handleLogin(req, res);
    }

    // Everything below needs a valid session.
    if (!authed) {
      if (pathname.startsWith("/api/")) return json(res, 401, { error: "login required" });
      const shared = shareTarget(req.url);
      if (shared && req.method === "GET" && req.headers["sec-fetch-site"] === "cross-site")
        return send(res, 200, BOUNCE_PAGE(shared), "text/html; charset=utf-8");
      return redirect(res, shared ? `/login?next=${encodeURIComponent(shared)}` : "/login");
    }

    if (pathname === "/api/logout") {
      if (req.method !== "POST") return send(res, 405, "method not allowed");
      if (!sameOrigin(req)) return json(res, 403, { error: "forbidden" });
      sessions.destroy(token);
      return redirect(res, "/login", { "Set-Cookie": sessionCookie("", 0) });
    }
    if (pathname === "/api/bookmarks" || pathname.startsWith("/api/bookmarks/")) return handleBookmarks(req, res, pathname, token);
    if (pathname.startsWith("/api/")) return json(res, 404, { error: "not found" });
    if (req.method !== "GET" && req.method !== "HEAD") return send(res, 405, "method not allowed");
    return serveStatic(req, res, pathname);
  }

  const server = http.createServer((req, res) => {
    route(req, res).catch((error) => {
      if (error.close) res.setHeader("Connection", "close");
      if (!res.headersSent) send(res, error.status ?? 500, error.status ? "bad request" : "internal error");
      else res.destroy();
      if (!error.status) console.error(new Date().toISOString(), "error", req.method, String(req.url).slice(0, 200), error.message);
    });
  });
  server.headersTimeout = 10_000;
  server.requestTimeout = 30_000;
  server.keepAliveTimeout = 5_000;
  return server;
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const config = loadConfig();
  createServer(config).listen(config.port, () => console.log(`rent-open server on :${config.port} for ${config.publicOrigin}`));
}
