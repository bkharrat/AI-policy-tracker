// Everything the site shows is read from ../data at build time. Nothing is fetched by visitors.
import fs from "node:fs";
import path from "node:path";

const DATA = process.env.TRACKER_DATA || path.resolve(process.cwd(), "../data");

export type Bill = {
  id: string;
  jurisdiction: { code: string; name: string; level: "federal" | "state" };
  session: string;
  identifier: string;
  title: string;
  summary: { text: string | null; source: "crs" | "state_digest" | "title_only"; url: string | null };
  tier: 0 | 1 | 2;
  inclusion_reason: string;
  topics: string[];
  stage: Stage;
  cleared_committee?: boolean;
  stage_history: { stage: string; date: string }[];
  dates: { introduced: string; last_action: string; enacted: string | null; effective: string | null; session_ends: string | null };
  last_action: { text: string; chamber: string | null };
  sponsors: { name: string; party: string | null; role: "primary" | "cosponsor"; district: string | null }[];
  votes: { date: string; chamber: string; motion: string; yes: number; no: number; result: string; url: string | null }[];
  signals: { days_since_action: number; bipartisan_share: number | null; lobbying_filings: number; momentum: number };
  text_url: string | null;
  lobbying?: { client: string; registrant: string; period: string; url: string }[];
  has_text?: boolean;
  flags?: string[];
  sources: { name: string; url: string; retrieved_at: string }[];
  updated_at: string;
};
export type Stage = "introduced" | "in_committee" | "passed_one_chamber" | "passed_both" | "enacted" | "vetoed" | "dead";
export type Action = { id: string; type: string; title: string; abstract: string | null; agencies: string[]; date: string; published: string; url: string; executive_order_number?: number | null; comments_count?: number | null; subtype?: string | null };

function readJSON<T>(rel: string, fallback: T): T {
  const p = path.join(DATA, rel);
  return fs.existsSync(p) ? (JSON.parse(fs.readFileSync(p, "utf8")) as T) : fallback;
}

export const readData = readJSON;

let _bills: Bill[] | null = null;
export function bills(): Bill[] {
  if (!_bills) {
    const dir = path.join(DATA, "bills");
    _bills = fs.existsSync(dir)
      ? fs.readdirSync(dir).filter((f) => f.endsWith(".json")).map((f) => JSON.parse(fs.readFileSync(path.join(dir, f), "utf8")) as Bill).filter((b) => b.tier === 1 || b.tier === 2)
      : [];
  }
  return _bills;
}
export const stateBills = () => bills().filter((b) => b.jurisdiction.level === "state");
export const federalBills = () => bills().filter((b) => b.jurisdiction.level === "federal");
export const actions = () => readJSON<Action[]>("actions.json", []);
export type LobbyEntry = { client: string; registrant: string; period: string; url: string; amount: number | null; filing_uuid: string };
export type Lobbying = {
  retrieved_at: string; complete: boolean; disclaimer: string; amount_note?: string;
  by_bill: Record<string, LobbyEntry[]>;
  by_bill_counts?: Record<string, number>;
  ai_general: (LobbyEntry & { snippet: string })[];
  by_client: Record<string, { filings: number; periods: string[]; bills: string[] }>;
};
let _lob: Lobbying | null | undefined;
// Parsed once per build: the file is over 10 MB and every federal bill page reads it.
export const lobbying = () => (_lob === undefined ? (_lob = readJSON<Lobbying | null>("lobbying.json", null)) : _lob);
/** A link from fetched data, kept only if it is a web address (never javascript: or a dead ftp: link). */
export const safeUrl = (u: string | null | undefined) => (u && /^https?:\/\//i.test(u) ? u : undefined);

/** "Microsoft Corporation" and "MICROSOFT CORP." are one organization in the ranking. */
const orgKey = (s: string) =>
  s.toUpperCase().replace(/\(.*?\)/g, " ").replace(/[.,]/g, " ")
    .replace(/\b(AND (ITS )?AFFILIATES|INCORPORATED|INC|LLC|L L C|CORPORATION|CORP|CO|COMPANY|LTD|LP|PLC|USA)\b/g, " ")
    .replace(/\s+/g, " ").trim();

/** Organizations lobbying Congress on AI, counted by reports that describe AI work or name a bill whose
 *  main subject is AI. Broad bills with an AI section (budget and defense bills) are left out of the count,
 *  since most reports on them concern other provisions. */
export function aiLobbyists(limit = 15) {
  const l = lobbying();
  if (!l) return [];
  const tier1 = new Set(federalBills().filter((b) => b.tier === 1).map((b) => b.id));
  const orgs = new Map<string, { client: string; reports: Set<string>; bills: Set<string>; latest: string }>();
  const add = (e: LobbyEntry, bill?: string) => {
    const k = orgKey(e.client);
    const o = orgs.get(k) ?? { client: e.client, reports: new Set<string>(), bills: new Set<string>(), latest: e.period };
    o.reports.add(e.filing_uuid);
    if (bill) o.bills.add(bill);
    if (e.period > o.latest) o.latest = e.period;
    if (e.client.length < o.client.length) o.client = e.client;
    orgs.set(k, o);
  };
  l.ai_general.forEach((e) => add(e));
  for (const [bill, entries] of Object.entries(l.by_bill)) if (tier1.has(bill)) entries.forEach((e) => add(e, bill));
  const title = (s: string) => (s === s.toUpperCase() ? s.toLowerCase().replace(/\b([a-z])/g, (m) => m.toUpperCase()).replace(/\b(Llc|Usa|Pbc|Ai|Ibm|Amd|Ieee|Aarp|Aflac)\b/g, (m) => m.toUpperCase()) : s);
  return [...orgs.values()]
    .map((o) => ({ client: title(o.client), filings: o.reports.size, bills: o.bills.size, latest: o.latest }))
    .sort((a, b) => b.filings - a.filings || b.bills - a.bills)
    .slice(0, limit);
}

export type StatePosition = { organization: string; lobbyist: string; position: "support" | "oppose" | "amend" | "neutral" | "monitor" | "lobbied"; date: string; source_url: string };
const _statePos: Record<string, { source?: string; note?: string; retrieved_at: string; by_bill: Record<string, StatePosition[]> } | null> = {};
/** Lobbyist positions on a state bill, for states that publish them by bill (data/state_lobbying/<st>.json). */
export function statePositions(code: string) {
  const k = code.toLowerCase();
  if (!(k in _statePos)) {
    const d = readJSON<(typeof _statePos)[string]>(`state_lobbying/${k}.json`, null);
    if (d) {
      // A bill carried over between sessions has one record; rows filed under its other id are folded in.
      const aliases = readJSON<Record<string, string>>("aliases.json", {});
      for (const [from, to] of Object.entries(aliases)) {
        if (!d.by_bill[from]) continue;
        const have = new Set((d.by_bill[to] ?? []).map((r) => r.organization.toLowerCase()));
        d.by_bill[to] = [...(d.by_bill[to] ?? []), ...d.by_bill[from].filter((r) => !have.has(r.organization.toLowerCase()))];
        delete d.by_bill[from];
      }
    }
    _statePos[k] = d;
  }
  return _statePos[k];
}

export type OrgBill = {
  id: string; reports?: number; position?: string; date?: string | null;
  /** The side it was on before it moved to a position that is not a side, and when that ended. */
  earlier?: { position: "support" | "oppose"; until: string | null };
  /** A term the source attached to the side when it last listed it separately ("unless amended"). */
  condition?: { text: string; as_of: string | null };
  /** A note from the reader when the record itself does not settle the position. */
  comment?: string;
  /** A lobbying or law firm that filed in its own name for a client: not the firm's own side. */
  for_client?: boolean;
};
/** Bills that gained their AI language after organizations had already taken positions (data/position_notes.json,
 *  checked by hand against the bill versions). Positions dated before `ai_added` were on text with no AI in it.
 *  `note` is a sentence for readers about a list that was taken on an earlier version of the bill. */
export type PositionNote = { ai_added?: string; why?: string; note?: string; url: string };
let _notes: Record<string, PositionNote> | null = null;
export const positionNote = (id: string): PositionNote | null => (_notes ??= readJSON<Record<string, PositionNote>>("position_notes.json", {}))[id] ?? null;
/** "unless amended, as of June 24, 2026" */
export const conditionText = (c?: OrgBill["condition"]) => (c ? `${c.text}${c.as_of ? `, as of ${apDate(c.as_of)}` : ""}` : "");
/** "opposed it as of Aug. 26, 2025", for a position that followed an earlier side. */
export const earlierText = (b?: OrgBill) => {
  const e = b?.earlier;
  if (!e) return "";
  // A span of dates (Colorado, Iowa) ends when the position changed; a hearing record only shows the side on that day.
  // Two of an organization's lobbyists can differ for a while, so the earlier side may end after the later one began.
  const word = e.until && b!.date && e.until >= b!.date ? "until" : "as of";
  return `${e.until && b!.date && e.until > b!.date ? "also " : ""}${e.position === "support" ? "supported it" : "opposed it"} ${e.until ? `${word} ${apDate(e.until)}` : "earlier"}`;
};
export type Org = {
  key: string; slug: string; name: string; aka: string[];
  federal: null | {
    ai_reports: number; ai_spend: number; ai_spend_by_period: Record<string, number>;
    total_by_year: Record<string, number> | null; method?: string | null; bills: OrgBill[]; firms: string[];
    activities: { period: string; registrant: string; text: string; url: string }[]; latest: string | null;
  };
  states: Record<string, { bills: OrgBill[]; spend: { amount: number; period?: string; basis?: string } | null }>;
  bill_count: number; state_count: number; supports: number; opposes: number;
  state_spend: number; federal_total: number | null; federal_ai_spend: number | null; rank_spend: number;
};
type OrgFile = {
  generated: string; slugs: Record<string, string>;
  /** Names that lead to another page in one state's records than they do overall ("Office of the Governor"). */
  state_slugs?: Record<string, Record<string, string>>;
  /** Names that lead to another page on one bill than they do in the rest of that state's records ("EPIC" on Calif. AB 1979). */
  bill_slugs?: Record<string, Record<string, string>>;
  /** One filing made by several organizations: the pages of each, by state and name as filed. */
  joint_slugs?: Record<string, Record<string, string[]>>;
  federal: { retrieved_at?: string; complete?: boolean; totals_complete?: boolean; disclaimer?: string; spend_note?: string };
  states: Record<string, { source: string; source_url: string; retrieved_at: string; kinds: string[]; note?: string }>;
  orgs: Org[];
};
let _orgs: OrgFile | null = null;
export function orgData(): OrgFile {
  if (!_orgs) _orgs = readJSON<OrgFile>("orgs.json", { generated: "", slugs: {}, federal: {}, states: {}, orgs: [] });
  return _orgs;
}
export const orgs = () => orgData().orgs;
/** The organization page's slug for a name as a source spelled it, in that source's state when given. */
export const orgSlug = (name: string, state?: string, bill?: string) =>
  (bill && orgData().bill_slugs?.[bill]?.[name]) || (state && orgData().state_slugs?.[state]?.[name]) || orgData().slugs[name] || null;
/** Every organization page a filed name leads to: usually one, more when several organizations filed together. */
export const orgSlugs = (name: string, state?: string, bill?: string): string[] => {
  const many = state ? orgData().joint_slugs?.[state]?.[name] : undefined;
  const one = orgSlug(name, state, bill);
  return many?.length ? many : one ? [one] : [];
};
/** The organization page for a name as a source spelled it, if there is one. */
export const orgHref = (name: string, state?: string) => (orgSlug(name, state) ? url(`/lobbying/${orgSlug(name, state)}`) : null);
export const fmtMoney = (n: number | null | undefined) => {
  if (n == null) return "–";
  if (n >= 1e9) return `$${(n / 1e9).toFixed(1)}B`;
  if (n >= 1e6) return `$${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M`;
  if (n >= 1e3) return `$${Math.round(n / 1e3)}K`;
  return `$${Math.round(n)}`;
};
export const POSITION_LABEL: Record<string, string> = {
  support: "Supported", oppose: "Opposed", amend: "Sought changes", neutral: "Neutral or comments only", monitor: "Monitored", lobbied: "Lobbied on",
};
export const STATE_NAME = (code: string) => STATES[code] ?? code;

export const summary = () => readJSON<Record<string, number | string | boolean>>("summary.json", {});

export const STAGE_LABEL: Record<Stage, string> = {
  introduced: "Introduced",
  in_committee: "In committee",
  passed_one_chamber: "Passed one chamber",
  passed_both: "Passed both chambers",
  enacted: "Enacted",
  vetoed: "Vetoed",
  dead: "Died",
};
export const STAGE_ORDER: Stage[] = ["enacted", "passed_both", "passed_one_chamber", "in_committee", "introduced", "vetoed", "dead"];

export const TOPICS: Record<string, { label: string; blurb: string }> = {
  "frontier-models": { label: "Frontier model safety", blurb: "Safety, testing and incident reporting for the most capable AI models." },
  "chatbots-minors": { label: "Chatbots", blurb: "Companion and customer-facing chatbots, including age checks and protections for young users." },
  "election-deepfakes": { label: "Election deepfakes", blurb: "AI-generated media in political ads and elections." },
  "sexual-deepfakes": { label: "Sexual deepfakes", blurb: "Non-consensual intimate images and AI-generated abuse material." },
  "employment": { label: "Employment and hiring", blurb: "AI used to hire, evaluate or manage workers." },
  "consequential-decisions": { label: "Automated decisions", blurb: "Algorithmic discrimination and AI in decisions about people." },
  "disclosure-labeling": { label: "Disclosure and labeling", blurb: "Telling people when content or an interaction is AI." },
  "government-use": { label: "Government use", blurb: "How state agencies buy, inventory and use AI." },
  "health-care": { label: "Health care", blurb: "AI in care decisions, mental health and medical claims." },
  "insurance": { label: "Insurance", blurb: "AI in insurance underwriting and claims." },
  "algorithmic-pricing": { label: "Algorithmic pricing", blurb: "Pricing and rent-setting software." },
  "facial-recognition": { label: "Facial recognition", blurb: "Face recognition and biometric surveillance." },
  "task-forces-studies": { label: "Task forces and studies", blurb: "Commissions, councils and studies on AI." },
};

export const STATES: Record<string, string> = {
  AL: "Alabama", AK: "Alaska", AZ: "Arizona", AR: "Arkansas", CA: "California", CO: "Colorado", CT: "Connecticut", DE: "Delaware",
  FL: "Florida", GA: "Georgia", HI: "Hawaii", ID: "Idaho", IL: "Illinois", IN: "Indiana", IA: "Iowa", KS: "Kansas", KY: "Kentucky",
  LA: "Louisiana", ME: "Maine", MD: "Maryland", MA: "Massachusetts", MI: "Michigan", MN: "Minnesota", MS: "Mississippi",
  MO: "Missouri", MT: "Montana", NE: "Nebraska", NV: "Nevada", NH: "New Hampshire", NJ: "New Jersey", NM: "New Mexico",
  NY: "New York", NC: "North Carolina", ND: "North Dakota", OH: "Ohio", OK: "Oklahoma", OR: "Oregon", PA: "Pennsylvania",
  RI: "Rhode Island", SC: "South Carolina", SD: "South Dakota", TN: "Tennessee", TX: "Texas", UT: "Utah", VT: "Vermont",
  VA: "Virginia", WA: "Washington", WV: "West Virginia", WI: "Wisconsin", WY: "Wyoming",
};

export const url = (p: string) => `${import.meta.env.BASE_URL.replace(/\/$/, "")}${p}`;

/** Out of committee or past a chamber, and still alive. */
export const isMoving = (b: Bill) =>
  b.stage === "passed_one_chamber" || b.stage === "passed_both" || (!!b.cleared_committee && (b.stage === "introduced" || b.stage === "in_committee"));
export const isPending = (b: Bill) => ["introduced", "in_committee", "passed_one_chamber", "passed_both"].includes(b.stage);

export function byImportance(a: Bill, b: Bill) {
  const r = STAGE_ORDER.indexOf(a.stage) - STAGE_ORDER.indexOf(b.stage);
  return r !== 0 ? r : b.dates.last_action.localeCompare(a.dates.last_action);
}

export function recentChanges(days = 14) {
  const all = bills();
  const latest = all.reduce((m, b) => (b.dates.last_action > m ? b.dates.last_action : m), "");
  const cutoff = new Date(Date.parse(latest || new Date().toISOString()) - days * 864e5).toISOString().slice(0, 10);
  // One entry per bill: its most recent move forward (session-end "died" markings are left out).
  const out: { bill: Bill; stage: string; date: string }[] = [];
  for (const b of all) {
    const moves = b.stage_history.filter((h) => h.date >= cutoff && ["passed_one_chamber", "passed_both", "enacted", "vetoed"].includes(h.stage));
    const last = moves.sort((x, y) => x.date.localeCompare(y.date)).at(-1);
    if (last) out.push({ bill: b, stage: last.stage, date: last.date });
  }
  return out.sort((a, b) => b.date.localeCompare(a.date));
}

export const fmtDate = (d: string | null | undefined) =>
  d ? new Date(d + "T12:00:00Z").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" }) : "";

export const plural = (n: number, one: string, many = one + "s") => `${n} ${n === 1 ? one : many}`;

/** The six groups used everywhere a bill's progress is shown (hero squares, legends, badges). */
export type Bucket = "enacted" | "adopted" | "passed" | "advancing" | "pending" | "vetoed" | "dead";
/** Joint and concurrent resolutions (HJR, SCR, HJ, AJR, HJM ...) are adopted, not enacted as statutes. */
export const isResolution = (b: Bill) => b.jurisdiction.level === "state" && /^[A-Z]*(JR|CR|JM|CM|J|JRCA)\s*\d/i.test(b.identifier.replace(/\s+/g, ""));
/** A bill that became law. An adopted resolution is shown as adopted and is not counted as a law. */
export const isLaw = (b: Bill) => b.stage === "enacted" && !isResolution(b);
export const stageLabel = (b: Bill) => (b.stage === "enacted" && isResolution(b) ? "Adopted" : STAGE_LABEL[b.stage]);
export const BUCKETS: { key: Bucket; label: string; note: string }[] = [
  { key: "enacted", label: "Enacted", note: "signed or otherwise became law" },
  { key: "adopted", label: "Resolution adopted", note: "a joint or concurrent resolution adopted by the legislature; not a statute" },
  { key: "passed", label: "Passed the legislature", note: "awaiting the governor" },
  { key: "advancing", label: "Advancing", note: "out of committee or past one chamber" },
  { key: "pending", label: "Pending", note: "introduced, not yet out of committee" },
  { key: "vetoed", label: "Vetoed", note: "" },
  { key: "dead", label: "Died", note: "session ended without passage" },
];
export function bucket(b: Bill): Bucket {
  if (b.stage === "enacted") return isResolution(b) ? "adopted" : "enacted";
  if (b.stage === "passed_both") return "passed";
  if (b.stage === "vetoed") return "vetoed";
  if (b.stage === "dead") return "dead";
  if (b.stage === "passed_one_chamber" || b.cleared_committee) return "advancing";
  return "pending";
}
export const fmtNum = (n: number) => n.toLocaleString("en-US");

/** Topics batched into the broader questions people ask. */
export const TOPIC_GROUPS: { title: string; topics: string[] }[] = [
  { title: "AI-generated content", topics: ["election-deepfakes", "sexual-deepfakes", "disclosure-labeling"] },
  { title: "Decisions about people", topics: ["employment", "consequential-decisions", "health-care", "insurance", "algorithmic-pricing", "facial-recognition"] },
  { title: "Kids and chatbots", topics: ["chatbots-minors"] },
  { title: "Frontier AI safety", topics: ["frontier-models"] },
  { title: "Government and oversight", topics: ["government-use", "task-forces-studies"] },
];

/** AP-style state abbreviations, for dense lists like the "Latest" strip. */
export const AP_STATE: Record<string, string> = {
  AL: "Ala.", AK: "Alaska", AZ: "Ariz.", AR: "Ark.", CA: "Calif.", CO: "Colo.", CT: "Conn.", DE: "Del.", FL: "Fla.", GA: "Ga.",
  HI: "Hawaii", ID: "Idaho", IL: "Ill.", IN: "Ind.", IA: "Iowa", KS: "Kan.", KY: "Ky.", LA: "La.", ME: "Maine", MD: "Md.",
  MA: "Mass.", MI: "Mich.", MN: "Minn.", MS: "Miss.", MO: "Mo.", MT: "Mont.", NE: "Neb.", NV: "Nev.", NH: "N.H.", NJ: "N.J.",
  NM: "N.M.", NY: "N.Y.", NC: "N.C.", ND: "N.D.", OH: "Ohio", OK: "Okla.", OR: "Ore.", PA: "Pa.", RI: "R.I.", SC: "S.C.",
  SD: "S.D.", TN: "Tenn.", TX: "Texas", UT: "Utah", VT: "Vt.", VA: "Va.", WA: "Wash.", WV: "W.Va.", WI: "Wis.", WY: "Wyo.",
};
/** "SB53" -> "SB 53", "A03411" -> "A 3411"; federal identifiers are already spaced ("H.R. 2347"). */
export const fmtId = (b: Bill) => (b.jurisdiction.level === "federal" ? b.identifier : b.identifier.replace(/^([A-Z]+)\s*0*(\d+)/i, "$1 $2"));
/** "Calif. SB 53" or "U.S. H.R. 2347". */
export const billRef = (b: Bill) => `${b.jurisdiction.level === "federal" ? "U.S." : AP_STATE[b.jurisdiction.code] ?? b.jurisdiction.code} ${fmtId(b)}`;

/** Plain-language summaries, written from a bill's text and checked against it (data/summaries.json).
 *  Bills without one show their official title. */
export type Summary = { headline: string; points?: string[]; checked?: string };
let _sums: Record<string, Summary> | null = null;
export const summaries = () => (_sums ??= readJSON<Record<string, Summary>>("summaries.json", {}));
/* Illinois files short titles in capitals with clipped words: "SCH CD-TEACHER EVALUATION-AI".
   capsTitle spells the clips out and sets the case: "School Code: teacher evaluation, AI". */
const CAPS_WORDS: Record<string, string> = {
  CD: "Code", SCH: "School", ED: "education", EDUC: "education", VEH: "Vehicle", CRIM: "Criminal", ELEC: "Election", HUM: "Human",
  RTS: "Rights", COM: "community", COL: "college", GOV: "government", GOVT: "government", INFO: "information", TECH: "technology",
  COMM: "commission", GEN: "generated", BD: "board", PROT: "protection", DOM: "domestic", ORD: "order", REQ: "requirements",
  ENFORCE: "enforcement", ADVERT: "advertising", INTELLIGENC: "intelligence", DEPT: "department", PROC: "procedure",
  ADMIN: "administrative", REG: "regulation", MED: "medical", SVC: "services", SVCS: "services", PUB: "public", EMPLOY: "employment",
};
const CAPS_KEEP = new Set(["AI", "OMA", "DOIT", "OCE", "CMS", "CTA", "ISBE", "DCEO", "WARN", "MPIC", "APA", "PRP", "ASL", "US", "USA", "IT", "BIPA", "DCFS", "IDPH", "HFS", "CPS", "K-12", "P.A."]);
const CAPS_SMALL = new Set(["a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to"]);
function capsTitle(t: string): string {
  // A hyphen between two words starts a new clause, except in compounds like AI-ASSISTED.
  const segs = t.replace(/\s*&\s*/g, " AND ").split(/-(?!(?:ASSISTED|BASED|GENERATED|GEN|DRIVEN|POWERED|ENABLED|MAKING|RELATED)\b)/).map((x) => x.trim()).filter(Boolean);
  const out = segs.map((seg, i) => {
    const named = /\b(CD|RTS|ACT)\b/.test(seg); // "Vehicle Code", "Human Rights", "... Act" keep title case
    return seg.split(/\s+/).map((w, j) => w.split("-").map((part, k) => {
      const bare = part.replace(/^\$/, "");
      if (CAPS_KEEP.has(bare) || /\d/.test(bare)) return bare;
      let x = CAPS_WORDS[bare] ?? bare.toLowerCase();
      if ((named && !(j > 0 && CAPS_SMALL.has(x))) || (i === 0 && j === 0 && k === 0)) x = x.charAt(0).toUpperCase() + x.slice(1);
      return x;
    }).join("-")).join(" ");
  });
  return out[0] + (out.length > 1 ? ": " + out.slice(1).join(", ") : "");
}
const cleanTitle = (t: string) => {
  let s = t.trim().replace(/\.$/, "").replace(/^"(.+?)"[;,]?\s*/, (_, n) => `${n}: `).replace(/:\s*$/, "");
  if (s === s.toUpperCase() && /[A-Z]{4}/.test(s)) s = capsTitle(s);
  // Omnibus titles can run thousands of characters: keep the first clause, or cut at a word.
  if (s.length > 160) {
    const first = s.split(/;\s/)[0];
    s = first.length >= 30 && first.length <= 160 ? first + " …" : s.slice(0, 150).replace(/\s+\S*$/, "") + " …";
  }
  return s;
};
/** The plain-language headline if one was written, else the official title tidied for display. */
export const plainName = (b: Bill) => summaries()[b.id]?.headline ?? cleanTitle(b.title);
/** Short status words for a bill, as in "Signed into law" or "Passed the Senate". */
export function statusWords(b: Bill): string {
  if (b.stage === "enacted") return isResolution(b) ? "Adopted" : "Signed into law";
  if (b.stage === "passed_both") return "Passed the legislature";
  if (b.stage === "passed_one_chamber") return "Passed one chamber";
  if (b.stage === "vetoed") return "Vetoed";
  if (b.stage === "dead") return "Died";
  if (b.stage === "in_committee") return "In committee";
  return "Introduced";
}
/** The date the site's data was built, as "Dec. 10, 2026". */
export function updatedOn(): string {
  // The same Eastern-time day the dateline shows, with the year: "Dec. 10, 2026".
  const st = updatedStamp();
  return st ? `${st.day}, ${st.year}` : "";
}
/** AP-style short date: "Sept. 29, 2025", or "Sept. 29" when year is false. */
export function apDate(d: string | null | undefined, year = true): string {
  if (!d) return "";
  const x = new Date(d + "T12:00:00Z");
  const ap = ["Jan.", "Feb.", "March", "April", "May", "June", "July", "Aug.", "Sept.", "Oct.", "Nov.", "Dec."][x.getUTCMonth()];
  return year ? `${ap} ${x.getUTCDate()}, ${x.getUTCFullYear()}` : `${ap} ${x.getUTCDate()}`;
}

/** Organization names as filed are sometimes all capitals: "PHARMACEUTICAL RESEARCH ... (PhRMA)" reads as "Pharmaceutical Research ... (PhRMA)". */
export function orgName(name: string, oneWord = false): string {
  const core = name.replace(/\(.*?\)/g, "");
  // Mixed case is kept as filed, and so is a single all-capital word, which is nearly always initials (CMS, ACLU-IL);
  // `oneWord` sets one word in title case too (lobbying firm names such as "PRASAM").
  if (core !== core.toUpperCase() || !/[A-Z]{3}/.test(core) || (!oneWord && !/\s/.test(core.trim()))) return name;
  const small = new Set(["and", "of", "for", "the", "in", "on", "to", "a", "an"]);
  return name.replace(/\(.*?\)|[^\s()]+/g, (w, i) => {
    if (w.startsWith("(")) return w;
    if (/^(AI|USA|US|IBM|AARP|AFL-CIO|PAC|LLC|NAACP|SEIU|ACLU|AT&T|PhRMA|II|III|IV|ADP|NAMI|NAMIC|CT|BC|NPD|RXN)[,.]?$/i.test(w) && w === w.toUpperCase()) return w;
    if (/\d/.test(w)) return w;  // "32BJ", "3M"
    const l = w.toLowerCase();
    return i > 0 && small.has(l) ? l : l.charAt(0).toUpperCase() + l.slice(1);
  });
}

/** How far a bill in Congress got: law, passed one chamber, cleared a committee, or still in committee. */
export type FedStep = "enacted" | "chamber" | "committee" | "pending";
export const fedStep = (b: Bill): FedStep =>
  b.stage === "enacted" ? "enacted" : b.stage === "passed_one_chamber" || b.stage === "passed_both" ? "chamber" : b.cleared_committee ? "committee" : "pending";
export const FED_STEPS: { key: FedStep; label: string; bucket: Bucket }[] = [
  { key: "enacted", label: "Became law", bucket: "enacted" },
  { key: "chamber", label: "Passed one chamber", bucket: "advancing" },
  { key: "committee", label: "Cleared a committee", bucket: "advancing" },
  { key: "pending", label: "In committee", bucket: "pending" },
];
const FED_RANK: Record<FedStep, number> = { enacted: 0, chamber: 1, committee: 2, pending: 3 };
/** Furthest along first, then the most lobbied, then the most recent. */
export function byFurthest(a: Bill, b: Bill) {
  return FED_RANK[fedStep(a)] - FED_RANK[fedStep(b)] || (b.signals.lobbying_filings ?? 0) - (a.signals.lobbying_filings ?? 0) || b.dates.last_action.localeCompare(a.dates.last_action);
}
/** The subject shelves for Congress: every topic with federal bills, most bills first, then bills with no listed subject. */
export function federalShelves() {
  const fed = federalBills();
  const shelves = Object.entries(TOPICS)
    .map(([slug, t]) => ({ slug, label: t.label, blurb: "", list: fed.filter((b) => b.topics.includes(slug)) }))
    .filter((s) => s.list.length > 0)
    .sort((a, b) => b.list.length - a.list.length);
  const other = fed.filter((b) => b.topics.length === 0);
  if (other.length) shelves.push({ slug: "other", label: "Other AI bills", blurb: "AI bills in Congress that match none of the subjects above.", list: other });
  return shelves.map((s) => ({ ...s, list: [...s.list].sort(byFurthest) }));
}

/* ---- The banner ("Latest" strip and dateline) ---- */

/** Short words for one move, as in "Signed" or "Passed House". One chamber is the chamber the bill started in. */
export function moveWords(b: Bill, stage: string): string {
  if (stage === "enacted") return isResolution(b) ? "Adopted" : "Signed";
  if (stage === "vetoed") return "Vetoed";
  if (stage === "passed_both") return b.jurisdiction.level === "federal" ? "Passed Congress" : "Passed legislature";
  const id = b.identifier.toUpperCase().replace(/\s+/g, "");
  if (b.jurisdiction.code === "NE") return "Passed a round";
  if (id.startsWith("H")) return "Passed House";
  if (id.startsWith("S")) return "Passed Senate";
  if (id.startsWith("A")) return "Passed Assembly";
  return "Passed a chamber";
}
/** "Illinois" or "Congress"; the short form is the postal code or "U.S.". */
export const placeName = (b: Bill) => (b.jurisdiction.level === "federal" ? "Congress" : STATES[b.jurisdiction.code] ?? b.jurisdiction.code);
export const placeCode = (b: Bill) => (b.jurisdiction.level === "federal" ? "U.S." : b.jurisdiction.code);
/** State bills already filed for the 2027 sessions, newest first. */
export const prefiledBills = () =>
  stateBills().filter((b) => b.id.split("-")[1] === "2027").sort((a, b) => (b.dates.introduced ?? "").localeCompare(a.dates.introduced ?? ""));
/** When the data was last generated, in Eastern time and AP style: { time: "8:59 p.m.", day: "Dec. 10", year: "2026" }. */
export function updatedStamp(): { iso: string; time: string; day: string; year: string } | null {
  const g = summary().generated;
  if (typeof g !== "string") return null;
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit", hour: "numeric", minute: "2-digit", hour12: true })
    .formatToParts(new Date(g)).map((p) => [p.type, p.value]));
  const minute = parts.minute === "00" ? "" : `:${parts.minute}`;
  const time = `${parts.hour}${minute} ${parts.dayPeriod === "AM" ? "a.m." : "p.m."}`;
  return { iso: g, time, day: apDate(`${parts.year}-${parts.month}-${parts.day}`, false), year: parts.year };
}

/** How far a bill got, whatever its status now: 0 filed, 1 out of committee, 2 passed one chamber,
 *  3 passed both chambers (a vetoed bill or an adopted resolution counts here), 4 became law. */
export function furthestStep(b: Bill): number {
  const seen = new Set([b.stage, ...b.stage_history.map((h) => h.stage)]);
  if (seen.has("enacted")) return isResolution(b) ? 3 : 4;
  if (seen.has("passed_both") || seen.has("vetoed")) return 3;
  if (seen.has("passed_one_chamber")) return 2;
  return b.cleared_committee ? 1 : 0;
}

/* ---- News (data/news.json, written nightly by tracker/news.py) ---- */
export type NewsArticle = {
  url: string; title: string; date: string; domain: string; outlet: string; paywall?: boolean;
  bills: string[]; states: string[]; federal: boolean; topics: string[]; story?: string; copies?: number;
};
export type NewsStory = { id: string; lead: string; date: string; articles: string[]; bills: string[] };
/** One entry in a news list: a story (several articles about one event) or a single article. */
export type NewsItem = { date: string; lead: NewsArticle; others: NewsArticle[]; bills: string[]; states: string[]; federal: boolean; topics: string[] };

let _news: { generated?: string; articles: NewsArticle[]; stories: NewsStory[] } | null = null;
export function news() {
  if (!_news) _news = readJSON("news.json", { articles: [] as NewsArticle[], stories: [] as NewsStory[] });
  return _news;
}
export function newsItems(): NewsItem[] {
  const { articles, stories } = news();
  const byUrl = new Map(articles.map((a) => [a.url, a]));
  const items: NewsItem[] = [];
  for (const s of stories) {
    const members = s.articles.map((u) => byUrl.get(u)).filter(Boolean) as NewsArticle[];
    const lead = byUrl.get(s.lead) ?? members[0];
    if (!lead) continue;
    items.push({ date: s.date, lead, others: members.filter((a) => a !== lead), bills: s.bills,
      states: [...new Set(members.flatMap((a) => a.states))].sort(), federal: members.some((a) => a.federal),
      topics: [...new Set(members.flatMap((a) => a.topics))] });
  }
  for (const a of articles) if (!a.story) items.push({ date: a.date, lead: a, others: [], bills: a.bills, states: a.states, federal: a.federal, topics: a.topics });
  return items.sort((x, y) => y.date.localeCompare(x.date) || y.others.length - x.others.length);
}
/** Articles that name this bill (the only ones a bill page shows). */
export const newsForBill = (id: string) => news().articles.filter((a) => a.bills.includes(id)).sort((a, b) => b.date.localeCompare(a.date));
export const billById = (id: string) => bills().find((b) => b.id === id);

/* ---- What kind of AI laws a state has (the home map) ---- */
// A law counts toward a subject only when the tagger filed it there AND its title or summary names the subject.
// Tags alone also catch bills that mention a subject in passing (a transparency act that mentions elections).
const AI_WORDS = /(artificial intelligence|\bAI\b|automated|algorithm|machine learning|generative|synthetic|deep ?fake|digitally (?:altered|fabricated|created|manipulated)|computer-generated|visual representation|chatbot|model)/i;
const FRONTIER = /frontier (?:AI |artificial intelligence )?model|foundation model|large developer|developers? of (?:frontier|artificial intelligence|AI) models|catastrophic risk/i;
const DECISIONS = /automated decision|algorithmic discrimination|consequential decision|high[- ]risk (?:AI|artificial intelligence)/i;
export const MAP_SUBJECTS: { key: string; label: string; noun: string; words: RegExp; tagged: boolean; note: string }[] = [
  { key: "chatbots-minors", label: "Chatbots", noun: "chatbots", words: /chatbot|companion|conversational/i, tagged: true, note: "Rules for companion and customer-service chatbots, often with protections for minors" },
  { key: "election-deepfakes", label: "Election deepfakes", noun: "election deepfakes", words: /election|political|campaign|candidate|ballot|voter/i, tagged: true, note: "AI-made media in political ads and elections" },
  { key: "sexual-deepfakes", label: "Sexual deepfakes", noun: "sexual deepfakes", words: /sexual|intimate|nude|explicit|obscene|porn|invasions? of privacy|computer-generated images|images of (?:another|an identifiable) person|power-based violence/i, tagged: true, note: "Fake sexual images and videos of real people" },
  { key: "health-care", label: "Health care", noun: "AI in health care", words: /health|medical|patient|therap|prior authorization|utilization review|clinical|hospital/i, tagged: true, note: "AI in care, therapy and insurance decisions about care" },
  { key: "employment", label: "Hiring and work", noun: "AI in hiring and work", words: /employ|hiring|workplace|worker|applicant|\bjobs?\b/i, tagged: true, note: "AI that screens, hires or manages workers" },
  { key: "government-use", label: "Government use", noun: "government use of AI", words: /state agenc|government|public entit|public bod|agency|procurement|state employees/i, tagged: true, note: "How state agencies may buy and use AI" },
  { key: "frontier-models", label: "Frontier models", noun: "frontier AI models", words: FRONTIER, tagged: false, note: "Safety plans and incident reports from the biggest AI developers" },
];
const lawText = (b: Bill) => [b.title, b.summary?.text ?? "", summaries()[b.id]?.headline ?? ""].join(" ");
/** Does this tier-1 bill deal with the map subject, by both its tag and its own words? */
export function onSubject(b: Bill, key: string): boolean {
  const s = MAP_SUBJECTS.find((x) => x.key === key);
  if (!s || b.tier !== 1) return false;
  const t = lawText(b);
  return s.words.test(t) && AI_WORDS.test(t) && (!s.tagged || b.topics.includes(key));
}
/** Rules for AI itself: the biggest developers (frontier models) or AI that makes high-stakes decisions about people. */
export const broadRules = (b: Bill) => b.tier === 1 && (FRONTIER.test(lawText(b)) || DECISIONS.test(lawText(b))) && AI_WORDS.test(lawText(b));
