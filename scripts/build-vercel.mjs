import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT = path.resolve(__dirname, "..");
const STATIC_DIR = path.join(ROOT, "static");
const DIST_DIR = path.join(ROOT, "dist");
const DIST_STATIC = path.join(DIST_DIR, "static");

const rawApiBase =
  process.env.API_BASE_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  process.env.VITE_API_BASE_URL ||
  "";
const rawWsBase = process.env.WS_BASE_URL || "";

const apiBase = rawApiBase.trim().replace(/\/+$/, "");
const wsBase = rawWsBase.trim().replace(/\/+$/, "");

fs.rmSync(DIST_DIR, { recursive: true, force: true });
fs.mkdirSync(DIST_STATIC, { recursive: true });
fs.cpSync(STATIC_DIR, DIST_STATIC, { recursive: true });
fs.copyFileSync(path.join(STATIC_DIR, "index.html"), path.join(DIST_DIR, "index.html"));

const FAVICON_SVG =
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">' +
  '<rect width="32" height="32" rx="7" fill="#06b6d4"/>' +
  '<path d="M18 4L8 18h7l-2 10 11-14h-7z" fill="#080c14"/>' +
  "</svg>\n";
fs.writeFileSync(path.join(DIST_DIR, "favicon.ico"), FAVICON_SVG, "utf-8");

const configContent =
  `// Generated at build time by scripts/build-vercel.mjs\n` +
  `window.ASLAN_CONFIG = ${JSON.stringify({ apiBase, wsBase }, null, 2)};\n`;
fs.writeFileSync(path.join(DIST_STATIC, "js", "config.js"), configContent, "utf-8");

if (!apiBase) {
  console.warn(
    "[build-vercel] Warning: API_BASE_URL is empty; frontend will call same-origin /api and /ws."
  );
} else {
  console.log(`[build-vercel] Built static bundle in dist/ targeting backend: ${apiBase}`);
}
