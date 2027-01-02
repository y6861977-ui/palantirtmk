// Collect the license texts of every npm package that ships in the web bundle.
//
// Usage: node scripts/collect-licenses.mjs <output directory> [fallback directory]
//
// The packages come from package-lock.json, without the ones only needed for
// development, so the list cannot drift away from what is installed. A package
// that carries no license file takes its text from the fallback directory; if
// there is none, the package is listed as missing in index.json.
import { existsSync, mkdirSync, readdirSync, readFileSync } from "node:fs";
import { copyFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const LICENSE_FILE =
  /^(licen[cs]e|copying|notice|copyright|third.?party)[^/]*$/i;
const CODE_FILE = /\.(js|mjs|cjs|ts|json)$/i;

const [output, fallback] = process.argv.slice(2);
if (!output) {
  console.error("usage: collect-licenses.mjs <output> [fallback]");
  process.exit(2);
}

const lock = JSON.parse(readFileSync("package-lock.json", "utf8"));
rmSync(output, { recursive: true, force: true });
mkdirSync(output, { recursive: true });

const packages = [];
for (const [path, entry] of Object.entries(lock.packages)) {
  // optional platform packages are in the lock file but not on disk
  if (!path || entry.dev || !existsSync(join(path, "package.json"))) {
    continue;
  }
  const manifest = JSON.parse(readFileSync(join(path, "package.json"), "utf8"));
  const id = `${manifest.name}@${manifest.version}`;
  if (packages.some((item) => item.id === id)) {
    continue;
  }

  const folder = id.replaceAll("/", "+");
  const files = readdirSync(path).filter(
    (file) => LICENSE_FILE.test(file) && !CODE_FILE.test(file),
  );
  const sources = files.map((file) => [join(path, file), file]);
  const spare = `${manifest.name.replaceAll("/", "+")}.txt`;
  if (!sources.length && fallback && existsSync(join(fallback, spare))) {
    sources.push([join(fallback, spare), "LICENSE.txt"]);
  }

  if (sources.length) {
    mkdirSync(join(output, folder), { recursive: true });
  }
  for (const [from, name] of sources) {
    copyFileSync(from, join(output, folder, name));
  }

  const declared = manifest.license ?? manifest.licenses ?? entry.license;
  const repository = manifest.repository?.url ?? manifest.repository;
  packages.push({
    id,
    license:
      typeof declared === "string" ? declared : JSON.stringify(declared ?? ""),
    source: repository ?? manifest.homepage ?? "",
    texts: sources.map(([, name]) => `${folder}/${name}`),
  });
}

packages.sort((a, b) => (a.id < b.id ? -1 : 1));
writeFileSync(
  join(output, "index.json"),
  JSON.stringify(packages, null, 2) + "\n",
);

const missing = packages.filter((item) => !item.texts.length);
console.log(`${packages.length} packages, ${missing.length} without a text`);
for (const item of missing) {
  console.log(`missing: ${item.id} (${item.license}) ${item.source}`);
}
