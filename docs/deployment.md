# Putting it online

The site is static (listings are bundled into the JavaScript at build time), but
it shows phone numbers and photos, so the production server puts **everything**
behind a username and password. Collection keeps running on your own machine;
`npm run deploy` pushes the result to a small VM, reachable through a Cloudflare
Tunnel (no open inbound ports).

```
your machine (collect, build) ──rsync over ssh──▶ VM /opt/rent-open/
                                                  compose.yml  web + cloudflared
                                                  .env         4 keys, mode 600
                                                  site/        dist/
                                                  photos/      data/listing-photos/
                                                  data/        bookmarks.json, sessions.json
browser ──HTTPS──▶ Cloudflare ──tunnel──▶ cloudflared ──▶ web:8080
```

## The server

`server/server.mjs` is a dependency-free Node 22 server (`server/Dockerfile`,
run by `deploy/compose.yml`). Only `/login` and `/api/login` work without a
session; site files, photos and the API all need one.

| Concern | What it does |
| --- | --- |
| Configuration | refuses to start without `AUTH_USERNAME`, with a password under 12 characters, or with a `PUBLIC_ORIGIN` that is not a bare `scheme://host[:port]` |
| Sessions | 32 random bytes per session; only a SHA-256 is stored (`data/sessions.json`, at most 50); cookie `__Host-rent_open_session`, HttpOnly, Secure, SameSite=Strict, 30 days (`SESSION_DAYS`). Logout ends the session; changing the username or password ends all of them |
| Password guessing | constant-time compare of both fields, 400 ms delay on failure; 5 failures per client IP (`CF-Connecting-IP`) or 20 in total within 15 minutes lock logins until the window passes |
| CSRF | every POST must carry `Origin` equal to `PUBLIC_ORIGIN`; bookmark changes also need the header `x-rent-open-request: 1` and `Content-Type: application/json` |
| Caching | every response is `Cache-Control: private`, so Cloudflare's edge never stores a page and serves it past the login |
| Files | decoded paths are checked, dot-segments and dotfiles refused, symlinks resolved and kept inside the root, only listed file types served |
| Headers | CSP (`script-src 'self'`, `frame-ancestors 'none'`, …), `nosniff`, `X-Frame-Options: DENY`, HSTS on https, `noindex` |
| Request sizes | 4 KB login form, 64 KB per bookmark change (≤ 200 items); slow senders time out |
| Redirects | after login it returns only to a share link of the form `/?listing=<id>` (optionally `&view=detail`), otherwise `/` |
| Container | non-root (uid 1000), read-only filesystem, `cap_drop: ALL`, no-new-privileges, 128 MB; each container gets only the variables it needs |

A share link opened from another app arrives without the SameSite=Strict
cookie, so the server answers with a tiny meta-refresh page that requests the
same URL from its own origin (no script, so the CSP stays strict).

### Bookmarks, shared live

`GET /api/bookmarks` returns the document; `POST /api/bookmarks/changes` sends
only the changed items or categories (validated, written atomically; there is
no whole-document PUT). Every open page listens on `GET /api/bookmarks/events`
(server-sent events) and gets the whole document after each change, so two
people can edit at once. A heartbeat every 25 s keeps Cloudflare's 100 s idle
timeout away and drops streams whose session has ended; at most 20 streams, the
oldest is closed first (browsers reconnect by themselves).

The dev server (`npm run dev`, Vite) serves the same bookmark API from the same
store code, without a login, on your machine only. Point
`RENT_OPEN_BOOKMARKS_PATH` at a copy when testing.

## Setup

1. **A VM** with Docker (compose plugin), rsync and curl, and SSH key login for
   a user that can write `/opt` and run Docker. 1 CPU and 1 GB RAM is enough.
2. **A Cloudflare Tunnel** (Cloudflare Zero Trust dashboard): create a tunnel
   of the `cloudflared` kind, copy its token, and add a public hostname such as
   `rent.example.com` pointing to the service `http://web:8080`. The domain must
   be on Cloudflare.
3. **Keys** in the instance `.env` (see `.env.example`):

   | Key | Example |
   | --- | --- |
   | `DEPLOY_SSH_TARGET` | `root@203.0.113.10` (stays local) |
   | `PUBLIC_ORIGIN` | `https://rent.example.com` |
   | `AUTH_USERNAME`, `AUTH_PASSWORD` | one shared login; password ≥ 12 characters |
   | `CLOUDFLARE_TUNNEL_TOKEN` | the tunnel token |

   Only the last four are copied to the VM (`/opt/rent-open/.env`, mode 600);
   Google and Jev keys never leave your machine.

## Deploying

```sh
npm run test-server            # attack tests for server.mjs (node --test)
npm run deploy                 # bookmarks → build → site + photos → restart → check
npm run deploy -- --no-photos  # skip the photo sync
```

`scripts/deploy.sh` is re-runnable: rsync sends only changes and resumes a
broken photo upload. Steps:

1. **Bookmarks:** the VM copy is the original once the site is live, so it is
   pulled into `<instance>/data/bookmarks.json` first. Only the very first
   deploy pushes your local copy up. Edit bookmarks on the live site; local
   edits are overwritten on the next deploy.
2. `npm run build` with `RENT_OPEN_INSTANCE_DIR` set, then rsync `dist/`, the
   photos, `server/` and `deploy/compose.yml`.
3. Writes the remote `.env`, runs `docker compose up -d --build --wait`.
4. Checks on the VM (port 18027, bound to localhost): `/login` 200, `/` 303,
   `/api/bookmarks` 401.

Run `npm run test-server` after any change to `server/server.mjs`.

## Taking it down

1. Run `npm run deploy -- --no-photos` once more (or rsync
   `/opt/rent-open/data/bookmarks.json` down) so you keep the latest bookmarks.
2. On the VM: `cd /opt/rent-open && docker compose down`, then
   `docker image rm rent-open-web:local` and `rm -rf /opt/rent-open`.
3. In the Cloudflare dashboard, delete the public hostname and the tunnel.
   Until then the hostname answers with a Cloudflare error page.

To come back, restore the `.env` keys, create a tunnel again and deploy.
