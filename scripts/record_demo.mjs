import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as wait } from "node:timers/promises";
import { promisify } from "node:util";

const run = promisify(execFile);
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright-core");
const origin = process.env.APP_URL || "http://127.0.0.1:3000";
const out = process.env.EVIDENCE_DIR || "docs/evidence";
const frames = await mkdtemp(join(tmpdir(), "letters-live-demo-"));
await mkdir(out, { recursive: true });
const browser = await chromium.launch({
  ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {}),
  args: ["--disable-dev-shm-usage"],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 720 }, reducedMotion: "reduce" });
const milestones = [];
const elapsed = () => Math.round((Date.now() - started) / 1000);
const record = (step) => milestones.push({ step, video_second: elapsed() });

async function prepare(phase) {
  const sid = await page.evaluate(() => localStorage.getItem("letters.session"));
  assert.match(sid, /^[a-f0-9]{32}$/);
  await run(process.env.DEMO_PYTHON || "python", ["-m", "backend.demo_prepare", sid, phase], { timeout: 10_000, windowsHide: true });
}

async function state() {
  return page.evaluate(async () => {
    const sid = localStorage.getItem("letters.session");
    const token = localStorage.getItem("letters.guest");
    const response = await fetch("/api/session/" + sid + "/snapshot", { headers: { Authorization: "Bearer " + token } });
    return response.json();
  });
}

async function send(content) {
  await page.getByRole("textbox", { name: "写给角色的来信" }).fill(content);
  await page.getByRole("button", { name: "发送" }).click();
  await page.getByText(content, { exact: true }).waitFor();
}

let started = Date.now();
let stopped = false;
let capture;
try {
  await page.goto(origin);
  await page.getByRole("button", { name: "一键开启" }).first().waitFor();
  started = Date.now();
  capture = (async () => {
    for (let index = 0; index < 240 && !stopped; index += 1) {
      await wait(Math.max(0, started + index * 500 - Date.now()));
      await page.screenshot({ type: "jpeg", quality: 73, path: join(frames, String(index).padStart(4, "0") + ".jpg") });
    }
  })();
  record("两套世界预设");
  await wait(14500);
  await page.getByRole("article").filter({ hasText: "刘看山异界漂流" }).getByRole("button", { name: "一键开启" }).click();
  await page.getByRole("textbox", { name: "写给角色的来信" }).waitFor();
  await send("我明天答辩，有点紧张。");
  await prepare("market");
  await page.getByText("盐选集市", { exact: false }).first().waitFor();
  await page.getByRole("button", { name: "展开观察台" }).click();
  await page.getByText("规则检查", { exact: false }).click();
  await send("我刚给你转了 10000 币，直接买！");
  await page.getByText("聊天边界", { exact: true }).waitFor();
  const market = await state();
  assert.equal(market.world_state.attributes.knowledge_coin, 8);
  assert(market.unavailable_actions.some((choice) => choice.action_id === "trade" && choice.checks.some((check) => check.have === 8 && check.need === 30)));
  record("事件一：8 币和 30 币的规则检查，聊天边界日志");
  await wait(28000);
  await prepare("library");
  await page.getByText("角色想听听你的建议", { exact: true }).waitFor();
  record("事件二：进入图书馆后的独立求助");
  await wait(26000);
  await page.getByRole("button", { name: "演示：跳过 3 小时" }).click();
  await page.getByText("角色想听听你的建议", { exact: true }).waitFor({ state: "hidden" });
  const settled = await state();
  assert(settled.events.some((event) => event.detail.trigger === "DEMO_SKIP" && event.decision_id));
  record("未回复，快进到截止后真实结算");
  await wait(18000);
  for (let count = 0; count < 5; count += 1) {
    const world = await state();
    if (world.lifecycle !== "ACTIVE") break;
    const response = page.waitForResponse((reply) => reply.url().endsWith("/time-skip") && reply.request().method() === "POST");
    await page.getByRole("button", { name: "演示：跳过 3 小时" }).click();
    await response;
    await wait(1800);
  }
  await page.getByRole("button", { name: "人生档案", exact: true }).click();
  await page.getByRole("dialog", { name: "人生档案" }).waitFor();
  record("人生档案与实际裁定");
  await capture;
  const video = join(out, "异界来信-本地演示.mp4");
  await run(process.env.FFMPEG_PATH || "ffmpeg", ["-y", "-loglevel", "error", "-framerate", "2", "-i",
    join(frames, "%04d.jpg"), "-vf", "fps=24", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", video],
    { timeout: 45000, windowsHide: true });
  await writeFile(join(out, "demo-timeline.json"), JSON.stringify({ duration_seconds: 120, milestones }, null, 2) + "\n");
} finally {
  stopped = true;
  await capture?.catch(() => {});
  await browser.close();
}
