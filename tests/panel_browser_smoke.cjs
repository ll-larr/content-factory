/* Optional Chrome smoke. Run from the repository root:
 *   node tests/panel_browser_smoke.cjs
 * Node 22+, installed Chrome, the project Python and ffmpeg are required.
 * Override executables with CHROME_PATH and CF_SMOKE_PYTHON if needed.
 * The browser profile, server and fixtures are disposable; screenshots and
 * report.json are retained in a separate directory under the system temp root.
 */
"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const readline = require("node:readline");
const { setTimeout: delay } = require("node:timers/promises");

const repo = path.resolve(__dirname, "..");
const firstUnit = '[data-prod="section"][data-section="plan"]';
const episodePlan = "#prod-content";
const dialog = "#veil:not([hidden]) [role=dialog]";
const frames = [[1440, 960], [390, 844]];

async function poll(description, read, timeout = 20_000) {
  const until = Date.now() + timeout;
  let observed;
  while (Date.now() < until) {
    observed = await read();
    if (observed) return observed;
    await delay(80);
  }
  throw new Error(`Timed out waiting for ${description}`);
}

function safeEnv() {
  const allowed = new Set(["PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP", "TMPDIR",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "LOCALAPPDATA", "APPDATA", "USERPROFILE", "LANG"]);
  return { ...Object.fromEntries(Object.entries(process.env).filter(([name]) => allowed.has(name.toUpperCase()))),
    PYTHONIOENCODING: "utf-8", PYTHONUNBUFFERED: "1" };
}

async function chromePath() {
  const options = [process.env.CHROME_PATH,
    ...[process.env.ProgramFiles, process.env["ProgramFiles(x86)"], process.env.LOCALAPPDATA]
      .filter(Boolean).map(root => path.join(root, "Google", "Chrome", "Application", "chrome.exe")),
    "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"];
  for (const option of options.filter(Boolean)) {
    try { await fs.access(option); return option; }
    catch (error) { if (error.code !== "ENOENT") throw error; }
  }
  throw new Error("Set CHROME_PATH to an installed Chrome executable");
}

function startProcess(executable, args) {
  const child = spawn(executable, args, { cwd: repo, env: safeEnv(), windowsHide: true,
    stdio: ["ignore", "pipe", "pipe"] });
  const output = [];
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", data => output.push(data.slice(-4_000)));
  child.on("error", error => output.push(String(error)));
  return { child, output };
}

async function stopProcess(processInfo) {
  const child = processInfo?.child;
  if (!child || child.exitCode !== null || child.signalCode !== null || !child.pid) return;
  child.kill();
  await Promise.race([new Promise(resolve => child.once("exit", resolve)), delay(3000)]);
}

async function startFixtureServer(python, work, remember) {
  const server = startProcess(python, [path.join(__dirname, "panel_smoke_server.py"), work]);
  remember(server);
  let metadata;
  readline.createInterface({ input: server.child.stdout }).on("line", line => {
    if (line.startsWith('{"url":')) metadata = JSON.parse(line);
  });
  return poll("local fixtures", () => {
    if (server.child.exitCode !== null || !server.child.pid) throw new Error(server.output.join("") || "Fixture server exited");
    return metadata;
  }, 90_000);
}

class CDP {
  constructor(socket) {
    this.socket = socket;
    this.pending = new Map();
    this.listeners = new Map();
    this.next = 0;
    socket.addEventListener("message", event => {
      const {id, result, error, method, params} = JSON.parse(String(event.data));
      if (id !== undefined) {
        const pending = this.pending.get(id);
        if (!pending) return;
        this.pending.delete(id);
        clearTimeout(pending.timer);
        if (error) pending.reject(new Error(error.message));
        else pending.resolve(result);
      } else {
        for (const listener of this.listeners.get(method) || []) listener(params);
      }
    });
    socket.addEventListener("close", () => {
      for (const {timer, reject} of this.pending.values()) {
        clearTimeout(timer);
        reject(new Error("Chrome closed its DevTools connection"));
      }
      this.pending.clear();
    });
  }

  static async connect(url) {
    const socket = new WebSocket(url);
    await new Promise((resolve, reject) => {
      socket.addEventListener("open", resolve, {once: true});
      socket.addEventListener("error", () => reject(new Error("DevTools WebSocket unavailable")), {once: true});
    });
    return new CDP(socket);
  }

  call(method, params = {}) {
    const id = ++this.next;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`Chrome command timed out: ${method}`));
      }, 20_000);
      this.pending.set(id, {resolve, reject, timer});
      this.socket.send(JSON.stringify({id, method, params}));
    });
  }

  on(method, listener) {
    if (!this.listeners.has(method)) this.listeners.set(method, []);
    this.listeners.get(method).push(listener);
  }
}

async function startChrome(chrome, profile, remember) {
  const browser = startProcess(chrome, ["--headless=new", "--remote-debugging-port=0",
    "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
    "--disable-sync", "--disable-extensions", "--no-proxy-server", "--no-pings",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", `--user-data-dir=${profile}`, "about:blank"]);
  remember(browser);
  const port = await poll("Chrome debugging port", async () => {
    if (browser.child.exitCode !== null || !browser.child.pid) throw new Error(browser.output.join("") || "Chrome exited");
    try { return (await fs.readFile(path.join(profile, "DevToolsActivePort"), "utf8")).split("\n")[0]; }
    catch (error) { if (error.code !== "ENOENT") throw error; }
  });
  const debuggerUrl = await poll("page debugger", async () => {
    const result = await fetch(`http://127.0.0.1:${port}/json/list`);
    if (!result.ok) return null;
    return (await result.json()).find(item => item.type === "page")?.webSocketDebuggerUrl;
  });
  return CDP.connect(debuggerUrl);
}

function controls(browser) {
  async function evaluate(callback, args = []) {
    const response = await browser.call("Runtime.evaluate", {expression: `(${callback})(${args.map(a => JSON.stringify(a)).join(",")})`,
      awaitPromise: true, returnByValue: true});
    if (response.exceptionDetails) throw new Error(response.exceptionDetails.exception?.description || response.exceptionDetails.text);
    return response.result.value;
  }

  function present(selector, text = "") {
    return poll(`${selector}${text ? ` contains ${text}` : ""}`, () => evaluate((key, content) => {
      return Array.from(document.querySelectorAll(key)).some(element =>
        element.getClientRects().length > 0 && element.textContent.includes(content));
    }, [selector, text]));
  }

  async function click(selector) {
    await present(selector);
    const point = await poll(`${selector} can be clicked`, () => evaluate(key => {
      const element = Array.from(document.querySelectorAll(key)).find(node => node.getClientRects().length);
      if (!element || element.disabled) return null;
      element.scrollIntoView({block: "center", inline: "nearest"});
      const limits = element.getBoundingClientRect();
      const x = limits.left + limits.width / 2;
      const y = limits.top + limits.height / 2;
      return element.contains(document.elementFromPoint(x, y)) ? {x, y} : null;
    }, [selector]));
    await browser.call("Input.dispatchMouseEvent", {type: "mousePressed", ...point, button: "left", clickCount: 1});
    await browser.call("Input.dispatchMouseEvent", {type: "mouseReleased", ...point, button: "left", clickCount: 1});
  }

  async function change(selector, value) {
    await present(selector);
    const result = await evaluate((key, next) => {
      const element = document.querySelector(key);
      if (element instanceof HTMLSelectElement && !Array.from(element.options).some(option => option.value === next && !option.disabled))
        return {options: Array.from(element.options).map(option => [option.value, option.disabled])};
      element.value = next;
      element.dispatchEvent(new Event("input", {bubbles: true}));
      element.dispatchEvent(new Event("change", {bubbles: true}));
      return {value: element.value};
    }, [selector, value]);
    assert.equal(result.value, value, `Cannot select ${value} in ${selector}: ${JSON.stringify(result)}`);
  }

  const value = selector => evaluate(key => document.querySelector(key)?.value, [selector]);
  const tab = name => click(`.tab[data-tab="${name}"]`);
  const section = name => click(`[data-prod="section"][data-section="${name}"]`);
  const project = name => click(`[data-project=${JSON.stringify(name)}]`);
  const scrollTop = () => evaluate(() => window.scrollTo(0, 0));
  const noDialog = () => poll("dialog closed", () => evaluate(() => document.getElementById("veil").hidden));
  const cancel = async () => { await click("#veil:not([hidden]) button[data-close]"); await noDialog(); };
  return { evaluate, present, click, change, value, tab, section, project, scrollTop, noDialog, cancel };
}

async function snapshot(browser, destination, bounds) {
  const pixels = Buffer.from((await browser.call("Page.captureScreenshot", {format: "png", fromSurface: true,
    captureBeyondViewport: false})).data, "base64");
  await fs.writeFile(destination, pixels);
  if (bounds) assert.deepEqual([pixels.readUInt32BE(16), pixels.readUInt32BE(20)], bounds);
}

async function exercise(browser, fixture, artifacts, report) {
  const gui = controls(browser);
  const images = report.screenshots;
  const writeShot = async (label, size) => {
    const file = path.join(artifacts, `${label}.png`);
    await snapshot(browser, file, size);
    images.push(file);
  };
  const state = async () => {
    const response = await fetch(`${fixture.url}/__smoke/state`);
    assert.equal(response.status, 200);
    return response.json();
  };
  const fit = async name => {
    const sizes = await gui.evaluate(() => {
      const body = document.querySelector("#veil:not([hidden]) .dlg");
      return {viewportWidth: innerWidth, documentWidth: document.documentElement.scrollWidth,
        dialogWidth: body?.getBoundingClientRect().width || 0, dialogClientWidth: body?.clientWidth || 0,
        dialogScrollWidth: body?.scrollWidth || 0};
    });
    report.layout[name] = sizes;
    assert.ok(sizes.documentWidth <= sizes.viewportWidth + 2, `Document overflows in ${name}: ${JSON.stringify(sizes)}`);
    assert.ok(sizes.dialogScrollWidth <= sizes.dialogClientWidth + 2, `Dialog overflows in ${name}: ${JSON.stringify(sizes)}`);
  };
  const noToasts = () => poll("status toasts clear", () => gui.evaluate(() => !document.querySelector(".toast")));
  const noPermission = () => gui.evaluate(() => {
    const grants = Array.from(document.querySelectorAll("[data-grant]"));
    const fields = Array.from(document.querySelectorAll("[data-grant-fields]"));
    return grants.length > 0 && grants.every(box => !box.checked) && fields.every(field => field.hidden)
      && document.querySelector('input[name="limit_usd"]').value === "";
  });
  const initial = await state();

  await browser.call("Emulation.setEmulatedMedia", {features: [{name: "prefers-color-scheme", value: "dark"},
    {name: "prefers-reduced-motion", value: "reduce"}]});
  await browser.call("Emulation.setDeviceMetricsOverride", {width: frames[0][0], height: frames[0][1], deviceScaleFactor: 1, mobile: false});
  await browser.call("Page.navigate", {url: fixture.url});
  await gui.present("#tab-pipe .prod-hero", "Новый проект без исполнителей");
  await gui.present(episodePlan, "Подготовьте раскадровку");
  assert.equal(await gui.evaluate(() => document.querySelectorAll("[data-project]").length), 3);
  await gui.tab("models");
  await gui.present('form[data-model-role="image"]');
  assert.equal(await gui.value('form[data-model-role="image"] select[name="provider"]'), "wangp");
  assert.equal(await gui.value('form[data-model-role="image"] select[name="model"]'), "");
  await gui.tab("pipe");
  report.actions.push("new project opens without selected media models");

  await gui.project(fixture.filled);
  await gui.present("#tab-pipe .prod-hero", "Вечерний вокзал");
  await gui.present(episodePlan, "актуальны");
  await gui.scrollTop();
  await fit("desktop-plan");
  await writeShot("desktop-plan", frames[0]);
  await gui.tab("models");
  await gui.present("#tab-models", "Исполнители и модели");
  const form = 'form[data-model-role="image"]';
  const provider = `${form} select[name="provider"]`;
  const model = `${form} select[name="model"]`;
  assert.equal(await gui.value(provider), "wangp");
  assert.equal(await gui.value(model), fixture.model.model);
  await gui.change(provider, "wavespeed");
  assert.equal(await gui.value(model), "", "Changing provider must clear the previously selected model");
  await gui.change(model, fixture.model.model);
  await gui.click(`${form} button[data-prod="model-reset"]`);
  assert.equal(await gui.value(provider), fixture.model.provider);
  assert.equal(await gui.value(model), fixture.model.model);
  assert.deepEqual((await state()).model, fixture.model);
  assert.deepEqual((await state()).posts, []);
  report.actions.push("same ID appears for two providers, switching clears the choice, cancellation preserves the pair");

  await gui.tab("voices");
  await gui.present("#tab-voices", "Выбрать голос");
  await gui.tab("mixer");
  await gui.present("#tab-mixer", "Микшер");
  await gui.tab("pipe");
  await gui.present(firstUnit);
  await gui.section("cast");
  await gui.present(episodePlan, "Проводник");
  await gui.section("builds");
  await gui.present(".prod-build", "Текущая");
  await gui.section("plan");
  const settings = 'form[data-prod-form="settings"]';
  const mode = `${settings} select[name="autonomy"]`;
  const bypass = `${settings} input[name="bypass_permission"]`;
  await gui.click(`details:has(${settings}) > summary`);
  const bypassVisible = () => gui.evaluate(key => !!document.querySelector(key)?.getClientRects().length, [bypass]);
  assert.equal(await bypassVisible(), false, "byPass permission is hidden in checkpoints");
  await gui.change(mode, "full");
  await gui.present(bypass);
  await gui.click(bypass);
  assert.equal(await gui.evaluate(key => document.querySelector(key).checked, [bypass]), true);
  assert.deepEqual((await state()).posts, []);
  assert.equal((await state()).bypass_permission, false);
  await gui.change(mode, "checkpoints");
  assert.equal(await bypassVisible(), false);
  assert.equal((await state()).mode, "checkpoints");
  await gui.click(`details:has(${settings}) > summary`);
  report.actions.push("only full displays byPass permission, changing it does not persist settings or start a run");

  await gui.click(`[data-prod="estimate"][data-item="${fixture.music}"]`);
  await gui.present(`${dialog} .prod-quote-total`, "0.24");
  assert.ok(await noPermission(), "Permissions and limit are empty before author selection");
  await fit("desktop-estimate");
  await gui.cancel();
  assert.deepEqual((await state()).posts, []);
  report.actions.push("voices, mixer, cast, builds and estimate open; quote does not submit a run");

  await gui.section("scenes");
  await gui.present(episodePlan, fixture.original);
  await gui.scrollTop();
  await writeShot("desktop-scenes", frames[0]);
  const sound = `${dialog} form[data-prod-form="sound"]`;
  await gui.click('[data-prod="sound"][data-key="announcement"]');
  await gui.present(dialog, "Встроенный звук");
  await gui.present(sound, "Оригинал как фон + MP4");
  assert.equal(await gui.value(`${sound} [name="sound-mode"]:checked`), "project");
  await gui.click(`${sound} [name="sound-mode"][value="original"]`);
  await gui.present(`${sound} [name="subtitles"]`);
  await gui.change(`${sound} [name="subtitles"]`, "confirmed");
  await gui.present(`${sound} [data-caption-fields]`);
  await gui.click(`${sound} [name="sound-mode"][value="background"]`);
  await gui.present(`${sound} [name="volume"]`);
  assert.equal(await gui.value(`${sound} [name="volume"]`), "0.2");
  assert.equal(await gui.evaluate(key => document.querySelector(key).checkValidity(), [sound]), false,
    "Original video sound requires explicit confirmation");
  await fit("desktop-sound");
  await writeShot("desktop-sound", frames[0]);
  await gui.cancel();
  assert.equal((await state()).sound.announcement, "project");
  assert.deepEqual((await state()).posts, []);
  report.actions.push("accepted MP4 with sound exposes original and background, confirmation is required and cancellation changes nothing");

  await gui.click('[data-prod="voice-line"][data-key="v1"]');
  await gui.present(`${dialog} [data-prod-form="voice-line"]`);
  await gui.change(`${dialog} textarea[name="text"]`, fixture.changed);
  await gui.click(`${dialog} form[data-prod-form="voice-line"] button[type="submit"]`);
  await gui.noDialog();
  await gui.present(episodePlan, fixture.changed);
  const edited = await poll("server persists the edited line", async () => {
    const observed = await state();
    return observed.text === fixture.changed ? observed : null;
  });
  assert.equal(edited.units[fixture.voice].current, false);
  assert.equal(edited.units[fixture.scene_a].current, true);
  assert.equal(edited.units[fixture.review].take_id, fixture.old_voice);
  report.actions.push("changing one line invalidates its recording and retains independent footage");

  await gui.click(`[data-prod="history"][data-item="${fixture.review}"]`);
  await gui.present(`${dialog} .prod-compare`, "Кандидат");
  await gui.present(`${dialog} audio[aria-label="Кандидат"]`);
  await gui.evaluate(() => document.querySelectorAll(".prod-compare audio").forEach(audio => { audio.preload = "metadata"; audio.load(); }));
  await poll("both local takes decode in Chrome", () => gui.evaluate(() => {
    const audio = Array.from(document.querySelectorAll(".prod-compare audio"));
    return audio.length === 2 && audio.every(take => take.readyState >= 1 && take.duration > 1);
  }));
  await fit("desktop-review");
  await noToasts();
  await writeShot("desktop-review", frames[0]);
  await gui.click(`${dialog} [data-take="${fixture.candidate}"] button[value="accept"]`);
  const accepted = await poll("the candidate is the selected take", async () => {
    const observed = await state();
    return observed.units[fixture.review].take_id === fixture.candidate ? observed : null;
  });
  assert.equal(accepted.build, initial.build, "Editing and reviewing must preserve the existing rendered build");
  assert.deepEqual(accepted.posts, ["/api/production/edit", "/api/production/decide"]);
  if (await gui.evaluate(() => !document.getElementById("veil").hidden)) {
    await browser.call("Input.dispatchKeyEvent", {type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27});
    await browser.call("Input.dispatchKeyEvent", {type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27});
    await gui.noDialog();
  }
  report.actions.push("candidate acceptance switches the take and keeps the existing export");

  await gui.project(fixture.legacy);
  await gui.present("#tab-pipe", "Архив старого проекта");
  await gui.present("#tab-pipe", "Файлы монтажа");
  assert.equal(await gui.evaluate(() => Boolean(document.querySelector("#prod-navigation"))), false);
  await gui.present('#tab-pipe video[src*="/final/"]');
  report.actions.push("legacy project keeps its player and original navigation");

  const [width, height] = frames[1];
  await browser.call("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: true});
  await gui.project(fixture.filled);
  await gui.present("#tab-pipe .prod-hero", "Вечерний вокзал");
  await gui.section("plan");
  await gui.present(episodePlan, "актуальны");
  await noToasts();
  await gui.scrollTop();
  await fit("mobile-plan");
  await writeShot("mobile-plan", frames[1]);
  await gui.click('[data-prod="estimate"][data-item="ep01/audio/music"]');
  await gui.present(`${dialog} .prod-quote-total`, "0.24");
  assert.ok(await noPermission());
  await fit("mobile-estimate");
  await writeShot("mobile-estimate", frames[1]);
  report.mobile = await gui.evaluate(() => ({width: innerWidth, height: innerHeight,
    documentWidth: document.documentElement.scrollWidth, dialogWidth: document.querySelector("#veil-body").getBoundingClientRect().width}));
  assert.equal(report.mobile.width, width);
  assert.ok(report.mobile.documentWidth <= width + 2, `Mobile document overflows: ${JSON.stringify(report.mobile)}`);
  await gui.cancel();
  assert.deepEqual((await state()).posts, accepted.posts);
  report.actions.push("mobile plan and estimate fit the viewport; no new POST requests");
}

async function main() {
  if (typeof WebSocket !== "function") throw new Error("Node 22 or later is required");
  const temp = await fs.realpath(os.tmpdir());
  const artifacts = await fs.mkdtemp(path.join(temp, "content-factory-panel-smoke-"));
  const work = await fs.mkdtemp(path.join(temp, "content-factory-smoke-work-"));
  const python = process.env.CF_SMOKE_PYTHON || path.join(repo, ".venv", process.platform === "win32" ? "Scripts" : "bin",
    process.platform === "win32" ? "python.exe" : "python");
  const report = {actions: [], screenshots: [], layout: {}, errors: [], failedResponses: [], blockedRequests: []};
  let server, chromeProcess, browser;
  console.log(`Screenshots and report: ${artifacts}`);
  try {
    const fixture = await startFixtureServer(python, work, process => { server = process; });
    browser = await startChrome(await chromePath(), path.join(work, "chrome"), process => { chromeProcess = process; });
    browser.on("Runtime.exceptionThrown", ({exceptionDetails}) => report.errors.push(exceptionDetails.exception?.description || exceptionDetails.text));
    browser.on("Runtime.consoleAPICalled", ({type, args}) => {
      if (type === "error") report.errors.push(args.map(arg => arg.value ?? arg.description).join(" "));
    });
    browser.on("Network.responseReceived", ({response}) => {
      if (response.status >= 400) report.failedResponses.push([response.status, new URL(response.url).pathname]);
    });
    browser.on("Fetch.requestPaused", ({requestId, request}) => {
      const allowed = request.url === fixture.url || request.url.startsWith(`${fixture.url}/`) || request.url.startsWith("data:");
      if (!allowed) report.blockedRequests.push(request.url);
      const command = allowed ? "Fetch.continueRequest" : "Fetch.failRequest";
      browser.call(command, {requestId, ...(allowed ? {} : {errorReason: "BlockedByClient"})}).catch(error => report.errors.push(error.message));
    });
    await Promise.all(["Runtime.enable", "Page.enable", "Network.enable", "Fetch.enable"].map(method => browser.call(method)));
    await exercise(browser, fixture, artifacts, report);
    assert.deepEqual(report.errors, [], "Unexpected browser JavaScript errors");
    assert.deepEqual(report.failedResponses, [], "Unexpected browser HTTP errors");
    assert.deepEqual(report.blockedRequests, [], "Unexpected browser requests outside the smoke server");
    report.status = "passed";
  } catch (error) {
    report.status = "failed";
    report.failure = error.stack;
    if (browser) {
      const failed = path.join(artifacts, "failure.png");
      try { await snapshot(browser, failed); report.screenshots.push(failed); }
      catch { /* The browser may have stopped before its screenshot. */ }
    }
    if (!browser && server?.output.length) report.fixtureOutput = server.output;
    throw error;
  } finally {
    await fs.writeFile(path.join(artifacts, "report.json"), JSON.stringify(report, null, 2));
    if (browser) {
      try { await browser.call("Browser.close"); }
      catch { /* Process termination still applies if DevTools is gone. */ }
    }
    await Promise.all([stopProcess(server), stopProcess(chromeProcess)]);
    if (path.dirname(work) === temp && path.basename(work).startsWith("content-factory-smoke-work-")) {
      await fs.rm(work, {recursive: true, force: true, maxRetries: 5, retryDelay: 200});
    }
  }
  console.log(`Passed browser smoke (${report.actions.length} checks, ${report.screenshots.length} screenshots)`);
}

main().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
