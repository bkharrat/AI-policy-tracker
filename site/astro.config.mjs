import { defineConfig } from "astro/config";

// GitHub Pages project site. If a custom domain is added later, set SITE_BASE="/".
export default defineConfig({
  site: process.env.SITE_URL || "https://bkharrat.github.io",
  base: process.env.SITE_BASE || "/AI-policy-tracker",
  trailingSlash: "ignore",
  build: { format: "directory" },
});
