/**
 * Graphs of the system page and the audio debug view -- MEDIUM tier.
 *
 * The bars and lines are drawn on a canvas, so their colors are read from
 * its pixels and their values from the tooltip.
 */

import type { Locator } from "@playwright/test";
import { test, expect, FrigateApp } from "../fixtures/frigate-test";
import { statsFactory } from "../fixtures/mock-data/stats";

// 11:00 in Ashgabat
const START = Date.UTC(2027, 0, 2, 6, 0, 0) / 1000;
const COUNT = 60;
const GREEN = [33, 121, 48];
const ORANGE = [255, 153, 102];
const RED = [250, 82, 82];

function statsAt(index: number, temperature = 50) {
  const detector = {
    inference_speed: 10,
    temperature,
    cpu: "12",
    mem: "3",
    pid: 1,
  };
  return statsFactory({
    detectors: { cpu: detector },
    service: {
      last_updated: START + index * 60,
      storage: {
        "/media/frigate/recordings": {
          total: 1_000_000,
          used: 600_000,
          free: 400_000,
          mount_type: "ext4",
        },
      },
    },
  } as never);
}

async function openSystem(
  app: FrigateApp,
  tab: string,
  temperatures: (number | undefined)[] = Array(COUNT).fill(50),
) {
  await app.page.addInitScript(() =>
    localStorage.setItem("frigate-ui-language", "ru"),
  );
  const history = temperatures.map((value, index) => statsAt(index, value));
  await app.installDefaults({
    config: { ui: { timezone: "Asia/Ashgabat" } } as never,
    stats: history[history.length - 1] as never,
  });
  await app.page.route("**/api/stats/history**", (route) =>
    route.fulfill({ json: history }),
  );
  await app.page.route("**/api/recordings/storage", (route) =>
    route.fulfill({
      json: {
        front_door: { usage: 300_000, bandwidth: 900, usage_percent: 75 },
        backyard: { usage: 100_000, bandwidth: 400, usage_percent: 25 },
      },
    }),
  );
  await app.goto(`/system#${tab}`);
}

function temperatureGraph(app: FrigateApp) {
  return app.page
    .getByText("Температура детектора", { exact: true })
    .locator("..")
    .getByTestId("time-chart");
}

/** Points at a place of the graph, or taps it on a phone. */
async function pointAt(app: FrigateApp, graph: Locator, share: number) {
  await graph.scrollIntoViewIfNeeded();
  const plot = graph.locator(".u-over");
  const box = (await plot.boundingBox())!;
  const x = box.x + box.width * share;
  const y = box.y + box.height / 2;
  if (app.isMobile) {
    await app.page.touchscreen.tap(x, y);
  } else {
    await app.page.mouse.move(x - 3, y);
    await app.page.mouse.move(x, y);
  }
}

/** Which of the given colors the graph contains. */
function colorsOf(graph: Locator, colors: number[][]) {
  return graph.locator("canvas").evaluate((canvas, wanted) => {
    const { width, height } = canvas as HTMLCanvasElement;
    const { data } = (canvas as HTMLCanvasElement)
      .getContext("2d")!
      .getImageData(0, 0, width, height);
    return wanted.map((color) => {
      for (let i = 0; i < data.length; i += 4) {
        if (
          data[i + 3] > 250 &&
          color.every((part, k) => Math.abs(data[i + k] - part) <= 3)
        ) {
          return true;
        }
      }
      return false;
    });
  }, colors);
}

test.describe("Graphs @medium @mobile", () => {
  test("bars take the color of their threshold", async ({ frigateApp }) => {
    await openSystem(frigateApp, "general", [
      ...Array(10).fill(50),
      ...Array(5).fill(75),
      ...Array(5).fill(90),
    ]);
    await expect
      .poll(() => colorsOf(temperatureGraph(frigateApp), [GREEN, ORANGE, RED]))
      .toEqual([true, true, true]);
  });

  test("the tooltip shows the time, the name and the value", async ({
    frigateApp,
  }) => {
    await openSystem(
      frigateApp,
      "general",
      Array.from({ length: COUNT }, (_, index) => 20 + index),
    );
    const graph = temperatureGraph(frigateApp);
    const tooltip = frigateApp.page.getByRole("tooltip");

    await pointAt(frigateApp, graph, 0.999);
    await expect(tooltip).toContainText("11:59");
    await expect(tooltip).toContainText("cpu:");
    await expect(tooltip).toContainText("79°C");

    await pointAt(frigateApp, graph, 0.001);
    await expect(tooltip).toContainText("11:00");
    await expect(tooltip).toContainText("20°C");

    // it stays inside of the window
    const box = (await tooltip.boundingBox())!;
    const { width } = frigateApp.page.viewportSize()!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(width);

    const title = frigateApp.page.getByText("Температура детектора", {
      exact: true,
    });
    if (frigateApp.isMobile) {
      await title.tap();
    } else {
      await title.hover();
    }
    await expect(tooltip).toHaveCount(0);
  });

  test("a new measurement appears without a reload", async ({ frigateApp }) => {
    await openSystem(frigateApp, "general");
    const graph = temperatureGraph(frigateApp);
    await expect
      .poll(() => colorsOf(graph, [GREEN, RED]))
      .toEqual([true, false]);

    // the page takes only measurements made after it was opened
    const fresh = statsAt(COUNT, 95);
    fresh.service.last_updated = Date.now() / 1000 + 60;
    frigateApp.ws.send("stats", JSON.stringify(fresh));

    await expect
      .poll(() => colorsOf(graph, [GREEN, RED]))
      .toEqual([true, true]);
    await pointAt(frigateApp, graph, 0.999);
    await expect(frigateApp.page.getByRole("tooltip")).toContainText("95°C");
  });

  test("the camera graph names all of its lines", async ({ frigateApp }) => {
    await openSystem(frigateApp, "cameras");
    const graph = frigateApp.page.getByTestId("time-chart").first();
    await pointAt(frigateApp, graph, 0.5);
    const tooltip = frigateApp.page.getByRole("tooltip");
    await expect(tooltip).toContainText("общее количество кадров в секунду:");
    await expect(tooltip).toContainText(
      "общее количество обнаружений в секунду:",
    );
    await expect(tooltip).toContainText(
      "общее количество пропущенных обнаружений в секунду:",
    );
  });

  test("the storage bars show the used share", async ({ frigateApp }) => {
    await openSystem(frigateApp, "storage");
    const share = (bar: Locator) =>
      bar.evaluate(
        (element) =>
          element.getBoundingClientRect().width /
          element.parentElement!.getBoundingClientRect().width,
      );

    const used = frigateApp.page.getByTestId("storage-used").first();
    await expect.poll(() => share(used)).toBeCloseTo(0.4, 1);

    const shares = frigateApp.page.getByTestId("storage-share");
    await expect.poll(() => share(shares.nth(0))).toBeCloseTo(0.3, 1);
    await expect.poll(() => share(shares.nth(1))).toBeCloseTo(0.1, 1);
  });

  test("the audio graph follows the sound of the camera", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await page.addInitScript(() =>
      localStorage.setItem("frigate-ui-language", "ru"),
    );
    const audio = { enabled: true, enabled_in_config: true };
    await frigateApp.installDefaults({
      config: { cameras: { front_door: { audio } } } as never,
    });
    await frigateApp.goto("/?debug=true#front_door");
    await page.getByRole("tab", { name: "Аудио" }).click();

    for (const rms of [100, 200, 300]) {
      frigateApp.ws.send("front_door/audio/dBFS", -40);
      frigateApp.ws.send("front_door/audio/rms", rms);
      // the values are kept only when React has drawn them
      await expect(page.getByText(`${rms}.0`, { exact: true })).toBeVisible();
    }

    await pointAt(frigateApp, page.getByTestId("time-chart"), 0.999);
    const tooltip = page.getByRole("tooltip");
    await expect(tooltip).toContainText(/\d{1,2}:\d{2}:\d{2}/);
    await expect(tooltip).toContainText(/RMS:\s*300\.0/);
    await expect(tooltip).toContainText(/dBFS:\s*-40\.0/);
  });
});
