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

function blankPlan(episode) {
  return {
    plan: {units: [], problems: [], plan_sha: `plan-${episode}`, shots_plan_exists: false, audio_plan_exists: false,
      assembly: {status: "blocked", problems: ["Нет согласованного плана"]}},
    preview: {items: [], problems: [], plan_sha: `plan-${episode}`, approval_sha: `inputs-${episode}`,
      budget: {spent: 1.5, estimated: 0.1, reserved: 0.2, left: 3.2}},
  };
}

function fakePanel({plans, edits = {}, overview = {}, history, catalog, worker, textStarted = true, checkProblem = "", textProblem = "",
    task = null, text = {}, respond, timeline, fullscreenObserver} = {}) {
  const elements = new Map(), handlers = new Map(), reads = [], writes = [], messages = [];
  const timers = new Map();
  let nextTimer = 0;
  const veil = {hidden: true};
  const node = (id) => {
    if (!elements.has(id)) elements.set(id, {innerHTML: "", classList: {toggle() {}}});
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
    URLSearchParams, veil, veilBody: node("veil"), window: {FactoryTimeline: timeline},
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
    document, fullscreenChanged: () => handlers.get("fullscreenchange")?.(),
    setTask: task => scope.trackTask(task),
    describe: args => vm.runInContext("FactoryWorkflow", scope).describe(args),
    submit: (fields, episodes = [], kind = "launch") => handlers.get("submit")({
      target: {closest: () => form(fields, episodes, kind)}, preventDefault() {}, submitter: {},
    }),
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
  assert.match(html, /data-status="idle">Готов к работе/);
  assert.match(html, /Версия 13\.141/);
  assert.match(html, /Проверьте или установите веса в WanGP и нажмите «Обновить список»/);
  assert.match(html, /value="saved" selected disabled/);
  assert.doesNotMatch(html, /Запустите WanGP/);
  assert.equal(browser.timers.size, 0);
  assert.deepEqual(browser.writes, []);
});

test("подсказка про веса WanGP учитывает готовность процесса и доступность фактических моделей", async () => {
  const incompatible = {...missingWanGP, model: "incompatible", local_available: true, reason: "Допустимые длительности [5, 10]"};
  const ready = {...missingWanGP, model: "ready", local_available: true, selectable: true, reason: ""};
  const cases = [wangpCatalog("idle"), wangpCatalog("idle", [fallbackWanGP]), wangpCatalog("idle", [incompatible]),
    wangpCatalog("idle", [missingWanGP, incompatible]), wangpCatalog("idle", [missingWanGP, ready]),
    wangpCatalog("busy", [missingWanGP])];
  let catalog;
  const browser = fakePanel({catalog: () => catalog});
  await browser.mount();
  for (catalog of cases) {
    await browser.tab("models");
    assert.doesNotMatch(browser.node("#tab-models").innerHTML, /Проверьте или установите веса/, JSON.stringify(catalog));
  }
});

test("проверка WanGP возобновляется на вкладке и завершается одним обновлением каталога", async () => {
  let status = "starting";
  let finishProbe;
  const browser = fakePanel({catalog: () => wangpCatalog(status), worker: operation => {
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
  assert.doesNotMatch(root.innerHTML, /Проверьте или установите веса/);
  assert.deepEqual(browser.writes, []);
});

test("конвейер выбирает шаг показанной серии, настройки открываются отдельно", async () => {
  const browser = fakePanel({overview: {
    next: {kind: "text", run: "script", episode: "ep02"},
    episodes: [{id: "ep01", duration: {target_sec: 40}, next: {kind: "text", run: "story"}}, {id: "ep02"}],
    languages: [{code: "ru", label: "Русский"}], language: "ru",
  }});
  await browser.mount();
  assert.match(browser.node("#prod-content").innerHTML, /Подготовить идею и стиль/);
  assert.doesNotMatch(browser.node("#tab-pipe").innerHTML, /id="run-pipeline"/);
  assert.match(browser.node("#prod-project-header").innerHTML, /id="delete-project"/);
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

test("полный запуск сообщает об отсутствии Jev только для серий, которым нужна проверка", async () => {
  const browser = fakePanel({checkProblem: "Задайте TYPESAFE_API_KEY.", overview: {
    autonomy: "full", episodes: [{id: "ep01", fact_check: {passed: true}},
      {id: "ep02", fact_check: {passed: false}}],
  }});
  await browser.mount();
  await browser.panel.launch({mode: "full"});
  assert.doesNotMatch(browser.node("#prod-quote").innerHTML, /TYPESAFE_API_KEY/);
  assert.doesNotMatch(browser.node("#prod-quote").innerHTML, /type="submit"[^>]+disabled/);

  await browser.click("estimate-episodes", {}, form({}, ["ep01", "ep02"]));
  assert.match(browser.node("#prod-quote").innerHTML, /Codex \+ Jev/);
  assert.match(browser.node("#prod-quote").innerHTML, /TYPESAFE_API_KEY/);
  assert.match(browser.node("#prod-quote").innerHTML, /type="submit"[^>]+disabled/);
  await browser.submit({}, ["ep01", "ep02"]);
  assert.deepEqual(browser.writes, []);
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

test("полный прогон без планов заранее предлагает только настроенные внешние пары и поля", async () => {
  const browser = fakePanel({overview: {autonomy: "full", bypass_permission: true, visual_mode: "video",
    models: {image: {provider: "wangp", model: "image-local"}, audio: {
      tts: {provider: "voicestudio", model: "engine-local"},
      music: {provider: "wavespeed", model: "music-a"}, lipsync: {provider: "runware", model: "lip-b"},
    }}}});
  await browser.mount();
  await browser.panel.launch({mode: "full"});
  const quote = browser.node("#prod-quote").innerHTML;
  assert.match(browser.node("dialog").innerHTML, /Первый|Первые образы, голоса/);
  assert.match(quote, /Будущая передача/);
  assert.match(quote, /music-a/);
  assert.match(quote, /lip-b/);
  assert.doesNotMatch(quote, /image-local|engine-local/);
  assert.doesNotMatch(quote, /name="grant-\d+"[^>]* checked/);
  assert.match(quote, /заново проверит состав входов и цену/);
  assert.match(quote, /остаток \$3\.20/);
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

test("запуск по умолчанию локальный даже при ненулевом введённом лимите", async () => {
  const browser = fakePanel({overview: {autonomy: "full"}});
  await browser.mount();
  await browser.panel.launch({mode: "full"});
  await browser.submit({limit_usd: {value: "5"}}, ["ep02"]);
  assert.equal(browser.writes.length, 0);
  assert.match(browser.node("[data-prod-message]").textContent, /Пересчитайте смету/);
  await browser.submit({limit_usd: {value: "5"}}, ["ep01"]);
  assert.deepEqual(browser.writes[0][1].grants, []);
  assert.equal(browser.writes[0][1].limit_usd, 0);
  assert.deepEqual(browser.writes[0][1].expected_inputs, {ep01: "inputs-ep01"});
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
  await browser.panel.launch({mode: "full"});
  await browser.click("estimate-episodes", {}, form({}, ["ep01", "ep02"]));
  const quote = browser.node("#prod-quote").innerHTML;
  assert.match(quote, /Общий материал учтён в смете ep01/);
  assert.match(quote, /Внешние работы · известная оценка \$0\.24/);
  assert.match(quote, /Операций с неизвестной ценой · 1/);
  assert.match(quote, /Без оплаты внешнему API/);
  assert.match(quote, /2 с · Реплик · 1/);
});

test("этапная смета разрешает только выбранный заказ и проверенную версию входов", async () => {
  const plan = blankPlan("ep01");
  const item = {item_id: "ep01/audio/music", kind: "audio_unit", role: "music", status: "ready", required: true,
    execution: "external", provider: "wavespeed", model: "music", estimate_usd: 0.25,
    inputs: [{kind: "text", field: "prompt", text: "Медленная музыка"}]};
  plan.preview.items = [item, {...item, item_id: "ep01/audio/other"}];
  const browser = fakePanel({plans: {ep01: plan}});
  await browser.mount();
  await browser.panel.launch({mode: "checkpoints", item_id: item.item_id});
  const quote = browser.node("#prod-quote").innerHTML;
  assert.match(quote, /Подсказка/);
  assert.match(quote, /Медленная музыка/);
  assert.doesNotMatch(quote, /ep01\/audio\/other/);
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

test("смена набора серий отзывает старую смету до получения нового ответа", async () => {
  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  const plans = {ep02: () => delayed};
  const browser = fakePanel({plans, overview: {autonomy: "full"}});
  await browser.mount();
  await browser.panel.launch({mode: "full"});
  const slower = browser.click("estimate-episodes", {}, form({}, ["ep02"]));
  await browser.submit({}, ["ep02"]);
  assert.equal(browser.writes.length, 0);

  await browser.click("estimate-episodes", {}, form({}, ["ep01"]));
  release(blankPlan("ep02"));
  await slower;
  assert.doesNotMatch(browser.node("#prod-quote").innerHTML, /Серия ep02/);
  await browser.submit({}, ["ep01"]);
  assert.deepEqual(browser.writes[0][1].episodes, ["ep01"]);
});

test("смета другой версии плана не открывает запуск", async () => {
  const plan = blankPlan("ep01");
  plan.preview.plan_sha = "from-a-different-read";
  const browser = fakePanel({plans: {ep01: plan}, overview: {autonomy: "full"}});
  await browser.mount();
  await browser.click("estimate", {modeId: "full"});
  assert.match(browser.node("[data-prod-message]").textContent, /план.*изменил|верси.*плана/i);
  await browser.submit({}, ["ep01"]);
  assert.equal(browser.writes.length, 0);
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

test("смета Авто отражает положение byPass permission и отделена от общей сметы", async () => {
  for (const bypass of [true, false]) {
    const overview = {autonomy: "full", bypass_permission: bypass,
      next: {kind: "text", stage: "story"}};
    const browser = fakePanel({overview});
    await browser.mount();
    assert.match(browser.node("#prod-content").innerHTML, /Смета и запуск/);
    await browser.click("estimate", {viewOnly: ""});
    assert.match(browser.node("dialog").innerHTML, /Смета · Авто/);
    assert.doesNotMatch(browser.node("#prod-quote").innerHTML, /Подтвердить запуск/);
    await browser.submit({}, ["ep01"]);
    assert.equal(browser.writes.length, 0);

    await browser.click("estimate");
    const text = browser.node("dialog").innerHTML;
    assert.match(text, bypass ? /byPass permission включён/ : /byPass permission выключен/);
    await browser.submit({}, ["ep01"]);
    assert.equal(browser.writes[0][1].mode, "full");
    assert.equal(browser.writes[0][1].bypass_permission, bypass);
    assert.deepEqual(browser.writes[0][1].grants, []);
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

test("повторный submit и приёмка блокируются с момента нажатия, ошибка позволяет повторить запуск", async () => {
  let reject;
  let requests = 0;
  const browser = fakePanel({overview: {autonomy: "full", next: {kind: "text", stage: "story"}},
    respond() {
      requests++;
      if (requests === 1) return new Promise((resolve, fail) => { reject = fail; });
      return {run: {run_id: "retry", mode: "full", status: "active", episodes: ["ep01"]}};
    }});
  await browser.mount();
  await browser.click("estimate");
  const first = browser.submit({}, ["ep01"]);
  assert.match(browser.node("#prod-activity").innerHTML, /Запускаем · Идея и стиль/);
  await browser.submit({}, ["ep01"]);
  await browser.click("accept-candidate", {item: "ep01/audio/music", take: "blocked"});
  assert.equal(browser.writes.length, 1);
  reject(new Error("Прервано соединение"));
  await first;
  assert.equal(browser.pending.size, 0);
  assert.match(browser.node("[data-prod-message]").textContent, /Прервано соединение/);
  await browser.submit({}, ["ep01"]);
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
  await browser.panel.launch({mode: "full"});
  const quote = browser.node("#prod-quote").innerHTML;
  assert.equal((quote.match(/Передача для этой операции/g) || []).length, 1);
  assert.match(quote, /известная оценка \$2\.00/);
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
  await browser.submit({engine: {value: "engine"}, profile_id: {value: "saved-1"}}, [], "profile");
  assert.deepEqual(browser.writes[0][1].changes, {provider: "voicestudio", engine: "engine",
    profile_id: "saved-1", revision: "r1", engine_version: "v2", supports_direction: false});
});
