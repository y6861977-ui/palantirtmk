import { test, expect } from "../fixtures/frigate-test";
import { configFactory } from "../fixtures/mock-data/config";

test.describe("Disabled recording summary @high @mobile", () => {
  for (const count of [4, 16]) {
    test(`${count} disabled cameras leave the first video visible`, async ({
      frigateApp,
    }) => {
      if (!frigateApp.isMobile)
        await frigateApp.page.setViewportSize({ width: 1366, height: 768 });
      const config = configFactory();
      const camera = config.cameras.front_door;
      config.cameras = Object.fromEntries(
        Array.from({ length: count }, (_, index) => [
          `camera_${index}`,
          {
            ...camera,
            name: `camera_${index}`,
            friendly_name: `Camera ${index}`,
            record: {
              ...camera.record,
              enabled: false,
              enabled_in_config: true,
            },
          },
        ]),
      );
      config.camera_groups = {};
      await frigateApp.page.route("**/api/config", (route) =>
        route.fulfill({ json: config }),
      );
      await frigateApp.goto("/");
      const summary = frigateApp.page.getByTestId("camera-disabled-summary");
      await expect(summary).toContainText(`Recording is off: ${count} cameras`);
      await expect(summary).not.toHaveAttribute("open");
      const caption = frigateApp.page.getByTestId("camera-caption-camera_0");
      await expect(caption).toBeVisible();
      const bounds = await caption.boundingBox();
      expect(bounds!.y + bounds!.height).toBeLessThan(
        frigateApp.isMobile ? 780 : 736,
      );
      await expect(
        caption.getByRole("img", { name: /Recording is off/ }),
      ).toBeVisible();
      await summary.locator("summary").click();
      await frigateApp.page
        .getByTestId("camera-disabled-camera_0")
        .getByRole("button", { name: "Enable Recording", exact: true })
        .click();
      await expect(summary.locator("summary")).toContainText(
        `Recording is off: ${count - 1} cameras`,
      );
      await expect(
        caption.getByRole("img", { name: /Recording is off/ }),
      ).toHaveCount(0);
    });
  }
});
