import L from "leaflet";
import {
  addCategory,
  bookmarkIds,
  bookmarkOf,
  categories,
  categoryName,
  INTERESTED,
  loadBookmarks,
  onBookmarksChange,
  REJECTED,
  setCategory,
  setNote,
} from "./bookmarks";
import { floorPlanSvg, hasFloorPlan, indoorArea, isWalkable, loadFloorPlan, PING_PER_SQUARE_METER } from "./floor-plan";
import { openLightbox } from "./lightbox";
import { createSheet } from "./sheet";
import { criteria as configCriteria } from "./config";
import { t } from "./i18n";
import {
  CRITERIA_EXPLANATION,
  DUPLICATE_METERS,
  type Listing,
  PEOPLE,
  STATUS_COLORS,
  STATUS_LABELS,
  STATUS_RANK,
  type Status,
  commuteOf,
  criterionLabel,
  groupOf,
  legalUseUnclear,
  isRepresentative,
  listings,
  othersOf,
  ownStatus,
  possibleGroups,
  postsDisagree,
  sourceName,
  statusOf,
  surelyRejected,
  unitKindLabel,
  watchAreaOf,
  WATCH_AREAS,
  worstCommute,
} from "./listing-data";

// List state. The "listings" tab filters by criteria; the "bookmarks" tab
// shows one bookmark category. Remembered per browser.
type View = "listings" | "bookmarks";
type CriteriaFilter = "pass" | "pass-or-unknown" | "all";
// "commute" = the longest commute of all; "person:<id>" = one person's commute
type SortKey = string;
type ListState = {
  view: View;
  criteria: CriteriaFilter;
  bookmarkCategory: string; // "" = every bookmarked listing except rejected; UNBOOKMARKED = flats with no bookmark yet
  sort: SortKey;
  maxTotal: number | null;
  maxMinutes: Record<string, number | null>; // person id -> commute limit
  balconyConfirmed: boolean;
  showRejected: boolean; // listings tab: also show flats bookmarked as rejected
  watchAreaOnly: boolean; // listings tab: only the watch areas (config.json watchAreas), whatever the criteria say
};
const DEFAULT_STATE: ListState = {
  view: "listings",
  criteria: "pass-or-unknown",
  bookmarkCategory: "",
  sort: "commute",
  maxTotal: null,
  maxMinutes: {},
  balconyConfirmed: false,
  showRejected: false,
  watchAreaOnly: false,
};
const STATE_KEY = "rent-open.listState.v1";
function loadState(): ListState {
  try {
    const saved = JSON.parse(localStorage.getItem(STATE_KEY) ?? "{}");
    const state: ListState = { ...DEFAULT_STATE, ...saved, maxMinutes: { ...saved.maxMinutes } };
    // a sort by someone no longer in config.json (or by commute with nobody configured) falls back
    if (!SORT_KEYS.includes(state.sort)) state.sort = SORT_KEYS[0];
    return state;
  } catch {
    return { ...DEFAULT_STATE, maxMinutes: {} };
  }
}
function saveState(state: ListState) {
  try {
    localStorage.setItem(STATE_KEY, JSON.stringify(state));
  } catch {
    // storage unavailable: state just isn't remembered
  }
}
// order = order of the buttons; the first is the default
const FILTER_LABELS: Record<CriteriaFilter, string> = t.filterLabels;
// With one person "commute" is that person's commute, so there is no separate per-person sort.
const SORTS_SHOWN: { key: SortKey; label: string; short: string; hint: string }[] = [
  ...(PEOPLE.length === 1
    ? [{ key: "commute", label: t.sortPerson(PEOPLE[0].name), short: t.sortPersonShort(PEOPLE[0].name), hint: t.sortPersonHint(PEOPLE[0].name) }]
    : PEOPLE.length
      ? [
          { key: "commute", label: t.sortEveryone(PEOPLE.length), short: t.sortEveryoneShort(PEOPLE.length), hint: t.sortEveryoneHint(PEOPLE.length) },
          ...PEOPLE.map((p) => ({ key: `person:${p.id}`, label: t.sortPerson(p.name), short: t.sortPersonShort(p.name), hint: t.sortPersonHint(p.name) })),
        ]
      : []),
  { key: "total", label: t.sortTotal, short: t.sortTotal, hint: t.sortTotalHint },
  { key: "area", label: t.sortArea, short: t.sortArea, hint: t.sortAreaHint },
];
const SORT_KEYS = SORTS_SHOWN.map((s) => s.key);
const sortInfo = (key: SortKey) => SORTS_SHOWN.find((s) => s.key === key) ?? SORTS_SHOWN[0];
// Filter choices scale with the configured limits (e.g. 40,000 -> 25,000 30,000 35,000 40,000).
const TOTAL_OPTIONS = configCriteria.maxMonthlyTotalTwd
  ? [0.625, 0.75, 0.875, 1].map((f) => Math.round((configCriteria.maxMonthlyTotalTwd! * f) / 1000) * 1000)
  : [20000, 30000, 40000, 50000];
const MINUTE_LIMIT = configCriteria.maxCommuteMinutesEachPerson ?? 60;
const MINUTE_OPTIONS = [25, 15, 10, 5, 0].map((d) => MINUTE_LIMIT - d).filter((m) => m > 0);
type ControlPanel = "criteria" | "sort" | "filters" | "help";

const tri = (value: boolean | null | undefined) =>
  value === true
    ? `<span class="tri yes">${t.triYes}</span>`
    : value === false
      ? `<span class="tri no">${t.triNo}</span>`
      : `<span class="tri unknown">${t.triUnknown}</span>`;
// a duplex is shown, not filtered: it only lowers the area requirement
const duplexTag = (l: Listing) =>
  l.isDuplex === true
    ? `<span class="duplex-tag">${t.duplex}</span>`
    : l.isDuplex === null
      ? `<span class="duplex-tag unsure">${t.duplexUnsure}</span>`
      : "";
// listings kept in view for the going rate around a watch area, whatever the criteria say
const watchAreaTag = (l: Listing) => {
  const area = watchAreaOf(l);
  return area ? `<span class="watch-area-tag">${escapeHtml(area.name)}</span>` : "";
};
const photoSrc = (p: any) => (p.localPath ? `/${p.localPath}` : p.sourceUrl);
const escapeHtml = (s: unknown) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const money = (n: number | null | undefined) => t.amount(n);
// "<b>NT$36,000</b>" / "<b>36,000</b> 元"
const priceHtml = (n: number | null | undefined) => `<b class="price">${money(n)}</b>${t.currencySuffix}`;
// rent first, the management fee beside it: unknown "?", none, or already in the rent
const feeText = (l: Listing) =>
  l.managementFeeIncluded
    ? t.feeIncluded
    : l.managementFeeTwd == null
      ? t.feeUnknown
      : l.managementFeeTwd === 0
        ? t.feeNone
        : t.feeAmount(l.managementFeeTwd);
const floorText = (l: Listing) => (l.floor != null ? t.floor(l.floor, l.totalFloors) : "");
const orUnknown = (v: unknown) => (v == null ? "?" : escapeHtml(v));
const layoutText = (l: Listing, withBathrooms = false) =>
  t.layout(orUnknown(l.rooms), orUnknown(l.livingRooms), withBathrooms ? orUnknown(l.bathrooms) : undefined);
// "Alex <b>30</b> · Sam <b>6</b> min"; empty with nobody configured
const commuteLine = (l: Listing, bold: boolean) =>
  PEOPLE.length
    ? PEOPLE.map((p) => `${p.name} ${bold ? `<b>${commuteOf(l, p.id) ?? "?"}</b>` : commuteOf(l, p.id) ?? "?"}`).join(" · ") +
      ` ${t.minutesUnit}`
    : "";
const newTag = `<span class="new-tag">${t.newTag}</span>`;
const withTransit = (line: string, l: Listing) => [line, transitText(l)].filter(Boolean).join(" · ");
const transitText = (l: Listing) =>
  l.nearestTransit?.name ? `${escapeHtml(l.nearestTransit.name)}${l.nearestTransit.meters != null ? ` ${l.nearestTransit.meters}m` : ""}` : "";

// Bookmarks tab chip for flats nobody has bookmarked yet (daily triage). Not a category id:
// those are built-in words or "custom-…".
const UNBOOKMARKED = "unbookmarked";

// "new": first seen in the latest collection day (not in the very first one, when everything was new)
// (collection days of the listing sites only: a flat we visited is added at any time)
const collected = listings.filter((l) => l.source !== "site-visit");
const latestSeen = collected.reduce((max, l) => Math.max(max, Date.parse(l.lastSeenAt ?? l.firstSeenAt ?? 0) || 0), 0);
const earliestSeen = collected.reduce((min, l) => Math.min(min, Date.parse(l.firstSeenAt ?? 0) || Infinity), Infinity);
const isNew = (l: Listing) => {
  const seen = Date.parse(l.firstSeenAt ?? "");
  return seen > latestSeen - 24 * 3600e3 && seen > earliestSeen + 3600e3;
};

// Map pins. Fill colour = criteria status; a bookmarked flat becomes a larger
// teardrop pin in its category colour with a glyph, plus a small status dot,
// so bookmark state reads at a glance. Colours avoid the status palette.
const BOOKMARK_MARKS: Record<string, { glyph: string; color: string }> = {
  [INTERESTED]: { glyph: "♥", color: "#e64980" },
  "want-to-visit": { glyph: "★", color: "#4263eb" },
  contacted: { glyph: "☎", color: "#1098ad" },
  "viewing-scheduled": { glyph: t.viewingScheduledGlyph, color: "#ae3ec9" },
  viewed: { glyph: "✓", color: "#8a5a2b" },
  [REJECTED]: { glyph: "✕", color: "#868e96" },
};
const markOf = (categoryId: string) =>
  BOOKMARK_MARKS[categoryId] ?? { glyph: escapeHtml((categoryName(categoryId) ?? "?").slice(0, 1)), color: "#495057" };
const PIN_HEIGHT = { plain: 11, bookmarked: 38 }; // px from the location up to the top of the pin
const STATUS_Z: Record<Status, number> = { pass: 600, unknown: 300, fail: 0 };
const FOCUS_ZOOM = 15;
const PHONE = window.matchMedia("(max-width: 600px)");
const listingIds = new Set(listings.map((l) => l.id));

export function mountListings(map: L.Map) {
  const state = loadState();
  let selectedId: string | null = null;
  let openControl: ControlPanel | null = null;
  const markers = new Map<string, L.Marker>();
  const markerLayer = L.layerGroup().addTo(map);
  // wide screens: the overview card is a map popup; phones: a compact card above the sheet
  const overview = L.popup({ autoPan: false, closeButton: true, maxWidth: 320, minWidth: 280, className: "overview-popup", offset: [0, -8] });

  const panel = document.createElement("aside");
  panel.id = "listings";
  document.body.appendChild(panel);
  const card = document.createElement("div");
  card.id = "selected-card";
  card.hidden = true;
  document.body.appendChild(card);
  const detail = document.createElement("div");
  detail.id = "listing-detail";
  detail.hidden = true;
  document.body.appendChild(detail);

  const byId = (id: string | null) => listings.find((l) => l.id === id);
  const within = (value: number | null | undefined, max: number | null) => max == null || (value != null && value <= max);
  // the bookmark of the flat: this post's, else one on another post of the same flat
  const flatCategory = (l: Listing): string =>
    bookmarkOf(l.id)?.categoryId || (groupOf.get(l.id) ?? []).map((d) => bookmarkOf(d.id)?.categoryId).find(Boolean) || "";
  const isRejected = (l: Listing) => (groupOf.get(l.id) ?? [l]).some((d) => bookmarkOf(d.id)?.categoryId === REJECTED);
  const showingUnbookmarked = () => state.view === "bookmarks" && state.bookmarkCategory === UNBOOKMARKED;
  // no post of the flat is bookmarked, and the listings tab's filters would show it
  const isUnbookmarked = (l: Listing) => isRepresentative(l) && !flatCategory(l) && !surelyRejected(l) && matchesListingFilters(l);
  const matchesFilter = (l: Listing) => {
    if (showingUnbookmarked()) return isUnbookmarked(l);
    if (state.view === "bookmarks") {
      const categoryId = bookmarkOf(l.id)?.categoryId;
      return state.bookmarkCategory ? categoryId === state.bookmarkCategory : Boolean(categoryId) && categoryId !== REJECTED;
    }
    return !surelyRejected(l) && (state.showRejected || !isRejected(l)) && matchesListingFilters(l);
  };
  const matchesListingFilters = (l: Listing) => {
    const status = statusOf(l);
    // watch-area listings are there to show the going rate: the default view keeps them even when not a fit
    const inWatchArea = Boolean(watchAreaOf(l));
    if (state.watchAreaOnly && !inWatchArea) return false;
    if (!state.watchAreaOnly && state.criteria === "pass" && status !== "pass") return false;
    if (!state.watchAreaOnly && !inWatchArea && state.criteria === "pass-or-unknown" && status === "fail") return false;
    return (
      within(l.totalMonthlyTwd, state.maxTotal) &&
      PEOPLE.every((p) => within(commuteOf(l, p.id), state.maxMinutes[p.id] ?? null)) &&
      (!state.balconyConfirmed || l.hasBalcony === true)
    );
  };
  const minutesOf = (l: Listing, person: string) => commuteOf(l, person) ?? 999;
  const compare = (key: SortKey): ((a: Listing, b: Listing) => number) => {
    if (key.startsWith("person:")) {
      const person = key.slice("person:".length);
      return (a, b) => minutesOf(a, person) - minutesOf(b, person) || worstCommute(a) - worstCommute(b);
    }
    if (key === "total") return (a, b) => (a.totalMonthlyTwd ?? 1e9) - (b.totalMonthlyTwd ?? 1e9) || worstCommute(a) - worstCommute(b);
    if (key === "area") return (a, b) => (b.areaPing ?? 0) - (a.areaPing ?? 0) || worstCommute(a) - worstCommute(b);
    return (a, b) => worstCommute(a) - worstCommute(b) || (a.totalMonthlyTwd ?? 1e9) - (b.totalMonthlyTwd ?? 1e9);
  };
  const bookmarkTime = (l: Listing) => bookmarkOf(l.id)?.updatedAt ?? "";
  const firstSeen = (l: Listing) => l.firstSeenAt ?? "";
  const visible = () => {
    const rows = listings.filter(matchesFilter);
    // newest first: unbookmarked by first seen, bookmarked by last bookmark change
    const sort = compare(state.sort);
    if (showingUnbookmarked()) return rows.sort((a, b) => firstSeen(b).localeCompare(firstSeen(a)) || sort(a, b));
    if (state.view === "bookmarks") return rows.sort((a, b) => bookmarkTime(b).localeCompare(bookmarkTime(a)));
    // non-matching listings (only in "all") go last, so the top of the list is livable
    return rows
      .filter(isRepresentative)
      .sort((a, b) => STATUS_RANK[statusOf(a)] - STATUS_RANK[statusOf(b)] || sort(a, b));
  };
  // bookmark counts cover listings still on the market; bookmarks of removed ones are counted apart
  const countIn = (categoryId: string) => listings.filter((l) => bookmarkOf(l.id)?.categoryId === categoryId).length;

  // --- phone bottom sheet: peek (tab bar only), half, full (src/sheet.ts) ---------
  const sheet = createSheet(panel, () => PHONE.matches, (state) => {
    if (state === "peek") return;
    closeCard();
    // the commute panel and a raised sheet would overlap
    document.getElementById("panel")?.classList.add("collapsed");
  });
  // phones: opening the commute panel folds the sheet to its tab bar (the panel needs the room)
  const commutePanel = document.getElementById("panel");
  if (commutePanel)
    new MutationObserver(() => {
      if (PHONE.matches && !commutePanel.classList.contains("collapsed") && sheet.state !== "peek") sheet.set("peek");
    }).observe(commutePanel, { attributes: true, attributeFilter: ["class"] });
  // phones: the page itself never scrolls (see body in style.css); undo any scroll that slips through
  window.addEventListener("scroll", () => {
    if (PHONE.matches && (window.scrollX || window.scrollY)) window.scrollTo(0, 0);
  });
  // phones: a pinch outside the map and photo viewer must not zoom the whole page (iOS
  // ignores user-scalable=no; touch-action in style.css covers other browsers)
  document.addEventListener("gesturestart", (e) => {
    if (!PHONE.matches) return;
    const target = e.target instanceof Element ? e.target : null;
    if (!target?.closest(".leaflet-container, #lightbox, #house-tour")) e.preventDefault();
  });

  // --- keep the selected listing inside the part of the map not covered by panels
  const OVERVIEW_CARD_HEIGHT = 380;
  function focusOn(latlng: L.LatLng, zoom: number) {
    const size = map.getSize();
    const controls = document.getElementById("panel");
    const controlsBottom = controls?.offsetParent ? controls.getBoundingClientRect().bottom + 8 : 0;
    let targetX: number;
    let targetY: number;
    if (PHONE.matches) {
      // between the legend strip and whatever covers the bottom: the card, else the sheet
      // (the sheet may still be animating to its new height, so the card wins when open)
      const bottom = (card.hidden ? panel : card).getBoundingClientRect().top - 12;
      targetX = size.x / 2;
      targetY = Math.max(controlsBottom + 24, (controlsBottom + bottom) / 2);
    } else {
      const narrow = window.innerWidth <= 900;
      let visibleLeft = 0;
      let visibleTop = 0;
      let visibleRight = size.x;
      let visibleBottom = size.y;
      if (narrow) {
        visibleBottom -= panel.offsetHeight + 24;
      } else {
        visibleRight -= panel.offsetWidth + 24;
        if (!detail.hidden) visibleRight -= detail.offsetWidth + 12;
      }
      // The commute control panel: expanded on wide screens it covers a left
      // column; collapsed it is a strip along the top.
      if (controls && controls.offsetParent) {
        const rect = controls.getBoundingClientRect();
        if (!narrow && !controls.classList.contains("collapsed")) visibleLeft = rect.right + 12;
        else visibleTop = controlsBottom;
      }
      targetX = Math.max((visibleLeft + visibleRight) / 2, 160);
      // marker sits low enough for the overview card to fit above it
      const popup = map.hasLayer(overview) ? overview.getElement() : undefined;
      const selected = byId(selectedId);
      const cardHeight = (popup?.offsetHeight ?? OVERVIEW_CARD_HEIGHT) + 20 + (selected ? pinHeight(selected) : 0) + 12;
      targetY = Math.min(visibleBottom - 16, Math.max(visibleTop + cardHeight, (visibleTop + visibleBottom) / 2));
    }
    const markerPoint = map.project(latlng, zoom);
    const center = markerPoint.add([size.x / 2 - targetX, size.y / 2 - targetY]);
    map.flyTo(map.unproject(center, zoom), zoom, { duration: 0.5 });
  }

  // --- markers -----------------------------------------------------------------
  const pinHeight = (l: Listing) => (flatCategory(l) ? PIN_HEIGHT.bookmarked : PIN_HEIGHT.plain);
  function pinIcon(l: Listing) {
    const status = statusOf(l);
    const category = flatCategory(l);
    if (!category) {
      return L.divIcon({ className: "listing-pin-icon", html: `<div class="pin plain ${status}"></div>`, iconSize: [22, 22], iconAnchor: [11, 11] });
    }
    const mark = markOf(category);
    return L.divIcon({
      className: "listing-pin-icon",
      html: `<div class="pin bookmarked ${category === REJECTED ? "rejected" : ""}" style="--mark:${mark.color}"><span class="glyph">${mark.glyph}</span><span class="status-dot" style="background:${STATUS_COLORS[status]}"></span></div>`,
      iconSize: [30, 30],
      iconAnchor: [0, 30], // the tip: the teardrop rotates about its bottom-left corner
    });
  }

  const baseZ = new Map<string, number>();
  function renderMarkers(rows: Listing[]) {
    markerLayer.clearLayers();
    markers.clear();
    baseZ.clear();
    for (const l of rows) {
      if (!l.location) continue;
      const category = flatCategory(l);
      const z = (category && category !== REJECTED ? 1000 : 0) + STATUS_Z[statusOf(l)];
      baseZ.set(l.id, z);
      const marker = L.marker([l.location.lat, l.location.lng], {
        icon: pinIcon(l),
        keyboard: false, // the list rows are the keyboard path
        bubblingMouseEvents: false,
        zIndexOffset: z,
      })
        .on("click", () => select(l.id, { scrollList: true, move: "pan" }))
        .on("mouseover", () => hover(l.id, true))
        .on("mouseout", () => hover(l.id, false))
        .addTo(markerLayer);
      // hover labels only with a mouse: on touch they stick after a tap
      if (!PHONE.matches)
        marker.bindTooltip(`${t.priceWithFee(money(l.rentTwd), feeText(l))} · ${escapeHtml(l.title)}${category ? ` · ${escapeHtml(categoryName(category))}` : ""}`, {
          direction: "top",
          offset: [0, -pinHeight(l)],
        });
      markers.set(l.id, marker);
    }
  }

  function styleMarker(id: string, look: "plain" | "hover" | "selected") {
    const marker = markers.get(id);
    const pin = marker?.getElement()?.querySelector(".pin");
    if (!marker || !pin) return;
    pin.classList.toggle("hovered", look === "hover");
    pin.classList.toggle("selected", look === "selected");
    marker.setZIndexOffset(look === "plain" ? baseZ.get(id) ?? 0 : 5000);
  }

  function hover(id: string, on: boolean) {
    if (id === selectedId) return;
    styleMarker(id, on ? "hover" : "plain");
    panel.querySelector(`li[data-id="${id}"]`)?.classList.toggle("hovered", on);
  }

  // --- bookmarks ------------------------------------------------------------------
  // compact: glyph-only chips (the active one keeps its name), for the phone card
  function chipsInner(l: Listing, withAdd: boolean, compact = false) {
    const active = bookmarkOf(l.id)?.categoryId;
    return (
      categories()
        .map((c) => {
          const on = c.id === active;
          const label = !compact || on ? escapeHtml(c.name) : "";
          return `<button type="button" class="chip ${on ? "active" : ""}" data-category="${c.id}" style="--mark:${
            markOf(c.id).color
          }" aria-pressed="${on}" aria-label="${escapeHtml(c.name)}" title="${escapeHtml(c.name)}"><span class="chip-glyph">${markOf(c.id).glyph}</span>${label}</button>`;
        })
        .join("") + (withAdd ? `<button type="button" class="chip add" data-add>${t.addCategory}</button>` : "")
    );
  }

  function chipsHtml(l: Listing, withAdd: boolean, compact = false) {
    return `<div class="bookmark-chips ${compact ? "compact" : ""}" data-listing="${l.id}" data-with-add="${withAdd}" data-compact="${compact}">${chipsInner(l, withAdd, compact)}</div>`;
  }

  function bindChips(container: ParentNode) {
    container.querySelectorAll<HTMLElement>(".bookmark-chips").forEach((group) => {
      if (group.dataset.bound === "1") return;
      group.dataset.bound = "1";
      const id = group.dataset.listing!;
      // one delegated listener survives the chips being re-rendered
      group.addEventListener("click", (event) => {
        const target = event.target as HTMLElement;
        const chip = target.closest<HTMLButtonElement>("[data-category]");
        const add = target.closest<HTMLButtonElement>("[data-add]");
        if (!chip && !add) return;
        // stop the click reaching the map, which would treat it as a map click
        event.stopPropagation();
        if (chip) {
          setCategory(id, chip.dataset.category!);
          return;
        }
        const input = document.createElement("input");
        input.className = "chip-input";
        input.placeholder = t.categoryPlaceholder;
        add!.replaceWith(input);
        input.focus();
        let committed = false;
        const commit = () => {
          if (committed) return;
          committed = true;
          const category = addCategory(input.value);
          if (category) setCategory(id, category.id);
          else refreshBookmarkUi();
        };
        input.addEventListener("keydown", (e) => {
          if (e.key === "Enter") commit();
          if (e.key === "Escape") {
            e.stopPropagation();
            refreshBookmarkUi();
          }
        });
        input.addEventListener("blur", commit, { once: true });
      });
    });
  }

  function refreshBookmarkUi() {
    document.querySelectorAll<HTMLElement>(".bookmark-chips").forEach((group) => {
      const l = byId(group.dataset.listing!);
      if (l) group.innerHTML = chipsInner(l, group.dataset.withAdd === "true", group.dataset.compact === "true");
    });
    bindChips(document);
    // a note changed on the other phone; the box being typed in is left alone
    document.querySelectorAll<HTMLTextAreaElement>(".bookmark-note[data-listing]").forEach((note) => {
      const value = bookmarkOf(note.dataset.listing!)?.note ?? "";
      if (note !== document.activeElement && note.value !== value) note.value = value;
    });
    const asideScroll = panel.scrollTop;
    render();
    panel.scrollTop = asideScroll;
  }

  function bindPhotos(container: ParentNode, l: Listing) {
    const urls = l.photos.map(photoSrc);
    container.querySelectorAll<HTMLElement>("[data-photo]").forEach((el) =>
      el.addEventListener("click", (event) => {
        event.stopPropagation();
        openLightbox(urls, Number(el.dataset.photo));
      }),
    );
  }

  function bindNote(container: ParentNode, l: Listing) {
    const note = container.querySelector<HTMLTextAreaElement>(".bookmark-note");
    if (!note) return;
    let noteTimer: number | undefined;
    const status = document.createElement("div");
    status.className = "note-status";
    status.setAttribute("aria-live", "polite");
    note.after(status);
    const grow = () => {
      note.style.height = "auto";
      note.style.height = `${note.scrollHeight + 2}px`;
    };
    requestAnimationFrame(grow);
    note.addEventListener("click", (event) => event.stopPropagation());
    note.addEventListener("input", () => {
      grow();
      status.textContent = t.saving;
      window.clearTimeout(noteTimer);
      noteTimer = window.setTimeout(() => {
        setNote(l.id, note.value);
        status.textContent = t.saved;
        // keep the other copy (card <-> detail) in sync
        document.querySelectorAll<HTMLTextAreaElement>(".bookmark-note").forEach((other) => {
          if (other !== note) other.value = note.value;
        });
      }, 500);
    });
  }

  // --- level 2: overview card (map popup on wide screens, compact card on phones) ---
  const criteriaNames = (names: string[], kind: "fail" | "unknown") => t.join(names.map((n) => criterionLabel(n, kind)));
  function criteriaSummary(l: Listing) {
    const parts = [];
    if (postsDisagree(l)) parts.push(t.postsDisagree(groupOf.get(l.id)!.length));
    if (l.criteria.passes) parts.push(postsDisagree(l) ? t.thisPostPasses : STATUS_LABELS.pass);
    if (l.criteria.failed.length) parts.push(`${t.failedPrefix}${criteriaNames(l.criteria.failed, "fail")}`);
    if (l.criteria.unknown.length) parts.push(`${t.unknownPrefix}${criteriaNames(l.criteria.unknown, "unknown")}`);
    return parts.join("<br>");
  }
  const factsLine = (l: Listing) =>
    `<span>${t.elevator} ${tri(l.hasElevator)}</span><span>${t.balcony} ${tri(l.hasBalcony)}</span><span>${t.kitchen} ${tri(l.hasKitchen)}</span>`;
  const specs = (l: Listing) =>
    [t.ping(orUnknown(l.areaPing)), l.rooms != null ? t.rooms(l.rooms) : "", floorText(l), escapeHtml(l.district)].filter(Boolean).join(" · ");

  function overviewHtml(l: Listing) {
    const status = statusOf(l);
    const photos = l.photos.slice(0, 3);
    return `
      <div class="overview">
        <div class="overview-photos">${photos
          .map((p: any, i: number) => `<img src="${photoSrc(p)}" data-photo="${i}" alt="">`)
          .join("") || `<div class="no-photo">${t.noPhotos}</div>`}</div>
        <div class="overview-title">${escapeHtml(l.title)}</div>
        <div class="overview-price">${money(l.rentTwd)}${t.currencySuffix}<span>${t.perMonth} ${feeText(l)}</span></div>
        <div class="overview-facts">${layoutText(l)} · ${t.ping(orUnknown(l.areaPing))} ${duplexTag(l)}· ${t.floor(orUnknown(l.floor), orUnknown(l.totalFloors))} · ${escapeHtml(l.district)}</div>
        ${
          PEOPLE.length
            ? `<div class="overview-commute">${PEOPLE.map(
                (p) => `<span>${p.name} <b>${commuteOf(l, p.id) ?? "?"}</b> ${t.minutesUnit}</span>`,
              ).join("")}</div>`
            : ""
        }
        <div class="overview-hard-facts">${factsLine(l)}</div>
        <div class="overview-status"><span class="dot" style="background:${STATUS_COLORS[status]}"></span>${criteriaSummary(l)}</div>
        ${chipsHtml(l, false)}
        <textarea class="bookmark-note" data-listing="${escapeHtml(l.id)}" rows="2" placeholder="${t.notePlaceholder}">${escapeHtml(bookmarkOf(l.id)?.note ?? "")}</textarea>
        <div class="overview-actions">
          <button class="share-link" type="button" data-view="overview">${t.share}</button>
          <button class="open-detail" type="button">${t.openDetail}</button>
        </div>
      </div>`;
  }

  // phone: one compact card above the sheet (about a quarter of the screen)
  function phoneCardHtml(l: Listing) {
    const status = statusOf(l);
    const reason = rowReason(l);
    return `
      <div class="sc-main">
        ${l.photos[0] ? `<img class="sc-photo" src="${photoSrc(l.photos[0])}" data-photo="0" alt="${t.photosAlt(l.photos.length)}">` : `<div class="sc-photo none">${t.noPhoto}</div>`}
        <div class="sc-info">
          <div class="sc-title">${isNew(l) ? newTag : ""}${escapeHtml(l.title)}</div>
          <div class="sc-line"><span class="dot" style="background:${STATUS_COLORS[status]}"></span>${priceHtml(l.rentTwd)} <span class="fee">${feeText(l)}</span> · ${specs(l)} ${duplexTag(l)}</div>
          ${withTransit(commuteLine(l, true), l) ? `<div class="sc-line">${withTransit(commuteLine(l, true), l)}</div>` : ""}
          ${reason ? `<div class="sc-line reason ${status}">${reason}</div>` : `<div class="sc-line facts">${factsLine(l)}</div>`}
        </div>
        <button type="button" class="sc-close" aria-label="${t.close}">×</button>
      </div>
      <div class="sc-actions">
        ${chipsHtml(l, false, true)}
        <button type="button" class="share-link" data-view="overview" aria-label="${t.shareLink}">${t.share}</button>
        <button type="button" class="open-detail">${t.openDetailShort}</button>
      </div>`;
  }

  let arrivingTimer: number | undefined;
  // swallow taps while the card slides in (not pointer-events:none, which would let
  // them fall through to the map and close the card)
  card.addEventListener(
    "click",
    (event) => {
      if (!card.classList.contains("arriving")) return;
      event.stopPropagation();
      event.preventDefault();
    },
    true,
  );
  function showPhoneCard(l: Listing) {
    card.innerHTML = phoneCardHtml(l);
    card.hidden = false;
    // slides in; ignores taps meanwhile, so the second tap of a double tap on a row
    // does not land on the bookmark icons that just appeared under the finger
    card.classList.remove("arriving");
    void card.offsetWidth;
    card.classList.add("arriving");
    window.clearTimeout(arrivingTimer);
    arrivingTimer = window.setTimeout(() => card.classList.remove("arriving"), 350);
    document.body.classList.add("card-open");
    card.querySelector(".sc-close")!.addEventListener("click", closeCard);
    card.querySelector(".open-detail")!.addEventListener("click", () => openDetail(l));
    bindShare(card, l);
    card.querySelector(".sc-info")!.addEventListener("click", () => openDetail(l));
    // swipe the card down to close it, up to open the detail (like a map card on iOS)
    let swipeFrom: number | null = null;
    card.ontouchstart = (e) => (swipeFrom = e.touches.length === 1 ? e.touches[0].clientY : null);
    card.ontouchend = (e) => {
      if (swipeFrom == null) return;
      const dy = e.changedTouches[0].clientY - swipeFrom;
      swipeFrom = null;
      if (dy > 50) closeCard();
      else if (dy < -50) openDetail(l);
    };
    bindChips(card);
    bindPhotos(card, l);
  }

  function closeCard() {
    if (PHONE.matches) {
      if (card.hidden && !selectedId) return;
      card.hidden = true;
      document.body.classList.remove("card-open");
      clearSelection();
    } else {
      map.closePopup(overview);
    }
  }

  function clearSelection() {
    if (!selectedId) return;
    styleMarker(selectedId, "plain");
    panel.querySelector("li.selected")?.classList.remove("selected");
    selectedId = null;
    closeDetail();
  }

  // move: true zooms in to FOCUS_ZOOM (from the list); "pan" keeps the zoom (a click on the map)
  function select(id: string, { scrollList, move, focusCard = false }: { scrollList: boolean; move: boolean | "pan"; focusCard?: boolean }) {
    const l = byId(id);
    if (!l) return;
    if (selectedId && selectedId !== id) styleMarker(selectedId, "plain");
    selectedId = id;
    styleMarker(id, "selected");
    panel.querySelectorAll("li.selected").forEach((li) => li.classList.remove("selected"));
    const li = panel.querySelector<HTMLLIElement>(`li[data-id="${id}"]`);
    li?.classList.add("selected");
    if (scrollList && !PHONE.matches) li?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    if (!l.location) {
      openDetail(l);
      return;
    }
    const latlng = L.latLng(l.location.lat, l.location.lng);
    if (PHONE.matches) {
      // the card replaces the list on the screen: the sheet folds to its tab bar
      sheet.set("peek");
      showPhoneCard(l);
      if (!detail.hidden) renderDetail(l);
      if (move) requestAnimationFrame(() => focusOn(latlng, move === "pan" ? map.getZoom() : Math.max(map.getZoom(), FOCUS_ZOOM)));
      return;
    }
    document.body.classList.add("overview-open");
    overview.options.offset = L.point(0, 4 - pinHeight(l)); // the card's tail points at the top of the pin
    overview.setLatLng(latlng).setContent(overviewHtml(l)).openOn(map);
    const popup = overview.getElement();
    if (popup) {
      popup.querySelector(".open-detail")?.addEventListener("click", () => openDetail(l));
      bindShare(popup, l);
      bindChips(popup);
      bindPhotos(popup, l);
      bindNote(popup, l);
      // keyboard users land inside the card (bookmark chips, note, details)
      if (focusCard) popup.querySelector<HTMLElement>(".open-detail")?.focus({ preventScroll: true });
    }
    if (!detail.hidden) renderDetail(l);
    if (move) requestAnimationFrame(() => focusOn(latlng, move === "pan" ? map.getZoom() : Math.max(map.getZoom(), FOCUS_ZOOM)));
    else if (!detail.hidden) focusOn(latlng, map.getZoom());
  }

  map.on("popupclose", (event: L.PopupEvent) => {
    if (event.popup !== overview) return;
    document.body.classList.remove("overview-open");
    if (!selectedId) return;
    // hand keyboard focus back to the list row the card came from
    const cardHadFocus = event.popup.getElement()?.contains(document.activeElement);
    const row = panel.querySelector<HTMLElement>(`li[data-id="${selectedId}"]`);
    if (cardHadFocus || document.activeElement === document.body) row?.focus({ preventScroll: true });
    clearSelection();
  });
  // phones: a tap on the empty map closes the card (the commute lookup is a long press there)
  map.on("click", () => {
    if (PHONE.matches && !card.hidden) closeCard();
  });

  // --- share links: "/?listing=<id>" opens the card, "&view=detail" the detail window ---
  const shareUrl = (l: Listing, view: string) =>
    `${location.origin}/?listing=${encodeURIComponent(l.id)}${view === "detail" ? "&view=detail" : ""}`;
  // the async clipboard can be refused (no focus, older browsers): fall back to a hidden textarea
  async function copyText(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      const area = document.createElement("textarea");
      area.value = text;
      area.style.cssText = "position:fixed;opacity:0";
      document.body.appendChild(area);
      area.select();
      const copied = document.execCommand("copy");
      area.remove();
      return copied;
    }
  }
  function bindShare(root: HTMLElement, l: Listing) {
    root.querySelectorAll<HTMLButtonElement>(".share-link").forEach((button) =>
      button.addEventListener("click", async (event) => {
        event.stopPropagation();
        const url = shareUrl(l, button.dataset.view!);
        // touch screens get the system share sheet (LINE, Messages); elsewhere copy the link
        if (navigator.share && matchMedia("(pointer: coarse)").matches) {
          try {
            await navigator.share({ title: l.title, url });
          } catch {
            /* closed the share sheet */
          }
          return;
        }
        const label = button.textContent;
        button.textContent = (await copyText(url)) ? t.copied : t.copyFailed;
        window.setTimeout(() => (button.textContent = label), 1500);
      }),
    );
  }

  // a shared link: open its listing once the page is up, then clean the address bar
  function openSharedLink() {
    const params = new URLSearchParams(location.search);
    const id = params.get("listing");
    if (!id) return;
    history.replaceState(null, "", location.pathname);
    const l = byId(id);
    if (!l) {
      const note = document.createElement("div");
      note.className = "share-missing";
      note.setAttribute("role", "status");
      note.textContent = t.sharedMissing;
      document.body.appendChild(note);
      window.setTimeout(() => note.remove(), 5000);
      return;
    }
    select(id, { scrollList: true, move: true });
    if (params.get("view") === "detail") openDetail(l);
  }

  // --- level 3: detail window ------------------------------------------------
  function renderDetail(l: Listing) {
    const badge = (names: string[], cls: "fail" | "unknown") =>
      names
        .map((n) => `<span class="badge ${cls}">${cls === "fail" ? t.badgeFail : t.badgeUnknown}${criterionLabel(n, cls)}</span>`)
        .join("");
    const unknownTri = `<span class="tri unknown">${t.triUnknown}</span>`;
    const balconySource = l.hasBalcony == null ? "" : l.balconies != null ? t.balconyFromLayout : t.fromListingText;
    const mapsUrl = l.location
      ? `https://www.google.com/maps/search/?api=1&query=${l.location.lat},${l.location.lng}`
      : `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(l.address ?? "")}`;
    const phone = String(l.contact?.phone ?? "").replace(/[^\d+#]/g, "");
    const commute = withTransit(commuteLine(l, true), l);
    detail.innerHTML = `
      <div class="detail-bar">
        <button class="back" type="button">← ${PHONE.matches ? t.back : t.backToMap}</button>
        <span class="detail-links">
          <button class="share-link" type="button" data-view="detail">${t.share}</button>
          ${l.url ? `<a href="${escapeHtml(l.url)}" target="_blank" rel="noopener">${t.originalListing}</a>` : `<span class="hint">${escapeHtml(sourceName(l.source))}</span>`}
        </span>
      </div>
      ${l.photos.length ? `<div class="gallery">${l.photos
        .map((p: any, i: number) => `<button type="button" data-photo="${i}"><img loading="${i < 3 ? "eager" : "lazy"}" src="${photoSrc(p)}" alt=""></button>`)
        .join("")}</div>` : ""}
      <h2>${isNew(l) ? newTag : ""}${escapeHtml(l.title)}</h2>
      <div class="detail-key">
        <div>${t.rent} ${priceHtml(l.rentTwd)}${t.perMonth} · ${feeText(l)}${
          l.totalMonthlyTwd != null && l.totalMonthlyTwd !== l.rentTwd ? `<span class="hint">${t.totalHint(money(l.totalMonthlyTwd))}</span>` : ""
        }</div>
        ${commute ? `<div>${commute}</div>` : ""}
        <div>${specs(l)} ${duplexTag(l)}</div>
      </div>
      ${hasFloorPlan(l.id) ? '<section class="floor-plan"></section>' : ""}
      <p class="detail-badges">${l.criteria.passes ? `<span class="badge pass">${STATUS_LABELS.pass}</span>` : ""}${badge(l.criteria.failed, "fail")}${badge(l.criteria.unknown, "unknown")}</p>
      <table class="visit">
        <tr><th>${t.address}</th><td>${escapeHtml(l.address)}${t.aside(
          l.locationSource === "nominatim-address" ? t.locationFromAddress : l.locationPrecision === "exact" ? t.locationExact : t.locationApproximate,
        )} <a href="${mapsUrl}" target="_blank" rel="noopener">${t.directions}</a></td></tr>
        <tr><th>${t.contact}</th><td>${escapeHtml(l.contact?.name)} ${
          phone ? `<a href="tel:${escapeHtml(phone)}">${escapeHtml(l.contact?.phone)}</a>` : escapeHtml(l.contact?.phone ?? "")
        } ${l.contact?.line ? `<a href="${escapeHtml(l.contact.line)}" target="_blank" rel="noopener">LINE</a>` : ""}</td></tr>
        ${(l.reviewNotes ?? []).length ? `<tr><th>${t.toAsk}</th><td><ul class="review-notes">${l.reviewNotes.map((n: string) => `<li>${escapeHtml(n)}</li>`).join("")}</ul></td></tr>` : ""}
      </table>
      <div class="detail-bookmark">
        ${chipsHtml(l, true)}
        <textarea class="bookmark-note" data-listing="${escapeHtml(l.id)}" rows="1" placeholder="${t.noteShortPlaceholder}">${escapeHtml(bookmarkOf(l.id)?.note ?? "")}</textarea>
      </div>
      <table>
        <tr><th>${t.conditions}</th><td class="hard-facts">
          <span>${t.unitType} ${l.unitKind ? escapeHtml(unitKindLabel(l.unitKind)) : unknownTri}</span>
          <span>${t.elevator} ${tri(l.hasElevator)}</span>
          <span>${t.balcony} ${tri(l.hasBalcony)}${balconySource ? `<span class="hint">${balconySource}</span>` : ""}</span>
          <span>${t.kitchen} ${tri(l.hasKitchen)}${
            l.hasKitchen == null ? "" : `<span class="hint">${l.cookingAllowed != null ? t.kitchenFromFields : t.fromListingText}</span>`
          }</span>
          ${l.legalUse ? `<span>${t.legalUse} ${escapeHtml(l.legalUse)}${legalUseUnclear(l.legalUse) ? `<span class="hint">${t.legalUseUnclear}</span>` : ""}</span>` : ""}
        </td></tr>
        <tr><th>${t.layoutLabel}</th><td>${layoutText(l, true)} · ${t.ping(orUnknown(l.areaPing))} · ${t.floor(orUnknown(l.floor), orUnknown(l.totalFloors))} · ${t.duplex} ${
          l.isDuplex === true ? t.yes : l.isDuplex === false ? t.no : unknownTri
        } · ${t.bed} ${
          l.bedPlacement ? escapeHtml(t.bedPlacements[l.bedPlacement] ?? l.bedPlacement) : unknownTri
        }<span class="hint">${t.fromPhotos}</span></td></tr>
        <tr><th>${t.building}</th><td>${[
          escapeHtml(t.buildingTypes[l.buildingType] ?? l.buildingType ?? ""),
          l.buildingAgeYears != null ? t.buildingAge(l.buildingAgeYears) : t.buildingAgeUnknown,
          escapeHtml(l.facing ?? ""),
          escapeHtml(l.decoration ?? ""),
        ]
          .filter(Boolean)
          .join(" · ")}</td></tr>
        <tr><th>${t.deposit}</th><td>${l.depositMonths != null ? t.depositMonths(l.depositMonths) : t.notGiven}</td></tr>
        ${PEOPLE.length ? `<tr><th>${t.commute}</th><td><span class="hint">${t.commuteHint}</span></td></tr>` : ""}
        <tr><th>${t.tags}</th><td>${escapeHtml(t.join(l.sourceTags ?? []))}</td></tr>
      </table>
      ${groupOf.get(l.id)!.length > 1 ? `<div class="duplicates"><div class="detail-label">${
        possibleGroups.has(groupOf.get(l.id)!) ? t.possibleDuplicates : t.sameFlatPosts(DUPLICATE_METERS)
      }${postsDisagree(l) ? t.postsDisagreeDetail : ""}</div><table>${groupOf
        .get(l.id)!
        .map(
          (d: Listing) => `<tr${d === l ? ' class="current"' : ""}><td><span class="dot" style="background:${STATUS_COLORS[ownStatus(d)]}"></span></td>
            <td>${d.url ? `<a href="${escapeHtml(d.url)}" target="_blank" rel="noopener">${escapeHtml(d.title)}</a>` : escapeHtml(d.title)}
            <div class="hint">${escapeHtml(sourceName(d.source))} · ${t.priceWithFee(money(d.rentTwd), feeText(d))} · ${t.floor(orUnknown(d.floor), orUnknown(d.totalFloors))} · ${t.ping(orUnknown(d.areaPing))} · ${
              d.criteria.passes ? STATUS_LABELS.pass : [criteriaNames(d.criteria.failed, "fail"), criteriaNames(d.criteria.unknown, "unknown")].filter(Boolean).join(t.criteriaSeparator)
            }${d === l ? t.thisPost : ""}</div></td></tr>`,
        )
        .join("")}</table></div>` : ""}
      <details><summary>${t.description}</summary><p>${escapeHtml(l.description)}</p></details>`;
    detail.querySelector(".back")!.addEventListener("click", closeDetail);
    bindShare(detail, l);
    bindChips(detail);
    bindPhotos(detail, l);
    bindNote(detail, l);
    const planSlot = detail.querySelector<HTMLElement>(".floor-plan");
    if (planSlot) void mountFloorPlan(planSlot, l);
    detail.scrollTop = 0;
  }

  // floor plan with a button into the 3D tour (src/house-tour.ts, loaded when first opened)
  async function mountFloorPlan(slot: HTMLElement, l: Listing) {
    const plan = await loadFloorPlan(l.id);
    if (!slot.isConnected) return;
    const photoIndex = (file: string) => l.photos.findIndex((p: any) => p.localPath?.endsWith(`/${file}`));
    const photoUrl = (file: string) => (photoIndex(file) >= 0 ? photoSrc(l.photos[photoIndex(file)]) : null);
    const area = indoorArea(plan);
    slot.innerHTML = `
      <div class="floor-plan-head">
        <span class="detail-label">${t.floorPlan}</span>
        <button class="open-tour" type="button">${t.openTour}</button>
      </div>
      <div class="floor-plan-figure">${floorPlanSvg(plan)}</div>
      <p class="hint">${t.floorPlanHint(
        escapeHtml(plan.source ?? ""),
        area.toFixed(0),
        (area * PING_PER_SQUARE_METER).toFixed(1),
        matchMedia("(hover: hover) and (pointer: fine)").matches,
      )}</p>`;
    const tourButton = slot.querySelector<HTMLButtonElement>(".open-tour")!;
    const tour = async (start: { startAt?: [number, number] }) => {
      if (tourButton.disabled) return;
      tourButton.disabled = true; // the first time it has three.js to fetch
      tourButton.textContent = t.loading;
      try {
        const { openHouseTour } = await import("./house-tour");
        openHouseTour(plan, { title: l.title, photoUrl, ...start });
      } finally {
        tourButton.disabled = false;
        tourButton.textContent = t.openTour;
      }
    };
    tourButton.addEventListener("click", () => void tour({}));
    // with a finger a tap on a room is too easy to do while scrolling: only the button opens the tour there
    const roomsOpenTour = matchMedia("(hover: hover) and (pointer: fine)").matches;
    slot.classList.toggle("rooms-open-tour", roomsOpenTour);
    const activate = (target: Element) => {
      const photo = target.closest<SVGElement>("[data-photo]");
      if (photo) {
        if (photoIndex(photo.dataset.photo!) >= 0) openLightbox(l.photos.map(photoSrc), photoIndex(photo.dataset.photo!));
        return;
      }
      const space = plan.spaces.find((s) => s.id === target.closest<SVGElement>("[data-space]")?.dataset.space);
      if (roomsOpenTour && space && isWalkable(space)) void tour({ startAt: space.label });
    };
    const svg = slot.querySelector("svg")!;
    svg.addEventListener("click", (event) => activate(event.target as Element));
    svg.addEventListener("keydown", (event) => {
      if (event.key === "Enter") activate(event.target as Element);
    });
  }

  function openDetail(l: Listing) {
    renderDetail(l);
    detail.hidden = false;
    detail.scrollTop = 0; // a hidden element ignores scrollTop, so reset again once shown
    // the card hides behind the detail window: keep keyboard focus somewhere visible
    if (overview.getElement()?.contains(document.activeElement) || card.contains(document.activeElement))
      detail.querySelector<HTMLElement>(".back")?.focus();
    document.body.classList.add("detail-open");
    if (l.location && !PHONE.matches) focusOn(L.latLng(l.location.lat, l.location.lng), map.getZoom());
  }

  function closeDetail() {
    if (detail.hidden) return;
    const hadFocus = detail.contains(document.activeElement);
    detail.hidden = true;
    document.body.classList.remove("detail-open");
    if (hadFocus) (PHONE.matches ? card : overview.getElement())?.querySelector<HTMLElement>(".open-detail")?.focus({ preventScroll: true });
    const l = byId(selectedId);
    if (l?.location) focusOn(L.latLng(l.location.lat, l.location.lng), map.getZoom());
  }

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!detail.hidden) closeDetail();
    else if (!card.hidden) closeCard();
    else map.closePopup(); // the overview card or the "nearby commute" popup
  });

  // --- level 1: list -----------------------------------------------------------
  // one short reason per row, so the list says why a dot is orange or grey
  function rowReason(l: Listing) {
    if (statusOf(l) === "pass") return "";
    if (postsDisagree(l)) return t.rowPostsDisagree;
    if (l.criteria.failed.length) return `${t.failedPrefix}${criteriaNames(l.criteria.failed.slice(0, 2), "fail")}`;
    return `${t.unknownPrefix}${criteriaNames(l.criteria.unknown.slice(0, 2), "unknown")}${l.criteria.unknown.length > 2 ? t.more : ""}`;
  }

  // row end: one tap adds "interested"; a bookmarked row shows its category instead
  function rowBookmark(l: Listing) {
    const categoryId = bookmarkOf(l.id)?.categoryId;
    if (categoryId) {
      const mark = markOf(categoryId);
      return `<span class="row-mark" style="--mark:${mark.color}" title="${escapeHtml(categoryName(categoryId))}">${mark.glyph}<span class="row-mark-name">${escapeHtml(categoryName(categoryId))}</span></span>`;
    }
    return `<button type="button" class="quick-interest" data-quick-interest="${l.id}" aria-label="${escapeHtml(t.quickAdd(categoryName(INTERESTED) ?? ""))}" title="${escapeHtml(t.quickAdd(categoryName(INTERESTED) ?? ""))}">♡</button>`;
  }

  // key: a ListState field, or "minutes:<person id>" for that person's commute limit
  const choiceRow = (label: string, key: string, current: unknown, options: [string | number | null, string][]) =>
    `<div class="choice-row" role="group" aria-label="${label}"><span class="choice-label">${label}</span><div class="choices">${options
      .map(
        ([value, text]) =>
          `<button type="button" class="choice" data-choice="${escapeHtml(key)}" data-value="${escapeHtml(value ?? "")}" aria-pressed="${current === value}">${text}</button>`,
      )
      .join("")}</div></div>`;

  // one watch area is named; several are "watch areas"
  const watchAreaName = WATCH_AREAS.length === 1 ? escapeHtml(WATCH_AREAS[0].name) : null;
  const activeFilterParts = () =>
    [
      state.maxTotal != null ? t.priceLimitShort(state.maxTotal) : "",
      ...PEOPLE.map((p) => (state.maxMinutes[p.id] != null ? t.filterPartPerson(p.name, state.maxMinutes[p.id]!) : "")),
      state.balconyConfirmed ? t.filterPartBalcony : "",
      state.watchAreaOnly && WATCH_AREAS.length ? t.filterPartWatchArea(watchAreaName) : "",
    ].filter(Boolean);
  function controlsHtml(rejectedCount: number) {
    const filterParts = activeFilterParts();
    const minuteChoices: [number | null, string][] = [[null, t.anyValue], ...MINUTE_OPTIONS.map((v): [number, string] => [v, `${v}`])];
    const rejectedName = escapeHtml(categoryName(REJECTED) ?? "");
    const button = (id: ControlPanel, text: string, extra = "") =>
      `<button type="button" class="control ${extra}" data-open="${id}" aria-expanded="${openControl === id}">${text}</button>`;
    const panels: Record<ControlPanel, string> = {
      criteria: choiceRow(t.show, "criteria", state.criteria, (Object.keys(FILTER_LABELS) as CriteriaFilter[]).map((f) => [f, FILTER_LABELS[f]])),
      sort: `${choiceRow(t.sort, "sort", state.sort, SORTS_SHOWN.map((s) => [s.key, s.label]))}<div class="choice-hint">${sortInfo(state.sort).hint}</div>`,
      filters: `${choiceRow(t.totalAtMost, "maxTotal", state.maxTotal, [[null, t.anyValue], ...TOTAL_OPTIONS.map((v): [number, string] => [v, t.priceChoice(v)])])}
        ${PEOPLE.map((p) => choiceRow(t.personAtMost(p.name), `minutes:${p.id}`, state.maxMinutes[p.id] ?? null, minuteChoices)).join("")}
        <div class="listings-controls">
          <label class="check"><input type="checkbox" data-state="balconyConfirmed" ${state.balconyConfirmed ? "checked" : ""}> ${t.balconyConfirmedOnly}</label>
          ${WATCH_AREAS.length ? `<label class="check"><input type="checkbox" data-state="watchAreaOnly" ${state.watchAreaOnly ? "checked" : ""}> ${t.watchAreaOnly(watchAreaName)}</label>` : ""}
          ${rejectedCount ? `<button type="button" class="link-button" data-toggle-rejected>${t.toggleRejected(state.showRejected, rejectedName, rejectedCount)}</button>` : ""}
        </div>`,
      help: `<div class="listings-legend">${(Object.keys(STATUS_LABELS) as Status[])
          .map((s) => `<span><span class="dot" style="background:${STATUS_COLORS[s]}"></span>${STATUS_LABELS[s]}</span>`)
          .join("")}</div>
        <div class="pin-legend" aria-label="${t.pinLegendAria}">${categories()
          .map((c) => `<span><span class="legend-pin" style="--mark:${markOf(c.id).color}">${markOf(c.id).glyph}</span>${escapeHtml(c.name)}</span>`)
          .join("")}</div>
        ${PEOPLE.length ? `<div class="help-text">${t.helpText(t.tapVerb(PHONE.matches))}</div>` : ""}
        <details class="criteria-help"><summary>${t.whatCounts}</summary>${CRITERIA_EXPLANATION}</details>`,
    };
    return `<div class="control-bar">
        ${button("criteria", `${t.filterShort[state.criteria]} ▾`)}
        ${button("sort", t.sortButton(sortInfo(state.sort).short))}
        ${button("filters", t.filterButton(filterParts.length), filterParts.length ? "active" : "")}
        ${button("help", "ⓘ", "icon")}
      </div>
      ${openControl ? `<div class="control-panel">${panels[openControl]}</div>` : ""}
      ${filterParts.length && openControl !== "filters" ? `<div class="filter-summary">${filterParts.join(" · ")}<button type="button" class="link-button" data-clear-filters>${t.clear}</button></div>` : ""}
      ${rejectedCount && state.showRejected ? `<div class="filter-summary">${t.includesRejected(rejectedName, rejectedCount)}<button type="button" class="link-button" data-toggle-rejected>${t.hide}</button></div>` : ""}`;
  }

  function render() {
    const rows = visible();
    // a bookmark change can drop the open listing from the list: keep it open while its detail is up
    if (selectedId && !rows.some((l) => l.id === selectedId) && detail.hidden) closeCard();
    renderMarkers(rows);
    const bookmarked = listings.filter((l) => bookmarkOf(l.id)?.categoryId);
    const bookmarkedCount = bookmarked.filter((l) => bookmarkOf(l.id)!.categoryId !== REJECTED).length;
    // flats marked rejected that the other filters would show
    const rejectedCount = listings.filter((l) => isRepresentative(l) && isRejected(l) && !surelyRejected(l) && matchesListingFilters(l)).length;
    const controls =
      state.view === "listings"
        ? controlsHtml(rejectedCount)
        : `<div class="bookmark-filter">
            <button type="button" class="chip ${state.bookmarkCategory === "" ? "active" : ""}" data-bookmark-category="">${t.bookmarksAll(bookmarkedCount)}</button>
            <button type="button" class="chip ${state.bookmarkCategory === UNBOOKMARKED ? "active" : ""}" data-bookmark-category="${UNBOOKMARKED}">${t.bookmarksNone(listings.filter(isUnbookmarked).length)}</button>
            ${categories()
              .map(
                (c) =>
                  `<button type="button" class="chip ${state.bookmarkCategory === c.id ? "active" : ""}" data-bookmark-category="${c.id}" style="--mark:${
                    markOf(c.id).color
                  }"><span class="chip-glyph">${markOf(c.id).glyph}</span>${escapeHtml(c.name)} ${countIn(c.id)}</button>`,
              )
              .join("")}
          </div>
          ${
            showingUnbookmarked()
              ? `<div class="filter-summary">${t.unbookmarkedSummary([FILTER_LABELS[state.criteria], ...activeFilterParts()].join(" · "))}</div>`
              : ""
          }`;
    const empty =
      state.view === "bookmarks"
        ? showingUnbookmarked()
          ? t.emptyUnbookmarked
          : state.bookmarkCategory
          ? t.emptyCategory
          : t.emptyBookmarks
        : listings.length
          ? t.emptyFiltered
          : t.emptyNoListings;
    panel.innerHTML = `
      <button type="button" class="sheet-handle" aria-label="${sheet.state === "full" ? t.sheetShrink : t.sheetExpand}"><span></span></button>
      <div class="listings-tabs" role="tablist">
        <button type="button" role="tab" data-view="listings" aria-selected="${state.view === "listings"}">${t.tabListings}<span>${
          state.view === "listings" ? rows.length : ""
        }</span></button>
        <button type="button" role="tab" data-view="bookmarks" aria-selected="${state.view === "bookmarks"}">${t.tabBookmarks}<span>${bookmarkedCount}</span></button>
      </div>
      ${controls}
      ${rows.length ? "" : `<p class="listings-empty">${empty}</p>`}
      <ol>${rows
        .map(
          (l, i) => `${
            state.view === "listings" && state.criteria === "all" && statusOf(l) !== (i ? statusOf(rows[i - 1]) : null)
              ? `<li class="section-head" role="presentation">${t.sectionHead(STATUS_LABELS[statusOf(l)], rows.filter((r) => statusOf(r) === statusOf(l)).length)}</li>`
              : ""
          }<li data-id="${l.id}" ${PHONE.matches ? "" : 'tabindex="0"'} class="${l.id === selectedId ? "selected" : ""}">
            <img loading="lazy" src="${l.photos[0] ? photoSrc(l.photos[0]) : ""}" alt="">
            <div>
              <div class="title">${isNew(l) ? newTag : ""}${escapeHtml(l.title)}</div>
              <div class="meta"><span class="dot" style="background:${STATUS_COLORS[statusOf(l)]}"></span><b class="price">${money(l.rentTwd)}</b> <span class="fee">${feeText(l)}</span> · ${specs(l)} ${duplexTag(l)}${watchAreaTag(l)}</div>
              ${withTransit(commuteLine(l, false), l) ? `<div class="meta">${withTransit(commuteLine(l, false), l)}</div>` : ""}
              ${rowReason(l) ? `<div class="meta reason ${statusOf(l)}">${rowReason(l)}</div>` : ""}
              ${othersOf(l).length ? `<div class="meta duplicate-note">${t.duplicateNote(othersOf(l).length, possibleGroups.has(groupOf.get(l.id)!), postsDisagree(l))}</div>` : ""}
              ${bookmarkOf(l.id)?.note ? `<div class="meta note-line">✎ ${escapeHtml(bookmarkOf(l.id)!.note.split("\n")[0])}</div>` : ""}
            </div>
            ${rowBookmark(l)}
          </li>`,
        )
        .join("")}</ol>
      ${state.view === "bookmarks" ? removedNote() : ""}`;
    const update = (patch: Partial<ListState>) => {
      Object.assign(state, patch);
      saveState(state);
      const asideScroll = panel.scrollTop;
      render();
      panel.scrollTop = "view" in patch ? 0 : asideScroll; // a new tab starts at its top
    };
    panel.querySelectorAll<HTMLButtonElement>("[data-view]").forEach((tab) =>
      tab.addEventListener("click", () => {
        // the tab already shown: nothing to do (on a folded sheet this tap is usually a
        // small push on the tab bar, and must not pop the list up or close the card)
        if (tab.dataset.view === state.view) {
          if (PHONE.matches && sheet.state === "peek" && card.hidden) sheet.set("half");
          return;
        }
        closeCard();
        if (PHONE.matches && sheet.state === "peek") sheet.set("half");
        openControl = null;
        update({ view: tab.dataset.view as View });
      }),
    );
    panel.querySelectorAll<HTMLButtonElement>("[data-open]").forEach((button) =>
      button.addEventListener("click", () => {
        const id = button.dataset.open as ControlPanel;
        openControl = openControl === id ? null : id;
        if (PHONE.matches && sheet.state === "peek") sheet.set("half");
        update({});
      }),
    );
    panel.querySelectorAll<HTMLButtonElement>("[data-choice]").forEach((button) =>
      button.addEventListener("click", () => {
        const key = button.dataset.choice!;
        const raw = button.dataset.value!;
        // a single choice (show, sort) closes its panel; filters stay open for the next one
        if (openControl === "criteria" || openControl === "sort") openControl = null;
        if (key.startsWith("minutes:")) {
          const person = key.slice("minutes:".length);
          update({ maxMinutes: { ...state.maxMinutes, [person]: raw === "" ? null : Number(raw) } });
          return;
        }
        const field = key as keyof ListState;
        const value = typeof DEFAULT_STATE[field] === "string" ? raw : raw === "" ? null : Number(raw);
        update({ [field]: value } as Partial<ListState>);
      }),
    );
    panel.querySelectorAll<HTMLButtonElement>("[data-quick-interest]").forEach((button) =>
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        setCategory(button.dataset.quickInterest!, INTERESTED);
      }),
    );
    panel.querySelector<HTMLInputElement>("input[data-state=balconyConfirmed]")?.addEventListener("change", (e) =>
      update({ balconyConfirmed: (e.target as HTMLInputElement).checked }),
    );
    panel.querySelector<HTMLInputElement>("input[data-state=watchAreaOnly]")?.addEventListener("change", (e) =>
      update({ watchAreaOnly: (e.target as HTMLInputElement).checked }),
    );
    panel.querySelectorAll("[data-toggle-rejected]").forEach((b) => b.addEventListener("click", () => update({ showRejected: !state.showRejected })));
    panel.querySelector("[data-clear-filters]")?.addEventListener("click", () =>
      update({ maxTotal: null, maxMinutes: {}, balconyConfirmed: false, watchAreaOnly: false }),
    );
    panel.querySelectorAll<HTMLButtonElement>("[data-bookmark-category]").forEach((chip) =>
      chip.addEventListener("click", () => update({ bookmarkCategory: chip.dataset.bookmarkCategory! })),
    );
    panel.querySelectorAll<HTMLLIElement>("li[data-id]").forEach((li) => {
      const id = li.dataset.id!;
      li.addEventListener("click", () => select(id, { scrollList: false, move: true }));
      li.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" && event.key !== " ") return;
        event.preventDefault();
        // Enter on the open row goes one level deeper: the detail window
        if (selectedId === id && (map.hasLayer(overview) || !card.hidden)) openDetail(byId(id));
        else select(id, { scrollList: false, move: true, focusCard: true });
      });
      li.addEventListener("mouseenter", () => hover(id, true));
      li.addEventListener("mouseleave", () => hover(id, false));
    });
    if (selectedId) styleMarker(selectedId, "selected");
  }

  // bookmarks whose listing is no longer collected (taken down, or out of the search area)
  function removedNote() {
    const gone = categories()
      .map((c) => ({ c, n: bookmarkedIdsIn(c.id).filter((id) => !listingIds.has(id)).length }))
      .filter(({ c, n }) => n && (state.bookmarkCategory === "" ? c.id !== REJECTED : c.id === state.bookmarkCategory));
    if (!gone.length) return "";
    return `<p class="removed-note">${t.removedNote(gone.map(({ c, n }) => ({ category: escapeHtml(c.name), n })))}</p>`;
  }
  const bookmarkedIdsIn = (categoryId: string) => bookmarkIds().filter((id) => bookmarkOf(id)?.categoryId === categoryId);

  render();
  onBookmarksChange(refreshBookmarkUi);
  loadBookmarks();
  requestAnimationFrame(openSharedLink);
}
