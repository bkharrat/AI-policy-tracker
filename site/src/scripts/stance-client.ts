// The browser side of the "Who stands where" map (src/components/StanceMap.astro). The server already drew the map
// and every name is a link, so without this script the map still reads and the names still go to their pages.
// This adds: the map laid out again at the width it really gets; the hover card (mouse and keyboard focus); the
// filters, kept in the address; and on phones a bottom sheet that explains a name before going there.
import { buildModel, renderMap, renderLegend, renderColumns, renderWhy, why, filterChoices, esc, NO_FILTER, type Filters, type Model, type Payload } from "../lib/stance-core";

type Names = { states: Record<string, string>; topics: Record<string, string> };
type Key = keyof Filters;
const KEYS: Key[] = ["state", "topic"];

// How the last click started: a tap opens the explanation first; a mouse click or Enter goes straight to the page.
let lastPointer = "mouse";
addEventListener("pointerdown", (e) => { lastPointer = e.pointerType; }, { capture: true, passive: true });

/* ---- The bottom sheet: one dialog for the whole page, made the first time it is needed. ---- */
let sheet: HTMLDialogElement | null = null, opener: HTMLElement | null = null;
// Keep the page still behind the sheet: both the root and the body stop scrolling (iOS Safari scrolls the body).
// Every way out (Close, a tap on the backdrop, Escape, a link, coming back from history) runs unlockPage.
function lockPage() {
  document.documentElement.style.overflow = "hidden";
  document.body.style.overflow = "hidden";
}
function unlockPage() {
  document.documentElement.style.removeProperty("overflow");
  document.body.style.removeProperty("overflow");
}
addEventListener("pagehide", unlockPage);
addEventListener("pageshow", () => { if (!sheet?.open) unlockPage(); });
const canSheet = typeof HTMLDialogElement === "function" && "showModal" in HTMLDialogElement.prototype;
function openSheet(html: string, from: HTMLElement) {
  if (!sheet) {
    const d = document.createElement("dialog");
    d.className = "sm-sheet";
    d.setAttribute("aria-labelledby", "sm-sheet-title");
    d.innerHTML = '<div class="sm-sheet-in"><span class="sm-grip" aria-hidden="true"></span><button type="button" class="sm-close">Close</button><div data-sheet-body></div></div>';
    d.querySelector(".sm-close")!.addEventListener("click", () => d.close());
    // A tap on the dimmed page around the sheet lands on the dialog itself, not on its contents.
    d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
    d.addEventListener("close", () => {
      unlockPage();
      opener?.focus({ preventScroll: true });
      opener = null;
    });
    document.body.append(d);
    sheet = d;
  }
  opener = from;
  const body = sheet.querySelector("[data-sheet-body]")!;
  body.innerHTML = html;
  body.querySelector("[data-sheet-title]")?.setAttribute("id", "sm-sheet-title");
  lockPage();
  sheet.showModal();
  sheet.querySelector<HTMLElement>(".sm-close")!.focus();
}

let uid = 0;
function setup(root: HTMLElement) {
  const payloadEl = root.querySelector("script[data-stance-payload]");
  if (!payloadEl || root.dataset.ready) return;
  root.dataset.ready = "1";
  const p = JSON.parse(payloadEl.textContent || "{}") as Payload;
  const namesEl = root.querySelector("script[data-stance-names]");
  const names: Names = namesEl ? JSON.parse(namesEl.textContent || "{}") : { states: {}, topics: {} };
  const one = <T extends HTMLElement = HTMLElement>(s: string) => root.querySelector<T>(s);
  const mapEl = one("[data-map]"), legendEl = one("[data-legend]"), emptyEl = one("[data-empty]"), shownEl = one("[data-shown]"), mobileEl = one("[data-mobile]"), liveEl = one("[data-live]");
  const selects = [...root.querySelectorAll<HTMLSelectElement>("select[data-filter]")];
  // The filters do nothing without this script, so they stay hidden until it runs.
  root.querySelectorAll<HTMLElement>("[data-needs-js]").forEach((el) => { el.hidden = false; });
  if (!mapEl) return;

  let f: Filters = { ...NO_FILTER };
  let m: Model = buildModel(p, f, mapEl.clientWidth || 1032);
  let drawnW = Number(mapEl.querySelector<HTMLElement>(".sm-canvas")?.dataset.w || 0);
  let stale = false;

  const card = document.createElement("div");
  card.className = "sm-card";
  card.id = `sm-card-${++uid}`;
  card.setAttribute("role", "tooltip");
  card.hidden = true;
  mapEl.append(card);
  let shown = "";

  /** Lay the map out at its real width and put it in the page. A hidden map (phones) is drawn when it shows. */
  function drawMap(force: boolean) {
    const W = mapEl!.clientWidth;
    if (!W) { stale = true; return; }
    if (!force && !stale && Math.abs(W - drawnW) <= 1) return;
    hideCard();
    m = buildModel(p, f, W);
    const html = renderMap(p, m), old = mapEl!.querySelector(".sm-canvas");
    if (old) old.remove();
    mapEl!.insertAdjacentHTML("afterbegin", html);
    drawnW = W; stale = false;
  }

  /** Everything that depends on the filters: map, legend, the "showing" line, the empty message, phone columns, choices. */
  function update(announce: boolean) {
    hideCard();
    m = buildModel(p, f, mapEl!.clientWidth || drawnW || 1032);
    const hasMap = m.nodes.length > 0;
    mapEl!.hidden = !hasMap;
    mapEl!.setAttribute("aria-label", m.label);
    stale = true;
    drawMap(true);
    if (legendEl) { legendEl.innerHTML = renderLegend(m); legendEl.hidden = !hasMap; }
    if (shownEl) shownEl.textContent = m.shown;
    if (emptyEl) { emptyEl.textContent = m.empty; emptyEl.hidden = !m.empty; }
    if (mobileEl) { mobileEl.innerHTML = renderColumns(p, f); mobileEl.hidden = !hasMap; }
    if (selects.length) {
      const ch = filterChoices(p, f, names);
      for (const s of selects) {
        const key = s.dataset.filter as Key;
        s.innerHTML = (key === "state" ? ch.states : ch.topics).map((o) => `<option value="${esc(o.v)}">${esc(`${o.t} (${o.n})`)}</option>`).join("");
        s.value = f[key];
      }
    }
    root.dataset.state = f.state;
    root.dataset.topic = f.topic;
    // Say it again even when the words are the same, so the change is still announced.
    if (announce && liveEl) { liveEl.textContent = ""; setTimeout(() => { liveEl.textContent = m.live; }, 60); }
  }

  const fire = () => document.dispatchEvent(new CustomEvent("stance-filter", { detail: { state: f.state, topic: f.topic } }));

  function writeAddress() {
    const u = new URL(location.href);
    for (const k of KEYS) f[k] === "all" ? u.searchParams.delete(k) : u.searchParams.set(k, f[k]);
    history.replaceState(history.state, "", u);
  }

  for (const s of selects) {
    s.addEventListener("change", () => {
      f = { ...f, [s.dataset.filter as Key]: s.value };
      update(true);
      writeAddress();
      fire();
    });
  }

  /* ---- Hover card ---- */
  function hideCard() {
    if (!shown) return;
    shown = "";
    card.hidden = true;
    mapEl!.classList.remove("has-hover");
    mapEl!.querySelectorAll(".sm-ln.on").forEach((l) => l.classList.remove("on"));
    mapEl!.querySelectorAll(".sm-node.is-hover").forEach((a) => { a.classList.remove("is-hover"); a.removeAttribute("aria-describedby"); });
  }
  function showCard(a: HTMLElement) {
    const k = a.dataset.k || "";
    if (k === shown) return;
    hideCard();
    const n = m.nodes.find((x) => x.key === k), w = why(p, f, k);
    if (!n || !w) return;
    shown = k;
    card.innerHTML = renderWhy(w);
    card.hidden = false;
    a.classList.add("is-hover");
    a.setAttribute("aria-describedby", card.id);
    mapEl!.classList.add("has-hover");
    mapEl!.querySelectorAll<SVGElement>(".sm-ln").forEach((l) => l.classList.toggle("on", l.dataset.k === k));
    // Beside the name on the outer side of the map, clear of the center label; below the name in the upper half,
    // above it in the lower half. It never covers the name, so the name stays clickable.
    const W = mapEl!.clientWidth, half = m.center.w / 2, gap = 12;
    const cw = Math.round(Math.min(340, Math.max(230, W / 2 - half - gap - 4), W - 8));
    card.style.width = `${cw}px`;
    const left = n.x < m.cx
      ? Math.max(4, Math.min(n.x - cw / 2, m.cx - half - gap - cw))
      : Math.min(W - cw - 4, Math.max(n.x - cw / 2, m.cx + half + gap));
    const ch = card.offsetHeight;
    const below = n.y + n.bh / 2 + 6, above = n.y - n.bh / 2 - 6 - ch;
    const hitsCenter = (top: number) => left < m.cx + half && left + cw > m.cx - half && top < m.cy + m.center.h / 2 && top + ch > m.cy - m.center.h / 2;
    let top = n.y < m.Hm / 2 ? below : above;
    if (hitsCenter(top)) top = top === below ? above : below;
    // If that would open the card off the screen, use the other side of the name when it is clear of the center.
    const y0 = mapEl!.getBoundingClientRect().top, offScreen = (t: number) => y0 + t < 0 || y0 + t + ch > innerHeight;
    const other = top === below ? above : below;
    if (offScreen(top) && !offScreen(other) && !hitsCenter(other)) top = other;
    card.style.left = `${Math.round(left)}px`;
    card.style.top = `${Math.round(top)}px`;
  }
  const nodeOf = (t: EventTarget | null) => (t instanceof Element ? t.closest<HTMLElement>(".sm-node") : null);
  mapEl.addEventListener("mouseover", (e) => { const a = nodeOf(e.target); if (a) showCard(a); });
  mapEl.addEventListener("mouseout", (e) => { const a = nodeOf(e.target); if (a && !a.contains(e.relatedTarget as Node | null) && document.activeElement !== a) hideCard(); });
  mapEl.addEventListener("focusin", (e) => { const a = nodeOf(e.target); if (a) showCard(a); });
  mapEl.addEventListener("focusout", (e) => { if (!mapEl.contains(e.relatedTarget as Node | null)) hideCard(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && shown) hideCard(); });

  /* ---- Taps: on phones (the columns) and on touch screens, explain a name before going there ---- */
  root.addEventListener("click", (e) => {
    const a = e.target instanceof Element ? e.target.closest<HTMLAnchorElement>("a[data-k]") : null;
    if (!a || !canSheet || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const inColumns = !!a.closest(".sm-cols");
    if (!inColumns && !(lastPointer === "touch" && e.detail > 0)) return;
    const w = why(p, f, a.dataset.k || "");
    if (!w) return;
    e.preventDefault();
    hideCard();
    openSheet(renderWhy(w, true), a);
  });

  /* ---- Width changes: lay the map out again (also when a hidden map first shows) ---- */
  if ("ResizeObserver" in window) {
    let frame = 0;
    new ResizeObserver(() => { cancelAnimationFrame(frame); frame = requestAnimationFrame(() => drawMap(false)); }).observe(mapEl);
  }

  /* ---- Filters from the address: only values that leave at least one bill ---- */
  if (selects.length) {
    const q = new URLSearchParams(location.search);
    const st = (q.get("state") || "").toUpperCase(), tp = (q.get("topic") || "").toLowerCase();
    if (st && filterChoices(p, f, names).states.some((o) => o.v === st)) f.state = st;
    if (tp && filterChoices(p, f, names).topics.some((o) => o.v === tp)) f.topic = tp;
    if (f.state !== "all" || f.topic !== "all") {
      update(false);
      // Pages may narrow their own lists; their scripts have all run by DOMContentLoaded.
      if (document.readyState === "complete") fire(); else document.addEventListener("DOMContentLoaded", fire, { once: true });
      return;
    }
  }
  drawMap(false);
}

for (const root of document.querySelectorAll<HTMLElement>("[data-stance]")) setup(root);
