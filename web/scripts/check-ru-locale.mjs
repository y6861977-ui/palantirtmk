#!/usr/bin/env node
/**
 * Checks the Russian translation against English:
 *   - every English key exists in Russian and is not empty;
 *   - plural keys have all Russian forms (one, few, many, other);
 *   - the {{placeholders}} are the same in both languages.
 *
 * PENDING lists the gaps that are known and left for a later change. An entry
 * may stay here after its key is translated; remove it when convenient.
 */

import { existsSync, readFileSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const LOCALES = resolve(
  process.argv[2] ??
    join(dirname(fileURLToPath(import.meta.url)), "..", "public", "locales"),
);
const FORMS = ["one", "few", "many", "other"];
const PLURAL = /_(zero|one|two|few|many|other)$/;

const PENDING = {
  "common.json": ["menu.language.srLatn", "menu.live.cameras.count_other"],
  "components/player.json": ["videoUnavailable"],
  "views/live.json": [
    "twoWayTalk.requiresWebRTC",
    "twoWayTalk.error.microphone",
    "twoWayTalk.error.refused",
    "camera.turnOn",
    "camera.turnOff",
    "recording.disabledInConfig",
    "stream.auto.label",
    "stream.auto.tips",
    "stream.auto.selected",
    "stream.auto.floorLabel",
    "stream.auto.retry",
    "stream.auto.reason.bandwidth",
    "stream.auto.reason.codec",
    "stream.auto.reason.saveData",
    "stream.auto.reason.floor",
    "stream.debug.technology",
    "stream.lowBandwidth.force.label",
    "stream.lowBandwidth.force.desc",
    "stream.metadata.loading",
    "stream.mode",
    "stream.technology.description",
    "stream.technology.name.mse",
    "stream.technology.name.webrtc",
    "stream.technology.name.jsmpeg",
    "stream.technology.name.debug",
    "stream.technology.tips.mse",
    "stream.technology.tips.webrtc",
    "stream.technology.unavailable.browser",
    "stream.technology.unavailable.not-configured",
    "stream.technology.unavailable.notConfiguredOptional",
    "stream.technology.unavailable.unreachable",
    "stream.technology.unavailable.video-codec",
    "stream.technology.unavailable.audio-codec",
    "stream.technology.unavailable.checking",
    "cameraSettings.camera",
  ],
};

// Russian uses "_one" for 21, 31 and 101 too, so it needs {{count}} like the
// other forms. These texts are only ever shown for exactly 1.
const ONE_WITHOUT_NUMBER = {
  "components/dialog.json": ["export.time.lastHour_one"],
};

function flatten(node, prefix = "", out = new Map()) {
  for (const [key, value] of Object.entries(node)) {
    if (value !== null && typeof value === "object") {
      flatten(value, `${prefix}${key}.`, out);
    } else {
      out.set(prefix + key, String(value));
    }
  }
  return out;
}

function load(lang, file) {
  const path = join(LOCALES, lang, file);
  return existsSync(path)
    ? flatten(JSON.parse(readFileSync(path, "utf8")))
    : new Map();
}

function placeholders(text) {
  const names = [...text.matchAll(/\{\{\s*([^},\s]+)[^}]*\}\}/g)];
  return [...new Set(names.map((match) => match[1]))].sort().join(", ");
}

const files = readdirSync(join(LOCALES, "en"), { recursive: true })
  .map((file) => String(file).replaceAll("\\", "/"))
  .filter((file) => file.endsWith(".json"))
  .sort();

if (files.length === 0) {
  console.error(`No English locale files found in ${LOCALES}`);
  process.exit(1);
}

const problems = [];

for (const file of files) {
  const en = load("en", file);
  const ru = load("ru", file);
  const pending = new Set(PENDING[file]);

  for (const [key, text] of en) {
    const base = key.replace(PLURAL, "");
    const isPlural =
      base !== key && en.has(`${base}_one`) && en.has(`${base}_other`);
    if (isPlural && !key.endsWith("_other")) continue;

    for (const ruKey of isPlural ? FORMS.map((f) => `${base}_${f}`) : [key]) {
      const translated = ru.get(ruKey);
      if (translated === undefined || (translated === "" && text !== "")) {
        if (!pending.has(ruKey)) {
          problems.push(`${file}: ${ruKey} is missing (en: "${text}")`);
        }
        continue;
      }
      if (ONE_WITHOUT_NUMBER[file]?.includes(ruKey)) continue;
      const expected = placeholders(text);
      const actual = placeholders(translated);
      if (expected !== actual) {
        problems.push(
          `${file}: ${ruKey} has placeholders [${actual}], en has [${expected}]`,
        );
      }
    }
  }
}

if (problems.length > 0) {
  console.error(
    `Russian locale: ${problems.length} problem(s)\n  ${problems.join("\n  ")}`,
  );
  process.exit(1);
}

console.log(`Russian locale: ${files.length} files match English`);
