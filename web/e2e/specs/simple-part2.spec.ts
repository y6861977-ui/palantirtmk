import { test, expect } from "../fixtures/frigate-test";
import { viewerProfile } from "../fixtures/mock-data/profile";

test.describe("Simple product interface @high @mobile", () => {
  test("product identity and administrator licence page", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/about");
    await expect(
      frigateApp.page.getByRole("heading", { name: "About", exact: true }),
    ).toBeVisible();
    await expect(frigateApp.page.getByText("Based on Frigate")).toBeVisible();
    await expect(frigateApp.page.locator("pre")).toContainText(
      "Permission is hereby granted",
    );
    const manifest = await frigateApp.page.request.get("/site.webmanifest");
    expect((await manifest.json()).name).toBe("Palantirmk");
    await frigateApp.goto("/");
    await expect(frigateApp.page).toHaveTitle(/Palantirmk/);
    await expect(
      frigateApp.page.locator(
        'a[href*="docs.frigate"],a[href*="github.com/blakeblackshear"],a[href*="discord.gg"]',
      ),
    ).toHaveCount(0);
  });

  test("viewers cannot enter the licence administration page or operate camera switches", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({ profile: viewerProfile() });
    await frigateApp.goto("/about");
    await expect(frigateApp.page.locator("pre")).toHaveCount(0);
    await frigateApp.goto("/");
    await expect(
      frigateApp.page.getByTestId("camera-caption-front_door"),
    ).toBeVisible();
    frigateApp.ws.send("front_door/recordings/state", "OFF");
    frigateApp.ws.send("front_door/motion/state", "OFF");
    const notice = frigateApp.page.getByTestId("camera-disabled-front_door");
    await expect(notice).toContainText("Recording is off");
    await expect(notice).toContainText("Motion detection is off");
    await expect(notice.getByRole("button")).toHaveCount(0);
    await expect(notice.getByRole("link")).toHaveCount(0);
  });

  test("disabled recording and motion persist visibly until the server confirms recovery", async ({
    frigateApp,
  }) => {
    await frigateApp.goto("/");
    await expect(
      frigateApp.page.getByTestId("camera-caption-front_door"),
    ).toBeVisible();
    frigateApp.ws.send("front_door/recordings/state", "OFF");
    frigateApp.ws.send("front_door/motion/state", "OFF");
    const notice = frigateApp.page.getByTestId("camera-disabled-front_door");
    await expect(notice).toContainText("It will stay off after a restart");
    await notice
      .getByRole("button", { name: "Enable Recording", exact: true })
      .click();
    await notice
      .getByRole("button", { name: "Enable motion detection" })
      .click();
    frigateApp.ws.send("front_door/recordings/state", "ON");
    frigateApp.ws.send("front_door/motion/state", "ON");
    await expect(notice).toHaveCount(0);
  });

  test("long usernames and all account actions fit a phone", async ({
    frigateApp,
  }) => {
    await frigateApp.page.setViewportSize({ width: 390, height: 844 });
    await frigateApp.installDefaults({
      users: [
        { username: "warehouse_operator_with_a_long_name", role: "viewer" },
      ],
    });
    await frigateApp.goto("/settings?page=users");
    const user = frigateApp.page
      .getByRole("row")
      .filter({ hasText: "warehouse_operator_with_a_long_name" });
    await expect(user).toBeVisible();
    await expect(user.getByRole("button")).toHaveCount(3);
    for (const button of await user.getByRole("button").all()) {
      const box = await button.boundingBox();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(390);
    }
  });
});

test.describe("Russian sign-in errors @high @mobile", () => {
  test.use({ expectedErrors: [/401|429/] });
  for (const [status, message] of [
    [401, "Неверное имя пользователя или пароль."],
    [429, "Слишком много попыток входа."],
  ] as const) {
    test(`sign-in ${status} has an understandable message`, async ({
      frigateApp,
    }) => {
      await frigateApp.page.addInitScript(() =>
        localStorage.setItem("frigate-ui-language", "ru"),
      );
      await frigateApp.page.route("**/api/profile", (route) =>
        route.fulfill({ status: 401, body: "" }),
      );
      await frigateApp.page.route("**/api/login", (route) =>
        route.fulfill({ status, json: {} }),
      );
      await frigateApp.page.goto("/login");
      await frigateApp.page.getByLabel("Имя пользователя").fill("admin");
      await frigateApp.page
        .getByLabel("Пароль", { exact: true })
        .fill("incorrect-password");
      await frigateApp.page
        .getByRole("button", { name: "Войти", exact: true })
        .click();
      await expect(
        frigateApp.page.getByText(message, { exact: false }),
      ).toBeVisible();
      await expect(
        frigateApp.page.getByText("Palantirmk", { exact: true }),
      ).toBeVisible();
    });
  }
});
