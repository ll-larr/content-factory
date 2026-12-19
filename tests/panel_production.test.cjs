// Проверяем переходы панели и точные тела запросов без сервера и исполнителей.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../web/production.js"), "utf8");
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

function fakePanel({plans, edits = {}, overview = {}, history, catalog, textStarted = true, checkProblem = ""} = {}) {
  const elements = new Map(), handlers = new Map(), reads = [], writes = [], messages = [];
  const veil = {hidden: true};
  const node = (id) => {
    if (!elements.has(id)) elements.set(id, {innerHTML: "", classList: {toggle() {}}});
    return elements.get(id);
  };
  const scope = vm.createContext({
    document: {
      body: {classList: {add() {}, remove() {}}},
      addEventListener(type, cb) { handlers.set(type, cb); },
    },
    URLSearchParams, veil, veilBody: node("veil"),
    clearTimeout() {}, setTimeout() {},
    state: {project, episode: "ep01", tab: "pipe", text: {}},
    $: node, $$: (selector, root) => root?.querySelectorAll?.(selector) || [],
    esc: (value) => String(value ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"})[c]),
    money: (value) => `$${Number(value).toFixed(2)}`,
    openDialog(html) { veil.hidden = false; node("dialog").innerHTML = html; },
    closeDialog() { veil.hidden = true; },
    toast(message) { messages.push(message); },
    renderTask() {}, fitComposer() {}, factCheckBlock() { return '<div id="factcheck"></div>'; },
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
      if (pathname.endsWith("/catalog")) return catalog;
      if (pathname.endsWith("/run")) return {run: null};
      throw new Error(`Unexpected GET ${route}`);
    },
    async post(route, payload) {
      writes.push([route, json(payload)]);
      return {run: {run_id: "run-1", status: "active", mode: payload.mode, episodes: payload.episodes}};
    },
    async runTextStage(stage, request, episode) {
      writes.push(["text-runner", {stage, request, episode}]);
      return textStarted;
    },
  });
  vm.runInContext(source, scope);
  const panel = vm.runInContext("FactoryProduction", scope);
  return {
    panel, node, reads, writes, messages,
    mount: () => panel.mount(project, "ep01", {theme: project, autonomy: "checkpoints", genre: {captions: "shorts_only"},
      episodes: [{id: "ep01", duration: {target_sec: 40}}, {id: "ep02"}], fps: 24, resolution: "720p",
      segment_seconds: 4, models: {}, ...overview}),
    submit: (fields, episodes = [], kind = "launch") => handlers.get("submit")({
      target: {closest: () => form(fields, episodes, kind)}, preventDefault() {}, submitter: {},
    }),
    click: (action, data = {}, owner = null) => handlers.get("click")({
      target: {closest: () => ({dataset: {prod: action, ...data}, closest: () => owner})},
      stopImmediatePropagation() {},
    }),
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

test("пустой проект показывает текстовый шаг и настройки версии 2", async () => {
  const browser = fakePanel({overview: {
    next: {kind: "text", run: "story", episode: "ep02"},
    languages: [{code: "ru", label: "Русский"}], language: "ru",
  }});
  await browser.mount();
  assert.match(browser.node("#tab-pipe").innerHTML, /Разработать основу проекта/);
  assert.match(browser.node("#tab-pipe").innerHTML, /id="factcheck"/);
  assert.doesNotMatch(browser.node("#tab-pipe").innerHTML, /id="run-pipeline"/);
  const plan = browser.node("#prod-content").innerHTML;
  assert.match(plan, /name="language"/);
  assert.match(plan, /name="episode_duration_sec" value="40"/);
  assert.match(plan, /data-bypass hidden/);
  assert.match(plan, /id="delete-project"/);
  browser.node("#prompt").value = " Тема сцены ";
  await browser.click("next-text");
  assert.deepEqual(browser.writes, [["text-runner", {stage: "story", request: "Тема сцены", episode: "ep02"}]]);
  assert.equal(browser.node("#prompt").value, "");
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
  await failed.click("next-text");
  assert.equal(failed.node("#prompt").value, " Уточнение к сценарию ");

  let markStarted;
  const textStarted = new Promise(resolve => { markStarted = resolve; });
  const pending = fakePanel({overview, textStarted});
  await pending.mount();
  const prompt = pending.node("#prompt");
  prompt.value = "Первый текст";
  const click = pending.click("next-text");
  prompt.value = "Следующее уточнение";
  markStarted(true);
  await click;
  assert.equal(prompt.value, "Следующее уточнение");
});

test("план показывает готовность и миниатюры принятых материалов без загрузки отрезков", async () => {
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
      status: "current", current: true, required: false, selected: {file: portraitFile}},
  ];
  const browser = fakePanel({plans: {ep01: {plan, preview}}, edits: {characters: {porter: {name: "Проводник"}}}});
  await browser.mount();

  const html = browser.node("#prod-content").innerHTML;
  const frameUrl = browser.panel.mediaUrl(project, frameFile);
  const portraitUrl = browser.panel.mediaUrl(project, portraitFile);
  assert.match(html, /<progress value="2" max="2"/);
  assert.equal(html.split(`src="${frameUrl}"`).length - 1, 2, "Кадр виден сам по себе и в строке отрезка");
  assert.ok(html.includes(`src="${portraitUrl}"`));
  assert.match(html, /loading="lazy"/);
  assert.match(html, /Проводник/);
  assert.match(html, /data-prod="history" data-item="ep01\/segments\/arrival"/);
  assert.doesNotMatch(html, /<(?:audio|video)\b|arrival\.mp4/);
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
