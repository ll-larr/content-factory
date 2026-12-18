// Исполняем обработчики панели без браузера. Все HTTP-запросы остаются в памяти.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function panel() {
  const events = new Map(), requests = [], elements = new Map();
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      addEventListener(type, cb) { events.set(id + ":" + type, cb); },
      remove() {}, classList: {toggle() {}},
    });
    return elements.get(id);
  }
  const document = Object.assign(element("document"), {
    querySelector: id => id === ".composer .inner" ? null : element(id),
    querySelectorAll: () => [], createElement: element, body: {appendChild() {}},
  });
  const ctx = vm.createContext({
    document, window: element("window"), Audio: class {addEventListener() {}},
    setTimeout() {}, clearTimeout() {},
    async fetch(url, params) {
      if (url === "/api/projects") return new Promise(() => {}); // не инициализировать проекты
      requests.push([url, params && JSON.parse(params.body)]);
      return {ok: true, json: async () => ({rows: [], problems: [], total: 0,
        task: {status: "running"}})};
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8"), ctx);
  const state = vm.runInContext("state", ctx);
  Object.assign(state, {project: "pilot", episode: "ep02", data: {
    autonomy: "checkpoints", next: {stage: "storyboard_generate", kind: "paid",
      episode: "ep01", run: "storyboard"},
  }});
  return {state, requests, element, eval: code => vm.runInContext(code, ctx),
    next: () => events.get("document:click")({
      target: {closest: id => id === "#run-pipeline" ? {} : null}}),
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
