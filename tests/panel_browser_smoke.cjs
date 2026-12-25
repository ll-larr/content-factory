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
const episodePlan = "#prod-content";
const workflowDetail = "#workflow-detail";
const projectHeader = "#prod-project-header";
const readEstimate = `${projectHeader} button[data-prod="estimate"][data-view-only]`;
const stepRun = `${workflowDetail} button[data-prod="run"]`;
const stepPermissions = `${workflowDetail} button[data-prod="run-permissions"]`;
const multiEpisodeRun = 'button[data-prod="run-episodes"]';
const stepButton = name => `.workflow-step[data-step-id="${name}"]`;
const dialog = "#veil:not([hidden]) [role=dialog]";
const frames = [[1440, 960], [390, 844]];
const compactFrames = [[768, 900], [360, 800]];
const wideFrame = [2560, 1280];
const laptopFrame = [1366, 768];
const composerProvider = "#composer-provider";
const selectedProvider = (name, available = true) =>
  `${composerProvider}:has(option[value="${name}"]:checked:${available ? "enabled" : "disabled"})`;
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

  async function click(selector, {button = "left", count = 1} = {}) {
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
    for (let clickCount = 1; clickCount <= count; clickCount++) {
      await browser.call("Input.dispatchMouseEvent", {type: "mousePressed", ...point, button, clickCount});
      await browser.call("Input.dispatchMouseEvent", {type: "mouseReleased", ...point, button, clickCount});
    }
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
  const section = name => click(`#prod-navigation [data-prod="section"][data-section="${name}"]`);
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
  async function upload(selector, files) {
    const {root} = await browser.call("DOM.getDocument", {depth: 1});
    const {nodeId} = await browser.call("DOM.querySelector", {nodeId: root.nodeId, selector});
    assert.ok(nodeId, `No fallback file input matches ${selector}`);
    await browser.call("DOM.setFileInputFiles", {nodeId, files});
  }
  return { evaluate, present, click, change, fill, value, tab, section, project, scrollTop, noDialog, cancel, press, escape, upload };
}

async function snapshot(browser, destination, bounds) {
  const pixels = Buffer.from((await browser.call("Page.captureScreenshot", {format: "png", fromSurface: true,
    captureBeyondViewport: false})).data, "base64");
  await fs.writeFile(destination, pixels);
  if (bounds) assert.deepEqual([pixels.readUInt32BE(16), pixels.readUInt32BE(20)], bounds);
}

async function prepareFullscreen(browser, gui, report, name) {
  // Headless Chrome can receive DevTools input even when its page is not focused.
  await browser.call("Page.bringToFront");
  const emulated = !await gui.evaluate(() => document.hasFocus());
  if (emulated) {
    await browser.call("Emulation.setFocusEmulationEnabled", {enabled: true});
  }
  const page = await gui.evaluate(() => ({enabled: document.fullscreenEnabled, focused: document.hasFocus(),
    visibility: document.visibilityState}));
  report.fullscreen[name] = {...page, emulated};
}

async function pauseOnDecodedFrame(gui, selector, fraction) {
  const time = await gui.evaluate(async (key, offset) => {
    const video = document.querySelector(key);
    const decoded = () => new Promise(resolve => video.requestVideoFrameCallback(resolve));
    video.muted = true;
    await video.play();
    await decoded();
    video.pause();
    const frame = decoded();
    const seeked = new Promise(resolve => video.addEventListener("seeked", resolve, {once: true}));
    video.currentTime = video.duration * offset;
    await Promise.all([seeked, frame]);
    return video.currentTime;
  }, [selector, fraction]);
  await poll("a decoded video frame is ready for the screenshot", () => gui.evaluate(key => {
    const video = document.querySelector(key);
    return video.paused && !video.seeking && video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA;
  }, [selector]));
  // The native controls fade out the buffering indicator after the frame is available.
  await delay(350);
  return time;
}

async function checkDock(gui, report, name, ...modelControls) {
  const selectors = ["#prompt", composerProvider, "#send", "#composer-stages > summary", "#references-open", ...modelControls];
  const layout = await gui.evaluate(keys => {
    const dock = document.querySelector(".composer").getBoundingClientRect();
    const workspace = document.getElementById("workspace").getBoundingClientRect();
    const controls = keys.map(key => {
      const control = document.querySelector(key);
      if (!control) return {key};
      const {top, left, bottom, right, width, height} = control.getBoundingClientRect();
      const hit = document.elementFromPoint(left + width / 2, top + height / 2);
      return {key, top, left, bottom, right, width, height, reachable: control.contains(hit)};
    });
    return {width: innerWidth, height: innerHeight, top: dock.top, bottom: dock.bottom,
      workspaceBottom: workspace.bottom, controls};
  }, [selectors]);
  report.layout[name] = {...report.layout[name], dock: layout};
  assert.ok(layout.top >= layout.workspaceBottom - 2 && Math.abs(layout.height - layout.bottom) <= 2,
    `The composer is outside its bottom row in ${name}: ${JSON.stringify(layout)}`);
  for (const control of layout.controls) {
    assert.ok(control.reachable && control.height > 0 && control.width > 0 && control.left >= -1 &&
      control.right <= layout.width + 1 && control.top >= layout.top - 1 && control.bottom <= layout.height + 1,
    `The composer control ${control.key} is outside the visible viewport in ${name}: ${JSON.stringify(control)}`);
  }
}

async function exerciseManual(browser, gui, fixture, report, {timeline, task, viewport, fit, writeShot}) {
  const editor = "#prod-timeline .tl-shell";
  const action = name => `${editor} [data-tl-action="${name}"]`;
  const build = action("build");
  const file = `${editor} [data-tl-slot="file"]`;
  const prompt = "Отражение фонарей в тёмной воде канала";
  await gui.present(editor, "Дорожка кадров");
  await gui.present(`${editor} .tl-lane-empty`, "Добавьте первый кадр");
  assert.equal(await gui.evaluate(() => document.querySelector("#prod-content .workflow") !== null), false);
  await gui.present(`${build}:disabled`);
  await gui.fill("#tl-prompt", prompt);
  await gui.click(`${editor} [data-tl-slot="add"]:enabled`);
  await gui.present(`${editor} .tl-clip-card`, prompt);
  const [unready] = (await timeline()).clips;
  assert.equal(unready.prompt, prompt);
  assert.equal(unready.kind, "prompt");
  assert.equal(unready.image_id, null);
  await gui.present(`${build}:disabled`);

  await browser.call("Page.setInterceptFileChooserDialog", {enabled: true});
  await gui.click(action("replace"));
  await gui.upload(file, [fixture.ref_photo]);
  await poll("the selected prompt has its uploaded image", async () => {
    const data = await timeline();
    return data.ready_count === 1 && data.clips[0].id === unready.id;
  });
  await gui.present(`${editor} .tl-clip-card[aria-pressed="true"] img`);
  await gui.click(action("import"));
  await gui.upload(file, [fixture.second_frame]);
  await gui.present(`${editor} .tl-clip-card[aria-pressed="true"]`, path.basename(fixture.second_frame));
  await browser.call("Page.setInterceptFileChooserDialog", {enabled: false});
  const twoClips = await timeline();
  const second = twoClips.clips[1];
  assert.equal(twoClips.ready_count, 2);
  assert.equal(second.kind, "import");
  assert.notEqual(twoClips.clips[0].image_id, second.image_id);
  await gui.change("#tl-duration:enabled", "1.4");
  await poll("the selected clip duration is saved", async () => (await timeline()).clips[1].duration_sec === 1.4);
  await gui.click(action("left"));
  const ordered = await poll("the changed clip order is saved", async () => {
    const data = await timeline();
    return data.clips[0].id === second.id && data.clips[1].id === unready.id ? data : null;
  });
  await gui.present(`${action("left")}:disabled`);
  await poll("the timeline displays the saved clip order", () => gui.evaluate((first, second) => {
    const [a, b] = Array.from(document.querySelectorAll(".tl-clip-card"), node => node.dataset.clipId);
    return a === first && b === second;
  }, ordered.clips.map(clip => clip.id)));
  await gui.present(`${editor} .tl-readiness[value="2"][max="3"]`);
  await gui.scrollTop();
  await fit("desktop-manual-frames");
  await writeShot("desktop-manual-frames", frames[0]);
  report.actions.push("manual timeline saves a prompt, substitutes a real image, imports a second image, and persists the order and duration");

  const previous = await task();
  await gui.click(`${build}:enabled`, {count: 2});
  await poll("local ffmpeg task completes", async () => {
    const current = await task();
    if (!current || current.id === previous?.id) return false;
    assert.equal(current.kind, "timeline");
    assert.equal(current.timeline_action, "build");
    if (current.status === "failed") throw new Error(`Local ffmpeg assembly failed: ${current.lines.join("\n")}`);
    return current.status === "done";
  });
  const completed = await timeline();
  assert.equal(completed.build.fresh, true);
  assert.equal(completed.build.duration_sec, ordered.duration_sec);
  const player = `${editor} .tl-screen video`;
  await gui.present(player);
  const video = await poll("Chrome decodes the manual 9:16 MP4", () => gui.evaluate(key => {
    const element = document.querySelector(key);
    return element?.videoWidth ? {width: element.videoWidth, height: element.videoHeight,
      duration: element.duration, src: element.getAttribute("src")} : null;
  }, [player]));
  assert.deepEqual([video.width, video.height], [completed.build.format.width, completed.build.format.height]);
  assert.equal(video.width * 16, video.height * 9);
  assert.ok(Math.abs(video.duration - ordered.duration_sec) < 0.06, `Player duration ${video.duration} should match the saved timeline`);
  const download = `${editor} a[download="${fixture.episode}-montage.mp4"]`;
  await gui.present(download, "MP4");
  assert.equal(await gui.evaluate(key => document.querySelector(key).getAttribute("href"), [download]), video.src);
  const media = new URL(video.src, fixture.url);
  assert.equal(media.origin, fixture.url);
  assert.equal(media.pathname, "/api/timeline/media");
  const range = await fetch(media, {headers: {Range: "bytes=0-31"}});
  assert.equal(range.status, 206);
  assert.equal(range.headers.get("content-type"), "video/mp4");
  assert.equal(Buffer.from(await range.arrayBuffer()).toString("ascii", 4, 8), "ftyp");
  await gui.evaluate(async key => {
    const element = document.querySelector(key);
    element.muted = true;
    await element.play();
  }, [player]);
  await poll("the manual video plays", () => gui.evaluate(key => document.querySelector(key).currentTime > 0.1, [player]));
  await gui.evaluate(key => document.querySelector(key).pause(), [player]);
  await gui.present(`${editor} .tl-readiness[value="3"][max="3"]`);
  await gui.scrollTop();
  await writeShot("desktop-manual-mp4", frames[0]);
  await viewport(frames[1]);
  await gui.scrollTop();
  await fit("mobile-manual-frames");
  await writeShot("mobile-manual-frames", frames[1]);
  await gui.evaluate(() => document.querySelector(".tl-deck").scrollIntoView({block: "end"}));
  await writeShot("mobile-manual-track", frames[1]);
  await viewport(frames[0]);
  await gui.change("#tl-duration:enabled", "1.7");
  await gui.click(`${action("video-view")}:enabled`);
  await gui.present(`${editor} .tl-outdated`, "Предыдущая сборка");
  const outdated = await timeline();
  assert.equal(outdated.build.fresh, false);
  assert.equal(outdated.build.id, completed.build.id);
  assert.equal(await gui.evaluate(key => document.querySelector(key).getAttribute("src"), [player]), video.src);
  report.manualVideo = {width: video.width, height: video.height, duration: video.duration};
  report.actions.push("local ffmpeg assembles a playable portrait MP4, serves a byte range, and keeps the previous export after an edit");
}

async function exerciseWidePreview(browser, gui, fixture, report, {timeline, task, viewport, fit, writeShot, state, noToasts}) {
  const editor = "#prod-timeline .tl-manual";
  const monitor = `${editor} .tl-monitor`;
  const mediaFrame = `${monitor} .tl-frame`;
  const player = `${mediaFrame} video`;
  const fullscreen = `${monitor} [data-tl-action="fullscreen"]`;
  const action = name => `${editor} [data-tl-action="${name}"]`;
  const draft = "Сделай отражение лодки заметнее.";
  const frameDraft = "Продолжение прохода камеры над водой";
  const model = "#text-codex-model";
  const effort = "#text-codex-effort";
  const previewLayout = () => gui.evaluate((editorKey, monitorKey, frameKey) => {
    const rect = element => element.getBoundingClientRect().toJSON();
    const stage = document.querySelector(editorKey);
    const target = document.querySelector(monitorKey);
    const frame = document.querySelector(frameKey);
    const media = frame.querySelector("img, video");
    return {width: innerWidth, height: innerHeight, stage: rect(stage), monitor: rect(target), frame: rect(frame),
      screen: rect(target.querySelector(".tl-screen")), workspace: rect(document.getElementById("workspace")),
      media: rect(media), fit: getComputedStyle(media).objectFit, mode: target.dataset.fullscreen,
      native: document.fullscreenElement === target, anyFullscreen: Boolean(document.fullscreenElement)};
  }, [editor, monitor, mediaFrame]);
  const fitFrame = layout => {
    const {frame, media, monitor, screen, fit} = layout;
    assert.ok(Math.abs(frame.width / frame.height - 16 / 9) < 0.035, `Preview aspect changed: ${JSON.stringify(frame)}`);
    assert.ok(screen.width >= monitor.width - 4,
      `The screen leaves a gap inside the monitor: ${JSON.stringify({screen, monitor})}`);
    assert.ok(frame.height >= Math.min(screen.height, screen.width * 9 / 16) * 0.9,
      `The displayed image does not fill the monitor: ${JSON.stringify({frame, screen})}`);
    assert.ok(fit === "contain" && Math.abs(media.width - frame.width) <= 4 &&
      Math.abs(media.height - frame.height) <= 4, `The media is cropped or does not fill the frame: ${JSON.stringify({media, frame, fit})}`);
  };
  const checkPreview = async (name, minHeight = 0) => {
    await fit(name, true);
    await checkDock(gui, report, name, model, effort);
    const layout = await previewLayout();
    report.layout[name].preview = layout;
    const {stage, workspace, frame, width} = layout;
    assert.ok(stage.width >= workspace.width * 0.94 || (width < 900 && workspace.width - stage.width <= 24),
      `The workspace leaves excessive side margins in ${name}: ${JSON.stringify({stage, workspace})}`);
    assert.ok(frame.top >= workspace.top - 1 && frame.bottom <= workspace.bottom + 1,
      `The preview needs scrolling in ${name}: ${JSON.stringify({frame, workspace})}`);
    assert.ok(frame.height >= minHeight && (minHeight > 0 || frame.width >= width * 0.8),
      `The visible preview is too small in ${name}: ${JSON.stringify(frame)}`);
    fitFrame(layout);
  };
  const assertFullscreen = async (mode, name) => {
    const layout = await poll("the monitor enters fullscreen", async () => {
      const current = await previewLayout();
      return current.mode ? current : null;
    });
    report.layout[name] = {preview: layout};
    report.fullscreen.events = await gui.evaluate(() => window.__smokeFullscreenEvents);
    assert.equal(layout.mode, mode, `Unexpected fullscreen mode: ${JSON.stringify(report.fullscreen)}`);
    const click = report.fullscreen.events.findLast(event => event.type === "click");
    assert.ok(click?.trusted && click.active, `Fullscreen must begin with trusted browser input: ${JSON.stringify(click)}`);
    assert.equal(layout.native, mode === "native");
    assert.equal(layout.anyFullscreen, mode === "native");
    assert.ok(layout.monitor.width >= layout.width - 2 && layout.monitor.height >= layout.height - 2 &&
      layout.screen.bottom >= layout.monitor.bottom - 2,
      `The monitor does not cover fullscreen: ${JSON.stringify(layout)}`);
    fitFrame(layout);
    await gui.present(fullscreen, "Выйти из полноэкранного режима");
  };

  await viewport(wideFrame);
  await gui.project(fixture.wide_manual);
  await gui.present(`${projectHeader} h1`, fixture.wide_manual);
  await gui.present('input[name="project-autonomy"][value="manual"]:checked + span');
  const original = await timeline();
  assert.equal(original.format.aspect, "16:9");
  assert.equal(original.ready_count, 2);
  assert.equal(original.build, null);
  await poll("a real landscape image is loaded in the monitor", () => gui.evaluate(key => {
    const shot = document.querySelector(`${key} img`);
    return shot?.naturalWidth > 0 && shot.naturalWidth * 9 === shot.naturalHeight * 16;
  }, [mediaFrame]));
  await gui.present(selectedProvider("codex"));
  await gui.present(`${model}:enabled`, codexVision.label);
  await checkPreview("desktop-wide-manual-frame", wideFrame[1] * 0.6);
  await noToasts();
  await writeShot("desktop-wide-manual-frame", wideFrame);
  report.actions.push("a real 16:9 frame and the model controls are visible as soon as the wide manual project opens");

  const before = await state();
  const previous = await task();
  await gui.click(`${action("build")}:enabled`);
  await poll("local landscape assembly completes", async () => {
    const current = await task();
    if (!current || current.id === previous?.id) return false;
    assert.equal(current.project, fixture.wide_manual);
    assert.equal(current.timeline_action, "build");
    if (current.status === "failed") throw new Error(current.lines.join("\n"));
    return current.status === "done";
  });
  const assembled = await timeline();
  assert.equal(assembled.build.fresh, true);
  assert.deepEqual(assembled.clips, original.clips);
  assert.deepEqual((await state()).posts, [...before.posts, "/api/timeline"]);
  await gui.present(`${action("video-view")}[aria-pressed="true"]`);
  const video = await poll("Chrome decodes the manual 16:9 MP4", () => gui.evaluate(key => {
    const value = document.querySelector(key);
    return value?.videoWidth ? {width: value.videoWidth, height: value.videoHeight, duration: value.duration,
      src: value.getAttribute("src")} : null;
  }, [player]));
  assert.deepEqual([video.width, video.height], [assembled.build.format.width, assembled.build.format.height]);
  assert.equal(video.width * 9, video.height * 16);
  assert.ok(Math.abs(video.duration - assembled.duration_sec) < 0.06, "The landscape MP4 duration must match the timeline");
  const source = new URL(video.src, fixture.url);
  assert.equal(source.origin, fixture.url);
  assert.equal(source.pathname, "/api/timeline/media");
  assert.equal(source.searchParams.get("id"), assembled.build.id);
  report.wideVideo = {width: video.width, height: video.height, duration: video.duration};
  await gui.evaluate(key => { window.__smokeWideVideo = document.querySelector(key); }, [player]);
  const time = await pauseOnDecodedFrame(gui, player, 0.62);

  await gui.scrollTop();
  await checkPreview("desktop-wide-manual", wideFrame[1] * 0.6);
  await writeShot("desktop-wide-manual", wideFrame);
  await viewport(laptopFrame);
  await gui.scrollTop();
  await checkPreview("desktop-standard-manual", 340);
  await writeShot("desktop-standard-manual", laptopFrame);
  for (const size of [frames[1], compactFrames[1]]) {
    await viewport(size);
    await gui.scrollTop();
    const name = `mobile-wide-manual-${size[0]}`;
    await checkPreview(name);
    await writeShot(name, size);
  }
  await gui.evaluate(() => { document.getElementById("workspace").scrollTop = 500; });
  assert.ok(await gui.evaluate(() => document.getElementById("workspace").scrollTop > 0));
  await checkDock(gui, report, "mobile-wide-manual-scrolled", model, effort);
  await gui.fill("#prompt", draft);
  await gui.evaluate(key => document.querySelector(key).focus({preventScroll: true}), [model]);
  await gui.press("End", 35);
  assert.equal(await gui.value(model), codexText.id, "Selecting a real model with the keyboard must update the dock");
  await gui.present(`${effort}[title*="Низкое (low)"]`, "low");
  await gui.scrollTop();
  await checkDock(gui, report, "mobile-model-choice", model, effort);
  await writeShot("mobile-model-choice", compactFrames[1]);
  assert.equal(await gui.value("#prompt"), draft);
  report.actions.push("the landscape video fits normal desktop and 390/360 mobile, and the bottom dock stays reachable while scrolling and selecting a model");

  await viewport(wideFrame);
  await gui.fill("#tl-prompt", frameDraft);
  await gui.scrollTop();
  const selectedClip = `${editor} .tl-clip-card[aria-pressed="true"]`;
  const selected = await gui.evaluate(key => document.querySelector(key)?.dataset.clipId, [selectedClip]);
  assert.ok(selected);
  const checkRestored = async name => {
    await poll("fullscreen exit returns the editor", async () => {
      const current = await previewLayout();
      return !current.anyFullscreen && !current.mode;
    });
    await gui.present(fullscreen, "На весь экран");
    await gui.present(`${fullscreen}:focus`);
    await checkPreview(name, wideFrame[1] * 0.6);
    const restored = await gui.evaluate(key => {
      const current = document.querySelector(key);
      return {samePlayer: current === window.__smokeWideVideo, src: current.getAttribute("src"),
        time: current.currentTime, paused: current.paused};
    }, [player]);
    assert.equal(restored.samePlayer, true, "Fullscreen must keep the actual video element");
    assert.equal(restored.src, video.src);
    assert.ok(restored.paused && Math.abs(restored.time - time) < 0.075, `The video lost its paused position: ${JSON.stringify(restored)}`);
    assert.equal(await gui.value("#tl-prompt"), frameDraft);
    assert.equal(await gui.value("#prompt"), draft);
    assert.equal(await gui.value(model), codexText.id);
    assert.equal(await gui.evaluate(key => document.querySelector(key)?.dataset.clipId, [selectedClip]), selected);
  };

  await prepareFullscreen(browser, gui, report, "manualPage");
  await gui.evaluate(key => {
    const target = document.querySelector(key);
    const details = () => ({mode: target.dataset.fullscreen, enabled: document.fullscreenEnabled,
      element: document.fullscreenElement?.className, focused: document.hasFocus(),
      active: navigator.userActivation.isActive, visibility: document.visibilityState});
    const events = window.__smokeFullscreenEvents = [];
    for (const type of ["fullscreenerror", "fullscreenchange"]) {
      document.addEventListener(type, event => events.push({type, trusted: event.isTrusted, ...details()}));
    }
    target.addEventListener("click", event => {
      if (event.target.closest('[data-tl-action="fullscreen"]')) events.push({type: "click", trusted: event.isTrusted, ...details()});
    }, {capture: true});
  }, [monitor]);
  await gui.present(fullscreen, "На весь экран");
  await gui.click(fullscreen);
  await assertFullscreen("native", "desktop-wide-fullscreen");
  await writeShot("desktop-wide-fullscreen");
  await gui.escape();
  await checkRestored("desktop-wide-escape-return");
  await gui.click(fullscreen);
  await assertFullscreen("native", "desktop-wide-fullscreen-button");
  await gui.click(fullscreen);
  await checkRestored("desktop-wide-button-return");
  report.actions.push("a real Chrome user gesture enters native fullscreen and Esc or the visible button restores the editor and the same paused MP4");

  await gui.evaluate(key => {
    document.querySelector(key).requestFullscreen = () => Promise.reject(new DOMException("Denied by fixture", "NotAllowedError"));
  }, [monitor]);
  await gui.click(fullscreen);
  await assertFullscreen("fallback", "desktop-wide-fullscreen-fallback");
  await writeShot("desktop-wide-fullscreen-fallback", wideFrame);
  await gui.escape();
  await checkRestored("desktop-wide-fallback-return");
  await gui.evaluate(key => { delete document.querySelector(key).requestFullscreen; }, [monitor]);
  assert.deepEqual(await timeline(), assembled);
  report.actions.push("a denied Fullscreen API request uses the viewport fallback and Esc returns without changing the saved timeline");
}

function modelProfilesFixture(catalog, saved) {
  return {...catalog, hardware: {gpu: "NVIDIA GeForce RTX 2060", vram_gb: 6, ram_gb: 32,
    compute_capability: 7.5}, roles: catalog.roles.map(role => {
    if (role.role !== "image") return role;
    const existing = role.candidates.find(row => row.provider === "wangp" && row.model === saved);
    const ready = {...existing, name: "Z-Image Turbo 6B", profile: {family: "Z-Image", quality: 3,
      vram: [8, 12], ram: [24, 32], fit: "heavy", fit_reason: "У этого ПК 6 ГБ VRAM, ориентир от 8 ГБ.",
      description: "Текстовая генерация кадров. Turbo рассчитана на быстрый перебор вариантов."}};
    const light = {...existing, model: "fixture-speed", name: "FLUX.2 Klein Turbo 4B", profile: {family: "FLUX.2", quality: 2,
      vram: [4, 6], ram: [16, 24], fit: "fits", description: "Ускоренная версия для коротких проб."}};
    const missing = {...existing, model: "fixture-z-image-extended-research-controlnet-q4-k-m", local_available: false,
      selectable: false, availability_status: "missing", reason: "Файлы модели WanGP отсутствуют",
      name: "Z-Image Turbo Fun ControlNet v2.1 — экспериментальная сборка с длинным именем",
      profile: {family: "Z-Image", quality: "special", vram: [6, 8], ram: [16, 24], fit: "trial",
        fit_reason: "Модель близка к пределу по видеопамяти.", warning: "Нужен совместимый загрузчик ControlNet.",
        description: "Создаёт изображение по управляющей карте ControlNet. При сравнении версий используйте одинаковое исходное изображение и управляющую карту. В этом варианте сжатые веса снижают требования к памяти и могут менять детализацию изображения."}};
    const others = Array.from({length: 111}, (_, index) => ({...missing, model: `fixture-library-${index + 1}`,
      name: `Модель справочника ${index + 1}`, profile: {quality: "unknown", fit: "unknown"}}));
    return {...role, candidates: [...role.candidates.filter(row => row.provider !== "wangp"), ready, light, missing, ...others]};
  })};
}

async function exercise(browser, fixture, artifacts, report, {expectCreation, enableCreatedEngine, setCodex, expectTextPost,
  expectReferencePosts, releaseReference, expectLaunch, showModelProfiles}) {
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
  const composer = () => gui.present(".composer:not([hidden]) #prompt");
  const step = async (name, status) => {
    const button = stepButton(name);
    await gui.click(button);
    await gui.present(`${button}[aria-pressed="true"]${status ? `[data-step-state="${status}"]` : ""}`);
  };
  const modeRadio = mode => `input[name="project-autonomy"][value="${mode}"]`;
  const bypass = "#bypass-permission[role=switch]";
  const expectMode = async mode => {
    await gui.present(`#project-mode:not([hidden]) label:has(${modeRadio(mode)}:checked:enabled)`);
    assert.equal(await gui.evaluate(() => document.querySelectorAll('#project-mode input[name="project-autonomy"]:checked').length), 1);
  };
  const setMode = async mode => {
    await gui.click(`#project-mode label:has(${modeRadio(mode)}:enabled)`);
    await expectMode(mode);
  };
  const openMaterials = async () => {
    const details = `${workflowDetail} .workflow-materials`;
    if (await gui.evaluate(key => !document.querySelector(key)?.open, [details])) await gui.click(`${details} > summary`);
    await gui.present(`${details}[open]`);
  };
  async function fixtureRead(apiPath, values = {}) {
    const query = new URLSearchParams(values);
    const reply = await fetch(`${fixture.url}${apiPath}?${query}`);
    assert.equal(reply.status, 200, `Cannot read the fixture at ${apiPath}`);
    return reply.json();
  }
  const overview = project => fixtureRead(`/api/project/${encodeURIComponent(project)}`);
  const savedBrief = project => fixtureRead("/api/project-edit", {project});
  const timeline = (project = fixture.created) => fixtureRead("/api/timeline", {project, episode: fixture.episode});
  const permissionsForm = `${dialog} form[data-prod-form="launch"]:has(#prod-run-permissions)`;
  const noPermission = () => gui.evaluate(selector => {
    const form = document.querySelector(selector);
    const grants = Array.from(form.querySelectorAll("[data-grant]"));
    const fields = Array.from(form.querySelectorAll("[data-grant-fields]"));
    return grants.length > 0 && grants.every(box => !box.checked) && fields.every(field => field.hidden)
      && form.querySelector('input[name="limit_usd"]').value === "";
  }, [permissionsForm]);
  const estimateIsReadOnly = () => gui.evaluate(selector =>
    !document.querySelector(`${selector} :is([type=submit], [data-grant], [name=limit_usd])`), [dialog]);
  const launchVersions = async project => {
    const {preview} = await fixtureRead("/api/production/plan", {project, episode: fixture.episode});
    return {expected_plans: {[fixture.episode]: preview.plan_sha}, expected_inputs: {[fixture.episode]: preview.approval_sha}};
  };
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
  const retention = `${dialog} #np-retention`;
  const resetRetention = `${dialog} #np-retention-reset`;
  const retentionFill = `${dialog} .np-retention-fill`;
  const projectTheme = `${dialog} [data-np="theme"]`;
  const setRetentionMedia = (motion, colors = "none") => browser.call("Emulation.setEmulatedMedia", {features: [
    {name: "prefers-color-scheme", value: "dark"},
    {name: "prefers-reduced-motion", value: motion},
    {name: "forced-colors", value: colors},
  ]});
  const assertProjectThemePlaceholder = async () => {
    const {placeholder, size, viewportWidth} = await gui.evaluate(key => {
      const field = document.querySelector(key);
      // Measure the wrapping even when the edit field contains a saved brief.
      const sample = field.cloneNode();
      sample.value = field.placeholder;
      field.after(sample);
      const {scrollHeight, scrollWidth, clientHeight, clientWidth} = sample;
      sample.remove();
      return {placeholder: field.placeholder, size: {scrollHeight, scrollWidth, clientHeight, clientWidth}, viewportWidth: innerWidth};
    }, [projectTheme]);
    assert.equal(placeholder, "О чём фильм или ролик? Это поможет модели лучше понять сюжет.");
    assert.ok(size.scrollHeight <= size.clientHeight + 1 && size.scrollWidth <= size.clientWidth + 1,
      `The project theme placeholder must fit at ${viewportWidth}px: ${JSON.stringify(size)}`);
  };
  const retentionLabels = [
    ["Выключено", "без специальных приёмов"],
    ["Естественное", "естественный темп"],
    ["Усиленное", "к следующему вопросу"],
    ["Максимальное", "Интрига с первых секунд"],
  ];
  const assertRetention = async index => {
    const [label, description] = retentionLabels[index];
    await gui.present(`${retention}[aria-valuetext="${label}"]`);
    assert.equal(await gui.value(retention), String(index));
    await gui.present(`${dialog} #np-retention-value`, label);
    await gui.present(`${dialog} #np-retention-description`, description);
  };
  const retentionFrame = () => gui.evaluate(key => {
    const fill = document.querySelector(key);
    const scale = fill.parentElement;
    const center = element => {
      const {left, width} = element.getBoundingClientRect();
      return left + width / 2;
    };
    return {
      fill: fill.getBoundingClientRect().right,
      thumb: center(fill.firstElementChild),
      ticks: Array.from(scale.querySelectorAll(":scope > span"), center),
      height: scale.closest(".np-retention").getBoundingClientRect().height,
      moving: fill.getAnimations().length > 0,
    };
  }, [retentionFill]);
  const assertRetentionRest = async index => {
    await assertRetention(index);
    const frame = await retentionFrame();
    assert.equal(frame.moving, false, "A settled or freshly rendered slider must have no animation");
    assert.ok(Math.abs(frame.thumb - frame.fill) <= 1 && Math.abs(frame.thumb - frame.ticks[index]) <= 1,
      `The fill and thumb must reach tick ${index}: ${JSON.stringify(frame)}`);
    return frame;
  };
  const assertRetentionMotion = async (from, to, interact, capture = false) => {
    const start = await assertRetentionRest(from);
    // Freeze the actual CSS transition at its first frame regardless of CDP or host speed.
    await gui.evaluate(key => {
      const fill = document.querySelector(key);
      fill.addEventListener("transitionrun", () => fill.getAnimations()[0].pause(), {once: true});
    }, [retentionFill]);
    await interact();
    await assertRetention(to);
    const timing = await poll("the retention transition can be sampled", () => gui.evaluate(async key => {
      const [motion] = document.querySelector(key).getAnimations();
      if (motion?.playState !== "paused") return null;
      await motion.ready;
      const {delay, duration} = motion.effect.getTiming();
      motion.currentTime = duration / 4;
      return {delay, duration};
    }, [retentionFill]));
    assert.equal(timing.delay, 0);
    assert.ok(timing.duration >= 160 && timing.duration <= 220);
    const during = await retentionFrame();
    const [left, right] = [during.ticks[from], during.ticks[to]].sort((a, b) => a - b);
    assert.ok(left + 1 < during.thumb && during.thumb < right - 1 && Math.abs(during.thumb - during.fill) <= 1,
      `The fill and thumb must move together between ticks ${from} and ${to}: ${JSON.stringify(during)}`);
    if (capture) await writeShot("desktop-retention-in-motion", frames[0]);
    await gui.evaluate(async key => {
      const [motion] = document.querySelector(key).getAnimations();
      motion.play();
      await motion.finished;
    }, [retentionFill]);
    const end = await assertRetentionRest(to);
    assert.equal(during.height, start.height, "Moving the retention control must keep its layout steady");
    assert.equal(end.height, start.height, "The settled control must have the same height");
    if (capture) {
      report.layout.retentionMotion = {timing, start, during, end};
      await writeShot("desktop-retention-keyboard", frames[0]);
    }
  };
  const retentionPoint = async index => {
    const {x, y, hittable, height} = await gui.evaluate((key, tick) => {
      const slider = document.querySelector(key);
      slider.scrollIntoView({block: "center", inline: "nearest"});
      const dot = slider.parentElement.querySelector(".np-retention-scale").children[tick];
      const bounds = dot.getBoundingClientRect();
      const x = bounds.left + bounds.width / 2;
      const y = bounds.top + bounds.height / 2;
      return {x, y, hittable: document.elementFromPoint(x, y) === slider, height: slider.getBoundingClientRect().height};
    }, [retention, index]);
    assert.ok(hittable && height >= 44, `Retention tick ${index} must be reachable inside a 44px touch target`);
    return {x, y};
  };
  const tapRetention = async index => {
    await browser.call("Input.dispatchTouchEvent", {type: "touchStart", touchPoints: [await retentionPoint(index)]});
    await browser.call("Input.dispatchTouchEvent", {type: "touchEnd", touchPoints: []});
  };
  const chooseFormat = async (format, label, size, checkHeight = false) => {
    await gui.click(formatCard(format));
    await gui.present(`${dialog} #np-title`);
    await gui.present(`${dialog} [data-np="name"]`);
    await gui.present(`${dialog} #np-create`);
    assert.equal(await gui.value(`${dialog} [data-np="format"]`), format);
    await assertRetention(1);
    await assertProjectThemePlaceholder();
    await fit(label);
    if (checkHeight) {
      const fits = await gui.evaluate(key => {
        const element = document.querySelector(key);
        return element.scrollHeight <= element.clientHeight + 1;
      }, [dialog]);
      assert.ok(fits, `The new project form should fit vertically in ${label}`);
    }
    if (size) await writeShot(label, size);
    await gui.escape();
    await gui.noDialog();
    await assertWelcome(format);
  };
  const assertTheme = async theme => {
    await gui.present(`html[data-astryx-theme="neutral"][data-theme="${theme}"]`);
    assert.equal(await gui.evaluate(() => localStorage.getItem("content-factory.theme")), theme);
  };

  await setRetentionMedia("reduce");
  await viewport(frames[0]);
  await loadPage("Page.navigate", {url: fixture.url});
  await assertWelcome();
  await gui.present("#balances", "WaveSpeed");
  await gui.present('html[data-astryx-theme="neutral"][data-theme="light"]');
  await fit("desktop-start");
  await posterLayout("desktop-start", false);
  await writeShot("desktop-start", frames[0]);
  await chooseFormat("wide_16x9", "desktop-create", frames[0]);
  await viewport(laptopFrame);
  await gui.scrollTop();
  await chooseFormat("wide_16x9", "laptop-retention-create", laptopFrame, true);

  await viewport(frames[1]);
  await gui.scrollTop();
  await assertWelcome();
  await fit("mobile-start");
  await posterLayout("mobile-start", true, true);
  await writeShot("mobile-start", frames[1]);
  await chooseFormat("shorts_9x16", "mobile-create", frames[1], true);
  for (const size of compactFrames) {
    await viewport(size);
    await gui.scrollTop();
    await fit(`start-${size[0]}`);
    await posterLayout(`start-${size[0]}`, size[0] === 360, size[0] === 360);
    if (size[0] === 360) await chooseFormat("shorts_9x16", "mobile-retention-360-create", size, true);
    else await chooseFormat("shorts_9x16", `create-${size[0]}`);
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
    name: fixture.created, theme: "Утренняя прогулка вдоль канала.",
    format: "shorts_9x16", duration_sec: 37, language: "en", retention_mode: "maximum",
  };
  await setRetentionMedia("no-preference");
  try {
    await gui.click(formatCard(projectInput.format));
    await assertRetentionRest(1);
    await gui.fill(`${dialog} [data-np="name"]`, projectInput.name);
    await gui.fill(projectTheme, projectInput.theme);
    await gui.fill(`${dialog} [data-np="duration_sec"]`, String(projectInput.duration_sec));
    await gui.change(`${dialog} [data-np="language"]`, projectInput.language);
    const {root} = await browser.call("DOM.getDocument", {depth: 1});
    const {nodeId} = await browser.call("DOM.querySelector", {nodeId: root.nodeId, selector: retention});
    const {nodes: [sliderNode]} = await browser.call("Accessibility.getPartialAXTree", {nodeId, fetchRelatives: false});
    assert.equal(sliderNode.role.value, "slider");
    assert.equal(sliderNode.name.value, "Удержание внимания");
    await gui.click(resetRetention);
    await gui.press("Tab", 9, {modifiers: 8});
    await gui.present(`${retention}:focus-visible`);
    await assertRetentionMotion(1, 3, () => gui.press("End", 35), true);
    await assertRetentionMotion(3, 2, () => gui.press("ArrowLeft", 37));
    await assertRetentionMotion(2, 0, () => gui.press("Home", 36));
    await assertRetentionMotion(0, 1, () => gui.press("ArrowRight", 39));
    await assertRetentionMotion(1, 2, async () => {
      const point = await retentionPoint(2);
      await browser.call("Input.dispatchMouseEvent", {type: "mousePressed", ...point, button: "left", clickCount: 1});
      await browser.call("Input.dispatchMouseEvent", {type: "mouseReleased", ...point, button: "left", clickCount: 1});
    });
    await assertRetentionMotion(2, 1, () => gui.click(resetRetention));
    await assertRetentionMotion(1, 3, async () => {
      const start = await retentionPoint(1);
      const end = await retentionPoint(3);
      await browser.call("Input.dispatchMouseEvent", {type: "mousePressed", ...start, button: "left", buttons: 1, clickCount: 1});
      await browser.call("Input.dispatchMouseEvent", {type: "mouseMoved", ...end, button: "left", buttons: 1});
      await browser.call("Input.dispatchMouseEvent", {type: "mouseReleased", ...end, button: "left", clickCount: 1});
    });

    const genreField = `${dialog} [data-np="genre"]`;
    const formatField = `${dialog} [data-np="format"]`;
    const originalGenre = await gui.value(genreField);
    await gui.change(genreField, "educational");
    await gui.change(formatField, "wide_16x9");
    await assertRetentionRest(3);
    await gui.change(formatField, projectInput.format);
    await gui.change(genreField, originalGenre);
    await assertRetentionRest(3);
  } finally {
    await setRetentionMedia("reduce");
  }
  await gui.click(resetRetention);
  await assertRetentionRest(1);
  await gui.press("Tab", 9, {modifiers: 8});
  await gui.press("End", 35);
  await assertRetentionRest(3);
  assert.equal(await gui.evaluate(key => getComputedStyle(document.querySelector(key)).transitionDuration, [retentionFill]), "0s");
  await setRetentionMedia("reduce", "active");
  try {
    const {forcedColors, fill, track, thumbBorder} = await gui.evaluate(key => {
      const element = document.querySelector(key);
      return {
        forcedColors: matchMedia("(forced-colors: active)").matches,
        fill: getComputedStyle(element).backgroundColor,
        track: getComputedStyle(element.parentElement).backgroundColor,
        thumbBorder: getComputedStyle(element.firstElementChild).borderColor,
      };
    }, [retentionFill]);
    assert.ok(forcedColors && fill !== track && thumbBorder !== track, "Forced colors preserve the fill and thumb outline");
    await writeShot("desktop-retention-forced-colors", frames[0]);
  } finally {
    await setRetentionMedia("reduce");
  }
  const created = expectCreation(projectInput);
  await gui.click(`${dialog} #np-form #np-create[type="submit"]`, {count: 2});
  await created();
  await gui.noDialog();
  const createdCard = `[data-project=${JSON.stringify(fixture.created)}]`;
  const filledCard = `[data-project=${JSON.stringify(fixture.filled)}]`;
  const activeCreated = `${createdCard}[aria-current="true"]`;
  const activeFilled = `${filledCard}[aria-current="true"]`;
  await gui.present(activeCreated);
  await gui.present(`${projectHeader} h1`, projectInput.name);
  await gui.present(projectHeader, projectInput.theme);
  await gui.present(`${episodePlan} .workflow .workflow-progress`);
  assert.equal((await savedBrief(fixture.created)).fields.retention_mode, projectInput.retention_mode);
  const createdEpisode = (await overview(fixture.created)).episodes[0];
  assert.equal(createdEpisode.next?.kind, "text");
  assert.deepEqual(createdEpisode.cast, []);
  assert.equal(createdEpisode.production.render_current, false);
  await gui.present(`${stepButton(createdEpisode.next.stage)}[aria-pressed="true"]`);
  await gui.present(`${workflowDetail} .workflow-engine [data-go-tab="models"]`, "Открыть модели");
  await expectMode("checkpoints");
  await gui.present(`${bypass}:disabled:not(:checked)`);
  assert.equal(await gui.evaluate(() => document.querySelectorAll("[data-project]").length), 6);
  assert.deepEqual((await state()).posts, ["/api/new"]);
  await gui.present(".toast", fixture.created);
  await noToasts();
  report.actions.push("the native create form persists the short video draft and opens the new project without a duplicate POST or reload");
  report.actions.push("the retention thumb and fill move together on keyboard input, track clicks, dragging and reset, and appear at the saved level on open or redraw");
  report.actions.push("reduced motion settles retention immediately, and the slider remains distinguishable in forced colors");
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
  await gui.present(`${stepButton(createdEpisode.next.stage)}[aria-pressed="true"]`);
  report.actions.push("left and right arrows move focus and activate the adjacent tab");
  report.actions.push("new project opens without selected media models");

  await gui.project(fixture.filled);
  await gui.present(`${projectHeader} h1`, "Вечерний вокзал");
  await gui.click("#theme");
  await assertTheme("dark");
  const projectMenu = '#project-menu[role="menu"]';
  const gear = `.project-card:has(${createdCard}) [data-project-settings]`;
  await gui.click(`${createdCard}[aria-current="false"]`, {button: "right"});
  await gui.present(projectMenu, "Редактировать бриф");
  await gui.present(`${gear}[aria-expanded="true"]`);
  await gui.present(activeFilled);
  await gui.press("ArrowDown", 40);
  await gui.present(`${projectMenu} [data-project-action="delete"]:focus`);
  await gui.press("ArrowUp", 38);
  const editBrief = `${projectMenu} [data-project-action="edit"][aria-disabled="false"]`;
  await gui.present(`${editBrief}:focus`);
  await gui.click(editBrief);
  await gui.present(`${dialog} #np-title`, "Настройки проекта");
  await assertRetention(3);
  await gui.present(`${dialog} #np-retention-scope`, "Готовые материалы сохраняются");
  await assertProjectThemePlaceholder();
  assert.equal(await gui.value(projectTheme), projectInput.theme);
  const revisedBrief = {name: "Канал на рассвете", theme: "Прогулка вдоль канала после дождя."};
  await gui.fill(`${dialog} [data-np="name"]`, revisedBrief.name);
  await gui.fill(projectTheme, revisedBrief.theme);
  await browser.call("Emulation.setTouchEmulationEnabled", {enabled: true, maxTouchPoints: 1});
  try {
    await setRetentionMedia("no-preference");
    await viewport(frames[1]);
    await assertProjectThemePlaceholder();
    await assertRetentionMotion(3, 2, () => tapRetention(2));
    await fit("mobile-retention-390-dark");
    await writeShot("mobile-retention-390-dark", frames[1]);
    const narrow = compactFrames[1];
    await viewport(narrow);
    await assertProjectThemePlaceholder();
    await assertRetentionMotion(2, 3, () => tapRetention(3));
    await fit("mobile-retention-360-dark");
    await writeShot("mobile-retention-360-dark", narrow);
    await assertRetentionMotion(3, 2, () => tapRetention(2));
  } finally {
    await setRetentionMedia("reduce");
    await browser.call("Emulation.setTouchEmulationEnabled", {enabled: false});
  }
  await gui.click(`${dialog} #np-create[type="submit"]`);
  await gui.noDialog();
  await viewport(frames[0]);
  await gui.click("#theme");
  await assertTheme("light");
  await gui.present(createdCard, revisedBrief.name);
  await gui.present(activeFilled);
  assert.equal((await overview(fixture.created)).theme, revisedBrief.theme);
  assert.equal((await savedBrief(fixture.created)).fields.retention_mode, "enhanced");
  await gui.click(gear);
  await gui.click(editBrief);
  await assertRetention(2);
  await gui.escape();
  await gui.noDialog();
  await gui.click(gear);
  await gui.present(projectMenu, "Удалить проект");
  await gui.click(`${projectMenu} [data-project-action="delete"]:not([aria-disabled="true"])`);
  await gui.present(`${dialog} #dp-form`);
  await gui.fill("#dp-name", projectInput.name);
  await gui.present("#dp-confirm:disabled");
  await gui.escape();
  await gui.noDialog();
  await gui.present(`${gear}:focus`);
  await gui.present(activeFilled);
  assert.deepEqual((await state()).posts, ["/api/new", "/api/project-edit"]);
  report.actions.push("the inactive project has a context menu and gear, its brief saves in place, and the delete form requires its current title");
  report.actions.push("a saved retention level reopens correctly, animates on taps at 390px and 360px in dark mode, and persists after saving the edit");
  report.actions.push("the project theme placeholder fits in both forms on desktop and mobile");

  enableCreatedEngine();
  await gui.project(fixture.created);
  await gui.present(activeCreated);
  await gui.present(`${projectHeader} h1`, revisedBrief.name);
  await expectMode("checkpoints");
  await setMode("full");
  await gui.present(`${bypass}:enabled:not(:checked)`);
  await gui.click(`#project-bypass:has(${bypass}:enabled) > span`);
  await gui.present(`${bypass}:enabled:checked`);
  const savedAuto = await overview(fixture.created);
  assert.equal(savedAuto.autonomy, "full");
  assert.equal(savedAuto.bypass_permission, true);
  await gui.present(`${stepRun}:enabled`, "Запустить серию");
  assert.equal(await gui.evaluate(key => Boolean(document.querySelector(key)), [multiEpisodeRun]), false);
  await gui.scrollTop();
  await fit("desktop-auto");
  await writeShot("desktop-auto", frames[0]);
  await gui.click(readEstimate);
  await gui.present(`${dialog} h3`, "Смета · Авто");
  await gui.present(`${dialog} .prod-quote-total`, "Без оплаты внешнему API");
  assert.ok(await estimateIsReadOnly());
  await gui.cancel();
  await loadPage("Page.reload", {ignoreCache: true});
  await gui.project(fixture.created);
  await expectMode("full");
  await gui.present(`${bypass}:enabled:checked`);
  await setMode("checkpoints");
  await gui.present(`${bypass}:disabled:not(:checked)`);
  assert.equal((await overview(fixture.created)).bypass_permission, false);
  await setMode("full");
  await gui.present(`${bypass}:enabled:not(:checked)`);
  await gui.present(`${stepRun}:enabled`, "Запустить серию");
  await gui.click(readEstimate);
  await gui.present(`${dialog} .prod-quote-total`, "Без оплаты внешнему API");
  assert.ok(await estimateIsReadOnly());
  await gui.cancel();
  report.actions.push("the header persists Auto and byPass after reload, resets byPass on leaving Auto, and offers a read-only estimate");
  await setMode("manual");
  await gui.present(`${bypass}:disabled:not(:checked)`);
  assert.equal((await overview(fixture.created)).autonomy, "manual");
  await gui.present('#prod-navigation [data-section="plan"][aria-pressed="true"]', "Монтажный стол");
  await exerciseManual(browser, gui, fixture, report, {timeline, task, viewport, fit, writeShot});
  const timelineBeforeRetention = await timeline();
  const fieldsBeforeRetention = (await savedBrief(fixture.created)).fields;
  await gui.click(gear);
  await gui.click(editBrief);
  await assertRetention(2);
  await gui.click(resetRetention);
  await assertRetention(1);
  await gui.click(`${dialog} #np-create:enabled`);
  await gui.noDialog();
  assert.deepEqual((await savedBrief(fixture.created)).fields, {...fieldsBeforeRetention, retention_mode: "natural"});
  assert.deepEqual(await timeline(), timelineBeforeRetention);
  report.actions.push("changing only retention keeps the saved timeline and its video export without an archive confirmation");
  await gui.click(`${projectHeader} #delete-project:enabled`);
  await gui.present(`${dialog} h3`, revisedBrief.name);
  await gui.fill("#dp-name", revisedBrief.name);
  await gui.click("#dp-confirm:enabled", {count: 2});
  await gui.noDialog();
  await poll("only the disposable project is removed", async () => {
    const {projects} = await fixtureRead("/api/projects");
    return [fixture.empty, fixture.filled, fixture.legacy, fixture.educational, fixture.wide_manual]
      .every(project => projects.includes(project)) && projects.length === 5;
  });
  await poll("the project card disappears", () => gui.evaluate(key => !document.querySelector(key), [createdCard]));
  assert.deepEqual((await state()).posts, ["/api/new", "/api/project-edit", ...Array(5).fill("/api/settings"), "/api/timeline",
    "/api/timeline/upload", "/api/timeline/upload", "/api/timeline", "/api/timeline", "/api/timeline", "/api/timeline",
    "/api/project-edit", "/api/delete"]);
  report.actions.push("the header trash removes only the confirmed disposable project and deduplicates a double click");

  await exerciseWidePreview(browser, gui, fixture, report, {
    timeline: () => timeline(fixture.wide_manual), task, viewport, fit, writeShot, state, noToasts,
  });

  await gui.project(fixture.filled);
  await gui.present(`${projectHeader} h1`, "Вечерний вокзал");
  await gui.present(`${episodePlan} .workflow-progress`);
  await viewport(wideFrame);
  const autoMonitor = "#prod-timeline .tl-auto .tl-monitor";
  const autoButton = `${autoMonitor} [data-tl-action="fullscreen"]`;
  const beforeAuto = (await state()).posts;
  await expectMode("checkpoints");
  await setMode("full");
  await gui.click(`#project-bypass:has(${bypass}:enabled:not(:checked)) > span`);
  await gui.present(`${bypass}:enabled:checked`);
  await step("audio", "ready");
  await openMaterials();
  assert.equal(await gui.evaluate(key => Boolean(document.querySelector(
    `${key} :is(.workflow-review, [data-prod="accept-candidate"])`)), [workflowDetail]), false);
  await gui.click(`${workflowDetail} [data-prod="history"][data-item="${fixture.review}"]`);
  await gui.present(`${dialog} .prod-compare`, "Выбранный дубль");
  assert.equal(await gui.evaluate(key => Boolean(document.querySelector(`${key} [data-prod-form="decide"]`)), [dialog]), false);
  await gui.cancel();
  await gui.present(`${stepPermissions}:enabled`, "Внешние разрешения");
  const autoRun = expectLaunch({project: fixture.filled, episodes: [fixture.episode], mode: "full",
    bypass_permission: true, grants: [], limit_usd: 0, ...await launchVersions(fixture.filled)});
  await gui.click(`${stepRun}:enabled`);
  await autoRun.received();
  await gui.noDialog();
  autoRun.activate();
  await gui.present('#prod-activity [data-tone="running"]', "В работе");
  autoRun.finish();
  await expectMode("full");
  autoRun.clear();
  report.actions.push("Auto starts directly with byPass enabled and hides manual acceptance in the workflow and take history");

  const {episodes} = await overview(fixture.filled);
  const {builds} = await fixtureRead("/api/production/builds", {project: fixture.filled, episode: fixture.episode});
  const episode = episodes.find(item => item.id === fixture.episode);
  const activeBuild = builds.find(build => build.active);
  assert.equal(activeBuild?.format, "9x16");
  await step("render");
  const automaticPlayer = `${autoMonitor} video[src*="${activeBuild.build_id}"]`;
  const automaticSource = await poll("the automatic preview decodes the recorded build", () => gui.evaluate(key => {
    const video = document.querySelector(key);
    return video?.videoWidth === 180 && video.videoHeight === 320 ? video.getAttribute("src") : null;
  }, [automaticPlayer]));
  assert.equal(new URL(automaticSource, fixture.url).searchParams.get("id"), activeBuild.build_id);
  const autoCaption = `${autoMonitor} .tl-auto-caption`;
  assert.equal(await gui.evaluate(key => document.querySelector(key).textContent.trim(), [autoCaption]),
    episode.production.render_current ? "Текущая сборка" : "Предыдущая сборка");
  await gui.present(`${autoMonitor} .tl-ratio`, "9:16");
  await gui.scrollTop();
  await pauseOnDecodedFrame(gui, `${autoMonitor} video`, 0.46);
  await portraitMedia(`${autoMonitor} video`, "automatic portrait preview", 520);
  await fit("desktop-wide-auto", true);
  await checkDock(gui, report, "desktop-wide-auto");
  await writeShot("desktop-wide-auto", wideFrame);
  await prepareFullscreen(browser, gui, report, "automaticPage");
  await gui.click(autoButton);
  await poll("the automatic monitor enters native fullscreen", () => gui.evaluate(key =>
    document.fullscreenElement?.matches(key), [autoMonitor]));
  await writeShot("desktop-wide-auto-fullscreen");
  await gui.click(autoButton);
  await poll("the automatic monitor exits fullscreen", () => gui.evaluate(key =>
    !document.fullscreenElement && document.querySelector(`${key} video`)?.getAttribute("src"), [autoMonitor]));
  assert.equal(await gui.evaluate(key => document.querySelector(`${key} video`).getAttribute("src"), [autoMonitor]), automaticSource);
  await setMode("checkpoints");
  await step("render");
  await gui.present(`${autoButton}:enabled`, "На весь экран");
  await gui.scrollTop();
  await pauseOnDecodedFrame(gui, `${autoMonitor} video`, 0.46);
  await fit("desktop-wide-checkpoints", true);
  await checkDock(gui, report, "desktop-wide-checkpoints");
  await writeShot("desktop-wide-checkpoints", wideFrame);
  assert.deepEqual((await state()).posts, [...beforeAuto, "/api/settings", "/api/settings", "/api/settings"]);
  report.actions.push("the automatic build opens in native fullscreen and remains accessible under checkpoints with its portrait aspect ratio");

  const projectPosts = (await state()).posts;
  await viewport(frames[0]);
  await step("storyboard_generate", "done");
  const planThumbs = `${workflowDetail} .prod-plan-unit .prod-thumb[data-portrait]:has(img)`;
  await poll("production plan loads selected frame thumbnails", () => gui.evaluate(key => !!document.querySelector(key), [planThumbs]));
  await openMaterials();
  await portraitMedia(planThumbs, "portrait plan thumbs", 72);
  await gui.present(`${workflowDetail} .workflow-materials[open]`, "Пустая вечерняя платформа");
  await noToasts();
  await gui.scrollTop();
  await fit("desktop-plan");
  await writeShot("desktop-plan", frames[0]);
  showModelProfiles(true);
  await gui.tab("models");
  await gui.present("#tab-models", "Исполнители и модели");
  const form = 'form[data-model-role="image"]';
  const provider = `${form} select[name="provider"]`;
  const model = `${form} select[name="model"]`;
  assert.equal(await gui.value(provider), "wangp");
  assert.equal(await gui.value(model), fixture.model.model);
  const profileCard = '[data-model-card="image"] .prod-model-profile';
  const catalog = 'details[data-model-catalog="image"]';
  const search = `${catalog} [data-model-filter="query"]`;
  const fitFilter = `${catalog} [data-model-filter="fit"]`;
  const gradeFilter = `${catalog} [data-model-filter="grade"]`;
  const modelCount = `${catalog} [data-model-count]`;
  const longRow = `${catalog} [data-model-id="fixture-z-image-extended-research-controlnet-q4-k-m"]`;
  await gui.present(".prod-model-hardware", "NVIDIA GeForce RTX 2060");
  await gui.present(".prod-model-guide:not([open]) > summary", "Как читать названия версий");
  await gui.click(".prod-model-guide > summary");
  await gui.present(".prod-model-guide[open] > dl", "Ref2VA и MSR");
  await gui.click(".prod-model-guide > summary");
  await gui.present(profileCard, "3 · Хорошая");
  await gui.present(profileCard, "Мало памяти");
  await gui.present(`${form} button[type="submit"]:enabled`);
  await gui.change(model, "fixture-speed");
  await gui.present(`${profileCard} [data-fit="fits"]`, "Хватит памяти");
  await gui.present(profileCard, "Сохранённая модель WanGP");
  await gui.change(model, fixture.model.model);

  await gui.present(`${catalog} > summary`, "114 · готово 2 · не установлено 112");
  await gui.click(`${catalog} > summary`);
  await gui.present(modelCount, "Показано 114 из 114");
  await gui.fill(search, "ControlNet Q4");
  await gui.press("Enter", 13);
  await gui.present(modelCount, "Показано 1 из 114");
  assert.deepEqual((await state()).posts, projectPosts, "Pressing Enter in the read-only catalog cannot save a pair");
  await gui.change(fitFilter, "fits");
  await gui.present(`${catalog} [data-model-empty]:not([hidden])`, "По этим фильтрам модели не найдены");
  await gui.change(fitFilter, "trial");
  await gui.change(gradeFilter, "special");
  await gui.present(modelCount, "Показано 1 из 114");
  await gui.present(longRow, "Не установлены");
  await gui.present(longRow, "На пределе");
  await gui.click(`${longRow} [data-version-details] > summary`);
  await gui.present(`${longRow} [data-version-details][open]`, "сжатые веса снижают требования к памяти");
  assert.equal(await gui.value(model), fixture.model.model, "Inspecting an unavailable version cannot change the model");
  await gui.evaluate(key => { globalThis.smokeModelSearch = document.querySelector(key); }, [search]);
  await gui.click('#prod-worker [data-prod="refresh-models"]');
  await poll("catalog refresh preserves its controls", () => gui.evaluate(key => {
    const current = document.querySelector(key);
    return current && current !== globalThis.smokeModelSearch && current.value === "ControlNet Q4";
  }, [search]));
  assert.equal(await gui.value(fitFilter), "trial");
  assert.equal(await gui.value(gradeFilter), "special");
  await gui.present(`${longRow} [data-version-details][open]`, "сжатые веса");

  for (const [size, label] of [[frames[0], "desktop-model-classification"], [compactFrames[1], "mobile-model-classification"]]) {
    await viewport(size);
    await gui.evaluate(key => document.querySelector(key).scrollIntoView({block: "center"}), [longRow]);
    await fit(label);
    assert.ok(await gui.evaluate(key => {
      const row = document.querySelector(key);
      const list = row.closest(".prod-model-catalog-list");
      return row.scrollWidth <= row.clientWidth + 1 && list.scrollWidth <= list.clientWidth + 1;
    }, [longRow]), `Long model names fit in ${label}`);
    await writeShot(label, size);
  }
  await viewport(frames[0]);
  await gui.click(`${catalog} > summary`);
  report.actions.push("WanGP profiles separate PC compatibility from installation, search 114 versions without saving on Enter, keep filters and expanded help after refresh, and fit at 360px");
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
  assert.deepEqual((await state()).posts, projectPosts);
  report.actions.push("same ID appears for two providers, switching clears the choice, cancellation preserves the pair");
  report.actions.push("theme changes preserve unsaved model settings and send no POST requests");
  showModelProfiles(false);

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
  await gui.present('#prod-navigation [data-section="plan"]');
  await gui.section("cast");
  await gui.present(episodePlan, "Проводник");
  await gui.section("builds");
  await gui.present(".prod-build", "Текущая");
  await gui.scrollTop();
  await writeShot("desktop-builds", frames[0]);
  await gui.section("plan");
  await gui.click(`${projectHeader} [data-prod="production-settings"]`);
  const settings = `${dialog} form[data-prod-form="settings"]`;
  await gui.present(settings, "Размер");
  const resolution = `${settings} input[name="resolution"]`;
  assert.equal(await gui.value(resolution), "180x320");
  assert.deepEqual(await gui.evaluate(key => Array.from(document.querySelector(key).list.options, option => option.value),
    [resolution]), ["480p", "720p", "1080p"]);
  assert.equal(await gui.evaluate(key => document.querySelector(key).checkValidity(), [resolution]), true);
  assert.equal(await gui.evaluate(key => document.querySelector(key).querySelector('[name="autonomy"], [name="bypass_permission"]') !== null, [settings]), false);
  const otherSettings = await gui.evaluate(key => Object.fromEntries(
    ["fps", "num_frames", "segment_seconds", "budget_usd"].map(name => {
      const value = document.querySelector(key).elements.namedItem(name).value;
      return [name, value === "" ? null : Number(value)];
    })), [settings]);
  const save480p = expectTextPost("/api/settings", {project: fixture.filled, resolution: "480p", ...otherSettings});
  await gui.fill(resolution, "480p");
  await gui.click(`${settings} [type="submit"]`);
  await save480p();
  await gui.noDialog();
  report.actions.push("production settings offer 480p, 720p and 1080p, allow dimensions, and submit 480p with the existing settings");

  await gui.click(readEstimate);
  await gui.present(`${dialog} h3`, "Смета · По шагам");
  await gui.present(`${dialog} .prod-quote-total`, "0.24");
  await gui.present(`${dialog} .prod-quote-total`, "Без оплаты внешнему API");
  assert.ok(await estimateIsReadOnly());
  await fit("desktop-estimate");
  await gui.cancel();

  await step("audio", "review");
  await gui.present(`${workflowDetail} .workflow-review`, "Дубль к приёмке");
  await gui.present(`${workflowDetail} .workflow-review [data-prod="accept-candidate"]:enabled`, "Принять дубль");
  await gui.scrollTop();
  await writeShot("desktop-workflow-review", frames[0]);
  assert.equal(await gui.evaluate(() => document.querySelectorAll('button[data-prod="estimate"]').length), 1);
  const audioRun = `${stepRun}[data-stage-id="audio"]`;
  const audioPermissions = `${stepPermissions}[data-stage-id="audio"]`;
  await gui.click(`${audioPermissions}:enabled`);
  await gui.present(`${dialog} h3`, "Внешние разрешения · Звук");
  const limitInput = `${permissionsForm} input[name="limit_usd"]`;
  const submitPermissions = `${permissionsForm} [type="submit"]`;
  const permissionMessage = `${dialog} [data-prod-message]:not([hidden])`;
  await gui.present(limitInput);
  assert.ok(await noPermission(), "Permissions and limit are empty before author selection");
  await fit("desktop-permissions");
  await gui.click(`${submitPermissions}:enabled`);
  await gui.present(permissionMessage, "Выберите внешние операции и входы");
  await gui.click(`${permissionsForm} label:has(input[data-grant])`);
  await gui.click(`${submitPermissions}:enabled`);
  await gui.present(permissionMessage, "Выберите разрешённые входы внешней операции");
  await gui.click(`${permissionsForm} label:has(input[name$="-text"])`);
  await gui.click(`${submitPermissions}:enabled`);
  await gui.present(permissionMessage, "Укажите лимит внешних работ в USD");
  assert.deepEqual((await state()).posts, projectPosts);

  const audioScope = {project: fixture.filled, episodes: [fixture.episode], stage: "audio",
    mode: "checkpoints", bypass_permission: false, ...await launchVersions(fixture.filled)};
  await gui.fill(limitInput, "0.5");
  const permittedRun = expectLaunch({...audioScope, limit_usd: 0.5, grants: [{provider: "wavespeed", model: "sonilo_music",
    roles: ["music"], episodes: [fixture.episode], item_ids: [fixture.music], inputs: ["text"]}],
  });
  await gui.click(`${submitPermissions}:enabled`);
  await permittedRun.received();
  await gui.present(`${submitPermissions}:disabled`);
  permittedRun.activate();
  await gui.noDialog();
  await gui.present('#prod-activity [data-tone="running"]', "В работе");
  permittedRun.finish();
  await expectMode("checkpoints");
  permittedRun.clear();
  await step("audio", "review");
  report.actions.push("external permissions require an operation, selected inputs and a spending limit before the synthetic launch");

  const activeAt = Date.now();
  const fakeRun = expectLaunch({...audioScope, grants: [], limit_usd: 0}, {
    run_id: "eta-smoke", status: "active", mode: "checkpoints", stage: "audio", current_stage: "audio",
    current_episode: fixture.episode, episodes: [fixture.episode], started_at: new Date(activeAt).toISOString(), reservations: [],
  });
  await gui.click(`${audioRun}:enabled`, {count: 2});
  await fakeRun.received();
  await gui.noDialog();
  await gui.present('#prod-activity [data-tone="running"]', "Запускаем");
  assert.equal(await gui.evaluate(key => Boolean(document.querySelector(key)), [`${audioRun}:enabled`]), false);
  fakeRun.activate();
  await gui.noDialog();
  await gui.present('#prod-activity [data-tone="running"]', "В работе");
  const etaItem = '#prod-activity [data-eta="item"]';
  const etaStage = '#prod-activity [data-eta="stage"]';
  await gui.present('#prod-activity [data-eta="pending"]', "Оцениваем время…");
  fakeRun.setReservations([{attempt_id: "eta-attempt", item_id: fixture.music, episode: fixture.episode, stage: "audio",
    provider: "wavespeed", model: "sonilo_music", status: "running", phase: "inference", progress: 25,
    started_at: new Date(activeAt - 90_000).toISOString(), updated_at: new Date().toISOString()}]);
  await gui.present(etaItem, "До конца музыкальной дорожки ≈");
  assert.equal(await gui.evaluate(key => document.querySelector(key).textContent, [etaStage]), "",
    "A single remaining item should have one countdown");
  const etaBefore = await gui.evaluate(key => {
    globalThis.smokeEtaLabel = document.querySelector(key);
    return globalThis.smokeEtaLabel.textContent;
  }, [etaItem]);
  await poll("countdown ticks without replacing its element", () => gui.evaluate((key, previous) => {
    const label = document.querySelector(key);
    return label === globalThis.smokeEtaLabel && label.textContent !== previous;
  }, [etaItem, etaBefore]));
  await gui.tab("mixer");
  await gui.present('#prod-background-activity:not([hidden]) [data-eta="item"]', "До конца музыкальной дорожки ≈");
  await gui.tab("pipe");
  await viewport(compactFrames[1]);
  await fit("mobile-workflow-eta");
  assert.equal(await gui.evaluate(() => {
    const eta = document.querySelector("#prod-activity .workflow-eta");
    return eta.scrollWidth <= eta.clientWidth + 1;
  }), true);
  await viewport(frames[0]);
  await gui.present(`${stepButton("audio")}[data-step-state="running"]`);
  await gui.present(`#project-mode label:has(${modeRadio("checkpoints")}:disabled)`);
  await gui.present(`${projectHeader} #delete-project:enabled`);
  await gui.present(`${workflowDetail} [data-prod="accept-candidate"]:disabled`);
  await gui.scrollTop();
  await fit("desktop-workflow-active");
  await writeShot("desktop-workflow-active", frames[0]);
  await openMaterials();
  await gui.present(`${stepRun}[data-item="${fixture.music}"]:disabled`);
  await gui.click('#prod-activity button[data-prod="show-run"]');
  await gui.present(`${dialog} .workflow-log`, "Контрольный локальный прогон");
  await gui.escape();
  await gui.noDialog();
  await gui.click(readEstimate);
  await gui.present(`${dialog} .prod-quote-total`, "Без оплаты внешнему API");
  await gui.cancel();
  await gui.click(`${workflowDetail} [data-prod="history"][data-item="${fixture.review}"]`);
  const acceptTake = `${dialog} [data-take="${fixture.candidate}"] button[value="accept"]`;
  await gui.present(`${acceptTake}:disabled`);
  assert.equal((await state()).units[fixture.review].take_id, fixture.old_voice);
  fakeRun.finish();
  await gui.present(`${acceptTake}:enabled`);
  assert.equal(await gui.evaluate(() => document.querySelector("#prod-activity .workflow-eta")), null);
  fakeRun.clear();
  await gui.cancel();
  assert.deepEqual((await state()).posts, projectPosts);
  report.actions.push("a double click starts the stage directly with one synthetic request and locks work, acceptance and mode changes during the run");
  report.actions.push("the countdown updates in place, appears in the background status, fits at 360px and disappears when the run finishes");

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
  assert.deepEqual((await state()).posts, projectPosts);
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
  assert.deepEqual(accepted.posts, [...projectPosts, "/api/production/edit", "/api/production/decide"]);
  if (await gui.evaluate(() => !document.getElementById("veil").hidden)) {
    await gui.escape();
    await gui.noDialog();
  }
  await gui.section("scenes");
  await gui.present(autoCaption, "Предыдущая сборка");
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
  await gui.present(`${projectHeader} h1`, "Вечерний вокзал");
  await gui.section("plan");
  await step("audio", "ready");
  await gui.present(`${workflowDetail} .workflow-materials`);
  await noToasts();
  await gui.scrollTop();
  await fit("mobile-plan");
  await writeShot("mobile-plan", frames[1]);
  await gui.click(readEstimate);
  await gui.present(`${dialog} .prod-quote-total`, "0.24");
  assert.ok(await estimateIsReadOnly());
  await fit("mobile-estimate");
  await writeShot("mobile-estimate", frames[1]);
  report.mobile = await gui.evaluate(() => ({width: innerWidth, height: innerHeight,
    documentWidth: document.documentElement.scrollWidth, dialogWidth: document.querySelector("#veil-body").getBoundingClientRect().width}));
  assert.equal(report.mobile.width, width);
  assert.ok(report.mobile.documentWidth <= width + 2, `Mobile document overflows: ${JSON.stringify(report.mobile)}`);
  await gui.cancel();
  await gui.click(`${audioPermissions}:enabled`);
  await gui.present(limitInput);
  assert.ok(await noPermission());
  await fit("mobile-permissions");
  await gui.cancel();
  await gui.section("scenes");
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
  await gui.section("plan");
  await step("audio", "ready");
  for (const size of compactFrames) {
    await viewport(size);
    await gui.scrollTop();
    await fit(`plan-${size[0]}`);
    await gui.click(readEstimate);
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
  await composer();
  await gui.present(selectedProvider("claude-code"));
  assert.deepEqual(await gui.evaluate(key => Array.from(document.querySelector(key).options, option => option.value),
    [composerProvider]), engineNames);
  await gui.present("#text-claude-model:enabled");
  await checkDock(gui, report, "mobile-claude-composer", "#text-claude-model");
  const prompt = "Уточните сценарий перед отправлением поезда.";
  await gui.fill("#prompt:enabled", prompt);
  await gui.change(composerProvider, "openrouter");
  await gui.present(selectedProvider("openrouter"));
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
  assert.ok(mobile.workspaceHeight >= mobile.viewportHeight * 0.4, `The composer crowds the workspace: ${JSON.stringify(mobile)}`);
  await checkDock(gui, report, "mobile-dark-composer", "#text-model");
  await writeShot("mobile-dark-composer", frames[1]);
  await viewport(frames[0]);
  await gui.scrollTop();
  await gui.present("#prompt:enabled");
  await fit("desktop-dark-composer", true);
  await checkDock(gui, report, "desktop-dark-composer", "#text-model");
  await writeShot("desktop-dark-composer", frames[0]);
  assert.deepEqual((await state()).posts, accepted.posts);
  report.actions.push("the text composer fits at 390, switching engines and theme preserves the draft");

  await gui.change(composerProvider, "codex");
  await gui.present(selectedProvider("codex"));
  await gui.click("#prompt-help:not([open]) > summary");
  await gui.present("#prompt-help[open] #composer-rate", "лимиты подписки ChatGPT");
  await gui.present("#prompt-help[open] #composer-scope", "ручных запросов");
  await gui.click("#prompt-help[open] > summary");
  assert.equal(await gui.evaluate(() => Boolean(document.querySelector("#text-model"))), false);
  await gui.change("#text-codex-model", codexVision.id);
  await gui.change("#text-codex-effort", "xhigh");
  await gui.present('#text-codex-effort[title*="Очень высокое (xhigh)"]', "xhigh");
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
  await gui.present(selectedProvider("codex"));
  report.actions.push("manual Codex selection sends the exact intercepted request and stays active");

  const unsent = "Следующий черновик сценария.";
  await gui.fill("#prompt", unsent);
  await gui.project(fixture.legacy);
  await gui.present("#tab-pipe", "Архив старого проекта");
  assert.equal(await gui.value("#prompt"), "");
  await gui.project(fixture.filled);
  await gui.present(selectedProvider("claude-code"));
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
  await gui.present(selectedProvider("codex"));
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
  const beforeReferences = await task();
  const uploaded = expectReferencePosts(expectUpload(fixture.filled, path.basename(fixture.ref_photo)),
    expectUpload(fixture.filled, path.basename(fixture.ref_video), true));
  await gui.click("#references-open");
  await gui.present("#references-add:enabled");
  await gui.upload("#references-files", [fixture.ref_photo, fixture.ref_video]);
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
  assert.deepEqual(await task(), beforeReferences, "Uploading media must never start a model task");
  await fit("desktop-reference-media");
  await writeShot("desktop-reference-media", frames[0]);
  await gui.click('[data-ref-action="engine"]');
  await gui.noDialog();
  await gui.present("#text-codex-model:focus");
  await gui.change("#text-codex-model", codexText.id);
  await gui.click("#references-open");
  await gui.present("#references-problem", "модель с поддержкой изображений");
  await gui.present("#references-analyze:disabled");
  await gui.click('[data-ref-action="engine"]');
  await gui.noDialog();
  await gui.present("#text-codex-model:focus");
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
  await gui.present('#prod-activity [data-tone="running"]', "Разбор референсов");
  await gui.click("#references-open");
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

  await composer();
  await gui.fill("#prompt", unsent);

  setCodex(false);
  await gui.click("#reload");
  await gui.present(`${selectedProvider("codex", false)}:enabled:has(option[value="openrouter"]:enabled:not(:checked))`);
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
  await gui.present(selectedProvider("codex", false));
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
  await gui.present(selectedProvider("codex"));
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
  await gui.present(`${projectHeader} h1`, fixture.educational);
  await composer();
  await gui.present(selectedProvider("openrouter", false));
  await step("factcheck");
  await gui.present(workflowDetail, "Codex + Jev");
  const factAction = `${workflowDetail} [data-prod="next-text"][data-step-id="factcheck"]`;
  const engineIssues = `${workflowDetail} .workflow-engine .engine-issues`;
  await gui.click(`${engineIssues} > summary`);
  await gui.present(`${engineIssues}[open] p`, "TYPESAFE_API_KEY");
  assert.equal(await gui.evaluate(key => !!document.querySelector(`${key}:enabled`), [stepRun]), false);
  await gui.click(readEstimate);
  await gui.present(`${dialog} .prod-quote-total`, "Без оплаты внешнему API");
  assert.ok(await estimateIsReadOnly());
  await gui.cancel();
  await setMode("checkpoints");
  await step("factcheck");
  assert.equal(await gui.evaluate(key => !!document.querySelector(`${key}:enabled`), [factAction]), false);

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
  await gui.present(`${factAction}:enabled`);
  await gui.present("#send:enabled", "Проверить факты");
  await gui.present("#composer-factcheck", "расходует лимиты");
  const factPayload = {project: fixture.educational, episode: fixture.episode, stage: "factcheck", engine: "codex"};
  const fromPrompt = expectTextPost("/api/text", {...factPayload, request: factPrompt});
  await gui.click("#send");
  await fromPrompt();
  await poll("fact-check draft clears on submission", async () => await gui.value("#prompt") === "");
  const fromCard = expectTextPost("/api/text", {...factPayload, request: ""});
  await gui.click(`${factAction}:enabled`);
  await fromCard();
  await gui.present(selectedProvider("openrouter", false));
  setCodex(false);
  await gui.click("#reload");
  await gui.click(`${engineIssues} > summary`);
  await gui.present(`${engineIssues}[open] p`, "codex login");
  assert.equal(await gui.evaluate(key => !!document.querySelector(`${key}:enabled`), [factAction]), false);
  await step("script");
  await gui.present(`${workflowDetail} .workflow-reason`, "Сначала пройдите проверку фактов");
  await gui.present(`${workflowDetail} [data-prod="step"][data-step-id="factcheck"]`, "К проверке фактов");
  assert.equal(await gui.evaluate(key => !!document.querySelector(`${key} [data-approve]`), [workflowDetail]), false);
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
    cancelledReads: [], fullscreen: {messages: []}};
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
  let createdEngine = false;
  let textFixtureEnabled = false;
  let codexAvailable = false;
  let jevKeySet = false;
  let modelProfiles = false;
  let expectedTextPost;
  let expectedReferences;
  let productionLaunch;
  let launchCount = 0;
  const savedText = new Map();
  let creation;
  function expectCreation(fields) {
    assert.equal(creation, undefined, "Only one disposable project may be created");
    creation = {fields};
    return () => poll("the intercepted POST /api/new", () => {
      if (creation.error) throw creation.error;
      return creation.received;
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
  function expectLaunch(body, run = null) {
    assert.equal(productionLaunch, undefined, "Finish checking the current synthetic production launch");
    // Keep the first response pending through the second click, then let the panel poll a deterministic task.
    const response = Promise.withResolvers();
    const flight = productionLaunch = {body, response, run};
    return {
      received: () => poll("one intercepted production launch", () => {
        if (flight.error) throw flight.error;
        return !!flight.task;
      }),
      activate: () => { flight.active = true; response.resolve(); },
      setReservations: reservations => { flight.run = {...flight.run, reservations}; },
      finish: () => {
        flight.task = {...flight.task, status: "done", finished_at: Date.now() / 1000};
        if (flight.run) flight.run = {...flight.run, status: "finished", finished_at: new Date().toISOString()};
      },
      clear: () => { productionLaunch = undefined; },
    };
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
    browser.on("Log.entryAdded", ({entry}) => {
      if (/fullscreen/i.test(entry.text)) report.fullscreen.messages.push({level: entry.level, text: entry.text});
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
        if (requestPath === "/api/production/run") {
          const launch = productionLaunch;
          if (!launch || launch.task || launch.error) {
            report.errors.push("Unexpected or duplicate production launch");
            return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
          }
          try {
            assert.deepEqual(JSON.parse(request.postData), launch.body, "Unexpected fields in the synthetic launch");
          } catch (error) {
            launch.error = error;
            return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
          }
          launch.task = {id: `local-browser-run-${++launchCount}`, kind: "production", project: launch.body.project,
            episode: launch.body.episodes[0], stage: launch.body.stage || "audio", status: "running",
            lines: ["Контрольный локальный прогон"]};
          if (launch.run) launch.task.run_id = launch.run.run_id;
          await launch.response.promise;
          return fulfill({task: launch.task, run: launch.run});
        }
        if (["/api/run", "/api/autopilot", "/api/voices"].includes(requestPath)) {
          report.errors.push(`Unexpected launch: ${requestPath}`);
          return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
        }
        if (emptyProjects && creation && !creation.error && requestPath === "/api/new") {
          try {
            const body = JSON.parse(request.postData);
            const fields = Object.fromEntries(Object.keys(creation.fields).map(key => [key, body[key]]));
            assert.deepEqual(fields, creation.fields, "Unexpected fields in POST /api/new");
          } catch (error) {
            creation.error = error;
            return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
          }
          emptyProjects = false;
          creation.received = true;
          return respond("Fetch.continueRequest");
        }
        if ((textFixtureEnabled || requestPath === "/api/settings") &&
            expectedTextPost?.pathname === requestPath && !expectedTextPost.error) {
          let body;
          try {
            body = JSON.parse(request.postData);
            assert.deepEqual(body, expectedTextPost.body, `Unexpected fields in POST ${requestPath}`);
          } catch (error) {
            expectedTextPost.error = error;
            return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
          }
          expectedTextPost = undefined;
          if (requestPath === "/api/settings") return fulfill({warnings: []});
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
        if (textFixtureEnabled && requestPath === "/api/settings" && request.postData === JSON.stringify({
          project: fixture.educational, autonomy: "checkpoints", bypass_permission: false,
        })) return respond("Fetch.continueRequest");
        if (emptyProjects || textFixtureEnabled || ["/api/new", "/api/references/upload", "/api/references", "/api/cancel"].includes(requestPath)) {
          report.errors.push(`Unexpected POST: ${requestPath}`);
          return respond("Fetch.failRequest", {errorReason: "BlockedByClient"});
        }
      }
      if (emptyProjects && request.method === "GET" && request.url === `${fixture.url}/api/projects`) {
        return fulfill({projects: []});
      }
      if (local && request.method === "GET" && requestPath === "/api/task" && productionLaunch?.active) {
        return fulfill({task: productionLaunch.task});
      }
      if (local && request.method === "GET" && requestPath === "/api/production/run" && productionLaunch?.active &&
          productionLaunch.run && new URL(request.url).searchParams.get("project") === productionLaunch.body.project) {
        return fulfill({run: productionLaunch.run});
      }
      if (local && modelProfiles && request.method === "GET" && requestPath === "/api/production/catalog" &&
          new URL(request.url).searchParams.get("project") === fixture.filled) {
        const response = await fetch(request.url);
        return fulfill(modelProfilesFixture(await response.json(), fixture.model.model));
      }
      if (local && createdEngine && request.method === "GET" && requestPath === "/api/text" &&
          new URL(request.url).searchParams.get("project") === fixture.created) {
        return fulfill({...textFixture, engines: textFixture.engines.filter(option => option.name === "claude-code")});
      }
      if (local && request.method === "GET" && requestPath === "/api/text" &&
          new URL(request.url).searchParams.get("project") === fixture.wide_manual) return fulfill(textFixture);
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
    await Promise.all(["Runtime.enable", "Page.enable", "Network.enable", "Fetch.enable", "Log.enable"].map(method => browser.call(method)));
    await exercise(browser, fixture, artifacts, report, {
      expectCreation, expectTextPost, expectReferencePosts, expectLaunch,
      enableCreatedEngine: () => { createdEngine = true; },
      showModelProfiles: value => { modelProfiles = value; },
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
    productionLaunch?.response.resolve();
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
