/**
 * Turkmen interface tests -- MEDIUM tier.
 *
 * The language is hidden until the product owner approves the text, so it must
 * stay out of the menu and still open by address. Also covers the parts that
 * date-fns and some browsers lack for Turkmen: dates and plural rules.
 */

import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { formatDistance } from "date-fns";
import { format } from "date-fns/format";
import { hiddenLanguageKeys, supportedLanguageKeys } from "../../src/lib/const";
import { tk } from "../../src/lib/date-locale/tk";
import { test, expect } from "../fixtures/frigate-test";

const LOCALES_DIR = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../../public/locales",
);

type Texts = { [key: string]: string | Texts };

function flatten(texts: Texts, prefix = ""): [string, string][] {
  return Object.entries(texts).flatMap(([key, value]) =>
    typeof value === "string"
      ? [[prefix + key, value] as [string, string]]
      : flatten(value, `${prefix}${key}.`),
  );
}

function readTexts(language: string, file: string): Map<string, string> {
  return new Map(
    flatten(
      JSON.parse(readFileSync(join(LOCALES_DIR, language, file), "utf8")),
    ),
  );
}

const placeholders = (text: string) =>
  (text.match(/\{\{.*?\}\}|<\/?\w+ ?\/?>/g) ?? []).sort();

test.describe("Turkmen interface @medium @mobile", () => {
  test("opens by address, stays after a reload and can be left", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await frigateApp.goto("/review?language=tk&severity=detection");

    await expect(page.locator("html")).toHaveAttribute("lang", "tk");
    await expect(page).toHaveTitle("Wakalar - Palantirmk");
    await expect(page).not.toHaveURL(/language=/);

    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", "tk");

    await page.evaluate(() =>
      localStorage.setItem("frigate-ui-language", "en"),
    );
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
  });

  test("ignores an unknown language in the address", async ({ frigateApp }) => {
    await frigateApp.goto("/?language=xx");
    await expect(frigateApp.page.locator("html")).toHaveAttribute("lang", "en");
  });

  test("texts that are not translated fall back to Russian", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    // drop a text that is on the screen
    await page.route("**/locales/tk/views/exports.json*", (route) =>
      route.fulfill({ json: {} }),
    );
    await frigateApp.goto("/export?language=tk");
    const russian = readTexts("ru", "views/exports.json");
    await expect(page.getByPlaceholder(russian.get("search")!)).toBeVisible();
  });
});

test.describe("Turkmen before approval @medium", () => {
  test.use({ locale: "tk-TM" });

  test("is not in the language menu and is not picked from the browser", async ({
    frigateApp,
  }) => {
    // the menu lists exactly these keys
    expect(supportedLanguageKeys).not.toContain("tk");
    expect(hiddenLanguageKeys).toContain("tk");

    await frigateApp.goto("/");
    await expect(frigateApp.page.locator("html")).toHaveAttribute("lang", "en");
  });
});

test.describe("Turkmen plural forms @medium", () => {
  test.use({ locale: "ru-RU" });

  test("do not depend on the browser knowing Turkmen", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "The status bar is desktop-only");
    const { page } = frigateApp;
    await page.addInitScript(() => {
      const Original = Intl.PluralRules;
      // what a browser without Turkmen data does: it takes its own language
      Intl.PluralRules = new Proxy(Original, {
        construct: (target, [locale, options]) =>
          new target(locale === "tk" ? "ru" : locale, options),
      });
    });
    await frigateApp.goto("/export?language=tk");
    await expect(page.locator("html")).toHaveAttribute("lang", "tk");
    // the number is one that takes "few" in Russian
    await expect(page.getByText(/^[2-4] ulgam habarnamasy$/)).toBeVisible();
  });
});

test.describe("Turkmen texts and dates @medium", () => {
  test("placeholders and tags match the English texts", () => {
    const files = readdirSync(join(LOCALES_DIR, "tk"), { recursive: true })
      .map(String)
      .filter((file) => file.endsWith(".json"));
    expect(files).toHaveLength(
      readdirSync(join(LOCALES_DIR, "en"), { recursive: true })
        .map(String)
        .filter((file) => file.endsWith(".json")).length,
    );

    const different = files.flatMap((file) => {
      const english = readTexts("en", file);
      return [...readTexts("tk", file)]
        .filter(([key, text]) => {
          const source = english.get(key);
          return (
            source !== undefined &&
            placeholders(source).join() !== placeholders(text).join()
          );
        })
        .map(([key]) => `${file}: ${key}`);
    });
    expect(different).toEqual([]);
  });

  test("dates use Turkmen names", () => {
    const date = new Date(2026, 11, 29, 15, 5);
    const inTurkmen = (pattern: string) =>
      format(date, pattern, { locale: tk });

    expect(inTurkmen("PPPP")).toBe("29 dekabr 2026, sişenbe");
    expect(inTurkmen("d MMM yyyy, HH:mm")).toBe("29 dek 2026, 15:05");
    expect(inTurkmen("LLLL yyyy")).toBe("Dekabr 2026");
    expect(inTurkmen("cccccc")).toBe("Sb");
    expect(
      formatDistance(new Date(2026, 11, 26, 15, 5), date, {
        locale: tk,
        addSuffix: true,
      }),
    ).toBe("3 gün öň");
  });
});
