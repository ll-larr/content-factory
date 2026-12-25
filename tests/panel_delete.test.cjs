const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8");
const target = {project: "pilot", name: "Маяк", revision: "current", busy: false, reason: null};
const deletionUrl = "/api/delete?project=pilot";
const editStatusUrl = "/api/project-status?project=pilot";
const success = {deleted: target.project, name: target.name};
const json = (data, status = 200) => ({ok: status < 400, status, json: async () => data});
const flush = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

function panel(reply, {projects = ["pilot", "other"], selected = "pilot",
    deletionStatus = () => target, editStatus = () => ({busy: false})} = {}) {
  const requests = [], alerts = [], cards = new Map(), elements = new Map(), forgotten = [];
  const events = new Map(), timers = new Map();
  let nextTimer = 0;
  function node() {
    const attributes = new Map();
    let disabled = false;
    return {
      dataset: {}, isConnected: true, innerHTML: "", classList: {toggle() {}},
      addEventListener() {}, contains() { return false; }, remove() {},
      querySelector() { return null; }, querySelectorAll() { return []; },
      setAttribute(name, value) { attributes.set(name, value); },
      getAttribute(name) { return attributes.get(name); },
      hasAttribute(name) { return attributes.has(name); },
      removeAttribute(name) { attributes.delete(name); },
      getClientRects() { return [{}]; },
      get disabled() { return disabled; },
      set disabled(value) {
        disabled = value;
        if (disabled && document.activeElement === this) document.activeElement = document.body;
      },
      scrollIntoView() {},
      focus() { document.activeElement = this; },
      closest() { return null; },
    };
  }
  function element(selector) {
    if (!elements.has(selector)) elements.set(selector, node());
    return elements.get(selector);
  }
  function setCards(keys) {
    for (const {card} of cards.values()) card.remove();
    for (const project of keys) {
      const card = node(), button = node(), gear = node();
      button.dataset.project = project;
      button.closest = selector => selector === ".project-card" ? card : null;
      gear.setAttribute("data-project-settings", "");
      card.remove = () => {
        gear.isConnected = false;
        cards.delete(project);
      };
      cards.set(project, {card, button, gear});
    }
  }
  const document = {
    body: {appendChild: element => alerts.push(element)},
    documentElement: {clientWidth: 1280, clientHeight: 720},
    addEventListener(type, listener) { events.set(type, listener); },
    getElementById() { return null; },
    createElement: node,
    querySelector(selector) {
      if (selector === ".composer .inner") return null;
      if (selector === '.proj[aria-current="true"]')
        return this.querySelectorAll(".proj[data-project]").find(button => button.getAttribute("aria-current") === "true");
      return element(selector);
    },
    querySelectorAll(selector) {
      return selector === ".proj[data-project]" ? [...cards.values()].map(({button}) => button) : [];
    },
  };
  document.activeElement = document.body;
  setCards(projects);
  Object.defineProperty(element("#projects"), "innerHTML", {
    set(html) { setCards(Array.from(html.matchAll(/data-project="([^"]+)"/g), match => match[1])); },
  });
  element("#veil").hidden = true;
  element("#dp-confirm").innerHTML = "Удалить навсегда";
  let startup = true;
  const context = vm.createContext({
    document, URLSearchParams, Audio: class { addEventListener() {} },
    window: {...node(), FactoryTimeline: {forgetProject: project => forgotten.push(project)}},
    setTimeout(callback, delay) { timers.set(++nextTimer, {callback, delay}); return nextTimer; },
    clearTimeout(id) { timers.delete(id); },
    async fetch(url, options) {
      if (startup && url === "/api/projects") {
        startup = false;
        return new Promise(() => {});
      }
      const body = options?.body && JSON.parse(options.body);
      requests.push({url, body, cache: options?.cache});
      if (url === deletionUrl) return json(await deletionStatus());
      if (url === editStatusUrl) return json(await editStatus());
      if (url.startsWith("/api/project-status?project=")) return json({busy: false});
      return reply(url, body);
    },
  });
  const evaluate = code => vm.runInContext(code, context);
  evaluate(source);
  const state = evaluate("state"), drafts = evaluate("projectDrafts");
  Object.assign(state, {project: selected, episode: "ep02", data: {autonomy: "manual"}});
  element("#tab-pipe").innerHTML = "Открытый проект";
  element("#prompt").value = "Текущий текстовый черновик";
  context.updateProjectSelection();
  function enterName(value) {
    const field = element("#dp-name");
    field.id = "dp-name";
    field.value = value;
    events.get("input")({target: field});
  }
  return {
    requests, alerts, cards, element, state, document, context, drafts, forgotten, enterName, timers,
    openMenu() {
      const {card, button, gear} = cards.get(target.project);
      const edit = node(), remove = node(), reason = node();
      const items = [edit, remove];
      for (const [item, action] of [[edit, "edit"], [remove, "delete"]]) {
        item.dataset.projectAction = action;
        item.closest = selector => selector === "[data-project-action]" ? item : null;
      }
      gear.getBoundingClientRect = () => ({right: 240, bottom: 100});
      card.querySelector = selector => ({"[data-project-settings]": gear, ".proj[data-project]": button})[selector];
      card.appendChild = menu => Object.assign(menu, {
        style: {}, offsetWidth: 200, offsetHeight: 130,
        querySelector: selector => selector === ".project-menu-reason" ? reason : null,
        querySelectorAll: selector => selector === "[role=menuitem]" ? items : [],
        contains: item => items.includes(item),
      });
      context.openProjectMenu(card);
      return {edit, remove, reason, click: target => events.get("click")({target})};
    },
    async tick(delay) {
      const entry = [...timers].find(([, timer]) => timer.delay === delay);
      assert.ok(entry, `Ожидался таймер на ${delay} мс`);
      const [id, {callback}] = entry;
      timers.delete(id);
      await callback();
    },
    async ask() {
      await context.askDeleteProject(target.project, cards.get(target.project).gear);
      await flush();
      enterName(target.name);
    },
  };
}

test("запрет редактирования из-за оставшейся попытки не блокирует удаление в меню", async () => {
  const status = deferred();
  const app = panel(url => assert.fail(`Неожиданный запрос ${url}`), {editStatus: () => status.promise});
  const menu = app.openMenu();
  assert.equal(menu.edit.getAttribute("aria-disabled"), "true");
  assert.notEqual(menu.remove.getAttribute("aria-disabled"), "true");
  status.resolve({busy: true, reason: "Осталась незавершённая попытка генерации."});
  await flush();
  assert.equal(menu.edit.getAttribute("aria-disabled"), "true");
  assert.match(menu.reason.textContent, /Редактирование брифа недоступно/);
  await menu.click(menu.edit);
  assert.equal(app.element("#veil").hidden, true);
  await menu.click(menu.remove);
  app.enterName(target.name);
  assert.equal(app.element("#veil").hidden, false);
  assert.equal(app.element("#dp-confirm").disabled, false);
  assert.deepEqual(app.requests.map(({url}) => url), [editStatusUrl, deletionUrl]);
  assert.equal(app.timers.size, 0);
});

test("подтверждение удаления ждёт окончания генерации и после обновления требует точное название", async () => {
  let busy = true;
  const app = panel(url => assert.fail(`Неожиданный запрос ${url}`), {
    deletionStatus: () => ({...target, busy, reason: busy ? "Идёт генерация кадров." : null}),
  });
  await app.ask();
  const submit = app.element("#dp-confirm"), status = app.element("#dp-project-status");
  assert.equal(submit.disabled, true);
  assert.equal(status.hidden, false);
  assert.match(status.textContent, /Идёт генерация кадров/);
  await app.context.deleteProject();
  assert.deepEqual(app.requests, [{url: deletionUrl, body: undefined, cache: "no-store"}]);

  app.enterName(`${target.name} `);
  busy = false;
  await app.tick(5000);
  assert.equal(status.hidden, true);
  assert.equal(submit.disabled, true);
  app.enterName(target.name);
  assert.equal(submit.disabled, false);
  assert.equal(app.timers.size, 0);
});

test("после отказа удаления окно обновляет статус генерации и сохраняет введённое название", async () => {
  let busy = false;
  const app = panel(url => {
    if (url === "/api/delete") return json({error: "Идёт генерация кадров."}, 409);
    assert.equal(url, "/api/projects");
    return json({projects: [target.project]});
  }, {deletionStatus: () => ({...target, busy, reason: busy ? "Идёт генерация кадров." : null})});
  await app.ask();
  busy = true;
  await app.context.deleteProject();
  await flush();
  assert.equal(app.element("#dp-confirm").disabled, true);
  assert.equal(app.element("#dp-name").value, target.name);
  assert.match(app.element("#dp-project-status").textContent, /Идёт генерация кадров/);

  busy = false;
  await app.tick(5000);
  assert.equal(app.element("#dp-confirm").disabled, false);
  assert.equal(app.element("#dp-name").value, target.name);
});

test("двойное подтверждение удаляет выбранную карточку один раз и сообщает, что файлы остались", async () => {
  const post = deferred(), overview = deferred();
  const app = panel(url => {
    if (url === "/api/delete") return post.promise;
    if (url === "/api/project/other") return overview.promise;
    assert.equal(url, "/api/text?project=other");
    return json({stages: [], engines: []});
  });
  app.drafts.set("other", "Черновик другого проекта");
  await app.ask();
  assert.equal(app.element("#dp-confirm").disabled, false);
  const deleting = app.context.deleteProject();
  await app.context.deleteProject();
  assert.equal(app.element("#dp-confirm").getAttribute("aria-disabled"), "true");
  assert.deepEqual(app.requests.filter(request => request.url === "/api/delete").map(request => request.body), [
    {project: "pilot", revision: "current", confirm: "Маяк"},
  ]);
  post.resolve(json({...success, cleanup_pending: true, warning: "Часть файлов осталась на диске."}));
  await flush();
  assert.equal(app.element("#veil").hidden, true);
  assert.deepEqual([...app.cards.keys()], ["other"]);
  assert.equal(app.state.project, "other");
  assert.equal(app.state.data, null);
  assert.match(app.element("#tab-pipe").innerHTML, /Загружаем проект/);
  assert.equal(app.element("#prompt").value, "Черновик другого проекта");
  assert.equal(app.drafts.has("pilot"), false);
  assert.deepEqual(app.forgotten, ["pilot"]);
  assert.deepEqual(app.alerts.map(alert => [alert.getAttribute("role"), alert.textContent]), [
    ["alert", "Проект «Маяк» убран из списка. Часть файлов осталась на диске."],
  ]);
  overview.resolve(json({theme: "Второй проект", genre: {}, languages: [], visual_modes: [], segment_options: [],
    episodes: [], artifacts: [], models: {}, budget: {limit: null, spent: 0}}));
  await deleting;
  assert.match(app.element("#tab-pipe").innerHTML, /Второй проект/);
});

for (const [name, response] of [
  ["ошибки старого сервера", () => json({error: "Проект убран из списка. Очистка .project-delete-42 прервалась."}, 400)],
  ["потери ответа", () => { throw new Error("Соединение прервано"); }],
  ["нечитаемого ответа", () => ({ok: true, json: async () => { throw new Error("Ответ оборван"); }})],
]) {
  test(`после ${name} отсутствие проекта в списке закрывает диалог и оставляет предупреждение`, async () => {
    const app = panel(url => {
      if (url === "/api/delete") return response();
      assert.equal(url, "/api/projects");
      return json({projects: []});
    }, {projects: ["pilot"]});
    await app.ask();
    await app.context.deleteProject();
    assert.equal(app.requests.at(-1).cache, "no-store");
    assert.equal(app.element("#veil").hidden, true);
    assert.equal(app.cards.size, 0);
    assert.equal(app.state.project, null);
    assert.equal(app.state.episode, null);
    assert.match(app.element("#tab-pipe").innerHTML, /Создайте первый проект/);
    assert.equal(app.alerts.at(-1).textContent, "Проект «Маяк» убран из списка. Удаление файлов с диска не подтверждено.");
  });
}

test("если проект остался, диалог показывает отказ и сохраняет фокус и подтверждение", async () => {
  const index = deferred();
  const app = panel(url => {
    if (url === "/api/delete") return json({error: "Бриф изменился. Откройте подтверждение удаления заново."}, 409);
    assert.equal(url, "/api/projects");
    return index.promise;
  });
  await app.ask();
  const button = app.element("#dp-confirm"), field = app.element("#dp-name");
  button.focus();
  const deleting = app.context.deleteProject();
  await flush();
  await app.context.deleteProject();
  assert.equal(app.requests.filter(request => request.url === "/api/delete").length, 1);
  assert.equal(app.document.activeElement, button);
  index.resolve(json({projects: ["pilot", "other"]}));
  await deleting;
  assert.equal(app.element("#veil").hidden, false);
  assert.equal(app.element(".dialog-error").hidden, false);
  assert.equal(app.element(".dialog-error").textContent, "Бриф изменился. Откройте подтверждение удаления заново.");
  assert.equal(field.readOnly, false);
  assert.equal(field.value, target.name);
  assert.equal(button.disabled, false);
  assert.equal(button.hasAttribute("aria-disabled"), false);
  assert.equal(app.document.activeElement, button);
  assert.deepEqual([...app.cards.keys()], ["pilot", "other"]);
  assert.deepEqual(app.forgotten, []);
  assert.equal(app.alerts.length, 0);
});

test("старый запрос списка не возвращает подтверждённо удалённый проект", async () => {
  const oldIndex = deferred();
  let reads = 0;
  const app = panel(url => {
    if (url === "/api/delete") return json(success);
    assert.equal(url, "/api/projects");
    return ++reads === 1 ? oldIndex.promise : json({projects: ["other"]});
  }, {selected: "other"});
  const loading = app.context.loadProjects();
  await app.ask();
  await app.context.deleteProject();
  oldIndex.resolve(json({projects: ["pilot", "other"]}));
  await loading;
  assert.equal(reads, 2);
  assert.deepEqual([...app.cards.keys()], ["other"]);
  assert.equal(app.state.project, "other");
  assert.equal(app.state.episode, "ep02");
  assert.equal(app.element("#tab-pipe").innerHTML, "Открытый проект");
  assert.equal(app.element("#prompt").value, "Текущий текстовый черновик");
  assert.equal(app.alerts.at(-1).textContent, "Проект «Маяк» удалён");
});

test("удаление после закрытия подтверждения не прерывает новую форму и не отправляется повторно", async () => {
  const post = deferred(), options = deferred();
  const app = panel(url => {
    if (url === "/api/delete") return post.promise;
    if (url === "/api/project-edit?project=other") return json({project: "other", revision: "saved",
      fields: {name: "Второй проект", theme: "Шторм", genre: "animation", format: "shorts_9x16", language: "ru", duration_sec: 90}});
    assert.equal(url, "/api/new");
    return options.promise;
  }, {selected: "other"});
  await app.ask();
  const deleting = app.context.deleteProject();
  app.context.closeDialog(false);
  await app.context.askDeleteProject("pilot", app.cards.get("pilot").gear);
  assert.equal(app.element("#veil").hidden, true);
  assert.equal(app.requests.filter(request => request.url === "/api/delete?project=pilot").length, 1);

  const opening = app.context.openNewProject(undefined, app.cards.get("other").gear, "other");
  post.resolve(json(success));
  await deleting;
  options.resolve(json({genres: [{id: "animation", label: "Мультфильм", animated: true}],
    formats: [{id: "shorts_9x16"}], languages: [{id: "ru", label: "Русский"}]}));
  await opening;
  assert.equal(app.element("#veil").hidden, false);
  assert.match(app.element("#veil-body").innerHTML, /Настройки проекта/);
  assert.match(app.element("#np-body").innerHTML, /Второй проект/);
  assert.equal(app.requests.filter(request => request.url === "/api/delete").length, 1);
  assert.equal(app.state.project, "other");
  assert.equal(app.element("#prompt").value, "Текущий текстовый черновик");
});
