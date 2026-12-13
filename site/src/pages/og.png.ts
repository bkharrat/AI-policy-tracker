// The share card: the image a link to the site shows when someone posts it. Drawn at build time
// from the same numbers as the home page, so every nightly update redraws it.
import type { APIRoute } from "astro";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import satori from "satori";
import { Resvg } from "@resvg/resvg-js";
import { stateBills, isLaw, fmtNum, furthestStep, updatedOn } from "../lib/data";

const W = 1200;
const H = 630;
const INK = "#121212", LAW = "#1f4fa3", TRACK = "#eeebe5", BAR = "#b9b2a7", MUTED = "#444444";

// Satori reads WOFF but not WOFF2 or variable fonts, so the card uses the static files.
const font = (pkg: string, file: string) => readFileSync(join(process.cwd(), "node_modules/@fontsource", pkg, "files", file));
const FONTS = [
  { name: "Caslon Display", data: font("libre-caslon-display", "libre-caslon-display-latin-400-normal.woff"), weight: 400 as const },
  { name: "Caslon Text", data: font("libre-caslon-text", "libre-caslon-text-latin-700-normal.woff"), weight: 700 as const },
  { name: "Plex", data: font("ibm-plex-sans", "ibm-plex-sans-latin-500-normal.woff"), weight: 500 as const },
];

type Node = { type: string; props: Record<string, unknown> };
const h = (style: Record<string, unknown>, ...children: (Node | string)[]): Node =>
  ({ type: "div", props: { style: { display: "flex", ...style }, children } });

// The site's mark: the "how far bills got" bars, on a 32-unit grid.
function mark(px: number): Node {
  const k = px / 32;
  const bar = (i: number, w: number, color: string) => [
    h({ position: "absolute", left: 4 * k, top: (4 + i * 6) * k, width: 26 * k, height: 4 * k, background: TRACK }),
    h({ position: "absolute", left: 4 * k, top: (4 + i * 6) * k, width: w * k, height: 4 * k, background: color }),
  ];
  return h({ position: "relative", width: px, height: px },
    ...[[26, INK], [18, INK], [12, INK], [8, LAW]].flatMap(([w, c], i) => bar(i, w as number, c as string)));
}

function cardTree(): Node {
  const sb = stateBills();
  const laws = sb.filter(isLaw).length;
  const labels = ["Filed", "Got out of committee", "Passed one chamber", "Passed both chambers", "Became law"];
  const steps = labels.map((label, i) => ({ label, n: sb.filter((b) => furthestStep(b) >= i).length }));
  const top = steps[0].n || 1;
  const updated = updatedOn();

  const row = ({ label, n }: { label: string; n: number }, i: number) => {
    const last = i === steps.length - 1;
    return h({ alignItems: "center", gap: 14 },
      h({ flexDirection: "column", flexGrow: 1 },
        h({ fontFamily: "Plex", fontSize: 19, color: last ? LAW : MUTED, marginBottom: 6 }, label),
        h({ height: 16, background: TRACK },
          h({ height: 16, width: `${((n / top) * 100).toFixed(1)}%`, background: last ? LAW : BAR }))),
      h({ width: 74, justifyContent: "flex-end", fontFamily: "Caslon Text", fontWeight: 700, fontSize: 24, color: last ? LAW : INK }, fmtNum(n)));
  };

  const lines = ["States have taken up", `${fmtNum(sb.length)} AI bills since`, "January 2025.", `${fmtNum(laws)} are law.`];
  return h({ width: W, height: H, background: "#ffffff", color: INK, position: "relative" },
    h({ position: "absolute", left: 64, top: 54, alignItems: "center", gap: 14, fontFamily: "Caslon Display", fontSize: 34 },
      mark(38), "AI Policy Tracker"),
    h({ position: "absolute", left: 64, top: 150, width: 640, flexDirection: "column", fontFamily: "Caslon Display", fontSize: 64, lineHeight: 1.08 },
      ...lines.map((l) => h({}, l))),
    h({ position: "absolute", left: 760, top: 160, width: W - 760 - 64, flexDirection: "column", gap: 17 }, ...steps.map(row)),
    h({ position: "absolute", left: 64, bottom: 44, width: W - 128, borderTop: `2px solid ${INK}`, paddingTop: 16,
        justifyContent: "space-between", fontFamily: "Plex", fontSize: 22, color: MUTED },
      h({}, "trackaipolicy.com"), h({}, updated ? `Updated ${updated}` : "")));
}

export const GET: APIRoute = async () => {
  const svg = await satori(cardTree() as never, { width: W, height: H, fonts: FONTS });
  const png = new Resvg(svg, { fitTo: { mode: "width", value: W } }).render().asPng();
  return new Response(png, { headers: { "Content-Type": "image/png" } });
};
