import { test, expect } from "../fixtures/frigate-test";
import { viewerProfile } from "../fixtures/mock-data/profile";

test.describe("Simple product interface @high @mobile", () => {
  test("all primary menu links fit a narrow desktop window", async ({
    frigateApp,
  }) => {
    test.skip(frigateApp.isMobile, "Phone uses the bottom navigation");
    await frigateApp.page.setViewportSize({ width: 390, height: 844 });
    await frigateApp.goto("/");
    const nav = frigateApp.page.getByTestId("topbar").getByRole("navigation");
    for (const name of [
      "Cameras",
      "Archive",
      "Search",
      "Downloads",
      "Settings",
    ]) {
      const link = nav.getByRole("link", { name, exact: true });
      await expect(link).toBeVisible();
      const box = await link.boundingBox();
      const container = await nav.boundingBox();
      expect(box!.x).toBeGreaterThanOrEqual(container!.x);
      expect(box!.width).toBeGreaterThanOrEqual(44);
      expect(box!.height).toBeGreaterThanOrEqual(44);
      expect(box!.x + box!.width).toBeLessThanOrEqual(
        container!.x + container!.width,
      );
    }
  });
  test("camera deletion names the camera rather than its internal code", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      config: { cameras: { front_door: { friendly_name: "Вход в магазин" } } },
    });
    await frigateApp.goto("/settings?page=cameraManagement");
    await frigateApp.page
      .getByRole("button", { name: "Delete Camera", exact: true })
      .click();
    const dialog = frigateApp.page.getByRole("dialog");
    await dialog.getByRole("combobox").click();
    await frigateApp.page
      .getByRole("option", { name: "Вход в магазин" })
      .click();
    await dialog.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(dialog).toContainText("Вход в магазин");
    await expect(dialog).not.toContainText("front_door");
  });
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
    await frigateApp.page
      .getByTestId("camera-disabled-summary")
      .locator("summary")
      .click();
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
    await frigateApp.page
      .getByTestId("camera-disabled-summary")
      .locator("summary")
      .click();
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
    // the settings page slides in on a phone, so measure until it stands still
    await expect(async () => {
      for (const button of await user.getByRole("button").all()) {
        const box = await button.boundingBox();
        expect(box!.x).toBeGreaterThanOrEqual(0);
        expect(box!.x + box!.width).toBeLessThanOrEqual(390);
      }
    }).toPass({ timeout: 5_000 });
  });
});

test.describe("Smart search availability @high @mobile", () => {
  test.use({ expectedErrors: [/400/] });
  test("a muted server notice still makes smart search unavailable", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({
      notices: [{ kind: "smart_search_unavailable", muted_at: 1 }],
    });
    await frigateApp.goto("/explore");
    await expect(
      frigateApp.page.getByRole("heading", {
        name: "Smart search is unavailable",
      }),
    ).toBeVisible();
    await frigateApp.page.route(/\/api\/notices(?:\?.*)?$/, (route) =>
      route.fulfill({ json: [] }),
    );
    await frigateApp.page.getByRole("button", { name: "Check again" }).click();
    await expect(
      frigateApp.page.getByRole("heading", {
        name: "Smart search is unavailable",
      }),
    ).toHaveCount(0);
  });
  test("a viewer sees the refused search without fetching administrator notices", async ({
    frigateApp,
  }) => {
    await frigateApp.installDefaults({ profile: viewerProfile() });
    const noticeCalls: string[] = [];
    frigateApp.page.on("request", (request) => {
      if (request.url().includes("/api/notices"))
        noticeCalls.push(request.url());
    });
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
    await frigateApp.goto("/explore?query=person");
    await expect(
      frigateApp.page.getByRole("heading", {
        name: "Smart search is unavailable",
      }),
    ).toBeVisible();
    expect(noticeCalls).toEqual([]);
    await frigateApp.page.route("**/api/events/search**", (route) =>
      route.fulfill({ json: [] }),
    );
    await frigateApp.page.getByRole("button", { name: "Check again" }).click();
    await expect(
      frigateApp.page.getByRole("heading", {
        name: "Smart search is unavailable",
      }),
    ).toHaveCount(0);
  });
});

test.describe("Refused passwords @high @mobile", () => {
  test.use({ expectedErrors: [/400/] });
  test("the server's reason is shown in Russian in the users table", async ({
    frigateApp,
  }) => {
    await frigateApp.page.addInitScript(() =>
      localStorage.setItem("frigate-ui-language", "ru"),
    );
    await frigateApp.installDefaults({
      users: [{ username: "warehouse", role: "viewer" }],
    });
    await frigateApp.page.route("**/api/users/warehouse/password", (route) =>
      route.fulfill({
        status: 400,
        json: { message: "Password is easy to guess", reason: "predictable" },
      }),
    );
    await frigateApp.goto("/settings?page=users");
    await frigateApp.page
      .getByRole("row")
      .filter({ hasText: "warehouse" })
      .getByRole("button", { name: "Пароль" })
      .click();
    const dialog = frigateApp.page.getByRole("dialog");
    const inputs = dialog.locator('input[type="password"]');
    await inputs.nth(0).fill("qwertyuiop2026");
    await inputs.nth(1).fill("qwertyuiop2026");
    await dialog.getByRole("button", { name: "Сохранить" }).click();
    await expect(dialog).toContainText("Пароль легко угадать.");
    await expect(dialog).not.toContainText("Password is easy to guess");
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
