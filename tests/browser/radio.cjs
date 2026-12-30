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
  const page = await preview(target, width, lang);
  assert.equal(await page.locator("#save").count(), 1);
  return page;
}

async function preview(target, width, lang) {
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
  return page;
}

async function channelMatrix() {
  for (const lang of ["en", "ru"]) {
    const target = file("matrix-" + lang + ".html");
    run("matrix_radio", ["--example", "--lang", lang, "--out", target]);
    const page = await preview(target, 1072, lang);
    const table = page.getByRole("table");
    assert.equal(await table.getByRole("cell").count(), 12);
    assert.equal(await table.getByRole("rowheader").count(), 3);
    assert.equal(await table.getByRole("columnheader").count(), 5);
    assert.equal(await page.locator("article").count(), 1);
    assert.equal(await page.locator("script").count(), 0);
    if (process.env.ACPGW_SCREENSHOTS) {
      await page.screenshot({
        path: path.join(process.env.ACPGW_SCREENSHOTS, "radio-matrix-" + lang + ".png"),
        fullPage: true,
      });
    }
    await page.keyboard.press("Tab");
    assert.equal(await page.locator(":focus").getAttribute("href"), "#android-windows-ble");
    await page.keyboard.press("Enter");
    await page.locator("#android-windows-ble:focus").waitFor();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await page.locator("#grid:focus").waitFor();
    await page.setViewportSize({ width: 320, height: 760 });
    await page.emulateMedia({ colorScheme: "dark" });
    await page.evaluate(() => (document.documentElement.style.fontSize = "160%"));
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
    assert.equal(await table.getByRole("cell").count(), 12);
    await page.close();
  }
  const trial = JSON.parse(run("study_radio", ["--example"]));
  trial.runs[0].reason = "revoked";
  const sample = file("stopped.json");
  fs.writeFileSync(sample, JSON.stringify(trial));
  const result = file("stopped.html");
  run("matrix_radio", [sample, sample, "--out", result], 3);
  const stopped = await preview(result, 390, "en");
  assert.equal(await stopped.locator("article").count(), 1);
  assert.match(await stopped.locator(".repeat").innerText(), /#2 = #1/);
  const banner = stopped.locator(".banner.stop");
  assert.match(await banner.innerText(), /Permission revoked/);
  await banner.getByRole("link").click();
  await stopped.locator("#file-1:focus").waitFor();
  await stopped.close();
  console.log("OK channel matrix, two languages, narrow layout, keyboard, stop and duplicate");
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

async function budget() {
  const d = JSON.parse(run("study_radio", ["--example", "--separate-clocks"]));
  const row = d.runs[1];
  d.runs = [row];
  Object.assign(row, { number: 1, events: [[0, 7, 42]], order: "idle-first" });
  Object.assign(d.plan, {
    runs: 3,
    windows: 3,
    window_ms: 1000,
    slack_ms: 1,
    phone_mw: 120,
    peer_mw: 240,
    bytes_per_second: 20,
  });
  row.trial.bytes = 6000;
  const seed = file("limits.json");
  fs.writeFileSync(seed, JSON.stringify(d));
  const p = await open("limits", 1100, "--resume", seed);
  const control = (key) => p.locator("#" + key);
  const fill = (key, value) => control(key).fill(String(value));
  const state = (key) => control("limit-" + key).getAttribute("data-state");
  const trial = "trial-phone-end";
  // Exercise raw, uncommitted inputs and a change of one nWh in 63-bit readings.
  for (const phase of ["idle", "trial"]) {
    await fill(phase + "-phone-start", "9223372036854775807");
    await fill(phase + "-phone-end", phase === "idle" ? "9223372036804775807" : "9223372036794775807");
  }
  assert.ok(await control("new-run").isEnabled());
  await fill(trial, "9223372036794775806");
  assert.ok(await control("new-run").isDisabled(), "one nWh over the limit must stop the run");
  assert.ok(await control("record").isDisabled());
  assert.ok(await control("miss").isDisabled());
  assert.match(await control("notice").textContent(), /Замер 1.*Телефон/);
  assert.equal(await state("phone_mw"), "over-budget");
  assert.equal(await state("peer_mw"), "at-limit");
  assert.equal(await state("bytes_per_second"), "at-limit");
  assert.equal(await control("reason").inputValue(), "none");
  assert.ok(await control(trial).evaluate((x) => x === document.activeElement));
  await control("edit-0").click();
  await fill("reply", 43);
  await control("record").click();
  assert.ok(await control("record").isDisabled());
  const excess = await save(p, "excess", 3);
  assert.deepEqual(excess.output.runs[0].stop, ["phone_mw.over-budget"]);
  assert.ok(excess.raw.includes("9223372036794775806"));
  assert.deepEqual(JSON.parse(excess.raw).runs[0].events, [[0, 7, 43]]);
  await fill("trial-peer-end", "");
  assert.equal(await state("peer_mw"), "unavailable");
  assert.equal(await state("phone_mw"), "over-budget");
  await control("save").click();
  assert.equal(await p.locator("#notice.stop").count(), 1);
  assert.ok(await control("trial-peer-end").evaluate((x) => !x.validity.valid));
  await fill("trial-peer-end", row.trial.peer[1]);
  await fill("trial-phone-ms", 300002);
  assert.equal(await state("phone_mw"), "meter-drift");
  assert.ok(await control("new-run").isEnabled());
  await fill("trial-phone-ms", 300000);
  await fill(trial, "9223372036794775807");
  assert.equal(await state("phone_mw"), "at-limit");
  await fill("trial-traffic-ms", 299999);
  assert.equal(await state("bytes_per_second"), "over-budget");
  assert.ok(await control("new-run").isDisabled());
  await control("setup").selectOption("charging");
  assert.equal(await state("bytes_per_second"), "setup.charging");
  assert.ok(await control("new-run").isEnabled());
  await control("setup").selectOption("matched");
  await fill("trial-traffic-ms", 300000);
  await fill("trial-peer-end", row.trial.peer[1] + 1);
  assert.equal(await state("peer_mw"), "over-budget");
  await fill("trial-phone-ms", "");
  assert.equal(await state("phone_mw"), "meter-time-unavailable");
  await fill("trial-traffic-start", 5700);
  assert.equal(await state("bytes_per_second"), "within");
  await layout(p, "radio-budget-run");
  if (process.env.ACPGW_SCREENSHOTS)
    await control("budget").screenshot({
      path: path.join(process.env.ACPGW_SCREENSHOTS, "radio-budget-ru.png"),
    });
  const peer = await save(p, "peer", 3);
  assert.deepEqual(peer.output.runs[0].stop, ["peer_mw.over-budget"]);
  await p.close();
  const narrow = await open("resumed-stop", 320, "--resume", peer.target);
  assert.ok(await narrow.locator("#new-run").isDisabled());
  assert.match(await narrow.locator("#notice").textContent(), /Run 1.*Peer/);
  await layout(narrow, "radio-budget-narrow");
  if (process.env.ACPGW_SCREENSHOTS)
    await narrow
      .locator("#budget")
      .screenshot({ path: path.join(process.env.ACPGW_SCREENSHOTS, "radio-budget-en.png") });
  await narrow.locator("#trial-peer-end").fill(String(row.trial.peer[1]));
  await narrow.locator("#new-run").click();
  assert.equal(await narrow.locator("#run").inputValue(), "1");
  await narrow.locator("#contact").fill("0");
  await narrow.locator("#reason").selectOption("budget");
  // A started observation can be recorded once. It must not be discarded silently.
  assert.ok(await narrow.locator("#record").isEnabled());
  await narrow.locator("#record").click();
  assert.ok(await narrow.locator("#record").isDisabled());
  await narrow.locator("#run").selectOption("0");
  await narrow.locator("#trial-peer-end").fill(String(row.trial.peer[1] + 1));
  assert.match(await narrow.locator("#notice").textContent(), /Run 1.*Peer/);
  await narrow.locator("#run").selectOption("1");
  assert.match(await narrow.locator("#notice").textContent(), /Run 1.*Peer/);
  assert.equal(await narrow.locator("#go-stop").count(), 1);
  assert.ok(await narrow.locator("#miss").isDisabled());
  assert.match(await narrow.locator("#budget").textContent(), /excluded/i);
  const stopped = await save(narrow, "after", 3);
  assert.equal(stopped.output.excluded, 1);
  assert.deepEqual(stopped.output.runs[1].stop, ["budget", "after-stop"]);
  await narrow.close();
  console.log("OK live budgets, 63-bit boundary, drift, draft, recovery and stop order");
}

// Compare the visible form, including every saved row after the first stop,
// with the independent Fraction-based analyzer on the exact same input.
async function budgetParity() {
  let total = 0,
    stopped = 0,
    unknown = 0;
  const keys = ["phone_mw", "peer_mw", "bytes_per_second"];
  for (const [unit, scale] of [
    ["nWh", 1],
    ["uWh", 1000],
    ["mWh", 1000000],
  ]) {
    const d = JSON.parse(run("study_radio", ["--example", "--separate-clocks"]));
    Object.assign(d.meters, { phone: "remaining-" + unit, peer: "used-" + unit });
    Object.assign(d.plan, {
      runs: 128,
      windows: 1,
      window_ms: 900,
      slack_ms: 1,
      phone_mw: 18 * scale,
      peer_mw: 18 * scale,
      bytes_per_second: 20,
    });
    const interval = (trial) => ({
      ms: 1000,
      phone: [200000, trial ? 95000 : 100000],
      peer: [0, trial ? 105000 : 100000],
      bytes: trial ? 27 : 7,
      meter_ms: { phone: 1000, peer: 1000, traffic: 1000 },
    });
    d.runs = Array.from({ length: 128 }, (_, i) => {
      const idle = interval(false),
        trial = interval(true);
      const sample = {
        number: i + 1,
        setup: "matched",
        order: i % 2 ? "trial-first" : "idle-first",
        events: [[0, 1, 2]],
        reason: "none",
        recovery: "same-id",
        idle,
        trial,
      };
      const mode = i % 32;
      const offset = Math.floor(i / 32);
      for (const [j, key] of ["phone", "peer", "traffic"].entries()) {
        const variant = (mode + j * 7) % 32;
        const name = key === "traffic" ? "bytes" : key;
        if (variant === 1) trial[name] = null;
        else if (variant === 2) idle[name] = null;
        else if (variant === 3) idle.meter_ms[key] = null;
        else if (variant === 4) trial.meter_ms[key] = null;
        else if (variant === 5 && j < 2) trial[key] = [10, 10];
        else if (variant === 6 && j < 2) idle[key].reverse();
        else if (variant === 7 && j < 2) trial[key][1] = 0;
        else if (variant === 8) trial[name] = j === 2 ? 0 : idle[name];
        else if (variant === 9) trial[name] = j === 2 ? 1 : j === 1 ? [0, 1] : [2, 1];
        else if (variant >= 10 && variant < 19) {
          idle.meter_ms[key] += ((variant - 10) % 3) - 1;
          trial.meter_ms[key] += Math.floor((variant - 10) / 3) - 1;
        } else if (variant === 19) idle.meter_ms[key] += 2;
        else if (variant === 20) trial.meter_ms[key] -= 2;
        else if (variant === 21) trial.meter_ms[key] += 2;
        else if (variant >= 22) {
          const delta = (variant % 3) - 1;
          if (j === 2) trial.bytes += delta;
          else trial[key][1] += j === 0 ? -delta : delta;
        }
      }
      if (offset === 1) trial.ms++;
      if (offset === 2) idle.ms--;
      if (offset === 3) {
        if (mode < 5) trial.ms += 2;
        else if (mode < 10) idle.ms = null;
        else if (mode < 15) sample.trial = null;
        else if (mode < 20) sample.idle = null;
        else sample.setup = ["changed", "unknown", "clock-reset", "interrupted", "charging"][mode % 5];
      }
      return sample;
    });
    const input = file("grid-" + unit + ".json");
    fs.writeFileSync(input, JSON.stringify(d));
    const expected = JSON.parse(run("study_radio", [input, "--json"], 3));
    const p = await open("grid-" + unit, 390, "--resume", input);
    const rendered = await p.evaluate((keys) => {
      const select = document.getElementById("run");
      return Array.from(select.options, ({ value }) => {
        select.value = value;
        select.dispatchEvent(new Event("change", { bubbles: true }));
        return keys.map((k) => document.getElementById("limit-" + k).dataset.state);
      });
    }, keys);
    assert.equal(rendered.length, 128);
    for (const [i, row] of expected.runs.entries()) {
      for (const [j, key] of keys.entries()) {
        const state = rendered[i][j],
          added = row.rates[key].added;
        const exceeded = row.stop.includes(key + ".over-budget");
        const where = unit + " · " + i + " · " + key + " · " + state;
        assert.equal(state === "over-budget", exceeded, where);
        const comparable = ["at-limit", "within", "over-budget"].includes(state);
        assert.equal(comparable, added !== null, where);
        assert.equal(state === "at-limit", added === d.plan[key], where);
        total++;
        if (exceeded) stopped++;
        if (added === null) unknown++;
      }
    }
    const original = await save(p, "unchanged-" + unit, 3);
    assert.deepEqual(JSON.parse(original.raw), d);
    await p.close();
  }
  assert.ok(stopped > 0 && unknown > 0 && total > stopped + unknown);
  console.log("OK browser vs analyzer", total, "comparisons,", stopped, "over,", unknown, "unavailable");
}

async function interrupted() {
  const p = await open("interrupted", 320);
  await p.locator("#state").selectOption("force-stopped");
  await p.locator("#traffic").selectOption("app");
  await p.locator("#new-run").click();
  await p.locator("#recovery").selectOption("unavailable");
  assert.equal(await p.locator("#recovery option:checked").textContent(), "Unavailable");
  await p.locator("#setup").selectOption("matched");
  for (const phase of ["idle", "trial"]) await p.locator("#" + phase + "-ms").fill("1000");
  assert.match(await p.locator("#limit-bytes_per_second").textContent(), /Reading unavailable/);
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

function pcOutput(win, fields = {}) {
  const reading = {
    scope: win ? "aggregate" : "system",
    remaining: 30000,
    external: false,
    state: "discharging",
    saver: win ? "off" : null,
  };
  const shared = { schema: 1, requested_s: 300, reason: null };
  return {
    ...shared,
    evidence: "local-pc-interval",
    slack_ms: 500,
    bounds: { inner_ms: 300010, outer_ms: 300017, start_span_ms: 4, end_span_ms: 3 },
    power: {
      ...shared,
      evidence: "local-battery",
      source: win ? "winrt-aggregate" : "sysfs",
      first: reading,
      last: { ...reading, remaining: 29950 },
      pair: [30000, 29950],
      ms: 300012,
      meter: win ? "remaining-mWh" : "remaining-uWh",
    },
    traffic: {
      ...shared,
      evidence: "local-interface",
      source: win ? "dotnet-ip" : "sysfs",
      loopback: false,
      confirmed: false,
      rx: 17,
      tx: 5,
      bytes: 22,
      meter: "interface",
      ms: 300013,
      ...fields,
    },
  };
}

async function androidImport() {
  const valid = "ACP-NWH1 20000000000 19940000000 300000 60000000 0";
  const high = "ACP-NWH1 9223372036854775807 9223372036854775806 300000 1 1";
  for (const width of [320, 1072]) {
    const p = await open("phone-" + width, width);
    const ctrl = (id) => p.locator("#" + id);
    await ctrl("pair").selectOption("android-android");
    for (const side of ["phone", "peer"]) await ctrl(side).selectOption("remaining-nWh");
    await ctrl("phone_mw").fill("0");
    await ctrl("new-run").click();
    await ctrl("setup").selectOption("matched");
    await ctrl("idle-ms").fill("300000");
    await ctrl("trial-ms").fill("300000");
    assert.equal(await p.locator(".phone-meter").count(), 4);
    assert.equal(await p.locator(".pc-meter").count(), 0);
    const panel = ctrl("idle-phone-meter");
    await panel.locator("summary").click();
    const paste = ctrl("idle-phone-meter-input");
    const apply = ctrl("idle-phone-meter-apply");
    const preview = ctrl("idle-phone-meter-result");
    for (const wrong of [
      " ",
      valid + " PRIVATE",
      valid + "\n" + valid,
      valid.replace("NWH1", "NWH2"),
      valid.replace("20000000000", "2e10"),
      valid.replace(" 0", " 2"),
      valid.replace("19940000000", "0"),
      valid.replace("19940000000", "19940000001"),
      valid.replace("60000000", "-60000000"),
      valid.replace("300000", "86400001"),
      valid.replace("300000", "0"),
      high.replace("5807", "5808"),
      "x".repeat(97),
      JSON.stringify(pcOutput(true)),
    ]) {
      await paste.fill(wrong);
      assert.ok(await apply.isDisabled());
      assert.doesNotMatch(await preview.textContent(), /PRIVATE/);
    }
    await ctrl("idle-phone-meter-clear").click();
    assert.equal(await paste.inputValue(), "");
    await paste.fill(high);
    assert.match(await preview.textContent(), /9223372036854775806/);
    assert.match(await preview.textContent(), /Включена|On/);
    await ctrl("idle-ms").fill("299499");
    assert.ok(await apply.isDisabled());
    await ctrl("idle-ms").fill("299500");
    assert.ok(await apply.isEnabled());
    await ctrl("idle-ms").fill("300000");
    await ctrl("idle-phone-ms").fill("1");
    assert.ok(await apply.isDisabled());
    await ctrl("idle-phone-ms").fill("");
    await ctrl("order").selectOption("trial-first");
    await ctrl("new-run").click();
    assert.equal(await ctrl("run").inputValue(), "0");
    assert.ok(await paste.evaluate((el) => !el.validity.valid));
    await apply.click();
    assert.equal(await ctrl("idle-phone-start").inputValue(), "9223372036854775807");
    assert.equal(await ctrl("idle-phone-end").inputValue(), "9223372036854775806");
    assert.equal(await ctrl("trial-phone-start").inputValue(), "");
    assert.equal(await ctrl("idle-peer-start").inputValue(), "");
    for (const phase of ["idle", "trial"]) {
      await ctrl(phase + "-peer-meter")
        .locator("summary")
        .click();
      await ctrl(phase + "-peer-meter-input").fill(valid);
      await ctrl(phase + "-peer-meter-apply").click();
      assert.equal(await ctrl(phase + "-peer-start").inputValue(), "20000000000");
      assert.equal(await ctrl(phase + "-peer-end").inputValue(), "19940000000");
      assert.equal(await ctrl(phase + "-peer-ms").inputValue(), "300000");
    }
    await ctrl("trial-phone-meter").locator("summary").click();
    await ctrl("trial-phone-meter-input").fill(valid);
    await layout(p, "phone-meter-" + width);
    await ctrl("trial-phone-meter-apply").click();
    assert.ok(await ctrl("new-run").isDisabled());
    const saved = await save(p, "meter-saved-" + width, 3);
    assert.match(saved.raw, /9223372036854775807,9223372036854775806/);
    assert.doesNotMatch(saved.raw, /ACP-NWH|PRIVATE/);
    assert.equal(saved.output.evidence, "synthetic");
    assert.deepEqual(saved.output.runs[0].stop, ["phone_mw.over-budget"]);
    await p.close();
    const again = await open("phone-resume-" + width, 390, "--resume", saved.target);
    await again.locator("#idle-phone-meter summary").click();
    await again.locator("#idle-phone-meter-input").fill(valid);
    assert.ok(await again.locator("#idle-phone-meter-apply").isDisabled());
    assert.equal(await again.locator("#idle-phone-end").inputValue(), "9223372036854775806");
    await again.close();
  }
  const p = await open("phone-mode", 880);
  await p.locator("#state").selectOption("saver");
  await p.locator("#phone").selectOption("remaining-nWh");
  await p.locator("#peer").selectOption("remaining-nWh");
  await p.locator("#pair").selectOption("android-linux");
  await p.locator("#new-run").click();
  assert.equal(await p.locator(".phone-meter").count(), 2);
  await p.locator("#idle-phone-meter summary").click();
  await p.locator("#idle-phone-meter-input").fill(valid);
  assert.ok(await p.locator("#idle-phone-meter-apply").isDisabled());
  await p.locator("#idle-phone-meter-input").fill(high);
  assert.ok(await p.locator("#idle-phone-meter-apply").isEnabled());
  await p.close();
  console.log("OK Android meter import, two phones, exact counts, saver, duration, budget and resume");
}

async function pcImport() {
  const maximum = "9223372036854775807";
  for (const win of [true, false]) {
    const target = win ? "windows" : "linux";
    const p = await open("pc-" + target, win ? 1060 : 320);
    const ctrl = (id) => p.locator("#" + id);
    await ctrl("pair").selectOption("android-" + target);
    await ctrl("phone").selectOption("remaining-nWh");
    await ctrl("peer").selectOption(win ? "remaining-mWh" : "remaining-uWh");
    await ctrl("traffic").selectOption("interface");
    await ctrl("bytes_per_second").fill("0");
    await ctrl("new-run").click();
    await ctrl("setup").selectOption("matched");
    await ctrl("idle-ms").fill("300000");
    await ctrl("trial-ms").fill("300000");
    await ctrl("trial-phone-start").fill("12345");
    await ctrl("trial-phone-end").fill("12344");
    await ctrl("trial-phone-ms").fill("300035");
    await ctrl("idle-pc").locator("summary").click();
    const paste = ctrl("idle-pc-input");
    const apply = ctrl("idle-pc-apply");
    const data = pcOutput(win);
    const raw = JSON.stringify(data);
    assert.ok(await apply.isDisabled());
    for (const bad of [
      " ",
      raw.slice(1),
      "x".repeat(4097),
      '{"extra":"PRIVATE",' + raw.slice(1),
      raw.replace('{"schema":', '{"schema":1,"schema":'),
      raw.replace('"bytes":22', '"bytes":"22"'),
      raw.replace('"bytes":22', '"bytes":22.0'),
      raw.replace('"bytes":22', '"bytes":-1'),
      raw.replace('"rx":17', '"rx":16'),
      raw.replace('"ms":300012', '"ms":true'),
      raw.replace('"ms":300013', '"ms":300010'),
      raw.replace('"outer_ms":300017', '"outer_ms":300501'),
      raw.replace('"inner_ms":300010', '"inner_ms":299999'),
      raw.replace('"slack_ms":500', '"slack_ms":501'),
      raw.replace('"external":false', '"external":true'),
      raw.replace('"remaining":30000', '"remaining":29998'),
      raw.replace('"reason":null', '"reason":"loopback"'),
      JSON.stringify(pcOutput(!win)),
      JSON.stringify(pcOutput(win, { loopback: true })),
      JSON.stringify(pcOutput(win, { reason: "counter-reset" })),
      JSON.stringify(pcOutput(win, { rx: 0, tx: 0, bytes: 0 })),
    ]) {
      await paste.fill(bad);
      assert.ok(await apply.isDisabled());
      assert.equal(await ctrl("idle-peer-start").inputValue(), "");
      assert.doesNotMatch(await ctrl("idle-pc-result").textContent(), /PRIVATE/);
    }
    await paste.fill(JSON.stringify(pcOutput(win, { confirmed: true, rx: 0, tx: 0, bytes: 0 })));
    assert.ok(await apply.isEnabled());
    await ctrl("idle-pc-clear").click();
    assert.equal(await paste.inputValue(), "");
    await paste.fill(JSON.stringify(data, null, 2));
    assert.ok(await apply.isEnabled());
    await ctrl("idle-ms").fill("299513");
    assert.ok(await apply.isEnabled());
    await ctrl("idle-ms").fill("299512");
    assert.ok(await apply.isDisabled());
    await ctrl("idle-ms").fill("300000");
    assert.ok(await apply.isEnabled());
    await ctrl("idle-peer-ms").fill("1");
    assert.ok(await apply.isDisabled());
    await ctrl("idle-peer-ms").fill("");
    await ctrl("order").selectOption("trial-first");
    await ctrl("new-run").click();
    assert.equal(await ctrl("run").inputValue(), "0");
    assert.ok(await paste.evaluate((el) => !el.validity.valid));
    await apply.click();
    assert.equal(await paste.inputValue(), "");
    assert.equal(await ctrl("idle-peer-start").inputValue(), "30000");
    assert.equal(await ctrl("idle-peer-end").inputValue(), "29950");
    assert.equal(await ctrl("idle-peer-ms").inputValue(), "300012");
    assert.equal(await ctrl("idle-traffic-start").inputValue(), "22");
    assert.equal(await ctrl("idle-traffic-ms").inputValue(), "300013");
    assert.equal(await ctrl("trial-peer-start").inputValue(), "");
    await ctrl("trial-pc").locator("summary").click();
    const entry = ctrl("trial-pc-input");
    const large = raw
      .replace('"rx":17', '"rx":9223372036854775802')
      .replace('"bytes":22', '"bytes":' + maximum);
    await entry.fill(large.replace(maximum, "9223372036854775808"));
    assert.ok(await ctrl("trial-pc-apply").isDisabled());
    await entry.fill(large);
    assert.ok(await ctrl("trial-pc-apply").isEnabled());
    assert.match(await ctrl("trial-pc-result").textContent(), /9223372036854775807/);
    await layout(p, "pc-" + target);
    await ctrl("trial-pc-apply").click();
    assert.ok(await ctrl("new-run").isDisabled());
    assert.equal(await ctrl("trial-traffic-start").inputValue(), maximum);
    assert.equal(await ctrl("trial-phone-start").inputValue(), "12345");
    assert.equal(await ctrl("trial-phone-ms").inputValue(), "300035");
    assert.equal(await ctrl("trial-ms").inputValue(), "300000");
    const saved = await save(p, "pc-out-" + target, 3);
    assert.match(saved.raw, /"bytes":9223372036854775807/);
    assert.doesNotMatch(saved.raw, /PRIVATE|local-pc|local-battery|local-interface|scope|source|rx|tx/);
    assert.equal(saved.output.evidence, "synthetic");
    assert.equal(saved.output.runs[0].stop[0], "bytes_per_second.over-budget");
    await p.close();
    const again = await open("pc-resume-" + target, 390, "--resume", saved.target);
    await again.locator("#idle-pc summary").click();
    await again.locator("#idle-pc-input").fill(raw);
    assert.ok(await again.locator("#idle-pc-apply").isDisabled());
    assert.equal(await again.locator("#trial-traffic-start").inputValue(), maximum);
    await again.close();
  }
  const other = await open("pc-app", 880, "--example");
  assert.equal(await other.locator(".pc-meter").count(), 0);
  await other.close();
  console.log("OK PC meter import, exact bytes, independent phases, malformed data, budget and resume");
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
    if (process.argv.includes("--matrix-only")) {
      await channelMatrix();
    } else if (process.argv.includes("--android-only")) {
      await androidImport();
    } else if (process.argv.includes("--pc-only")) {
      await pcImport();
    } else if (process.argv.includes("--budget-only")) {
      await budget();
    } else if (process.argv.includes("--stop-only")) {
      await interrupted();
    } else {
      await channelMatrix();
      await manual();
      await androidImport();
      await pcImport();
      await budget();
      await budgetParity();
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
