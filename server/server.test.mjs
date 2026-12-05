// Attack-style tests for server.mjs: run with `node --test server/`.
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { after, before, describe, test } from "node:test";
import { COOKIE_NAME, applyChanges, createServer, shareTarget, loadConfig, validateBookmarks, validateChanges } from "./server.mjs";

const ORIGIN = "https://rent.example.test";
const USER = "tester";
const PASSWORD = "correct horse battery";
let root, server, port, config;

function setup() {
  root = mkdtempSync(path.join(os.tmpdir(), "rent-open-server-"));
  for (const dir of ["site/assets", "photos/rent-591-1", "data", "outside"]) mkdirSync(path.join(root, dir), { recursive: true });
  writeFileSync(path.join(root, "site/index.html"), "<html>LISTINGS 0900-000-000</html>");
  writeFileSync(path.join(root, "site/assets/app.js"), "console.log('bundle with phone numbers')");
  writeFileSync(path.join(root, "site/.env"), "SECRET=1");
  writeFileSync(path.join(root, "site/notes.txt"), "not a served type");
  writeFileSync(path.join(root, "photos/rent-591-1/0.jpg"), "JPEG");
  writeFileSync(path.join(root, "outside/secret.html"), "OUTSIDE");
  writeFileSync(path.join(root, ".env"), "AUTH_PASSWORD=leak");
  symlinkSync(path.join(root, "outside/secret.html"), path.join(root, "site/link.html"));
  return loadConfig({
    AUTH_USERNAME: USER,
    AUTH_PASSWORD: PASSWORD,
    PUBLIC_ORIGIN: ORIGIN,
    SITE_DIR: path.join(root, "site"),
    PHOTOS_DIR: path.join(root, "photos"),
    DATA_DIR: path.join(root, "data"),
  });
}

// Raw request: no URL normalisation, so traversal strings reach the server as written.
function raw(method, target, headers = {}, body) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: "127.0.0.1", port, method, path: target, headers }, (res) => {
      const chunks = [];
      res.on("data", (c) => chunks.push(c));
      res.on("end", () => resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks).toString() }));
    });
    req.on("error", reject);
    if (body !== undefined) req.write(body);
    req.end();
  });
}

const form = (fields) => new URLSearchParams(fields).toString();
const loginHeaders = { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded", "CF-Connecting-IP": "203.0.113.1" };

async function login(ip = "203.0.113.1") {
  const res = await raw("POST", "/api/login", { ...loginHeaders, "CF-Connecting-IP": ip }, form({ username: USER, password: PASSWORD }));
  assert.equal(res.status, 303);
  assert.equal(res.headers.location, "/");
  const cookie = res.headers["set-cookie"][0];
  return cookie.split(";")[0];
}

before(async () => {
  config = setup();
  server = createServer(config);
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  port = server.address().port;
});
after(() => {
  server.closeAllConnections(); // event streams stay open otherwise
  server.close();
});

describe("config fails closed", () => {
  test("missing username, short password, or bad origin refuse to start", () => {
    const base = { AUTH_USERNAME: "a", AUTH_PASSWORD: "x".repeat(12), PUBLIC_ORIGIN: ORIGIN };
    assert.throws(() => loadConfig({ ...base, AUTH_USERNAME: "" }));
    assert.throws(() => loadConfig({ ...base, AUTH_PASSWORD: "short" }));
    assert.throws(() => loadConfig({ ...base, PUBLIC_ORIGIN: "" }));
    assert.throws(() => loadConfig({ ...base, PUBLIC_ORIGIN: `${ORIGIN}/path` }));
    assert.doesNotThrow(() => loadConfig(base));
  });
});

describe("no session: nothing but the login page", () => {
  for (const target of ["/", "/index.html", "/assets/app.js", "/data/listing-photos/rent-591-1/0.jpg"]) {
    test(`GET ${target} redirects to /login and leaks nothing`, async () => {
      const res = await raw("GET", target);
      assert.equal(res.status, 303);
      assert.equal(res.headers.location, "/login");
      assert.doesNotMatch(res.body, /LISTINGS|phone|JPEG/);
      assert.match(res.headers["cache-control"], /private/);
    });
  }
  test("API answers 401 for GET, changes and the event stream", async () => {
    assert.equal((await raw("GET", "/api/bookmarks")).status, 401);
    const post = await raw("POST", "/api/bookmarks/changes", { Origin: ORIGIN, "X-Rent-Open-Request": "1", "Content-Type": "application/json" }, "{}");
    assert.equal(post.status, 401);
    const events = await raw("GET", "/api/bookmarks/events");
    assert.equal(events.status, 401);
    assert.doesNotMatch(events.headers["content-type"], /event-stream/);
  });
  test("forged, malformed, and logged-out cookies are rejected", async () => {
    for (const value of ["x", "A".repeat(43), "../../etc/passwd", "", "%00"]) {
      const res = await raw("GET", "/", { Cookie: `${COOKIE_NAME}=${value}` });
      assert.equal(res.status, 303, value);
    }
    const cookie = await login();
    assert.equal((await raw("POST", "/api/logout", { Cookie: cookie, Origin: ORIGIN })).status, 303);
    assert.equal((await raw("GET", "/", { Cookie: cookie })).status, 303);
  });
  test("cookie under a different name is ignored", async () => {
    const cookie = (await login()).replace(COOKIE_NAME, "rent_open_session");
    assert.equal((await raw("GET", "/", { Cookie: cookie })).status, 303);
  });
  test("login page carries security headers and no listing data", async () => {
    const res = await raw("GET", "/login");
    assert.equal(res.status, 200);
    assert.doesNotMatch(res.body, /LISTINGS/);
    assert.match(res.headers["content-security-policy"], /frame-ancestors 'none'/);
    assert.equal(res.headers["x-content-type-options"], "nosniff");
    assert.equal(res.headers["x-frame-options"], "DENY");
    assert.match(res.headers["strict-transport-security"], /max-age/);
  });
  test("login error message is a fixed table, not reflected input", async () => {
    const res = await raw("GET", "/login?error=%3Cscript%3Ealert(1)%3C/script%3E");
    assert.doesNotMatch(res.body, /<script>/);
  });
});

describe("shared listing links", () => {
  const link = "/?listing=rent-591-22307232&view=detail";
  test("only the listing link shape is a return target", () => {
    assert.equal(shareTarget(link), link);
    assert.equal(shareTarget("/?listing=rent-591-1"), "/?listing=rent-591-1");
    for (const bad of ["//evil.example", "https://evil.example/?listing=a", "/?listing=a&x=1", "/?listing=<b>", "/x?listing=a", "/?listing=", null])
      assert.equal(shareTarget(bad), "", String(bad));
  });
  test("without a session the link goes to the login page and back", async () => {
    const res = await raw("GET", link);
    assert.equal(res.headers.location, `/login?next=${encodeURIComponent(link)}`);
    const page = await raw("GET", res.headers.location);
    assert.match(page.body, /name="next" value="\/\?listing=rent-591-22307232&view=detail"/);
    const ok = await raw("POST", "/api/login", loginHeaders, form({ username: USER, password: PASSWORD, next: link }));
    assert.equal(ok.headers.location, link);
    const failed = await raw("POST", "/api/login", { ...loginHeaders, "CF-Connecting-IP": "203.0.113.77" }, form({ username: USER, password: "wrong", next: link }));
    assert.equal(failed.headers.location, `/login?error=failed&next=${encodeURIComponent(link)}`);
  });
  test("a bad next falls back to / and is not reflected", async () => {
    const ok = await raw("POST", "/api/login", loginHeaders, form({ username: USER, password: PASSWORD, next: "//evil.example" }));
    assert.equal(ok.headers.location, "/");
    const page = await raw("GET", "/login?next=%22%3E%3Cscript%3E");
    assert.doesNotMatch(page.body, /<script|name="next"/);
    const cookie = await login();
    assert.equal((await raw("GET", `/login?next=${encodeURIComponent(link)}`, { Cookie: cookie })).headers.location, link);
  });
  test("a cross-site click gets a same-origin bounce, not the login page", async () => {
    const res = await raw("GET", link, { "Sec-Fetch-Site": "cross-site" });
    assert.equal(res.status, 200);
    assert.match(res.body, /http-equiv="refresh" content="0;url=\/\?listing=rent-591-22307232&view=detail"/);
    assert.doesNotMatch(res.body, /LISTINGS/);
    assert.equal((await raw("GET", link, { "Sec-Fetch-Site": "same-origin" })).status, 303);
  });
});

describe("login", () => {
  test("valid login sets a hardened cookie", async () => {
    const res = await raw("POST", "/api/login", loginHeaders, form({ username: USER, password: PASSWORD }));
    const cookie = res.headers["set-cookie"][0];
    assert.match(cookie, new RegExp(`^${COOKIE_NAME}=[A-Za-z0-9_-]{43};`));
    for (const flag of ["HttpOnly", "Secure", "SameSite=Strict", "Path=/"]) assert.ok(cookie.includes(flag), flag);
    assert.doesNotMatch(cookie, /Domain=/i);
  });
  test("session cookie then opens the site, photos and API", async () => {
    const cookie = await login();
    assert.match((await raw("GET", "/", { Cookie: cookie })).body, /LISTINGS/);
    assert.equal((await raw("GET", "/data/listing-photos/rent-591-1/0.jpg", { Cookie: cookie })).body, "JPEG");
    assert.equal((await raw("GET", "/api/bookmarks", { Cookie: cookie })).status, 200);
  });
  test("session token is stored hashed, never in plain text", async () => {
    const token = (await login()).split("=")[1];
    assert.doesNotMatch(readFileSync(path.join(config.dataDir, "sessions.json"), "utf8"), new RegExp(token));
  });
  test("cross-site or origin-less login is refused (login CSRF)", async () => {
    for (const origin of [undefined, "null", "https://evil.example", `${ORIGIN}.evil.example`]) {
      const headers = { ...loginHeaders };
      if (origin === undefined) delete headers.Origin;
      else headers.Origin = origin;
      const res = await raw("POST", "/api/login", headers, form({ username: USER, password: PASSWORD }));
      assert.equal(res.headers.location, "/login?error=bad", String(origin));
      assert.equal(res.headers["set-cookie"], undefined);
    }
  });
  test("JSON or oversized login bodies are refused", async () => {
    const json = await raw("POST", "/api/login", { ...loginHeaders, "Content-Type": "application/json" }, JSON.stringify({ username: USER, password: PASSWORD }));
    assert.equal(json.headers["set-cookie"], undefined);
    const big = await raw("POST", "/api/login", loginHeaders, form({ username: USER, password: "x".repeat(10000) }));
    assert.equal(big.status, 413);
  });
  test("wrong username with right password, and the reverse, both fail", async () => {
    for (const [username, password] of [["nope", PASSWORD], [USER, "nope"], [USER, `${PASSWORD} `], [`${USER}\0`, PASSWORD]]) {
      const res = await raw("POST", "/api/login", { ...loginHeaders, "CF-Connecting-IP": "198.51.100.9" }, form({ username, password }));
      assert.equal(res.headers.location, "/login?error=failed");
    }
  });
  test("brute force from one client is locked out, even with the right password", async () => {
    const ip = "198.51.100.50";
    for (let i = 0; i < 5; i++) await raw("POST", "/api/login", { ...loginHeaders, "CF-Connecting-IP": ip }, form({ username: USER, password: `guess${i}` }));
    const res = await raw("POST", "/api/login", { ...loginHeaders, "CF-Connecting-IP": ip }, form({ username: USER, password: PASSWORD }));
    assert.equal(res.headers.location, "/login?error=locked");
    assert.ok(Number(res.headers["retry-after"]) > 0);
    assert.equal(res.headers["set-cookie"], undefined);
  });
});

// Open an event stream and collect its "bookmarks" events (parsed documents).
function openStream(cookie) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: "127.0.0.1", port, method: "GET", path: "/api/bookmarks/events", headers: { Cookie: cookie } }, (res) => {
      const docs = [];
      const waiters = [];
      let buffer = "";
      res.setEncoding("utf8");
      res.on("data", (chunk) => {
        buffer += chunk;
        let at;
        while ((at = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, at);
          buffer = buffer.slice(at + 2);
          const data = block.split("\n").find((line) => line.startsWith("data: "));
          if (block.includes("event: bookmarks") && data) {
            docs.push(JSON.parse(data.slice(6)));
            waiters.splice(0).forEach((w) => w());
          }
        }
      });
      const next = (count) =>
        new Promise((done, fail) => {
          const check = () => (docs.length >= count ? done(docs[count - 1]) : waiters.push(check));
          setTimeout(() => fail(new Error(`no event ${count}`)), 2000);
          check();
        });
      resolve({ res, docs, next, close: () => req.destroy() });
    });
    req.on("error", reject);
    req.end();
  });
}

describe("bookmarks API", () => {
  const item = { categoryId: "viewed", note: "ok" };
  const postHeaders = (cookie) => ({ Cookie: cookie, Origin: ORIGIN, "X-Rent-Open-Request": "1", "Content-Type": "application/json" });
  const post = (cookie, changes) => raw("POST", "/api/bookmarks/changes", postHeaders(cookie), JSON.stringify(changes));
  const current = async (cookie) => JSON.parse((await raw("GET", "/api/bookmarks", { Cookie: cookie })).body);

  test("a change round-trips with a server timestamp", async () => {
    const cookie = await login();
    const res = await post(cookie, { items: { "rent-591-1": { ...item, updatedAt: "1999-01-01T00:00:00Z" } }, categories: [{ id: "viewed", name: "已看過" }] });
    assert.equal(res.status, 200);
    const doc = await current(cookie);
    assert.deepEqual(JSON.parse(res.body), doc);
    assert.deepEqual(doc.categories, [{ id: "viewed", name: "已看過" }]);
    assert.equal(doc.items["rent-591-1"].note, "ok");
    assert.notEqual(doc.items["rent-591-1"].updatedAt, "1999-01-01T00:00:00Z"); // a phone's clock is not trusted
  });
  test("two people changing different listings both keep their change", async () => {
    const alex = await login("203.0.113.10");
    const sam = await login("203.0.113.11");
    await post(alex, { items: { "rent-591-2": { categoryId: "interested", note: "" } } });
    await post(sam, { items: { "rent-591-3": { categoryId: "rejected", note: "" } } });
    const doc = await current(alex);
    assert.equal(doc.items["rent-591-2"].categoryId, "interested");
    assert.equal(doc.items["rent-591-3"].categoryId, "rejected");
  });
  test("null deletes an item; categories are added or renamed, never removed", async () => {
    const cookie = await login();
    await post(cookie, { items: { "rent-591-4": item }, categories: [{ id: "custom-a", name: "A" }] });
    await post(cookie, { items: { "rent-591-4": null }, categories: [{ id: "custom-a", name: "A2" }] });
    const doc = await current(cookie);
    assert.equal(doc.items["rent-591-4"], undefined);
    assert.equal(doc.categories.find((c) => c.id === "custom-a").name, "A2");
    assert.ok(doc.categories.some((c) => c.id === "viewed"));
  });
  test("the event stream sends the document now and after each change, to every listener", async () => {
    const cookie = await login();
    const first = await openStream(cookie);
    const second = await openStream(cookie);
    assert.equal(first.res.statusCode, 200);
    assert.match(first.res.headers["content-type"], /^text\/event-stream/);
    assert.match(first.res.headers["cache-control"], /private, no-store/);
    assert.deepEqual(await first.next(1), await current(cookie));
    await post(cookie, { items: { "rent-591-5": { categoryId: "want-to-visit", note: "看房" } } });
    assert.equal((await first.next(2)).items["rent-591-5"].note, "看房");
    assert.equal((await second.next(2)).items["rent-591-5"].note, "看房");
    first.close();
    second.close();
  });
  test("past the stream cap the oldest stream is closed, not the new one", async () => {
    const cookie = await login();
    const streams = [];
    for (let i = 0; i < 21; i++) streams.push(await openStream(cookie));
    await new Promise((r) => (streams[0].res.readableEnded ? r() : streams[0].res.on("end", r)));
    assert.equal(streams[20].res.statusCode, 200);
    assert.ok(await streams[20].next(1));
    streams.forEach((s) => s.close());
  });
  test("whole-document PUT is gone: an old open tab cannot overwrite everything", async () => {
    const cookie = await login();
    const put = await raw("PUT", "/api/bookmarks", postHeaders(cookie), JSON.stringify({ version: 1, categories: [], items: {} }));
    assert.equal(put.status, 405);
    assert.ok(Object.keys((await current(cookie)).items).length > 0);
  });
  test("CSRF: missing custom header, wrong or missing Origin are refused", async () => {
    const cookie = await login();
    const cases = [
      { ...postHeaders(cookie), "X-Rent-Open-Request": undefined },
      { ...postHeaders(cookie), Origin: "https://evil.example" },
      { ...postHeaders(cookie), Origin: undefined },
    ];
    const body = JSON.stringify({ items: { "rent-591-1": null } });
    for (const headers of cases) {
      for (const k of Object.keys(headers)) if (headers[k] === undefined) delete headers[k];
      assert.equal((await raw("POST", "/api/bookmarks/changes", headers, body)).status, 403);
    }
    const textPlain = await raw("POST", "/api/bookmarks/changes", { ...postHeaders(cookie), "Content-Type": "text/plain" }, body);
    assert.equal(textPlain.status, 415);
    assert.equal((await raw("GET", "/api/bookmarks/changes", { Cookie: cookie })).status, 405);
    assert.equal((await raw("POST", "/api/bookmarks/events", postHeaders(cookie), "{}")).status, 405);
    assert.equal((await raw("GET", "/api/bookmarks/other", { Cookie: cookie })).status, 404);
  });
  test("malformed, prototype-polluting, or oversized changes are refused", async () => {
    const cookie = await login();
    const bad = [
      "not json",
      "[]",
      '{"items":{"__proto__":{"categoryId":"x","note":""}}}',
      JSON.stringify({ items: { "../etc": item } }),
      JSON.stringify({ items: { "rent-591-1": { ...item, note: "x".repeat(5000) } } }),
      JSON.stringify({ items: { "rent-591-1": { categoryId: "<script>", note: "" } } }),
      JSON.stringify({ categories: [{ id: "x", name: "y".repeat(41) }] }),
      JSON.stringify({ items: Object.fromEntries(Array.from({ length: 201 }, (_, i) => [`id-${i}`, null])) }),
    ];
    for (const body of bad) assert.equal((await raw("POST", "/api/bookmarks/changes", postHeaders(cookie), body)).status, 400, body.slice(0, 60));
    const huge = await raw("POST", "/api/bookmarks/changes", postHeaders(cookie), "x".repeat(100 * 1024));
    assert.equal(huge.status, 413);
  });
  test("unknown fields are dropped, not stored", () => {
    const changes = validateChanges({ extra: "<script>", items: { a: { categoryId: "", note: "", html: "<img>" } } });
    assert.deepEqual(Object.keys(changes.items.a), ["categoryId", "note"]);
    const doc = applyChanges({ version: 1, categories: [], items: {} }, changes, "2026-11-08T00:00:00.000Z");
    assert.deepEqual(Object.keys(doc.items.a), ["categoryId", "note", "updatedAt"]);
    assert.deepEqual(Object.keys(validateBookmarks({ ...doc, extra: 1 })), ["version", "categories", "items"]);
  });
});

describe("static files: traversal and leaks", () => {
  const attacks = [
    "/../.env",
    "/..%2f.env",
    "/%2e%2e/.env",
    "/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
    "/.env",
    "/%2eenv",
    "/assets/../../.env",
    "/data/listing-photos/../../.env",
    "/data/listing-photos/%2e%2e/%2e%2e/.env",
    "/data/listing-photos/..%5c..%5c.env",
    "/link.html",
    "/notes.txt",
    "/index.html%00.jpg",
    "/%E0%A4%A",
  ];
  for (const target of attacks) {
    test(`${target} is not served even when logged in`, async () => {
      const cookie = await login();
      const res = await raw("GET", target, { Cookie: cookie });
      assert.ok([400, 404].includes(res.status), `${target} -> ${res.status}`);
      assert.doesNotMatch(res.body, /SECRET|leak|OUTSIDE|root:/);
    });
  }
  test("absolute-form request target and odd methods are refused", async () => {
    const cookie = await login();
    assert.equal((await raw("GET", "http://evil.example/", { Cookie: cookie })).status, 400);
    for (const method of ["DELETE", "PATCH", "OPTIONS", "TRACE"]) {
      assert.equal((await raw(method, "/api/bookmarks", { Cookie: cookie })).status, 405, method);
    }
  });
  test("authenticated responses stay out of shared caches", async () => {
    const cookie = await login();
    for (const target of ["/", "/assets/app.js", "/data/listing-photos/rent-591-1/0.jpg", "/api/bookmarks"]) {
      assert.match((await raw("GET", target, { Cookie: cookie })).headers["cache-control"], /private/, target);
    }
  });
});
