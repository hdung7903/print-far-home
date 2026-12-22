// Renders public/icons/*.png from the favicon glyph with headless Chromium.
// Usage: PW_MODULE=/path/to/node_modules/playwright node scripts/gen-icons.mjs
// (sharp is not a dependency; the PNGs are committed, so this only needs re-running if the logo changes.)
import { createRequire } from "node:module";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE ?? "playwright");
const out = resolve(dirname(fileURLToPath(import.meta.url)), "../public/icons");
mkdirSync(out, { recursive: true });

const glyph = (scale, offset) => `<g transform="translate(${offset} ${offset}) scale(${scale})" fill="none" stroke="#F7F6F2" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9V2h12v7"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></g>`;
const dot = (s, o) => `<circle cx="${o + 12.6 * s}" cy="${o + 6.8 * s}" r="${0.9 * s}" fill="#C2410C"/>`;
const svg = (rx, scale) => {
  const off = (24 - 24 * scale) / 2;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="100%" height="100%"><rect width="24" height="24" rx="${rx}" fill="#1B1A17"/>${glyph(scale, off)}${dot(scale, off)}</svg>`;
};
const jobs = [
  ["icon-192.png", 192, svg(5, 0.6)],
  ["icon-512.png", 512, svg(5, 0.6)],
  ["icon-maskable-512.png", 512, svg(0, 0.46)], // safe zone: glyph inside the central 60%
  ["apple-touch-icon.png", 180, svg(0, 0.56)],
];
const browser = await chromium.launch();
for (const [name, size, markup] of jobs) {
  const page = await browser.newPage({ viewport: { width: size, height: size } });
  await page.setContent(`<body style="margin:0;background:transparent">${markup}</body>`);
  await page.screenshot({ path: `${out}/${name}`, omitBackground: true });
  await page.close();
}
await browser.close();
console.log("icons written to", out);
