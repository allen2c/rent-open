// Bookmarks: one category + a note per listing, stored in <instance>/data/bookmarks.json
// through /api/bookmarks: the dev server (vite.config.ts) or the production server (server/).
// Several people edit at once: each change is sent on its own (POST /api/bookmarks/changes)
// and every open page hears all changes over an event stream (/api/bookmarks/events).

import { t } from "./i18n";

export type Category = { id: string; name: string };
export type Bookmark = { categoryId: string; note: string; updatedAt: string };
type Doc = { version: 1; categories: Category[]; items: Record<string, Bookmark> };

let doc: Doc = { version: 1, categories: [], items: {} }; // the server's document + changes not yet confirmed
const pendingItems = new Map<string, Bookmark | null>();
const pendingCategories = new Map<string, Category>();
const listeners = new Set<() => void>();
let saveTimer: number | undefined;
let retryTimer: number | undefined;
let stream: EventSource | undefined;

// The production server (server/server.mjs) refuses API writes without this header (CSRF guard)
// and answers 401 once the session has ended.
const API_HEADERS = { "X-Rent-Open-Request": "1" };
const toLogin = () => window.location.assign("/login");

// Built-in categories, in funnel order. Ones missing from an older
// bookmarks.json are added on load (custom categories are kept as they are).
export const INTERESTED = "interested";
export const WANT_TO_VISIT = "want-to-visit";
export const REJECTED = "rejected";
// Their names show in the page's language whatever name the stored document has.
const BUILT_IN: Category[] = [INTERESTED, WANT_TO_VISIT, "contacted", "viewing-scheduled", "viewed", REJECTED].map((id) => ({
  id,
  name: t.bookmarkCategories[id],
}));
const builtInName = (id: string) => BUILT_IN.find((c) => c.id === id)?.name;

// Sent to the server once per page load: if the server refuses them, they still show
// here, without a retry loop.
let builtInsSent = false;
function addMissingBuiltIns(): boolean {
  let added = false;
  BUILT_IN.forEach((category, index) => {
    if (doc.categories.some((c) => c.id === category.id)) return;
    // insert before the next built-in that exists, so the funnel order holds
    const next = BUILT_IN.slice(index + 1).find((b) => doc.categories.some((c) => c.id === b.id));
    const at = next ? doc.categories.findIndex((c) => c.id === next.id) : doc.categories.length;
    const copy = { ...category };
    doc.categories.splice(at, 0, copy);
    if (!builtInsSent) pendingCategories.set(copy.id, copy);
    added = true;
  });
  return added;
}

// The page renders first; receive() redraws it once the bookmarks arrive.
export async function loadBookmarks(): Promise<void> {
  await refresh();
  listen();
}

async function refresh(): Promise<void> {
  try {
    const response = await fetch("/api/bookmarks", { headers: API_HEADERS });
    if (response.status === 401) return toLogin();
    if (response.ok) receive(await response.json());
  } catch {
    // dev server not available (e.g. static build): bookmarks stay empty
  }
}

// Event stream: the whole document on connect and after anyone's change. The browser
// reconnects by itself after a network error; a refused stream (401) closes for good.
function listen() {
  if (typeof EventSource === "undefined") return;
  stream?.close();
  stream = new EventSource("/api/bookmarks/events");
  stream.addEventListener("bookmarks", (event) => receive(JSON.parse((event as MessageEvent).data)));
  stream.onerror = () => {
    if (stream?.readyState !== EventSource.CLOSED) return;
    fetch("/api/bookmarks", { headers: API_HEADERS })
      .then((response) => (response.status === 401 ? toLogin() : window.setTimeout(listen, 5000)))
      .catch(() => window.setTimeout(listen, 5000));
  };
}
// phones freeze background tabs: on return, reopen a dropped stream (it resends the document)
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && stream?.readyState === EventSource.CLOSED) listen();
});

// A document from the server, with this page's unconfirmed changes laid over it.
function receive(next: Doc) {
  const before = visibleState(doc);
  doc = {
    version: 1,
    categories: next.categories.map((c) => pendingCategories.get(c.id) ?? c),
    items: { ...next.items },
  };
  for (const c of pendingCategories.values()) if (!doc.categories.some((x) => x.id === c.id)) doc.categories.push(c);
  for (const [id, b] of pendingItems) {
    if (b) doc.items[id] = b;
    else delete doc.items[id];
  }
  if (addMissingBuiltIns() && !builtInsSent) {
    builtInsSent = true;
    save();
  }
  // our own change coming back only differs by the server's timestamp: no redraw (it would
  // jump the list while a note is being typed)
  if (visibleState(doc) !== before) notify();
}
const visibleState = (d: Doc) =>
  JSON.stringify([d.categories, Object.entries(d.items).map(([id, b]) => [id, b.categoryId, b.note]).sort()]);

function notify() {
  listeners.forEach((listener) => listener());
}

// Send what changed since the last send; a failed send is retried, a refused one dropped.
function save() {
  window.clearTimeout(saveTimer);
  saveTimer = window.setTimeout(flush, 300);
}

async function flush() {
  window.clearTimeout(retryTimer);
  if (!pendingItems.size && !pendingCategories.size) return;
  const items = new Map(pendingItems);
  const categories = new Map(pendingCategories);
  const confirm = () => {
    for (const [id, b] of items) if (pendingItems.get(id) === b) pendingItems.delete(id);
    for (const [id, c] of categories) if (pendingCategories.get(id) === c) pendingCategories.delete(id);
  };
  try {
    const response = await fetch("/api/bookmarks/changes", {
      method: "POST",
      headers: { ...API_HEADERS, "Content-Type": "application/json" },
      body: JSON.stringify({ items: Object.fromEntries(items), categories: [...categories.values()] }),
    });
    if (response.status === 401) return toLogin();
    confirm();
    if (response.ok) receive(await response.json());
    else {
      console.warn("bookmark change refused", response.status);
      await refresh(); // show what the server kept, not the refused change
    }
  } catch {
    retryTimer = window.setTimeout(flush, 5000); // offline: keep the changes and try again
  }
}
window.addEventListener("online", () => void flush());

export const onBookmarksChange = (listener: () => void) => listeners.add(listener);
export const categories = (): Category[] => doc.categories.map((c) => ({ ...c, name: builtInName(c.id) ?? c.name }));
export const categoryName = (id: string | undefined) =>
  (id ? builtInName(id) : undefined) ?? doc.categories.find((c) => c.id === id)?.name;
export const bookmarkOf = (listingId: string): Bookmark | undefined => doc.items[listingId];
// every listing id with a bookmark, including listings no longer collected
export const bookmarkIds = () => Object.keys(doc.items);

// Show a change at once and queue it for the server (null removes the bookmark).
function setItem(listingId: string, item: Omit<Bookmark, "updatedAt"> | null) {
  const bookmark = item && { ...item, updatedAt: new Date().toISOString() };
  if (bookmark) doc.items[listingId] = bookmark;
  else delete doc.items[listingId];
  pendingItems.set(listingId, bookmark);
  save();
  notify();
}

export function setCategory(listingId: string, categoryId: string | null) {
  const current = doc.items[listingId];
  if (!categoryId || current?.categoryId === categoryId) {
    // clicking the active category again removes the bookmark (keeps the note if any)
    setItem(listingId, current?.note ? { categoryId: "", note: current.note } : null);
  } else {
    setItem(listingId, { categoryId, note: current?.note ?? "" });
  }
}

export function setNote(listingId: string, note: string) {
  const current = doc.items[listingId];
  if (!current && !note) return;
  setItem(listingId, { categoryId: current?.categoryId ?? "", note });
}

export function addCategory(name: string): Category | undefined {
  const trimmed = name.trim();
  if (!trimmed) return;
  const existing = categories().find((c) => c.name === trimmed);
  if (existing) return existing;
  const category = { id: `custom-${Date.now().toString(36)}`, name: trimmed };
  doc.categories.push(category);
  pendingCategories.set(category.id, category);
  save();
  notify();
  return category;
}
