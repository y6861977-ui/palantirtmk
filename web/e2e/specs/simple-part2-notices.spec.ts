import { test, expect } from "../fixtures/frigate-test";

const timestamp = Date.parse("2026-12-30T13:29:00Z") / 1000;
const modelNotice = {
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
  first_seen: timestamp,
  last_seen: timestamp,
  count: 1,
  acknowledgeable: false,
  acknowledged_at: null,
  muted_at: null,
};

test.describe("Simple notices and recovery @high @mobile", () => {
  test("Russian notices translate model names and use day first and 24 hour time", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      config: { ui: { timezone: "UTC", time_format: "12hour" } },
      notices: [modelNotice],
    });
    await frigateApp.goto("/system?language=ru");
    const notice = frigateApp.page.getByTestId(
      `health-problem-notice:${modelNotice.id}`,
    );
    await expect(notice).toContainText("Умный поиск не работает");
    await expect(notice).toContainText("30 дек., 13:29");
    await expect(notice).not.toContainText("semantic_search");
  });

  for (const kind of ["models_missing", "models_damaged"]) {
    test(`${kind} disables search only for its own models`, async ({
      frigateApp,
    }) => {
      await frigateApp.installDefaults({ notices: [{ ...modelNotice, kind }] });
      await frigateApp.goto("/explore");
      const unavailable = frigateApp.page.getByRole("heading", {
        name: "Smart search is unavailable",
      });
      await expect(unavailable).toBeVisible();
      await frigateApp.page.route(/\/api\/notices(?:\?.*)?$/, (route) =>
        route.fulfill({
          json: [
            {
              ...modelNotice,
              kind,
              params: { ...modelNotice.params, feature: "face_recognition" },
            },
          ],
        }),
      );
      await frigateApp.page
        .getByRole("button", { name: "Check again" })
        .click();
      await expect(unavailable).toHaveCount(0);
    });
  }

  test("enabling configured-off recording uses the existing camera config endpoint", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      config: {
        cameras: {
          front_door: {
            record: { enabled: false, enabled_in_config: false },
            ffmpeg: {
              inputs: [
                { path: "rtsp://camera/live", roles: ["detect", "record"] },
              ],
            },
          },
        },
      },
    });
    await frigateApp.goto("/");
    await expect(
      frigateApp.page.getByTestId("camera-caption-front_door"),
    ).toBeVisible();
    frigateApp.ws.send("front_door/recordings/state", "OFF");
    await frigateApp.page
      .getByTestId("camera-disabled-summary")
      .locator("summary")
      .click();
    const notice = frigateApp.page.getByTestId("camera-disabled-front_door");
    const update = frigateApp.page.waitForRequest(
      (request) =>
        request.url().includes("/api/config/set") && request.method() === "PUT",
    );
    await notice
      .getByRole("button", { name: "Enable Recording", exact: true })
      .click();
    expect((await update).postDataJSON()).toEqual({
      requires_restart: 0,
      update_topic: "config/cameras/front_door/record",
      config_data: { cameras: { front_door: { record: { enabled: true } } } },
    });
    await expect(notice).toHaveCount(0);
  });

  test("a camera without a recording stream leads to its recording settings", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      config: {
        cameras: {
          front_door: {
            record: { enabled: false, enabled_in_config: false },
            ffmpeg: {
              inputs: [{ path: "rtsp://camera/live", roles: ["detect"] }],
            },
          },
        },
      },
    });
    await frigateApp.goto("/");
    await expect(
      frigateApp.page.getByTestId("camera-caption-front_door"),
    ).toBeVisible();
    frigateApp.ws.send("front_door/recordings/state", "OFF");
    await frigateApp.page
      .getByTestId("camera-disabled-summary")
      .locator("summary")
      .click();
    const notice = frigateApp.page.getByTestId("camera-disabled-front_door");
    await expect(notice.getByRole("link")).toHaveAttribute(
      "href",
      "/settings?page=cameraRecording&camera=front_door",
    );
    await expect(notice.getByRole("button")).toHaveCount(0);
  });
});
