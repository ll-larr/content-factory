// Проверяем переходы панели и точные тела запросов без сервера и исполнителей.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = ["workflow.js", "production.js"].map(file =>
  fs.readFileSync(path.join(__dirname, "../web", file), "utf8")).join("\n");
const json = (value) => JSON.parse(JSON.stringify(value));
const project = "Вечерний вокзал";
const wavespeedAuto = role => ({provider: "wavespeed", model: `wavespeed_auto_${role}`});
const autoLabel = "Авто по жанру и сцене";

function blankPlan(episode) {
  return {
    plan: {units: [], problems: [], plan_sha: `plan-${episode}`, shots_plan_exists: false, audio_plan_exists: false,
      assembly: {status: "blocked", problems: ["Нет согласованного плана"]}},
    preview: {items: [], problems: [], plan_sha: `plan-${episode}`, approval_sha: `inputs-${episode}`,
      budget: {spent: 1.5, estimated: 0.1, reserved: 0.2, left: 3.2}},
  };
}

const approvedTexts = () => ["bible/idea.md", "bible/season-arc.md", "bible/style-guide.md", "episodes/ep01/script.md"]
  .map(path => ({path, state: "approved", written: true}));

function fakePanel({plans, edits = {}, overview = {}, history, catalog, worker, textStarted = true, checkProblem = "", textProblem = "",
    task = null, text = {}, respond, timeline, fullscreenObserver} = {}) {
  const elements = new Map(), handlers = new Map(), reads = [], writes = [], messages = [];
  const timers = new Map();
  let nextTimer = 0;
  const veil = {hidden: true};
  const node = (id) => {
    if (!elements.has(id)) elements.set(id, {innerHTML: "", classList: {toggle() {}}, focus() {},
      insertAdjacentHTML(_position, html) { this.innerHTML += html; }});
    return elements.get(id);
  };
  const pending = new Map(), refreshing = new Set();
  const app = {project, episode: "ep01", tab: "pipe", text, task};
  const busy = () => pending.size > 0 || refreshing.size > 0 || app.task?.status === "running";
  const document = {
    body: {classList: {add() {}, remove() {}}}, fullscreenElement: null,
    addEventListener(type, cb) { handlers.set(type, cb); },
    removeEventListener(type, cb) { if (handlers.get(type) === cb) handlers.delete(type); },
  };
  const scope = vm.createContext({
    document, MutationObserver: fullscreenObserver,
    URLSearchParams, CSS: {escape: String}, veil, veilBody: node("veil"), window: {FactoryTimeline: timeline},
    setTimeout(callback) { timers.set(++nextTimer, callback); return nextTimer; },
    clearTimeout(id) { timers.delete(id); },
    state: app, refreshingProjects: refreshing, pendingProjectActions: pending, taskStatusKnown: true,
    projectBusy: busy, taskIsActive: value => value?.status === "running",
    beginProjectAction(name, details) {
      if (busy()) return null;
      pending.set(name, details);
      panel.syncActivity();
      return () => { pending.delete(name); panel.syncActivity(); };
    },
    syncProjectActivity: () => panel.syncActivity(),
    setBusyControls() {}, renderProjectMode() {}, renderFactCheckComposer() {},
    textSelection() {}, textActionProblem: id => id === "factcheck" ? checkProblem : textProblem,
    $: node, $$: (selector, root) => root?.querySelectorAll?.(selector) || [],
    esc: (value) => String(value ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"})[c]),
    money: (value) => `$${Number(value).toFixed(2)}`,
    openDialog(html) { veil.hidden = false; node("dialog").innerHTML = html; },
    closeDialog() { veil.hidden = true; },
    toast(message) { messages.push(message); },
    renderTask() {}, fitComposer() {}, loadProject: async () => mount(),
    trackTask(task) {
      const previous = app.task;
      app.task = task;
      panel.taskChanged(previous, task);
      panel.syncActivity();
    },
    FACT_CHECK_NOTICE: "Codex + Jev. TypeSafe получает утверждения и отрывки, расходуются лимиты обоих сервисов.",
    factCheckServiceProblem: () => checkProblem,
    factCheckActionProblem: () => checkProblem,
    async api(route) {
      reads.push(route);
      const {pathname, searchParams} = new URL(route, "http://127.0.0.1");
      const episode = searchParams.get("episode");
      if (pathname.endsWith("/plan")) {
        const plan = plans?.[episode];
        return typeof plan === "function" ? plan() : plan || blankPlan(episode);
      }
      if (pathname.endsWith("/edits")) return {revision: "edits-1", ...edits};
      if (pathname.endsWith("/builds")) return {builds: []};
      if (pathname.endsWith("/history")) return typeof history === "function" ? history() : history;
      if (pathname.endsWith("/catalog")) return typeof catalog === "function" ? catalog() : catalog;
      if (pathname.endsWith("/worker")) return worker();
      if (pathname.endsWith("/run")) return {run: null};
      throw new Error(`Unexpected GET ${route}`);
    },
    async post(route, payload) {
      writes.push([route, json(payload)]);
      if (route === "/api/production/worker") return worker(payload.operation);
      if (respond) return respond(route, payload);
      return {run: {run_id: "run-1", status: "active", mode: payload.mode, episodes: payload.episodes}};
    },
    async runTextStage(stage, request, episode) {
      writes.push(["text-runner", {stage, request, episode}]);
      return textStarted;
    },
  });
  vm.runInContext(source, scope);
  const panel = vm.runInContext("FactoryProduction", scope);
  const mount = () => panel.mount(project, "ep01", {theme: project, autonomy: "checkpoints", genre: {captions: "shorts_only"},
    episodes: [{id: "ep01", duration: {target_sec: 40}}, {id: "ep02"}], fps: 24, resolution: "720p",
    segment_seconds: 4, models: {}, ...overview});
  return {
    panel, node, reads, writes, messages, timers, mount, pending,
    dialogOpen: () => !veil.hidden,
    dismiss: () => { veil.hidden = true; },
    document, fullscreenChanged: () => handlers.get("fullscreenchange")?.(),
    setTask: task => scope.trackTask(task),
    describe: args => vm.runInContext("FactoryWorkflow", scope).describe(args),
    submit(fields, episodes = [], kind = "launch", dataset = {}) {
      const owner = form(fields, episodes, kind);
      Object.assign(owner.dataset, dataset);
      return handlers.get("submit")({target: {closest: () => owner}, preventDefault() {}, submitter: {}});
    },
    change: (control, owner) => handlers.get("change")({target: {...control, closest: () => owner}}),
    selectEpisodes: episodes => handlers.get("change")({target: {name: "run-episode", closest: () => form({}, episodes)}}),
    click: (action, data = {}, owner = null) => handlers.get("click")({
      target: {closest: () => ({dataset: {prod: action, ...data}, closest: () => owner})},
      stopImmediatePropagation() {},
    }),
    tab: (name) => {
      scope.state.tab = name;
      if (name === "models") return panel.models();
    },
    tick: () => {
      const [id, callback] = timers.entries().next().value;
      timers.delete(id);
      return callback();
    },
  };
}

function form(fields, episodes, kind = "launch") {
  return {dataset: {prodForm: kind},
    elements: {namedItem: (name) => fields[name]},
    querySelectorAll: (selector) => selector === 'input[name="run-episode"]:checked' ? episodes.map(value => ({value})) : []};
}

test("совпадающий ID виден у обоих провайдеров, смена исполнителя очищает модель", () => {
  const {panel} = fakePanel();
  const role = {role: "video", label: "Видео", current: {model: "paired", provider: "wavespeed"},
    candidates: [
      {model: "paired", provider: "wavespeed", price: 0.2, selectable: true},
      {model: "paired", provider: "runware", price: 0.05, selectable: true},
    ]};
  const saved = panel.modelForm(role);
  assert.match(saved, /value="wavespeed" selected/);
  assert.match(saved, /value="runware"/);
  assert.match(saved, /value="paired" selected>paired · \$0\.20/);
  assert.doesNotMatch(saved, /\$0\.05/);
  const switched = panel.modelForm(role, "runware", "");
  assert.match(switched, /value="runware" selected/);
  assert.match(switched, /value="" selected>Модель не выбрана/);
  assert.match(switched, /value="paired">paired · \$0\.05/);
  assert.match(switched, />Отмена<\/button>/);
  assert.match(switched, />Сохранить пару<\/button>/);
});

test("в каждой медиа-роли v2 есть WanGP без дублей и без замены сохранённого исполнителя", () => {
  const {panel} = fakePanel();
  const roles = ["image", "video", "audio.tts", "audio.music", "audio.sfx", "audio.foley", "audio.lipsync"];
  for (const role of roles) {
    const current = role === "audio.tts" ? {provider: "voicestudio", model: null} : {};
    const candidates = [{model: "local", provider: "wangp"}, {model: "cloud", provider: "wavespeed", selectable: true}];
    const supported = {role, label: role, current, candidates, wangp_supported: true};
    const markup = panel.modelForm(supported);
    assert.equal((markup.match(/<option value="wangp"/g) || []).length, 1, role);
    assert.match(markup, /<option value="wavespeed">WaveSpeed/);
    if (role === "audio.tts") {
      assert.match(markup, /value="voicestudio" selected/);
      assert.match(markup, /Сохранено · VoiceStudio/);
      assert.match(markup, /Голос выбирается в профиле говорящего/);
    } else {
      assert.match(markup, /value="wangp" selected/);
      assert.doesNotMatch(markup, /<p class="muted">Сохранено/);
    }
    const legacy = panel.modelForm({...supported, current: {}, wangp_supported: false});
    assert.doesNotMatch(legacy, /<option value="(?:wangp|voicestudio)"/);
  }
});

const missingWanGP = {model: "local-missing", provider: "wangp", status: "local", execution: "local",
  local_available: false, selectable: false, reason: "Локальная модель недоступна. Допустимые длительности [5, 10]"};
const fallbackWanGP = {model: "saved", provider: "wangp", status: "local", execution: "local",
  selectable: false, reason: "Нет подтверждения этой версии в локальном каталоге"};

function wangpCatalog(status, candidates = []) {
  return {workers: {wangp: {status, version: "13.141"}}, roles: [
    {role: "image", label: "Изображения", current: {model: "saved", provider: "wangp"}, candidates},
    {role: "video", label: "Видео", candidates: []},
  ]};
}

test("работающий WanGP без готовых локальных моделей показывает подсказку об установке весов", async () => {
  const cloud = {provider: "wavespeed", model: "cloud", selectable: true};
  const browser = fakePanel({catalog: wangpCatalog("idle", [missingWanGP, fallbackWanGP, cloud])});
  await browser.mount();
  await browser.tab("models");

  const html = browser.node("#tab-models").innerHTML;
  assert.match(html, /data-status="idle">Запущен/);
  assert.match(html, /Версия 13\.141/);
  assert.match(html, /Готовых моделей пока нет\. Установите файлы модели в WanGP, затем обновите список/);
  assert.match(html, /value="saved" selected disabled/);
  assert.doesNotMatch(html, /Запустите WanGP/);
  assert.equal(browser.timers.size, 0);
  assert.deepEqual(browser.writes, []);
});

test("подсказка про веса WanGP учитывает готовность процесса и доступность фактических моделей", async () => {
  const incompatible = {...missingWanGP, model: "incompatible", local_available: true, reason: "Допустимые длительности [5, 10]"};
  const ready = {...missingWanGP, model: "ready", local_available: true, selectable: true, reason: ""};
  const cases = [[wangpCatalog("idle"), false, false], [wangpCatalog("idle", [fallbackWanGP]), false, false],
    [wangpCatalog("idle", [incompatible]), false, false], [wangpCatalog("idle", [missingWanGP, incompatible]), true, true],
    [wangpCatalog("idle", [missingWanGP, ready]), true, false], [wangpCatalog("busy", [missingWanGP]), false, false]];
  let catalog;
  const browser = fakePanel({catalog: () => catalog});
  await browser.mount();
  for (const [data, install, noReady] of cases) {
    catalog = data;
    await browser.tab("models");
    const html = browser.node("#tab-models").innerHTML;
    assert.equal(html.includes("Установите файлы модели"), install, JSON.stringify(catalog));
    assert.equal(html.includes("Готовых моделей пока нет"), noReady, JSON.stringify(catalog));
  }
});

test("каталог WanGP разбирается по доступности, а в список выбора попадают только готовые модели", () => {
  const {panel} = fakePanel();
  const ready = {model: "ready", name: "Ready 2", provider: "wangp", local_available: true,
    availability_status: "available", selectable: true, compatible: true, capabilities: {fps: 16, frames_steps: 4, frames_offset: 1}};
  const missing = Array.from({length: 150}, (_, i) => ({...missingWanGP, model: `m-${150 - i}`, name: `Model ${150 - i}`,
    availability_status: "missing"}));
  const role = {role: "video", label: "Отрезки", wangp_supported: true, current: {provider: "wangp", model: "saved"},
    candidates: [ready, fallbackWanGP, ...missing,
      {...ready, model: "incompatible", name: "Пример несовместимой модели", selectable: false, compatible: false, reason: "Длительность 4 с"},
      {...missingWanGP, model: "partial", availability_status: "partial", reason: "Неполный комплект файлов модели WanGP"},
      {...missingWanGP, model: "unavailable", availability_status: "unavailable", reason: "Установите вывод WAV"},
      {...missingWanGP, model: "unknown", availability_status: "unknown", reason: "Наличие файлов не подтверждено"}]};
  const markup = panel.modelForm(role, "wangp", "ready", {wangpReady: true});
  const modelDropdown = markup.match(/<select name="model"[^>]*>(.*?)<\/select>/s)[1];
  assert.match(modelDropdown, /value="ready" selected>Ready 2/);
  assert.doesNotMatch(modelDropdown, /value="(?:m-1|incompatible|partial|unavailable|unknown)"/);
  assert.match(markup, /Каталог WanGP · 155 · готово 1 · не установлено 150/);
  assert.match(markup, /<strong>Model 2<\/strong>[\s\S]*<strong>Model 10<\/strong>/);
  assert.equal((markup.match(/Допустимые длительности/g) || []).length, 1);
  assert.match(markup, /Длительность 4 с/);
  assert.match(markup, /Сохранено · WanGP · saved/);
  assert.match(markup, /data-model-selection>Не сохранено/);
  assert.match(markup, /16 кадр\/с/);
  assert.match(markup, /Число кадров с шагом 4 и сдвигом 1/);
  const audible = panel.modelForm({...role, role: "audio.music"}, "wangp", "ready", {wangpReady: true});
  assert.doesNotMatch(audible, /Стартовый кадр|LoRA|Управление по WAV|16 кадр\/с/);
});

const versionProfile = {family: "Тестовое семейство", quality: 4, vram: [8, 12], ram: [24, 32], fit: "heavy",
  fit_reason: "На этом ПК 6 ГБ VRAM.", warning: "В этой версии требуется совместимый загрузчик.",
  description: "Эта версия сохраняет больше деталей на сложных сценах. Вариант использует отдельный проход обработки изображения с более длительной генерацией. Имеет смысл сравнить результат на одних и тех же входах."};

test("оценка WanGP объясняет требования и установленность, сохраняя правила выбора", () => {
  const {panel} = fakePanel();
  const ready = {model: "strong", provider: "wangp", local_available: true, selectable: true,
    availability_status: "available", profile: versionProfile};
  const missing = {...missingWanGP, model: "missing", profile: {...versionProfile, quality: "special", fit: "fits"}};
  const role = {role: "image", label: "Кадры", current: ready, candidates: [ready, missing]};
  const html = panel.modelForm(role, "wangp", "strong", {wangpReady: true});
  const edit = html.match(/<form[^>]*>(.*?)<\/form>/s)[1];
  assert.match(edit, /data-grade="4">4 · Сильная/);
  assert.match(edit, /data-fit="heavy">Мало памяти/);
  assert.match(edit, /<dt>VRAM<\/dt><dd[^>]*>8–12 ГБ/);
  assert.match(edit, /<dt>ОЗУ<\/dt><dd[^>]*>24–32 ГБ/);
  assert.match(edit, /<dt>Файлы<\/dt><dd[^>]*>Установлены/);
  assert.match(edit, /На этом ПК 6 ГБ VRAM/);
  assert.match(edit, /Имеет смысл сравнить результат/);
  assert.match(edit, /<button type="submit" class="btn primary">Обновить привязку/);
  assert.doesNotMatch(edit, /data-model-filter|"missing"/);
  const row = html.match(/data-model-id="missing"[\s\S]*?<\/li>/)[0];
  assert.match(row, /Специализированная/);
  assert.match(row, /Хватит памяти/);
  assert.match(row, /<dt>Файлы<\/dt><dd[^>]*>Не установлены/);
  assert.match(row, /Подробнее о версии[\s\S]*Имеет смысл сравнить результат/);
});

test("справочник WanGP даёт профили сохранённой и отсутствующих моделей для чтения", () => {
  const {panel} = fakePanel();
  const reference = {model: "saved", name: "Сохранённая версия", provider: "wangp", availability_status: "unknown",
    selectable: false, profile: versionProfile};
  const role = {role: "image", label: "Кадры", current: {provider: "wangp", model: "saved"},
    candidates: [fallbackWanGP], reference_models: [reference, {...reference, model: "another"}]};
  const html = panel.modelForm(role, "wangp", "saved", {wangpReady: false});
  assert.match(html, /Справочник WanGP · 2 · установка не проверена/);
  assert.match(html, /data-model-profile>[\s\S]*?Сильная/);
  assert.match(html, /value="saved" selected disabled/);
  assert.doesNotMatch(html, /<option value="another"/);
  assert.match(html, /class="btn primary" disabled>Сохранить пару/);
  const noCatalog = panel.modelForm({...role, reference_models: []}, "wangp", "saved", {wangpReady: false});
  assert.match(noCatalog, /Каталог пока недоступен/);
  assert.doesNotMatch(noCatalog, /data-model-catalog|Сильная/);
  const cloud = {provider: "wavespeed", model: "cloud", selectable: true};
  const cloudOnly = panel.modelForm({...role, current: cloud, candidates: [cloud]}, "wavespeed", "cloud");
  assert.doesNotMatch(cloudOnly, /VRAM|ОЗУ|data-fit|data-grade/);
});

test("вкладка показывает полученные характеристики ПК и свёрнутую подсказку по версиям", async () => {
  const catalog = {...wangpCatalog("stopped"), hardware: {gpu: "NVIDIA GeForce RTX 2060", vram_gb: 6, ram_gb: 32,
    compute_capability: 7.5}};
  const browser = fakePanel({catalog});
  await browser.mount();
  await browser.tab("models");
  const html = browser.node("#tab-models").innerHTML;
  assert.match(html, /NVIDIA GeForce RTX 2060[\s\S]*<dt>VRAM<\/dt><dd[^>]*>6 ГБ[\s\S]*<dt>ОЗУ<\/dt><dd[^>]*>32 ГБ/);
  assert.match(html, /CUDA Compute Capability[\s\S]*7,5/);
  assert.match(html, /выгрузкой в ОЗУ/);
  assert.match(html, /Для 5\/5 в видео нужно прямое сравнение с Kling или Seedance/);
  assert.match(html, /<details class="prod-model-guide">[\s\S]*Как читать названия версий[\s\S]*FL2VA/);
  assert.match(html, /<b>Специализированная<\/b> — модель для отдельной задачи[\s\S]*<b>Нет оценки<\/b> — пока недостаточно данных/);
});

test("проверка WanGP возобновляется на вкладке и завершается одним обновлением каталога", async () => {
  let status = "starting";
  let finishProbe;
  const ready = {...missingWanGP, model: "new-local", name: "Новая модель", local_available: true, selectable: true, reason: ""};
  const browser = fakePanel({catalog: () => wangpCatalog(status, status === "idle" ? [ready] : []), worker: operation => {
    if (operation) {
      status = operation === "start" ? "starting" : "stopping";
      return {status};
    }
    return new Promise(resolve => { finishProbe = resolve; });
  }});
  const catalogReads = () => browser.reads.filter(route => route.startsWith("/api/production/catalog?")).length;
  const workerReads = () => browser.reads.filter(route => route.startsWith("/api/production/worker?")).length;
  await browser.mount();
  await browser.tab("models");
  assert.match(browser.node("#tab-models").innerHTML, /data-status="starting"/);
  assert.equal(browser.timers.size, 1);
  await browser.tab("pipe");
  await browser.tick();
  assert.equal(workerReads(), 0);
  assert.equal(browser.timers.size, 0);

  await browser.tab("models");
  assert.equal(browser.timers.size, 1);
  await browser.click("refresh-models");
  assert.equal(browser.timers.size, 1);
  assert.equal(catalogReads(), 3);
  const probe = browser.tick();
  const refresh = browser.click("refresh-models");
  assert.equal(workerReads(), 1);
  assert.equal(catalogReads(), 3);
  status = "idle";
  finishProbe({status});
  await Promise.all([probe, refresh]);
  assert.match(browser.node("#tab-models").innerHTML, /data-status="idle"/);
  assert.equal(catalogReads(), 4);
  assert.equal(browser.timers.size, 0);

  await browser.click("worker", {operation: "stop"});
  assert.match(browser.node("#prod-worker").innerHTML, /data-status="stopping"/);
  assert.equal(browser.timers.size, 1);
  status = "stopped";
  await browser.tab("models");
  assert.match(browser.node("#tab-models").innerHTML, /data-status="stopped"/);
  assert.match(browser.node("#tab-models").innerHTML, /Запустите WanGP/);
  assert.equal(browser.timers.size, 0);

  await browser.click("worker", {operation: "start"});
  assert.match(browser.node("#prod-worker").innerHTML, /data-status="starting"/);
  assert.equal(browser.timers.size, 1);
  const starting = browser.tick();
  status = "idle";
  finishProbe({status});
  await starting;
  assert.match(browser.node("#tab-models").innerHTML, /data-status="idle"/);
  assert.match(browser.node("#tab-models").innerHTML, /<option value="new-local">Новая модель<\/option>/);
  assert.equal(browser.timers.size, 0);
});

test("обновление каталога сохраняет черновик пары и убирает подсказку о весах", async () => {
  const cloud = {provider: "wavespeed", model: "cloud", selectable: true};
  let candidates = [missingWanGP, fallbackWanGP, cloud];
  const browser = fakePanel({catalog: () => wangpCatalog("idle", candidates)});
  await browser.mount();
  await browser.tab("models");

  const draft = form({provider: {value: "wavespeed"}, model: {value: "cloud"}}, [], "model");
  draft.dataset.modelRole = "image";
  const root = browser.node("#tab-models");
  root.querySelectorAll = selector => selector === "form[data-model-role]" ? [draft] : [];
  const ready = {...missingWanGP, local_available: true, selectable: true, reason: ""};
  candidates = [ready, fallbackWanGP, cloud];
  await browser.click("refresh-models");

  assert.match(root.innerHTML, /value="wavespeed" selected/);
  assert.match(root.innerHTML, /value="cloud" selected/);
  assert.doesNotMatch(root.innerHTML, /Установите файлы модели/);
  assert.deepEqual(browser.writes, []);
});

test("смена исполнителя не переносит ID модели, а отмена восстанавливает сохранённую пару", async () => {
  const cloudPair = {model: "paired", provider: "wavespeed", selectable: true};
  const role = {role: "image", label: "Кадры", wangp_supported: true, current: cloudPair,
    candidates: [cloudPair, {...cloudPair, provider: "runware"}]};
  const browser = fakePanel({catalog: {...wangpCatalog("stopped"), roles: [role]}});
  await browser.mount();
  await browser.tab("models");
  const card = {outerHTML: ""};
  const draft = form({provider: {value: "runware"}, model: {value: "paired"}}, [], "model");
  draft.dataset.modelRole = "image";
  draft.closest = () => card;
  browser.change({name: "provider", value: "runware"}, draft);
  assert.match(card.outerHTML, /value="runware" selected/);
  assert.match(card.outerHTML, /name="model"[^>]*><option value="" selected/);
  assert.match(card.outerHTML, /data-model-selection>Не сохранено/);
  await browser.click("model-reset", {}, draft);
  assert.match(card.outerHTML, /value="wavespeed" selected/);
  assert.match(card.outerHTML, /value="paired" selected/);
  assert.match(card.outerHTML, /data-model-selection hidden/);
  assert.deepEqual(browser.writes, []);
});

test("WaveSpeed Авто включается по роли или для двух ролей одним сохранением", async () => {
  const manual = {provider: "wavespeed", model: "seedance_2_6", name: "Seedance 2.6", selectable: true, price: 1.9, start_end: true};
  const incompatible = {provider: "wavespeed", model: "magi_2", name: "MAGI-2", selectable: false, reason: "Доступно 1080p"};
  const catalog = {...wangpCatalog("stopped"), roles: [
    {role: "image", label: "Кадры", current: {provider: "wangp", model: null}},
    {role: "video", label: "Отрезки", current: manual},
    {role: "audio.tts", label: "Озвучка", current: {provider: "voicestudio", model: null}, candidates: []},
  ]};
  for (const role of catalog.roles) role.wangp_supported = true;
  for (const role of catalog.roles.slice(0, 2)) role.candidates = [
    {...wavespeedAuto(role.role), automatic: true, selectable: true, name: autoLabel},
    ...(role.role === "video" ? [manual, incompatible] : []),
  ];
  const browser = fakePanel({catalog: () => json(catalog), respond(route, payload) {
    assert.equal(route, "/api/models");
    for (const [key, pair] of Object.entries(payload.models)) catalog.roles.find(role => role.role === key).current = pair;
    return {models: payload.models};
  }});
  await browser.mount();
  await browser.tab("models");
  const tab = browser.node("#tab-models");
  assert.match(tab.innerHTML, /data-model-role="image"[\s\S]*?value="wangp" selected/);
  assert.match(tab.innerHTML, /value="wavespeed_auto_video">Авто по жанру и сцене<\/option>\s*<option value="seedance_2_6" selected>Seedance 2\.6/);
  assert.match(tab.innerHTML, /value="magi_2" disabled>MAGI-2/);
  assert.match(tab.innerHTML, /MAGI-2 · Доступно 1080p/);
  assert.match(tab.innerHTML, /Конечный кадр/);
  assert.match(tab.innerHTML, /WaveSpeed — платный сервис/);
  assert.deepEqual(browser.writes, []);

  await browser.submit({provider: {value: "wavespeed"}, model: {value: "wavespeed_auto_video"}}, [], "model", {modelRole: "video"});
  await browser.tab("models");
  assert.match(tab.innerHTML, /value="wavespeed_auto_video" selected/);
  assert.match(tab.innerHTML, /Сохранено · WaveSpeed · Авто по жанру и сцене/);
  assert.deepEqual(catalog.roles[0].current, {provider: "wangp", model: null});

  await browser.submit({}, [], "models-auto");
  await browser.tab("models");
  assert.match(tab.innerHTML, /value="wavespeed_auto_image" selected/);
  assert.match(tab.innerHTML, /Автоподбор для кадров и отрезков включён/);

  await browser.submit({provider: {value: "wavespeed"}, model: {value: manual.model}}, [], "model", {modelRole: "video"});
  await browser.tab("models");
  assert.match(tab.innerHTML, /value="wavespeed_auto_image" selected/);
  assert.match(tab.innerHTML, /value="seedance_2_6" selected/);
  assert.deepEqual(browser.writes, [
    ["/api/models", {project, models: {video: wavespeedAuto("video")}}],
    ["/api/models", {project, models: {image: wavespeedAuto("image"), video: wavespeedAuto("video")}}],
    ["/api/models", {project, models: {video: {provider: "wavespeed", model: manual.model}}}],
  ]);
});

test("сохранение принимает готовую пару, а пустой выбор и снимок WanGP оставляют сохранённую пару", async () => {
  const ready = {model: "ready", provider: "wangp", local_available: true, availability_status: "available",
    selectable: true, compatible: true, version: "v2"};
  const cloud = {provider: "wavespeed", model: "cloud", selectable: true};
  const partial = {...ready, model: "partial", availability_status: "partial", local_available: false, selectable: false};
  let catalog = wangpCatalog("stopped", [{...ready, local_available: null, selectable: false}, cloud]);
  catalog.workers.wangp.cached = true;
  const browser = fakePanel({catalog: () => catalog});
  const save = (provider, model, modelRole = "image") => browser.submit({provider: {value: provider},
    ...(model == null ? {} : {model: {value: model}})}, [], "model", {modelRole});
  await browser.mount();
  await browser.tab("models");
  assert.match(browser.node("#tab-models").innerHTML, /Показан последний каталог/);
  assert.match(browser.node("#tab-models").innerHTML, /С весами при последней проверке/);
  assert.match(browser.node("#tab-models").innerHTML, /data-operation="start"/);
  await save("wangp", "ready");
  await save("wavespeed", "");

  catalog = wangpCatalog("idle", [ready, partial, cloud]);
  catalog.workers.wangp.catalog_error = "Проверка каталога не удалась";
  await browser.tab("models");
  assert.match(browser.node("#tab-models").innerHTML, /Проверка каталога не удалась/);
  await save("wangp", "ready");

  delete catalog.workers.wangp.catalog_error;
  catalog.roles[0].current = {provider: "wangp", model: "ready", version: "v1"};
  catalog.roles.push({role: "audio.tts", label: "Озвучка", wangp_supported: true,
    current: {provider: "wangp", model: "voice"}, candidates: []});
  await browser.tab("models");
  await save("wangp", "partial");
  assert.deepEqual(browser.writes, []);
  assert.match(browser.node("#tab-models").innerHTML, />Обновить привязку<\/button>/);
  await save("wangp", "ready");
  await save("voicestudio", undefined, "audio.tts");
  assert.deepEqual(browser.writes, [
    ["/api/models", {project, models: {image: {provider: "wangp", model: "ready"}}}],
    ["/api/models", {project, models: {"audio.tts": {provider: "voicestudio", model: null}}}],
  ]);
});

test("конвейер выбирает шаг показанной серии, настройки открываются отдельно", async () => {
  const browser = fakePanel({overview: {
    next: {kind: "text", run: "script", episode: "ep02"},
    episodes: [{id: "ep01", duration: {target_sec: 40}, next: {kind: "text", run: "story"}}, {id: "ep02"}],
    languages: [{code: "ru", label: "Русский"}], language: "ru",
  }});
  await browser.mount();
  assert.match(browser.node("#prod-content").innerHTML, /Подготовить идею и стиль/);
  assert.doesNotMatch(browser.node("#prod-content").innerHTML, /data-prod="run-episodes"/);
  assert.doesNotMatch(browser.node("#tab-pipe").innerHTML, /id="run-pipeline"/);
  const deleteButton = browser.node("#prod-project-header").innerHTML.match(/<button[^>]*id="delete-project"[^>]*>/)?.[0];
  assert.ok(deleteButton);
  assert.doesNotMatch(deleteButton, /data-prod-lock/);
  await browser.click("production-settings");
  const settings = browser.node("dialog").innerHTML;
  assert.match(settings, /name="segment_seconds"/);
  assert.match(settings, /data-edit-project>Редактировать бриф/);
  assert.doesNotMatch(settings, /name="(?:language|visual_mode|episode_duration_sec|autonomy|bypass_permission)"/);
  browser.node("#prompt").value = " Тема сцены ";
  await browser.click("next-text", {stepId: "story"});
  assert.deepEqual(browser.writes, [["text-runner", {stage: "story", request: "Тема сцены", episode: null}]]);
  assert.equal(browser.node("#prompt").value, "");
});

test("согласование показывает понятные статусы правок и скрывает пустую обратную связь", async () => {
  const artifacts = [
    {path: "bible/idea.md", state: "draft", written: true, feedback: "none"},
    {path: "bible/season-arc.md", state: "draft", written: true, feedback: "pending"},
    {path: "bible/style-guide.md", state: "draft", written: true, feedback: "recorded"},
  ];
  const browser = fakePanel({overview: {artifacts}});
  await browser.mount();
  const html = browser.node("#prod-content").innerHTML;
  assert.match(html, /Есть правки автора/);
  assert.match(html, /Правки учтены/);
  assert.doesNotMatch(html, />none</);
});

test("запуск нескольких серий показывает ошибку проверки фактов от сервера", async () => {
  const browser = fakePanel({overview: {
    autonomy: "full", bypass_permission: true, episodes: [{id: "ep01", fact_check: {passed: true}},
      {id: "ep02", fact_check: {passed: false}}],
  }, respond(_route, payload) {
    if (payload.episodes.includes("ep02")) throw new Error("Задайте TYPESAFE_API_KEY.");
    return {run: {run_id: "run-1", status: "active", mode: payload.mode, episodes: payload.episodes}};
  }});
  await browser.mount();
  const reads = browser.reads.length;
  assert.match(browser.node("#prod-content").innerHTML, /data-prod="run-episodes"/);
  await browser.click("run-episodes");
  assert.match(browser.node("dialog").innerHTML, /Запустить выбранные серии/);
  assert.doesNotMatch(browser.node("dialog").innerHTML, /Смета|Разрешить/);
  assert.equal(browser.writes.length, 0);
  await browser.submit({}, ["ep01", "ep02"]);
  assert.match(browser.node("[data-prod-message]").textContent, /TYPESAFE_API_KEY/);
  assert.deepEqual(browser.writes[0], ["/api/production/run", {
    project, mode: "full", bypass_permission: true, episodes: ["ep01", "ep02"], grants: [], limit_usd: 0,
  }]);
  assert.equal(browser.reads.length, reads);
  await browser.submit({}, ["ep01"]);
  assert.deepEqual(browser.writes[1][1].episodes, ["ep01"]);
  assert.equal(browser.writes[1][1].bypass_permission, true);
  assert.equal(browser.dialogOpen(), false);
});

test("текстовый шаг сохраняет черновик при ошибке и сохраняет новый ввод во время запуска", async () => {
  const overview = {next: {kind: "text", run: "story", episode: "ep01"}};
  const failed = fakePanel({overview, textStarted: false});
  await failed.mount();
  failed.node("#prompt").value = " Уточнение к сценарию ";
  await failed.click("next-text", {stepId: "story"});
  assert.equal(failed.node("#prompt").value, " Уточнение к сценарию ");

  let markStarted;
  const textStarted = new Promise(resolve => { markStarted = resolve; });
  const pending = fakePanel({overview, textStarted});
  await pending.mount();
  const prompt = pending.node("#prompt");
  prompt.value = "Первый текст";
  const click = pending.click("next-text", {stepId: "story"});
  prompt.value = "Следующее уточнение";
  markStarted(true);
  await click;
  assert.equal(prompt.value, "Следующее уточнение");
});

test("этапы показывают миниатюры принятых материалов без загрузки отрезков", async () => {
  const {plan, preview} = blankPlan("ep01");
  const frame = "ep01/storyboard/station";
  const shot = "ep01/segments/arrival";
  const frameFile = "take_media/станция #1.png";
  const portraitFile = "take_media/портрет.webp";
  plan.shots_plan_exists = plan.audio_plan_exists = true;
  plan.units = [
    {item_id: frame, kind: "frame", role: "image", n: 1, status: "current", current: true, required: true,
      selected: {file: frameFile}},
    {item_id: shot, kind: "segment", role: "video", n: 1, status: "current", current: true, required: true,
      media_dependencies: {start_frame: [frame]}, selected: {file: "take_media/arrival.mp4"}},
    {item_id: "bible/characters/porter", kind: "character_ref", role: "image", character_id: "porter",
      status: "current", current: true, required: true, selected: {file: portraitFile}},
  ];
  const browser = fakePanel({plans: {ep01: {plan, preview}}, edits: {characters: {porter: {name: "Проводник"}}},
    overview: {genre: {has_characters: true}}});
  await browser.mount();

  await browser.click("step", {stepId: "storyboard_generate"});
  const frameUrl = browser.panel.mediaUrl(project, frameFile);
  assert.ok(browser.node("#prod-content").innerHTML.includes(`src="${frameUrl}"`));
  await browser.click("step", {stepId: "segments"});
  const html = browser.node("#prod-content").innerHTML;
  assert.ok(html.includes(`src="${frameUrl}"`), "Отрезок показывает стартовый кадр");
  assert.match(html, /data-prod="history" data-item="ep01\/segments\/arrival"/);
  assert.doesNotMatch(html, /<(?:audio|video)\b|arrival\.mp4/);
  await browser.click("step", {stepId: "characters_generate"});
  const portraitUrl = browser.panel.mediaUrl(project, portraitFile);
  const portrait = browser.node("#prod-content").innerHTML;
  assert.ok(portrait.includes(`src="${portraitUrl}"`));
  assert.match(portrait, /loading="lazy"/);
  assert.match(portrait, /Проводник/);
  assert.deepEqual(browser.writes, []);
});

test("этапы и смета показывают модель и причину автоподбора для каждого материала", async () => {
  const data = blankPlan("ep01");
  data.plan.shots_plan_exists = data.plan.audio_plan_exists = true;
  const video = {item_id: "ep01/segments/arrive", kind: "segment", role: "video", model: "seedance_2_6",
    model_label: "Seedance 2.6", model_reason: "У сцены задан конечный кадр", model_auto: "wavespeed_auto_video", n: 1};
  data.plan.units = [
    {item_id: "bible/characters/porter", kind: "character_ref", role: "portrait", model: "nano_banana_3",
      model_label: "Nano Banana 3", model_reason: "Важно сохранить внешность героя", model_auto: "wavespeed_auto_image",
      status: "review"},
    {item_id: "ep01/storyboard/station", kind: "frame", role: "image", model: "seedream_5_5",
      model_label: "Seedream 5.5", model_reason: "Сцена требует <чертёж>", model_auto: "wavespeed_auto_image", n: 1},
    video,
    {...video, item_id: "ep01/segments/tunnel", model: null, model_label: null, model_reason: null, n: 2, status: "blocked",
      problems: ["Для формата и длительности нет совместимой модели"]},
  ].map(unit => ({provider: "wavespeed", required: true, status: "ready", ...unit}));
  data.preview.items = data.plan.units.map(unit => ({...unit, execution: "external", estimate_usd: unit.model ? 0.42 : null,
    inputs: unit.kind === "segment" ? [{kind: "take", field: "end_frame", file: "take_media/terminal.png"}] : []}));
  const browser = fakePanel({plans: {ep01: data}, overview: {genre: {has_characters: true}},
    edits: {characters: {porter: {name: "Проводник"}}}});
  await browser.mount();

  const content = browser.node("#prod-content");
  await browser.click("step", {stepId: "characters_generate"});
  assert.match(content.innerHTML, /WaveSpeed · Nano Banana 3 · Важно сохранить внешность героя/);
  await browser.click("step", {stepId: "storyboard_generate"});
  assert.match(content.innerHTML, /title="seedream_5_5">WaveSpeed · Seedream 5\.5 · Сцена требует &lt;чертёж&gt;/);
  await browser.click("step", {stepId: "segments"});
  assert.match(content.innerHTML, /WaveSpeed · Seedance 2\.6 · У сцены задан конечный кадр/);
  assert.match(content.innerHTML, /WaveSpeed · Нет подходящей модели/);
  assert.doesNotMatch(content.innerHTML, /wavespeed_auto_|<чертёж>/);

  await browser.click("estimate");
  const quote = browser.node("#prod-quote").innerHTML;
  assert.match(quote, /Seedance 2\.6[\s\S]*У сцены задан конечный кадр[\s\S]*Конечный кадр[\s\S]*terminal\.png/);
  assert.deepEqual(browser.writes, []);

  await browser.click("run-permissions", {item: video.item_id});
  await browser.submit({"grant-0": {checked: true}, "transfer-0-end_frame": {checked: true}, limit_usd: {value: "2"}});
  assert.deepEqual(browser.writes[0][1].grants, [{provider: "wavespeed", model: "seedance_2_6", roles: ["video"],
    episodes: ["ep01"], item_ids: [video.item_id], inputs: ["end_frame"]}]);
});

test("отдельная форма полного прогона предлагает настроенные внешние пары и требует лимит", async () => {
  const browser = fakePanel({overview: {autonomy: "full", bypass_permission: true, visual_mode: "video",
    models: {image: {provider: "wangp", model: "image-local"}, audio: {
      tts: {provider: "voicestudio", model: "engine-local"},
      music: {provider: "wavespeed", model: "music-a"}, lipsync: {provider: "runware", model: "lip-b"},
    }}}});
  await browser.mount();
  await browser.click("run-permissions");
  const permissions = browser.node("#prod-run-permissions").innerHTML;
  assert.match(browser.node("dialog").innerHTML, /Внешние разрешения/);
  assert.match(permissions, /Будущая передача/);
  assert.match(permissions, /music-a/);
  assert.match(permissions, /lip-b/);
  assert.doesNotMatch(permissions, /image-local|engine-local|Смета|\$3\.20/);
  assert.doesNotMatch(permissions, /name="grant-\d+"[^>]* checked/);
  assert.equal(browser.writes.length, 0);

  const allowed = {"grant-1": {checked: true}, "transfer-1-video": {checked: true}, "transfer-1-audio": {checked: true}};
  await browser.submit(allowed, ["ep01"]);
  assert.equal(browser.writes.length, 0);
  assert.match(browser.node("[data-prod-message]").textContent, /лимит внешних работ/);
  await browser.submit({...allowed, limit_usd: {value: "0.5"}}, ["ep01"]);
  assert.deepEqual(browser.writes, [["/api/production/run", {project, mode: "full", episodes: ["ep01"], bypass_permission: true,
    expected_plans: {ep01: "plan-ep01"}, expected_inputs: {ep01: "inputs-ep01"}, limit_usd: 0.5,
    grants: [{provider: "runware", model: "lip-b", roles: ["lipsync"], episodes: ["ep01"], inputs: ["video", "audio"]}],
  }]]);
});

test("до раскадровки подписи автоподбора сохраняют идентификаторы будущих разрешений", async () => {
  const data = blankPlan("ep01");
  data.launch = {autonomy: "full", visual_mode: "video", genre: {has_characters: true}, models: {
    image: {...wavespeedAuto("image"), model_label: autoLabel}, video: {...wavespeedAuto("video"), model_label: autoLabel},
  }};
  const browser = fakePanel({plans: {ep01: data}, overview: {autonomy: "full"}});
  await browser.mount();
  await browser.click("run-permissions");
  const permissions = browser.node("#prod-run-permissions").innerHTML;
  assert.match(permissions, /Разрешить · Портрет · WaveSpeed · Авто по жанру и сцене/);
  assert.match(permissions, /Разрешить · Отрезок · WaveSpeed · Авто по жанру и сцене/);
  assert.doesNotMatch(permissions, /wavespeed_auto_/);
  await browser.submit({"grant-1": {checked: true}, "transfer-1-text": {checked: true},
    "grant-2": {checked: true}, "transfer-2-end_frame": {checked: true}, limit_usd: {value: "2"}}, ["ep01"]);
  assert.deepEqual(browser.writes[0][1].grants, [
    {...wavespeedAuto("image"), roles: ["image"], episodes: ["ep01"], inputs: ["text"]},
    {...wavespeedAuto("video"), roles: ["video"], episodes: ["ep01"], inputs: ["end_frame"]},
  ]);
});

test("прямой запуск использует выбранную серию без сметы, передач и дополнительных чтений", async () => {
  const browser = fakePanel({overview: {autonomy: "full"}});
  await browser.mount();
  const reads = browser.reads.length;
  await browser.click("run", {item: "ep01/audio/one", stageId: "audio"});
  assert.equal(browser.reads.length, reads);
  assert.equal(browser.dialogOpen(), false);
  assert.deepEqual(browser.writes, [["/api/production/run", {project, episodes: ["ep01"], mode: "full",
    bypass_permission: false, grants: [], limit_usd: 0,
    expected_plans: {ep01: "plan-ep01"}, expected_inputs: {ep01: "inputs-ep01"}}]]);
});

test("смета двух серий учитывает один референс один раз и показывает неизвестную цену отдельно", async () => {
  const ref = {item_id: "bible/characters/dog", input_sha: "same-ref", kind: "character_ref", role: "portrait",
    required: true, status: "ready", execution: "external", provider: "wavespeed", model: "img", estimate_usd: 0.24};
  const local = {item_id: "ep01/audio/v1", kind: "audio_unit", role: "tts",
    required: true, status: "ready", execution: "local", provider: "voicestudio", model: "engine", duration_s: 2};
  const music = {item_id: "ep02/audio/music", kind: "audio_unit", role: "music",
    required: true, status: "waiting", execution: "external", provider: "wavespeed", model: "unpriced", estimate_usd: null};
  const plans = {ep01: blankPlan("ep01"), ep02: blankPlan("ep02")};
  plans.ep01.preview.items = [ref, local];
  plans.ep02.preview.items = [ref, music];
  const browser = fakePanel({plans, overview: {autonomy: "full"}});
  await browser.mount();
  await browser.click("estimate");
  await browser.selectEpisodes(["ep01", "ep02"]);
  const quote = browser.node("#prod-quote").innerHTML;
  assert.match(quote, /Общий материал учтён в смете ep01/);
  assert.match(quote, /Внешние работы · известная оценка \$0\.24/);
  assert.match(quote, /Операций с неизвестной ценой · 1/);
  assert.match(quote, /Без оплаты внешнему API/);
  assert.match(quote, /2 с · Реплик · 1/);
  assert.doesNotMatch(quote, /type="submit"|name="grant/);
  assert.equal(browser.writes.length, 0);
});

test("разрешение отдельного материала охватывает выбранный заказ и версию входов", async () => {
  const plan = blankPlan("ep01");
  const item = {item_id: "ep01/audio/music", kind: "audio_unit", role: "music", status: "ready", required: true,
    execution: "external", provider: "wavespeed", model: "music", estimate_usd: 0.25,
    inputs: [{kind: "text", field: "prompt", text: "Медленная музыка"}]};
  plan.preview.items = [item, {...item, item_id: "ep01/audio/other"}];
  const browser = fakePanel({plans: {ep01: plan}});
  await browser.mount();
  await browser.click("run-permissions", {item: item.item_id});
  const permissions = browser.node("#prod-run-permissions").innerHTML;
  assert.match(permissions, /Подсказка/);
  assert.match(permissions, /Медленная музыка/);
  assert.doesNotMatch(permissions, /ep01\/audio\/other/);
  await browser.submit({"grant-0": {checked: true}, "limit_usd": {value: "1"}});
  assert.equal(browser.writes.length, 0);
  assert.match(browser.node("[data-prod-message]").textContent, /Выберите разрешённые входы/);
  await browser.submit({"grant-0": {checked: true}, "transfer-0-text": {checked: true}, "limit_usd": {value: "0.3"}});
  assert.deepEqual(browser.writes[0][1], {project, episodes: ["ep01"], mode: "checkpoints", item_id: item.item_id,
    bypass_permission: false,
    expected_plans: {ep01: "plan-ep01"}, expected_inputs: {ep01: "inputs-ep01"}, limit_usd: 0.3,
    grants: [{provider: "wavespeed", model: "music", roles: ["music"], episodes: ["ep01"], item_ids: [item.item_id], inputs: ["text"]}],
  });
});

test("режим звука подтверждает конкретный MP4 и сохраняет границы субтитров", () => {
  const {panel} = fakePanel();
  assert.deepEqual(json(panel.soundChoice("project", "ignored", 0.5)), {mode: "project"});
  assert.throws(() => panel.soundChoice("background", "take-2", 0.3, false), /конкретного дубля/);
  assert.throws(() => panel.soundChoice("original", null, 1, true), /конкретного дубля/);
  assert.deepEqual(json(panel.soundChoice("background", "take-2", 0.2, true, {replace: ["music"]})),
    {mode: "background", take_id: "take-2", confirmed: true, volume: 0.2, replace: ["music"]});
  const captions = [{text: "Реплика", offset: 0.2, duration: 1.1}];
  assert.deepEqual(json(panel.soundChoice("original", "take-2", 1, true, {subtitles: "confirmed", captions})),
    {mode: "original", take_id: "take-2", confirmed: true, volume: 1, subtitles: "confirmed", captions});
});

test("в приёмке отправляется ревизия конкретного кандидата и причина отклонения", () => {
  const {panel} = fakePanel();
  const take = {take_id: "candidate", input_sha: "input-hash", selection_revision: 3};
  assert.throws(() => panel.decisionPayload("item", take, "reject", " "), /причину/);
  assert.throws(() => panel.decisionPayload("item", {take_id: "old"}, "accept", ""), /Обновите данные/);
  assert.deepEqual(json(panel.decisionPayload("item", take, "accept-notes", " Шорох ")),
    {item_id: "item", take_id: "candidate", input_sha: "input-hash", selection_revision: 3, decision: "accept-notes", reason: "Шорох"});
});

test("плееры используют относительные и закодированные пути проекта", () => {
  const {panel} = fakePanel();
  assert.equal(panel.mediaUrl("пилот & 2", "episodes/ep01/data/test #1.wav"),
    "/media/%D0%BF%D0%B8%D0%BB%D0%BE%D1%82%20%26%202/episodes/ep01/data/test%20%231.wav");
  assert.equal(panel.mediaUrl("pilot", "C:\\private\\voice.wav"), null);
  assert.equal(panel.mediaUrl("pilot", "../voice.wav"), null);
  assert.equal(panel.mediaUrl("pilot", "https://example.com/movie.mp4"), null);
});

test("смена серий отзывает прежние разрешения и игнорирует запоздалый ответ плана", async () => {
  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  const plans = {ep01: blankPlan("ep01"), ep02: () => delayed};
  plans.ep01.preview.items = [{item_id: "ep01/audio/music", role: "music", required: true, status: "ready",
    provider: "wavespeed", model: "music", execution: "external", estimate_usd: 0.25,
    inputs: [{kind: "text", field: "prompt", text: "Звуковой фон"}]}];
  const browser = fakePanel({plans, overview: {autonomy: "full", bypass_permission: true}});
  await browser.mount();
  await browser.click("run-permissions");
  const slower = browser.selectEpisodes(["ep02"]);
  const allowed = {"grant-0": {checked: true}, "transfer-0-text": {checked: true}, limit_usd: {value: "0.25"}};
  await browser.submit(allowed, ["ep02"]);
  assert.equal(browser.writes.length, 0);
  assert.match(browser.node("[data-prod-message]").textContent, /Дождитесь загрузки разрешений/);
  await browser.selectEpisodes(["ep01"]);
  release(blankPlan("ep02"));
  await slower;
  assert.doesNotMatch(browser.node("#prod-run-permissions").innerHTML, /Серия ep02/);
  await browser.submit(allowed, ["ep01"]);
  assert.deepEqual(browser.writes[0][1].episodes, ["ep01"]);
  assert.equal(browser.writes[0][1].bypass_permission, true);
});

test("несовпадающие версии блокируют выдачу разрешений, прямой запуск остаётся локальным", async () => {
  const plan = blankPlan("ep01");
  plan.preview.plan_sha = "from-a-different-read";
  const browser = fakePanel({plans: {ep01: plan}, overview: {autonomy: "full"}});
  await browser.mount();
  await browser.click("run-permissions");
  assert.match(browser.node("[data-prod-message]").textContent, /план.*изменил/i);
  await browser.submit({}, ["ep01"]);
  assert.equal(browser.writes.length, 0);
  browser.dismiss();
  await browser.click("run");
  assert.deepEqual(browser.writes, [["/api/production/run", {project, episodes: ["ep01"], mode: "full",
    bypass_permission: false, grants: [], limit_usd: 0}]]);
});

test("ручной режим открывает монтажный стол без сценарных стадий и позволяет посмотреть смету", async () => {
  const mounts = [];
  const timeline = {mount: options => mounts.push(options), unmount() {}, setBusy() {}};
  const browser = fakePanel({timeline, overview: {autonomy: "manual", next: {kind: "text", run: "story"}}});
  await browser.mount();
  assert.equal(browser.node("#prod-content").innerHTML, "");
  assert.equal(mounts[0].manual, true);
  assert.equal(mounts[0].episode, "ep01");
  assert.match(browser.node("#prod-navigation").innerHTML, /Монтажный стол/);
  await browser.click("estimate", {viewOnly: ""});
  assert.match(browser.node("dialog").innerHTML, /Смета · Ручной/);
  assert.doesNotMatch(browser.node("#prod-quote").innerHTML, /type="submit"/);
  await browser.submit({});
  assert.deepEqual(browser.writes, []);
});

test("общий монитор остаётся на месте между этапами и материалами, устаревшая сборка не открывается сама", async () => {
  for (const autonomy of ["checkpoints", "full"]) {
    const mounts = [], unmounts = [], exits = [];
    const timeline = {mount: options => mounts.push(options), unmount: root => unmounts.push(root),
      closeFullscreen: root => exits.push(root), setBusy() {}};
    const episode = {id: "ep01", final: ["episodes/ep01/final/ep01.mp4"], production: {render_current: true}};
    const browser = fakePanel({timeline, overview: {autonomy, next: {kind: "text", run: "story"}, episodes: [episode]}});
    await browser.mount();
    const root = browser.node("#prod-timeline");
    assert.equal(root.hidden, false);
    assert.equal(mounts.length, 1);
    assert.equal(mounts[0].root, root);
    assert.equal(mounts[0].manual, false);
    assert.match(browser.node("#tab-pipe").innerHTML, /id="prod-timeline" hidden><\/div>\s*<div id="prod-content"/);
    await browser.mount();
    assert.deepEqual(exits, []);
    await browser.click("section", {section: "scenes"});
    assert.deepEqual(exits, [root]);
    assert.equal(root.hidden, false);
    assert.equal(mounts.length, 1);
    episode.production.render_current = false;
    await browser.click("section", {section: "plan"});
    assert.equal(root.hidden, true);
    assert.deepEqual(unmounts, [root]);
    await browser.click("step", {stepId: "render"});
    assert.equal(root.hidden, false);
    assert.equal(mounts.length, 2);
  }
});

test("текущий шаг освобождает первый экран, а открытый полноэкранный просмотр продолжается до выхода", async () => {
  for (const mode of ["native", "fallback"]) {
    const mounts = [], unmounts = [];
    let update, observing = false, focusReturns = 0;
    class FullscreenObserver {
      constructor(callback) { update = callback; }
      observe() { observing = true; }
      disconnect() { observing = false; }
    }
    const timeline = {mount: options => mounts.push(options), unmount: root => unmounts.push(root),
      closeFullscreen() {}, setBusy() {}};
    const {plan, preview} = blankPlan("ep01");
    const audio = {kind: "audio_unit", item_id: "ep01/audio/music", status: "current", required: true, current: true};
    Object.assign(plan, {mode: "stills", shots_plan_exists: true, audio_plan_exists: true,
      units: [audio], assembly: {status: "ready"}});
    const artifacts = ["bible/idea.md", "bible/season-arc.md", "bible/style-guide.md", "episodes/ep01/script.md"]
      .map(path => ({path, state: "approved", written: true}));
    const episode = {id: "ep01", next: null, final: ["episodes/ep01/final/ep01.mp4"], production: {render_current: true}};
    const browser = fakePanel({timeline, fullscreenObserver: FullscreenObserver, plans: {ep01: {plan, preview}},
      overview: {autonomy: "full", artifacts, episodes: [episode]}});
    await browser.mount();
    const root = browser.node("#prod-timeline");
    assert.equal(root.hidden, false);

    browser.setTask({id: "audio-job", project, kind: "stage", stage: "audio", episode: "ep01", status: "running"});
    assert.equal(root.hidden, true);
    assert.deepEqual(unmounts, [root]);
    assert.match(browser.node("#prod-content").innerHTML, /data-step-id="audio"\s+data-step-state="running"\s+aria-pressed="true"/);
    browser.setTask(null);
    assert.equal(root.hidden, false);

    const monitor = {dataset: {}}, video = {};
    root.querySelector = selector => selector === ".tl-monitor" ? monitor : null;
    root.contains = node => node === video;
    browser.node("#workflow-step-title").focus = () => { focusReturns++; };
    if (mode === "native") browser.document.fullscreenElement = video;
    else monitor.dataset.fullscreen = mode;
    audio.status = "review";
    episode.next = {kind: "waiting", stage: "production_review"};
    const opened = mounts.length;
    await browser.mount();
    assert.equal(root.hidden, false);
    assert.equal(observing, true);
    assert.equal(mounts.length, opened);
    assert.deepEqual(unmounts, [root]);
    assert.match(browser.node("#prod-content").innerHTML, /Дубль к приёмке/);

    if (mode === "native") {
      browser.document.fullscreenElement = null;
      browser.fullscreenChanged();
    } else {
      delete monitor.dataset.fullscreen;
      update();
    }
    assert.equal(root.hidden, true);
    assert.equal(observing, false);
    assert.equal(focusReturns, 1);
    assert.deepEqual(unmounts, [root, root]);
    await browser.click("step", {stepId: "render"});
    assert.equal(root.hidden, false);
    await browser.click("section", {section: "scenes"});
    assert.equal(root.hidden, false);
  }
});

test("материалы без видео открываются без пустого монитора, заглушка остаётся на шаге сборки", async () => {
  const mounts = [];
  const timeline = {mount: options => mounts.push(options), unmount() {}, setBusy() {}};
  const browser = fakePanel({timeline, overview: {next: {kind: "text", run: "story"}}});
  await browser.mount();
  const root = browser.node("#prod-timeline");
  await browser.click("section", {section: "scenes"});
  assert.equal(root.hidden, true);
  assert.deepEqual(mounts, []);
  assert.match(browser.node("#prod-content").innerHTML, /Материалы серии/);
  await browser.click("section", {section: "plan"});
  await browser.click("step", {stepId: "render"});
  assert.equal(root.hidden, false);
  assert.equal(mounts.length, 1);
  assert.equal(mounts[0].manual, false);
});

test("кнопка Авто отправляет состояние byPass, а просмотр сметы не запускает работу", async () => {
  for (const bypass of [true, false]) {
    const overview = {autonomy: "full", bypass_permission: bypass,
      next: {kind: "text", stage: "story"}};
    const browser = fakePanel({overview});
    await browser.mount();
    assert.match(browser.node("#prod-content").innerHTML, /Запустить серию/);
    await browser.click("estimate", {viewOnly: ""});
    assert.match(browser.node("dialog").innerHTML, /Смета · Авто/);
    assert.doesNotMatch(browser.node("#prod-quote").innerHTML, /Запустить|type="submit"/);
    await browser.submit({}, ["ep01"]);
    assert.equal(browser.writes.length, 0);

    browser.dismiss();
    await browser.click("run");
    assert.equal(browser.dialogOpen(), false);
    assert.equal(browser.writes[0][1].mode, "full");
    assert.equal(browser.writes[0][1].bypass_permission, bypass);
    assert.deepEqual(browser.writes[0][1].grants, []);
  }
});

test("Авто с byPass продолжает серию с девятью готовыми кандидатами, без загрузки приёмки", async () => {
  const {plan, preview} = blankPlan("ep01");
  plan.shots_plan_exists = plan.audio_plan_exists = true;
  plan.units = Array.from({length: 11}, (_, index) => ({
    kind: "character_ref", item_id: `bible/characters/character-${index + 1}`, status: index < 2 ? "current" : "review",
    current: index < 2, required: true, input_sha: "portrait-inputs", candidate_ids: [`portrait-${index + 1}`],
  }));
  plan.units.push({kind: "frame", item_id: "ep01/storyboard/f1", status: "waiting", required: true});
  preview.items = plan.units.map(unit => ({...unit, execution: "local"}));
  const browser = fakePanel({plans: {ep01: {plan, preview}}, overview: {
    autonomy: "full", bypass_permission: true, artifacts: approvedTexts(),
    episodes: [{id: "ep01", next: {kind: "waiting", stage: "production_review"}}],
    production_run: {run_id: "old", status: "stopped", mode: "full", bypass_permission: true,
      reason: "WanGP не вернул файл", finished_at: "2026-12-24T12:00:00Z"},
  }, task: {project, kind: "production", run_id: "old", status: "failed",
    finished_at: Date.parse("2026-12-24T12:00:01Z") / 1000,
    lines: ["Процесс завершился с ошибкой"]}});
  await browser.mount();
  const html = browser.node("#prod-content").innerHTML;
  assert.match(html, /data-step-id="characters_generate"\s+data-step-state="ready"\s+aria-pressed="true"[^>]*aria-current="step"/);
  assert.match(html, /2 из 11 готовы/);
  assert.match(html, /Автоприёмка в прогоне · 9/);
  assert.match(html, /data-prod="run"[^>]*><span>Продолжить серию/);
  assert.doesNotMatch(html, /data-prod="accept-candidate"|data-prod="run-episodes"|Сравнить|К приёмке|workflow-review/);
  assert.match(browser.node("#prod-activity").innerHTML, /WanGP не вернул файл/);
  assert.doesNotMatch(browser.node("#prod-activity").innerHTML, /Прогон ждёт приёмки/);
  assert.equal(browser.reads.some(url => url.includes("/history")), false);
  assert.equal(browser.writes.length, 0);

  await browser.click("estimate");
  assert.match(browser.node("#prod-quote").innerHTML, /Будет принят автоматически/);
  assert.doesNotMatch(browser.node("#prod-quote").innerHTML, /Ждёт приёмки/);
  browser.dismiss();
  await browser.click("run");
  assert.deepEqual(browser.writes, [["/api/production/run", {project, mode: "full", bypass_permission: true,
    episodes: ["ep01"], expected_plans: {ep01: "plan-ep01"}, expected_inputs: {ep01: "inputs-ep01"},
    grants: [], limit_usd: 0}]]);
});

test("текст, готовый к согласованию в Авто с byPass, доступен для прогона без отдельной проверки движка", async () => {
  const artifacts = approvedTexts();
  artifacts.at(-1).state = "draft";
  const browser = fakePanel({textProblem: "Текстовый движок недоступен", overview: {
    autonomy: "full", bypass_permission: true, artifacts,
    episodes: [{id: "ep01", next: null, fact_check: {passed: true}}],
  }});
  await browser.mount();
  const content = browser.node("#prod-content").innerHTML;
  assert.match(content, /data-step-id="script"\s+data-step-state="ready"\s+aria-pressed="true"/);
  assert.match(content, /будут согласованы автоматически/);
  assert.match(content, /Запустить серию/);
  assert.doesNotMatch(content, /data-approve|На согласовании|К проверке фактов|Текстовый движок недоступен/);
  await browser.click("run");
  assert.equal(browser.writes[0][1].bypass_permission, true);
});

test("byPass не показывает готовый актуальный дубль с альтернативой как ожидающий", async () => {
  const {plan, preview} = blankPlan("ep01");
  Object.assign(plan, {shots_plan_exists: true, audio_plan_exists: true, assembly: {status: "ready"}});
  const unit = {kind: "voice_sample", item_id: "bible/voices/hero", status: "review", current: true, required: true,
    selected: {file: "takes/accepted.wav"}, candidate_ids: ["alternative"]};
  plan.units.push(unit);
  preview.items.push(unit);
  const browser = fakePanel({plans: {ep01: {plan, preview}}, overview: {
    autonomy: "full", bypass_permission: true, artifacts: approvedTexts(),
    episodes: [{id: "ep01", next: null, production: {render_current: true}}],
  }});
  await browser.mount();
  const content = browser.node("#prod-content").innerHTML;
  assert.match(content, /data-step-id="audio"\s+data-step-state="done"/);
  assert.match(content, /data-step-id="render"\s+data-step-state="done"/);
  assert.doesNotMatch(content, /Запустить серию|Автоприёмка в прогоне|К приёмке/);
  await browser.click("estimate");
  const quote = browser.node("#prod-quote").innerHTML;
  assert.match(quote, /Используются принятые дубли · 1/);
  assert.doesNotMatch(quote, /Ждёт приёмки|Будет принят автоматически/);
  assert.equal(browser.reads.some(url => url.includes("/history")), false);
});

test("byPass сбрасывает загруженную приёмку, оставляя просмотр истории и ручной режим", async () => {
  const {plan, preview} = blankPlan("ep01");
  Object.assign(plan, {shots_plan_exists: true, audio_plan_exists: true, assembly: {status: "waiting"}});
  const item = "ep01/storyboard/f1";
  const candidate = (take_id, file) => ({take_id, file, input_sha: "frame-input", selection_revision: 2});
  const previous = candidate("previous", "takes/previous.png");
  const next = candidate("next", "takes/next.png");
  plan.units.push({item_id: item, kind: "frame", status: "review", required: true, input_sha: "frame-input",
    candidate_ids: ["previous", "next"]});
  let resolvePrevious;
  const pendingHistory = new Promise(resolve => { resolvePrevious = resolve; });
  let reads = 0;
  const overview = {autonomy: "checkpoints", artifacts: approvedTexts(),
    episodes: [{id: "ep01", next: {kind: "waiting", stage: "production_review"}}]};
  const browser = fakePanel({plans: {ep01: {plan, preview}}, overview,
    history: () => ++reads === 1 ? pendingHistory : {plan_sha: plan.plan_sha, candidates: [next], takes: [next]}});
  await browser.mount();
  assert.equal(reads, 1);
  assert.match(browser.node("#prod-content").innerHTML, /Сравнить и принять/);

  Object.assign(overview, {autonomy: "full", bypass_permission: true});
  await browser.mount();
  assert.equal(reads, 1);
  assert.doesNotMatch(browser.node("#prod-content").innerHTML, /Сравнить|К приёмке/);
  await browser.click("history", {item});
  assert.doesNotMatch(browser.node("dialog").innerHTML, /data-prod-form="decide"|Сравните|next\.png/);
  browser.dismiss();

  overview.bypass_permission = false;
  await browser.mount();
  assert.equal(reads, 3);
  assert.match(browser.node("#prod-content").innerHTML, /Принять дубль/);
  resolvePrevious({plan_sha: plan.plan_sha, candidates: [previous]});
  await new Promise(resolve => setImmediate(resolve));
  assert.match(browser.node("#prod-content").innerHTML, /next\.png/);
  assert.doesNotMatch(browser.node("#prod-content").innerHTML, /previous\.png/);
  assert.deepEqual(browser.writes, []);
});

test("отдельный этап, материал, проба и сборка запускаются одним запросом", async () => {
  for (const data of [{stageId: "audio"}, {item: "ep01/audio/music"},
    {item: "bible/voices/narrator"}, {stageId: "render"}]) {
    const browser = fakePanel();
    await browser.mount();
    const reads = browser.reads.length;
    await browser.click("run", data);
    assert.equal(browser.reads.length, reads);
    assert.equal(browser.dialogOpen(), false);
    assert.deepEqual(browser.writes, [["/api/production/run", {project, mode: "checkpoints", bypass_permission: false,
      episodes: ["ep01"], ...(data.stageId ? {stage: data.stageId} : {item_id: data.item}),
      expected_plans: {ep01: "plan-ep01"}, expected_inputs: {ep01: "inputs-ep01"}, grants: [], limit_usd: 0}]]);
  }
});

test("приёмка нового дубля мешает показать 100% даже при наличии прошлой сборки", () => {
  const {describe} = fakePanel();
  const artifacts = ["bible/idea.md", "bible/season-arc.md", "bible/style-guide.md", "episodes/ep01/script.md"]
    .map(path => ({path, state: "approved", written: true}));
  const overview = {genre: {has_characters: false}, artifacts, episodes: [{id: "ep01",
    next: {kind: "waiting", stage: "production_review"}, final: ["episodes/ep01/final/ep01.mp4"],
    production: {render_current: true}}]};
  const plan = {mode: "stills", shots_plan_exists: true, audio_plan_exists: true, assembly: {status: "ready"},
    units: [{kind: "audio_unit", item_id: "ep01/audio/music", status: "review", required: true, current: true}]};
  const reviewed = describe({overview, episode: "ep01", plan});
  assert.equal(reviewed.focus.id, "audio");
  assert.equal(reviewed.focus.status, "review");
  assert.ok(reviewed.done < reviewed.rows.length);
  assert.equal(reviewed.rows.at(-1).status, "waiting");
  plan.units[0].status = "current";
  overview.episodes[0].next = null;
  const rendered = describe({overview, episode: "ep01", plan});
  assert.equal(rendered.done, rendered.rows.length);
});

test("этап фактчека относится к выбранной серии, а правка источников возвращает согласование", () => {
  const {describe} = fakePanel();
  const artifacts = [
    {path: "research.md", state: "approved", written: true},
    ...["idea", "season-arc", "style-guide"].map(name => ({path: `bible/${name}.md`, state: "approved"})),
    {path: "episodes/ep01/script.md", state: "draft", written: true},
    {path: "episodes/ep02/script.md", state: "approved", written: true},
  ];
  const overview = {artifacts, genre: {requires_research: true, has_characters: false}, next: {kind: "text", stage: "script", episode: "ep02"},
    episodes: [{id: "ep01", next: {kind: "text", stage: "factcheck", episode: "ep01"}, fact_check: {passed: false}},
      {id: "ep02", next: null, fact_check: {passed: true}}]};
  const selected = describe({overview, episode: "ep01"});
  assert.equal(selected.focus.id, "factcheck");
  assert.equal(selected.rows.find(row => row.id === "script").canApprove, false);
  assert.equal(selected.rows.some(row => row.id === "characters"), false);
  artifacts[0].state = "stale_self";
  overview.episodes[0].next = {kind: "text", stage: "research"};
  const changed = describe({overview, episode: "ep01"});
  assert.equal(changed.focus.id, "research");
  assert.equal(changed.focus.status, "review");
});

test("пустой снимок задачи безопасен, а активный прогон показывает стадию другой серии", async () => {
  const browser = fakePanel({overview: {production_run: {run_id: "other", mode: "full", status: "active",
    current_stage: "storyboard_generate", current_episode: "ep02", episodes: ["ep02"]}}});
  await browser.mount();
  assert.doesNotThrow(() => browser.setTask(null));
  assert.match(browser.node("#prod-activity").innerHTML, /В работе · Кадры/);
  assert.match(browser.node("#prod-activity").innerHTML, /data-episode-id="ep02"/);
  assert.match(browser.node("#prod-activity").innerHTML, /data-prod="cancel-run"/);
  assert.doesNotMatch(browser.node("#prod-content").innerHTML, /data-step-state="running"/);
});

test("конвейер предлагает настроить движок и не отмечает ожидающий сценария фактчек ошибкой", async () => {
  const browser = fakePanel({textProblem: "Каталог моделей недоступен: ошибка соединения", overview: {
    genre: {requires_research: true, has_characters: false},
    episodes: [{id: "ep01", next: {kind: "text", stage: "research"}, fact_check: {passed: false}}],
  }});
  await browser.mount();
  const html = browser.node("#prod-content").innerHTML;
  assert.match(html, /data-step-id="research"\s+data-step-state="setup"/);
  assert.match(html, /data-step-id="factcheck"\s+data-step-state="waiting"/);
  assert.match(html, /data-go-tab="models"/);
  assert.doesNotMatch(html, /data-prod="next-text"/);
});

test("фактчек с доступным Codex и недоступным Jev ведёт к настройке ключа", async () => {
  const browser = fakePanel({
    checkProblem: "Задайте TYPESAFE_API_KEY.",
    text: {fact_check: {available: false}, engines: [{name: "codex", available: true}]},
    overview: {
      episodes: [{id: "ep01", next: {kind: "text", stage: "factcheck", episode: "ep01"}, fact_check: {passed: false}}],
      artifacts: [{path: "episodes/ep01/script.md", state: "draft", written: true}],
    },
  });
  await browser.mount();
  assert.match(browser.node("#prod-content").innerHTML, /data-go-tab="keys"[\s\S]*Открыть ключи/);
});

test("сохранённый отменяемый прогон можно закрыть при отсутствии живой задачи", async () => {
  const overview = {production_run: {run_id: "resume-stop", status: "cancel_requested", mode: "full", episodes: ["ep01"]}};
  const browser = fakePanel({overview});
  await browser.mount();
  assert.match(browser.node("#prod-activity").innerHTML, /data-prod="cancel-run"[^>]*>Завершить остановку/);
  await browser.click("cancel-run");
  assert.match(browser.node("dialog").innerHTML, /Завершить остановку/);
  browser.setTask({id: "active", kind: "production", project, status: "running", run_id: "resume-stop"});
  assert.doesNotMatch(browser.node("#prod-activity").innerHTML, /Завершить остановку/);
});

test("двойной клик запускает один прогон, а ошибка видна и позволяет повторить запуск", async () => {
  let reject;
  let requests = 0;
  const browser = fakePanel({overview: {autonomy: "full", next: {kind: "text", stage: "story"}},
    respond() {
      requests++;
      if (requests === 1) return new Promise((resolve, fail) => { reject = fail; });
      return {run: {run_id: "retry", mode: "full", status: "active", episodes: ["ep01"]}};
    }});
  await browser.mount();
  const first = browser.click("run");
  assert.match(browser.node("#prod-activity").innerHTML, /Запускаем · Идея и стиль/);
  await browser.click("run");
  await browser.click("accept-candidate", {item: "ep01/audio/music", take: "blocked"});
  assert.equal(browser.writes.length, 1);
  reject(new Error("Прервано соединение"));
  await first;
  assert.equal(browser.pending.size, 0);
  assert.deepEqual(browser.messages, ["Прервано соединение"]);
  await browser.click("run");
  assert.equal(browser.writes.length, 2);
  assert.match(browser.node("#prod-activity").innerHTML, /В работе/);
});

test("заблокированная и уже заказанная работа не требует нового разрешения", async () => {
  const frames = ["blocked", "queued", "cancel_requested", "running", "ready"].map(status => ({
    item_id: `ep01/storyboard/${status}`, required: true, model: "image", provider: "wavespeed",
    role: "image", execution: "external", status, estimate_usd: 2,
    inputs: [{kind: "text", field: "prompt", text: "Текст"}],
  }));
  const plan = blankPlan("ep01");
  plan.plan.shots_plan_exists = true;
  plan.preview.items = frames;
  const browser = fakePanel({plans: {ep01: plan}, overview: {autonomy: "full"}});
  await browser.mount();
  await browser.click("run-permissions");
  const permissions = browser.node("#prod-run-permissions").innerHTML;
  assert.equal((permissions.match(/Передача для этой операции/g) || []).length, 1);
  assert.match(permissions, /ep01\/storyboard\/ready/);
  assert.doesNotMatch(permissions, /ep01\/storyboard\/(blocked|queued|running)/);
});

test("неизвестный заказ сверяется отдельно от завершённого с оценочным списанием", async () => {
  const attempts = [
    {attempt_id: "lost", status: "unknown", funds_status: "reserved", estimate: 0.3},
    {attempt_id: "done", status: "published", funds_status: "estimated", estimate: 0.4},
  ];
  const browser = fakePanel({history: {takes: [], candidates: [], attempts, selection_revision: 0}});
  await browser.mount();
  await browser.click("history", {item: "ep01/audio/music"});
  const initial = browser.node("dialog").innerHTML;
  assert.match(initial, /data-prod="resolve-retry" data-attempt="lost"/);
  assert.match(initial, /data-prod="resolve-cost" data-attempt="done"/);
  assert.doesNotMatch(initial, /data-prod="resolve-cost" data-attempt="lost"/);
  await browser.click("resolve-retry", {attempt: "lost"});
  assert.match(browser.node("dialog").innerHTML, /Резерв по старой попытке сохраняется/);
  await browser.submit({confirmed: {checked: false}}, [], "resolve");
  assert.equal(browser.writes.length, 0);
  attempts[0].retry_authorized_at = "now";
  await browser.submit({confirmed: {checked: true}}, [], "resolve");
  assert.deepEqual(browser.writes[0], ["/api/production/reconcile", {
    project, episode: "ep01", item_id: "ep01/audio/music", attempt_id: "lost",
    outcome: "allow_retry", acknowledge_duplicate: true,
  }]);
  assert.doesNotMatch(browser.node("dialog").innerHTML, /data-prod="resolve-retry"/);
});

test("история показывает причины пересъёмок, прежнюю и новую версию текста, модели и файла", async () => {
  const item = "ep01/segments/scene";
  const {plan, preview} = blankPlan("ep01");
  plan.units.push({item_id: item, input_sha: "current"});
  function take(id, input_sha, status, text, file) {
    return {take_id: id, attempt_id: `attempt-${id}`, file, input_sha, status, selection_revision: 3,
      input_versions: [
        {field: "prompt", kind: "text", text},
        {field: "start_frame", kind: "take", file, item_id: "ep01/storyboard/hero",
          take_id: `frame-${id}`, sha256: `checksum-${id}`},
        {field: "end_frame", kind: "take", file, item_id: "ep01/storyboard/hero",
          take_id: `frame-${id}`, sha256: `checksum-${id}`},
      ]};
  }
  const chosen = take("chosen", "previous", "done", "Герой ждёт поезд", "take_media/still-a.mp4");
  const candidate = take("candidate", "current", "generated", "Герой смотрит в окно", "take_media/still-b.mp4");
  const archived = take("archived", "old", "rejected", "Герой сидит", "take_media/still-c.mp4");
  const history = {selected: chosen, candidates: [candidate], takes: [chosen, candidate, archived],
    attempts: [
      {attempt_id: chosen.attempt_id, provider: "wangp", model: "model-a", version: "v1", status: "published"},
      {attempt_id: candidate.attempt_id, provider: "wangp", model: "model-b", version: "v2",
        status: "published", reshoot: {reason: "Убрать дрожание камеры"}},
      {attempt_id: archived.attempt_id, status: "published", reshoot: {reason: "Смягчить освещение"}},
    ]};
  const browser = fakePanel({plans: {ep01: {plan, preview}}, history});
  await browser.mount();
  await browser.click("history", {item});
  const html = browser.node("dialog").innerHTML;
  assert.match(html, /Причина пересъёмки<\/b>[^<]*Убрать дрожание камеры/);
  assert.match(html, /Причина пересъёмки<\/b>[^<]*Смягчить освещение/);
  assert.match(html, /Было[^\n]*Герой ждёт поезд/);
  assert.match(html, /Стало[^\n]*Герой смотрит в окно/);
  assert.match(html, /Было[^\n]*model-a[^\n]*v1/);
  assert.match(html, /Стало[^\n]*model-b[^\n]*v2/);
  assert.match(html, /Было[^\n]*still-a\.mp4/);
  assert.match(html, /Стало[^\n]*still-b\.mp4/);
  assert.match(html, /Стартовый кадр[^\n]*Изменился/);
  assert.match(html, /Конечный кадр[^\n]*Изменился/);
});

test("сохраняем версию выбранного движка вместе с профилем", async () => {
  const browser = fakePanel({catalog: {voices: {
    engines: [{id: "engine", version: "v2", available: true, capabilities: {supports_cloning: true}}],
    profiles: [{profile_id: "saved-1", revision: "r1"}],
  }}});
  await browser.mount();
  await browser.click("profile", {key: "narrator"});
  await browser.submit({engine: {value: "voicestudio:engine"}, profile_id: {value: "saved-1"}}, [], "profile");
  assert.deepEqual(browser.writes[0][1].changes, {provider: "voicestudio", engine: "engine",
    profile_id: "saved-1", revision: "r1", engine_version: "v2", supports_direction: false});
});

function speechCatalog() {
  const capabilities = {voices: ["shared", "wan-only"], supports_direction: true};
  return {workers: {wangp: {status: "idle"}}, voices: {
    engines: [{id: "speech", name: "Студия", version: "studio-v", available: true, capabilities: {supports_cloning: true}}],
    profiles: [{profile_id: "shared", name: "Профиль студии", revision: "r1"}, {profile_id: "studio-only"}],
  }, roles: [{role: "audio.tts", wangp_supported: true, current: {model: "speech", provider: "wangp", version: "local-v", capabilities},
    candidates: [{model: "speech", name: "Локальная речь", provider: "wangp", version: "local-v", capabilities,
      local_available: true, availability_status: "available", selectable: true, compatible: true}]}]};
}

test("WanGP выбирается явно и сохраняет точный пресет с версией модели", async () => {
  const browser = fakePanel({catalog: speechCatalog(), edits: {voice_profiles: {narrator: {
    engine: "speech", profile_id: "shared", revision: "r1", sample_text: "Текст пробы",
  }}}});
  await browser.mount();
  await browser.click("profile", {key: "narrator"});
  const html = browser.node("dialog").innerHTML;
  assert.match(html, /value="voicestudio:speech" selected/);
  assert.match(html, /value="wangp:speech">WanGP · Локальная речь/);
  assert.match(html, /value="shared" selected>Профиль студии · shared/);
  assert.doesNotMatch(html, /wan-only/);

  const owner = form({engine: {value: "wangp:speech"}}, [], "profile");
  browser.change({name: "engine", value: "wangp:speech"}, owner);
  const fields = browser.node("[data-voice-fields]").innerHTML;
  assert.match(fields, /<select name="profile_id"[^>]*><option value="" selected>Выберите…/);
  assert.match(fields, /value="shared">shared/);
  assert.match(fields, /value="wan-only">wan-only/);
  assert.doesNotMatch(fields, /studio-only/);

  const engine = {value: "wangp:speech"};
  await browser.submit({engine, profile_id: {value: "studio-only"}}, [], "profile");
  assert.deepEqual(browser.writes, []);
  await browser.submit({engine, profile_id: {value: "shared"}, revision: {value: "другая версия"}}, [], "profile");
  assert.deepEqual(browser.writes, [["/api/production/edit", {project, episode: "ep01", revision: "edits-1", scope: "voice_profile",
    id: "narrator", changes: {provider: "wangp", engine: "speech", profile_id: "shared", revision: "local-v",
      engine_version: "local-v", supports_direction: true, sample_text: "Текст пробы"}}]]);
});

test("ранее сохранённый голос WanGP виден без подтверждённой модели, новый пресет ждёт обновления привязки", async () => {
  const catalog = speechCatalog();
  const tts = catalog.roles[0];
  tts.candidates[0] = {...tts.candidates[0], local_available: false, selectable: false, availability_status: "partial"};
  const saved = {provider: "wangp", engine: "speech", profile_id: "wan-only", revision: "local-v"};
  const browser = fakePanel({catalog, edits: {voice_profiles: {narrator: saved}}});
  await browser.mount();
  await browser.click("profile", {key: "narrator"});
  let html = browser.node("dialog").innerHTML;
  assert.match(html, /value="wangp:speech" selected disabled/);
  assert.match(html, /value="wan-only" selected disabled>wan-only · сохранённая привязка/);
  assert.match(html, /value="voicestudio:speech">VoiceStudio · Студия/);

  const fresh = speechCatalog().roles[0].candidates[0];
  tts.candidates[0] = {...fresh, version: "updated-model"};
  await browser.click("profile", {key: "narrator"});
  html = browser.node("dialog").innerHTML;
  assert.match(html, /Обновите привязку модели озвучки WanGP/);
  assert.match(html, /value="wangp:speech" selected disabled/);
  assert.match(html, /name="revision" value="local-v"[^>]* readonly/);
  assert.deepEqual(browser.writes, []);
});

test("очередь отличает одинаковые ID VoiceStudio и WanGP и не добавляет тот же пресет дважды", async () => {
  const browser = fakePanel({catalog: speechCatalog(), edits: {voice_queue: [{engine: "speech", profile_id: "shared", revision: "r1"}]}});
  await browser.mount();
  await browser.click("queue");
  assert.match(browser.node("dialog").innerHTML, /VoiceStudio · speech/);
  const rows = [{dataset: {index: "0"}}];
  const owner = form({engine: {value: "wangp:speech"}, profile_id: {value: "shared"}}, [], "queue");
  owner.querySelectorAll = selector => selector === "[data-queue-row]" ? rows : [];
  await browser.click("queue-add", {}, owner);
  const inserted = browser.node("[data-queue-rows]");
  assert.match(inserted.innerHTML, /data-index="1".*shared.*WanGP · speech/);
  rows.push({dataset: {index: "1"}});
  await browser.click("queue-add", {}, owner);
  assert.match(browser.node("[data-prod-message]").textContent, /Этот профиль уже в очереди/);
  assert.equal((inserted.innerHTML.match(/data-queue-row/g) || []).length, 1);
});
