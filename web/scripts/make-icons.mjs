// Draws every raster icon from the product mark in src/branding.ts.
// Run `node scripts/make-icons.mjs` after the mark or its colors change.
import { writeFileSync } from "node:fs";
import { chromium } from "@playwright/test";
import { runnerImport } from "vite";

const root = new URL("../", import.meta.url);
const { module } = await runnerImport("./product-build.ts", {
  root: new URL(".", root).pathname.replace(/^\/(\w:)/, "$1"),
  configFile: false,
  logLevel: "error",
});
const { productMark } = module;

const rounded = productMark();
// Android and the launcher expect some air around an icon that is not masked
const spaced = productMark({ viewBox: "-2 -2 36 36" });
// the glyph lies within the middle 80 %, the part no launcher mask cuts off
const full = productMark({ background: "full" });
// Android uses only the transparency of the small status bar icon
const badge = productMark({ background: "none", viewBox: "5 5 22 22" });

const browser = await chromium.launch();
const page = await browser.newPage();

async function draw(
  svg,
  width,
  height = width,
  mark = Math.min(width, height),
) {
  await page.setViewportSize({ width, height });
  await page.setContent(
    `<style>html,body{margin:0;height:100%}body{display:grid;place-items:center}svg{display:block;width:${mark}px;height:${mark}px}</style>${svg}`,
  );
  return page.screenshot({ omitBackground: svg != full });
}

/** An ICO file that holds the pictures as PNG. */
function ico(images) {
  const header = Buffer.alloc(6 + 16 * images.length);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(images.length, 4);
  let offset = header.length;
  images.forEach(({ size, png }, index) => {
    const entry = 6 + 16 * index;
    header.writeUInt8(size, entry);
    header.writeUInt8(size, entry + 1);
    header.writeUInt16LE(1, entry + 4);
    header.writeUInt16LE(32, entry + 6);
    header.writeUInt32LE(png.length, entry + 8);
    header.writeUInt32LE(offset, entry + 12);
    offset += png.length;
  });
  return Buffer.concat([header, ...images.map(({ png }) => png)]);
}

const save = (path, content) => writeFileSync(new URL(path, root), content);

const touch = await draw(full, 180);
const small = [];
for (const size of [16, 32, 48]) {
  small.push({ size, png: await draw(rounded, size) });
}

const branding = "images/branding";
save(`${branding}/apple-touch-icon.png`, touch);
save(`${branding}/favicon-16x16.png`, small[0].png);
save(`${branding}/favicon-32x32.png`, small[1].png);
save(`${branding}/favicon.ico`, ico(small));
save(`${branding}/favicon.png`, await draw(rounded, 775, 888));
save(
  `${branding}/favicon.svg`,
  `${rounded.replace("<svg ", '<svg width="888" height="888" ')}\n`,
);
save(`${branding}/mstile-150x150.png`, await draw(rounded, 270, 270, 126));

const images = "public/images";
save(`${images}/android-chrome-192x192.png`, await draw(spaced, 192));
save(`${images}/android-chrome-512x512.png`, await draw(spaced, 512));
save(`${images}/apple-touch-icon.png`, touch);
save(`${images}/maskable-icon.png`, touch);
save(`${images}/maskable-badge.png`, await draw(badge, 96));

await browser.close();
