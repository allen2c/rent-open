import { createReadStream, existsSync, mkdirSync, realpathSync, statSync } from "node:fs";
import { dirname, extname, join, resolve, sep } from "node:path";
import { defineConfig, searchForWorkspaceRoot, type Plugin } from "vite";
// the production server's store, so local and live behave the same
import { BookmarkStore, validateChanges } from "./server/server.mjs";

const ROOT = import.meta.dirname;
// The instance directory holds one search: config.json and data/ (listings, commute grids,
// map overlays, floor plans, photos, bookmarks). Default: this repository.
const INSTANCE_DIR = resolve(ROOT, process.env.RENT_OPEN_INSTANCE_DIR || ".");
const DATA_DIR = join(INSTANCE_DIR, "data");
// No config.json yet: the example config, so a fresh clone starts up.
const CONFIG_PATH = existsSync(join(INSTANCE_DIR, "config.json"))
  ? join(INSTANCE_DIR, "config.json")
  : join(ROOT, "config.example.json");
// RENT_OPEN_BOOKMARKS_PATH points the store at a copy (e.g. a sandbox for UI tests).
const BOOKMARKS_PATH = resolve(ROOT, process.env.RENT_OPEN_BOOKMARKS_PATH || join(DATA_DIR, "bookmarks.json"));

// Bookmarks API on the dev server (no login here; it listens on this machine only):
//   GET  /api/bookmarks          the bookmarks document
//   POST /api/bookmarks/changes  change some items or categories, answers the new document
//   GET  /api/bookmarks/events   event stream of the whole document
function bookmarksApi(): Plugin {
  return {
    name: "bookmarks-api",
    configureServer(server) {
      // a fresh instance has no data/ yet: the first bookmark creates it
      mkdirSync(dirname(BOOKMARKS_PATH), { recursive: true });
      const store = new BookmarkStore(BOOKMARKS_PATH);
      const sendJson = (res: import("node:http").ServerResponse, status: number, value: unknown) => {
        res.statusCode = status;
        res.setHeader("Content-Type", "application/json; charset=utf-8");
        res.end(JSON.stringify(value));
      };
      server.middlewares.use("/api/bookmarks", (req, res) => {
        const route = (req.url ?? "/").split("?")[0];
        if (route === "/" && req.method === "GET") return sendJson(res, 200, store.read());
        if (route === "/events" && req.method === "GET") return store.subscribe(res);
        if (route === "/changes" && req.method === "POST") {
          let body = "";
          req.on("data", (chunk) => (body += chunk));
          req.on("end", () => {
            try {
              sendJson(res, 200, store.change(validateChanges(JSON.parse(body))));
            } catch (error) {
              sendJson(res, 400, { error: String(error) });
            }
          });
          return;
        }
        sendJson(res, 405, { error: "method not allowed" });
      });
    },
  };
}

// Listing photos: a photo's localPath ("data/listing-photos/...") is relative to the instance
// directory, which may lie outside this repository.
const PHOTO_TYPES: Record<string, string> = {
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".png": "image/png",
  ".webp": "image/webp",
  ".gif": "image/gif",
  ".avif": "image/avif",
};
function listingPhotos(): Plugin {
  const linkedDir = join(DATA_DIR, "listing-photos");
  const photoDir = existsSync(linkedDir) ? realpathSync(linkedDir) : linkedDir;
  return {
    name: "listing-photos",
    configureServer(server) {
      server.middlewares.use("/data/listing-photos", (req, res, next) => {
        let relative: string;
        try {
          relative = decodeURIComponent((req.url ?? "/").split("?")[0]);
        } catch {
          return next();
        }
        const file = resolve(photoDir, `.${relative}`);
        const type = PHOTO_TYPES[extname(file).toLowerCase()];
        if (!type || !file.startsWith(photoDir + sep) || !existsSync(file) || !statSync(file).isFile()) {
          res.statusCode = 404;
          return res.end();
        }
        res.setHeader("Content-Type", type);
        res.setHeader("Cache-Control", "max-age=3600");
        createReadStream(file).pipe(res);
      });
    },
  };
}

// The instance may lie outside the Vite root, where the dev server does not watch by
// default: watch the config and the data the page imports, so a collector run or a new
// commute grid shows up on reload without restarting the server.
function watchInstance(): Plugin {
  return {
    name: "watch-instance",
    configureServer(server) {
      server.watcher.add([CONFIG_PATH, ...["listings", "floor-plans", "map-overlays"].map((d) => join(DATA_DIR, d)), join(DATA_DIR, "commute-grid*.json")]);
    },
  };
}

export default defineConfig({
  plugins: [bookmarksApi(), listingPhotos(), watchInstance()],
  resolve: {
    alias: {
      "@config": CONFIG_PATH,
      "@instance-data": DATA_DIR,
    },
  },
  server: {
    // only the config file and data/ of the instance (data/ may be a symlink to somewhere else)
    fs: {
      allow: [searchForWorkspaceRoot(ROOT), CONFIG_PATH, DATA_DIR, ...(existsSync(DATA_DIR) ? [realpathSync(DATA_DIR)] : [])],
    },
    watch: {
      ignored: [
        BOOKMARKS_PATH,
        "**/data/bookmarks.json",
        "**/data/raw/**",
        "**/data/listing-photos/**",
        "**/data/cache/**",
      ],
    },
  },
});
