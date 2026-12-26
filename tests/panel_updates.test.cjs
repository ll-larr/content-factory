"use strict";

const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync(require("node:path").join(__dirname, "../web/updates.js"), "utf8");
const before = "a".repeat(40);
const offered = "b".repeat(40);
const newer = "c".repeat(40);
const deferredKey = "content-factory.deferred-update";
const available = (fields = {}) => ({
  status: "available", current: before, latest: offered, title: "Правка панели",
  message: "Доступно обновление панели.", deferred: false, mode: "git", instance: "old",
  ...fields,
});
const json = (data, status = 200) => ({ok: status < 400, status, json: async () => data});
const flush = () => new Promise((resolve) => setImmediate(resolve));

function panel(answer, {storage = new Map()} = {}) {
  const elements = new Map(), timers = new Map(), requests = [];
  let now = 0, nextTimer = 0, reloads = 0, modal = false;

  class Events {
    constructor() { this.listeners = new Map(); }
    addEventListener(name, fn) { this.listeners.set(name, fn); }
    send(name, event = {}) { this.listeners.get(name)?.(event); }
  }

  const document = Object.assign(new Events(), {visibilityState: "visible", getElementById: get});
  const cardChildren = [
    "updates-card", "updates-title", "updates-message", "updates-close",
    "updates-later", "updates-install", "updates-progress", "updates-release",
  ];

  class Element extends Events {
    constructor(id) {
      super();
      this.id = id;
      this.attributes = new Map();
      this.dataset = {};
      this.textContent = "";
    }
    set innerHTML(value) { assert.fail(`Unescaped HTML written to ${this.id}: ${value}`); }
    setAttribute(name, value) { this.attributes.set(name, value); }
    hasAttribute(name) { return this.attributes.has(name); }
    getAttribute(name) { return this.attributes.get(name); }
    getClientRects() { return this.hidden ? [] : [{}]; }
    closest(selector) {
      if (selector === "[inert]") return modal ? this : null;
      return this.id === "prompt" ? this : null;
    }
    contains(other) {
      return other === this || this.id === "updates-card" && cardChildren.includes(other?.id);
    }
    focus() { document.activeElement = this; }
    click() { if (!this.disabled) this.send("click"); }
  }

  function get(id) {
    if (!elements.has(id)) elements.set(id, new Element(id));
    return elements.get(id);
  }

  function schedule(callback, delay, repeat) {
    timers.set(++nextTimer, {callback, time: now + delay, repeat: repeat ? delay : 0});
  }

  async function advance(ms) {
    const end = now + ms;
    await flush();
    while (true) {
      const scheduled = [...timers.entries()].sort((a, b) => a[1].time - b[1].time)[0];
      if (!scheduled || scheduled[1].time > end) break;
      const [id, timer] = scheduled;
      now = timer.time;
      if (timer.repeat) timer.time += timer.repeat;
      else timers.delete(id);
      timer.callback();
      await flush();
    }
    now = end;
  }

  function escape(target = get("workspace")) {
    const event = {key: "Escape", target, preventDefault() { this.defaultPrevented = true; }};
    document.send("keydown", event);
    return Boolean(event.defaultPrevented);
  }

  const window = Object.assign(new Events(), {
    localStorage: {getItem: (key) => storage.get(key), setItem: (key, value) => storage.set(key, value)},
    location: {reload() { reloads++; }},
    setTimeout: (callback, delay) => schedule(callback, delay, false),
    setInterval: (callback, delay) => schedule(callback, delay, true),
  });
  get("updates-dock").hidden = true;
  get("updates-card").hidden = true;
  get("updates-open").hidden = true;
  get("workspace").focus();
  vm.runInNewContext(source, {
    document, window, AbortSignal, Date: {now: () => now},
    async fetch(url, options) {
      const call = {url, options, body: options.body && JSON.parse(options.body)};
      requests.push(call);
      return answer(call);
    },
  });

  function click(id) {
    const element = get(id);
    if (element.hidden || element.disabled) return;
    element.focus();
    element.click();
  }

  return {get, document, window, requests, storage, click, escape, advance,
    modal(open) { modal = open; }, get reloads() { return reloads; }};
}

const visible = (app, id) => app.get(id).hidden === false;
const checkCalls = (app) => app.requests.filter(({url}) => url === "/api/updates");

test("offers a new version without moving focus and treats commit messages as text", async () => {
  const title = '<img src=x onerror="alert(1)"><script>test()</script>';
  const app = panel(() => json(available({title})));
  await flush();
  assert.equal(visible(app, "updates-card"), true);
  assert.equal(visible(app, "updates-open"), false);
  assert.equal(app.get("updates-title").textContent, "Доступно обновление");
  assert.equal(app.get("updates-change").textContent, title);
  assert.equal(app.get("updates-version").textContent, offered.slice(0, 7));
  assert.equal(app.get("updates-install").textContent, "Обновить");
  assert.equal(app.document.activeElement.id, "workspace");
});

test("later, the close button and Escape retain a banner that restores the offer", async () => {
  for (const dismiss of ["updates-later", "updates-close", "Escape"]) {
    const app = panel(() => json(available()));
    await flush();
    if (dismiss === "Escape") assert.equal(app.escape(), true);
    else app.click(dismiss);
    await flush();
    assert.equal(visible(app, "updates-card"), false);
    assert.equal(visible(app, "updates-open"), true);
    assert.equal(app.storage.get(deferredKey), offered);
    const post = app.requests.find(({url}) => url === "/api/updates/defer");
    assert.deepEqual(post.body, {version: offered});
    assert.equal(post.options.method, "POST");
    assert.equal(post.options.keepalive, true);

    app.click("updates-open");
    assert.equal(visible(app, "updates-card"), true);
    assert.equal(app.document.activeElement.id, "updates-card");
    assert.equal(app.get("updates-install").disabled, false);
  }
});

test("retains a deferred version across reload and a desktop port change", async () => {
  const app = panel(({url}) => {
    if (url.endsWith("/defer")) throw new TypeError("connection reset");
    return json(available());
  });
  await flush();
  app.click("updates-later");
  await flush();
  const reload = panel(() => json(available()), {storage: app.storage});
  const otherPort = panel(() => json(available({deferred: true, mode: "desktop"})));
  await flush();
  for (const session of [reload, otherPort]) {
    assert.equal(visible(session, "updates-open"), true);
    assert.equal(visible(session, "updates-card"), false);
  }
});

test("throttles focus and reveals a new revision during a periodic check", async () => {
  let data = available({deferred: true});
  const app = panel(() => json(data));
  await flush();
  assert.equal(visible(app, "updates-open"), true);
  for (let i = 0; i < 3; i++) app.window.send("focus");
  assert.equal(checkCalls(app).length, 1);
  await app.advance(60_000);
  app.window.send("focus");
  await flush();
  assert.equal(checkCalls(app).length, 2);

  app.click("updates-open");
  await app.advance(60_000);
  app.window.send("focus");
  await flush();
  assert.equal(visible(app, "updates-card"), true, "the same server deferral must not re-collapse an opened card");
  app.click("updates-later");
  data = available({latest: newer, title: "Другой коммит"});
  await app.advance(180_000);
  assert.equal(visible(app, "updates-card"), true);
  assert.equal(app.get("updates-version").textContent, newer.slice(0, 7));
});

test("does not intercept Escape in an editor or another dialog", async () => {
  const app = panel(() => json(available()));
  await flush();
  assert.equal(app.escape(app.get("prompt")), false);
  app.modal(true);
  assert.equal(app.escape(), false);
  assert.equal(visible(app, "updates-card"), true);
  assert.equal(app.requests.length, 1);
});

test("offers no update when the Git checkout is already ahead of GitHub", async () => {
  const message = "Локальная версия новее версии на GitHub.";
  const app = panel(() => json(available({status: "blocked", latest: null, title: "", message})));
  await flush();
  assert.equal(visible(app, "updates-dock"), false);
  app.click("updates-check");
  await flush();
  assert.match(app.get("updates-message").textContent, /Локальная версия новее/);
  assert.equal(app.get("updates-install").textContent, "Проверить снова");
  assert.equal(visible(app, "updates-later"), false);
});

test("shows network trouble on demand and enables a new check when installation is blocked", async () => {
  let online = false, next = available({status: "checking"});
  const app = panel(() => {
    if (!online) throw new TypeError("Failed to fetch");
    return json(next);
  });
  await flush();
  assert.equal(visible(app, "updates-dock"), false);
  app.click("updates-check");
  await flush();
  assert.equal(visible(app, "updates-card"), true);
  assert.match(app.get("updates-message").textContent, /Не удалось связаться/);
  assert.equal(app.requests.at(-1).url, "/api/updates?refresh=1");
  assert.equal(app.get("updates-install").textContent, "Проверить снова");

  online = true;
  app.click("updates-install");
  await flush();
  assert.match(app.get("updates-title").textContent, /Проверяем/);
  next = available({status: "blocked", message: "Дождитесь завершения текущих задач."});
  await app.advance(1200);
  assert.match(app.get("updates-message").textContent, /завершения текущих задач/);
  assert.equal(app.get("updates-install").textContent, "Проверить снова");
  next = available();
  app.click("updates-install");
  await flush();
  assert.equal(app.get("updates-install").textContent, "Обновить");
  assert.equal(app.get("updates-install").disabled, false);
});

test("installs once and only reloads after the selected version is ready on a new instance", async () => {
  let next = available();
  const app = panel(({url}) => {
    if (url.endsWith("/install")) return json(available({status: "installing"}));
    if (!next) throw new TypeError("connection reset");
    return json(next);
  });
  await flush();
  app.click("updates-later");
  app.click("updates-open");
  app.click("updates-install");
  app.click("updates-install");
  await flush();
  assert.deepEqual(app.requests.filter(({url}) => url.endsWith("/install")).map(({body}) => body), [{version: offered}]);
  assert.equal(app.get("updates-title").textContent, "Устанавливаем обновление");

  await app.advance(3600);
  assert.equal(app.reloads, 0, "do not reload after repeated healthy replies from the old process");
  next = available({status: "current", current: offered});
  await app.advance(1800);
  assert.equal(app.reloads, 0, "matching revision on the old process is insufficient");
  next = null;
  await app.advance(1800);
  assert.equal(app.reloads, 0);
  assert.match(app.get("updates-message").textContent, /Ждём её запуска/);
  next = available({status: "current", current: newer, instance: "new"});
  await app.advance(3600);
  assert.equal(app.reloads, 0, "a different release on a new process is insufficient");
  next = available({status: "restarting", current: offered, instance: "new"});
  await app.advance(1800);
  assert.equal(app.reloads, 0);
  next = available({status: "current", current: offered, instance: "new"});
  await app.advance(1800);
  assert.equal(app.reloads, 1);
});

test("handles a server rejection and failures during the installation", async () => {
  for (const status of ["blocked", "error", "rejected"]) {
    let next = available();
    const message = "Локальные изменения мешают обновлению.";
    const app = panel(({url}) => {
      if (!url.endsWith("/install")) return json(next);
      return status === "rejected"
        ? json(available({status: "blocked", error: message}), 409)
        : json(available({status: "installing"}));
    });
    await flush();
    app.click("updates-install");
    next = available({status: status === "rejected" ? "blocked" : status, message});
    await app.advance(1800);
    assert.equal(app.reloads, 0);
    assert.match(app.get("updates-message").textContent, /Локальные изменения/);
    assert.equal(app.get("updates-install").textContent, "Проверить снова");
    assert.equal(app.get("updates-install").disabled, false);
  }
});

test("offers a retry when the desktop launcher restores the previous version", async () => {
  let next = available({mode: "desktop"});
  const app = panel(({url}) => json(url.endsWith("/install") ? {...next, status: "installing"} : next));
  await flush();
  app.click("updates-install");
  await flush();

  next = available({mode: "desktop", status: "current", current: newer, instance: "other"});
  await app.advance(1800);
  assert.equal(app.get("updates-title").textContent, "Устанавливаем обновление");
  assert.equal(app.reloads, 0);

  next = available({mode: "desktop", status: "checking", latest: null, instance: "restored"});
  await app.advance(1800);
  assert.equal(app.get("updates-message").textContent, "Новая версия не запустилась. Открыта прежняя версия панели.");
  assert.equal(app.get("updates-install").textContent, "Проверить снова");
  assert.equal(app.get("updates-install").disabled, false);
  assert.equal(app.reloads, 0);

  next = available({mode: "desktop", instance: "restored"});
  app.click("updates-install");
  await flush();
  assert.equal(app.requests.at(-1).url, "/api/updates?refresh=1");
  assert.equal(app.get("updates-install").textContent, "Обновить");
});

test("finishes a concurrent server check instead of leaving the install card waiting", async () => {
  const app = panel(({url}) => {
    if (url.endsWith("/install")) return json(available({status: "checking", error: "Дождитесь окончания проверки."}), 409);
    if (url.endsWith("?refresh=1")) return json(available({status: "checking"}));
    return json(available());
  });
  await flush();
  app.click("updates-install");
  await flush();
  assert.match(app.get("updates-title").textContent, /Проверяем/);
  await app.advance(1200);
  assert.equal(app.get("updates-install").disabled, false);
  assert.equal(app.reloads, 0);
});

test("waits long enough for the desktop download and ends the wait after the timeout", async () => {
  let next = available({mode: "desktop"});
  const app = panel(({url}) => {
    if (url.endsWith("/install")) return json(available({mode: "desktop", status: "installing"}));
    if (!next) throw new TypeError("connection reset");
    return json(next);
  });
  await flush();
  app.click("updates-install");
  next = null;
  await app.advance(10 * 60_000);
  assert.equal(app.get("updates-title").textContent, "Перезапускаем панель");
  await app.advance(5 * 60_000);
  assert.equal(app.reloads, 0);
  assert.match(app.get("updates-message").textContent, /Запустите Content Factory/);
  assert.ok(checkCalls(app).length < 120, "failed requests back off while the desktop server is down");
});

test("waits through a slow Git install before the restart", async () => {
  let next = available();
  const app = panel(({url}) => {
    if (url.endsWith("/install")) next = available({status: "installing"});
    return json(next);
  });
  await flush();
  app.click("updates-install");
  await app.advance(22 * 60_000);
  assert.equal(app.get("updates-title").textContent, "Устанавливаем обновление");
  next = available({status: "current", current: offered, instance: "new"});
  await app.advance(1800);
  assert.equal(app.reloads, 1);
});
