import { test, expect } from "../fixtures/frigate-test";
import { statsFactory } from "../fixtures/mock-data/stats";

test.describe("Live status freshness @high @mobile", () => {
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
      "Status of video capture on the server.",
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

  test("old and missing statistics never claim reception", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      stats: { service: { last_updated: 1 } },
    });
    await frigateApp.goto("/");
    const caption = frigateApp.page.getByTestId("camera-caption-front_door");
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
    ).toHaveText("Camera online: 1");
  });
});
