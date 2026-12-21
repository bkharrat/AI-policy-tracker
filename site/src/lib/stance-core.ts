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
  /** For each bill index: organizations registered for it, then against it (org indices). Empty for federal bills. */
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
export type Placed = Node & { x: number; y: number; bw: number; bh: number; fs: number; lines: string[] };
export type Model = {
  W: number; H: number; cx: number; cy: number;
  legend: { l: string; r: string; m: string };
  nodes: Placed[];
  rings: { rx: number; ry: number; label: string }[];
  bottomLabel: string;
  empty: string;
  shown: string;
};

const BLUE = "#1f4fa3", BRICK = "#9b3324", INK = "#2b2b2b", GRAY = "#6b655c";
const orgHref = (p: Payload, o: number) => `${p.base}/lobbying/${p.orgs[o][1]}/`;
const firmHref = (p: Payload, slug: string) => `${p.base}/lobbying/firms/${slug}/`;
const billHref = (p: Payload, b: number) => `${p.base}/bills/${p.bills[b][0]}/`;

export function buildModel(p: Payload, f: Filters): Model {
  const W = 1180, H = 640;
  let L: Node[] = [], R: Node[] = [], B: Node[] = [], A: Node[] = [];
  let legend = { l: "", r: "", m: "" }, bottomLabel = "", empty = "", shown = "";
  let ringMax = 0;
  const orgNode = (o: number, side: Node["side"], w: number, note: string, color: string): Node =>
    ({ key: `o:${o}`, href: orgHref(p, o), label: p.orgs[o][0], note, side, w, color, dot: color, square: false });
  if (p.kind === "org") {
    const t = ties(p, f);
    const mx = Math.max(1, ...t.same.concat(t.other).map((x) => x.shared));
    ringMax = mx;
    L = t.same.slice(0, 9).map((x) => orgNode(x.o, "L", x.shared / mx, `same side on ${x.agree} of ${plural(x.shared, "bill")}`, BLUE));
    R = t.other.slice(0, 9).map((x) => orgNode(x.o, "R", x.shared / mx, `other side on ${x.shared - x.agree} of ${plural(x.shared, "bill")}`, BRICK));
    const filtered = f.state !== "all" || f.topic !== "all";
    if (!filtered) {
      const room = L.length + R.length ? 6 : 12;
      const firms = (p.firms ?? []).slice(0, Math.min(4, room)).map(([n, slug, c]) => ({ key: `f:${slug}`, href: firmHref(p, slug), label: n, note: "its lobbying firm", side: "B" as const, w: 0.5, color: INK, dot: "#121212", square: true }));
      const co = (p.fed ?? []).slice(0, room - firms.length).map(([o, bs]) => orgNode(o, "B", 0.5, `named ${plural(bs.length, "same bill")} in Congress`, INK));
      B = [...firms, ...co];
      if (!L.length && !R.length) { A = B.map((n, i) => ({ ...n, side: "A" as const, w: 1 - i / Math.max(1, B.length) })); B = []; }
      bottomLabel = B.length ? "Below: its lobbying firms and organizations that named the same AI bills in Congress" : "";
    }
    if (L.length || R.length) {
      legend = { l: `← On ${p.center.name}'s side · ${t.same.length}`, r: `${t.other.length} · On the other side →`, m: "Closer names shared more bills. Hover a name for the bills; click to go there." };
      shown = `Showing the ${Math.min(9, Math.max(t.same.length, t.other.length))} closest on each side of ${t.same.length + t.other.length + t.split.length} organizations`;
    } else if (A.length) {
      legend = { l: "Ties in Washington", r: "", m: "Its lobbying firms and the organizations that named the same AI bills in Congress. Click a name to go there." };
    }
    if (!L.length && !R.length) {
      empty = Object.keys(p.mine ?? {}).length
        ? "No organization took a side on the same bills under these filters."
        : `${p.center.name} took no recorded side on a state AI bill. What ties it to others is its federal lobbying: the firms it hired and the AI bills its reports named.`;
    }
  } else if (p.kind === "firm") {
    const cl = p.clients ?? [];
    const fedOf = (o: number) => p.orgs[o][4];
    const mx = Math.max(1, ...cl.map(([o]) => fedOf(o)));
    A = cl.slice().sort((a, b) => fedOf(b[0]) - fedOf(a[0]) || p.orgs[a[0]][0].localeCompare(p.orgs[b[0]][0])).slice(0, 18)
      .map(([o]) => orgNode(o, "A", Math.sqrt(fedOf(o) / mx), fedOf(o) ? `${money(fedOf(o))} federal` : "no federal amount", INK));
    legend = { l: "Its clients on AI", r: "", m: "Closer names reported more federal lobbying in quarters they lobbied on AI. Click a name to go there." };
    shown = cl.length > 18 ? `Showing the 18 clients that reported the most, of ${cl.length}` : "";
  } else {
    const [pro, con] = p.sides[0] ?? [[], []];
    const act = (o: number) => p.orgs[o][2] + p.orgs[o][3];
    const mx = Math.max(1, ...pro.concat(con).map(act));
    const sortBy = (list: number[]) => list.slice().sort((a, b) => act(b) - act(a) || p.orgs[a][0].localeCompare(p.orgs[b][0]));
    const note = (o: number) => `took sides on ${plural(act(o), "AI bill")}`;
    L = sortBy(pro).slice(0, 10).map((o) => orgNode(o, "L", act(o) / mx, note(o), BLUE));
    R = sortBy(con).slice(0, 10).map((o) => orgNode(o, "R", act(o) / mx, note(o), BRICK));
    legend = { l: `← Registered for it · ${pro.length}`, r: `${con.length} · Registered against it →`, m: "Closer names took sides on more state AI bills overall. Click a name to go there." };
    shown = pro.length > 10 || con.length > 10 ? `Showing up to 10 on each side of ${pro.length + con.length} organizations` : "";
  }
  // ---- layout
  const cx = 590, cy = B.length ? 285 : 315;
  const R0 = 300, R1 = 510, YK = 0.5;
  const placed: Placed[] = [];
  const wrap = (s: string) => {
    if (s.length <= 26) return [s];
    const out: string[] = []; let a = "";
    for (const w of s.split(" ")) { if ((a + " " + w).trim().length > 26 && a) { out.push(a); a = w; } else a = (a + " " + w).trim(); }
    out.push(a);
    return out.length > 2 ? [out[0], out[1] + "…"] : out;
  };
  const put = (n: Node, x: number, y: number) => {
    const lines = wrap(n.label), fs = 13 + 4 * n.w;
    const bw = Math.max(...lines.map((l) => l.length + 2), n.note.length * 0.85) * fs * 0.56 + 16;
    placed.push({ ...n, x, y, lines, fs, bw, bh: lines.length * fs * 1.2 + 22 });
  };
  const arc = (list: Node[], a0: number, a1: number) => {
    const m = list.length, mid = (m - 1) / 2;
    const order = list.map((_, i) => i).sort((x, y) => Math.abs(x - mid) - Math.abs(y - mid));
    list.forEach((n, i) => {
      const slot = order[i], ang = m === 1 ? (a0 + a1) / 2 : a0 + (a1 - a0) * (slot / (m - 1));
      const r = R0 + (1 - n.w) * (R1 - R0), rad = (ang * Math.PI) / 180;
      put(n, cx + Math.cos(rad) * r, cy + Math.sin(rad) * r * YK);
    });
  };
  if (A.length) A.forEach((n, i) => { const ang = ((-90 + (360 * i) / A.length) * Math.PI) / 180, r = 270 + (1 - n.w) * 220; put(n, cx + Math.cos(ang) * r, cy + Math.sin(ang) * r * 0.52); });
  else { arc(L, 122, 238); arc(R, -58, 58); }
  B.forEach((n, i) => { const span = Math.min(1060, B.length * 170); put(n, cx - span / 2 + span * ((i + 0.5) / B.length), H - 66); });
  const fixedY = new Set(placed.filter((n) => n.side === "B"));
  const center = { x: cx, y: cy, bw: 330, bh: 128 };
  for (let it = 0; it < 90; it++) {
    let moved = false;
    const all: { x: number; y: number; bw: number; bh: number }[] = [...placed, center];
    for (let i = 0; i < all.length; i++) for (let j = i + 1; j < all.length; j++) {
      const a = all[i], b = all[j];
      const ox = (a.bw + b.bw) / 2 + 6 - Math.abs(a.x - b.x), oy = (a.bh + b.bh) / 2 + 4 - Math.abs(a.y - b.y);
      if (ox <= 0 || oy <= 0) continue;
      moved = true;
      const s = a === center ? 0 : b === center ? 1 : 0.5;
      const vert = !(fixedY.has(a as Placed) || fixedY.has(b as Placed)) && oy < ox * 1.6;
      if (vert) { const d = (a.y < b.y ? -1 : 1) * oy; a.y += d * s; b.y -= d * (1 - s); }
      else { const d = (a.x < b.x ? -1 : 1) * ox; a.x += d * s; b.x -= d * (1 - s); }
    }
    for (const n of placed) { n.x = Math.min(W - n.bw / 2 - 4, Math.max(n.bw / 2 + 4, n.x)); n.y = Math.min(H - 30 - n.bh / 2, Math.max(n.bh / 2 + 6, n.y)); }
    if (!moved) break;
  }
  const rings = p.kind === "org" && ringMax > 2 && L.length + R.length > 0
    ? [ringMax, Math.max(2, Math.round(ringMax / 2)), 1].map((v) => { const r = R0 + (1 - v / ringMax) * (R1 - R0); return { rx: r, ry: r * YK, label: plural(v, "shared bill") }; })
    : [];
  return { W, H, cx, cy, legend, nodes: placed, rings, bottomLabel, empty, shown };
}

/** The map as HTML: an SVG layer for lines and rings, with names as links on top. Coordinates are percentages,
 *  so the map scales with its container. `hover` thickens one name's line and fades the rest. */
export function renderMap(p: Payload, m: Model, hover = ""): string {
  const pct = (v: number, of: number) => `${((v / of) * 100).toFixed(3)}%`;
  const lines = m.nodes.map((n) => {
    const on = hover === n.key, c = n.color === INK ? "#8f8a80" : n.color;
    return `<line x1="${m.cx}" y1="${m.cy}" x2="${Math.round(n.x)}" y2="${Math.round(n.y)}" stroke="${c}" stroke-width="${on ? 2.5 : 1}" stroke-opacity="${on ? 0.9 : hover ? 0.12 : 0.32}"/>`;
  }).join("");
  const rings = m.rings.map((r) => `<ellipse cx="${m.cx}" cy="${m.cy}" rx="${r.rx}" ry="${r.ry}" fill="none" stroke="#e6e3dd" stroke-dasharray="3 5"/>`).join("");
  const ringLabels = m.rings.map((r) => `<span class="sm-ring" style="top:${pct(m.cy - r.ry, m.H)}">${esc(r.label)}</span>`).join("");
  const nodes = m.nodes.map((n) => `<a class="sm-node${hover === n.key ? " is-hover" : ""}" data-k="${esc(n.key)}" href="${esc(n.href)}" style="left:${pct(n.x, m.W)};top:${pct(n.y, m.H)};max-width:${Math.round(n.bw + 14)}px">`
    + `<span class="sm-name" style="font-size:${n.fs.toFixed(1)}px;color:${n.color === INK ? "#2b2b2b" : n.color};font-weight:${n.w > 0.6 ? 600 : 500}"><i class="sm-dot${n.square ? " sq" : ""}" style="background:${n.dot}"></i>${esc(n.lines.join(" "))}</span>`
    + `<span class="sm-note">${esc(n.note)}</span></a>`).join("");
  const c = p.center;
  const centerSize = c.name.length > 30 ? 22 : c.name.length > 18 ? 27 : 33;
  return `<svg class="sm-svg" viewBox="0 0 ${m.W} ${m.H}" preserveAspectRatio="none" aria-hidden="true"><line x1="${m.cx}" y1="10" x2="${m.cx}" y2="${m.H - 10}" stroke="#efede8"/>${rings}${lines}</svg>`
    + ringLabels + nodes
    + `<div class="sm-center" style="top:${pct(m.cy, m.H)}"><span class="sm-kicker">${esc(c.kicker)}</span><span class="sm-cname" style="font-size:${centerSize}px">${esc(c.name)}</span><span class="sm-sub">${esc(c.sub)}</span></div>`
    + (m.bottomLabel ? `<span class="sm-bottom">${esc(m.bottomLabel)}</span>` : "");
}

/** The two columns shown instead of the map on narrow screens: same side and other side, every name a link. */
export function renderColumns(p: Payload, f: Filters, limit = 8): string {
  const item = (href: string, key: string, name: string, note: string, w: number, color: string, right: boolean) =>
    `<li><a data-k="${esc(key)}" href="${esc(href)}"${right ? ' class="r"' : ""}><b>${esc(name)}</b><i style="width:${Math.max(6, Math.round(w * 100))}%;background:${color}"></i><span>${esc(note)}</span></a></li>`;
  let lh = "", rh = "", left = "", right = "", more = 0;
  if (p.kind === "org") {
    const t = ties(p, f), mx = Math.max(1, ...t.same.concat(t.other).map((x) => x.shared));
    lh = `← Same side · ${t.same.length}`; rh = `${t.other.length} · Other side →`;
    left = t.same.slice(0, limit).map((x) => item(orgHref(p, x.o), `o:${x.o}`, p.orgs[x.o][0], `${x.agree} of ${plural(x.shared, "bill")}`, x.shared / mx, BLUE, false)).join("");
    right = t.other.slice(0, limit).map((x) => item(orgHref(p, x.o), `o:${x.o}`, p.orgs[x.o][0], `${x.shared - x.agree} of ${plural(x.shared, "bill")}`, x.shared / mx, BRICK, true)).join("");
    more = Math.max(0, t.same.length - limit) + Math.max(0, t.other.length - limit);
  } else if (p.kind === "bill") {
    const [pro, con] = p.sides[0] ?? [[], []];
    const act = (o: number) => p.orgs[o][2] + p.orgs[o][3], mx = Math.max(1, ...pro.concat(con).map(act));
    const sortBy = (list: number[]) => list.slice().sort((a, b) => act(b) - act(a) || p.orgs[a][0].localeCompare(p.orgs[b][0]));
    lh = `← For · ${pro.length}`; rh = `${con.length} · Against →`;
    left = sortBy(pro).slice(0, limit).map((o) => item(orgHref(p, o), `o:${o}`, p.orgs[o][0], plural(act(o), "state bill"), act(o) / mx, BLUE, false)).join("");
    right = sortBy(con).slice(0, limit).map((o) => item(orgHref(p, o), `o:${o}`, p.orgs[o][0], plural(act(o), "state bill"), act(o) / mx, BRICK, true)).join("");
    more = Math.max(0, pro.length - limit) + Math.max(0, con.length - limit);
  } else {
    const cl = (p.clients ?? []).slice().sort((a, b) => p.orgs[b[0]][4] - p.orgs[a[0]][4]);
    const mx = Math.max(1, ...cl.map(([o]) => p.orgs[o][4]));
    lh = `Clients · ${cl.length}`;
    left = cl.slice(0, limit * 2).map(([o]) => item(orgHref(p, o), `o:${o}`, p.orgs[o][0], p.orgs[o][4] ? `${money(p.orgs[o][4])} federal` : "no federal amount", Math.sqrt(p.orgs[o][4] / mx), "#2b2b2b", false)).join("");
    more = Math.max(0, cl.length - limit * 2);
  }
  return `<div class="sm-cols"><p class="sm-colh"><span class="l">${esc(lh)}</span><span class="r">${esc(rh)}</span></p>`
    + `<div class="sm-colgrid"><ul>${left}</ul><ul>${right}</ul></div>`
    + (more ? `<p class="sm-more">${more} more in the lists below.</p>` : "") + `</div>`;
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
        foot: (tie.shared > 5 ? `${tie.shared - 5} more on the bills list below. ` : "") + "Taking the same side is agreement on the record, not proof the two worked together.",
        go: `Go to ${name}`, goHref: orgHref(p, o),
      };
    }
    const co = (p.fed ?? []).find(([x]) => x === o);
    if (co) return {
      kicker: "In Congress", color: GRAY, title: `${c} and ${name} named ${plural(co[1].length, "same AI bill")} in their federal lobbying reports`,
      heads: [c, name], rows: co[1].slice(0, 5).map((b) => ({ ref: p.bills[b][1], t: p.bills[b][2], href: billHref(p, b), a: "Named", ac: GRAY, b: "Named", bc: GRAY })),
      foot: "A federal report names the bills lobbied on but not a position for or against.", go: `Go to ${name}`, goHref: orgHref(p, o),
    };
    return null;
  }
  if (p.kind === "org" && kind === "f") {
    const fm = (p.firms ?? []).find(([, slug]) => slug === raw);
    if (!fm) return null;
    return { kicker: "Lobbying firm", color: "#121212", title: `${c} hired ${fm[0]} to lobby Congress`, heads: ["", ""], rows: [], foot: `${fm[0]} reported lobbying on AI for ${plural(fm[2], "client")}.`, go: `Go to ${fm[0]}`, goHref: firmHref(p, raw) };
  }
  if (p.kind === "firm" && kind === "o") {
    const o = +raw, name = p.orgs[o][0], cl = (p.clients ?? []).find(([x]) => x === o);
    const [, , sup, opp, fed] = p.orgs[o];
    return {
      kicker: "Client", color: "#121212", title: `${name} hired ${c}`, heads: [name, ""],
      rows: (cl?.[1] ?? []).slice(0, 5).map((b) => ({ ref: p.bills[b][1], t: p.bills[b][2], href: billHref(p, b), a: "Named", ac: GRAY, b: "", bc: GRAY })),
      foot: `${fed ? `${money(fed)} in federal lobbying in quarters it lobbied on AI, all issues. ` : ""}${sup + opp ? `On state AI bills: ${sup} for, ${opp} against.` : "No recorded side on a state AI bill."}`,
      go: `Go to ${name}`, goHref: orgHref(p, o),
    };
  }
  if (p.kind === "bill" && kind === "o") {
    const o = +raw, name = p.orgs[o][0], [pro] = p.sides[0];
    const pos: Pos = pro.includes(o) ? "s" : "o";
    const [, , sup, opp, fed] = p.orgs[o];
    const d = p.dates?.[o];
    return {
      kicker: pos === "s" ? "Registered for" : "Registered against", color: tone(pos), title: `${name} registered ${pos === "s" ? "for" : "against"} ${c}${d ? ` (${d})` : ""}`,
      heads: ["", ""], rows: [], foot: `On state AI bills overall: ${sup} for, ${opp} against.${fed ? ` ${money(fed)} in federal lobbying in quarters it lobbied on AI, all issues.` : ""}`,
      go: `Go to ${name}`, goHref: orgHref(p, o),
    };
  }
  return null;
}

export function renderWhy(w: NonNullable<ReturnType<typeof why>>, withButton = false): string {
  const head = w.rows.length && w.heads[0]
    ? `<div class="sm-wrow sm-whead"><span>Bill</span><span>${esc(w.heads[0])}</span><span>${esc(w.heads[1])}</span></div>` : "";
  const rows = w.rows.map((r) => `<div class="sm-wrow"><span><a href="${esc(r.href)}"><b>${esc(r.ref)}</b></a> ${esc(r.t)}</span><span style="color:${r.ac}">${esc(r.a)}</span><span style="color:${r.bc}">${esc(r.b)}</span></div>`).join("");
  return `<p class="sm-wk" style="color:${w.color}">${esc(w.kicker)}</p><p class="sm-wt">${esc(w.title)}</p>${head}${rows}<p class="sm-wf">${esc(w.foot)}</p>`
    + (withButton ? `<a class="sm-go" href="${esc(w.goHref)}">${esc(w.go)}</a>` : "");
}
