import type { APIRoute } from "astro";
import { stateBills, bucket, BUCKETS } from "../lib/data";

// Same order as the squares on the home page: [id, "CA SB 53", title].
export const GET: APIRoute = () => {
  const order = BUCKETS.map((b) => b.key);
  const rows = [...stateBills()]
    .sort((a, b) => order.indexOf(bucket(a)) - order.indexOf(bucket(b)) || a.dates.introduced.localeCompare(b.dates.introduced))
    .map((b) => [b.id, `${b.jurisdiction.code} ${b.identifier}`, b.title.length > 110 ? b.title.slice(0, 107) + "…" : b.title]);
  return new Response(JSON.stringify(rows), { headers: { "content-type": "application/json" } });
};
