import { readFileSync } from "node:fs";
import type { Plugin } from "vite";
import { PRODUCT_MARK, PRODUCT_NAME } from "./src/branding";

export function productBuild(): Plugin {
  const theme = readFileSync(
    new URL("./themes/theme-default.css", import.meta.url),
    "utf8",
  ).split(".dark")[0];
  const token = (name: string) => {
    const values = [...theme.matchAll(new RegExp(`--${name}: ([^;]+);`, "g"))];
    return `hsl(${values.at(-1)![1]})`;
  };
  const attributes = (values: Record<string, number>) =>
    Object.entries(values)
      .map(([key, value]) => `${key}="${value}"`)
      .join(" ");
  const mark = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${PRODUCT_MARK.viewBox}"><rect ${attributes(PRODUCT_MARK.background)} fill="${token("selected")}"/><g fill="none" stroke="${token("selected-foreground")}" stroke-width="${PRODUCT_MARK.strokeWidth}" stroke-linecap="${PRODUCT_MARK.strokeLinecap}"><path d="${PRODUCT_MARK.path}"/><circle ${attributes(PRODUCT_MARK.lens)}/></g></svg>`;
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
