// Writes dist/_redirects: organization pages whose address changed (data/org_redirects.json, kept by tracker/orgs.py).
// Cloudflare reads the file from the site's root and allows 2,000 fixed rules.
import fs from "node:fs";
const LIMIT = 2000;
const moves = fs.existsSync("../data/org_redirects.json") ? Object.entries(JSON.parse(fs.readFileSync("../data/org_redirects.json", "utf8"))) : [];
const good = moves.filter(([a, b]) => !fs.existsSync(`dist/lobbying/${a}/index.html`) && fs.existsSync(`dist/lobbying/${b}/index.html`));
const lines = [...good.map(([a, b]) => `/lobbying/${a}/ /lobbying/${b}/ 301`), ...good.map(([a, b]) => `/lobbying/${a} /lobbying/${b}/ 301`)].slice(0, LIMIT);
fs.writeFileSync("dist/_redirects", lines.join("\n") + "\n");
console.log(`dist/_redirects: ${lines.length} rules for ${good.length} moved organization pages.`);
