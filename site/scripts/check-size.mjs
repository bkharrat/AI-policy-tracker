// Cloudflare's free plan serves at most 20,000 files per site. Warn well before that.
import { readdirSync, statSync } from "node:fs";
import { join } from "node:path";
let files = 0;
const walk = (d) => { for (const n of readdirSync(d)) { const p = join(d, n); statSync(p).isDirectory() ? walk(p) : files++; } };
walk("dist");
const LIMIT = 20000;
console.log(`dist holds ${files} files (Cloudflare free plan limit: ${LIMIT}).`);
if (files > LIMIT) { console.error("Too many files for Cloudflare's free plan; the deploy would fail."); process.exit(1); }
if (files > 18000) console.warn("Warning: within 2,000 files of Cloudflare's limit. Consider leaving organization pages out of the search index.");
