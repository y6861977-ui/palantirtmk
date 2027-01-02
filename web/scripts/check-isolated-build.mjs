import {
  cpSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const web = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const scratch = realpathSync(process.env.WEB_BUILD_CHECK_TMP || tmpdir());
const temporary = mkdtempSync(join(scratch, "palantirmk-web-build-"));
const work = join(temporary, "work");
// Compare the text only: a checkout may carry either line ending.
const licence = (path) => readFileSync(path, "utf8").replaceAll("\r\n", "\n");
try {
  if (licence(join(web, "LICENSE")) !== licence(join(web, "..", "LICENSE"))) {
    throw new Error("web/LICENSE must match the repository LICENSE exactly");
  }
  // Match Dockerfile's web-build COPY web/ ./ without a repository parent.
  cpSync(web, work, {
    recursive: true,
    filter: (source) =>
      ![
        "node_modules",
        "dist",
        "test-results",
        "playwright-report",
        ".vite",
      ].some((name) => source === join(web, name)),
  });
  symlinkSync(
    join(web, "node_modules"),
    join(work, "node_modules"),
    process.platform === "win32" ? "junction" : "dir",
  );
  for (const [entry, args] of [
    ["typescript/bin/tsc", []],
    ["vite/bin/vite.js", ["build", "--base=/BASE_PATH/"]],
  ]) {
    const result = spawnSync(
      process.execPath,
      [join(work, "node_modules", entry), ...args],
      { cwd: work, stdio: "inherit" },
    );
    if (result.error) throw result.error;
    if (result.status !== 0) process.exitCode = result.status || 1;
    if (process.exitCode) break;
  }
} finally {
  if (resolve(dirname(temporary)) !== resolve(scratch))
    throw new Error("Unexpected temporary build path");
  rmSync(temporary, { recursive: true, force: true });
}
