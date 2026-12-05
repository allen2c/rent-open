// 3D house tour: walks a floor plan (src/floor-plan.ts) the way a street view moves: drag to
// look around, tap the floor (or anything else) to walk there, tap a camera mark to stand
// where a photo was taken: the view settles into the photo's own viewpoint, then the photo
// covers it (close it to see the model from the same spot). Photos are never mixed into the
// 3D picture. Loaded on demand because it brings in three.js. The model is built in
// src/house-tour-scene.ts; this file is the viewer: movement and controls.
import * as THREE from "three";
import { type FloorPlan, buildWalkGrid, canStandAt, findPath, floorPlanSvg, isWalkable, nearestStandingPoint, passableSpan, planProjection, solidSpans, spaceAt, wallRect } from "./floor-plan";
import { OVERLAY_LAYER, buildTourScene } from "./house-tour-scene";
import { t } from "./i18n";

const EYE_HEIGHT = 1.55;
const WALK_METERS_PER_SECOND = 2.6;
const STICK_METERS_PER_SECOND = 2.2;
const STICK_TURN_RADIANS_PER_SECOND = 1.9;
const TURN_RADIANS_PER_SECOND = 3.2;
const HORIZONTAL_FIELD_OF_VIEW = 78; // degrees, before zoom; the vertical one follows the screen shape
const TAP_PIXELS = 10;
const MARK_TAP_PIXELS = 30; // a camera mark is hit this far from its centre
const MARK_MERGE_PIXELS = 36; // marks closer than this on screen show as one (the nearer)
const EASE_PER_SECOND = 6; // how fast the eye settles into (and out of) a photo's viewpoint
const SLOW_FRAME_MILLISECONDS = 24;
const radians = (degrees: number) => (degrees * Math.PI) / 180;
const degrees = (value: number) => (value * 180) / Math.PI;
const shortestTurn = (from: number, to: number) => Math.atan2(Math.sin(to - from), Math.cos(to - from));

export type TourOptions = {
  title: string; // the flat's name, for screen readers
  photoUrl: (file: string) => string | null;
  startAt?: [number, number]; // plan coordinates; default is the plan's own start
};

type OrientationEvent = DeviceOrientationEvent & { webkitCompassHeading?: number };
type OrientationPermission = { requestPermission?: () => Promise<"granted" | "denied"> };

let closeCurrent: (() => void) | null = null;

export function openHouseTour(plan: FloorPlan, options: TourOptions): () => void {
  closeCurrent?.();
  const root = document.createElement("div");
  root.id = "house-tour";
  root.setAttribute("role", "dialog");
  root.setAttribute("aria-label", t.tourAria(options.title));
  root.innerHTML = `
    <canvas class="tour-canvas"></canvas>
    <div class="tour-top">
      <button class="tour-close" type="button">← ${t.back}</button>
      <span class="tour-room"></span>
      ${plan.photos.length ? `<span class="tour-note">${t.tourModelNote}</span>` : ""}
    </div>
    <div class="tour-map" title="${t.tourMapTitle}">${floorPlanSvg(plan, { labels: false })}<button class="tour-map-close" type="button" aria-label="${t.tourMapShrink}">×</button></div>
    <div class="tour-tools">
      <button class="tour-tool tour-gyro" type="button" aria-pressed="false" title="${t.tourGyroTitle}" hidden>${t.tourGyro}</button>
    </div>
    <div class="tour-hint">${t.tourHint(matchMedia("(pointer: coarse)").matches)}</div>
    <div class="tour-stick" aria-label="${t.tourStickAria}"><div class="tour-stick-knob"></div></div>
    <div class="tour-guide"${plan.photos.length ? "" : ' style="display:none"'}>
      <button class="tour-step" type="button" data-step="-1" aria-label="${t.tourPreviousPhoto}">‹</button>
      <button class="tour-caption" type="button">${t.tourPhotoGuide}</button>
      <button class="tour-step" type="button" data-step="1" aria-label="${t.tourNextPhoto}">›</button>
    </div>
    <div class="tour-photo" hidden>
      <img alt="">
      <div class="tour-photo-bar"><span class="tour-photo-caption"></span><button type="button" class="tour-photo-close">${t.tourBackTo3d}</button></div>
    </div>`;
  document.body.appendChild(root);
  document.body.classList.add("tour-open");
  const find = <T extends Element>(selector: string) => root.querySelector<T>(selector)!;
  const canvas = find<HTMLCanvasElement>(".tour-canvas");
  const roomLabel = find<HTMLElement>(".tour-room");
  const hint = find<HTMLElement>(".tour-hint");
  const photoPanel = find<HTMLElement>(".tour-photo");
  const mapBox = find<HTMLElement>(".tour-map");
  const mapSvg = find<SVGSVGElement>(".tour-map svg");
  const caption = find<HTMLButtonElement>(".tour-caption");
  const stickBox = find<HTMLElement>(".tour-stick");
  const stickKnob = find<HTMLElement>(".tour-stick-knob");
  const gyroButton = find<HTMLButtonElement>(".tour-gyro");
  const projection2d = planProjection(plan);
  const me = document.createElementNS("http://www.w3.org/2000/svg", "g");
  me.setAttribute("class", "fp-me");
  me.innerHTML = `<path d="M0 0L-62 -108A125 125 0 0 1 62 -108Z"/><circle r="26"/>`;
  mapSvg.appendChild(me);

  // the phone's back gesture (or the browser's back button) closes the tour, not the page
  let closedByBack = false;
  history.pushState({ houseTour: true }, "");
  const onPopState = () => {
    closedByBack = true;
    close();
  };
  window.addEventListener("popstate", onPopState);

  let renderer: THREE.WebGLRenderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
  } catch {
    hint.textContent = t.tourNoWebgl;
    const closeEmpty = () => {
      window.removeEventListener("popstate", onPopState);
      if (!closedByBack && history.state?.houseTour) history.back();
      root.remove();
      document.body.classList.remove("tour-open");
      closeCurrent = null;
    };
    find(".tour-close").addEventListener("click", closeEmpty);
    closeCurrent = closeEmpty;
    return closeEmpty;
  }
  let pixelRatio = Math.min(window.devicePixelRatio, 2);
  renderer.setPixelRatio(pixelRatio);
  const tour = buildTourScene(plan);
  const { scene, solids, marks, ring } = tour;
  const grid = buildWalkGrid(plan);
  const camera = new THREE.PerspectiveCamera(70, 1, 0.05, 60);
  camera.rotation.order = "YXZ";
  camera.layers.enable(OVERLAY_LAYER);
  let redraw = true; // something outside the camera's own state changed (the window resized)
  // Where each photo was taken from (scripts/calibrate_floor_plan_photos.py), in three.js
  // axes. Going to a photo puts the eye exactly there, so the model lines up with the photo.
  const poses = plan.photos.map((photo) => {
    if (!photo.camera) return null;
    const { position, yaw, pitch, roll, fov } = photo.camera;
    return {
      position: new THREE.Vector3(position[0], position[2], -position[1]),
      yaw: radians(yaw),
      pitch: radians(pitch),
      roll: radians(roll),
      fov, // vertical, degrees
      aspect: photo.size ? photo.size[0] / photo.size[1] : 0.75,
    };
  });
  const photoOrder = plan.photos.map((_, index) => index).filter((index) => poses[index] || options.photoUrl(plan.photos[index].file));

  // where we stand (plan coordinates) and where we look (yaw clockwise from the plan's up)
  const first = nearestStandingPoint(grid, ...(options.startAt ?? plan.start.at), 3) ?? plan.start.at;
  const here = { x: first[0], y: first[1] };
  let yaw = radians(plan.start.yaw);
  let pitch = 0;
  let roll = 0;
  let zoom = 1;
  let path: [number, number][] = [];
  let turnTo: number | null = null;
  let arriveAtPhoto: number | null = null;
  // standing in a photo's viewpoint: the eye moves off the walking spot to the camera's
  // exact position; `framing` also holds the view on the photo until the user looks away
  let docked: number | null = null;
  let framing = false;
  let photoWhenSettled = false; // show the flat photo once the eye has arrived
  let lastPhoto = -1;
  const eyeOffset = new THREE.Vector3(); // eye minus the standing spot at eye height
  let fieldOfView = 70;
  let baseFieldOfView = 70;
  let shownRoom = "";
  let ringUntil = 0;

  function resize() {
    const { clientWidth: width, clientHeight: heightPx } = root;
    if (!width || !heightPx) return;
    renderer.setSize(width, heightPx, false);
    camera.aspect = width / heightPx;
    const vertical = degrees(2 * Math.atan(Math.tan(radians(HORIZONTAL_FIELD_OF_VIEW) / 2) / camera.aspect));
    baseFieldOfView = Math.min(88, Math.max(48, vertical));
    redraw = true;
  }
  const observer = new ResizeObserver(resize);
  observer.observe(root);
  resize();
  fieldOfView = baseFieldOfView;

  // The vertical field of view that shows all of a photo on this screen.
  function framingFieldOfView(index: number) {
    const pose = poses[index]!;
    const half = Math.tan(radians(pose.fov) / 2);
    return Math.min(118, degrees(2 * Math.atan(Math.max(half, (half * pose.aspect) / camera.aspect))));
  }

  function undock() {
    docked = null;
    framing = false;
    photoWhenSettled = false;
    caption.textContent = t.tourPhotoGuide;
    root.classList.remove("docked");
  }
  function walkTo(target: [number, number], reach = 1.2): boolean {
    const goal = nearestStandingPoint(grid, target[0], target[1], reach);
    const found = goal && findPath(grid, [here.x, here.y], goal);
    if (!found) return false;
    undock();
    path = found.slice(1);
    ring.position.set(goal[0], 0.02, -goal[1]);
    ring.visible = true;
    ringUntil = Infinity;
    hint.classList.add("seen");
    return true;
  }
  function goToPhoto(index: number) {
    const photo = plan.photos[index];
    const spot: [number, number] = photo.camera ? [photo.camera.position[0], photo.camera.position[1]] : photo.at;
    if (!walkTo(spot, 2.5)) path = [];
    arriveAtPhoto = index;
    lastPhoto = index;
    hint.classList.add("seen");
    if (!path.length) arrive();
  }
  function arrive() {
    ringUntil = performance.now() + 250;
    if (arriveAtPhoto == null) return;
    const index = arriveAtPhoto;
    if (poses[index]) {
      // settle into the photo's own viewpoint, then cover the view with the photo
      arriveAtPhoto = null;
      docked = index;
      framing = true;
      photoWhenSettled = true;
      zoom = 1;
      turnTo = null;
      caption.textContent = t.tourPhotoStep(photoOrder.indexOf(index) + 1, photoOrder.length, plan.photos[index].caption);
      root.classList.add("docked");
    } else turnTo = radians(plan.photos[index].yaw); // no camera for it: turn, then show the picture flat
  }
  function showPhoto(index: number) {
    const photo = plan.photos[index];
    const url = options.photoUrl(photo.file);
    if (!url) return;
    photoPanel.querySelector("img")!.src = url;
    find(".tour-photo-caption").textContent = t.tourPhotoCaption(photo.caption);
    photoPanel.hidden = false;
  }
  const hidePhoto = () => (photoPanel.hidden = true);
  photoPanel.addEventListener("click", hidePhoto);
  caption.addEventListener("click", () => {
    if (docked != null) showPhoto(docked);
    else if (photoOrder.length) goToPhoto(photoOrder[Math.max(0, photoOrder.indexOf(lastPhoto))]);
  });
  for (const button of root.querySelectorAll<HTMLButtonElement>(".tour-step"))
    button.addEventListener("click", () => {
      if (!photoOrder.length) return;
      const current = photoOrder.indexOf(lastPhoto);
      const next = current < 0 ? (button.dataset.step === "1" ? 0 : photoOrder.length - 1) : (current + Number(button.dataset.step) + photoOrder.length) % photoOrder.length;
      goToPhoto(photoOrder[next]);
    });

  // --- camera marks: which are in clear view, and which is under a tap ---
  // Seen from above, a mark is hidden by walls (not through doorways) and by tall furniture.
  const sightBlockers: number[][] = [];
  for (const wall of plan.walls) {
    const holes = (wall.openings ?? []).map(passableSpan).filter((s): s is [number, number] => !!s);
    for (const span of solidSpans(wall, holes)) sightBlockers.push(wallRect(wall, span));
  }
  for (const item of plan.furniture) for (const { box, z, glass } of item.boxes) if (!glass && z[0] < 1.0 && z[1] > 1.3) sightBlockers.push(box);
  function inSight(ax: number, ay: number, bx: number, by: number) {
    for (const [x0, y0, x1, y1] of sightBlockers) {
      let [from, to] = [0, 1];
      let misses = false;
      for (const [origin, delta, lo, hi] of [[ax, bx - ax, x0, x1], [ay, by - ay, y0, y1]]) {
        if (Math.abs(delta) < 1e-9) {
          if (origin < lo || origin > hi) misses = true;
          continue;
        }
        const [a, b] = [(lo - origin) / delta, (hi - origin) / delta];
        from = Math.max(from, Math.min(a, b));
        to = Math.min(to, Math.max(a, b));
      }
      if (!misses && from <= to) return false;
    }
    return true;
  }
  const markScreen = marks.map(() => ({ x: 0, y: 0, shown: false }));
  const projected = new THREE.Vector3();
  function placeMarks() {
    const order = marks.map((mark, index) => ({ mark, index, distance: Math.hypot(mark.position.x - camera.position.x, mark.position.z - camera.position.z) })).sort((a, b) => a.distance - b.distance);
    const kept: { x: number; y: number }[] = [];
    for (const { mark, index, distance } of order) {
      const screen = markScreen[index];
      screen.shown = false;
      mark.visible = false;
      if (distance < 0.7 || index === docked) continue;
      projected.copy(mark.position).project(camera);
      if (projected.z > 1 || Math.abs(projected.x) > 1.05 || Math.abs(projected.y) > 1.05) continue;
      if (!inSight(camera.position.x, -camera.position.z, mark.position.x, -mark.position.z)) continue;
      screen.x = ((projected.x + 1) / 2) * canvas.clientWidth;
      screen.y = ((1 - projected.y) / 2) * canvas.clientHeight;
      if (kept.some((k) => Math.hypot(k.x - screen.x, k.y - screen.y) < MARK_MERGE_PIXELS)) continue;
      kept.push(screen);
      screen.shown = true;
      mark.visible = true;
      (mark.material as THREE.SpriteMaterial).opacity = distance > 5 ? 0.62 : 0.96;
    }
  }

  // --- pointer: drag looks around, a tap walks, two fingers zoom ---
  const pointers = new Map<number, { x: number; y: number }>();
  let down: { x: number; y: number; time: number; moved: boolean } | null = null;
  let pinchDistance = 0;
  const raycaster = new THREE.Raycaster();
  function tap(event: PointerEvent) {
    const bounds = canvas.getBoundingClientRect();
    const [x, y] = [event.clientX - bounds.left, event.clientY - bounds.top];
    let nearest = -1;
    let nearestDistance = MARK_TAP_PIXELS;
    markScreen.forEach((screen, index) => {
      const distance = Math.hypot(screen.x - x, screen.y - y);
      if (screen.shown && distance < nearestDistance) [nearest, nearestDistance] = [index, distance];
    });
    if (nearest >= 0) return goToPhoto(nearest);
    raycaster.setFromCamera(new THREE.Vector2((x / bounds.width) * 2 - 1, -(y / bounds.height) * 2 + 1), camera);
    const hit = raycaster.intersectObjects(solids, false)[0];
    if (!hit) return;
    arriveAtPhoto = null;
    turnTo = null;
    walkTo([hit.point.x, -hit.point.z]);
  }
  function lookedAway() {
    framing = false; // the eye stays in the photo's spot; the view is the user's again
    turnTo = null;
    hint.classList.add("seen");
  }
  canvas.addEventListener("pointerdown", (event) => {
    try {
      canvas.setPointerCapture(event.pointerId); // keep the drag when the finger leaves the canvas
    } catch {
      // not an active pointer (a scripted event): the drag still works inside the canvas
    }
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    down = pointers.size === 1 ? { x: event.clientX, y: event.clientY, time: performance.now(), moved: false } : null;
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      pinchDistance = Math.hypot(a.x - b.x, a.y - b.y);
    }
  });
  canvas.addEventListener("pointermove", (event) => {
    const last = pointers.get(event.pointerId);
    if (!last) return;
    const [dx, dy] = [event.clientX - last.x, event.clientY - last.y];
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      const distance = Math.hypot(a.x - b.x, a.y - b.y);
      if (pinchDistance) setZoom(zoom * (distance / pinchDistance));
      pinchDistance = distance;
      return;
    }
    if (down && Math.hypot(event.clientX - down.x, event.clientY - down.y) > TAP_PIXELS) down.moved = true;
    if (!down?.moved) return;
    // the scene follows the finger: what was under it stays under it
    const perPixel = radians(camera.fov) / canvas.clientHeight;
    yaw -= dx * perPixel;
    pitch = Math.max(-1.1, Math.min(1.1, pitch + dy * perPixel));
    gyro.yawOffset -= dx * perPixel;
    gyro.pitchOffset += dy * perPixel;
    lookedAway();
  });
  const release = (event: PointerEvent) => {
    if (!pointers.delete(event.pointerId)) return;
    if (down && !down.moved && event.type === "pointerup" && performance.now() - down.time < 600) tap(event);
    down = null;
    pinchDistance = 0;
  };
  canvas.addEventListener("pointerup", release);
  canvas.addEventListener("pointercancel", release);
  function setZoom(value: number) {
    zoom = Math.max(0.8, Math.min(2.2, value));
    framing = false;
  }
  canvas.addEventListener(
    "wheel",
    (event) => {
      event.preventDefault();
      setZoom(zoom * (event.deltaY < 0 ? 1.08 : 0.93));
    },
    { passive: false },
  );

  // --- thumb stick: push up to walk forward, down to back up, sideways to turn ---
  const stick = { id: -1, x: 0, y: 0 };
  function stickMove(event: PointerEvent) {
    const bounds = stickBox.getBoundingClientRect();
    const radius = bounds.width / 2;
    let [x, y] = [(event.clientX - bounds.left - radius) / radius, (event.clientY - bounds.top - radius) / radius];
    const length = Math.hypot(x, y);
    if (length > 1) [x, y] = [x / length, y / length];
    [stick.x, stick.y] = [x, y];
    stickKnob.style.transform = `translate(${(x * radius * 0.55).toFixed(1)}px, ${(y * radius * 0.55).toFixed(1)}px)`;
  }
  stickBox.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    try {
      stickBox.setPointerCapture(event.pointerId);
    } catch {
      // a scripted event
    }
    stick.id = event.pointerId;
    stickMove(event);
    hint.classList.add("seen");
  });
  stickBox.addEventListener("pointermove", (event) => {
    if (event.pointerId === stick.id) stickMove(event);
  });
  const stickRelease = (event: PointerEvent) => {
    if (event.pointerId !== stick.id) return;
    stick.id = -1;
    stick.x = stick.y = 0;
    stickKnob.style.transform = "";
  };
  stickBox.addEventListener("pointerup", stickRelease);
  stickBox.addEventListener("pointercancel", stickRelease);
  // Walk straight; when something is in the way, slide along it instead of stopping dead.
  function stepBy(dx: number, dy: number) {
    for (const [mx, my] of [[dx, dy], [dx, 0], [0, dy]])
      if ((mx || my) && canStandAt(grid, here.x + mx, here.y + my)) {
        here.x += mx;
        here.y += my;
        return;
      }
  }

  // --- turn the phone to look around (asks for the motion sensor on iOS) ---
  const gyro = { on: false, yawOffset: 0, pitchOffset: 0, fresh: true };
  const deviceView = new THREE.Vector3();
  const deviceEuler = new THREE.Euler();
  const deviceQuaternion = new THREE.Quaternion();
  const screenTurn = new THREE.Quaternion();
  const lookOutOfScreen = new THREE.Quaternion(-Math.sqrt(0.5), 0, 0, Math.sqrt(0.5)); // the camera looks out of the back of the phone
  function onOrientation(event: OrientationEvent) {
    if (event.alpha == null || event.beta == null || event.gamma == null) return;
    // the direction the back of the phone points, as a compass turn and a tilt
    deviceEuler.set(radians(event.beta), radians(event.alpha), -radians(event.gamma), "YXZ");
    screenTurn.setFromAxisAngle(new THREE.Vector3(0, 0, 1), -radians(screen.orientation?.angle ?? 0));
    deviceQuaternion.setFromEuler(deviceEuler).multiply(lookOutOfScreen).multiply(screenTurn);
    deviceView.set(0, 0, -1).applyQuaternion(deviceQuaternion);
    const deviceYaw = Math.atan2(deviceView.x, -deviceView.z);
    const devicePitch = Math.asin(Math.max(-1, Math.min(1, deviceView.y)));
    if (gyro.fresh) {
      // start from where the view already points, so turning it on does not jump
      gyro.yawOffset = yaw - deviceYaw;
      gyro.pitchOffset = 0;
      gyro.fresh = false;
    }
    yaw = deviceYaw + gyro.yawOffset;
    pitch = Math.max(-1.3, Math.min(1.3, devicePitch + gyro.pitchOffset));
    framing = false;
    turnTo = null;
  }
  async function setGyro(on: boolean) {
    if (on) {
      const permission = (window.DeviceOrientationEvent as unknown as OrientationPermission | undefined)?.requestPermission;
      if (permission && (await permission.call(window.DeviceOrientationEvent).catch(() => "denied")) !== "granted") {
        hint.textContent = t.tourNoMotionPermission;
        hint.classList.remove("seen");
        return;
      }
      gyro.fresh = true;
      window.addEventListener("deviceorientation", onOrientation);
    } else window.removeEventListener("deviceorientation", onOrientation);
    gyro.on = on;
    gyroButton.setAttribute("aria-pressed", String(on));
  }
  if ("DeviceOrientationEvent" in window && matchMedia("(pointer: coarse)").matches) gyroButton.hidden = false;
  gyroButton.addEventListener("click", () => void setGyro(!gyro.on));

  // --- the small plan in the corner: on a phone a tap enlarges it first, then a room walks there ---
  const smallScreen = matchMedia("(max-width: 600px), (max-height: 600px)");
  const setMapOpen = (open: boolean) => mapBox.classList.toggle("open", open);
  find(".tour-map-close").addEventListener("click", (event) => {
    event.stopPropagation();
    setMapOpen(false);
  });
  mapBox.addEventListener("click", (event) => {
    if (smallScreen.matches && !mapBox.classList.contains("open")) return setMapOpen(true);
    const target = event.target as Element;
    const photo = target.closest<SVGElement>("[data-photo]");
    const space = plan.spaces.find((s) => s.id === target.closest<SVGElement>("[data-space]")?.dataset.space);
    if (photo) goToPhoto(plan.photos.findIndex((p) => p.file === photo.dataset.photo));
    else if (space && isWalkable(space)) {
      arriveAtPhoto = null;
      walkTo(space.label, 2.5);
    } else return;
    setMapOpen(false);
  });

  // --- keys: arrows turn and step, Esc closes (before the listing windows see it) ---
  function onKey(event: KeyboardEvent) {
    if (event.key === "Escape") {
      event.stopPropagation();
      if (!photoPanel.hidden) hidePhoto();
      else if (mapBox.classList.contains("open")) setMapOpen(false);
      else close();
      return;
    }
    const step = (direction: 1 | -1) => {
      arriveAtPhoto = null;
      walkTo([here.x + Math.sin(yaw) * 0.9 * direction, here.y + Math.cos(yaw) * 0.9 * direction], 0.5);
    };
    if (event.key === "ArrowLeft" || event.key === "a") {
      lookedAway();
      turnTo = (turnTo ?? yaw) - radians(30);
    } else if (event.key === "ArrowRight" || event.key === "d") {
      lookedAway();
      turnTo = (turnTo ?? yaw) + radians(30);
    } else if (event.key === "ArrowUp" || event.key === "w") step(1);
    else if (event.key === "ArrowDown" || event.key === "s") step(-1);
    else return;
    event.preventDefault();
    event.stopPropagation();
  }
  window.addEventListener("keydown", onKey, true);

  // --- every frame: move, settle, and draw only when something changed ---
  let frame = 0;
  let lastTime = performance.now();
  let drawn = "";
  let slowFrames = 0;
  let frameMilliseconds = 16;
  const eye = new THREE.Vector3();
  const offsetTarget = new THREE.Vector3();
  function tick(now: number) {
    frame = requestAnimationFrame(tick);
    const elapsed = now - lastTime;
    const seconds = Math.min(0.05, elapsed / 1000);
    lastTime = now;

    if (stick.id >= 0 && Math.hypot(stick.x, stick.y) > 0.12) {
      if (docked != null) undock();
      path = [];
      arriveAtPhoto = null;
      turnTo = null;
      ring.visible = false;
      yaw += stick.x * Math.abs(stick.x) * STICK_TURN_RADIANS_PER_SECOND * seconds;
      const forward = -stick.y * STICK_METERS_PER_SECOND * seconds;
      stepBy(Math.sin(yaw) * forward, Math.cos(yaw) * forward);
    }
    let budget = WALK_METERS_PER_SECOND * seconds;
    while (path.length && budget > 0) {
      const [tx, ty] = path[0];
      const distance = Math.hypot(tx - here.x, ty - here.y);
      if (distance <= budget) {
        [here.x, here.y] = [tx, ty];
        budget -= distance;
        path.shift();
        if (!path.length) arrive();
      } else {
        here.x += ((tx - here.x) / distance) * budget;
        here.y += ((ty - here.y) / distance) * budget;
        budget = 0;
      }
    }
    if (turnTo != null) {
      const gap = shortestTurn(yaw, turnTo);
      const turn = TURN_RADIANS_PER_SECOND * seconds;
      if (Math.abs(gap) <= turn) {
        yaw = turnTo;
        turnTo = null;
      } else yaw += Math.sign(gap) * turn;
      if (arriveAtPhoto != null) pitch *= 0.85;
      if (turnTo == null && arriveAtPhoto != null && !path.length) {
        showPhoto(arriveAtPhoto);
        arriveAtPhoto = null;
      }
    }

    // ease the eye into the photo's viewpoint while docked, back to the walking spot otherwise
    const ease = 1 - Math.exp(-seconds * EASE_PER_SECOND);
    const pose = docked != null ? poses[docked] : null;
    if (pose) offsetTarget.set(pose.position.x - here.x, pose.position.y - EYE_HEIGHT, pose.position.z + here.y);
    else offsetTarget.set(0, 0, 0);
    eyeOffset.lerp(offsetTarget, ease);
    if (eyeOffset.distanceTo(offsetTarget) < 0.002) eyeOffset.copy(offsetTarget);
    let wantedFieldOfView = baseFieldOfView / zoom;
    if (pose && framing) {
      yaw += shortestTurn(yaw, pose.yaw) * ease;
      pitch += (pose.pitch - pitch) * ease;
      roll += (pose.roll - roll) * ease;
      wantedFieldOfView = framingFieldOfView(docked!);
    } else roll += (0 - roll) * ease;
    if (Math.abs(roll) < 1e-4 && !(pose && framing)) roll = 0;
    fieldOfView += (wantedFieldOfView - fieldOfView) * ease;
    if (Math.abs(wantedFieldOfView - fieldOfView) < 0.02) fieldOfView = wantedFieldOfView;
    if (photoWhenSettled && pose && framing && eyeOffset.distanceTo(offsetTarget) < 0.02 && Math.abs(shortestTurn(yaw, pose.yaw)) < 0.02 && Math.abs(wantedFieldOfView - fieldOfView) < 0.5) {
      photoWhenSettled = false;
      showPhoto(docked!);
    }

    if (ring.visible && now > ringUntil) ring.visible = false;
    eye.set(here.x + eyeOffset.x, EYE_HEIGHT + eyeOffset.y, -here.y + eyeOffset.z);
    const state = `${eye.x.toFixed(3)} ${eye.y.toFixed(3)} ${eye.z.toFixed(3)} ${yaw.toFixed(4)} ${pitch.toFixed(4)} ${roll.toFixed(4)} ${fieldOfView.toFixed(2)} ${ring.visible} ${docked}`;
    if (state === drawn && !redraw) return; // nothing moved: leave the last picture up
    drawn = state;
    redraw = false;
    camera.position.copy(eye);
    camera.rotation.set(pitch, -yaw, roll);
    if (camera.fov !== fieldOfView) {
      camera.fov = fieldOfView;
      camera.updateProjectionMatrix();
    }
    camera.updateMatrixWorld();
    placeMarks();
    const room = spaceAt(plan, here.x, here.y)?.name ?? "";
    if (room !== shownRoom) roomLabel.textContent = shownRoom = room;
    me.setAttribute("transform", `translate(${projection2d.x(here.x).toFixed(1)} ${projection2d.y(here.y).toFixed(1)}) rotate(${degrees(yaw).toFixed(1)})`);
    renderer.render(scene, camera);

    // a phone that cannot keep up gets a coarser picture rather than a slow one
    frameMilliseconds += (elapsed - frameMilliseconds) * 0.1;
    slowFrames = elapsed > SLOW_FRAME_MILLISECONDS && elapsed < 200 ? slowFrames + 1 : Math.max(0, slowFrames - 1);
    if (slowFrames > 45 && pixelRatio > 1) {
      pixelRatio = Math.max(1, pixelRatio - 0.5);
      renderer.setPixelRatio(pixelRatio);
      resize();
      slowFrames = 0;
    }
  }
  frame = requestAnimationFrame(tick);

  function close() {
    cancelAnimationFrame(frame);
    observer.disconnect();
    window.removeEventListener("keydown", onKey, true);
    window.removeEventListener("popstate", onPopState);
    window.removeEventListener("deviceorientation", onOrientation);
    if (!closedByBack && history.state?.houseTour) history.back(); // drop the entry the tour added
    scene.traverse((object) => {
      const mesh = object as THREE.Mesh;
      mesh.geometry?.dispose();
      for (const material of [mesh.material].flat().filter(Boolean) as (THREE.Material & { map?: THREE.Texture | null })[]) {
        material.map?.dispose();
        material.dispose();
      }
    });
    renderer.dispose();
    root.remove();
    document.body.classList.remove("tour-open");
    if (closeCurrent === close) closeCurrent = null;
  }
  find(".tour-close").addEventListener("click", close);
  closeCurrent = close;

  // Handle for automated browser checks and the console: document.querySelector("#house-tour").tour
  (root as HTMLElement & { tour?: unknown }).tour = {
    here,
    canStandAt: (x: number, y: number) => canStandAt(grid, x, y),
    walkTo,
    goToPhoto,
    look: (yawDegrees: number, pitchDegrees = 0) => {
      lookedAway();
      yaw = radians(yawDegrees);
      pitch = radians(pitchDegrees);
    },
    // jump (no walking) to a spot, or straight into a photo's viewpoint
    standAt: (x: number, y: number) => {
      undock();
      path = [];
      [here.x, here.y] = nearestStandingPoint(grid, x, y, 3) ?? [x, y];
      eyeOffset.set(0, 0, 0);
    },
    dock: (index: number) => {
      const pose = poses[index];
      if (!pose) return false;
      path = [];
      [here.x, here.y] = nearestStandingPoint(grid, pose.position.x, -pose.position.z, 3) ?? [pose.position.x, -pose.position.z];
      arriveAtPhoto = index;
      lastPhoto = index;
      hint.classList.add("seen");
      arrive();
      eyeOffset.set(pose.position.x - here.x, pose.position.y - EYE_HEIGHT, pose.position.z + here.y);
      [yaw, pitch, roll, fieldOfView] = [pose.yaw, pose.pitch, pose.roll, framingFieldOfView(index)];
      return true;
    },
    orientation: (event: OrientationEvent) => onOrientation(event),
    state: () => ({
      docked,
      framing,
      yaw: degrees(yaw),
      pitch: degrees(pitch),
      fieldOfView,
      photoShown: !photoPanel.hidden,
      marksShown: markScreen.map((screen, index) => (screen.shown ? index : -1)).filter((index) => index >= 0),
      frameMilliseconds: Number(frameMilliseconds.toFixed(1)),
      pixelRatio,
      drawCalls: renderer.info.render.calls,
      triangles: renderer.info.render.triangles,
      vertices: tour.vertexCount,
      buildMilliseconds: Math.round(tour.bakeMilliseconds),
    }),
  };
  return close;
}
