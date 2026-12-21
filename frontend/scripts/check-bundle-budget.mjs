import { gzipSync } from "node:zlib";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const assetsDirectory = new URL("../dist/assets/", import.meta.url);
const assetPath = decodeURIComponent(assetsDirectory.pathname).replace(
  /^\/([A-Z]:)/,
  "$1",
);
const assets = readdirSync(assetPath);
const javascript = assets.filter((name) => name.endsWith(".js"));
const stylesheets = assets.filter((name) => name.endsWith(".css"));
const entry = javascript.find((name) => /^index-[\w-]+\.js$/.test(name));

if (!entry) {
  throw new Error("Bundle budget check could not find the application entry chunk.");
}

function compressedBytes(file) {
  return gzipSync(readFileSync(join(assetPath, file))).byteLength;
}

function check(label, actual, budget) {
  const formatted = `${(actual / 1024).toFixed(1)} KiB`;
  const limit = `${(budget / 1024).toFixed(0)} KiB`;
  console.log(`${label}: ${formatted} / ${limit}`);
  if (actual > budget) {
    throw new Error(`${label} exceeds the ${limit} compressed bundle budget.`);
  }
}

check("Entry JavaScript (gzip)", compressedBytes(entry), 120 * 1024);
check(
  "All JavaScript chunks (gzip)",
  javascript.reduce((total, file) => total + compressedBytes(file), 0),
  350 * 1024,
);
if (stylesheets.length) {
  check(
    "All CSS chunks (gzip)",
    stylesheets.reduce((total, file) => total + compressedBytes(file), 0),
    80 * 1024,
  );
}
