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
const compactFrames = [[768, 900], [360, 800]];
const engineNames = ["claude-code", "codex", "openrouter"];
const codexLogin = "Войдите в аккаунт ChatGPT через codex login.";
const jevKeyHint = "Задайте TYPESAFE_API_KEY.";
const textModel = {
  id: "anthropic/claude-sonnet-4.5", family: "claude",
  label: "Claude · claude-sonnet-4.5 (Anthropic Extended Thinking)",
  input_per_million: 3, output_per_million: 15, supports_images: true,
};
const codexVision = {id: "smoke-codex-vision", label: "Codex Vision", efforts: ["low", "medium", "xhigh"],
  default_effort: "medium", supports_images: true};
const codexText = {id: "smoke-codex-text", label: "Codex Text", efforts: ["low"],
  default_effort: "low", supports_images: false};
const textFixture = {
  engines: [
    {name: "claude-code", label: "Claude Code на этой машине", available: true, reason: ""},
    {name: "codex", label: "Codex", available: true, reason: ""},
    {name: "openrouter", label: "Модель по ключу OpenRouter", available: true, reason: ""},
  ],
  models: [textModel],
  codex_models: [codexVision, codexText],
  stages: [
    {id: "pitch", label: "Питч", interactive: true, blocked: "", outputs: []},
    {id: "story", label: "Библия и арка", blocked: "", outputs: ["bible/idea.md"]},
    {id: "script", label: "Сценарий", blocked: "", outputs: ["episodes/{ep}/script.md"]},
    {id: "storyboard", label: "Раскадровка", blocked: "", outputs: ["episodes/{ep}/shots.json"]},
    {id: "audio_plan", label: "План звука", blocked: "", outputs: ["episodes/{ep}/audio.json"]},
  ],
};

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
  const section = (name, container = "#ladder") => click(`${container} [data-prod="section"][data-section="${name}"]`);
  const project = name => click(`[data-project=${JSON.stringify(name)}]`);
  const scrollTop = () => evaluate(() => {
    document.getElementById("workspace").scrollTo(0, 0);
    window.scrollTo(0, 0);
  });
  const noDialog = () => poll("dialog closed", () => evaluate(() => document.getElementById("veil").hidden));
  const cancel = async () => { await click("#veil:not([hidden]) button[data-close]"); await noDialog(); };
  async function press(key, windowsVirtualKeyCode, {code = key, modifiers} = {}) {
    const event = {key, code, windowsVirtualKeyCode, modifiers};
    await browser.call("Input.dispatchKeyEvent", {type: "keyDown", ...event});
    await browser.call("Input.dispatchKeyEvent", {type: "keyUp", ...event});
  }
  async function fill(selector, text) {
    await click(selector);
    await press("a", 65, {code: "KeyA", modifiers: process.platform === "darwin" ? 4 : 2});
    await browser.call("Input.insertText", {text});
    assert.equal(await value(selector), text, `Could not type into ${selector}`);
  }
  const escape = () => press("Escape", 27);
  return { evaluate, present, click, change, fill, value, tab, section, project, scrollTop, noDialog, cancel, press, escape };
}

async function snapshot(browser, destination, bounds) {
  const pixels = Buffer.from((await browser.call("Page.captureScreenshot", {format: "png", fromSurface: true,
    captureBeyondViewport: false})).data, "base64");
  await fs.writeFile(destination, pixels);
  if (bounds) assert.deepEqual([pixels.readUInt32BE(16), pixels.readUInt32BE(20)], bounds);
}

async function exercise(browser, fixture, artifacts, report, {expectCreation, setCodex, expectTextPost,
  expectReferencePosts, releaseReference}) {
  const gui = controls(browser);
  const images = report.screenshots;
  const writeShot = async (label, size) => {
    const file = path.join(artifacts, `${label}.png`);
    await gui.evaluate(() => document.fonts.ready.then(() => undefined));
    await snapshot(browser, file, size);
    images.push(file);
  };
  const viewport = ([width, height]) => browser.call("Emulation.setDeviceMetricsOverride", {
    width, height, deviceScaleFactor: 1, mobile: width < 900});
  let pageLoads = 0;
  browser.on("Page.loadEventFired", () => { pageLoads += 1; });
  const loadPage = async (method, options) => {
    const previous = pageLoads;
    await browser.call(method, options);
    await poll("a new document is loaded", () => pageLoads > previous);
  };
  const state = async () => {
    const response = await fetch(`${fixture.url}/__smoke/state`);
    assert.equal(response.status, 200);
    return response.json();
  };
  async function references(project) {
    const response = await fetch(`${fixture.url}/api/references?${new URLSearchParams({project})}`);
    assert.equal(response.status, 200);
    return (await response.json()).references;
  }
  const task = async () => (await (await fetch(`${fixture.url}/api/task`)).json()).task;
  const fit = async (name, checkComposer = false) => {
    const sizes = await gui.evaluate(() => {
      const workspace = document.getElementById("workspace");
      const body = document.querySelector("#veil:not([hidden]) .dlg");
      const refs = document.getElementById("references-body");
      const composer = document.querySelector(".composer");
      return {viewportWidth: innerWidth, viewportHeight: innerHeight, documentWidth: document.documentElement.scrollWidth,
        workspaceHeight: workspace.clientHeight,
        workspaceClientWidth: workspace.clientWidth, workspaceScrollWidth: workspace.scrollWidth,
        composerClientWidth: composer.clientWidth, composerScrollWidth: composer.scrollWidth,
        dialogWidth: body?.getBoundingClientRect().width || 0, dialogClientWidth: body?.clientWidth || 0,
        dialogScrollWidth: body?.scrollWidth || 0, referenceClientWidth: refs?.clientWidth || 0,
        referenceScrollWidth: refs?.scrollWidth || 0};
    });
    report.layout[name] = sizes;
    assert.ok(sizes.documentWidth <= sizes.viewportWidth + 2, `Document overflows in ${name}: ${JSON.stringify(sizes)}`);
    assert.ok(sizes.workspaceScrollWidth <= sizes.workspaceClientWidth + 2, `Workspace overflows in ${name}: ${JSON.stringify(sizes)}`);
    assert.ok(sizes.dialogScrollWidth <= sizes.dialogClientWidth + 2, `Dialog overflows in ${name}: ${JSON.stringify(sizes)}`);
    assert.ok(sizes.referenceScrollWidth <= sizes.referenceClientWidth + 1, `Reference editor overflows in ${name}: ${JSON.stringify(sizes)}`);
    if (checkComposer) {
      assert.ok(sizes.composerScrollWidth <= sizes.composerClientWidth + 2, `Composer overflows in ${name}: ${JSON.stringify(sizes)}`);
    }
    return sizes;
  };
  const noToasts = () => poll("status toasts clear", () => gui.evaluate(() => !document.querySelector(".toast")));
  const noPermission = () => gui.evaluate(() => {
    const grants = Array.from(document.querySelectorAll("[data-grant]"));
    const fields = Array.from(document.querySelectorAll("[data-grant-fields]"));
    return grants.length > 0 && grants.every(box => !box.checked) && fields.every(field => field.hidden)
      && document.querySelector('input[name="limit_usd"]').value === "";
  });
  const initial = await state();
  const formatCard = format => `#welcome button[data-new-format="${format}"]`;
  const assertWelcome = async focusedFormat => {
    await gui.present("#welcome-title");
    await gui.present(formatCard("wide_16x9"));
    await gui.present(formatCard("shorts_9x16"));
    assert.equal(await gui.evaluate(() => document.querySelectorAll("[data-project]").length), 0);
    await poll("both covers load on the welcome screen", () => gui.evaluate(() => {
      const covers = Array.from(document.querySelectorAll("#welcome [data-new-format] img"));
      return covers.length === 2 && covers.every(image => image.complete && image.naturalWidth > 0);
    }));
    if (focusedFormat) {
      assert.equal(await gui.evaluate(() => document.activeElement?.dataset.newFormat), focusedFormat,
        "Escape must return focus to the format card that opened the dialog");
    }
  };
  const posterLayout = async (label, stacked, showLabels = false) => {
    await gui.evaluate(() => document.fonts.ready.then(() => undefined));
    const sizes = await gui.evaluate(() => {
      const rect = element => {
        const {left, top, right, bottom, width, height} = element.getBoundingClientRect();
        return {left, top, right, bottom, width, height};
      };
      return {
        workspace: rect(document.getElementById("workspace")),
        cards: Array.from(document.querySelectorAll(".format-card"), card => ({
          box: rect(card), image: rect(card.querySelector("img")),
          corners: rect(card.querySelector(".format-corners")), copy: rect(card.querySelector(".format-copy")),
        })),
      };
    });
    const [wide, short] = sizes.cards;
    report.layout[label].posters = sizes.cards;
    for (const [card, expected] of [[wide, 16 / 9], [short, 9 / 16]]) {
      const {box, image, corners, copy} = card;
      assert.ok(Math.abs(box.width - box.height * expected) <= 1, `Wrong card aspect: ${JSON.stringify(card)}`);
      assert.ok(image.width >= box.width - 1 && image.height >= box.height - 1 &&
        Math.abs(image.width - image.height * expected) <= 1,
      `Art does not fill the card with its original aspect: ${JSON.stringify(card)}`);
      assert.ok(copy.left > box.left && copy.right < box.right && copy.bottom < box.bottom && copy.top >= corners.bottom,
        `Card text does not fit: ${JSON.stringify(card)}`);
      if (showLabels) assert.ok(copy.bottom <= sizes.workspace.bottom + 1, "Card text is below the fold");
    }
    if (stacked) {
      assert.ok(short.box.top > wide.box.bottom, "Narrow layout stacks the two cards");
    } else {
      assert.ok(short.box.left > wide.box.right, "Wide layout places the cards side by side");
      assert.ok(Math.abs(wide.box.height - short.box.height) <= 1 && Math.abs(wide.box.top - short.box.top) <= 1,
        "The side-by-side posters are the same height");
    }
  };
  const portraitMedia = async (selector, label, maxWidth) => {
    const bounds = await gui.evaluate(key => Array.from(document.querySelectorAll(key), element => {
      const {width, height} = element.getBoundingClientRect();
      const media = element.matches("video, img") ? element : element.querySelector("img");
      return {width, height, objectFit: media && getComputedStyle(media).objectFit};
    }), [selector]);
    assert.ok(bounds.length > 0, `Missing ${label}`);
    assert.ok(bounds.every(({width, height, objectFit}) => width > 0 && width <= maxWidth &&
      Math.abs(width - height * (9 / 16)) <= 1 && (!objectFit || objectFit === "contain")),
    `Wrong bounds in ${label}: ${JSON.stringify(bounds)}`);
  };
  const chooseFormat = async (format, label, size) => {
    await gui.click(formatCard(format));
    await gui.present(`${dialog} #np-title`);
    await gui.present(`${dialog} [data-np="name"]`);
    await gui.present(`${dialog} #np-create`);
    assert.equal(await gui.value(`${dialog} [data-np="format"]`), format);
    await fit(label);
    if (size) await writeShot(label, size);
    await gui.escape();
    await gui.noDialog();
    await assertWelcome(format);
  };
  const assertTheme = async theme => {
    await gui.present(`html[data-astryx-theme="neutral"][data-theme="${theme}"]`);
    assert.equal(await gui.evaluate(() => localStorage.getItem("content-factory.theme")), theme);
  };

  await browser.call("Emulation.setEmulatedMedia", {features: [{name: "prefers-color-scheme", value: "dark"},
    {name: "prefers-reduced-motion", value: "reduce"}]});
  await viewport(frames[0]);
  await loadPage("Page.navigate", {url: fixture.url});
  await assertWelcome();
  await gui.present("#balances", "WaveSpeed");
  await gui.present('html[data-astryx-theme="neutral"][data-theme="light"]');
  await fit("desktop-start");
  await posterLayout("desktop-start", false);
  await writeShot("desktop-start", frames[0]);
  await chooseFormat("wide_16x9", "desktop-create", frames[0]);

  await viewport(frames[1]);
  await gui.scrollTop();
  await assertWelcome();
  await fit("mobile-start");
  await posterLayout("mobile-start", true, true);
  await writeShot("mobile-start", frames[1]);
  await chooseFormat("shorts_9x16", "mobile-create", frames[1]);
  for (const size of compactFrames) {
    await viewport(size);
    await gui.scrollTop();
    await fit(`start-${size[0]}`);
    await posterLayout(`start-${size[0]}`, size[0] === 360, size[0] === 360);
    await chooseFormat("shorts_9x16", `create-${size[0]}`);
  }
  for (const width of [901, 944]) {
    await viewport([width, 900]);
    await gui.scrollTop();
    await fit(`start-${width}`);
    await posterLayout(`start-${width}`, true);
  }

  await viewport(frames[0]);
  await gui.scrollTop();
  await gui.click("#theme");
  await assertTheme("dark");
  await loadPage("Page.reload", {ignoreCache: true});
  await assertWelcome();
  await assertTheme("dark");
  await gui.present("#balances", "WaveSpeed");
  await fit("desktop-dark");
  await writeShot("desktop-dark", frames[0]);
  await gui.click("#theme");
  await assertTheme("light");
  assert.deepEqual((await state()).posts, []);
  report.actions.push("welcome poster bounds are 16:9 and 9:16, equal in height side by side, with readable labels at mobile widths");
  report.actions.push("both formats open the correct create form, Escape restores focus and dark mode survives reload");

  const projectInput = {
    name: "Проверка короткого ролика", theme: "Утренняя прогулка вдоль канала.",
    format: "shorts_9x16", duration_sec: 37, language: "en",
  };
  await gui.click(formatCard(projectInput.format));
  await gui.fill(`${dialog} [data-np="name"]`, projectInput.name);
  await gui.fill(`${dialog} [data-np="theme"]`, projectInput.theme);
  await gui.fill(`${dialog} [data-np="duration_sec"]`, String(projectInput.duration_sec));
  await gui.change(`${dialog} [data-np="language"]`, projectInput.language);
  const created = expectCreation(projectInput);
  await gui.click(`${dialog} #np-form #np-create[type="submit"]`);
  await created();
  await gui.noDialog();
  await gui.present(`[data-project=${JSON.stringify(fixture.empty)}][aria-current="true"]`);
  await gui.present("#tab-pipe .prod-hero", "Новый проект без исполнителей");
  await gui.present(episodePlan, "Подготовьте раскадровку");
  assert.equal(await gui.evaluate(() => document.querySelectorAll("[data-project]").length), 4);
  assert.deepEqual((await state()).posts, []);
  await gui.present(".toast", fixture.empty);
  await noToasts();
  report.actions.push("the native create form sends the short video draft and opens the returned project without reloading");
  await gui.scrollTop();
  await fit("desktop-empty-plan");
  await writeShot("desktop-empty-plan", frames[0]);
  await gui.evaluate(() => document.getElementById("nav-pipe").focus());
  await gui.press("ArrowRight", 39);
  await gui.present('#nav-models[aria-selected="true"]:focus');
  await gui.present('form[data-model-role="image"]');
  assert.equal(await gui.value('form[data-model-role="image"] select[name="provider"]'), "wangp");
  assert.equal(await gui.value('form[data-model-role="image"] select[name="model"]'), "");
  await gui.press("ArrowLeft", 37);
  await gui.present('#nav-pipe[aria-selected="true"]:focus');
  await gui.present(episodePlan, "Подготовьте раскадровку");
  report.actions.push("left and right arrows move focus and activate the adjacent tab");
  report.actions.push("new project opens without selected media models");

  await gui.project(fixture.filled);
  await gui.present("#tab-pipe .prod-hero", "Вечерний вокзал");
  await gui.present(episodePlan, "актуальны");
  await portraitMedia(".prod-plan-unit .prod-thumb[data-portrait]:has(img)", "portrait plan thumbs", 72);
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
  await gui.scrollTop();
  await writeShot("desktop-models", frames[0]);
  await gui.change(provider, "wavespeed");
  assert.equal(await gui.value(model), "", "Changing provider must clear the previously selected model");
  await gui.change(model, fixture.model.model);
  for (const theme of ["dark", "light"]) {
    await gui.click("#theme");
    await assertTheme(theme);
    assert.equal(await gui.value(provider), "wavespeed", "Theme changes must preserve the unsaved provider");
    assert.equal(await gui.value(model), fixture.model.model, "Theme changes must preserve the unsaved model");
  }
  await gui.click(`${form} button[data-prod="model-reset"]`);
  assert.equal(await gui.value(provider), fixture.model.provider);
  assert.equal(await gui.value(model), fixture.model.model);
  assert.deepEqual((await state()).model, fixture.model);
  assert.deepEqual((await state()).posts, []);
  report.actions.push("same ID appears for two providers, switching clears the choice, cancellation preserves the pair");
  report.actions.push("theme changes preserve unsaved model settings and send no POST requests");

  await gui.tab("voices");
  await gui.present("#tab-voices", "Выбрать голос");
  await gui.scrollTop();
  await writeShot("desktop-voices", frames[0]);
  await gui.tab("mixer");
  await gui.present("#tab-mixer", "Микшер");
  await gui.scrollTop();
  await writeShot("desktop-mixer", frames[0]);
  await gui.tab("keys");
  await gui.present("#tab-keys [data-key='Jev']", "Задать");
  await gui.present('#tab-keys a[href="https://console.typesafe.ai"]', "Кабинет TypeSafe");
  assert.equal(await gui.evaluate(() => document.querySelectorAll("#tab-keys [data-key]").length), 4);
  await gui.scrollTop();
  await writeShot("desktop-keys", frames[0]);
  await gui.tab("pipe");
  await gui.present(firstUnit);
  await gui.section("cast");
  await gui.present(episodePlan, "Проводник");
  await gui.section("builds");
  await gui.present(".prod-build", "Текущая");
  await gui.scrollTop();
  await writeShot("desktop-builds", frames[0]);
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
  report.actions.push("voices, mixer, keys, cast, builds and estimate open; quote does not submit a run");

  await gui.section("scenes");
  await gui.present(episodePlan, fixture.original);
  assert.equal(await gui.evaluate(() => document.querySelectorAll(".prod-scene > .prod-thumb[data-portrait]").length), 4);
  await portraitMedia(".prod-scene > .prod-thumb[data-portrait]", "portrait scene thumbs", 144);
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
    await gui.escape();
    await gui.noDialog();
  }
  report.actions.push("candidate acceptance switches the take and keeps the existing export");

  await gui.project(fixture.legacy);
  await gui.present("#tab-pipe", "Архив старого проекта");
  await gui.present("#tab-pipe", "Файлы монтажа");
  assert.equal(await gui.evaluate(() => Boolean(document.querySelector("#prod-navigation"))), false);
  await gui.present('#tab-pipe video[src*="/final/"]');
  await gui.scrollTop();
  await writeShot("desktop-legacy", frames[0]);
  report.actions.push("legacy project keeps its player and original navigation");

  const [width] = frames[1];
  await viewport(frames[1]);
  await gui.click("#rail-toggle");
  await gui.present('#rail-toggle[aria-expanded="true"]');
  await gui.project(fixture.filled);
  await gui.present('#rail-toggle[aria-expanded="false"]');
  await gui.present("#tab-pipe .prod-hero", "Вечерний вокзал");
  await gui.section("plan", "#prod-navigation");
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
  await gui.section("scenes", "#prod-navigation");
  await gui.present(".prod-scene");
  await portraitMedia(".prod-scene > .prod-thumb[data-portrait]", "portrait scene thumbs on mobile", 100);
  const clip = ".prod-scene .prod-media-disclosure";
  await gui.click(`${clip} > summary`);
  const portraitVideo = `${clip}[open] video[data-portrait]`;
  await gui.present(portraitVideo);
  await portraitMedia(portraitVideo, "portrait video player on mobile", 208);
  await gui.evaluate(key => {
    const video = document.querySelector(key);
    video.preload = "metadata";
    video.load();
  }, [portraitVideo]);
  await poll("portrait video metadata", () => gui.evaluate(key => {
    const video = document.querySelector(key);
    return video.videoWidth === 180 && video.videoHeight === 320;
  }, [portraitVideo]));
  await fit("mobile-portrait-player");
  report.actions.push("portrait frame and segment thumbnails fit the plan and scenes, and a local portrait MP4 opens on mobile");
  await gui.section("plan", "#prod-navigation");
  for (const size of compactFrames) {
    await viewport(size);
    await gui.scrollTop();
    await fit(`plan-${size[0]}`);
    await gui.click('[data-prod="estimate"][data-item="ep01/audio/music"]');
    await gui.present(`${dialog} .prod-quote-total`, "0.24");
    await fit(`estimate-${size[0]}`);
    await gui.cancel();
  }
  assert.deepEqual((await state()).posts, accepted.posts);
  report.actions.push("mobile plan and estimate fit at widths 768, 390 and 360; no new POST requests");

  setCodex(true);
  await viewport(frames[1]);
  await gui.click("#reload");
  await gui.present("#reload:not([aria-busy])");
  await gui.click('#composer-toggle[aria-expanded="false"]');
  await gui.present('#composer-toggle[aria-expanded="true"]');
  await gui.present('#composer-ctx [data-engine="claude-code"][aria-pressed="true"]:enabled');
  assert.deepEqual(await gui.evaluate(() => Array.from(document.querySelectorAll("[data-engine]"), button => button.dataset.engine)),
    engineNames);
  const prompt = "Уточните сценарий перед отправлением поезда.";
  await gui.fill("#prompt:enabled", prompt);
  await gui.click('#composer-ctx [data-engine="openrouter"]:enabled');
  await gui.present('#composer-ctx [data-engine="openrouter"][aria-pressed="true"]');
  await gui.present("#text-model:enabled", textModel.label);
  assert.equal(await gui.value("#text-model"), textModel.id);
  await gui.present("#text-model", "$3.00/$15.00");
  await gui.click("#composer-stages:not([open]) > summary");
  await gui.present('#composer-stages[open] #text-stages [data-text="script"]:enabled');
  await gui.click("#composer-stages[open] > summary");
  await gui.present("#send:enabled");
  assert.equal(await gui.value("#prompt"), prompt, "Switching engines must preserve the draft");
  await gui.click("#theme");
  await assertTheme("dark");
  assert.equal(await gui.value("#prompt"), prompt, "Changing the theme must preserve the draft");
  await gui.present("#prompt:enabled");
  await gui.scrollTop();
  const mobile = await fit("mobile-dark-composer", true);
  assert.ok(mobile.workspaceHeight >= mobile.viewportHeight * 0.4, `Expanded composer crowds the workspace: ${JSON.stringify(mobile)}`);
  await writeShot("mobile-dark-composer", frames[1]);
  await viewport(frames[0]);
  await gui.scrollTop();
  await gui.present("#prompt:enabled");
  await fit("desktop-dark-composer", true);
  await writeShot("desktop-dark-composer", frames[0]);
  assert.deepEqual((await state()).posts, accepted.posts);
  report.actions.push("the text composer fits at 390, switching engines and theme preserves the draft");

  await gui.click('#composer-ctx [data-engine="codex"]:enabled');
  await gui.present('#composer-ctx [data-engine="codex"][aria-pressed="true"]');
  await gui.present("#composer-limits", "лимиты подписки ChatGPT");
  await gui.present("#composer-scope", "ручных запросов");
  assert.equal(await gui.evaluate(() => Boolean(document.querySelector("#text-model"))), false);
  await gui.change("#text-codex-model", codexVision.id);
  await gui.change("#text-codex-effort", "xhigh");
  await gui.present("#text-codex-effort", "Очень высокое (xhigh)");
  assert.equal(await gui.value("#prompt"), prompt);
  await gui.click("#theme");
  await assertTheme("light");
  await gui.scrollTop();
  await writeShot("desktop-codex-composer", frames[0]);
  const requested = expectTextPost("/api/text", {
    project: fixture.filled, episode: fixture.episode, stage: "script", request: prompt, engine: "codex",
    model: codexVision.id, effort: "xhigh", codex_override: true,
  });
  await gui.click("#send");
  await requested();
  await poll("submitted draft clears", async () => await gui.value("#prompt") === "");
  await gui.present('[data-engine="codex"][aria-pressed="true"]');
  report.actions.push("manual Codex selection sends the exact intercepted request and stays active");

  const unsent = "Следующий черновик сценария.";
  await gui.fill("#prompt", unsent);
  await gui.project(fixture.legacy);
  await gui.present("#tab-pipe", "Архив старого проекта");
  assert.equal(await gui.value("#prompt"), "");
  await gui.project(fixture.filled);
  await gui.present('#composer-ctx [data-engine="claude-code"][aria-pressed="true"]');
  assert.equal(await gui.value("#prompt"), unsent);

  const modelPicker = '#tab-models [data-text-engine="codex"]';
  await gui.tab("models");
  await gui.present('#tab-models [data-text-engine="claude-code"][aria-pressed="true"]');
  assert.deepEqual(await gui.evaluate(() => Array.from(document.querySelectorAll("[data-text-engine]"), button => button.dataset.textEngine)),
    engineNames);
  await gui.present(".text-settings-scope", "сохраняются в проекте");
  const saved = expectTextPost("/api/models", {project: fixture.filled, models: {text: {engine: "codex", model: null, effort: null}}});
  await gui.click(modelPicker);
  await saved();
  await gui.present(`${modelPicker}[aria-pressed="true"]:enabled`);
  assert.equal(await gui.evaluate(() => Boolean(document.querySelector("#text-model-choice, #text-effort"))), false);
  const saveCodex = patch => expectTextPost("/api/models", {project: fixture.filled,
    models: {text: {engine: "codex", model: null, effort: null, ...patch}}});
  const saveModel = saveCodex({model: codexVision.id});
  await gui.change("#project-codex-model:enabled", codexVision.id);
  await saveModel();
  await poll("project Codex model has been saved", async () => await gui.value("#project-codex-model:enabled") === codexVision.id);
  await gui.present("#project-codex-effort:enabled", "Среднее (medium)");
  const saveEffort = saveCodex({model: codexVision.id, effort: "medium"});
  await gui.change("#project-codex-effort:enabled", "medium");
  await saveEffort();
  await poll("project Codex model and effort have been saved", async () => await gui.value("#project-codex-effort:enabled") === "medium");
  await gui.present("#text-engine-limits", "лимиты подписки ChatGPT");
  await gui.evaluate(() => document.querySelector(".text-settings").scrollIntoView({block: "center"}));
  await writeShot("desktop-codex-models", frames[0]);
  await gui.tab("pipe");
  await gui.present('#composer-ctx [data-engine="codex"][aria-pressed="true"]:enabled');
  assert.equal(await gui.value("#prompt"), unsent);
  report.actions.push("project settings save Codex without Claude or OpenRouter fields, and project switching restores the correct draft");

  const expectUpload = (project, name, append = false) => ({pathname: "/api/references/upload", check(request, query) {
    assert.equal(query.get("project"), project);
    assert.equal(query.get("name"), name);
    assert.equal(query.has("id"), append);
    assert.equal(query.has("revision"), append);
    assert.equal(Object.entries(request.headers).find(([key]) => key.toLowerCase() === "content-type")?.[1], "application/octet-stream");
  }});
  const expectAction = (project, record, action, changes = {}) => ({pathname: "/api/references", body: {
    project, id: record.id, revision: record.revision, action, ...changes,
  }});
  const uploaded = expectReferencePosts(expectUpload(fixture.filled, path.basename(fixture.ref_photo)),
    expectUpload(fixture.filled, path.basename(fixture.ref_video), true));
  await gui.click("#references-open");
  await gui.present("#references-add:enabled");
  const {root: dom} = await browser.call("DOM.getDocument", {depth: 1});
  const input = await browser.call("DOM.querySelector", {nodeId: dom.nodeId, selector: "#references-files"});
  await browser.call("DOM.setFileInputFiles", {nodeId: input.nodeId, files: [fixture.ref_photo, fixture.ref_video]});
  await uploaded();
  const previews = () => gui.evaluate(() => {
    const cards = [...document.querySelectorAll(".reference-media")];
    if (cards.length < 2) return null;
    const images = cards.flatMap(card => [...card.querySelectorAll("img")]);
    return images.every(image => image.complete && image.naturalWidth > 0) ? {
      names: cards.map(card => card.querySelector("strong").textContent),
      times: [...cards[1].querySelectorAll(".reference-frames span")].map(node => node.textContent),
      videoRatio: cards[1].querySelector("img").getBoundingClientRect().width / cards[1].querySelector("img").getBoundingClientRect().height,
    } : null;
  });
  const preview = await poll("uploaded photo and decoded video frames", previews);
  assert.deepEqual(preview.names, [path.basename(fixture.ref_photo), path.basename(fixture.ref_video)]);
  assert.ok(preview.times.length > 1 && preview.times.length <= 6 && new Set(preview.times).size === preview.times.length);
  assert.ok(Math.abs(preview.videoRatio - 9 / 16) < 0.02, `Unexpected portrait reference ratio ${preview.videoRatio}`);
  assert.equal(await task(), null, "Uploading media must never start a model task");
  await fit("desktop-reference-media");
  await writeShot("desktop-reference-media", frames[0]);
  await gui.click('[data-ref-action="engine"]');
  await gui.change("#text-codex-model", codexText.id);
  await gui.click("#references-open");
  await gui.present("#references-problem", "модель с поддержкой изображений");
  await gui.present("#references-analyze:disabled");
  await gui.click('[data-ref-action="engine"]');
  await gui.change("#text-codex-model", codexVision.id);
  await gui.change("#text-codex-effort", "xhigh");
  await gui.click("#references-open");
  await gui.present(".reference-destination", "усилие Очень высокое (xhigh)");
  await gui.click("#references-copy");
  assert.equal(await gui.value("#references-prompt"), unsent);
  const referencePrompt = "Цвет из первого, движение камеры из второго";
  await gui.fill("#references-prompt", referencePrompt);
  await gui.change("#references-scope", fixture.episode);
  const [draft] = await references(fixture.filled);
  assert.equal(draft.files.length, 2);
  assert.equal(draft.instructions, "");
  const analyze = expectReferencePosts(expectAction(fixture.filled, draft, "analyze", {
    prompt: referencePrompt, episode: fixture.episode, engine: "codex", model: codexVision.id, effort: "xhigh", codex_override: true,
  }));
  await gui.click("#references-analyze:enabled");
  await analyze();
  await gui.present(".reference-job", "Модель разбирает");
  await gui.present("#references-add:disabled");
  await gui.cancel();
  await gui.click("#references-task-open");
  await gui.present(".reference-job", "Модель разбирает");
  await releaseReference(1);
  await poll("references are parsed and active", async () => await gui.value("#references-instructions") === fixture.reference_instructions);
  await gui.present("#references-count", "1");
  await gui.evaluate(() => document.getElementById("references-body").scrollTo(0, 0));
  await writeShot("desktop-reference-result", frames[0]);
  const [result] = await references(fixture.filled);
  assert.equal(result.episode, fixture.episode);
  assert.equal(result.prompt, referencePrompt);
  assert.equal(result.enabled, true);
  report.actions.push("v2 uploads a real JPEG and portrait MP4 in order, previews timed frames, blocks text-only Codex, and updates the inspected set after a scoped analysis");

  await gui.cancel();
  await viewport(frames[1]);
  if (await gui.evaluate(() => document.querySelector("#composer-toggle").getAttribute("aria-expanded") === "true"))
    await gui.click("#composer-toggle");
  await gui.present("#references-open", "Референсы");
  await gui.present("#references-count", "1");
  await gui.scrollTop();
  await writeShot("mobile-reference-entry", frames[1]);
  await gui.click("#references-open");
  await gui.present("#references-result-title", "Инструкции");
  await gui.evaluate(() => document.getElementById("references-result-title").scrollIntoView({block: "center"}));
  await fit("mobile-reference-result", true);
  await writeShot("mobile-reference-result", frames[1]);
  const revision = "Приглушите янтарный. Сохраняйте спокойное движение камеры.";
  await gui.fill("#references-instructions", revision);
  const update = expectReferencePosts(expectAction(fixture.filled, result, "update", {instructions: revision}));
  await gui.click("#references-save:enabled");
  await update();
  await gui.present("#references-save:disabled");
  const editedReference = await poll("reference edit persists", async () => (await references(fixture.filled)).find(record => record.instructions === revision));
  const disable = expectReferencePosts(expectAction(fixture.filled, editedReference, "update", {enabled: false}));
  await gui.click('[data-ref-action="toggle"]');
  await disable();
  await gui.present(".reference-status", "Отключены");
  await gui.present("#references-count", "0");
  await gui.change("#references-prompt", "Сохранить осторожный темп");
  await viewport(frames[0]);
  await loadPage("Page.reload", {ignoreCache: true});
  await gui.project(fixture.filled);
  await gui.click("#references-open");
  await gui.present(".reference-status", "Отключены");
  assert.equal(await gui.value("#references-instructions"), revision);
  assert.equal(await gui.value("#references-prompt"), "Сохранить осторожный темп");
  const [disabled] = await references(fixture.filled);
  const retry = expectReferencePosts(expectAction(fixture.filled, disabled, "analyze", {prompt: "Сохранить осторожный темп",
    episode: fixture.episode, engine: "codex", model: codexVision.id, effort: "medium"}));
  await gui.click("#references-analyze");
  await retry();
  await gui.present(".reference-job", "Модель разбирает");
  const running = await task();
  assert.equal(running.status, "running");
  const cancel = expectReferencePosts({pathname: "/api/cancel", body: {task_id: running.id}});
  await gui.click('[data-ref-action="cancel"]');
  await cancel();
  await gui.present(".reference-message", "Разбор отменён");
  assert.equal(await gui.value("#references-prompt"), "Сохранить осторожный темп");
  await gui.cancel();
  report.actions.push("mobile can edit and disable a set, and after reload the typed draft survives task cancellation");

  await gui.fill("#prompt", unsent);

  setCodex(false);
  await gui.click("#reload");
  await gui.present('#composer-ctx [data-engine="codex"][aria-pressed="true"]:disabled');
  await gui.present('#composer-ctx [data-engine="openrouter"][aria-pressed="false"]:enabled');
  await gui.present("#composer-limits", "codex login");
  await gui.present("#send:disabled");
  assert.equal(await gui.value("#prompt"), unsent);

  await gui.project(fixture.legacy);
  await gui.present("#tab-pipe", "Архив старого проекта");
  await gui.tab("models");
  await gui.present(modelPicker);
  await gui.click("#tab-models .engine-issues > summary");
  await gui.present("#tab-models .engine-issues[open] li", "codex login");
  const legacySaved = expectTextPost("/api/models", {project: fixture.legacy, models: {text: {engine: "codex", model: null, effort: null}}});
  await gui.click(modelPicker);
  await legacySaved();
  await gui.present(`${modelPicker}[aria-pressed="true"]:enabled`);
  await gui.tab("pipe");
  await gui.present('#composer-ctx [data-engine="codex"][aria-pressed="true"]:disabled');
  await gui.present("#send:disabled");
  assert.deepEqual((await state()).posts, [...accepted.posts, "/api/references/upload", "/api/references/upload", "/api/references",
    "/api/references", "/api/references", "/api/references", "/api/cancel"]);
  report.actions.push("a saved unavailable Codex shows sign-in help in both project versions and never switches to OpenRouter");

  await gui.click("#references-open");
  await gui.present("#references-problem", "codex login");
  const legacyUpload = expectReferencePosts(expectUpload(fixture.legacy, path.basename(fixture.ref_photo)));
  const still = (await fs.readFile(fixture.ref_photo)).toString("base64");
  await gui.evaluate((base64, name) => {
    const bytes = Uint8Array.from(atob(base64), char => char.charCodeAt(0));
    const dataTransfer = new DataTransfer();
    dataTransfer.items.add(new File([bytes], name, {type: "image/jpeg"}));
    document.querySelector("[data-reference-drop]").dispatchEvent(new DragEvent("drop", {bubbles: true, cancelable: true, dataTransfer}));
  }, [still, path.basename(fixture.ref_photo)]);
  await legacyUpload();
  await gui.present(".reference-media", path.basename(fixture.ref_photo));
  await gui.present("#references-analyze:disabled");
  assert.equal(await gui.value("#references-prompt"), "");
  await gui.cancel();
  setCodex(true);
  await gui.click("#reload");
  await gui.present('[data-engine="codex"][aria-pressed="true"]:enabled');
  await gui.click("#references-open");
  const [legacyDraft] = await references(fixture.legacy);
  const noPrompt = expectReferencePosts(expectAction(fixture.legacy, legacyDraft, "analyze", {
    prompt: "", episode: null, engine: "codex", model: null, effort: null,
  }));
  await gui.click("#references-analyze:enabled");
  await noPrompt();
  await gui.present(".reference-job", "Модель разбирает");
  await releaseReference(3);
  await gui.present(".reference-status", "Активны");
  await gui.click('[data-ref-action="confirm-delete"]');
  await gui.present(".reference-confirm", path.basename(fixture.ref_photo));
  const [legacyParsed] = await references(fixture.legacy);
  const remove = expectReferencePosts(expectAction(fixture.legacy, legacyParsed, "delete"));
  await gui.click("#references-delete");
  await remove();
  await gui.present(".reference-row", "Новый набор");
  assert.deepEqual(await references(fixture.legacy), []);
  await gui.cancel();
  await gui.project(fixture.filled);
  await gui.click("#references-open");
  await gui.present(".reference-status", "Отключены");
  assert.equal(await gui.value("#references-instructions"), revision);
  report.actions.push("v1 can drop media with no available engine, later analyze without a prompt, and delete independently of another project");

  await gui.cancel();
  setCodex(true);
  await gui.project(fixture.educational);
  await gui.present('#composer-ctx [data-engine="openrouter"][aria-pressed="true"]:disabled');
  await gui.present("#fc-run:disabled");
  await gui.present("#fc-detail", "Codex + Jev");
  await gui.present("#fc-engine-status", "TYPESAFE_API_KEY");
  await gui.present('[data-prod="next-text"]:disabled');
  await gui.click('[data-prod="estimate"][data-mode-id="full"]');
  await gui.present("#prod-quote", "TYPESAFE_API_KEY");
  await gui.present('#prod-quote [type="submit"]:disabled');
  await gui.cancel();

  const factPrompt = "Проверь факты в сценарии.";
  await gui.fill("#prompt", factPrompt);
  await gui.present("#composer-factcheck", "отрывки из источников");
  await gui.present("#send:disabled", "Проверить факты");
  await gui.tab("keys");
  await gui.click("#tab-keys [data-key='Jev']");
  const savedKey = expectTextPost("/api/keys", {provider: "Jev", value: "synthetic-smoke-key"});
  await gui.fill("#key-input", "synthetic-smoke-key");
  await gui.click("#save-key");
  await savedKey();
  await gui.present("#tab-keys [data-key='Jev']", "Заменить");

  await gui.tab("pipe");
  await gui.present("#fc-run:enabled");
  await gui.present('[data-prod="next-text"]:enabled');
  await gui.present("#send:enabled", "Проверить факты");
  await gui.present("#composer-factcheck", "расходует лимиты");
  const factPayload = {project: fixture.educational, episode: fixture.episode, stage: "factcheck", engine: "codex"};
  const fromPrompt = expectTextPost("/api/text", {...factPayload, request: factPrompt});
  await gui.click("#send");
  await fromPrompt();
  await poll("fact-check draft clears on submission", async () => await gui.value("#prompt") === "");
  const fromCard = expectTextPost("/api/text", {...factPayload, request: ""});
  await gui.click("#fc-run:enabled");
  await fromCard();
  await gui.present('#composer-ctx [data-engine="openrouter"][aria-pressed="true"]:disabled');
  setCodex(false);
  await gui.click("#reload");
  await gui.present("#fc-engine-status", "codex login");
  await gui.present("#fc-run:disabled");
  report.actions.push("saving the Jev key enables the card and composer live, both route to Codex despite an unavailable project engine");
}

async function main() {
  if (typeof WebSocket !== "function") throw new Error("Node 22 or later is required");
  const temp = await fs.realpath(os.tmpdir());
  const artifacts = await fs.mkdtemp(path.join(temp, "content-factory-panel-smoke-"));
  const work = await fs.mkdtemp(path.join(temp, "content-factory-smoke-work-"));
  const python = process.env.CF_SMOKE_PYTHON || path.join(repo, ".venv", process.platform === "win32" ? "Scripts" : "bin",
    process.platform === "win32" ? "python.exe" : "python");
  const report = {actions: [], screenshots: [], layout: {}, errors: [], failedResponses: [], blockedRequests: [],
    cancelledReads: []};
  const cancelledNetworkIds = new Set();
  const invalidReadInterceptions = [];
  async function checkReadInterceptions() {
    // Network.loadingFailed and the Fetch reply can arrive in either order.
    if (invalidReadInterceptions.some(({networkId}) => !cancelledNetworkIds.has(networkId))) await delay(250);
    for (const {networkId, message} of invalidReadInterceptions.splice(0)) {
      (cancelledNetworkIds.has(networkId) ? report.cancelledReads : report.errors).push(message);
    }
  }
  let emptyProjects = true;
  let textFixtureEnabled = false;
  let codexAvailable = false;
  let jevKeySet = false;
  let expectedTextPost;
  let expectedReferences;
  const savedText = new Map();
  let creation;
  function expectCreation(fields) {
    assert.equal(creation, undefined, "Only one synthetic project creation is allowed");
    creation = {fields};
    return () => poll("the intercepted POST /api/new", () => {
      if (creation.error) throw creation.error;
      return !emptyProjects;
    });
  }
  function expectTextPost(pathname, body) {
    assert.equal(expectedTextPost, undefined, "Finish checking the previous text POST");
    const expected = {pathname, body};
    expectedTextPost = expected;
    return () => poll(`intercepted POST ${pathname}`, () => {
      if (expected.error) throw expected.error;
      return expectedTextPost !== expected;
    });
  }
  function expectReferencePosts(...queue) {
    assert.equal(expectedReferences, undefined, "Finish checking the previous reference request");
    const batch = {queue};
    expectedReferences = batch;
    return () => poll("expected local reference requests", () => {
      if (batch.error) throw batch.error;
      return expectedReferences !== batch;
    });
  }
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
    browser.on("Network.loadingFailed", ({requestId, canceled}) => {
      if (canceled) cancelledNetworkIds.add(requestId);
    });
    browser.on("Fetch.requestPaused", async ({requestId, networkId, request}) => {
      const local = request.url === fixture.url || request.url.startsWith(`${fixture.url}/`);
      const requestPath = new URL(request.url).pathname;
      const respond = (method, options) => browser.call(method, {requestId, ...options}).catch(error => {
        const message = `${method} ${request.method} ${requestPath}: ${error.message}`;
        if (local && request.method === "GET" && networkId && error.message === "Invalid InterceptionId." &&
            ["Fetch.continueRequest", "Fetch.fulfillRequest"].includes(method)) {
          invalidReadInterceptions.push({networkId, message});
        } else {
          report.errors.push(message);
        }
      });
      const fulfill = data => respond("Fetch.fulfillRequest", {responseCode: 200,
        body: Buffer.from(JSON.stringify(data)).toString("base64"), responseHeaders: [
          {name: "Content-Type", value: "application/json; charset=utf-8"},
          {name: "Cache-Control", value: "no-store"},
        ]});
      if (!local && !request.url.startsWith("data:")) {
        report.blockedRequests.push(request.url);
        return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
      }
      if (local && request.method === "POST") {
        if (emptyProjects && creation && !creation.error && request.url === `${fixture.url}/api/new`) {
          try {
            const body = JSON.parse(request.postData);
            const fields = Object.fromEntries(Object.keys(creation.fields).map(key => [key, body[key]]));
            assert.deepEqual(fields, creation.fields, "Unexpected fields in POST /api/new");
          } catch (error) {
            creation.error = error;
            return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
          }
          emptyProjects = false;
          return fulfill({project: fixture.empty});
        }
        if (textFixtureEnabled && expectedTextPost?.pathname === requestPath && !expectedTextPost.error) {
          let body;
          try {
            body = JSON.parse(request.postData);
            assert.deepEqual(body, expectedTextPost.body, `Unexpected fields in POST ${requestPath}`);
          } catch (error) {
            expectedTextPost.error = error;
            return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
          }
          expectedTextPost = undefined;
          if (requestPath === "/api/models") {
            const text = {model: null, effort: null, ...body.models.text};
            savedText.set(body.project, text);
            return fulfill({models: {text}});
          }
          if (requestPath === "/api/keys") {
            jevKeySet = true;
            return fulfill({key: {provider: "Jev", set: true}});
          }
          return fulfill({task: {kind: "text", id: "local-codex-fixture", project: body.project,
            status: "done", stage: body.stage, episode: body.episode, lines: []}});
        }
        const reference = expectedReferences?.queue[0];
        if (reference?.pathname === requestPath && !expectedReferences.error) {
          try {
            if (reference.body) assert.deepEqual(JSON.parse(request.postData), reference.body, `Unexpected POST ${requestPath}`);
            else reference.check(request, new URL(request.url).searchParams);
          } catch (error) {
            expectedReferences.error = error;
            return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
          }
          expectedReferences.queue.shift();
          if (!expectedReferences.queue.length) expectedReferences = undefined;
          return respond("Fetch.continueRequest");
        }
        if (emptyProjects || textFixtureEnabled || ["/api/new", "/api/references/upload", "/api/references", "/api/cancel"].includes(requestPath)) {
          report.errors.push(`Unexpected POST: ${requestPath}`);
          return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
        }
      }
      if (emptyProjects && request.method === "GET" && request.url === `${fixture.url}/api/projects`) {
        return fulfill({projects: []});
      }
      if (local && textFixtureEnabled && request.method === "GET") {
        const {pathname, searchParams} = new URL(request.url);
        if (pathname === "/api/text") {
          const educational = searchParams.get("project") === fixture.educational;
          const engines = textFixture.engines.map(option => {
            if (option.name === "codex" && !codexAvailable) return {...option, available: false, reason: codexLogin};
            if (option.name === "openrouter" && educational)
              return {...option, available: false, reason: "Требуется ключ OpenRouter."};
            return option;
          });
          if (!educational) return fulfill({...textFixture, engines});
          const reason = [!codexAvailable && codexLogin, !jevKeySet && jevKeyHint].filter(Boolean).join(" ");
          const factCheck = {id: "factcheck", label: "Проверка фактов", blocked: reason};
          return fulfill({...textFixture, engines, stages: [...textFixture.stages, factCheck],
            fact_check: {available: !reason, reason}});
        }
        if (pathname === "/api/keys" && jevKeySet) {
          const response = await fetch(request.url);
          const {keys} = await response.json();
          return fulfill({keys: keys.map(key => key.provider === "Jev" ? {...key, set: true, mask: "••••key"} : key)});
        }
        const overviewPath = "/api/project/";
        const overview = pathname.startsWith(overviewPath);
        if (overview || ["/api/models", "/api/production/catalog"].includes(pathname)) {
          const project = overview ? decodeURIComponent(pathname.slice(overviewPath.length)) : searchParams.get("project");
          const text = savedText.get(project);
          if (text) {
            try {
              const response = await fetch(request.url);
              assert.equal(response.status, 200, `Cannot read local smoke fixture at ${pathname}`);
              const data = await response.json();
              return fulfill({...data, text: {...data.text, ...text}, text_engine_explicit: true});
            } catch (error) {
              report.errors.push(error.message);
              return respond("Fetch.failRequest", {errorReason: "Failed"});
            }
          }
        }
      }
      return respond("Fetch.continueRequest");
    });
    await Promise.all(["Runtime.enable", "Page.enable", "Network.enable", "Fetch.enable"].map(method => browser.call(method)));
    await exercise(browser, fixture, artifacts, report, {
      expectCreation, expectTextPost, expectReferencePosts,
      setCodex: available => { textFixtureEnabled = true; codexAvailable = available; },
      releaseReference: run => fs.writeFile(path.join(work, `reference-${run}.ready`), ""),
    });
    await checkReadInterceptions();
    assert.deepEqual(report.errors, [], "Unexpected browser JavaScript or interception errors");
    assert.deepEqual(report.failedResponses, [], "Unexpected browser HTTP errors");
    assert.deepEqual(report.blockedRequests, [], "Unexpected browser requests outside the smoke server");
    report.status = "passed";
  } catch (error) {
    await checkReadInterceptions();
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
