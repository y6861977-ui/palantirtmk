/**
 * Small controls keep their look on a phone but answer to taps in an area of
 * about 44 px, and no area reaches into the next control.
 */

import type { Locator } from "@playwright/test";
import { test, expect } from "../fixtures/frigate-test";

/** How far taps around the center of a control still reach it, in px. */
async function tapArea(control: Locator) {
  await control.scrollIntoViewIfNeeded();
  return control.evaluate((element) => {
    const box = element.getBoundingClientRect();
    const x = box.x + box.width / 2;
    const y = box.y + box.height / 2;
    const reach = (dx: number, dy: number) => {
      let distance = 0;
      while (
        distance < 200 &&
        element.contains(
          document.elementFromPoint(
            x + dx * (distance + 1),
            y + dy * (distance + 1),
          ),
        )
      ) {
        distance += 1;
      }
      return distance;
    };
    return {
      width: reach(-1, 0) + reach(1, 0) + 1,
      height: reach(0, -1) + reach(0, 1) + 1,
    };
  });
}

async function expectTapArea(control: Locator, size = 42) {
  await expect(control).toBeVisible();
  await expect(async () => {
    const area = await tapArea(control);
    expect(area.width).toBeGreaterThanOrEqual(size);
    expect(area.height).toBeGreaterThanOrEqual(size);
  }).toPass({ timeout: 5_000 });
}

const NOTICE = {
  id: "camera_offline:front_door",
  kind: "camera_offline",
  severity: "error",
  category: "camera",
  scope: "front_door",
  params: { camera: "front_door" },
  link: "/settings",
  first_seen: 1_780_000_000,
  last_seen: 1_780_000_000,
  count: 2,
  acknowledgeable: true,
  acknowledged_at: null,
  muted_at: null,
};

test.describe("Touch targets @high @mobile", () => {
  test.skip(({ frigateApp }) => !frigateApp.isMobile, "Phones only");

  test("each action of a system notice has its own tap area", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({ notices: [NOTICE] });
    await frigateApp.goto("/system");
    const row = frigateApp.page.getByTestId(
      `health-problem-notice:${NOTICE.id}`,
    );
    for (const control of [
      row.getByRole("link", { name: "Open settings" }),
      row.getByRole("button", { name: "Acknowledge" }),
      row.getByRole("button", { name: "Mute" }),
    ]) {
      await expectTapArea(control);
      expect((await control.boundingBox())!.width).toBe(24);
    }
  });

  test("a tap next to the dots of a download card opens its menu", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/export");
    const dots = frigateApp.page
      .locator("#pageRoot button[aria-haspopup='menu']")
      .first();
    await expectTapArea(dots);
    const box = (await dots.boundingBox())!;
    await frigateApp.page.touchscreen.tap(box.x - 8, box.y + box.height / 2);
    await expect(frigateApp.page.getByRole("menu")).toBeVisible();
    // the card under the menu must not open
    await expect(frigateApp.page).toHaveURL(/\/export$/);
  });

  test("the dots of a search result have a tap area", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/explore?labels=person");
    // the edge of the card cuts the area a little
    await expectTapArea(
      frigateApp.page
        .locator("#pageRoot")
        .getByLabel("More", { exact: true })
        .first(),
      40,
    );
  });

  for (const [path, name] of [
    ["/explore?labels=person", "Labels"],
    ["/review", "Alerts"],
    ["/export", "Cameras Filter"],
    ["/settings?page=cameraDetect", "Select a camera"],
  ]) {
    test(`a 36 px control on ${path} takes taps around it`, async ({
      frigateApp,
    }) => {
      await frigateApp.goto(path);
      const control = frigateApp.page
        .locator("#pageRoot")
        .getByLabel(name)
        .first();
      await expectTapArea(control);
      expect((await control.boundingBox())!.height).toBe(36);
    });
  }
});

test("the camera choice in settings names the camera in Russian @mobile", async ({
  frigateApp,
}) => {
  await frigateApp.page.addInitScript(() =>
    localStorage.setItem("frigate-ui-language", "ru"),
  );
  await frigateApp.goto("/settings?page=cameraDetect&camera=garage");
  await expect(
    frigateApp.page.getByRole("button", { name: "Выбрать камеру: Garage" }),
  ).toBeVisible();
});
