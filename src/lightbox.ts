// Full-screen photo viewer: arrows / ←→ to move, Esc or backdrop click to close.
import { t } from "./i18n";

let root: HTMLDivElement | null = null;
let photos: string[] = [];
let index = 0;

function ensureRoot(): HTMLDivElement {
  if (root) return root;
  root = document.createElement("div");
  root.id = "lightbox";
  root.hidden = true;
  root.innerHTML = `
    <div class="lightbox-top"><span class="lightbox-caption"></span><button class="lightbox-close" type="button" aria-label="${t.close}">×</button></div>
    <button class="lightbox-nav prev" type="button" aria-label="${t.previousPhoto}">‹</button>
    <img class="lightbox-image" alt="">
    <button class="lightbox-nav next" type="button" aria-label="${t.nextPhoto}">›</button>
    <div class="lightbox-strip"></div>`;
  document.body.appendChild(root);
  root.querySelector(".prev")!.addEventListener("click", () => show(index - 1));
  root.querySelector(".next")!.addEventListener("click", () => show(index + 1));
  root.querySelector(".lightbox-close")!.addEventListener("click", closeLightbox);
  // Any click on the black backdrop closes: the root, the empty parts of the
  // top bar and thumbnail strip, and the letterbox bands of the photo itself.
  root.addEventListener("click", (event) => {
    const target = event.target as HTMLElement;
    if (
      target === root ||
      target.classList.contains("lightbox-top") ||
      target.classList.contains("lightbox-strip") ||
      (target instanceof HTMLImageElement &&
        target.classList.contains("lightbox-image") &&
        !insideRenderedPhoto(target, event))
    ) {
      closeLightbox();
    }
  });
  // swipe left / right on touch screens
  let touchStartX: number | null = null;
  root.addEventListener("touchstart", (event) => (touchStartX = event.touches[0].clientX), { passive: true });
  root.addEventListener("touchend", (event) => {
    if (touchStartX == null) return;
    const dx = event.changedTouches[0].clientX - touchStartX;
    touchStartX = null;
    if (Math.abs(dx) > 40) show(index + (dx < 0 ? 1 : -1));
  });
  // Capture phase so Escape closes the viewer before other handlers see it.
  document.addEventListener(
    "keydown",
    (event) => {
      if (!root || root.hidden) return;
      if (event.key === "Escape") closeLightbox();
      else if (event.key === "ArrowLeft") show(index - 1);
      else if (event.key === "ArrowRight") show(index + 1);
      else return;
      event.stopImmediatePropagation();
      event.preventDefault();
    },
    true,
  );
  return root;
}

// The <img> fills its grid cell with object-fit: contain, so its box includes
// black bands around the photo; only clicks on the photo itself count.
function insideRenderedPhoto(img: HTMLImageElement, event: MouseEvent): boolean {
  const box = img.getBoundingClientRect();
  if (!img.naturalWidth || !img.naturalHeight) return true;
  const scale = Math.min(box.width / img.naturalWidth, box.height / img.naturalHeight);
  const width = img.naturalWidth * scale;
  const height = img.naturalHeight * scale;
  const left = box.left + (box.width - width) / 2;
  const top = box.top + (box.height - height) / 2;
  return (
    event.clientX >= left && event.clientX <= left + width && event.clientY >= top && event.clientY <= top + height
  );
}

function show(next: number) {
  const el = ensureRoot();
  index = (next + photos.length) % photos.length;
  el.querySelector<HTMLImageElement>(".lightbox-image")!.src = photos[index];
  el.querySelector(".lightbox-caption")!.textContent = `${index + 1} / ${photos.length}`;
  el.querySelectorAll<HTMLImageElement>(".lightbox-strip img").forEach((thumb, i) => {
    thumb.classList.toggle("active", i === index);
    if (i === index) thumb.scrollIntoView({ inline: "center", block: "nearest" });
  });
  // preload neighbours
  [index + 1, index - 1].forEach((i) => {
    new Image().src = photos[(i + photos.length) % photos.length];
  });
}

export function openLightbox(urls: string[], start = 0) {
  if (!urls.length) return;
  const el = ensureRoot();
  photos = urls;
  el.querySelector(".lightbox-strip")!.innerHTML = urls
    .map((url, i) => `<img src="${url}" data-index="${i}" alt="">`)
    .join("");
  el.querySelectorAll<HTMLImageElement>(".lightbox-strip img").forEach((thumb) =>
    thumb.addEventListener("click", () => show(Number(thumb.dataset.index))),
  );
  el.classList.toggle("single", urls.length === 1);
  el.hidden = false;
  show(start);
}

export function closeLightbox() {
  if (root) root.hidden = true;
}
