import { readFileSync } from "node:fs";
import type { Plugin } from "vite";
import { PRODUCT_MARK_PATH, PRODUCT_NAME } from "./src/branding";

export function productBuild(): Plugin {
  const theme = readFileSync(
    new URL("./themes/theme-default.css", import.meta.url),
    "utf8",
  ).split(".dark")[0];
  const token = (name: string) => {
    const values = [...theme.matchAll(new RegExp(`--${name}: ([^;]+);`, "g"))];
    return `hsl(${values.at(-1)![1]})`;
  };
  const mark = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="${token("selected")}"/><g fill="none" stroke="${token("selected-foreground")}" stroke-width="2.2" stroke-linecap="round"><path d="${PRODUCT_MARK_PATH}"/><circle cx="16" cy="16" r="3.6"/></g></svg>`;
  let base = "/";
  return {
    name: "product-identity",
    configResolved(config) {
      base = config.base;
    },
    transformIndexHtml(html) {
      return html.replaceAll("__PRODUCT_NAME__", PRODUCT_NAME);
    },
    generateBundle() {
      this.emitFile({
        type: "asset",
        fileName: "product-mark.svg",
        source: mark,
      });
      this.emitFile({
        type: "asset",
        fileName: "site.webmanifest",
        source: JSON.stringify({
          name: PRODUCT_NAME,
          short_name: PRODUCT_NAME,
          start_url: base,
          display: "standalone",
          icons: [
            {
              src: `${base}product-mark.svg`,
              sizes: "any",
              type: "image/svg+xml",
              purpose: "any maskable",
            },
          ],
        }),
      });
    },
  };
}
