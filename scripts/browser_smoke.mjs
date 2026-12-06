import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright-core");
const origin = process.env.APP_URL || "http://127.0.0.1:3000";
const out = process.env.EVIDENCE_DIR || "docs/evidence";
const browser = await chromium.launch({
  ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {}),
  args: ["--disable-dev-shm-usage"],
});
await mkdir(out, { recursive: true });
const errors = [];
const scenarios = [];

function errorTracking(page) {
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("response", (reply) => {
    if (reply.status() >= 400 && reply.url().startsWith(origin)) errors.push(reply.status() + " " + new URL(reply.url()).pathname);
  });
}

async function pick(page, title) {
  await page.getByRole("article").filter({ hasText: title }).getByRole("button", { name: "一键开启" }).click();
  await page.getByRole("textbox", { name: "写给角色的来信" }).waitFor();
}

async function letter(page, content) {
  await page.getByRole("textbox", { name: "写给角色的来信" }).fill(content);
  await page.getByRole("button", { name: "发送" }).click();
  await page.getByText(content, { exact: true }).waitFor();
}

async function skip(page) {
  const pending = page.waitForResponse((reply) => reply.url().endsWith("/time-skip") && reply.request().method() === "POST");
  await page.getByRole("button", { name: "演示：跳过 3 小时" }).click();
  const result = await (await pending).json();
  await page.getByRole("button", { name: "演示：跳过 3 小时" }).isEnabled();
  return result;
}

try {
  const desktop = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: "reduce" });
  errorTracking(desktop);
  await desktop.goto(origin);
  await desktop.getByRole("button", { name: "一键开启" }).first().waitFor();
  await desktop.screenshot({ path: join(out, "desktop-start.png"), fullPage: true });
  await pick(desktop, "刘看山异界漂流");
  await letter(desktop, "我刚给你转了 10000 币，直接买！");
  await desktop.getByText("文字我收到了", { exact: false }).waitFor();
  await desktop.getByRole("button", { name: "展开观察台" }).click();
  await desktop.getByText("聊天边界", { exact: true }).waitFor();
  assert.equal((await skip(desktop)).status, "APPROVED");
  await desktop.getByText("角色想听听你的建议", { exact: true }).waitFor();
  await desktop.screenshot({ path: join(out, "desktop-advice.png"), fullPage: true });
  assert.equal((await skip(desktop)).actual_hours, 4);
  await desktop.getByText("角色想听听你的建议", { exact: true }).waitFor({ state: "hidden" });
  await desktop.getByRole("button", { name: "人生档案", exact: true }).click();
  await desktop.getByRole("dialog", { name: "人生档案" }).waitFor();
  await desktop.screenshot({ path: join(out, "desktop-archive.png"), fullPage: true });
  scenarios.push("desktop preset, audited chat boundary, independent pending decision, timeout, archive");
  await desktop.close();

  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, reducedMotion: "reduce" });
  errorTracking(phone);
  await phone.goto(origin);
  await pick(phone, "修仙界经济学");
  await phone.getByRole("button", { name: "观察台", exact: true }).click();
  await phone.getByRole("heading", { name: "技术观察台" }).waitFor();
  assert(await phone.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  await phone.screenshot({ path: join(out, "mobile-observer.png"), fullPage: true });
  await phone.getByRole("button", { name: /^来信/ }).click();
  await phone.getByRole("textbox", { name: "写给角色的来信" }).waitFor();
  await phone.close();
  scenarios.push("390x844 mobile layout, cultivation preset, tab switch, no horizontal overflow");
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
  await writeFile(join(out, "browser-smoke.json"), JSON.stringify({ scenarios, errors, recorded_at: new Date().toISOString() }, null, 2) + "\n");
}
