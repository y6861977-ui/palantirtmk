import { test, expect } from "../fixtures/frigate-test";
import { adminProfile, viewerProfile } from "../fixtures/mock-data/profile";
import type { Page } from "@playwright/test";

async function models(page: Page, state: string) {
  await page.routeWebSocket("**/ws", (ws) => {
    const send = (topic: string, payload: unknown) =>
      ws.send(JSON.stringify({ topic, payload }));
    ws.onMessage((raw) => {
      const { topic } = JSON.parse(raw.toString());
      if (topic === "modelState")
        send(
          "model_state",
          JSON.stringify(
            state === "empty"
              ? {}
              : {
                  "jinaai/jina-clip-v1-text_model_fp16.onnx": state,
                  "jinaai/jina-clip-v1-tokenizer": state,
                  "jinaai/jina-clip-v1-vision_model_quantized.onnx": state,
                  "jinaai/jina-clip-v1-preprocessor_config.json": state,
                },
          ),
        );
      if (topic === "embeddingsReindexProgress")
        send("embeddings_reindex_progress", "null");
      if (topic === "jobState") send("job_state", "{}");
    });
  });
}

test.describe("Search without embeddings @high @mobile", () => {
  test.use({ expectedErrors: [/400/] });
  for (const role of ["viewer", "admin"] as const) {
    for (const state of ["empty", "error", "not_downloaded"] as const) {
      test(`${role} can browse and filter with ${state} model states`, async ({
        frigateApp,
      }) => {
        await frigateApp.installDefaults({
          profile: role === "viewer" ? viewerProfile() : adminProfile(),
          config: { semantic_search: { enabled: true, model: "jinav1" } },
          notices:
            role === "admin" && state !== "empty"
              ? [
                  {
                    id: "models_missing:semantic_search",
                    kind: "models_missing",
                    severity: "error",
                    category: "model",
                    scope: "semantic_search",
                    params: {
                      feature: "semantic_search",
                      files: "model.onnx",
                      folder: "/models",
                    },
                    link: null,
                    first_seen: Date.now() / 1000,
                    last_seen: Date.now() / 1000,
                    count: 1,
                    acknowledgeable: false,
                    acknowledged_at: null,
                    muted_at: null,
                  },
                ]
              : [],
        });
        await models(frigateApp.page, state);
        await frigateApp.goto("/explore");
        const thumbnails = frigateApp.page.locator(
          '#pageRoot img[src*="/api/events/"]',
        );
        await expect(thumbnails.first()).toBeVisible();
        await expect(
          frigateApp.page.locator("#pageRoot input").first(),
        ).toBeVisible();
        await frigateApp.goto("/explore?labels=person");
        await expect(thumbnails.first()).toBeVisible();
        await expect(
          frigateApp.page.getByLabel("Labels", { exact: true }),
        ).toBeVisible();
        await expect(
          frigateApp.page.getByText(
            "Palantirmk is downloading the necessary models",
          ),
        ).toHaveCount(0);
      });
    }
    for (const query of [
      "query=person",
      "search_type=similarity&event_id=event-1",
    ]) {
      test(`${role} can leave refused ${query} for ordinary filters`, async ({
        frigateApp,
      }) => {
        await frigateApp.installDefaults({
          profile: role === "viewer" ? viewerProfile() : adminProfile(),
          config: { semantic_search: { enabled: true, model: "jinav1" } },
        });
        await models(frigateApp.page, "empty");
        await frigateApp.page.route("**/api/events/search**", (route) =>
          route.fulfill({
            status: 400,
            json: {
              success: false,
              message:
                "Semantic search is not available, its tables could not be opened",
            },
          }),
        );
        await frigateApp.goto(`/explore?labels=person&${query}`);
        await expect(
          frigateApp.page.getByRole("heading", {
            name: "Smart search is unavailable",
          }),
        ).toBeVisible();
        await expect(
          frigateApp.page.getByLabel("Labels", { exact: true }),
        ).toBeVisible();
        await frigateApp.page
          .getByRole("button", { name: "Show events", exact: true })
          .click();
        await expect(frigateApp.page).toHaveURL(/labels=person/);
        await expect(frigateApp.page).not.toHaveURL(
          /query=|search_type=|event_id=/,
        );
        await expect(
          frigateApp.page.locator('#pageRoot img[src*="/api/events/"]').first(),
        ).toBeVisible();
      });
    }
  }
});
