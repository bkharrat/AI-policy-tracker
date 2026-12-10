import { defineConfig } from "astro/config";

// Two homes while the site moves:
// - Cloudflare (Workers Builds sets WORKERS_CI=1): served from the root of its own domain.
//   SITE_URL is the public address, set in the build's variables; without it no canonical link is written.
// - GitHub Pages: served under /AI-policy-tracker on bkharrat.github.io.
const onCloudflare = process.env.WORKERS_CI === "1" || process.env.CF_PAGES === "1";
export default defineConfig({
  site: process.env.SITE_URL || (onCloudflare ? undefined : "https://bkharrat.github.io"),
  base: process.env.SITE_BASE || (onCloudflare ? "/" : "/AI-policy-tracker"),
  trailingSlash: "ignore",
  build: { format: "directory" },
});
