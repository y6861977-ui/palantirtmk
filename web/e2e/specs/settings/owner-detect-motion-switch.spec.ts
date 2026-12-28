/**
 * Owner detection/motion switch tests -- HIGH tier.
 *
 * Turning detection or motion off is admin-only. For the installation owner
 * the camera-level enabled switches are locked while the saved value is on,
 * stay interactive while it is off (turning it on is allowed), and the
 * reset buttons are disabled when they would leave the section off. Admins
 * are never locked.
 */

import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect } from "../../fixtures/frigate-test";
import { configFactory } from "../../fixtures/mock-data/config";

const __dirname = dirname(fileURLToPath(import.meta.url));
const CONFIG_SCHEMA = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../fixtures/mock-data/config-schema.json"),
    "utf-8",
  ),
);

const CAMERA = "front_door";
const CAMERA_DETECT_URL = `/settings?page=cameraDetect&camera=${CAMERA}`;
const GLOBAL_DETECT_URL = "/settings?page=globalDetect";
const DETECT_SWITCH = /enable object detection/i;
const MOTION_SWITCH = /enable motion detection/i;
const LOCKED_EXPLANATION = /turning detection or motion off is admin-only/i;

const OWNER_PROFILE = {
  username: "owner",
  role: "site_owner",
  allowed_cameras: null,
  full_camera_access: true,
};

// the settings form does not render without the raw paths route
async function installRawPaths(
  frigateApp: import("../../fixtures/frigate-test").FrigateApp,
) {
  await frigateApp.page.route("**/api/config/raw_paths", (route) =>
    route.fulfill({
      json: { cameras: {}, go2rtc: { streams: {} } },
    }),
  );
}

test.describe("Owner detect/motion switches @high", () => {
  test("owner detection switch is locked while detection is on", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      profile: OWNER_PROFILE,
      configSchema: CONFIG_SCHEMA,
      config: configFactory({
        auth: { roles: { site_owner: [] } },
        cameras: { [CAMERA]: { detect: { enabled: true } } },
      }),
    });
    await installRawPaths(frigateApp);
    await frigateApp.goto(CAMERA_DETECT_URL);

    const toggle = frigateApp.page.getByRole("switch", {
      name: DETECT_SWITCH,
    });
    await expect(toggle).toBeVisible({ timeout: 15_000 });
    await expect(toggle).toBeDisabled();
    await expect(
      frigateApp.page.getByText(LOCKED_EXPLANATION).filter({ visible: true }),
    ).toBeVisible();
  });

  test("owner detection switch stays usable while detection is off", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      profile: OWNER_PROFILE,
      configSchema: CONFIG_SCHEMA,
      config: configFactory({
        auth: { roles: { site_owner: [] } },
        cameras: { [CAMERA]: { detect: { enabled: false } } },
      }),
    });
    await installRawPaths(frigateApp);
    await frigateApp.goto(CAMERA_DETECT_URL);

    const toggle = frigateApp.page.getByRole("switch", {
      name: DETECT_SWITCH,
    });
    await expect(toggle).toBeVisible({ timeout: 15_000 });
    await expect(toggle).toBeEnabled();
    await expect(frigateApp.page.getByText(LOCKED_EXPLANATION)).toBeHidden();
  });

  test("owner motion switch is locked while motion is on", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      profile: OWNER_PROFILE,
      configSchema: CONFIG_SCHEMA,
      config: configFactory({
        auth: { roles: { site_owner: [] } },
        cameras: { [CAMERA]: { motion: { enabled: true } } },
      }),
    });
    await installRawPaths(frigateApp);
    await frigateApp.goto(`/settings?page=cameraMotion&camera=${CAMERA}`);

    const toggle = frigateApp.page.getByRole("switch", {
      name: MOTION_SWITCH,
    });
    await expect(toggle).toBeVisible({ timeout: 15_000 });
    await expect(toggle).toBeDisabled();
  });

  test("admin detection switch is always usable", async ({ frigateApp }) => {
    await frigateApp.installDefaults({
      configSchema: CONFIG_SCHEMA,
      config: configFactory({
        auth: { roles: { site_owner: [] } },
        cameras: { [CAMERA]: { detect: { enabled: true } } },
      }),
    });
    await installRawPaths(frigateApp);
    await frigateApp.goto(CAMERA_DETECT_URL);

    const toggle = frigateApp.page.getByRole("switch", {
      name: DETECT_SWITCH,
    });
    await expect(toggle).toBeVisible({ timeout: 15_000 });
    await expect(toggle).toBeEnabled();
    await expect(frigateApp.page.getByText(LOCKED_EXPLANATION)).toBeHidden();
  });

  test("owner reset to default is disabled when detection is on", async ({
    frigateApp,
  }) => {
    // global detection on differs from the (off) default, so the reset
    // button is offered; for the owner it would turn detection off
    await frigateApp.installDefaults({
      profile: OWNER_PROFILE,
      configSchema: CONFIG_SCHEMA,
      config: configFactory({
        auth: { roles: { site_owner: [] } },
        detect: { enabled: true },
      }),
    });
    await installRawPaths(frigateApp);
    await frigateApp.goto(GLOBAL_DETECT_URL);

    const reset = frigateApp.page.getByRole("button", {
      name: /reset to default/i,
    });
    await expect(reset).toBeVisible({ timeout: 15_000 });
    await expect(reset).toBeDisabled();
  });

  test("admin reset to default stays enabled", async ({ frigateApp }) => {
    await frigateApp.installDefaults({
      configSchema: CONFIG_SCHEMA,
      config: configFactory({
        auth: { roles: { site_owner: [] } },
        detect: { enabled: true },
      }),
    });
    await installRawPaths(frigateApp);
    await frigateApp.goto(GLOBAL_DETECT_URL);

    const reset = frigateApp.page.getByRole("button", {
      name: /reset to default/i,
    });
    await expect(reset).toBeVisible({ timeout: 15_000 });
    await expect(reset).toBeEnabled();
  });

  test("owner reset to global is disabled when the global value is off", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      profile: OWNER_PROFILE,
      configSchema: CONFIG_SCHEMA,
      config: configFactory({
        auth: { roles: { site_owner: [] } },
        detect: { enabled: false },
        cameras: { [CAMERA]: { detect: { enabled: true } } },
      }),
    });
    await installRawPaths(frigateApp);
    await frigateApp.goto(CAMERA_DETECT_URL);

    const reset = frigateApp.page.getByRole("button", {
      name: /reset to global/i,
    });
    await expect(reset).toBeVisible({ timeout: 15_000 });
    await expect(reset).toBeDisabled();
  });
});
