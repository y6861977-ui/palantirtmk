import { readFileSync } from "node:fs";
import type { Plugin } from "vite";
import { PRODUCT_MARK, PRODUCT_NAME } from "./src/branding";

type MarkOptions = {
  /** "full" has no transparent corners, "none" is a white glyph only. */
  background?: "rounded" | "full" | "none";
  /** Part of the 32×32 drawing to show, larger values leave a margin. */
  viewBox?: string;
};

/** The product mark as an SVG, also the source of scripts/make-icons.mjs. */
export function productMark({
  background = "rounded",
  viewBox = PRODUCT_MARK.viewBox,
}: MarkOptions = {}): string {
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
  const shape =
    background == "full"
      ? { ...PRODUCT_MARK.background, rx: 0 }
      : PRODUCT_MARK.background;
  const rect =
    background == "none"
      ? ""
      : `<rect ${attributes(shape)} fill="${token("selected")}"/>`;
  const stroke = background == "none" ? "#fff" : token("selected-foreground");
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${viewBox}">${rect}<g fill="none" stroke="${stroke}" stroke-width="${PRODUCT_MARK.strokeWidth}" stroke-linecap="${PRODUCT_MARK.strokeLinecap}"><path d="${PRODUCT_MARK.path}"/><circle ${attributes(PRODUCT_MARK.lens)}/></g></svg>`;
}

export function productBuild(): Plugin {
  let base = "/";
  return {
    name: "product-identity",
    configResolved(config) {
      base = config.base;
    },
    transformIndexHtml(html) {
      // the mark is no public file, so Vite does not add the base to its link
      return html
        .replaceAll("__PRODUCT_NAME__", PRODUCT_NAME)
        .replaceAll(
          'href="/product-mark.svg"',
          `href="${base}product-mark.svg"`,
        );
    },
    generateBundle(_, bundle) {
      this.emitFile({
        type: "asset",
        fileName: "product-mark.svg",
        source: productMark(),
      });

      // the pages link the manifest, so Vite has put it among the assets
      const manifests = Object.values(bundle).filter(
        (file) =>
          file.type == "asset" && file.fileName.endsWith(".webmanifest"),
      );
      if (manifests.length != 1) {
        this.error(`Expected one web manifest, found ${manifests.length}`);
      }
      for (const file of manifests) {
        if (file.type == "asset") {
          file.source = file.source
            .toString()
            .replaceAll("__PRODUCT_NAME__", PRODUCT_NAME)
            .replaceAll("/BASE_PATH/", base);
        }
      }
    },
  };
}
