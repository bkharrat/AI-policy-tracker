// The search box on /lobbying/ reads this file the first time a visitor focuses or types in it.
// Short keys and no long text, so the file stays small. Every figure comes from the same records the pages show.
import { orgs, bills, url, orgName, billRef, plainName } from "../../lib/data";
import { sideCounts, billSides, firms } from "../../lib/stance";

const cut = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1).replace(/\s+\S*$/, "") + "…" : s);

export function GET() {
  const all = orgs();
  // Organizations: [name, slug, AI-focused state bills it took a side on, federal AI-quarter spend, 1 if it has any state record], most active first.
  const o = all
    .map((x) => { const c = sideCounts(x); return { x, n: c.sup + c.opp }; })
    .sort((a, b) => b.n - a.n || b.x.rank_spend - a.x.rank_spend || a.x.name.localeCompare(b.x.name))
    .map(({ x, n }) => [orgName(x.name), x.slug, n, Math.round(x.federal?.ai_spend ?? 0), x.state_count ? 1 : 0]);
  // Lobbying firms: [name, slug, AI clients]
  const f = firms().map((x) => [x.name, x.slug, x.clients.length]);
  // Bills: state bills with sides as [id, reference, name, for, against];
  // federal AI bills (main subject AI) that organizations named in reports as [id, reference, name, organizations naming it, -1].
  const naming = new Map<string, number>();
  for (const x of all) for (const b of x.federal?.bills ?? []) naming.set(b.id, (naming.get(b.id) ?? 0) + 1);
  const b: (string | number)[][] = [];
  for (const bill of bills()) {
    if (bill.jurisdiction.level === "federal") {
      if (bill.tier === 1 && naming.get(bill.id)) b.push([bill.id, billRef(bill), cut(plainName(bill), 90), naming.get(bill.id)!, -1]);
    } else {
      const s = billSides(bill.id);
      if (s.pro.length + s.con.length) b.push([bill.id, billRef(bill), cut(plainName(bill), 90), s.pro.length, s.con.length]);
    }
  }
  const weight = (r: (string | number)[]) => (r[3] as number) + (r[4] === -1 ? 0 : (r[4] as number));
  b.sort((p, q) => weight(q) - weight(p));
  const base = url("").replace(/\/$/, "");
  return new Response(JSON.stringify({ u: base, o, f, b }), { headers: { "Content-Type": "application/json" } });
}
