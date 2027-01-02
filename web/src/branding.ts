/** Product identity shared by the interface and the installable app build. */
export const PRODUCT_NAME = "Palantirmk";
export const PRODUCT_MARK = {
  viewBox: "0 0 32 32",
  background: { width: 32, height: 32, rx: 8 },
  lens: { cx: 16, cy: 16, r: 3.6 },
  path: "M8 13V10a2 2 0 0 1 2-2h3M19 8h3a2 2 0 0 1 2 2v3M24 19v3a2 2 0 0 1-2 2h-3M13 24h-3a2 2 0 0 1-2-2v-3",
  strokeWidth: 2.2,
  strokeLinecap: "round",
} as const;

// Transform translation templates before interpolation, so camera names,
// usernames and diagnostic messages supplied by the server stay untouched.
export function brandTranslations(value: unknown): unknown {
  if (typeof value === "string")
    return value
      .replace(/\bFrigate\+/g, "$t(common:product.modelService)")
      .replace(/\bFrigate\b/g, PRODUCT_NAME);
  if (Array.isArray(value)) return value.map(brandTranslations);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value).map(([key, text]) => [
        key,
        brandTranslations(text),
      ]),
    );
  }
  return value;
}

export function isUpstreamLink(href: string | undefined): boolean {
  if (!href) return false;
  return /(?:docs\.frigate(?:-cn)?\.video|(?:www\.)?frigate\.video|github\.com\/blakeblackshear\/frigate|discord\.(?:gg|com))/i.test(
    href,
  );
}
