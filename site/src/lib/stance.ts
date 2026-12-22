// Build-time data for the "Who stands where" maps: who is on record for or against which state bills,
// which lobbying firms worked for whom, and which AI bills organizations named in federal reports.
// Everything comes from data/orgs.json and the bill files, the same records the rest of the site shows.
import { orgs, bills, url, orgName, billRef, plainName, statusWords, apDate, positionNote, STATES, TOPICS, type Org, type Bill } from "./data";
import type { Payload, Pos } from "./stance-core";

let _byId: Map<string, Bill> | null = null;
export const billIndex = () => (_byId ??= new Map(bills().map((b) => [b.id, b] as const)));

/** Every support or oppose position an organization has on a tracked state bill.
 *  "Sought changes", "neutral", "monitored" and "lobbied on" are not sides and are left out. */
type Side = { pos: Pos; date: string | null };
const _pos = new Map<Org, { main: Map<string, Side>; broad: Map<string, Side>; early: Map<string, Side> }>();
function sidesOf(o: Org) {
  let m = _pos.get(o);
  if (!m) {
    m = { main: new Map(), broad: new Map(), early: new Map() };
    for (const s of Object.values(o.states)) for (const b of s.bills) {
      const bill = billIndex().get(b.id);
      if (!bill || b.for_client || (b.position !== "support" && b.position !== "oppose")) continue;
      const added = positionNote(b.id)?.ai_added;  // a position taken before the bill had any AI language is not compared
      (bill.tier !== 1 ? m.broad : added && b.date && b.date < added ? m.early : m.main).set(b.id, { pos: b.position === "support" ? "s" : "o", date: b.date ?? null });
    }
    _pos.set(o, m);
  }
  return m;
}
/** Its sides on state bills whose main subject is AI (tier 1). These are the only sides the maps compare: a side on a
 *  broader bill with an AI section (a budget, a traffic-camera program) usually says nothing about AI. */
export const orgSides = (o: Org) => sidesOf(o).main;
/** Its sides on broader state bills that have an AI section (tier 2): shown on those bills' pages, never compared. */
export const broadSides = (o: Org) => sidesOf(o).broad;
/** Its sides on bills mainly about AI, taken before those bills had any AI language: shown on their pages, never compared. */
export const earlySides = (o: Org) => sidesOf(o).early;
/** The date of its side on one bill, whichever kind it is. */
const sideDate = (o: Org, id: string) => (orgSides(o).get(id) ?? broadSides(o).get(id) ?? earlySides(o).get(id))?.date;
export const sideCounts = (o: Org) => {
  let sup = 0, opp = 0;
  for (const v of orgSides(o).values()) v.pos === "s" ? sup++ : opp++;
  return { sup, opp };
};

let _bySlug: Map<string, Org> | null = null;
export const orgBySlug = (slug: string) => (_bySlug ??= new Map(orgs().map((o) => [o.slug, o] as const))).get(slug) ?? null;

/** For each state bill, AI-focused or broader: the organizations on record for it and against it. */
let _sides: Map<string, { pro: Org[]; con: Org[] }> | null = null;
export function billSides(id: string) {
  if (!_sides) {
    _sides = new Map();
    for (const o of orgs()) for (const [bid, v] of [...orgSides(o), ...broadSides(o), ...earlySides(o)]) {
      const s = _sides.get(bid) ?? { pro: [], con: [] };
      (v.pos === "s" ? s.pro : s.con).push(o);
      _sides.set(bid, s);
    }
  }
  return _sides.get(id) ?? { pro: [], con: [] };
}

/** Bills in Congress whose main subject is AI (tier 1) that this organization's federal reports named, most reports first.
 *  Broad bills with an AI section (budget and defense bills) are left out: most reports on them are about other parts. */
export function fedAiBills(o: Org): Bill[] {
  return (o.federal?.bills ?? [])
    .filter((b) => billIndex().get(b.id)?.tier === 1)
    .sort((a, b) => (b.reports ?? 0) - (a.reports ?? 0))
    .map((b) => billIndex().get(b.id)!);
}

/** Organizations whose federal reports named at least `min` of the same AI bills (tier 1) as this one. */
let _fedBy: Map<string, Org[]> | null = null;
export function coNamed(o: Org, min = 2) {
  if (!_fedBy) {
    _fedBy = new Map();
    for (const x of orgs()) for (const b of fedAiBills(x)) (_fedBy.get(b.id) ?? _fedBy.set(b.id, []).get(b.id)!).push(x);
  }
  const acc = new Map<Org, Bill[]>();
  for (const b of fedAiBills(o)) for (const x of _fedBy.get(b.id) ?? []) if (x !== o) acc.set(x, [...(acc.get(x) ?? []), b]);
  return [...acc.entries()].filter(([, bs]) => bs.length >= min)
    .sort((a, b) => b[1].length - a[1].length || (b[0].federal?.ai_spend ?? 0) - (a[0].federal?.ai_spend ?? 0))
    .map(([org, bs]) => ({ org, bills: bs }));
}

/* ---- Lobbying firms (outside registrants named in an organization's federal AI reports) ---- */

export type Firm = { slug: string; name: string; raw: string; clients: Org[] };
/** "MEHLMAN CONSULTING, INC." reads as "Mehlman Consulting"; "DLA PIPER LLP (US)" as "DLA Piper". */
const FIRM_WORDS = new Set(["THE", "AND", "FOR", "OF", "LAW", "NEW", "ONE", "TWO", "BIG", "RED", "BAY", "OAK", "SUN", "KEY", "ALL", "MAP", "ACT", "WAY", "ART", "AIR", "SEA", "HUB", "BOX", "TOP", "CAP", "DE", "LA", "LE", "VAN", "VON", "DEL", "DI", "MAC", "ST", "ON", "IN", "AT", "TO", "BY", "A", "AN", "INC", "LLC", "LLP", "CO", "PC", "LTD", "GOV", "PRO", "TAX", "FIG", "OWL", "ELM", "ASH", "ACE", "AXE", "FOX", "JET", "ROW", "SIX", "TEN", "WIN", "YES", "NOW", "GAP", "POP", "ROI", "MARK", "MR", "TOM", "TIM", "TAI", "RUN", "OH", "OFF", "NET", "LOT", "LIZ", "IVY", "FAY", "ECK", "ARK", "SIO", "BRYN", "WYNN", "LYNN", "GLYN", "FLYNN"]);
export function firmName(raw: string): string {
  const base = raw.replace(/\s*\([^)]*\)/g, " ").replace(/\s*,?\s*\b(?:f\.?\s?k\.?\s?a\.?|d\.?\s?b\.?\s?a\.?|formerly)(?:\s|$).*$/i, "").replace(/\s+/g, " ").trim();
  // Filed names are usually all capitals; keep the short ones that are initials (DLA, BGR, CGCN, DC) as capitals.
  const acr = new Set(base.split(/[\s,]+/).map((w) => w.replace(/[^A-Za-z&+-]/g, "")).filter((w) => w === w.toUpperCase() && /[A-Z]/.test(w) && !FIRM_WORDS.has(w) && ((w.length <= 3 && !w.includes("-")) || (w.length === 4 && !/[AEIOU]/.test(w)))));
  let n = orgName(base, true).replace(/[-/+]([a-z])/g, (m, c) => m[0] + c.toUpperCase()).replace(/\b([A-Z]\d)([a-z])\b/g, (_, a, c) => a + c.toUpperCase()).replace(/\bMc([a-z])/g, (_, c) => "Mc" + c.toUpperCase()).replace(/\b([OD])'([a-z])/g, (_, a, c) => `${a}'${c.toUpperCase()}`).replace(/\bU\.s\.?(?=\s|$)/g, "U.S.")
    .replace(/\s+L\.l\.c\.?(?=\s)/gi, "").replace(/\b([A-Z])\.([a-z])\./g, (_, a, b) => `${a}.${b.toUpperCase()}.`)
    .replace(/[A-Za-z&+]+/g, (w) => (acr.has(w.toUpperCase()) ? w.toUpperCase() : w));
  for (let i = 0; i < 2; i++) n = n.replace(/,?\s+(?:LLC|L\.L\.C\.?|LLP|L\.L\.P\.?|PLLC|Inc\.?|Incorporated|P\.?C\.?|P\.?A\.?|Corp\.?|Ltd\.?)\.?$/i, "").replace(/,\s*$/, "").replace(/(\w{4,})\.$/, "$1").trim();
  return (n || orgName(raw)).replace(/\b(Arentfox|Grayrobinson|Mcguirewoods|McGuirewoods|Onmessage|Diroma|Laduca|Desimone|Dinino)\b/g, (w) => FIRM_CASE[w.toLowerCase()]);
}
/** Firms whose names carry a capital inside a word, which title case loses. */
const FIRM_CASE: Record<string, string> = { arentfox: "ArentFox", grayrobinson: "GrayRobinson", mcguirewoods: "McGuireWoods", onmessage: "OnMessage", diroma: "DiRoma", laduca: "LaDuca", desimone: "DeSimone", dinino: "DiNino" };
const slugify = (s: string) => s.toLowerCase().replace(/&/g, " and ").replace(/['’.]/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
/** The firms named on its federal AI reports, leaving out its own name: a report it filed itself is in-house,
 *  the same test the organization page's report ledger uses. */
export const outsideFirms = (o: Org) => (o.federal?.firms ?? []).filter((r) => !o.aka.some((n) => n.toUpperCase() === r.toUpperCase()) && o.name.toUpperCase() !== r.toUpperCase());
let _firms: Map<string, Firm> | null = null;
let _firmByRaw: Map<string, Firm> | null = null;
function buildFirms() {
  _firms = new Map(); _firmByRaw = new Map();
  const used = new Set<string>();
  const raws = new Map<string, Org[]>();
  for (const o of orgs()) for (const r of outsideFirms(o)) raws.set(r, [...(raws.get(r) ?? []), o]);
  for (const [raw, clients] of [...raws.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]))) {
    const name = firmName(raw);
    let slug = slugify(name) || "firm", n = 2;
    while (used.has(slug)) slug = `${slugify(name)}-${n++}`;
    used.add(slug);
    const f: Firm = { slug, name, raw, clients: clients.sort((a, b) => (b.federal?.ai_spend ?? 0) - (a.federal?.ai_spend ?? 0) || a.name.localeCompare(b.name)) };
    _firms.set(slug, f); _firmByRaw.set(raw, f);
  }
}
export const firms = () => { if (!_firms) buildFirms(); return [..._firms!.values()]; };
export const firmByRaw = (raw: string) => { if (!_firmByRaw) buildFirms(); return _firmByRaw!.get(raw) ?? null; };
export const firmHref = (f: Firm) => url(`/lobbying/firms/${f.slug}/`);
export const firmsOf = (o: Org) => outsideFirms(o).map(firmByRaw).filter((f): f is Firm => !!f);

/** AI-focused state bills with one client of the firm on record for and another against. */
export function firmSplits(f: Firm) {
  const out: { bill: Bill; pro: Org[]; con: Org[] }[] = [];
  const ids = new Set(f.clients.flatMap((o) => [...orgSides(o).keys()]));
  for (const id of ids) {
    const pro = f.clients.filter((o) => orgSides(o).get(id)?.pos === "s"), con = f.clients.filter((o) => orgSides(o).get(id)?.pos === "o");
    if (pro.length && con.length) out.push({ bill: billIndex().get(id)!, pro, con });
  }
  return out.sort((a, b) => (b.pro.length + b.con.length) - (a.pro.length + a.con.length) || a.bill.id.localeCompare(b.bill.id));
}

/** Other AI-focused state bills on which many of the same organizations took a side: at least 5 shared, most overlap first. */
let _orgBills: Map<Org, string[]> | null = null;
export function sameFight(id: string, limit = 6) {
  const me = billSides(id), on = new Set([...me.pro, ...me.con]);
  if (!on.size) return [];
  if (!_orgBills) { _orgBills = new Map(); for (const o of orgs()) _orgBills.set(o, [...orgSides(o).keys()]); }
  const shared = new Map<string, number>();
  for (const o of on) for (const b of _orgBills.get(o) ?? []) if (b !== id) shared.set(b, (shared.get(b) ?? 0) + 1);
  return [...shared.entries()].filter(([, n]) => n >= 5).map(([b, n]) => {
    const s = billSides(b), size = s.pro.length + s.con.length;
    return { bill: billIndex().get(b)!, shared: n, score: n / (on.size + size - n), pro: s.pro.length, con: s.con.length };
  }).sort((a, b) => b.score - a.score || b.shared - a.shared).slice(0, limit)
    // Chosen by how much they overlap, then shown most shared organizations first.
    .sort((a, b) => b.shared - a.shared || b.score - a.score);
}

/* ---- Payloads for the map (see stance-core.ts) ---- */

const place = (b: Bill) => (b.jurisdiction.level === "federal" ? "US" : b.jurisdiction.code);
class Builder {
  orgs: Payload["orgs"] = []; bills: Payload["bills"] = []; sides: Payload["sides"] = [];
  private oi = new Map<Org, number>(); private bi = new Map<string, number>();
  org(o: Org) {
    let i = this.oi.get(o);
    if (i === undefined) { const c = sideCounts(o); i = this.orgs.length; this.orgs.push([orgName(o.name), o.slug, c.sup, c.opp, o.federal?.ai_spend ?? 0]); this.oi.set(o, i); }
    return i;
  }
  bill(b: Bill, withSides: boolean) {
    let i = this.bi.get(b.id);
    if (i === undefined) {
      i = this.bills.length;
      this.bills.push([b.id, billRef(b), plainName(b), place(b), statusWords(b), b.topics]);
      const s = withSides ? billSides(b.id) : { pro: [], con: [] };
      this.sides.push([s.pro.map((o) => this.org(o)), s.con.map((o) => this.org(o))]);
      this.bi.set(b.id, i);
    }
    return i;
  }
}
const base = () => url("").replace(/\/$/, "");
const placesOf = (o: Org) => {
  // Where it took a side on a state AI bill, as the lede counts them; with no sides, every state where it
  // is on record about an AI bill, as the page's kicker counts them.
  const sideSt = [...new Set([...orgSides(o).keys()].map((id) => billIndex().get(id)!.jurisdiction.code))];
  const st = sideSt.length ? sideSt : Object.entries(o.states).filter(([, v]) => v.bills.some((b) => billIndex().has(b.id))).map(([code]) => code);
  // "And Congress" only when the map's center is about federal ties, with no state sides to count.
  const fed = !sideSt.length && (o.federal?.ai_reports ?? 0) > 0;
  const s = st.length === 1 ? STATES[st[0]] ?? st[0] : st.length ? `${st.length} states` : "";
  return [s, fed ? "Congress" : ""].filter(Boolean).join(" and ");
};

export function orgPayload(o: Org): Payload {
  const B = new Builder();
  const self = B.org(o);
  const mine: Record<number, Pos> = {};
  for (const [id, v] of orgSides(o)) mine[B.bill(billIndex().get(id)!, true)] = v.pos;
  const fed = coNamed(o).slice(0, 20).map(({ org, bills: bs }) => [B.org(org), bs.map((b) => B.bill(b, false))] as [number, number[]]);
  const c = sideCounts(o), n = c.sup + c.opp;
  // The federal amount is left to the page's lede, where it can be described in full (reports that mention AI, every issue on them).
  return {
    kind: "org", base: base(),
    center: { name: orgName(o.name), href: url(`/lobbying/${o.slug}/`), kicker: placesOf(o) || "Organization", sub: n ? `For or against ${n} state AI ${n === 1 ? "bill" : "bills"}` : "No side on a state AI bill", self },
    orgs: B.orgs, bills: B.bills, sides: B.sides, mine,
    firms: firmsOf(o).map((f) => [f.name, f.slug, f.clients.length]),
    fed,
  };
}

export function firmPayload(f: Firm): Payload {
  const B = new Builder();
  const clients = f.clients.map((o) => [B.org(o), fedAiBills(o).slice(0, 8).map((b) => B.bill(b, false))] as [number, number[]]);
  return {
    kind: "firm", base: base(),
    center: { name: f.name, href: firmHref(f), kicker: "Federal lobbying firm", sub: `${f.clients.length} AI ${f.clients.length === 1 ? "client" : "clients"}` },
    orgs: B.orgs, bills: B.bills, sides: B.sides, clients,
  };
}

/** A state bill's map, or null when no organization is on record for or against it. */
export function billPayload(b: Bill): Payload | null {
  const s = billSides(b.id);
  if (b.jurisdiction.level === "federal" || !(s.pro.length + s.con.length)) return null;
  // No map when every side was taken before the bill had any AI language: the list below the map still shows them.
  const added = positionNote(b.id)?.ai_added;
  if (added && [...s.pro, ...s.con].every((o) => { const d = sideDate(o, b.id); return !!d && d < added; })) return null;
  const B = new Builder();
  B.bill(b, true);
  const dates: Record<number, string> = {};
  for (const o of [...s.pro, ...s.con]) { const d = sideDate(o, b.id); if (d) dates[B.org(o)] = apDate(d); }
  return {
    kind: "bill", base: base(),
    center: { name: billRef(b), href: url(`/bills/${b.id}/`), kicker: `${STATES[b.jurisdiction.code] ?? b.jurisdiction.code} bill · ${statusWords(b)}`, sub: plainName(b).length > 60 ? plainName(b).slice(0, 58).replace(/\s+\S*$/, "") + " …" : plainName(b) },
    orgs: B.orgs, bills: B.bills, sides: B.sides, dates,
  };
}

const fmt = (n: number) => (n >= 1e6 ? `$${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `$${Math.round(n / 1e3)}K` : `$${Math.round(n)}`);

/** Names for the filters: state codes and topic slugs as words. */
export const FILTER_NAMES = { states: { ...STATES, US: "Congress" } as Record<string, string>, topics: Object.fromEntries(Object.entries(TOPICS).map(([k, v]) => [k, v.label])) };
