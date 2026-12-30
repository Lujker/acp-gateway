// Optional offline checks. The browser only sees HTML generated in a new temporary directory.
const { chromium } = require("playwright");
const { spawnSync } = require("node:child_process");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const os = require("node:os");
const work = fs.mkdtempSync(path.join(os.tmpdir(), "acp-radio-form-"));
const file = (name) => path.join(work, name);
const messages = [];
let browser;

function run(script, args, status = 0) {
  const cmd = path.resolve(__dirname, "../../scripts", script + ".py");
  const result = spawnSync(process.env.PYTHON || "python", ["-B", cmd, ...args], {
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
    timeout: 10000,
    windowsHide: true,
  });
  assert.equal(result.status, status, result.stderr || String(result.error));
  return result.stdout;
}

async function open(name, width, ...actions) {
  const lang = width < 600 ? "en" : "ru";
  const target = file(name + ".html");
  run("record_radio", ["--lang", lang, ...actions, "--out", target]);
  const page = await browser.newPage({
    offline: true,
    serviceWorkers: "block",
    acceptDownloads: true,
    viewport: { width, height: 830 },
    isMobile: width < 600,
    hasTouch: width < 600,
    colorScheme: width < 600 ? "dark" : "light",
  });
  const url = pathToFileURL(target).href;
  page.setDefaultTimeout(4000);
  page.on("pageerror", (err) => messages.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") messages.push(msg.text());
  });
  await page.route("**/*", (route) => {
    if (route.request().url() === url) return route.continue();
    messages.push("unexpected request");
    return route.abort();
  });
  await page.goto(url);
  assert.equal(await page.locator("html").getAttribute("lang"), lang);
  assert.equal(await page.locator("#save").count(), 1);
  return page;
}

async function layout(page, name) {
  const info = await page.evaluate(() => {
    const controls = [...document.querySelectorAll("input,button,select,textarea")].filter(
      (c) => c.offsetWidth,
    );
    return {
      overflow: document.documentElement.scrollWidth > innerWidth + 1,
      controls: controls.length,
      unlabelled: controls.filter((c) => !c.textContent.trim() && !c.labels?.length).length,
      ids: [...document.querySelectorAll("[id]")].map((c) => c.id),
    };
  });
  assert.equal(info.overflow, false);
  assert.ok(info.controls >= 5);
  assert.equal(info.unlabelled, 0);
  assert.equal(info.ids.length, new Set(info.ids).size);
  if (process.env.ACPGW_SCREENSHOTS) {
    await page.mouse.move(1, 1);
    await page.screenshot({
      path: path.join(process.env.ACPGW_SCREENSHOTS, name + ".png"),
      fullPage: true,
      animations: "disabled",
    });
  }
}

async function save(page, name, status = 0) {
  const ready = page.waitForEvent("download");
  await page.locator("#save").click();
  const download = await ready;
  const target = file(name + ".json");
  assert.match(download.suggestedFilename(), /^radio-(synthetic|hardware|emulator)-[0-9]+\.json$/);
  await download.saveAs(target);
  const raw = fs.readFileSync(target, "utf8");
  assert.equal(raw, await page.locator("#json").inputValue());
  const output = JSON.parse(run("study_radio", [target, "--json"], status));
  return { target, raw, output };
}

async function manual() {
  const p = await open("new", 1160);
  const fill = (id, value) => p.locator("#" + id).fill(String(value));
  const click = (id) => p.locator("#" + id).click();
  const choose = (id, value) => p.locator("#" + id).selectOption(value);
  await layout(p, "radio-form-ru");
  await choose("pair", "android-linux");
  for (const [channel, n] of [
    ["aware", 2],
    ["direct", 2],
    ["lan", 1],
    ["ble", 4],
  ]) {
    await choose("link", channel);
    assert.equal(await p.locator("#role option").count(), n);
  }
  await choose("role", "peripheral-server");
  await choose("phone", "remaining-nWh");
  await choose("peer", "used-mWh");
  await choose("traffic", "app");
  await fill("phone_mw", 120);
  await fill("peer_mw", 240);
  await fill("bytes_per_second", 20);
  await fill("runs", 128);
  await fill("windows", 33);
  await click("new-run");
  assert.equal(await p.locator("#current article,#current .panel").count(), 0);
  assert.equal(await p.locator("#windows:invalid").count(), 1);
  await fill("runs", 1);
  await fill("windows", 2);
  await click("new-run");
  assert.ok(await p.locator("#evidence").isDisabled());
  await choose("setup", "matched");
  await fill("contact", 120);
  await fill("reply", 350);
  await click("record");
  assert.equal(await p.locator("#connection:invalid").count(), 1);
  await fill("connection", 230);
  await fill("reply", 7000);
  await click("record");
  assert.equal(await p.locator("#reply:invalid").count(), 1);
  await fill("reply", 350);
  await click("record");
  await click("miss");
  assert.equal(await p.locator("#progress").textContent(), "2 / 2");
  await click("edit-1");
  await fill("contact", 0);
  await click("record");
  assert.ok(await p.locator("#record").isDisabled());
  for (const phase of ["idle", "trial"]) {
    for (const key of ["ms", "phone-ms", "peer-ms", "traffic-ms"]) await fill(phase + "-" + key, 300000);
    const trial = phase === "trial";
    await fill(phase + "-phone-start", "9223372036854775807");
    await fill(phase + "-phone-end", trial ? "9223372036794775807" : "9223372036804775807");
    await fill(phase + "-peer-start", 0);
    await fill(phase + "-peer-end", trial ? 1520 : 1500);
    await fill(phase + "-traffic-start", trial ? 6000 : 0);
  }
  const input = await save(p, "hand");
  assert.ok(input.raw.includes("9223372036854775807"));
  assert.equal(input.output.runs[0].rates.phone_mw.added, 120);
  assert.equal(input.output.reply_percent, 50);
  assert.equal(input.output.stages.contact.p50_ms, 0);
  await p.close();
  const resumed = await open("resume", 390, "--resume", input.target);
  const next = await save(resumed, "second");
  assert.equal(input.raw, next.raw);
  await resumed.close();
  console.log("OK manual entry, validation, 63-bit values, independent times, resume");
}

async function interrupted() {
  const p = await open("interrupted", 320);
  await p.locator("#state").selectOption("force-stopped");
  await p.locator("#traffic").selectOption("app");
  await p.locator("#new-run").click();
  await p.locator("#trial-traffic-start").fill("1");
  assert.ok(await p.locator("#new-run").isDisabled());
  await p.locator("#trial-traffic-start").fill("0");
  assert.ok(await p.locator("#new-run").isEnabled());
  await p.locator("#reason").selectOption("revoked");
  assert.ok(await p.locator("#new-run").isDisabled());
  await p.locator("#reason").selectOption("none");
  await p.locator("#contact").fill("45");
  await p.locator("#new-run").click();
  assert.equal(await p.locator("#run").inputValue(), "0");
  await p.locator("#record").click();
  assert.ok(await p.locator("#new-run").isDisabled());
  p.once("dialog", (dialog) => dialog.dismiss());
  await p.locator("#undo").click();
  assert.ok(await p.locator("#new-run").isDisabled());
  p.once("dialog", (dialog) => dialog.accept());
  await p.locator("#undo").click();
  assert.ok(await p.locator("#new-run").isEnabled());
  await p.locator("#miss").click();
  await p.locator("#new-run").click();
  assert.equal(await p.locator("#order").inputValue(), "trial-first");
  await p.locator("#recovery").selectOption("replayed");
  await p.locator("#run").selectOption("0");
  assert.match(await p.locator("#notice").textContent(), /Run 2/);
  assert.equal(await p.locator("#notice.stop").count(), 1);
  await p.locator("#contact").fill("3");
  await p.locator("#go-stop").click();
  assert.equal(await p.locator("#run").inputValue(), "0");
  assert.equal(await p.locator("#contact").inputValue(), "3");
  await p.locator("#clear").click();
  await p.locator("#go-stop").focus();
  await p.keyboard.press("Enter");
  assert.equal(await p.locator("#run").inputValue(), "1");
  assert.equal(await p.locator("#current h2").first().textContent(), "Run 2");
  assert.equal(await p.locator("#go-stop").count(), 0);
  await p.locator("#run").selectOption("0");
  await layout(p, "radio-form-en");
  const { output } = await save(p, "interrupt", 3);
  assert.equal(output.observed, 1);
  assert.deepEqual(output.runs[1].stop, ["replayed"]);
  assert.ok(output.runs[0].issues.includes("unverified-silence"));
  await p.close();
  console.log("OK blocked activity, missing windows, two runs, stop reason, undo");
}

async function example() {
  const p = await open("demo", 1100, "--example");
  await layout(p, "radio-example-ru");
  assert.ok(await p.locator("#evidence").isDisabled());
  const demo = await save(p, "demo");
  const initial = JSON.parse(run("study_radio", ["--example", "--separate-clocks"]));
  assert.deepEqual(JSON.parse(demo.raw), initial);
  await p.close();
  initial.meters.traffic = "unknown";
  for (const row of initial.runs) for (const k of ["idle", "trial"]) row[k].bytes = null;
  initial.plan.windows = 4096;
  initial.plan.runs = 1;
  initial.runs.pop();
  initial.runs[0].events = Array.from({ length: 4096 }, (_, i) => [i]);
  const all = file("many.json");
  fs.writeFileSync(all, JSON.stringify(initial));
  const other = await open("long", 390, "--resume", all);
  assert.ok((await other.locator("#history li").count()) <= 6);
  assert.ok(await other.locator("#record").isDisabled());
  await other.locator("#older").click();
  await other.locator("#newer").click();
  const out = await save(other, "large", 4);
  assert.equal(out.output.observed, 4096);
  assert.equal(out.output.runs[0].meter_ms.trial.traffic, 300055);
  await other.close();
  console.log("OK synthetic provenance, bounded rendering and 4096 windows");
}

async function missingParts() {
  const d = JSON.parse(run("study_radio", ["--example", "--separate-clocks"]));
  const pattern = d.runs[0];
  d.plan.runs = 8;
  d.runs = [];
  for (const name of ["phone", "peer", "traffic"]) d.meters[name] = "unknown";
  for (let i = 0; i < 8; i++) {
    const run = { ...pattern, number: i + 1, order: i % 2 ? "trial-first" : "idle-first" };
    for (const phase of ["idle", "trial"]) {
      run[phase] = {
        ms: i % 2 === 0 ? null : 300000,
        phone: null,
        peer: null,
        bytes: null,
        meter_ms: {
          phone: i & 1 ? 300007 : null,
          peer: i & 2 ? 300018 : null,
          traffic: i & 4 ? 300031 : null,
        },
      };
    }
    d.runs.push(run);
  }
  const input = file("durations.json");
  fs.writeFileSync(input, JSON.stringify(d));
  const p = await open("durations", 360, "--resume", input);
  for (let i = 0; i < 8; i++) await p.locator("#run").selectOption(String(i));
  const saved = await save(p, "durations-after", 4);
  assert.deepEqual(JSON.parse(saved.raw), d);
  await p.close();
  console.log("OK all eight duration masks with missing counters");
}

(async () => {
  try {
    browser = await chromium.launch({
      headless: true,
      executablePath: process.env.CHROMIUM || undefined,
      args: [
        "--disable-gpu",
        "--disable-sync",
        "--disable-background-networking",
        "--disable-extensions",
        "--no-default-browser-check",
        "--renderer-process-limit=1",
      ],
    });
    if (process.argv.includes("--stop-only")) {
      await interrupted();
    } else {
      await manual();
      await interrupted();
      await example();
      await missingParts();
    }
    assert.deepEqual(messages, []);
  } finally {
    if (browser) await browser.close();
    for (const entry of fs.readdirSync(work)) fs.unlinkSync(path.join(work, entry));
    fs.rmdirSync(work);
  }
})().catch((err) => {
  console.error(err.message.slice(0, 320), err.stack?.split("\n").slice(-3), messages);
  process.exitCode = 1;
});
