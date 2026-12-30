// Optional, offline browser regression. The fixture never opens a listening socket.
const { chromium } = require("playwright");
const { spawn } = require("node:child_process");
const readline = require("node:readline");
const path = require("node:path");
const assert = require("node:assert/strict");
const { once } = require("node:events");
const site = "https://access.example.org";
const errors = [];
const write = process.env.ACPGW_SCREENSHOTS;
let browser, fixture, failures = [], simulateLoss = false;
function setup() {
  fixture = spawn(process.env.PYTHON || "python", [path.join(__dirname, "web_fixture.py")],
    {stdio:["pipe","pipe","pipe"], windowsHide:true});
  const pending = [];
  let diag = "";
  fixture.stderr.on("data", data => diag += String(data).slice(-2000));
  fixture.once("exit", () => {
    for (const waiter of pending) waiter.reject(new Error("Fixture ended: "+diag.slice(-1200)));
  });
  const reader = readline.createInterface({input:fixture.stdout});
  reader.on("line", line => {
    const next = pending.shift();
    try { next.resolve(JSON.parse(line)); }
    catch (err) { next.reject(err); }
  });
  return function send(data) {
    return new Promise((resolve,reject) => {
      if (fixture.exitCode !== null) return reject(new Error("Fixture failed: "+diag.slice(-1000)));
      pending.push({resolve,reject});
      fixture.stdin.write(JSON.stringify(data)+"\n");
    });
  };
}

async function shot(page, name) {
  if (write) {
    await page.mouse.move(2,2);
    await page.screenshot({path:path.join(write,name+".png"),animations:"disabled",
      fullPage: /^(mesh|switch|recovery)-/.test(name)});
  }
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth+1), name+" overflows");
}

async function run(send, width) {
  const small = width<775;
  const context = await browser.newContext({locale:small?"en-US":"ru-RU",
    viewport:{width,height:small?844:920},isMobile:small,hasTouch:small,serviceWorkers:"block"});
  const storm = process.env.ACPGW_BURST === "1";
  let reads = 0, outage = false;
  if (storm) await context.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor() {
        super();
        window.hint = () => this.dispatchEvent(new MessageEvent("refresh",{data:"changed"}));
      }
      close() { window.hint = null; }
    };
  });
  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  page.on("pageerror",error => errors.push(error.message));
  page.on("dialog", dialog => { errors.push("unexpected dialog"); dialog.dismiss(); });
  await context.route("**/*",async route => {
    const req=route.request(), url = new URL(req.url());
    if (req.method()==="GET" && (url.pathname.startsWith("/api/") || url.pathname.startsWith("/control/"))) reads++;
    if (url.origin!==site || url.hash) {
      errors.push("unexpected origin or fragment");
      return route.abort();
    }
    if (url.pathname==="/api/v1/events") return route.fulfill({status:204});
    if (url.pathname==="/api/v1/nodes" && outage) return route.abort("connectionreset");
    try {
      const result = await send({kind:"http",method:req.method(),headers:await req.allHeaders(),
        url:req.url(),body:req.postData()});
      if (result.cookies.length) result.headers["set-cookie"]=result.cookies.join("\n");
      if (simulateLoss && req.method()==="POST" && url.pathname==="/control/v1/tasks") {
        simulateLoss=false;
        return route.abort("connectionreset");
      }
      if (result.status>=400 && ![401,404,409].includes(result.status)) failures.push([url.pathname,result.status]);
      await route.fulfill({status:result.status,headers:result.headers,body:Buffer.from(result.body,"base64")});
    } catch (err) {
      if (!page.isClosed()) { errors.push(err.message); await route.abort().catch(()=>{}); }
    }
  });
  const visible = s => page.locator(s).first().waitFor({state:"visible"});
  const click = s => page.locator(s).first().click();
  async function enroll(reader, fleet = false) {
    const {url}=await send({kind:"invite", reader, fleet});
    await page.goto(url);
    await visible("#gate-code");
    assert.equal(page.url(),site+"/");
    const code=await page.locator("#gate-code").textContent();
    assert.match(code,/^\d{6}$/);
    await send({kind:"confirm",code});
    await visible(".row");
    assert.equal(await page.evaluate(()=>document.cookie),"");
    assert.equal(await page.locator("#gate-code").textContent(),"");
  }
  await page.goto(site+"/");
  await visible("#gate-meta pre");
  await shot(page,"gate-"+width);
  await enroll(false);
  assert.equal(await page.locator(".row").count(),7);
  if (storm) {
    const second=await context.newPage();
    await second.goto(site+"/");
    for (const tab of [page,second]) await tab.waitForFunction(()=>typeof window.hint==="function");
    for (let i=0;i<48;i++) {
      await Promise.all([page.evaluate(()=>window.hint()),second.evaluate(()=>window.hint())]);
      await new Promise(resolve=>setTimeout(resolve,1250));
    }
    assert(reads >= 20 && reads <= 90,"Expected a trailing refresh and a reserve for decisions: "+reads);
    assert.deepEqual(failures,[]);
    await click("#new");
    await page.fill("#prompt","after burst");
    await click("#submit");
    await page.locator(".answer pre").filter({hasText:"after burst"}).waitFor();
    await context.close();
    console.log("OK two tabs, 96 change events in one minute,",reads,"reads and a new turn");
    return;
  }
  await shot(page,"tasks-"+width);
  if (small) await click(".row");
  await visible(".answer");
  await shot(page,"answer-"+width);
  if (small) { await click("#back"); await visible(".row"); }
  await click('[data-filter="attention"]');
  await visible(".row");
  assert.equal(await page.locator(".row").count(),2);
  await click('[data-filter="all"]');
  await visible(".row");
  await click('[data-id="acp_1003"]');
  await page.getByText("<script>alert(1)</script>",{exact:true}).waitFor();
  assert.equal(await page.locator("#turn script, #turn img").count(),0);
  if (small) await click("#back");
  await click("#nodes-tab");
  await visible(".node");
  await visible("#route-path");
  assert.equal(await page.locator("#route-path li").count(),4);
  assert.equal(await page.locator("#route-path .anonymous").count(),2);
  assert.equal(await page.locator("#fleet .node").count(),1);
  assert(!/office|edge|VPS/.test(await page.locator("#computers").innerText()));
  assert((await page.locator("#route-facts").innerText()).includes("34"));
  assert.equal(await page.locator("#mesh-health .mesh-order").count(),0);
  assert.equal(await page.locator("#mesh-health .mesh-checks li").count(),1);
  assert(!/office|edge|unlisted/.test(await page.locator("#mesh-health").textContent()));
  await shot(page,"computers-"+width);
  await click('[data-tab="session"]');
  await shot(page,"device-"+width);
  await click('[data-tab="tasks"]');
  await click("#new");
  await page.fill("#prompt","large-id");
  await shot(page,"compose-"+width);
  await click("#submit");
  await visible(".decision");
  for (const selector of [".decision pre",".decision"]) {
    assert((await page.locator(selector).textContent()).includes("9007199254740993"));
  }
  assert((await page.locator(".decision").textContent()).includes("read · Inspect"));
  await shot(page,"decision-"+width);
  await click(".decision .primary");
  await visible("#confirm");
  const disclosed = await page.locator("#confirm-data").textContent();
  assert(disclosed.includes("read · Inspect") && disclosed.includes("9007199254740993"));
  await click("#accept");
  await page.getByText("yes",{exact:true}).waitFor();
  await click("#turn > .buttons button");
  await page.fill("#prompt","continue this turn");
  await click("#submit");
  await page.locator(".answer pre").filter({hasText:"continue this turn"}).waitFor();
  if (small) await click("#back");
  await click("#new");
  await page.fill("#prompt","wait");
  simulateLoss=true;
  const before = (await send({kind:"count"})).prompts;
  await click("#submit");
  await visible("#turn > .buttons button.danger");
  assert.equal((await send({kind:"count"})).prompts,before+1);
  await click("#turn > .buttons button.danger");
  await click("#accept");
  await visible("#turn .cancelled");
  await click("#lang");
  assert.equal(await page.getAttribute("html","lang"),small?"ru":"en");
  await click('[data-tab="session"]');
  const olderTab = await context.newPage();
  await olderTab.goto(site+"/");
  await olderTab.locator(".row").first().waitFor();
  await click("#device .danger"); await click("#accept");
  await visible("#gate-meta");
  assert.equal((await context.cookies()).filter(item=>item.name.startsWith("__Host-")).length,0);
  await enroll(true);
  await olderTab.locator("#refresh").click();
  await olderTab.locator("#gate-meta").waitFor();
  assert.equal(await olderTab.locator(".row").count(),0);
  await olderTab.close();
  assert.equal(await page.locator("#new").isVisible(),false);
  assert.equal(await page.locator("#nodes-tab").isVisible(),false);
  assert.equal(await page.locator(".row").first().innerText().then(s=>s.includes("continue this turn")),false);
  await send({kind:"revoke"});
  await click("#refresh"); await visible("#gate-meta");
  assert.equal(await page.locator(".row, .answer, .decision").count(),0);
  await enroll(true,true);
  await click("#nodes-tab");
  await visible("#route-path");
  assert.equal(await page.locator("#fleet .node").count(),6);
  assert.equal(await page.locator("#route-path li").count(),4);
  const via=await page.locator("#route-path").innerText();
  assert(via.includes("VPS") && via.includes("office") && via.indexOf("VPS") < via.indexOf("office"));
  const health = page.locator("#mesh-health");
  await visible("#mesh-health .mesh-order");
  await click("#mesh-health summary");
  assert.equal(await health.locator(".mesh-checks li").count(),4);
  assert.equal(await health.locator(".mesh-checks .aged").count(),1);
  assert.equal(await health.locator(".mesh-checks .current-path.reachable").count(),1);
  assert.equal(await health.locator(".mesh-checks .blocked").count(),1);
  const missing = health.locator(".mesh-checks .unmeasured");
  assert.equal(await missing.count(),1);
  assert.match(await missing.locator(".mesh-state").innerText(),/No sample|Нет замера/);
  assert(!/1 (ms|мс)/.test(await missing.innerText()));
  assert.match(await missing.locator("p").innerText(),/Automatic check unavailable|Автоматическая проверка недоступна/);
  assert(!/probe-(?:probe-)?unsupported/.test(await health.innerText()));
  assert(!(await health.innerText()).includes("unlisted"));
  await shot(page,"health-"+width);
  if (write) await health.screenshot({
    path:path.join(write,"checks-"+width+".png"),animations:"disabled"});
  await shot(page,"mesh-"+width);
  if (write) await page.locator("#map").screenshot({
    path:path.join(write,"diagram-other-"+width+".png"),animations:"disabled"});
  await click("#lang");
  assert(await health.locator("details").getAttribute("open") !== null);
  assert.match(await missing.locator(".mesh-state").innerText(),/No sample|Нет замера/);
  assert.match(await missing.locator("p").innerText(),/Automatic check unavailable|Автоматическая проверка недоступна/);
  await shot(page,"switch-"+width);
  if (write) await health.screenshot({
    path:path.join(write,"checks-other-"+width+".png"),animations:"disabled"});
  if (write) await page.locator("#map").screenshot({
    path:path.join(write,"diagram-"+width+".png"),animations:"disabled"});
  assert.equal(await page.locator("#route-target").inputValue(),"home");
  await click("#lang");
  outage = true; await click("#refresh"); await visible("#map.inactive");
  assert.equal(await health.locator(".mesh-checks .aged").count(),4);
  assert.equal(await health.locator(".mesh-checks .current-path").count(),0);
  assert.equal(await page.locator("#fleet .status.online").count(),0);
  outage = false; await click("#refresh"); await visible("#map:not(.inactive)");
  await page.selectOption("#route-target","laptop");
  await visible(".route-recovery");
  await shot(page,"recovery-"+width);
  if (write) await page.locator("#map").screenshot({
    path:path.join(write,"offline-"+width+".png"),animations:"disabled"});
  await click("#lang");
  assert.equal(await page.locator("#route-target").inputValue(),"laptop");
  await visible(".route-recovery");
  if (write) await page.locator("#map").screenshot({
    path:path.join(write,"offline-other-"+width+".png"),animations:"disabled"});
  await click("#lang");
  await send({kind:"restore"});
  await click("#refresh");
  await page.locator("#route-path.direct").waitFor();
  assert.equal(await page.locator("#route-target").inputValue(),"laptop");
  assert.equal(await page.locator("#route-path li").count(),2);
  assert.equal(await page.locator(".route-recovery").count(),0);
  await page.selectOption("#route-target","older");
  assert.equal(await page.locator("#route-path").isVisible(),false);
  await visible(".route-unknown");
  await page.selectOption("#route-target","retired");
  assert.equal(await page.locator("#route-path").isVisible(),false);
  await click('[data-route="office"]');
  assert.equal(await page.locator("#route-target").inputValue(),"office");
  assert.equal(await page.locator("#route-path li").count(),3);
  assert.equal(await page.locator("#new").isVisible(),false);
  await send({kind:"long"}); await click("#refresh");
  await page.locator("#fleet").getByText("設定".repeat(12),{exact:false}).first().waitFor();
  await page.selectOption("#route-target","home");
  assert.equal(await page.locator("#route-path li").count(),5);
  assert.equal(await page.locator("#map img, #fleet img").count(),0);
  await shot(page,"long-"+width);
  await send({kind:"revoke"});
  await click("#refresh");
  await visible("#gate-meta");
  assert.equal(await page.locator("#map *,#fleet *").count(),0);
  await context.close();
  console.log("OK",width,"pair, roles, actions, recovery, scoped map, reconnect, revoke");
}

(async () => {

  try {
    browser = await chromium.launch({headless:true,executablePath:process.env.CHROMIUM || undefined,
      args:["--disable-gpu","--disable-sync","--disable-background-networking","--disable-extensions",
        "--no-default-browser-check","--renderer-process-limit=2"]});
    for (const width of (process.argv.slice(2).map(Number).length ? process.argv.slice(2).map(Number) : [1360,390])) {
      const send = setup();
      try { await run(send,width); }
      catch (err) {
        const page=browser.contexts().at(-1)?.pages().at(-1);
        if (page && write) await page.screenshot({path:path.join(write,"error.png")}).catch(()=>{});
        throw err;
      } finally {
        if (fixture.exitCode===null) {
          const stopped = once(fixture,"exit");
          fixture.stdin.end('{"kind":"quit"}\n');
          await stopped;
        }
      }
    }
    assert.deepEqual(errors,[]); assert.deepEqual(failures,[]);
  } finally {
    if (browser) await browser.close();

  }
})().catch(err=>{console.error(err.message,err.stack?.split("\n").slice(-4),errors,failures); process.exitCode=1;});
