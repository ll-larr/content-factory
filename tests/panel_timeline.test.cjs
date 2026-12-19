/* Проверки редактора без запущенной панели и без локальных провайдеров. */
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../web/timeline.js"), "utf8");
const mountOptions = {project: "pilot", episode: "ep02", overview: {aspect: "9:16"}, manual: true};
const data = (options = {}) => ({revision: 0, clips: [], ready_count: 0, duration_sec: 0,
  format: {aspect: "9:16", width: 180, height: 320}, project_model: {provider: "wangp", model: null}, ...options});
const still = {id: "frame-a", kind: "prompt", label: 'Дождь <окно>', prompt: "Дождь <окно>", duration_sec: 2, image_id: null};
const afterRender = () => new Promise(resolve => setImmediate(resolve));

function fixture(initial = data()) {
  const nodes = new Map(), events = new Map(), documentEvents = new Map(), windowEvents = new Map();
  const requests = [], tasks = [];
  let state = initial;
  let body = () => state;
  const listen = handlers => (type, cb, {signal} = {}) => {
    handlers.set(type, cb);
    signal?.addEventListener("abort", () => {
      if (handlers.get(type) === cb) handlers.delete(type);
    }, {once: true});
  };
  const node = selector => {
    if (!nodes.has(selector)) nodes.set(selector, {dataset: {}, writes: 0,
      set innerHTML(markup) { this.html = markup; this.writes++; },
      get innerHTML() { return this.html ?? ""; },
      click() { this.clicked = true; }, focus() { document.activeElement = this; },
      scrollIntoView() { this.scrolledIntoView = true; },
      pause() { this.paused = true; }, contains() { return false; }, querySelector: node,
      querySelectorAll() { return []; }, setAttribute(name, value) { this[name] = value; },
      removeAttribute(name) { delete this[name]; },
      replaceChildren() { this.innerHTML = ""; },
    });
    return nodes.get(selector);
  };
  const root = Object.assign(node("root"), {isConnected: true, addEventListener: listen(events)});
  const monitor = node('[data-tl-slot="monitor"]');
  const tools = node("tools"), rail = node("rail"), workspace = node("workspace");
  const document = {activeElement: null, fullscreenElement: null, addEventListener: listen(documentEvents), body: node("body")};
  for (const [parent, ...children] of [[document.body, rail, workspace], [workspace, root], [root, monitor, tools]]) {
    parent.children = children;
    for (const child of children) child.parentElement = parent;
  }
  rail.inert = true;
  root.closest = selector => selector === ".workspace" ? workspace : null;
  const window = {addEventListener: listen(windowEvents)};
  const global = {document, AbortController, URLSearchParams, window,
    beginProjectAction: () => () => {}, trackTask: task => tasks.push(task),
    async fetch(url, options) {
      requests.push([url, options]);
      const answer = url.startsWith("/api/timeline/models") ? {models: [], message: "Нет весов"} : body(url, options);
      return {ok: true, json: async () => answer};
    },
  };
  vm.runInNewContext(source, global);
  const api = window.FactoryTimeline;
  return {api, root, requests, tasks, document, monitor, tools, rail, workspace, video: node("video"),
    slot: name => node(`[data-tl-slot="${name}"]`),
    selector: name => node(`[data-tl-action="${name}"]`),
    click(name) { const target = Object.assign(node(`[data-tl-action="${name}"]`), {dataset: {tlAction: name}, closest: () => target});
      events.get("click")({target}); },
    nativeFullscreen(onRequest = () => {}) {
      monitor.requestFullscreen = async () => {
        await onRequest();
        document.fullscreenElement = monitor;
        documentEvents.get("fullscreenchange")?.();
      };
      document.exitFullscreen = async () => {
        document.fullscreenElement = null;
        documentEvents.get("fullscreenchange")?.();
      };
    },
    escape() {
      documentEvents.get("keydown")?.({key: "Escape", preventDefault() {}, stopPropagation() {}});
    },
    pagehide() { windowEvents.get("pagehide")?.(); },
    change(target) { events.get("change")({target}); },
    setState(next) { state = next; }, setResponse(fn) { body = fn; },
    mount(options = {}) { api.mount({...mountOptions, ...options, root}); },
  };
}

test("готовность растёт до свежей сборки, после изменений предыдущий ролик подписан", async () => {
  const next = data({revision: 3, clips: [{...still, image_id: "image-a"}], ready_count: 1, duration_sec: 2,
    build: {id: "saved", fresh: true, format: {aspect: "9:16"}}});
  const app = fixture(next);
  app.mount();
  await afterRender();
  assert.match(app.slot("track").innerHTML, /Дождь &lt;окно&gt;/);
  assert.match(app.slot("screen").innerHTML, /<video controls playsinline/);
  assert.match(app.slot("counter").innerHTML, /max="2"\s+value="2"/);
  assert.match(app.slot("counter").innerHTML, /Видео готово/);
  assert.equal(app.selector("build").hidden, true);
  assert.equal(app.selector("build").disabled, true);
  assert.match(app.slot("download").innerHTML, /class="btn sm primary"[\s\S]*download="[\s\S]*Скачать MP4/);
  assert.match(app.slot("monitor-controls").innerHTML, /data-tl-action="playback"/);
  assert.equal(app.slot("track-count").textContent, "1");
  app.click("track-jump");
  assert.equal(app.document.activeElement, app.slot("track"));
  assert.equal(app.slot("track").scrolledIntoView, true);

  const inspector = app.slot("inspector");
  const count = inspector.writes;
  app.api.setBusy(app.root, false);
  assert.equal(inspector.writes, count);
  app.click("frame-view");
  assert.match(app.slot("screen").innerHTML, /<img .*kind=frame/);
  app.api.unmount(app.root);

  app.setState({...next, revision: 4, build: {...next.build, fresh: false}});
  app.mount();
  await afterRender();
  assert.match(app.slot("monitor-controls").innerHTML, /Предыдущая сборка/);
  assert.match(app.slot("counter").innerHTML, /max="2"\s+value="1"/);
  assert.match(app.slot("counter").innerHTML, /Кадры 1\/1 · Осталась сборка/);
  assert.equal(app.selector("build").hidden, false);
  assert.equal(app.selector("build").disabled, false);
  assert.match(app.slot("download").innerHTML, /Предыдущий MP4/);

  app.api.forgetProject("pilot");
  app.setState(data());
  app.mount();
  await afterRender();
  assert.match(app.slot("counter").innerHTML, /max="1"\s+value="0"/);
  assert.equal(app.selector("build").disabled, true);
});

test("импорт из инспектора заполняет выбранную карточку без модели", async () => {
  const app = fixture(data({revision: 1, clips: [still], duration_sec: 2}));
  app.mount();
  await afterRender();
  app.click("replace");
  const input = app.slot("file");
  assert.equal(input.clicked, true);
  assert.equal(input.multiple, false);
  app.setResponse(() => data({revision: 2, clips: [{...still, image_id: "provided"}], ready_count: 1, duration_sec: 2}));
  input.files = [{name: "Готовый.png", size: 1024}];
  app.change(input);
  await afterRender();
  const [upload, options] = app.requests.at(-1);
  const query = new URL(upload, "http://localhost").searchParams;
  assert.equal(query.get("clip_id"), still.id);
  assert.equal(query.get("revision"), "1");
  assert.equal(query.get("episode"), "ep02");
  assert.equal(options.headers["Content-Type"], "application/octet-stream");
  assert.match(app.slot("screen").innerHTML, /kind=frame&amp;id=provided/);
  assert.match(app.slot("model").innerHTML, /Нет весов/);
  assert.match(app.slot("model").innerHTML, /data-go-tab="models">Открыть модели/);
  assert.doesNotMatch(app.slot("model").innerHTML, /<select|data-tl-action="generate"/);
});

test("пошаговый режим показывает плеер с текущей сборкой и пустой экран без видео", () => {
  const app = fixture();
  app.mount({manual: false});
  assert.match(app.slot("screen").innerHTML, /Появится после сборки/);
  assert.equal(app.slot("screen").dataset.aspect, "9:16");
  const id = "a".repeat(32);
  app.mount({manual: false, builds: [{build_id: id, file: "episodes/ep02/render.mp4", format: "9x16", active: true}]});
  assert.match(app.slot("screen").innerHTML, /<video .*kind=automatic/);
  assert.match(app.slot("screen").innerHTML, new RegExp(id));
  assert.match(app.slot("monitor-controls").innerHTML, /Текущая сборка/);
  assert.deepEqual(app.requests, []);
});

test("полный экран оставляет тот же плеер и сохраняет позицию после выхода", async () => {
  const app = fixture();
  const builds = [{build_id: "a".repeat(32), file: "episodes/ep02/render.mp4", format: "9x16", active: true}];
  app.mount({manual: false, builds});
  app.nativeFullscreen();
  const screen = app.slot("screen");
  const renders = screen.writes;
  Object.assign(app.video, {paused: false, currentTime: 3.5});
  app.click("fullscreen");
  await afterRender();
  assert.equal(app.document.fullscreenElement, app.monitor);
  assert.equal(app.monitor.dataset.fullscreen, "native");
  assert.equal(app.selector("fullscreen")["aria-label"], "Выйти из полноэкранного режима");
  assert.equal(app.tools.inert, true);

  const overview = {aspect: "9:16", episodes: [{id: "ep02", production: {render_current: false}}]};
  app.mount({manual: false, builds, overview});
  assert.equal(app.document.fullscreenElement, app.monitor);
  assert.match(app.slot("monitor-controls").innerHTML, /Предыдущая сборка/);
  assert.equal(app.video["aria-label"], "Предыдущая сборка");
  app.escape();
  await afterRender();
  assert.equal(app.document.fullscreenElement, null);
  assert.equal(app.monitor.dataset.fullscreen, undefined);
  assert.equal(app.selector("fullscreen")["aria-label"], "На весь экран");
  assert.equal(app.document.activeElement, app.selector("fullscreen"));
  assert.equal(app.tools.inert, false);
  assert.equal(screen.writes, renders);
  assert.equal(app.video.currentTime, 3.5);
  assert.equal(app.video.paused, false);
});

test("при отказе браузера полный экран работает с пустым кадром и освобождает остальные элементы", async () => {
  const app = fixture();
  app.mount({manual: false});
  app.nativeFullscreen(async () => { throw new Error("denied"); });
  app.workspace.scrollTop = 90;
  app.click("fullscreen");
  await afterRender();
  assert.equal(app.document.fullscreenElement, null);
  assert.equal(app.monitor.dataset.fullscreen, "fallback");
  assert.equal(app.monitor["aria-modal"], "true");
  assert.equal(app.tools.inert, true);
  app.workspace.scrollTop = 0;
  app.click("fullscreen");
  assert.equal(app.workspace.scrollTop, 90);
  assert.equal(app.monitor["aria-modal"], undefined);
  assert.equal(app.tools.inert, false);
  assert.equal(app.rail.inert, true);

  app.click("fullscreen");
  await afterRender();
  app.pagehide();
  assert.equal(app.monitor.dataset.fullscreen, undefined);
  assert.equal(app.tools.inert, false);
});

test("поздний ответ на запрос полного экрана отменяется после ухода из редактора", async () => {
  const app = fixture();
  app.mount({manual: false});
  let grant;
  app.nativeFullscreen(() => new Promise(resolve => { grant = resolve; }));
  app.click("fullscreen");
  app.api.unmount(app.root);
  grant();
  await afterRender();
  assert.equal(app.document.fullscreenElement, null);
  assert.equal(app.monitor.dataset.fullscreen, undefined);
  assert.equal(app.tools.inert, undefined);
});
