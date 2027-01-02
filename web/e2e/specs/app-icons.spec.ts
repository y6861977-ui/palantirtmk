/**
 * Icons and the web manifest of the installed app -- LOW tier.
 */

import { test, expect } from "../fixtures/frigate-test";

test.describe("App icons @low @mobile", () => {
  for (const start of ["/", "/login.html"]) {
    test(`${start} links a manifest with our name and real icons`, async ({
      frigateApp,
    }) => {
      const { page } = frigateApp;
      const html = await (await page.request.get(start)).text();
      const link = (rel: string) => {
        const tag = html.match(new RegExp(`<link[^>]*rel="${rel}"[^>]*>`))![0];
        return tag.match(/href="([^"]+)"/)![1];
      };

      const response = await page.request.get(link("manifest"));
      const manifest = await response.json();
      expect(manifest.name).toBe("Palantirmk");
      expect(manifest.short_name).toBe("Palantirmk");

      const icons = [
        ...manifest.icons,
        { src: link("icon"), sizes: "any" },
        { src: link("apple-touch-icon"), sizes: "180x180" },
        { src: "/images/maskable-icon.png", sizes: "180x180" },
        { src: "/images/maskable-badge.png", sizes: "96x96" },
      ];
      await frigateApp.goto("/");
      for (const { src, sizes } of icons) {
        const size = await page.evaluate(async (url) => {
          const image = new Image();
          image.src = url;
          await image.decode();
          return `${image.naturalWidth}x${image.naturalHeight}`;
        }, src);
        if (sizes != "any") {
          expect(size, src).toBe(sizes);
        }
      }
    });
  }

  test("launcher masks cut no transparent corner", async ({ frigateApp }) => {
    const { page } = frigateApp;
    await frigateApp.goto("/");
    const corner = (url: string) =>
      page.evaluate(async (src) => {
        const image = new Image();
        image.src = src;
        await image.decode();
        const canvas = document.createElement("canvas");
        canvas.width = image.naturalWidth;
        canvas.height = image.naturalHeight;
        const context = canvas.getContext("2d")!;
        context.drawImage(image, 0, 0);
        return context.getImageData(0, 0, 1, 1).data[3];
      }, url);
    expect(await corner("/images/maskable-icon.png")).toBe(255);
    // Android paints the badge by its transparency alone
    expect(await corner("/images/maskable-badge.png")).toBe(0);
  });
});
