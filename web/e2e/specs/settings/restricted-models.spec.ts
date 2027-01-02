/**
 * Refusal of the model license policy -- MEDIUM tier.
 *
 * The backend names the refused features and adds an English text. The settings
 * pages must show the reason in the user's language instead of that text.
 */

import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect } from "../../fixtures/frigate-test";
import type { Page } from "@playwright/test";
import { configFactory } from "../../fixtures/mock-data/config";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

const SERVER_TEXT = "English text of the server";

async function saveRefused(page: Page, language: string, features: string[]) {
  const search = { enabled: true, model: "jinav1" };
  const config = configFactory({ semantic_search: search });

  await page.addInitScript(
    (value) => localStorage.setItem("frigate-ui-language", value),
    language,
  );
  await page.route("**/api/config/schema.json", (route) =>
    route.fulfill({ json: CONFIG_SCHEMA }),
  );
  await page.route("**/api/config", (route) => route.fulfill({ json: config }));
  await page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({ json: { semantic_search: search } }),
  );
  await page.route("**/api/config/set", (route) =>
    route.fulfill({
      status: 400,
      json: {
        success: false,
        message: SERVER_TEXT,
        restricted_features: features,
      },
    }),
  );
}

async function chooseModelAndSave(page: Page, save: string) {
  await page.getByRole("combobox").filter({ hasText: "jinav1" }).click();
  await page.getByRole("option", { name: "jinav2" }).click();
  await page.getByRole("button", { name: save, exact: true }).click();
}

test.describe("model license refusal @medium @mobile", () => {
  test("is shown in the user's language", async ({ frigateApp }) => {
    await saveRefused(frigateApp.page, "ru", ["semantic_search"]);
    await frigateApp.goto("/settings?page=integrationSemanticSearch");

    await chooseModelAndSave(frigateApp.page, "Сохранить");

    await expect(
      frigateApp.page.getByText(
        /Нельзя включить: умный поиск с моделью jinav2\./,
      ),
    ).toBeVisible();
    await expect(frigateApp.page.getByText(SERVER_TEXT)).toBeHidden();
  });

  test("falls back to the server's text for an unknown feature", async ({
    frigateApp,
  }) => {
    await saveRefused(frigateApp.page, "en", ["something_new"]);
    await frigateApp.goto("/settings?page=integrationSemanticSearch");

    await chooseModelAndSave(frigateApp.page, "Save");

    await expect(frigateApp.page.getByText(SERVER_TEXT)).toBeVisible();
  });
});
