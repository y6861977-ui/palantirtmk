/**
 * The screen that replaces the generated admin password -- HIGH tier.
 *
 * The server refuses everything except the profile and the change of the own
 * password until it is changed, so the interface must neither show a page nor
 * send a request that would be refused.
 */

import { test, expect, type FrigateApp } from "../fixtures/frigate-test";
import { adminProfile } from "../fixtures/mock-data/profile";
import { PRODUCT_NAME } from "../../src/branding";

const OLD = "0123456789abcdef0123456789abcdef";
const NEW = "sunny-Harbor-92-lamp";
const REFUSAL = {
  status: 403,
  headers: { "X-Password-Change-Required": "true" },
  body: "",
};

/** Answers like the server while the generated password is in use. */
class FirstPasswordServer {
  /** requests the real server would refuse */
  refused: string[] = [];
  changes: unknown[] = [];
  required = true;
  signedIn = true;

  async install(frigateApp: FrigateApp) {
    const { page } = frigateApp;
    page.on("websocket", (ws) => this.noteSocket(ws.url()));
    await page.routeWebSocket("**/ws", (ws) => {
      this.noteSocket(ws.url());
      ws.onMessage(() => {});
    });
    await page.route("**/api/**", (route) => {
      const url = new URL(route.request().url());
      if (!this.signedIn) {
        return route.fulfill({ status: 401, body: "" });
      }
      if (!this.required) {
        return route.fallback();
      }
      this.refused.push(url.pathname);
      return route.fulfill(REFUSAL);
    });
    await page.route("**/api/profile", (route) => {
      if (!this.signedIn) {
        return route.fulfill({ status: 401, body: "" });
      }
      return route.fulfill({
        json: this.required
          ? {
              username: "admin",
              role: "admin",
              allowed_cameras: [],
              full_camera_access: false,
              password_change_required: true,
            }
          : adminProfile(),
      });
    });
    await page.route("**/api/auth/first_time_login", (route) =>
      route.fulfill({ json: { admin_first_time_login: true } }),
    );
    await page.route("**/api/login", (route) => {
      this.signedIn = true;
      return route.fulfill({ body: "" });
    });
    await page.route("**/api/logout", (route) => {
      this.signedIn = false;
      return route.fulfill({ status: 303, headers: { location: "/login" } });
    });
    await page.route("**/api/users/admin/password", (route) => {
      const body = route.request().postDataJSON();
      this.changes.push(body);
      if (body.old_password !== OLD) {
        return route.fulfill({
          status: 401,
          json: { message: "Current password is incorrect" },
        });
      }
      if (body.password === OLD) {
        return route.fulfill({
          status: 400,
          json: { message: "Same", reason: "same_as_current" },
        });
      }
      if (body.password === "password1234") {
        return route.fulfill({
          status: 400,
          // the real text, which the interface also translates on its own
          json: {
            message:
              "Password is too common or simple; choose a less predictable password",
            reason: "predictable",
          },
        });
      }
      this.required = false;
      return route.fulfill({ json: { success: true } });
    });
  }

  private noteSocket(url: string) {
    if (this.required) {
      this.refused.push(url);
    }
  }
}

async function fill(
  { page }: FrigateApp,
  old: string,
  password: string,
  repeat = password,
) {
  await page.getByLabel("Old password", { exact: true }).fill(old);
  await page.getByLabel("New password", { exact: true }).fill(password);
  await page
    .getByLabel("Repeat the new password", { exact: true })
    .fill(repeat);
  await page.getByRole("button", { name: "Save and continue" }).click();
}

const title = ({ page }: FrigateApp) =>
  page.getByRole("heading", { name: "Choose your own password" });

test.describe("First password @high @mobile", () => {
  // a refused password is a 400 or 401, which the browser prints
  test.use({ expectedErrors: [/40[01]/] });

  let server: FirstPasswordServer;

  test.beforeEach(async ({ frigateApp }) => {
    server = new FirstPasswordServer();
    await server.install(frigateApp);
  });

  test("signing in with it shows only the screen, without errors", async ({
    frigateApp,
    errorCollector,
  }) => {
    const { page } = frigateApp;
    server.signedIn = false;
    await page.goto("/login");
    await page.getByLabel("Username").fill("admin");
    await page.getByLabel("Password").fill(OLD);
    await page.getByRole("button", { name: "Login" }).click();

    await expect(title(frigateApp)).toBeVisible();
    await expect(page.getByText(PRODUCT_NAME, { exact: true })).toBeVisible();
    await expect(page.locator("main [data-product-mark]")).toBeVisible();
    await expect(page.locator("body")).not.toContainText(/frigate/i);
    await expect(page).toHaveURL("/");
    await expect(page.locator("#pageRoot")).toHaveCount(0);
    await page.waitForLoadState("networkidle");
    expect(server.refused).toEqual([]);
    expect(errorCollector.errors).toEqual([]);
  });

  for (const path of ["/review", "/settings", "/config", "/system"]) {
    test(`${path} does not open before the change`, async ({ frigateApp }) => {
      await frigateApp.page.goto(path);
      await expect(title(frigateApp)).toBeVisible();
      await expect(frigateApp.page.locator("#pageRoot")).toHaveCount(0);
      await frigateApp.page.waitForLoadState("networkidle");
      expect(server.refused).toEqual([]);
    });
  }

  test("says why a password is refused", async ({ frigateApp }) => {
    const { page } = frigateApp;
    await page.goto("/");

    await fill(frigateApp, OLD, "short");
    await expect(page.getByText(/password is too short/)).toBeVisible();
    await fill(frigateApp, OLD, NEW, `${NEW}!`);
    await expect(page.getByText("Passwords do not match")).toBeVisible();
    await fill(frigateApp, "", NEW);
    await expect(page.getByText("Enter the old password")).toBeVisible();
    expect(server.changes).toEqual([]);

    await fill(frigateApp, OLD, "password1234");
    await expect(page.getByText(/password is too easy to guess/)).toBeVisible();
    await fill(frigateApp, OLD, OLD);
    await expect(page.getByText(/must differ from the old one/)).toBeVisible();
    await fill(frigateApp, "something else", NEW);
    await expect(page.getByText("The old password is incorrect")).toBeVisible();
    await expect(title(frigateApp)).toBeVisible();
    expect(server.changes).toHaveLength(3);
  });

  test("a changed password opens the page that was asked for", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await page.goto("/review");
    await fill(frigateApp, OLD, NEW);

    await expect(page.locator("#pageRoot")).toBeVisible({ timeout: 10_000 });
    await expect(page).toHaveURL(/\/review/);
    await expect(title(frigateApp)).toHaveCount(0);
    expect(server.changes).toEqual([{ old_password: OLD, password: NEW }]);
    expect(server.refused).toEqual([]);
  });

  test("signing out leads back to the login page", async ({ frigateApp }) => {
    const { page } = frigateApp;
    await page.goto("/");
    // the mocked redirect does not reach the router, so follow it by hand
    const logout = page.waitForRequest("**/api/logout");
    await page.getByRole("link", { name: "Sign out" }).click();
    await logout;
    await page.goto("/");
    await expect(page).toHaveURL("/login");
    await expect(page.getByLabel("Username")).toBeVisible();
  });

  test("a session that ended leads to the login page", async ({
    frigateApp,
  }) => {
    const { page } = frigateApp;
    await page.goto("/");
    await expect(title(frigateApp)).toBeVisible();
    server.signedIn = false;
    await page.route("**/api/users/admin/password", (route) =>
      route.fulfill({ status: 401, body: "<html>401</html>" }),
    );
    await fill(frigateApp, OLD, NEW);
    await expect(page).toHaveURL("/login");
  });

  test("everything fits on the screen", async ({ frigateApp }) => {
    const { page } = frigateApp;
    await page.goto("/");
    await expect(title(frigateApp)).toBeVisible();
    await expect(page.getByRole("link", { name: "Sign out" })).toBeInViewport({
      ratio: 1,
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  });
});

test.describe("First password: reset while a page is open @high", () => {
  test.use({ expectedErrors: [/403/] });

  test("an open page turns into the screen", async ({ frigateApp }) => {
    const { page } = frigateApp;
    const server = new FirstPasswordServer();
    server.required = false;
    await server.install(frigateApp);
    await frigateApp.goto("/review");

    server.required = true;
    // what any page does sooner or later: ask the server for something
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await expect(title(frigateApp)).toBeVisible({ timeout: 15_000 });
  });
});
