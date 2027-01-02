import { test, expect } from "../fixtures/frigate-test";
import { statsFactory } from "../fixtures/mock-data/stats";
import { viewerProfile } from "../fixtures/mock-data/profile";

test.describe("Live status freshness @high @mobile", () => {
  test("damaged statistics do not interrupt subsequent camera messages", async ({
    frigateApp,
  }) => {
    const errors: string[] = [];
    frigateApp.page.on("pageerror", (error) => errors.push(error.message));
    await frigateApp.goto("/");
    const caption = frigateApp.page.getByTestId("camera-caption-front_door");
    await expect(caption).toHaveAttribute("data-status", "working");
    for (const damaged of ["{", "null", "[]", '{"service":{},"cameras":{}}'])
      frigateApp.ws.send("stats", damaged);
    frigateApp.ws.send("front_door/enabled/state", "OFF");
    await expect(caption).toHaveAttribute("data-status", "off");
    frigateApp.ws.send("stats", JSON.stringify(statsFactory()));
    frigateApp.ws.send("front_door/enabled/state", "ON");
    await expect(caption).toHaveAttribute("data-status", "working");
    expect(errors).toEqual([]);
  });
  test("status explanation opens from keyboard or touch", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/");
    const info = frigateApp.page.getByRole("button", {
      name: "About camera status",
    });
    const explanation = frigateApp.page.getByRole(
      frigateApp.isMobile ? "dialog" : "tooltip",
    );
    await expect(explanation).toHaveCount(0);
    if (frigateApp.isMobile) {
      await info.tap();
    } else {
      await info.focus();
    }
    await expect(explanation).toContainText(
      "The server is receiving video from the camera.",
    );
    if (frigateApp.isMobile) {
      await info.tap();
    } else {
      await frigateApp.page.keyboard.press("Escape");
    }
    await expect(explanation).toHaveCount(0);
  });

  test("Russian online wording preserves offline and unknown states", async ({
    frigateApp,
  }) => {
    await frigateApp.page.addInitScript(() => {
      localStorage.setItem("frigate-ui-language", "ru");
    });
    await frigateApp.goto("/");
    const heading = frigateApp.page
      .getByTestId("live-summary")
      .getByRole("heading");
    await expect(heading).toHaveText("Все камеры на связи: 3");
    await expect(
      frigateApp.page.getByTestId("camera-caption-front_door"),
    ).toContainText("На связи");
    frigateApp.ws.send(
      "stats",
      JSON.stringify(statsFactory({ cameras: { garage: { camera_fps: 0 } } })),
    );
    await expect(heading).toHaveText("На связи 2 камеры из 3");
    frigateApp.ws.send(
      "stats",
      JSON.stringify(statsFactory({ service: { last_updated: 0 } })),
    );
    await expect(heading).toHaveText("Камеры");
  });

  test("unchanged statistics expire, missing data stays unknown, and updates recover", async ({
    frigateApp,
  }) => {
    await frigateApp.page.clock.install();
    await frigateApp.installDefaults({
      stats: { service: { last_updated: 1 } },
    });
    await frigateApp.goto("/");
    const caption = frigateApp.page.getByTestId("camera-caption-front_door");
    await expect(caption).toHaveAttribute("data-status", "working");
    await frigateApp.page.clock.fastForward(100_000);
    frigateApp.ws.send(
      "stats",
      JSON.stringify(
        statsFactory({
          service: { last_updated: 1 },
          cameras: { front_door: { camera_fps: 6 } },
        }),
      ),
    );
    await frigateApp.page.clock.fastForward(85_000);
    await expect(caption).toHaveAttribute("data-status", "stale");
    await expect(
      frigateApp.page.getByTestId("live-summary").getByRole("heading"),
    ).toHaveText("Cameras");
    frigateApp.ws.send(
      "stats",
      JSON.stringify(statsFactory({ service: { last_updated: 0 } })),
    );
    await expect(caption).toHaveAttribute("data-status", "unknown");
    frigateApp.ws.send(
      "stats",
      JSON.stringify(
        statsFactory({ service: { last_updated: Date.now() / 1000 } }),
      ),
    );
    await expect(caption).toHaveAttribute("data-status", "working");
  });

  test("cached statistics remain stale after leaving and returning", async ({
    frigateApp,
  }) => {
    await frigateApp.page.clock.install();
    await frigateApp.goto("/");
    const caption = frigateApp.page.getByTestId("camera-caption-front_door");
    await expect(caption).toHaveAttribute("data-status", "working");
    await frigateApp.page.clock.fastForward(600_000);
    await expect(caption).toHaveAttribute("data-status", "stale");
    await frigateApp.page
      .getByRole("link", { name: "Downloads", exact: true })
      .first()
      .click();
    await frigateApp.page
      .getByRole("link", { name: "Cameras", exact: true })
      .first()
      .click();
    await expect(caption).toHaveAttribute("data-status", "stale");
    frigateApp.ws.send(
      "stats",
      JSON.stringify(
        statsFactory({ service: { last_updated: Date.now() / 1000 + 1 } }),
      ),
    );
    await expect(caption).toHaveAttribute("data-status", "working");
  });

  for (const offset of [-86_400, -600, 600, 86_400]) {
    test(`a browser clock ${offset} seconds off keeps fresh cameras and outages visible`, async ({
      frigateApp,
    }) => {
      const serverTime = Date.now() / 1000;
      await frigateApp.page.clock.install({
        time: new Date((serverTime + offset) * 1000),
      });
      await frigateApp.installDefaults({
        profile: viewerProfile(),
        stats: {
          service: { last_updated: serverTime },
          cameras: { garage: { camera_fps: 0 } },
        },
      });
      await frigateApp.goto("/");
      const online = frigateApp.page.getByTestId("camera-caption-front_door");
      const offline = frigateApp.page.getByTestId("camera-caption-garage");
      const warning = frigateApp.page
        .getByTestId("live-summary")
        .getByRole("status");
      await expect(online).toHaveAttribute("data-status", "working");
      await expect(offline).toHaveAttribute("data-status", "offline");
      await expect(warning).toContainText("No connection: “Garage”");
      for (let update = 1; update <= 3; update++) {
        await frigateApp.page.clock.fastForward(90_000);
        frigateApp.ws.send(
          "stats",
          JSON.stringify(
            statsFactory({
              service: { last_updated: serverTime + update * 90 },
              cameras: { garage: { camera_fps: 0 } },
            }),
          ),
        );
        await expect(online).toHaveAttribute("data-status", "working");
        await expect(warning).toContainText("No connection: “Garage”");
      }
      await frigateApp.page.clock.fastForward(185_000);
      await expect(online).toHaveAttribute("data-status", "stale");
      await expect(offline).toHaveAttribute("data-status", "offline");
      await expect(warning).toContainText("No connection: “Garage”");
    });
  }

  test("all deliberately disabled cameras are described without an outage", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/");
    await expect(
      frigateApp.page.getByTestId("camera-caption-front_door"),
    ).toHaveAttribute("data-status", "working");
    for (const camera of ["front_door", "backyard", "garage"]) {
      frigateApp.ws.send(`${camera}/enabled/state`, "OFF");
    }
    const summary = frigateApp.page.getByTestId("live-summary");
    await expect(summary.getByRole("heading")).toHaveText(
      "All cameras are turned off",
    );
    await expect(summary.getByRole("status")).toHaveCount(0);
    await expect(frigateApp.page.locator('[data-status="off"]')).toHaveCount(3);
  });

  test("a missing camera and startup zero FPS have no known status", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/");
    const caption = frigateApp.page.getByTestId("camera-caption-front_door");
    await expect(caption).toHaveAttribute("data-status", "working");
    const stats = statsFactory();
    frigateApp.ws.send("stats", JSON.stringify({ ...stats, cameras: {} }));
    await expect(caption).toHaveAttribute("data-status", "unknown");
    frigateApp.ws.send(
      "stats",
      JSON.stringify(
        statsFactory({
          cameras: { front_door: { camera_fps: 0 } },
          service: { uptime: 30 },
        }),
      ),
    );
    await expect(caption).toHaveAttribute("data-status", "unknown");
    frigateApp.ws.send("front_door/enabled/state", "OFF");
    await expect(caption).toHaveAttribute("data-status", "off");
  });

  test("statistics expire without another server message", async ({
    frigateApp,
  }) => {
    await frigateApp.page.clock.install();
    await frigateApp.goto("/");
    const caption = frigateApp.page.getByTestId("camera-caption-front_door");
    await expect(caption).toHaveAttribute("data-status", "working");
    await frigateApp.page.clock.fastForward(185_000);
    await expect(caption).toHaveAttribute("data-status", "stale");
    await expect(caption).toContainText("Status out of date");
  });

  test("full screen control stays outside every camera picture", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Desktop full screen control");
    await frigateApp.page.setViewportSize({ width: 1366, height: 768 });
    await frigateApp.goto("/");
    const button = frigateApp.page.getByRole("button", {
      name: "Fullscreen",
      exact: true,
    });
    const control = await button.boundingBox();
    const cards = frigateApp.page.locator("[data-camera]");
    await expect(cards).toHaveCount(3);
    for (const card of await cards.all()) {
      const picture = await card.boundingBox();
      expect(control).not.toBeNull();
      expect(picture).not.toBeNull();
      expect(control!.y + control!.height).toBeLessThanOrEqual(picture!.y);
    }
    await button.click();
    const exit = frigateApp.page.getByRole("button", {
      name: "Exit Fullscreen",
      exact: true,
    });
    await expect(exit).toBeVisible();
    const exitControl = await exit.boundingBox();
    const firstPicture = await cards.first().boundingBox();
    expect(exitControl).not.toBeNull();
    expect(firstPicture).not.toBeNull();
    expect(exitControl!.y + exitControl!.height).toBeLessThanOrEqual(
      firstPicture!.y,
    );
    await exit.click();
    await expect(button).toBeVisible();
  });

  test("extra navigation and group editing have keyboard tooltips", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Keyboard tooltips");
    await frigateApp.goto("/");
    await frigateApp.page
      .getByTestId("topbar")
      .getByRole("link", { name: "Classification", exact: true })
      .focus();
    await expect(frigateApp.page.getByRole("tooltip")).toHaveText(
      "Classification",
    );
    await frigateApp.page.keyboard.press("Escape");
    // the first tooltip stays in the page while it fades out
    await expect(frigateApp.page.getByRole("tooltip")).toHaveCount(0);
    await frigateApp.page
      .getByRole("button", { name: "Edit Camera Groups" })
      .focus();
    await expect(frigateApp.page.getByRole("tooltip")).toHaveText(
      "Edit Camera Groups",
    );
  });

  test("groups remain reachable from a single camera", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      config: {
        camera_groups: {
          outdoor: { cameras: ["front_door"], icon: "LuTrees", order: 0 },
        },
      },
    });
    await frigateApp.goto("/#front_door");
    const group = frigateApp.page.getByRole("button", {
      name: "outdoor",
      exact: true,
    });
    if (frigateApp.isMobile) {
      await frigateApp.page
        .getByRole("button", { name: "Show all camera groups" })
        .click();
    }
    await group.click();
    await expect(frigateApp.page).not.toHaveURL(/#front_door/);
    await expect(
      frigateApp.page.getByTestId("live-summary").getByRole("heading"),
    ).toHaveText("Online: 1 of 1");
  });
});
