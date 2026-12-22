// The "Who stands where" map: pure functions shared by the build (Astro) and the browser.
// Nothing here reads files, so the same code draws the map on the server and redraws it
// in the visitor's browser when a filter changes. Data comes in as a Payload built by stance.ts.

export type Pos = "s" | "o";

/** One page's data. Organizations and bills are referred to by their index in these arrays. */
export type Payload = {
  kind: "org" | "firm" | "bill";
  base: string; // site base path, no trailing slash ("" on trackaipolicy.com)
  center: { name: string; href: string; kicker: string; sub: string; self?: number };
  /** Organizations that can appear: [display name, slug, state bills supported, state bills opposed, federal AI spend]. */
  orgs: [string, string, number, number, number][];
  /** Bills that can appear: [id, short reference, plain name, state code ("US" for Congress), stage words, topics]. */
  bills: [string, string, string, string, string, string[]][];
  /** For each bill index: organizations on record for it, then against it (org indices). Empty for federal bills. */
  sides: [number[], number[]][];
  /** org pages: the center's own position on each bill index it took a side on. */
  mine?: Record<number, Pos>;
  /** org pages: lobbying firms it hired: [name, slug, AI clients]. */
  firms?: [string, string, number][];
  /** org pages: organizations whose federal reports named the same AI bills: [org index, federal bill indices]. */
  fed?: [number, number[]][];
  /** firm pages: clients as org indices, with the tier-1 federal bill indices each one's reports named. */
  clients?: [number, number[]][];
  /** bill pages: the date each organization's position was recorded, by org index. */
  dates?: Record<number, string>;
};

export type Filters = { state: string; topic: string };
export const NO_FILTER: Filters = { state: "all", topic: "all" };

export type Tie = { o: number; shared: number; agree: number; bills: number[] };

const escMap: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export const esc = (s: string | number) => String(s).replace(/[&<>"']/g, (c) => escMap[c]);

export const money = (n: number) => {
  if (!n) return "$0";
  if (n >= 1e9) return `$${(n / 1e9).toFixed(1)}B`;
  if (n >= 1e6) return `$${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M`;
  if (n >= 1e3) return `$${Math.round(n / 1e3)}K`;
  return `$${Math.round(n)}`;
};
const plural = (n: number, one: string, many = one + "s") => `${n} ${n === 1 ? one : many}`;

/** Bills the center organization took a side on, narrowed by the filters. */
export function centerBills(p: Payload, f: Filters): number[] {
  const out: number[] = [];
  for (const k of Object.keys(p.mine ?? {})) {
    const b = +k, bill = p.bills[b];
    if ((f.state === "all" || bill[3] === f.state) && (f.topic === "all" || bill[5].includes(f.topic))) out.push(b);
  }
  return out;
}

/** Every organization that took a side on at least one of the same bills as the center, with how often they agreed.
 *  Same side: agreed on more bills than not. Other side: disagreed on more than not. Split: exactly even. */
export function ties(p: Payload, f: Filters) {
  const mine = p.mine ?? {};
  const acc = new Map<number, Tie>();
  for (const b of centerBills(p, f)) {
    const [pro, con] = p.sides[b];
    for (const [list, pos] of [[pro, "s"], [con, "o"]] as [number[], Pos][]) {
      for (const o of list) {
        if (o === p.center.self) continue;
        const t = acc.get(o) ?? { o, shared: 0, agree: 0, bills: [] };
        t.shared++;
        if (mine[b] === pos) t.agree++;
        t.bills.push(b);
        acc.set(o, t);
      }
    }
  }
  const all = [...acc.values()];
  const name = (t: Tie) => p.orgs[t.o][0];
  const same = all.filter((t) => t.agree * 2 > t.shared).sort((a, b) => b.shared - a.shared || b.agree - a.agree || name(a).localeCompare(name(b)));
  const other = all.filter((t) => t.agree * 2 < t.shared).sort((a, b) => b.shared - a.shared || (b.shared - b.agree) - (a.shared - a.agree) || name(a).localeCompare(name(b)));
  const split = all.filter((t) => t.agree * 2 === t.shared).sort((a, b) => b.shared - a.shared || name(a).localeCompare(name(b)));
  return { same, other, split, bills: centerBills(p, f).length };
}

/** Filter choices with how many of the center's bills each would leave. Choices that leave none are dropped. */
export function filterChoices(p: Payload, f: Filters, names: { states: Record<string, string>; topics: Record<string, string> }) {
  const bills = Object.keys(p.mine ?? {}).map(Number);
  const count = (st: string, tp: string) => bills.filter((b) => (st === "all" || p.bills[b][3] === st) && (tp === "all" || p.bills[b][5].includes(tp))).length;
  const sts = [...new Set(bills.map((b) => p.bills[b][3]))].sort((a, b) => count(b, f.topic) - count(a, f.topic) || a.localeCompare(b));
  const tps = [...new Set(bills.flatMap((b) => p.bills[b][5]))].filter((t) => names.topics[t]).sort((a, b) => count(f.state, b) - count(f.state, a) || a.localeCompare(b));
  return {
    states: [{ v: "all", t: "All states", n: count("all", f.topic) }, ...sts.map((s) => ({ v: s, t: names.states[s] ?? s, n: count(s, f.topic) }))].filter((x, i) => i === 0 || x.n > 0),
    topics: [{ v: "all", t: "Any AI bill", n: count(f.state, "all") }, ...tps.map((t) => ({ v: t, t: names.topics[t], n: count(f.state, t) }))].filter((x, i) => i === 0 || x.n > 0),
  };
}

/* ---------------- The map model ---------------- */

export type Node = { key: string; href: string; label: string; note: string; side: "L" | "R" | "B" | "A"; w: number; color: string; dot: string; square: boolean };
/** A node with its place (center x, y in pixels) and its size, worked out from the font's real letter widths. */
export type Placed = Node & { x: number; y: number; bw: number; bh: number; fs: number; lines: string[]; cut: boolean };
export type Model = {
  /** Width and height in CSS pixels; Hm is the height of the part around the center, above any bottom row. */
  W: number; H: number; Hm: number; cx: number; cy: number;
  center: { w: number; h: number; fs: number; lines: string[]; sub: string; kicker?: string };
  /** `hint` describes the hover card, so it shows only once the script runs (see stance.css). */
  legend: { l: string; r: string; m: string; plain: boolean; hint?: string };
  nodes: Placed[];
  rings: { rx: number; ry: number; label: string }[];
  bottomLabel: string; bottomY: number;
  empty: string;
  shown: string;
  /** What a screen reader hears after a filter change, and the map's name for assistive technology. */
  live: string;
  label: string;
};

const BLUE = "#1f4fa3", BRICK = "#9b3324", INK = "#2b2b2b", GRAY = "#6b655c";
const orgHref = (p: Payload, o: number) => `${p.base}/lobbying/${p.orgs[o][1]}/`;
const firmHref = (p: Payload, slug: string) => `${p.base}/lobbying/firms/${slug}/`;
const billHref = (p: Payload, b: number) => `${p.base}/bills/${p.bills[b][0]}/`;
const fmtN = (n: number) => n.toLocaleString("en-US");
/** AP style: a name that ends in s takes only an apostrophe. */
const poss = (s: string) => (/s$/i.test(s) ? `${s}'` : `${s}'s`);

/* Advance widths per 100px of font size for characters 32 to 126, measured in Chrome: IBM Plex Sans semibold
   (the names; a little wider than the regular weight of the notes, so boxes err on the roomy side) and
   Libre Caslon Display (the center name). They let the layout keep names apart before the browser draws them. */
const SANS = [24,31,47,66,60,96,71,26,34,34,56,60,30,40,30,28,60,60,60,60,60,60,60,60,60,60,32,32,60,60,60,49,90,68,66,63,69,60,58,71,72,42,54,68,52,82,72,71,64,71,66,60,60,69,64,95,66,63,60,33,44,33,60,56,60,56,60,51,60,56,35,55,59,28,28,56,29,89,59,56,60,60,39,49,37,59,52,82,54,52,50,36,38,36,60];
const DISP = [24,24,26,60,52,58,83,17,25,25,41,45,23,36,23,30,62,34,51,52,51,50,51,43,52,51,23,25,42,48,42,36,75,66,62,68,70,61,55,70,73,32,33,66,58,87,73,73,57,73,61,55,66,66,66,94,72,61,59,31,32,31,36,40,19,39,47,41,47,42,25,40,45,23,22,46,22,65,46,48,47,47,32,34,27,44,45,62,46,45,39,30,21,30,44];
export function textWidth(s: string, size: number, table = SANS) {
  let t = 0;
  for (let i = 0; i < s.length; i++) { const c = s.charCodeAt(i) - 32; t += c >= 0 && c < 95 ? table[c] : 62; }
  return (t * size) / 100;
}
/** Break text into at most `most` lines no wider than `max`; the last line ends in an ellipsis if text is left over.
 *  `first` is extra room taken on the first line (the dot before a name). */
function wrapText(s: string, size: number, max: number, most: number, table = SANS, first = 0) {
  const out: string[] = [];
  let line = "";
  for (const word of s.split(/\s+/).filter(Boolean)) {
    const next = line ? `${line} ${word}` : word;
    if (line && textWidth(next, size, table) + (out.length ? 0 : first) > max) { out.push(line); line = word; } else line = next;
  }
  if (line) out.push(line);
  if (out.length <= most) return { lines: out, cut: false };
  let last = out.slice(most - 1).join(" ");
  while (last.length > 1 && textWidth(`${last}…`, size, table) > max) last = last.slice(0, -1);
  return { lines: [...out.slice(0, most - 1), `${last.replace(/[\s,;:.&–-]+$/, "")}…`], cut: true };
}

const SIDE_MAX = 9, BILL_SIDE_MAX = 10, FIRM_MAX = 18;

export function buildModel(p: Payload, f: Filters, width = 1032): Model {
  const W = Math.max(480, Math.round(width));
  let L: Node[] = [], R: Node[] = [], B: Node[] = [], A: Node[] = [];
  let legend: Model["legend"] = { l: "", r: "", m: "", plain: false }, bottomLabel = "", empty = "", shown = "", live = "";
  let ringMax = 0, sub = p.center.sub, kicker = p.center.kicker;
  const c = p.center.name;
  const orgNode = (o: number, side: Node["side"], w: number, note: string, color: string): Node =>
    ({ key: `o:${o}`, href: orgHref(p, o), label: p.orgs[o][0], note, side, w, color, dot: color, square: false });
  if (p.kind === "org") {
    const t = ties(p, f);
    const filtered = f.state !== "all" || f.topic !== "all";
    // Under filters the center says how many of its bills are left.
    if (filtered) {
      sub = `${fmtN(t.bills)} of ${plural(Object.keys(p.mine ?? {}).length, "state AI bill")}`;
      const ns = new Set(centerBills(p, f).map((b) => p.bills[b][3])).size;
      kicker = `${["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"][ns] ?? fmtN(ns)} ${ns === 1 ? "state" : "states"}`;
    }
    const mx = Math.max(1, ...t.same.concat(t.other).map((x) => x.shared));
    ringMax = mx;
    L = t.same.slice(0, SIDE_MAX).map((x) => orgNode(x.o, "L", x.shared / mx, `same side on ${x.agree} of ${plural(x.shared, "bill")}`, BLUE));
    R = t.other.slice(0, SIDE_MAX).map((x) => orgNode(x.o, "R", x.shared / mx, `other side on ${x.shared - x.agree} of ${plural(x.shared, "bill")}`, BRICK));
    let hasFirms = false, hasCo = false;
    if (!filtered) {
      // Ties in Congress: firms it hired, then organizations whose federal reports named the same AI bills.
      // An organization tied to it through state bills (same side, other side or split, drawn or not) is left out, so
      // every name in this row is explained by the federal reports alone.
      const onMap = new Set([...t.same, ...t.other, ...t.split].map((x) => `o:${x.o}`));
      const room = L.length + R.length ? 6 : 12;
      const firms = (p.firms ?? []).slice(0, Math.min(4, room)).map(([n, slug]): Node => ({ key: `f:${slug}`, href: firmHref(p, slug), label: n, note: "its lobbying firm", side: "B", w: 0.5, color: INK, dot: "#121212", square: true }));
      const co = (p.fed ?? []).filter(([o]) => !onMap.has(`o:${o}`)).slice(0, room - firms.length)
        .map(([o, bs]) => orgNode(o, "B", 0.5, `named ${bs.length} of the same bills`, INK));
      B = [...firms, ...co];
      if (!L.length && !R.length) { A = B.map((n, i) => ({ ...n, side: "A" as const, w: 1 - i / Math.max(1, B.length) })); B = []; }
    }
    const hasSides = Object.keys(p.mine ?? {}).length > 0;
    if (L.length || R.length) {
      legend = { l: `${c.length <= 28 ? `On ${poss(c)} side` : "On the same side"} · ${fmtN(t.same.length)}`, r: `${fmtN(t.other.length)} · On the other side`, m: "Closer names shared more bills. Click a name to go there.", hint: "Hover over or tab to a name to see the bills.", plain: false };
      const cut = L.length < t.same.length || R.length < t.other.length;
      shown = [cut ? `Showing up to ${SIDE_MAX} on each side, those that shared the most bills` : "", t.split.length ? `${fmtN(t.split.length)} split evenly and left off the map` : ""].filter(Boolean).join(" · ");
      live = `${plural(t.bills, "bill")}: ${fmtN(t.same.length)} ${t.same.length === 1 ? "organization" : "organizations"} on ${poss(c)} side, ${fmtN(t.other.length)} on the other side.`;
    } else {
      const ev = t.split.length ? `the ${plural(t.split.length, "organization")} that took sides on the same bills agreed with ${c} as often as not, so none is on either side.` : "";
      if (filtered) empty = ev ? `Under these filters, ${ev}` : "No other organization took a side on the same bills under these filters.";
      else {
        empty = ev ? ev[0].toUpperCase() + ev.slice(1) : hasSides ? `No other organization took a side on the same state AI bills as ${c}.` : `We have no record of ${c} taking a side on a state AI bill.`;
        hasFirms = A.some((n) => n.square); hasCo = A.some((n) => !n.square);
        empty += A.length
          ? ` The map shows its ties in Congress instead: ${[hasFirms ? "the lobbying firms it hired" : "", hasCo ? "organizations whose federal reports named the same AI bills" : ""].filter(Boolean).join(" and ")}.`
          : " It has no ties in Congress on our records either, so there is no map to draw.";
      }
      live = empty;
      if (A.length) legend = { l: "Ties in Congress", r: "", m: "Its lobbying firms and the organizations whose federal reports named the same AI bills. Click a name to go there.", plain: true };
    }
  } else if (p.kind === "firm") {
    const cl = p.clients ?? [];
    const fedOf = (o: number) => p.orgs[o][4];
    const mx = Math.max(1, ...cl.map(([o]) => fedOf(o)));
    A = cl.slice().sort((a, b) => fedOf(b[0]) - fedOf(a[0]) || p.orgs[a[0]][0].localeCompare(p.orgs[b[0]][0])).slice(0, FIRM_MAX)
      .map(([o]) => orgNode(o, "A", Math.sqrt(fedOf(o) / mx), fedOf(o) ? `${money(fedOf(o))} on its AI reports` : "no federal amount", INK));
    legend = { l: "Its clients on AI", r: "", m: "Closer names have bigger totals on their federal reports that mention AI, for every issue on those reports. Click a name to go there.", plain: true };
    shown = cl.length > FIRM_MAX ? `Showing the ${FIRM_MAX} clients that reported the most, of ${fmtN(cl.length)}` : "";
    if (!A.length) empty = `No client of ${c} is on our records.`;
  } else {
    const [pro, con] = p.sides[0] ?? [[], []];
    const act = (o: number) => p.orgs[o][2] + p.orgs[o][3];
    const mx = Math.max(1, ...pro.concat(con).map(act));
    const sortBy = (list: number[]) => list.slice().sort((a, b) => act(b) - act(a) || p.orgs[a][0].localeCompare(p.orgs[b][0]));
    const note = (o: number) => (act(o) ? `took sides on ${plural(act(o), "state AI bill")}` : "no side on a state AI bill");
    L = sortBy(pro).slice(0, BILL_SIDE_MAX).map((o) => orgNode(o, "L", act(o) / mx, note(o), BLUE));
    R = sortBy(con).slice(0, BILL_SIDE_MAX).map((o) => orgNode(o, "R", act(o) / mx, note(o), BRICK));
    legend = { l: `For it · ${fmtN(pro.length)}`, r: `${fmtN(con.length)} · Against it`, m: "Closer names took sides on more state AI bills overall. Click a name to go there.", plain: false };
    shown = pro.length > BILL_SIDE_MAX || con.length > BILL_SIDE_MAX ? `Showing up to ${BILL_SIDE_MAX} on each side, those that took sides on the most state AI bills` : "";
    if (!L.length && !R.length) empty = "No organization is on record for or against this bill.";
  }
  const label = p.kind === "firm" ? `Map of ${poss(c)} clients on AI` : A.length ? `Map of ${poss(c)} ties in Congress`
    : p.kind === "bill" ? `Map of organizations on record for ${c}, on the left, and against it, on the right`
    : `Map of organizations on ${poss(c)} side of state AI bills, on the left, and on the other side, on the right`;
  const placed = layout(p, W, L, R, A, B, ringMax, p.kind === "org", sub);
  if (p.kind === "org") {
    // Say how many of its firms are drawn when not all fit (at most four, fewer if the bottom row runs out of room).
    const firmsAll = (p.firms ?? []).length, firmsShown = placed.nodes.filter((n) => n.square).length;
    const firmWords = firmsShown < firmsAll ? `${firmsShown} of its ${firmsAll} lobbying firms` : "its lobbying firms";
    const row = placed.nodes.filter((n) => n.side === "B");
    if (row.length) bottomLabel = `Below: ${[row.some((n) => n.square) ? firmWords : "", row.some((n) => !n.square) ? "organizations that named the same AI bills in Congress" : ""].filter(Boolean).join(" and ")}`;
    if (A.length && firmsShown < firmsAll) shown = `Showing ${firmWords}`;
  }
  return { ...placed, center: { ...placed.center, kicker }, legend, bottomLabel, empty, shown, live, label };
}

/* ---------------- Layout ----------------
   Names sit on an ellipse around the center: the same side on the left arc, the other side on the right arc (or all
   the way around when there are no sides), nearer the middle for higher weights. Overlapping boxes are pushed apart;
   if they cannot all fit, the map grows taller and tries again, so no name ever covers another. */

type Box = { x: number; y: number; bw: number; bh: number };
const overlap = (a: Box, b: Box, gx: number, gy: number) => [(a.bw + b.bw) / 2 + gx - Math.abs(a.x - b.x), (a.bh + b.bh) / 2 + gy - Math.abs(a.y - b.y)];
const GX = 10, GY = 4;

function sizeNode(n: Node, W: number): Placed {
  const fs = Math.round((13 + 3 * n.w) * 2) / 2;
  const max = Math.min(215, Math.max(150, W * 0.2));
  const { lines, cut } = wrapText(n.label, fs, max, 3, SANS, 13);
  const nameW = Math.max(...lines.map((l, i) => textWidth(l, fs) + (i ? 0 : 13)));
  return { ...n, fs, lines, cut, x: 0, y: 0, bw: Math.ceil(Math.max(nameW, textWidth(n.note, 11.5)) + 16), bh: Math.ceil(lines.length * fs * 1.2 + 23) };
}

function centerBox(p: Payload, W: number, sub: string) {
  const w = Math.min(310, Math.round(W * 0.3)), inner = w - 18, name = p.center.name;
  let fs = 21, lines: string[] = [];
  for (const s of [33, 28, 24, 21]) if (textWidth(name, s, DISP) <= inner) { fs = s; lines = [name]; break; }
  if (!lines.length) for (const s of [28, 24, 21]) { const r = wrapText(name, s, inner, s === 21 ? 3 : 2, DISP); fs = s; lines = r.lines; if (!r.cut) break; }
  const k = p.center.kicker.toUpperCase();
  const kLines = Math.ceil((textWidth(k, 11) + k.length * 1.1) / inner);
  const sLines = sub ? wrapText(sub, 13, inner, 4).lines.length : 0;
  return { w, h: Math.ceil(20 + kLines * 14 + 6 + lines.length * fs * 1.05 + (sLines ? 8 + sLines * 18 : 0) + 4), fs, lines, sub };
}

function relax(ns: Placed[], fixed: Box[], W: number, Hm: number, cx: number) {
  const clampNode = (n: Placed) => {
    n.x = Math.min(Math.max(n.x, n.bw / 2 + 2, n.side === "R" ? cx + 6 : -Infinity), W - n.bw / 2 - 2, n.side === "L" ? cx - 6 : Infinity);
    n.y = Math.min(Math.max(n.y, n.bh / 2 + 2), Hm - n.bh / 2 - 2);
  };
  for (let it = 0; it < 300; it++) {
    let moved = false;
    for (let i = 0; i < ns.length; i++) {
      const a = ns[i];
      for (let j = i + 1; j < ns.length; j++) {
        const b = ns[j], [ox, oy] = overlap(a, b, GX, GY);
        if (ox <= 0 || oy <= 0) continue;
        moved = true;
        if (oy < ox * 1.6) { const d = ((a.y < b.y || (a.y === b.y && i < j)) ? -1 : 1) * (oy / 2 + 0.5); a.y += d; b.y -= d; }
        else { const d = (a.x < b.x ? -1 : 1) * (ox / 2 + 0.5); a.x += d; b.x -= d; }
      }
      for (const o of fixed) {
        const [ox, oy] = overlap(a, o, GX, GY);
        if (ox <= 0 || oy <= 0) continue;
        moved = true;
        if (oy < ox * 1.6) a.y += (a.y < o.y ? -1 : 1) * (oy + 0.5); else a.x += (a.x < o.x ? -1 : 1) * (ox + 0.5);
      }
    }
    ns.forEach(clampNode);
    if (!moved) break;
  }
}
const clear = (ns: Box[], fixed: Box[]) => {
  for (let i = 0; i < ns.length; i++) {
    for (let j = i + 1; j < ns.length; j++) { const [ox, oy] = overlap(ns[i], ns[j], 2, 0); if (ox > 0 && oy > 0) return false; }
    for (const o of fixed) { const [ox, oy] = overlap(ns[i], o, 2, 0); if (ox > 0 && oy > 0) return false; }
  }
  return true;
};

function layout(p: Payload, W: number, L: Node[], R: Node[], A: Node[], B: Node[], ringMax: number, withRings: boolean, sub: string) {
  const center = centerBox(p, W, sub), cx = W / 2;
  const sz = (list: Node[]) => list.map((n) => sizeNode(n, W));
  const sL = sz(L), sR = sz(R), sA = sz(A);
  // The bottom row keeps only the names that fit side by side.
  let row = sz(B);
  while (row.length && row.reduce((s, n) => s + n.bw + 14, -14) > W - 16) row = row.slice(0, -1);
  const stack = (list: Placed[]) => list.reduce((s, n) => s + n.bh + GY, 0);
  let Hm = Math.round(Math.max(center.h + 140, 360, sA.length ? stack(sA) * 0.55 + 40 : Math.max(stack(sL), stack(sR)) * 0.82 + 40));
  const main = [...sL, ...sR, ...sA];
  let cy = 0, YK = 0, R0 = 0, R1 = 0, labels: Box[] = [], ringVals: number[] = [];
  for (let attempt = 0; attempt < 16; attempt++) {
    cy = Hm / 2;
    if (sA.length) {
      R0 = center.w / 2 + 90; R1 = Math.max(R0 + 60, W / 2 - 95); YK = (Hm / 2 - 26) / R1;
      sA.forEach((n, i) => {
        const ang = ((-90 + (360 * i) / sA.length) * Math.PI) / 180, r = R0 + (1 - n.w) * (R1 - R0);
        n.x = cx + Math.cos(ang) * r; n.y = cy + Math.sin(ang) * r * YK;
      });
    } else {
      R0 = center.w / 2 + 112; R1 = Math.max(R0 + 60, W / 2 - 100); YK = (Hm / 2 - 24) / R1;
      const arc = (list: Placed[], a0: number, a1: number) => {
        const m = list.length, mid = (m - 1) / 2;
        const order = list.map((_, i) => i).sort((x, y) => Math.abs(x - mid) - Math.abs(y - mid) || x - y);
        list.forEach((n, i) => {
          const slot = order[i], ang = m === 1 ? (a0 + a1) / 2 : a0 + (a1 - a0) * (slot / (m - 1));
          const r = R0 + (1 - n.w) * (R1 - R0), rad = (ang * Math.PI) / 180;
          n.x = cx + Math.cos(rad) * r; n.y = cy + Math.sin(rad) * r * YK;
        });
      };
      arc(sL, 122, 238); arc(sR, -58, 58);
    }
    ringVals = withRings && ringMax > 2 && sL.length + sR.length > 0 ? [ringMax, Math.max(2, Math.round(ringMax / 2)), 1] : [];
    labels = ringVals.map((v) => { const ry = (R0 + (1 - v / ringMax) * (R1 - R0)) * YK; return { x: cx, y: cy - ry, bw: textWidth(plural(v, "shared bill"), 11) + 14, bh: 16 }; });
    const fixed = [{ x: cx, y: cy, bw: center.w + 4, bh: center.h + 4 }, ...labels];
    relax(main, fixed, W, Hm, cx);
    if (clear(main, fixed)) break;
    Hm += 40;
  }
  // Bottom row, centered under the map.
  let H = Hm, bottomY = 0;
  if (row.length) {
    const rh = Math.max(...row.map((n) => n.bh));
    let x = cx - row.reduce((s, n) => s + n.bw + 14, -14) / 2;
    for (const n of row) { n.x = x + n.bw / 2; n.y = Hm + 6 + rh / 2; x += n.bw + 14; }
    bottomY = Hm + 6 + rh + 6;
    H = bottomY + 30;
  }
  const rings = ringVals.map((v) => { const r = R0 + (1 - v / ringMax) * (R1 - R0); return { rx: r, ry: r * YK, label: plural(v, "shared bill") }; });
  return { W, H: Math.ceil(H), Hm, cx, cy, center, nodes: [...main, ...row], rings, bottomY };
}

/* ---------------- HTML ---------------- */

/** The map as HTML: an SVG layer for lines and rings, the center, then the names as links in a sensible reading order
 *  (each side from the closest out, then the bottom row). The browser lays it out again at the width it really gets;
 *  without a script, a narrower map scales down evenly. */
export function renderMap(p: Payload, m: Model): string {
  if (!m.nodes.length) return "";
  const pct = (v: number) => `${((v / m.W) * 100).toFixed(3)}%`;
  // Sizes in "map pixels": --u is one pixel when the map gets the width it was laid out for, and shrinks evenly when
  // it gets less (no script on a narrower screen), so nothing ever overlaps (see stance.css).
  const u = (v: number) => `calc(var(--u) * ${Math.round(v * 10) / 10})`;
  const lines = m.nodes.map((n) => `<line class="sm-ln" data-k="${esc(n.key)}" x1="${m.cx}" y1="${Math.round(m.cy)}" x2="${Math.round(n.x)}" y2="${Math.round(n.y)}" stroke="${n.color === INK ? "#8f8a80" : n.color}"/>`).join("");
  const rings = m.rings.map((r) => `<ellipse cx="${m.cx}" cy="${Math.round(m.cy)}" rx="${Math.round(r.rx)}" ry="${Math.round(r.ry)}"/>`).join("");
  const ringLabels = m.rings.map((r) => `<span class="sm-ring" style="top:${u(m.cy - r.ry)}">${esc(r.label)}</span>`).join("");
  const nodes = m.nodes.map((n) => `<a class="sm-node" data-k="${esc(n.key)}" href="${esc(n.href)}"${n.cut ? ` aria-label="${esc(`${n.label}, ${n.note}`)}" title="${esc(n.label)}"` : ""} style="left:${pct(n.x)};top:${u(n.y)}">`
    + `<span class="sm-name" style="font-size:${u(n.fs)};color:${n.color};font-weight:${n.w > 0.6 ? 600 : 500}"><i class="sm-dot${n.square ? " sq" : ""}" style="background:${n.dot}"></i>${n.lines.map(esc).join("<br>")}</span>`
    + `<span class="sm-note">${esc(n.note)}</span></a>`).join("");
  const c = p.center;
  return `<div class="sm-canvas" data-w="${m.W}" style="--w:${m.W};height:${u(m.H)}">`
    + `<svg class="sm-svg" viewBox="0 0 ${m.W} ${m.H}" preserveAspectRatio="none" aria-hidden="true"><line class="sm-axis" x1="${m.cx}" y1="8" x2="${m.cx}" y2="${Math.round(m.Hm - 8)}"/><g class="sm-rings">${rings}</g>${lines}</svg>`
    + `<div aria-hidden="true">${ringLabels}</div>`
    + `<div class="sm-center" style="top:${u(m.cy)};width:${u(m.center.w)}"><span class="sm-kicker">${esc(m.center.kicker ?? c.kicker)}</span><span class="sm-cname" style="font-size:${u(m.center.fs)}">${m.center.lines.map(esc).join("<br>")}</span>${m.center.sub ? `<span class="sm-sub">${esc(m.center.sub)}</span>` : ""}</div>`
    + nodes
    + (m.bottomLabel ? `<span class="sm-bottom" style="top:${u(m.bottomY)}">${esc(m.bottomLabel)}</span>` : "")
    + `</div>`;
}

/** The line above the map: who is on each side, and how to read it. Empty when there is no map. */
export function renderLegend(m: Model): string {
  if (!m.nodes.length) return "";
  const { l, r, mid, plain } = { ...m.legend, mid: m.legend.m };
  return `<span class="l${plain ? " plain" : ""}">${plain ? "" : '<span aria-hidden="true">← </span>'}${esc(l)}</span><span class="m">${esc(mid)}${m.legend.hint ? `<span class="sm-hint"> ${esc(m.legend.hint)}</span>` : ""}</span><span class="r">${esc(r)}${r ? '<span aria-hidden="true"> →</span>' : ""}</span>`;
}

/** The two columns shown instead of the map on narrow screens: same side and other side, every name a link.
 *  They list as many names as the map does, so the "Showing ..." line above them holds for both. */
export function renderColumns(p: Payload, f: Filters): string {
  const item = (href: string, key: string, name: string, note: string, w: number, color: string, right: boolean) =>
    `<li><a data-k="${esc(key)}" href="${esc(href)}"${right ? ' class="r"' : ""}><b>${esc(name)}</b><i style="width:${Math.max(6, Math.round(w * 100))}%;background:${color}"></i><span>${esc(note)}</span></a></li>`;
  let lh = "", rh = "", left = "", right = "", one = false;
  if (p.kind === "org") {
    const t = ties(p, f), mx = Math.max(1, ...t.same.concat(t.other).map((x) => x.shared));
    if (t.same.length || t.other.length) {
      lh = `← Same side · ${fmtN(t.same.length)}`; rh = `${fmtN(t.other.length)} · Other side →`;
      left = t.same.slice(0, SIDE_MAX).map((x) => item(orgHref(p, x.o), `o:${x.o}`, p.orgs[x.o][0], `${x.agree} of ${plural(x.shared, "bill")}`, x.shared / mx, BLUE, false)).join("");
      right = t.other.slice(0, SIDE_MAX).map((x) => item(orgHref(p, x.o), `o:${x.o}`, p.orgs[x.o][0], `${x.shared - x.agree} of ${plural(x.shared, "bill")}`, x.shared / mx, BRICK, true)).join("");
    } else if (f.state === "all" && f.topic === "all" && ((p.firms ?? []).length || (p.fed ?? []).length)) {
      // No state sides in common: the same ties in Congress the map shows, leaving out anyone tied through state bills.
      one = true; lh = "Ties in Congress";
      const tied = new Set([...t.same, ...t.other, ...t.split].map((x) => x.o));
      left = [...(p.firms ?? []).slice(0, 4).map(([n, slug]) => item(firmHref(p, slug), `f:${slug}`, n, "its lobbying firm", 0.5, "#2b2b2b", false)),
        ...(p.fed ?? []).filter(([o]) => !tied.has(o)).slice(0, 12 - Math.min(4, (p.firms ?? []).length)).map(([o, bs]) => item(orgHref(p, o), `o:${o}`, p.orgs[o][0], `named ${bs.length} of the same bills in Congress`, 0.5, "#2b2b2b", false))].join("");
    } else return "";
  } else if (p.kind === "bill") {
    const [pro, con] = p.sides[0] ?? [[], []];
    if (!pro.length && !con.length) return "";
    const act = (o: number) => p.orgs[o][2] + p.orgs[o][3], mx = Math.max(1, ...pro.concat(con).map(act));
    const sortBy = (list: number[]) => list.slice().sort((a, b) => act(b) - act(a) || p.orgs[a][0].localeCompare(p.orgs[b][0]));
    lh = `← For · ${fmtN(pro.length)}`; rh = `${fmtN(con.length)} · Against →`;
    left = sortBy(pro).slice(0, BILL_SIDE_MAX).map((o) => item(orgHref(p, o), `o:${o}`, p.orgs[o][0], plural(act(o), "state AI bill"), act(o) / mx, BLUE, false)).join("");
    right = sortBy(con).slice(0, BILL_SIDE_MAX).map((o) => item(orgHref(p, o), `o:${o}`, p.orgs[o][0], plural(act(o), "state AI bill"), act(o) / mx, BRICK, true)).join("");
  } else {
    const cl = (p.clients ?? []).slice().sort((a, b) => p.orgs[b[0]][4] - p.orgs[a[0]][4] || p.orgs[a[0]][0].localeCompare(p.orgs[b[0]][0]));
    if (!cl.length) return "";
    const mx = Math.max(1, ...cl.map(([o]) => p.orgs[o][4]));
    one = true; lh = `Clients · ${fmtN(cl.length)}`;
    left = cl.slice(0, FIRM_MAX).map(([o]) => item(orgHref(p, o), `o:${o}`, p.orgs[o][0], p.orgs[o][4] ? `${money(p.orgs[o][4])} on its AI reports` : "no federal amount", Math.sqrt(p.orgs[o][4] / mx), "#2b2b2b", false)).join("");
  }
  return `<div class="sm-cols"><p class="sm-colh"><span class="l${one ? " plain" : ""}">${esc(lh)}</span><span class="r">${esc(rh)}</span></p>`
    + `<div class="sm-colgrid${one ? " one" : ""}"><ul>${left}</ul>${one ? "" : `<ul>${right}</ul>`}</div></div>`;
}

/** What links a name on the map to the center, as rows for the hover card or the phone's bottom sheet. */
export function why(p: Payload, f: Filters, key: string): null | { kicker: string; color: string; title: string; heads: [string, string]; rows: { ref: string; t: string; href: string; a: string; ac: string; b: string; bc: string }[]; foot: string; go: string; goHref: string } {
  const [kind, raw] = [key[0], key.slice(2)];
  const c = p.center.name;
  const label = (pos: Pos | undefined) => (pos === "s" ? "For" : pos === "o" ? "Against" : "");
  const tone = (pos: Pos | undefined) => (pos === "s" ? BLUE : pos === "o" ? BRICK : GRAY);
  if (p.kind === "org" && kind === "o") {
    const o = +raw, name = p.orgs[o][0];
    const t = ties(p, f);
    const tie = [...t.same, ...t.other, ...t.split].find((x) => x.o === o);
    const pos = (b: number, who: number): Pos | undefined => (p.sides[b][0].includes(who) ? "s" : p.sides[b][1].includes(who) ? "o" : undefined);
    if (tie) {
      const same = tie.agree * 2 > tie.shared, split = tie.agree * 2 === tie.shared;
      const rows = tie.bills.slice().sort((a, b) => {
        const ka = (p.mine![a] === pos(a, o)) === same ? 0 : 1, kb = (p.mine![b] === pos(b, o)) === same ? 0 : 1;
        return ka - kb || p.bills[a][1].localeCompare(p.bills[b][1]);
      }).slice(0, 5).map((b) => ({ ref: p.bills[b][1], t: p.bills[b][2], href: billHref(p, b), a: label(p.mine![b]), ac: tone(p.mine![b]), b: label(pos(b, o)), bc: tone(pos(b, o)) }));
      return {
        kicker: split ? "Split evenly" : same ? "Same side" : "Other side", color: split ? GRAY : same ? BLUE : BRICK,
        title: split ? `${c} and ${name} agreed on ${tie.agree} of ${plural(tie.shared, "bill")} and split on the rest`
          : same ? `${c} and ${name} took the same side on ${tie.agree} of ${plural(tie.shared, "bill")}` : `${c} and ${name} took opposite sides on ${tie.shared - tie.agree} of ${plural(tie.shared, "bill")}`,
        heads: [c, name], rows,
        foot: (tie.shared > 5 ? `Showing 5 of the ${tie.shared} bills. ` : "") + (same || split ? "Taking the same side is agreement on the record. It does not show that the two worked together." : ""),
        go: `Go to ${name}`, goHref: orgHref(p, o),
      };
    }
    const co = (p.fed ?? []).find(([x]) => x === o);
    if (co) return {
      kicker: "In Congress", color: GRAY, title: `${c} and ${name} named ${co[1].length} of the same AI bills in their federal lobbying reports`,
      heads: [c, name], rows: co[1].slice(0, 5).map((b) => ({ ref: p.bills[b][1], t: p.bills[b][2], href: billHref(p, b), a: "Named", ac: GRAY, b: "Named", bc: GRAY })),
      foot: (co[1].length > 5 ? `Showing 5 of the ${co[1].length} bills. ` : "") + "A federal report names the bills lobbied on and gives no position for or against.", go: `Go to ${name}`, goHref: orgHref(p, o),
    };
    return null;
  }
  if (p.kind === "org" && kind === "f") {
    const fm = (p.firms ?? []).find(([, slug]) => slug === raw);
    if (!fm) return null;
    return { kicker: "Lobbying firm", color: "#121212", title: `${c} hired ${fm[0]} to lobby the federal government`, heads: ["", ""], rows: [], foot: `${fm[0]} reported lobbying on AI for ${plural(fm[2], "client")}.`, go: `Go to ${fm[0]}`, goHref: firmHref(p, raw) };
  }
  if (p.kind === "firm" && kind === "o") {
    const o = +raw, name = p.orgs[o][0], cl = (p.clients ?? []).find(([x]) => x === o);
    const [, , sup, opp, fed] = p.orgs[o];
    return {
      kicker: "Client", color: "#121212", title: `${name} hired ${c}`, heads: [name, ""],
      rows: (cl?.[1] ?? []).slice(0, 5).map((b) => ({ ref: p.bills[b][1], t: p.bills[b][2], href: billHref(p, b), a: "Named", ac: GRAY, b: "", bc: GRAY })),
      foot: `${(cl?.[1] ?? []).length ? "The bills are those its federal AI reports named, through any firm or in-house. " : ""}${fed ? `Its federal reports that mention AI total ${money(fed)}, for every issue on them. ` : ""}${sup + opp ? `On state AI bills: ${sup} for, ${opp} against.` : "No recorded side on a state AI bill."}`,
      go: `Go to ${name}`, goHref: orgHref(p, o),
    };
  }
  if (p.kind === "bill" && kind === "o") {
    const o = +raw, name = p.orgs[o][0], [pro] = p.sides[0];
    const pos: Pos = pro.includes(o) ? "s" : "o";
    const [, , sup, opp, fed] = p.orgs[o];
    const d = p.dates?.[o];
    return {
      kicker: pos === "s" ? "For the bill" : "Against the bill", color: tone(pos), title: `${name} is on record ${pos === "s" ? "for" : "against"} ${c}${d ? ` (${d})` : ""}`,
      heads: ["", ""], rows: [], foot: `On state AI bills overall: ${sup} for, ${opp} against.${fed ? ` Its federal reports that mention AI total ${money(fed)}, for every issue on them.` : ""}`,
      go: `Go to ${name}`, goHref: orgHref(p, o),
    };
  }
  return null;
}

/** The card's inner HTML. On the map it is a hover card with no links (it never takes the pointer or the focus);
 *  in the phone's bottom sheet (`sheet`) the bills are links and a "Go to" link ends it. */
export function renderWhy(w: NonNullable<ReturnType<typeof why>>, sheet = false): string {
  const head = w.rows.length && w.heads[0]
    ? `<div class="sm-wrow sm-whead"><span>Bill</span><span title="${esc(w.heads[0])}">${esc(w.heads[0])}</span><span title="${esc(w.heads[1])}">${esc(w.heads[1])}</span></div>` : "";
  const rows = w.rows.map((r) => `<div class="sm-wrow"><span>${sheet ? `<a href="${esc(r.href)}">${esc(r.ref)}</a>` : `<b>${esc(r.ref)}</b>`} <span class="sm-wn">${esc(r.t)}</span></span><span style="color:${r.ac}">${esc(r.a)}</span><span style="color:${r.bc}">${esc(r.b)}</span></div>`).join("");
  return `<p class="sm-wk" style="color:${w.color}">${esc(w.kicker)}</p><p class="sm-wt"${sheet ? ' data-sheet-title' : ""}>${esc(w.title)}</p>${head}${rows}${w.foot ? `<p class="sm-wf">${esc(w.foot)}</p>` : ""}`
    + (sheet ? `<a class="sm-go" href="${esc(w.goHref)}">${esc(w.go)}</a>` : "");
}
