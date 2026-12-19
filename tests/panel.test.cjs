// Исполняем обработчики панели без браузера. Все HTTP-запросы остаются в памяти.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function panel({withReferences = false, response} = {}) {
  const events = new Map(), requests = [], elements = new Map();
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      addEventListener(type, cb) { events.set(id + ":" + type, cb); },
      contains() { return false; },
      remove() {}, scrollIntoView() {}, classList: {toggle() {}},
    });
    return elements.get(id);
  }
  const document = Object.assign(element("document"), {
    querySelector: id => id === ".composer .inner" ? null : element(id),
    querySelectorAll: () => [], createElement: element, getElementById: () => null, body: {appendChild() {}},
  });
  const ctx = vm.createContext({
    document, window: element("window"), URLSearchParams, Audio: class {addEventListener() {}},
    setTimeout() {}, clearTimeout() {},
    async fetch(url, params) {
      if (url === "/api/projects") return new Promise(() => {}); // не инициализировать проекты
      const body = params?.headers?.["Content-Type"] === "application/octet-stream" ? params.body : params && JSON.parse(params.body);
      requests.push([url, body]);
      if (response) return {ok: true, json: async () => response(url, body)};
      return {ok: true, json: async () => ({rows: [], problems: [], total: 0,
        task: {status: "running"}})};
    },
  });
  if (withReferences) vm.runInContext(fs.readFileSync(path.join(__dirname, "../web/references.js"), "utf8"), ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8"), ctx);
  const state = vm.runInContext("state", ctx);
  Object.assign(state, {project: "pilot", episode: "ep02", data: {
    autonomy: "checkpoints", next: {stage: "storyboard_generate", kind: "paid",
      episode: "ep01", run: "storyboard"},
  }});
  const click = selector => events.get("document:click")({
    target: {closest: id => id === selector ? {} : null}});
  return {state, requests, element, click, eval: code => vm.runInContext(code, ctx),
    change: (id, value) => events.get("document:change")({target: {id, value}}),
    referenceInput: (event, target) => events.get(`#references-body:${event}`)({target}),
    referenceAction: action => events.get("#references-body:click")({target: {closest: () => ({dataset: {refAction: action}})}}),
    next: () => click("#run-pipeline"),
    confirm: () => events.get("#confirm-run:click")()};
}

test("смета и запуск следующего шага относятся к серии из ответа сервера", async () => {
  const p = panel();
  await p.next();
  assert.equal(p.requests[0][0], "/api/estimate?project=pilot&episode=ep01");
  await p.confirm();
  assert.deepEqual(p.requests[1], ["/api/run",
    {project: "pilot", episode: "ep01", stage: "storyboard"}]);
});

test("автономный запуск доступен, пока в другой серии ждут приёмки референса", () => {
  const p = panel();
  Object.assign(p.state.data, {autonomy: "full", next: null, artifacts: [], models: {},
    genre: {has_characters: true}, budget: {spent: 0, limit: null}, visual_modes: [], languages: [],
    segment_options: [], episodes: [{id: "ep01", awaiting: 1, items: [], duration: {}, final: []},
      {id: "ep02", awaiting: 0, items: [], duration: {}, final: []}]});
  p.eval("renderPipe()");
  const html = p.element("#tab-pipe").innerHTML;
  assert.match(html, /data-stage="characters"/);
  assert.ok(html.includes('id="run-pipeline"'));
});

test("панель сохраняет доли цента в смете", () => {
  const p = panel();
  assert.equal(p.eval("money(0.005)"), "$0.0050");
  assert.equal(p.eval("money(0.29)"), "$0.29");
});

test("обычная кнопка стадии сохраняет серию и проект показанной сметы", async () => {
  const p = panel();
  await p.eval('runStage("audio")');
  p.state.episode = "ep03";
  p.state.project = "other";
  await p.confirm();
  assert.deepEqual(p.requests[1][1], {project: "pilot", episode: "ep02", stage: "audio"});
});

test("монтаж следующей серии использует её номер и не требует сметы", async () => {
  const p = panel();
  p.state.data.next.run = "render";
  await p.next();
  assert.deepEqual(p.requests[0], ["/api/run", {project: "pilot", episode: "ep01", stage: "render"}]);
});

test("единственная модель звука доступна для явного выбора в старом проекте", async () => {
  const p = panel();
  await p.eval(`
    api = async () => ({text: null, roles: [{role: "audio.tts", current: {model: null},
      candidates: [{model: "voice", provider: "wavespeed", selectable: true}]}]});
    renderModels()
  `);
  const html = p.element("#tab-models").innerHTML;
  assert.match(html, /<option value=""[^>]*selected/);
  assert.match(html, /value="voice\|wavespeed"/);
});

test("остаток бюджета учитывает прогноз и расходы по плану", async () => {
  const p = panel();
  p.eval(`
    api = async () => ({episodes: [], total: 3, problems: [],
      budget: {left: 10, limit: 10, spent: 0}, forecast: {
        total: 2, rows: [], assumptions: [], episodes_without_plan: ["ep02"]}});
    confirmAutonomous("pilot");
  `);
  await new Promise(resolve => setImmediate(resolve));
  assert.match(p.element("#veil-body").innerHTML, /останется\s+\$5\.00/);
});

test("текстовая стадия не отправляется без доступного движка", async () => {
  const p = panel();
  p.state.text = {stages: [{id: "script"}], engines: []};
  assert.equal(await p.eval('runTextStage("script", "Сценарий второй серии")'), false);
  assert.deepEqual(p.requests, []);
  assert.match(p.element("#composer-say").innerHTML, /доступный движок/);
});

test("запрос остаётся в композере при ошибке и очищается после запуска", async () => {
  const p = panel();
  p.state.textOverride = {engine: "claude-code"};
  p.state.text = {stages: [{id: "script"}], engines: [{name: "claude-code", available: true}]};
  const prompt = p.element("#prompt");
  prompt.value = "Сценарий второй серии";
  p.eval('const normalApi = api; api = async () => { throw new Error("Сбой сети"); }');
  await p.click("#send");
  assert.equal(prompt.value, "Сценарий второй серии");
  assert.match(p.element("#composer-say").innerHTML, /Сбой сети/);
  p.eval("api = normalApi");
  await p.click("#send");
  assert.equal(prompt.value, "");
  assert.deepEqual(p.requests[0], ["/api/text", {
    project: "pilot", episode: "ep02", stage: "script", request: "Сценарий второй серии",
    engine: "claude-code", model: null,
  }]);
});

test("смена модели обновляет полный заголовок и тариф OpenRouter", async () => {
  const p = panel();
  await p.eval(`
    state.textOverride = {engine: "openrouter"};
    api = async () => ({
      stages: [{id: "script"}], engines: [{name: "openrouter", available: true}],
      models: [{id: "one", label: "Первая модель", input_per_million: 3, output_per_million: 15},
        {id: "two", label: "Вторая модель с полным именем", input_per_million: 0.005, output_per_million: 0}],
    });
    loadText();
  `);
  assert.equal(p.element("#composer-limits").textContent, "За 1 млн токенов · вход $3.00 · выход $15.00");
  await p.change("text-model", "two");
  assert.match(p.element("#composer-ctx").innerHTML, /title="Вторая модель с полным именем"/);
  assert.equal(p.element("#composer-limits").textContent, "За 1 млн токенов · вход $0.0050 · выход $0.00");
});

test("старый выбор OpenRouter не запускает стадию при пустом каталоге", async () => {
  const p = panel();
  p.state.textOverride = {engine: "openrouter", model: "previous"};
  p.state.text = {stages: [{id: "script"}], engines: [{name: "openrouter", available: true}], models: []};
  assert.equal(await p.eval('runTextStage("script", "Сценарий второй серии")'), false);
  assert.deepEqual(p.requests, []);
  assert.match(p.element("#composer-say").innerHTML, /Каталог моделей OpenRouter недоступен/);
});

test("недоступный движок проекта остаётся выбранным, ручной Codex отправляется явно", async () => {
  const p = panel();
  p.state.data.text = {engine: "codex"};
  p.state.data.text_engine_explicit = true;
  const codex = {name: "codex", available: false, reason: "Выполните codex login."};
  p.state.text = {stages: [{id: "script"}], engines: [
    {name: "claude-code", available: true}, codex, {name: "openrouter", available: true},
  ], models: [{id: "model"}]};
  p.eval("renderTextComposer()");
  assert.equal(p.element("#send").disabled, true);
  assert.match(p.element("#composer-limits").textContent, /codex login/);
  assert.equal(await p.eval('runTextStage("script", "Черновик")'), false);
  assert.deepEqual(p.requests, []);

  codex.available = true;
  codex.reason = "";
  p.state.data.text = {engine: "claude-code", model: "sonnet"};
  p.state.textOverride = {engine: "codex"};
  assert.equal(await p.eval('runTextStage("script", "Черновик")'), true);
  assert.deepEqual(p.requests[0], ["/api/text", {
    project: "pilot", episode: "ep02", stage: "script", request: "Черновик",
    engine: "codex", model: null, effort: null,
  }]);
  assert.equal(p.state.textOverride.engine, "codex");
});

test("настройки текстового движка не передают параметры Claude Code в Codex", async () => {
  const p = panel();
  p.state.data.text = {engine: "claude-code", model: "sonnet", effort: "high"};
  p.state.textOverride = {engine: "openrouter", model: "some-model"};
  p.element("#prompt").value = "Черновик сценария";
  await p.eval('loadProject = async () => {}; saveTextChoice({engine: "codex"});');
  assert.deepEqual(p.requests[0], ["/api/models", {project: "pilot", models: {text: {engine: "codex", model: null, effort: null}}}]);
  assert.equal(p.state.data.text.engine, "codex");
  assert.equal(p.state.textOverride, null);
  assert.equal(p.element("#prompt").value, "Черновик сценария");
  const html = p.eval('textModelsBlock({engine: "codex"})');
  assert.match(html, /data-text-engine="claude-code"[\s\S]*data-text-engine="codex"[\s\S]*data-text-engine="openrouter"/);
  assert.doesNotMatch(html, /text-model-choice|text-effort/);
  assert.match(html, /project-codex-model[\s\S]*project-codex-effort/);
});

test("модель OpenRouter в проекте сохраняется по явному выбору и сбрасывается при переходе на Codex", async () => {
  const p = panel();
  p.state.data.text = {engine: "codex"};
  p.state.text = {models: [{id: "provider/model", label: "Модель", input_per_million: 3, output_per_million: 15}]};
  await p.eval('loadProject = async () => {}; saveTextChoice({engine: "openrouter"});');
  const block = () => p.eval("textModelsBlock(state.data.text)");
  assert.match(block(), /<option value="" disabled selected>Выберите модель/);
  assert.match(block(), /<option value="provider\/model">Модель · \$3\.00\/\$15\.00 за млн/);
  assert.deepEqual(p.requests, [["/api/models", {project: "pilot", models: {text: {engine: "openrouter"}}}]]);

  await p.change("text-model-choice", "provider/model");
  assert.deepEqual(p.requests[1], ["/api/models",
    {project: "pilot", models: {text: {engine: "openrouter", model: "provider/model"}}}]);
  p.state.text.models = [];
  assert.match(block(), /<option value="provider\/model" selected disabled>provider\/model/);
  assert.match(block(), /Каталог моделей OpenRouter недоступен/);
  assert.equal(p.state.data.text.model, "provider/model");
  assert.equal(p.requests.length, 2);

  await p.eval('saveTextChoice({engine: "codex"})');
  assert.deepEqual(p.requests[2], ["/api/models", {project: "pilot", models: {text: {engine: "codex", model: null, effort: null}}}]);
  assert.doesNotMatch(block(), /text-model-choice/);
});

const codexModels = [
  {id: "codex-pro", label: "Codex Pro", efforts: ["medium", "high", "xhigh"], default_effort: "medium"},
  {id: "codex-fast", label: "Codex Fast", efforts: ["low", "medium"], default_effort: "low"},
];

test("ручной Codex наследует проект и отправляет явный сброс параметров CLI", async () => {
  const p = panel();
  p.state.data.text = {engine: "codex", model: "codex-pro", effort: "xhigh"};
  p.state.text = {stages: [{id: "script"}], engines: [{name: "codex", available: true}], codex_models: codexModels};
  await p.eval('runTextStage("script", "")');
  assert.deepEqual(p.requests[0][1], {project: "pilot", episode: "ep02", stage: "script", request: "",
    engine: "codex", model: "codex-pro", effort: "xhigh"});

  await p.change("text-codex-model", "codex-fast");
  const controls = p.element("#composer-ctx").innerHTML;
  assert.match(controls, /<option value="codex-fast" selected>/);
  assert.match(controls, /По умолчанию · Низкое/);
  assert.doesNotMatch(controls, /<option value="xhigh"/);
  await p.eval('runTextStage("script", "")');
  assert.deepEqual(p.requests[1][1], {project: "pilot", episode: "ep02", stage: "script", request: "",
    engine: "codex", model: "codex-fast", effort: null, codex_override: true});

  await p.change("text-codex-model", "");
  await p.eval('runTextStage("script", "")');
  assert.deepEqual(p.requests[2][1], {project: "pilot", episode: "ep02", stage: "script", request: "",
    engine: "codex", model: null, effort: null, codex_override: true});
  assert.equal(p.state.data.text.model, "codex-pro");
});

test("Codex сохраняет неизвестную модель и даёт выбрать модель и усилие при пустом каталоге", async () => {
  const p = panel();
  p.state.data.text = {engine: "codex", model: "custom-model", effort: "new-effort"};
  p.state.text = {engines: [{name: "codex", available: true}], codex_models: codexModels};
  const block = () => p.eval("textModelsBlock(state.data.text)");
  assert.match(block(), /<option value="custom-model" selected>/);
  assert.match(block(), /<option value="new-effort" selected disabled>/);
  p.state.text.codex_models = [];
  assert.match(block(), /id="project-codex-model" value="custom-model"/);
  await p.eval("loadProject = async () => {}");
  await p.change("project-codex-model", " manual-model ");
  assert.deepEqual(p.requests[0][1].models.text, {engine: "codex", model: "manual-model", effort: null});
  await p.change("project-codex-effort", "high");
  assert.deepEqual(p.requests[1][1].models.text, {engine: "codex", model: "manual-model", effort: "high"});
});

test("автовыбор использует Codex без закрепления и учитывает параметры старого брифа", () => {
  const p = panel();
  p.state.data.text_engine_explicit = false;
  p.state.data.text = {engine: "claude-code"};
  p.state.text = {engines: [{name: "claude-code", available: false}, {name: "codex", available: true}]};
  assert.equal(p.eval("textSelection().engine"), "codex");
  assert.match(p.eval("textModelsBlock(state.data.text)"), /Выбор по доступности · Codex/);
  assert.doesNotMatch(p.eval("textModelsBlock(state.data.text)"), /aria-pressed="true"/);
  p.state.data.text.model = "sonnet";
  assert.equal(p.eval("textSelection().engine"), "claude-code");
});

test("проверка фактов использует Codex и Jev при недоступном движке проекта", async () => {
  const p = panel();
  p.state.data.text = {engine: "openrouter", model: "custom/model", effort: "high"};
  p.state.data.text_engine_explicit = true;
  p.state.text = {
    stages: [{id: "factcheck", label: "Проверка фактов"}, {id: "script", label: "Сценарий"}],
    engines: [{name: "codex", available: true}, {name: "openrouter", available: false, reason: "Требуется ключ."}],
    models: [{id: "custom/model"}],
    fact_check: {available: false, reason: "Задайте TYPESAFE_API_KEY."},
  };
  assert.equal(await p.eval('runTextStage("factcheck", "")'), false);
  assert.match(p.element("#composer-say").innerHTML, /TYPESAFE_API_KEY/);
  assert.deepEqual(p.requests, []);

  p.state.text.fact_check = {available: true};
  p.element("#prompt").value = "Проверь факты в сценарии";
  p.eval("renderTextComposer()");
  assert.match(p.element("#text-stages").innerHTML, /data-text="script" disabled/);
  assert.doesNotMatch(p.element("#text-stages").innerHTML, /data-text="factcheck" disabled/);
  assert.equal(p.element("#send").disabled, false);
  assert.equal(p.element("#composer-factcheck").hidden, false);
  assert.match(p.element("#composer-factcheck").textContent, /Codex \+ Jev.*отрывки.*TypeSafe.*лимиты/);
  assert.equal(await p.eval('runTextStage("factcheck", "")'), true);
  assert.deepEqual(p.requests[0], ["/api/text", {project: "pilot", episode: "ep02", stage: "factcheck",
    request: "", engine: "codex"}]);
  assert.equal(p.state.data.text.engine, "openrouter");
});

test("ручной сброс модели и усилия Codex действует на фактчек", async () => {
  const p = panel();
  p.state.data.text = {engine: "codex", model: "configured-codex", effort: "high"};
  p.state.data.text_engine_explicit = true;
  p.state.text = {fact_check: {available: true}, stages: [{id: "factcheck", label: "Проверка фактов"}],
    engines: [{name: "codex", available: true}]};
  await p.change("text-codex-model", "");
  await p.change("text-codex-effort", "");

  assert.equal(await p.eval('runTextStage("factcheck", "")'), true);
  assert.deepEqual(p.requests[0][1], {project: "pilot", episode: "ep02", stage: "factcheck", request: "",
    engine: "codex", model: null, effort: null, codex_override: true});
});

const nextTurn = () => new Promise(resolve => setImmediate(resolve));
const referenceFile = name => ({name, kind: "image", width: 640, height: 360, duration_sec: null,
  frames: [{path: `references/abc/${name}`, at_sec: null}]});

test("добавление файлов сохраняет порядок и проект при смене открытого проекта", async () => {
  let release;
  const firstUpload = new Promise(resolve => { release = resolve; });
  const first = {id: "draft", revision: 1, prompt: "", episode: null, instructions: "", enabled: false,
    files: [referenceFile("first.jpg")]};
  const second = {...first, revision: 2, files: [...first.files, referenceFile("second.jpg")]};
  const p = panel({withReferences: true, response(url) {
    if (url === "/api/task") return {task: null};
    if (url.startsWith("/api/references?")) return {references: []};
    return url.includes("name=first.jpg") ? firstUpload : {reference: second};
  }});
  p.eval("FactoryReferences.open()");
  await nextTurn();
  p.referenceInput("input", {id: "references-prompt", value: "Палитра из первого кадра"});
  p.referenceInput("change", {id: "references-files", files: [
    {name: "first.jpg", size: 400}, {name: "second.jpg", size: 600}, {name: "unsupported.txt", size: 100},
  ]});
  await nextTurn();
  p.eval('selectProject("other"); FactoryReferences.open();');
  await nextTurn();
  release({reference: first});
  await nextTurn();
  assert.deepEqual(p.requests.map(([url]) => url).filter(url => url.includes("/upload")), [
    "/api/references/upload?project=pilot&name=first.jpg",
    "/api/references/upload?project=pilot&name=second.jpg&id=draft&revision=1",
  ]);
  assert.doesNotMatch(p.element("#references-body").innerHTML, /first\.jpg|Палитра из первого кадра/);
  assert.equal(p.element("#references-count").textContent, "0");
  assert.equal(p.requests.some(([url]) => url === "/api/references"), false);
});

test("OpenRouter требует подтверждённый визуальный ввод, а Codex разрешает неизвестную возможность", async () => {
  const reference = {id: "draft", revision: 1, prompt: "", episode: null, instructions: "", enabled: false,
    files: [referenceFile("source.jpg")]};
  const p = panel({withReferences: true, response(url) {
    if (url === "/api/task") return {task: null};
    if (url.startsWith("/api/references?")) return {references: [reference]};
    return {task: {kind: "references", id: "local-job", project: "pilot", reference_id: "draft", status: "running"}};
  }});
  p.state.text = {engines: [{name: "openrouter", available: true}, {name: "codex", available: true}],
    models: [{id: "unknown-modalities", supports_images: null}], codex_models: [
      {id: "maybe-vision", label: "Codex", supports_images: null, efforts: ["medium"]},
    ]};
  p.state.textOverride = {engine: "openrouter"};
  p.eval("FactoryReferences.open()");
  await nextTurn();
  assert.match(p.element("#references-body").innerHTML, /Выберите в OpenRouter модель с поддержкой изображений/);
  p.referenceAction("analyze");
  assert.equal(p.requests.some(([url]) => url === "/api/references"), false);

  p.state.textOverride = {engine: "codex", model: "maybe-vision", effort: "medium", codexOverride: true};
  p.eval("FactoryReferences.sync()");
  p.referenceAction("analyze");
  await nextTurn();
  assert.deepEqual(p.requests.find(([url]) => url === "/api/references")[1], {
    project: "pilot", id: "draft", revision: 1, action: "analyze", prompt: "", episode: null,
    engine: "codex", model: "maybe-vision", effort: "medium", codex_override: true,
  });
});
