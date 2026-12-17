// Renders visuals.html to the PNGs in assets/. Needs Node and playwright (or playwright-core
// with PLAYWRIGHT_CHROMIUM set to a Chromium binary):  node assets/src/render.mjs
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const here = path.dirname(fileURLToPath(import.meta.url));
const out = path.resolve(here, "..");
const page_url = (id, theme) => `file://${path.join(here, "visuals.html")}?id=${id}&theme=${theme}`;
const shots = [
  ["logo", "light", "agent-eta-logo-light.png", 2, true],
  ["logo", "dark", "agent-eta-logo-dark.png", 2, true],
  ["how", "light", "agent-eta-how-it-works.png", 1],
  ["accuracy", "light", "agent-eta-accuracy.png", 1],
  ["install", "light", "agent-eta-install.png", 1],
  ["social", "light", "agent-eta-social.png", 0.8],
  ["icon", "light", "../.claude-plugin/icon.png", 1, ".appicon"],
];
const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM || undefined });
for (const [id, theme, file, scale, element] of shots) {
  const page = await browser.newPage({ viewport: { width: 1600, height: 1100 }, deviceScaleFactor: scale });  // social: 1600x800 at 0.8 = 1280x640, GitHub's social preview size
  await page.goto(page_url(id, theme));
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(150);
  const target = element ? page.locator(typeof element === "string" ? element : ".logo") : page.locator(".frame");
  await target.screenshot({ path: path.join(out, file), omitBackground: element === true });
  await page.close();
  console.log("wrote", file);
}
// The animation: one PNG per frame, joined into a GIF with ffmpeg if it is installed.
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { execFileSync } from "node:child_process";
for (const theme of ["light", "dark"]) {
  const frames = mkdtempSync(path.join(tmpdir(), "agent-eta-frames-"));
  const page = await browser.newPage({ viewport: { width: 960, height: 520 }, deviceScaleFactor: 1 });
  await page.goto(page_url("anim", theme) + "&f=0");
  await page.evaluate(() => document.fonts.ready);
  const last = 150;
  for (let f = 0; f <= last; f++) {
    await page.evaluate(n => { document.getElementById("root").innerHTML = anim(n); }, f);
    await page.locator(".animwrap").screenshot({ path: path.join(frames, `f${String(f).padStart(4, "0")}.png`) });
  }
  await page.close();
  const gif = path.join(out, `agent-eta-demo-${theme}.gif`);
  execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-framerate", "10", "-i", path.join(frames, "f%04d.png"),
    "-vf", "scale=760:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=none",
    "-loop", "0", gif]);
  console.log("wrote", path.basename(gif));
}
await browser.close();
