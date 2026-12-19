/* Пульт проектов формата 2. Сервер определяет очередь, актуальность и расходы. */
"use strict";

const FactoryProduction = (() => {
  const sections = {plan: "План", scenes: "Раскадровка и звук", cast: "Персонажи и голоса", builds: "Сборки"};
  const titles = {portrait: "Портрет", image: "Кадр", video: "Отрезок", tts: "Реплика",
    music: "Музыка", sfx: "Эффект", foley: "Фоли", lipsync: "Липсинк", voice_sample: "Проба голоса"};
  const stages = {characters: "Референсы", storyboard: "Кадры", segments: "Отрезки",
    audio: "Звук", foley: "Фоли", lipsync: "Липсинк", render: "Монтаж"};
  const sectionIcons = {plan: "layout-list", scenes: "clapperboard", cast: "users-round", builds: "layers"};
  const stageIcons = {characters: "user-round", storyboard: "image", segments: "film",
    audio: "audio-lines", foley: "volume-2", lipsync: "mic", render: "layers"};
  const artifactTitles = {"idea.md": "Идея", "season-arc.md": "Арка сезона", "style-guide.md": "Стиль проекта",
    "script.md": "Сценарий", "shots.json": "Раскадровка", "audio.json": "Звуковой план"};
  const textSteps = {pitch: "Подготовить варианты идеи", research: "Собрать источники", story: "Разработать основу проекта",
    script: "Написать сценарий", characters: "Описать персонажей", storyboard: "Написать раскадровку",
    audio_plan: "Подготовить план звука", factcheck: "Проверить факты"};
  const phases = {loading_model: "Загрузка модели", encoding_text: "Подготовка текста", inference: "Генерация",
    decoding: "Декодирование", downloading_output: "Подготовка файла", preflight: "Проверка входов",
    ready: "Файл готов", synthesis: "Синтез речи", copy: "Копирование"};
  const statuses = {current: "Актуален", ready: "Готово к запуску", waiting: "Ждёт входов", blocked: "Заблокировано",
    review: "Ждёт приёмки", running: "Выполняется", unknown: "Результат неизвестен", active: "В работе",
    stopped: "Остановлено", cancelled: "Отменено", cancel_requested: "Запрошена отмена", cancelling: "Отменяется",
    completed: "Завершено", done: "Принят", generated: "Кандидат", accepted_with_notes: "Принят с замечаниями",
    failed: "Ошибка", rejected: "Отклонён", queued: "В очереди", copy_failed: "Требуется повторить копирование",
    idle: "Готов к работе", busy: "Выполняет задание", starting: "Запускается", stopping: "Останавливается",
    unavailable: "Недоступен", creating: "В подготовке", paused: "Приостановлен", submitted: "Отправлено",
    approved: "Утверждено", draft: "Черновик", stale_self: "После правки", stale_deps: "Входы изменились",
    published: "Файл получен"};
  const sounds = {
    project: ["MP4", "Только дорожки проекта"],
    original: ["Оригинал из видео", "Только встроенный звук видео"],
    background: ["Оригинал как фон + MP4", "Звук видео вместе с голосами проекта"],
  };
  const syncs = {none: "Без синхронизации", lipsync: "Липсинк готового MP4", audio_driven: "Создание видео по записи"};
  const cameras = {"": "Как в раскадровке", static: "Неподвижная камера", push_in: "Плавный наезд",
    pan: "Панорама", orbit: "Облёт", parallax: "Параллакс"};
  const replaceable = {music: "Музыка", sfx: "Эффекты", ambience: "Подложка", foley: "Фоли"};
  const transferTitles = {text: "Текст и подсказка", start_frame: "Стартовый кадр", end_frame: "Конечный кадр",
    refs: "Референсы", video: "Готовое видео", audio: "Запись звука"};
  const inputTitles = {...transferTitles, text: "Произносимый текст", input: "Произносимый текст", prompt: "Подсказка",
    negative_prompt: "Нежелательные детали", instructions: "Ремарка", ...titles};
  const requestTitles = {prompt: inputTitles.prompt, text: inputTitles.text, input: inputTitles.input,
    negative_prompt: inputTitles.negative_prompt, instructions: inputTitles.instructions,
    resolution: "Разрешение", aspect_ratio: "Пропорции кадра", fps: "Кадров в секунду",
    num_frames: "Число кадров", duration: "Длительность, с", audio_offset: "Смещение речи, с"};
  const futureRoles = [
    {key: "image", role: "portrait", plan: "shots", fields: ["text", "refs"]},
    {key: "image", role: "image", plan: "shots", fields: ["text", "refs"]},
    {key: "video", role: "video", plan: "shots", fields: ["text", "start_frame", "end_frame", "refs", "audio"]},
    {key: "audio.tts", role: "tts", plan: "audio", fields: ["text"]},
    {key: "audio.music", role: "music", plan: "audio", fields: ["text"]},
    {key: "audio.sfx", role: "sfx", plan: "audio", fields: ["text"]},
    {key: "audio.foley", role: "foley", plan: "audio", fields: ["text", "video"]},
    {key: "audio.lipsync", role: "lipsync", plan: "audio", fields: ["video", "audio"]},
  ];
  const localProviders = new Set(["wangp", "voicestudio"]);
  const providers = {wangp: "WanGP", voicestudio: "VoiceStudio", wavespeed: "WaveSpeed", runware: "Runware", openrouter: "OpenRouter"};
  const activeRun = new Set(["active", "cancelling", "cancel_requested"]);
  const pendingLaunches = new Set();
  const pendingButtons = new WeakSet();
  const stageAliases = {storyboard_generate: "storyboard", characters_generate: "characters"};
  let context = null;
  let section = "plan";
  let poll;
  let dialogData = null;
  let dialogRequest = 0;

  const list = (value) => Array.isArray(value) ? value : [];
  const statusText = (value) => statuses[value] || value || "—";
  const providerName = (value) => providers[value] || value || "—";
  const short = (value) => String(value || "").slice(0, 12);
  const unitTitle = (unit) => unit.kind === "character_ref" ? titles.portrait : titles[unit.kind] || titles[unit.role] || "Материал";
  const byId = (id, values) => list(values).find((row) => row.id === id);
  const numberFormat = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 2});
  const seconds = (value) => Number.isFinite(value) ? `${numberFormat.format(value)} с` : "";
  const icon = (name, size = 18) => typeof window === "undefined" ? "" : window.cfIcon?.(name, size) || "";
  const value = (form, name) => form.elements.namedItem(name)?.value ?? "";
  const enabled = (form, name) => !!form.elements.namedItem(name)?.checked;
  const optionalNumber = (form, name) => value(form, name) === "" ? null : Number(value(form, name));
  const labels = (choices) => Object.entries(choices).map(([id, label]) => ({id, label}));
  const option = (id, label, selected, disabled = false) =>
    `<option value="${esc(id)}"${String(id) === String(selected ?? "") ? " selected" : ""}${disabled ? " disabled" : ""}>${esc(label)}</option>`;
  const select = (name, label, choices, current, more = "") =>
    `<label class="fld"><span>${esc(label)}</span><select name="${esc(name)}" ${more}>${choices.map(row =>
      option(row.id, row.label, current, row.disabled)).join("")}</select></label>`;
  const field = (name, label, current, attrs = "") =>
    `<label class="fld"><span>${esc(label)}</span><input name="${esc(name)}" value="${esc(current)}" ${attrs}></label>`;
  const textarea = (name, label, current, attrs = "") =>
    `<label class="fld"><span>${esc(label)}</span><textarea rows="3" name="${esc(name)}" ${attrs}>${esc(current)}</textarea></label>`;
  const check = (name, label, selected, attrs = "") =>
    `<label class="prod-check"><input type="checkbox" name="${esc(name)}" ${selected ? "checked" : ""} ${attrs}><span>${esc(label)}</span></label>`;
  const btn = (action, label, attributes = "", classes = "sm", glyph = "") =>
    `<button type="button" class="btn ${classes}" data-prod="${action}" ${attributes}>${glyph
      ? `${icon(glyph, 16)}<span>${esc(label)}</span>` : esc(label)}</button>`;
  const submit = (label = "Сохранить") => `<button type="submit" class="btn primary">${esc(label)}</button>`;
  const errors = (values, tone = "error") => list(values).length
    ? `<ul class="prod-errors" data-tone="${tone}">${values.map(problem => `<li>${esc(problem)}</li>`).join("")}</ul>` : "";
  const empty = (message) => `<p class="empty">${esc(message)}</p>`;
  const disclosure = (label, glyph = "") => `<summary class="prod-disclosure">${glyph ? icon(glyph, 18) : ""}<span>${esc(label)}</span>${icon("chevron-down", 16)}</summary>`;
  const emptyState = (glyph, title, description = "") => `<div class="prod-empty"${glyph === "circle-alert" ? ' data-tone="error"' : ""}>
    <span class="prod-empty-icon">${icon(glyph, 24)}</span><div><h3>${esc(title)}</h3>
    ${description ? `<p>${esc(description)}</p>` : ""}</div></div>`;
  const badge = (value) => `<span class="prod-status" data-status="${esc(value)}">${esc(statusText(value))}</span>`;
  const active = (ctx) => context === ctx && state.project === ctx.project && state.episode === ctx.episode;
  const activeDialog = (data) => data && data === dialogData && active(data.ctx) && !veil.hidden;
  const running = (ctx) => pendingLaunches.has(ctx.project) || activeRun.has(ctx.run?.status);
  const route = (action, args) => `/api/production/${action}?${new URLSearchParams(args)}`;
  const get = (ctx, action, args = {}) => api(route(action, {project: ctx.project, episode: ctx.episode, ...args}));
  const send = (ctx, action, args = {}) => post(`/api/production/${action}`, {project: ctx.project, episode: ctx.episode, ...args});

  function mediaUrl(project, file) {
    if (typeof file !== "string") return null;
    const parts = file.split("/");
    if (!parts.every(part => part && part !== "." && part !== ".." && !/[\\:]/.test(part))) return null;
    return `/media/${encodeURIComponent(project)}/${parts.map(encodeURIComponent).join("/")}`;
  }

  function player(project, file, label, {revision = "", portrait = false} = {}) {
    const path = mediaUrl(project, file);
    if (!path) return "";
    const url = revision ? `${path}?v=${encodeURIComponent(revision)}` : path;
    const ext = file.split(".").pop().toLowerCase();
    if (["wav", "mp3", "m4a", "aac"].includes(ext))
      return `<audio controls preload="none" src="${esc(url)}" aria-label="${esc(label)}"></audio>`;
    const format = portrait ? " data-portrait" : "";
    if (["mp4", "webm"].includes(ext))
      return `<video${format} controls playsinline preload="none" src="${esc(url)}" aria-label="${esc(label)}"></video>`;
    return `<img${format} loading="lazy" decoding="async" src="${esc(url)}" alt="${esc(label)}">`;
  }

  function navigation() {
    return `<nav class="prod-nav" aria-label="Разделы производства">${Object.entries(sections).map(([id, title]) =>
      btn("section", title, `data-section="${id}" aria-pressed="${section === id}"`, "ghost", sectionIcons[id])).join("")}</nav>`;
  }

  function unmount() {
    clearTimeout(poll);
    dialogRequest++;
    dialogData = null;
    context = null;
    section = "plan";
    document.body.classList.remove("production-body");
  }

  function showMessage(message, bad = false, selector = "[data-prod-message]") {
    const box = $(selector, veilBody);
    if (!box || veil.hidden) { toast(message, bad); return; }
    box.textContent = message;
    box.classList.toggle("err", bad);
    box.hidden = !message;
    if (bad) box.scrollIntoView?.({block: "nearest"});
  }

  function dialog(ctx, title, lead, messageBody, more = {}, wide = false) {
    dialogRequest++;
    dialogData = {ctx, ...more};
    openDialog(`<div class="prod-dialog">
      <h3>${esc(title)}</h3>${lead ? `<p class="lead">${esc(lead)}</p>` : ""}
      <div id="prod-dialog-body">${messageBody}</div>
      <p data-prod-message role="status" class="prod-message" hidden></p></div>`, wide, true);
  }

  function runStatus(ctx) {
    const run = ctx.run;
    if (!run) return "";
    const entries = list(run.reservations);
    const scope = list(run.episodes).join(", ");
    return `<section class="prod-run" aria-label="Текущий прогон">
      <div class="prod-section-head">
        <div class="prod-line"><span class="prod-stage-icon">${icon("workflow", 17)}</span>
          <h3>${run.mode === "full" ? "Полный прогон" : "Производственный шаг"}</h3>
          ${badge(run.status)}${scope ? `<small>${esc(scope)}</small>` : ""}</div>
        <div class="prod-actions">${btn("check-run", "Обновить статус", "", "sm", "refresh-cw")}
          ${activeRun.has(run.status) ? btn("cancel-run", "Остановить прогон", "", "sm danger") : ""}</div>
      </div>
      ${run.reason ? `<p>${esc(run.reason)}</p>` : ""}
      <p class="muted">Учтено ${money(run.budget?.spent || 0)} · Зарезервировано ${money(run.budget?.reserved || 0)}
        · По оценке ${money(run.budget?.estimated || 0)} · Лимит ${money(run.limit_usd || 0)}</p>
      ${entries.length ? `<ul class="prod-run-items">${entries.map(item => {
        const unit = list(ctx.plan?.units).find(unit => unit.item_id === item.item_id);
        const title = unit ? materialInfo(ctx, unit).title : item.item_id;
        return `<li>
        <div><b title="${esc(item.item_id)}">${esc(title)}</b><span>${esc(providerName(item.provider))} · ${esc(item.model)}</span></div>
        <div>${badge(item.provider_status || item.status)} ${esc(phases[item.phase] || item.phase || "")}
        ${Number.isFinite(item.progress) ? `<progress max="100" value="${esc(item.progress)}" aria-label="${esc(title)}">${esc(item.progress)}%</progress>` : ""}</div>
        ${["unknown", "copy_failed", "queued", "running", "cancel_requested", "submitted"].includes(item.status) ||
          item.funds_status === "estimated" ?
          btn("attempt", "Сверить попытку", `data-item="${esc(item.item_id)}" data-episode-id="${esc(item.episode)}"`) : ""}
        </li>`;
      }).join("")}</ul>` : ""}
      </section>`;
  }

  function displayRun(ctx) {
    if (!active(ctx)) return;
    const root = $("#prod-run");
    if (root) root.innerHTML = runStatus(ctx);
    $$('button[data-prod="estimate"]:not([data-view-only])').forEach(button => { button.disabled = !!running(ctx); });
  }

  async function checkRun(ctx, manual = false) {
    clearTimeout(poll);
    if (!active(ctx)) return;
    const request = ctx.runRequest = {};
    try {
      const previous = ctx.run;
      const {run} = await get(ctx, "run", ctx.run?.run_id ? {run_id: ctx.run.run_id} : {});
      if (!active(ctx) || request !== ctx.runRequest) return;
      ctx.run = run;
      displayRun(ctx);
      if (run && activeRun.has(run.status)) poll = setTimeout(() => checkRun(ctx), 2000);
      else if (previous && activeRun.has(previous.status)) await loadSection(ctx);
    } catch (error) {
      if (!active(ctx) || request !== ctx.runRequest) return;
      if (manual) toast(error.message, true);
      else poll = setTimeout(() => checkRun(ctx), 4000);
    }
  }

  function artwork(ctx) {
    const rows = list(ctx.overview.artifacts).filter(row => row.written &&
      (!row.path.startsWith("episodes/") || row.path.startsWith(`episodes/${ctx.episode}/`)));
    if (!rows.length) return "";
    return `<details class="prod-case" id="prod-artifacts">${disclosure("Сценарные материалы", "file-text")}
      <ul class="prod-artifacts">${rows.map(row => {
        const name = row.path.split("/").at(-1);
        return `<li>${btn("artifact", artifactTitles[name] || name, `data-file="${esc(row.path)}"`, "sm ghost")}
        ${badge(row.state)}${["draft", "stale_self", "stale_deps"].includes(row.state)
          ? `<button type="button" class="btn sm" data-approve="${esc(row.path)}">Утвердить</button>` : ""}</li>`;
      }).join("")}</ul></details>`;
  }

  function mount(project, episode, overview) {
    clearTimeout(poll);
    document.body.classList.add("production-body");
    if (!episode) { context = null; $("#tab-pipe").innerHTML = empty("Создайте серию, чтобы открыть производство"); return; }
    const audio = context?.project === project && context.episode === episode ? context.audioPreview : null;
    const ctx = {project, episode, overview, run: overview.production_run, plan: null, preview: null, edits: null,
      builds: null, catalog: null, audioPreview: audio, errors: {}};
    context = ctx;
    const next = overview.next;
    const step = next?.run || next?.stage;
    const text = next?.kind === "text";
    const full = overview.autonomy === "full";
    const episodeData = byId(episode, overview.episodes);
    const nextEpisode = next?.episode || episode;
    const checkNext = text && step === "factcheck";
    const checkProblem = checkNext ? factCheckActionProblem(nextEpisode) : "";
    const nextStatuses = byId(nextEpisode, overview.episodes)?.production?.statuses || {};
    const reviewItem = next?.stage === "production_review" ?
      Object.entries(nextStatuses).find(([, status]) => status === "review")?.[0] : "";
    const pending = list(overview.awaiting_text).some(row => !row.path.startsWith("episodes/") || row.path.startsWith(`episodes/${episode}/`));
    const nextTextAttrs = checkNext ? `data-fc-episode="${esc(nextEpisode)}" data-fc-status="fc-next-status"
      aria-describedby="fc-next-detail fc-next-status" ${checkProblem ? "disabled" : ""}` : "";
    const nextAction = text ? btn("next-text", textSteps[step] || next.label, nextTextAttrs, "primary", "arrow-right")
      : next?.kind === "paid" ? btn("estimate", `Смета · ${stages[step] || next.label}`,
        `data-stage-id="${esc(step)}" data-episode-id="${esc(nextEpisode)}"`, full ? "" : "primary", "arrow-right")
      : reviewItem ? btn("history", "Открыть приёмку", `data-item="${esc(reviewItem)}" data-episode-id="${esc(nextEpisode)}"`,
        "primary", "circle-check")
      : pending ? btn("show-artifacts", "К утверждению текстов", "", "primary", "file-text") : "";
    const format = [overview.genre?.label, overview.format_label || overview.aspect].filter(Boolean).join(" · ");
    const duration = episodeData?.duration;
    const time = duration?.planned_sec != null ? `${duration.exact ? "План" : "По плану от"} ${seconds(duration.planned_sec)}`
      : duration?.target_sec ? `Цель ${seconds(duration.target_sec)}` : "";
    const visualMode = {stills: "Кадры под озвучку", video: "Видеоотрезки"}[overview.visual_mode];
    const otherEpisode = next?.episode && next.episode !== episode ? `Следующий шаг · ${next.episode}` : "";
    const contextLine = otherEpisode || (!reviewItem && (next?.kind === "waiting" || next?.kind === "unknown") ? next.label : "");
    $("#tab-pipe").innerHTML = `<div class="production">
      <header class="prod-hero">
        <div class="prod-project">
          ${format ? `<p class="prod-project-format">${esc(format)}</p>` : ""}
          <h1>${esc(overview.theme || project)}</h1>
          <ul class="prod-project-facts" aria-label="Сведения о серии">
            <li>${icon("clapperboard", 15)}<span>Серия ${esc(episode)}</span></li>
            ${time ? `<li>${icon("clock-3", 15)}<span>${esc(time)}</span></li>` : ""}
            ${visualMode ? `<li><span>${esc(visualMode)}</span></li>` : ""}
          </ul>
        </div>
        <div class="prod-hero-tools">
          ${contextLine ? `<p class="prod-hero-context">${esc(contextLine)}</p>` : ""}
          <div class="prod-actions">${nextAction}
            ${full ? btn("estimate", "Смета полного прогона", 'data-mode-id="full"', nextAction ? "" : "primary", "list-ordered") : ""}
            <button type="button" class="btn ghost prod-refresh" data-prod="refresh" title="Обновить план" aria-label="Обновить план">
              ${icon("refresh-cw", 18) || "↻"}</button></div>
          ${checkNext ? `<p class="prod-hero-context" id="fc-next-detail">${FACT_CHECK_NOTICE}</p>
            <p class="prod-hero-context err" id="fc-next-status"${checkProblem ? "" : " hidden"}>${esc(checkProblem)}</p>` : ""}
        </div>
      </header>
      <div id="prod-navigation">${navigation()}</div>
      <div id="task-box"></div><div id="prod-run">${runStatus(ctx)}</div>
      <div id="prod-content" aria-live="polite">${empty("Загружаем план серии…")}</div>
      ${factCheckBlock(episodeData)}${artwork(ctx)}</div>`;
    renderTask();
    fitComposer();
    const tab = $('.tab[data-tab="pipe"]');
    const tabLabel = tab?.querySelector?.("[data-tab-label]");
    if (tabLabel) tabLabel.textContent = "Конвейер";
    if (ctx.run && activeRun.has(ctx.run.status)) poll = setTimeout(() => checkRun(ctx), 1000);
    displayRun(ctx);
    return loadSection(ctx);
  }

  async function loadSection(ctx) {
    const request = ctx.sectionRequest = {};
    const requests = {
      plan: get(ctx, "plan").then(data => {
        if (ctx.sectionRequest === request) { ctx.plan = data.plan; ctx.preview = data.preview; }
      }),
      edits: get(ctx, "edits").then(data => { if (ctx.sectionRequest === request) ctx.edits = data; }),
      builds: get(ctx, "builds").then(data => { if (ctx.sectionRequest === request) ctx.builds = data.builds; }),
    };
    await Promise.all(Object.entries(requests).map(async ([name, promise]) => {
      try { await promise; if (ctx.sectionRequest === request) delete ctx.errors[name]; }
      catch (error) { if (ctx.sectionRequest === request) ctx.errors[name] = error.message; }
    }));
    if (ctx.sectionRequest !== request || !active(ctx)) return;
    if (ctx.audioPreview && ctx.audioPreview.assemblySha !== ctx.plan?.assembly?.input_sha) ctx.audioPreview = null;
    renderSection(ctx);
    displayRun(ctx);
  }

  function stageFor(unit) {
    return {character_ref: "characters", frame: "storyboard", segment: "segments", lipsync: "lipsync",
      foley: "foley", audio_unit: "audio", voice_sample: "audio"}[unit.kind] || "audio";
  }

  function imageUrl(project, file) {
    return typeof file === "string" && /\.(avif|gif|jpe?g|png|webp)$/i.test(file) ? mediaUrl(project, file) : null;
  }

  function thumbnail(project, file, glyph, label = "", portrait = false) {
    const url = imageUrl(project, file);
    return `<div class="prod-thumb"${portrait ? " data-portrait" : ""}>${url
      ? `<img loading="lazy" decoding="async" src="${esc(url)}" alt="${esc(label)}">`
      : icon(glyph, 23)}</div>`;
  }

  function startFrame(unit, units) {
    const frame = units.get(list(unit?.media_dependencies?.start_frame)[0]);
    return frame?.current ? frame.selected?.file : unit?.params?.start_frame;
  }

  function materialInfo(ctx, unit) {
    const {id, kind, n, params = {}} = unit;
    const characterId = unit.character_id || unit.speaker_id || unit.item_id.split("/").at(-1);
    const char = ctx.edits?.characters?.[characterId];
    const frame = kind === "frame";
    const segment = kind === "segment";
    const shot = frame ? byId(id, ctx.edits?.frames) : segment ? byId(id, ctx.edits?.segments) : null;
    const voice = unit.role === "tts" ? byId(id, ctx.edits?.voice_lines) : null;
    const scene = segment ? byId(id, ctx.plan?.segments) : null;
    const person = voice?.speaker_id || unit.speaker_id;
    const baseTitle = unitTitle(unit);
    const title = kind === "character_ref" && char?.name ? char.name
      : (frame || segment) && (n ?? shot?.n) != null ? `${baseTitle} ${n ?? shot.n}`
      : person ? `${baseTitle} · ${speakerName(ctx, person)}` : baseTitle;
    const description = (kind === "character_ref" && char?.appearance) || shot?.prompt || voice?.text ||
      params.input || params.text || params.prompt || "";
    const duration = seconds(unit.current ? unit.selected?.properties?.duration_s ?? scene?.duration ?? params.duration
      : scene?.duration ?? params.duration);
    const camera = cameras[scene?.camera?.id || shot?.camera?.id];
    return {title, description, duration, camera};
  }

  function unitCard(ctx, unit, units) {
    const item = esc(unit.item_id);
    const stage = stageFor(unit);
    const {title, description, duration, camera} = materialInfo(ctx, unit);
    const visual = unit.kind === "segment" ? startFrame(unit, units)
      : unit.current ? unit.selected?.file : "";
    const portrait = ctx.overview.aspect === "9:16" && ["frame", "segment", "lipsync"].includes(unit.kind);
    const detailsLabel = list(unit.problems).length ? "Причины и детали"
      : list(unit.warnings).length ? "Замечания и детали" : "Детали";
    const facts = [duration, camera, unit.current && unit.status !== "current" ? "Прежний дубль актуален" : "",
      unit.required === false ? "Вне сборки" : ""].filter(Boolean).join(" · ");
    const review = unit.status === "review";
    const ready = unit.status === "ready" && unit.required;
    const external = ready && unit.provider && !localProviders.has(unit.provider);
    const blocker = ["blocked", "unknown"].includes(unit.status) ? list(unit.problems)[0] : "";
    return `<article class="prod-unit prod-plan-unit">
      ${thumbnail(ctx.project, visual, stageIcons[stage], unit.kind === "segment" ? "Стартовый кадр" : "", portrait)}
      <div class="prod-unit-info">
        <div class="prod-line"><h4>${esc(title)}</h4>${badge(unit.status)}</div>
        ${description ? `<p class="prod-excerpt">${esc(description)}</p>` : ""}
        ${facts ? `<p class="prod-unit-facts">${esc(facts)}</p>` : ""}
        ${external ? `<p class="prod-unit-facts">Внешний сервис · ${esc(providerName(unit.provider))} · требуется разрешение</p>` : ""}
        ${blocker ? `<p class="prod-excerpt prod-unit-blocker">${esc(blocker)}</p>` : ""}
        <details class="prod-unit-details">${disclosure(detailsLabel)}
          ${description ? `<p class="prod-unit-fulltext">${esc(description)}</p>` : ""}
          <p>${esc(unit.model ? `${providerName(unit.provider)} · ${unit.model}` : "Исполнитель не выбран")}
            ${unit.selected ? ` · дубль <span class="mono" title="${esc(unit.selected.take_id)}">${esc(short(unit.selected.take_id))}</span>` : ""}</p>
          <small class="mono">${item}</small>
          ${errors(unit.problems)}${errors(unit.warnings, "warning")}
        </details>
      </div>
      <div class="prod-actions prod-unit-actions">
        ${btn("history", review ? "Открыть приёмку" : "Дубли", `data-item="${item}"`, review ? "sm" : "sm ghost", "history")}
        ${ready ? btn("estimate", "Проверить и запустить", `data-item="${item}"`, "sm primary") : ""}
      </div></article>`;
  }

  function migrationConflicts(ctx) {
    const conflicts = Object.entries(ctx.edits?.migration_conflicts || {});
    if (!conflicts.length) return "";
    return `<section class="prod-stage"><h3>Соответствие материалов прежнего проекта</h3>
      <p>Откройте прежний файл и выберите постоянный ID из текущего плана.</p>
      ${conflicts.map(([item, choices]) => `<div class="prod-unit"><div>
        <b>${esc(item)}</b><p>${esc(list(choices).join(" · "))}</p></div>
        ${btn("history", "Сверить файл", `data-item="${esc(item)}"`)}</div>`).join("")}</section>`;
  }

  function planPage(ctx) {
    if (!ctx.plan) return `${ctx.errors.plan ? emptyState("circle-alert", "План серии недоступен", ctx.errors.plan)
      : empty("Загружаем план серии…")}${settingsForm(ctx)}`;
    const units = list(ctx.plan.units);
    const unitsById = new Map(units.map(unit => [unit.item_id, unit]));
    const grouped = new Map();
    for (const unit of units) {
      const stage = stageFor(unit);
      if (!grouped.has(stage)) grouped.set(stage, []);
      grouped.get(stage).push(unit);
    }
    const required = units.filter(unit => unit.required);
    const available = required.filter(unit => unit.current).length;
    const ready = required.filter(unit => unit.status === "ready").length;
    const review = required.filter(unit => unit.status === "review").length;
    const assembly = ctx.plan.assembly;
    const byStage = Object.entries(stages).map(([id, title]) => {
      const group = grouped.get(id) || [];
      const render = id === "render";
      const allowed = render ? assembly?.status === "ready"
        : group.some(unit => unit.status === "ready" && unit.required);
      if (!group.length && !render) return "";
      const found = group.filter(unit => unit.current).length;
      return `<section class="prod-stage prod-plan-stage" aria-label="${title}">
        <div class="prod-section-head"><div class="prod-line"><span class="prod-stage-icon">${icon(stageIcons[id], 17)}</span>
          <h3>${title}</h3>${render ? badge(assembly?.status) : ""}</div>
          ${group.length ? `<small>${found} из ${group.length} актуальны</small>` : ""}
          ${allowed ? btn("estimate", render ? "Проверить и собрать" : "Смета стадии", `data-stage-id="${id}"`) : ""}
        </div>
        ${group.map(unit => unitCard(ctx, unit, unitsById)).join("")}
        ${render ? errors(assembly?.problems) : ""}</section>`;
    }).join("");
    const stats = required.length ? `<div class="prod-overview">
      <div class="prod-overview-main"><div class="prod-line"><h3>Готовность серии</h3>
        <span><b>${available}</b> из ${required.length} актуальны</span></div>
        <progress value="${available}" max="${required.length}" aria-label="Готовность серии">${available} из ${required.length}</progress></div>
      <div class="prod-metric"><span class="prod-stage-icon">${icon("play", 18)}</span><div><b>${ready}</b><span>К запуску</span></div></div>
      <div class="prod-metric"><span class="prod-stage-icon prod-stage-icon-wait">${icon("circle-check", 18)}</span><div><b>${review}</b><span>К приёмке</span></div></div>
      </div>` : "";
    const missingShots = ctx.plan.shots_plan_exists === false;
    const missingAudio = ctx.plan.audio_plan_exists === false;
    const guidance = missingShots || missingAudio ? emptyState("clapperboard",
      missingShots ? "Подготовьте раскадровку" : "Подготовьте звуковой план",
      missingShots && missingAudio ? "После утверждения раскадровки и звукового плана здесь появятся задания на кадры, отрезки и звук."
        : missingShots ? "После утверждения раскадровки здесь появятся задания на кадры и отрезки."
          : "После утверждения звукового плана здесь появятся реплики и другие звуковые дорожки.") : "";
    const gaps = list(ctx.plan.problems);
    const problems = guidance && !units.length && (gaps.length || list(assembly?.problems).length)
      ? `<details class="prod-case prod-plan-problems">${disclosure("Что нужно для сборки")}${errors(gaps)}${errors(assembly?.problems)}</details>`
      : errors(gaps);
    return `<section class="prod-section prod-plan">
      <div class="prod-section-head prod-page-head"><h2>План серии</h2></div>
      ${stats}${guidance}${problems}${migrationConflicts(ctx)}
      ${units.length || !guidance ? `<div class="prod-plan-stages">${byStage}</div>` : ""}
      ${settingsForm(ctx)}</section>`;
  }

  function renderSection(ctx) {
    const root = $("#prod-content");
    if (!root || !active(ctx)) return;
    root.innerHTML = ({plan: planPage, scenes: scenesPage, cast: castPage, builds: buildsPage}[section])(ctx);
    displayVoices(ctx);
    if (section === "scenes") previewStatus(ctx);
  }

  function settingsForm(ctx) {
    const overview = ctx.overview;
    const episode = byId(ctx.episode, overview.episodes);
    const seconds = list(overview.segment_options);
    return `<details class="prod-case prod-settings-panel">${disclosure("Настройки производства", "settings-2")}
      <form data-prod-form="settings" class="prod-settings">
        <div class="prod-grid">
        ${select("language", "Язык контента", list(overview.languages).map(language => ({id: language.code, label: language.label})), overview.language)}
        ${select("autonomy", "Режим работы", labels({checkpoints: "По шагам", full: "Полный прогон"}), overview.autonomy)}
        ${select("visual_mode", "Видеоряд", list(overview.visual_modes).map(mode =>
          ({id: mode, label: mode === "stills" ? "Кадры под озвучку" : "Видеоотрезки"})), overview.visual_mode)}
        ${field("resolution", "Размер", overview.resolution, 'placeholder="1280x720" required')}
        ${field("fps", "Кадров в секунду", overview.fps, 'type="number" min="0.01" step="any"')}
        ${field("num_frames", "Число кадров", overview.num_frames, 'type="number" min="1" step="1"')}
        ${field("episode_duration_sec", "Целевая длительность серии, с", episode?.duration?.target_sec, 'type="number" min="1" step="1"')}
        ${seconds.length ? select("segment_seconds", "Длительность отрезка, с", seconds.map(n => ({id: n, label: n})), overview.segment_seconds)
          : field("segment_seconds", "Длительность отрезка, с", overview.segment_seconds, 'type="number" min="1" step="1" required')}
        ${field("budget_usd", "Бюджет проекта, USD", overview.budget?.limit, 'type="number" min="0" step="0.0001"')}
        </div>
        <div class="prod-bypass" data-bypass${overview.autonomy === "full" ? "" : " hidden"}>
          <label class="prod-check prod-switch"><input type="checkbox" name="bypass_permission" ${overview.bypass_permission ? "checked" : ""}>
            <span>Автоматическая приёмка</span></label>
          <p>Действует в полном прогоне в пределах согласованных разрешений и лимита.</p>
        </div>
        <div class="prod-actions">${submit("Сохранить настройки")}
          <button type="button" class="btn sm danger ghost" id="delete-project">Удалить проект</button></div>
      </form></details>`;
  }

  function estimateItems(plan, scope) {
    const units = new Map(list(plan.plan?.units).map(unit => [unit.item_id, unit]));
    const stage = stageAliases[scope.stage] || scope.stage;
    return list(plan.preview?.items).filter(item => item.required &&
      (!scope.item_id || item.item_id === scope.item_id) &&
      (!stage || (stage === "render" ? list(plan.plan.assembly?.deps).includes(item.item_id)
        : stageFor(units.get(item.item_id) || item) === stage)));
  }

  function grantFields(item, unit) {
    const keys = new Set();
    for (const input of list(item.inputs)) keys.add(input.kind === "text" ? "text" : input.field);
    for (const key of Object.keys(unit?.params || {})) {
      if (["prompt", "text", "input", "instructions", "negative_prompt"].includes(key)) keys.add("text");
      else if (transferTitles[key] && (list(unit.params[key]).length ||
        typeof unit.params[key] === "string" || list(unit.media_dependencies?.[key]).length)) keys.add(key);
    }
    return [...keys].filter(key => transferTitles[key]);
  }

  function launchPayload(ctx, scope, estimates, approvals = [], limit = null) {
    const episodes = Object.keys(estimates);
    const plans = Object.fromEntries(episodes.map(ep => [ep, estimates[ep].preview.plan_sha]));
    const inputs = Object.fromEntries(episodes.map(ep => [ep, estimates[ep].preview.approval_sha]));
    const grants = approvals.map(({episode, item, fields, future}) => ({provider: item.provider, model: item.model,
      roles: [item.role], episodes: [episode], ...(future ? {} : {item_ids: [item.item_id]}), inputs: [...fields]}));
    return {project: ctx.project, episodes, ...scope, expected_plans: plans, expected_inputs: inputs,
      grants, limit_usd: grants.length ? limit : 0};
  }

  function futureOptions(overview, episode, plan) {
    return futureRoles.flatMap(({key, role, plan: kind, fields}) => {
      if (plan[`${kind}_plan_exists`] !== false && plan.shots_plan_exists !== false) return [];
      if (role === "portrait" && overview.genre?.has_characters === false) return [];
      if (["video", "lipsync", "foley"].includes(role) && overview.visual_mode === "stills") return [];
      if (role === "lipsync" && overview.genre?.lipsync === false) return [];
      const pair = key.startsWith("audio.") ? overview.models?.audio?.[key.split(".")[1]] : overview.models?.[key];
      if (!pair?.provider || !pair.model || localProviders.has(pair.provider)) return [];
      return [{episode, item: {provider: pair.provider, model: pair.model, role}, fields, future: true}];
    });
  }

  function quoteSummary(rows) {
    const shared = new Map();
    const summary = {external: 0, unknown: 0, waiting: 0, local: 0, frames: 0, lines: 0, seconds: 0};
    for (const row of rows) {
      const {item, episode, unit} = row;
      if (row.reuse || !["ready", "waiting"].includes(item.status)) continue;
      if (item.item_id.startsWith("bible/")) {
        const key = JSON.stringify([item.item_id, item.input_sha, item.provider, item.model]);
        if (shared.has(key)) { row.sharedWith = shared.get(key); continue; }
        shared.set(key, episode);
      }
      if (item.execution === "external") {
        if (item.status === "waiting") summary.waiting++;
        else if (Number.isFinite(item.estimate_usd)) summary.external += item.estimate_usd;
        if (!Number.isFinite(item.estimate_usd) && item.model && item.provider) summary.unknown++;
      }
      if (item.execution === "local" && item.status === "ready") {
        summary.local++;
        if (["frame", "character_ref"].includes(item.kind)) summary.frames++;
        else if (item.role === "tts") summary.lines++;
        if (Number.isFinite(item.duration_s)) summary.seconds += item.duration_s;
        else if (Number.isFinite(unit?.params?.duration)) summary.seconds += unit.params.duration;
      }
    }
    return summary;
  }

  function quoteInputs(inputs) {
    return inputs.length ? `<ul class="prod-inputs">${inputs.map(input => `<li>
      <b>${esc(inputTitles[input.field] || input.field)}</b><span>${esc(input.text || input.file)}</span>
      ${input.sha256 ? `<small class="mono" title="${esc(input.sha256)}">${input.take_id
        ? `Дубль ${esc(short(input.take_id))} · ` : ""}SHA-256 ${esc(short(input.sha256))}</small>` : ""}</li>`).join("")}</ul>` : "";
  }

  function quotePermission(approvals, approval) {
    const index = approvals.push(approval) - 1;
    const {item, fields, future} = approval;
    const label = `Разрешить · ${unitTitle(item)} · ${providerName(item.provider)} · ${item.model}`;
    return `<fieldset class="prod-grant"><legend>${future ? "Будущая передача" : "Передача для этой операции"}</legend>
      ${check(`grant-${index}`, label, false, "data-grant")}
      <div data-grant-fields hidden>${fields.map(key => check(`transfer-${index}-${key}`, transferTitles[key], false)).join("")}</div>
      </fieldset>`;
  }

  function quoteItem(row, approvals, scope) {
    const {episode, item, unit, reuse, sharedWith} = row;
    const grant = !reuse && item.execution === "external" && item.model && item.provider &&
      (item.status === "ready" && Number.isFinite(item.estimate_usd) && !list(item.problems).length ||
       item.status === "waiting" && scope.mode === "full" && !list(unit?.generation_problems).length);
    const cost = reuse ? "Используется принятый дубль" : item.execution === "local" ? "Локально"
      : Number.isFinite(item.estimate_usd) ? money(item.estimate_usd)
        : item.execution === "external" && item.model ? "Цена неизвестна" : "";
    const inputs = reuse && unit?.selected ? [{field: item.role, file: unit.selected.file, sha256: unit.selected.sha256,
      take_id: unit.selected.take_id}] : list(item.inputs);
    const number = unit?.n ?? item.n;
    return `<details class="prod-quote-item" ${scope.item_id || grant ? "open" : ""}>
      <summary class="prod-disclosure">${icon(stageIcons[stageFor(unit || item)], 17)}
        <b>${esc(unitTitle(unit || item))}${number != null ? ` ${esc(number)}` : ""}</b>${badge(item.status)}
        ${cost ? `<small class="prod-quote-price">${esc(cost)}</small>` : ""}${icon("chevron-down", 16)}</summary>
      <p>${esc(providerName(item.provider))} · ${esc(item.model || "Исполнитель не выбран")}
      ${item.version ? ` · ${esc(item.version)}` : ""}</p>
      <small class="mono">${esc(item.item_id)}</small>
      ${sharedWith ? `<p>Общий материал учтён в смете ${esc(sharedWith)}</p>` : ""}
      ${reuse && (item.reuse_reason || unit?.reuse_reason) ? `<p>${esc(item.reuse_reason || unit.reuse_reason)}</p>` : ""}
      ${errors(item.problems)}${errors(unit?.warnings, "warning")}${quoteInputs(inputs)}
      ${grant ? quotePermission(approvals, {episode, item, fields: grantFields(item, unit)}) : ""}</details>`;
  }

  async function loadEstimate(ctx, scope, episodes) {
    const owner = dialogData;
    const request = invalidateEstimate(owner, "Проверяем план и выбранные дубли…");
    const needsCheck = scope.mode === "full" && list(ctx.overview.episodes).some(ep =>
      episodes.includes(ep.id) && ep.fact_check && !ep.fact_check.passed);
    let rows;
    try {
      rows = await Promise.all(episodes.map(async episode => [episode, await get(ctx, "plan", {episode})]));
      if (needsCheck && !state.text) await loadText();
    } catch (error) {
      if (!activeDialog(owner) || owner.quoteRequest !== request) return;
      $("#prod-quote").innerHTML = empty("Смета недоступна");
      throw error;
    }
    if (!activeDialog(owner) || owner.quoteRequest !== request) return;
    const mismatch = rows.some(([, {plan, preview, launch}]) =>
      !plan || !preview || plan.plan_sha !== preview.plan_sha || !!launch?.active_run ||
      scope.mode === "full" && launch && (launch.autonomy !== "full" || launch.bypass_permission !== scope.bypass_permission));
    if (mismatch) {
      $("#prod-quote").innerHTML = empty("Откройте смету заново после обновления проекта");
      throw new Error("План или настройки запуска изменились. Обновите проект");
    }
    const estimates = Object.fromEntries(rows);
    const approvals = [];
    const work = rows.map(([episode, data]) => {
      const units = new Map(list(data.plan.units).map(unit => [unit.item_id, unit]));
      return {episode, data, items: estimateItems(data, scope).map(item => ({episode, item, unit: units.get(item.item_id),
        reuse: scope.stage === "render" || item.current && !["ready", "review"].includes(item.status)}))};
    });
    const summary = quoteSummary(work.flatMap(row => row.items));
    const body = work.map(({episode, data, items}) => {
      const changed = items.filter(row => !row.reuse), reused = items.filter(row => row.reuse);
      const future = scope.mode === "full" ? futureOptions(data.launch || ctx.overview, episode, data.plan) : [];
      return `<section class="prod-stage prod-quote-stage"><div class="prod-subheading">${icon("clapperboard", 18)}<h4>Серия ${esc(episode)}</h4></div>
        <p>${scope.stage === "render" ? "Локальная сборка из принятых дублей" : `Операции по смете · ${changed.length}`}</p>
        ${errors(data.preview.problems)}${scope.stage === "render" ? errors(data.plan.assembly?.problems) : ""}
        ${changed.map(row => quoteItem(row, approvals, scope)).join("")}
        ${reused.length ? `<details class="prod-case">${disclosure(`Используются принятые дубли · ${reused.length}`, "history")}
          ${reused.map(row => quoteItem(row, approvals, scope)).join("")}</details>` : ""}
        ${future.length ? `<details class="prod-case">${disclosure("Внешние работы после подготовки плана", "list-ordered")}
          <p>Операции ещё формируются. Разрешение действует для выбранной пары, роли, серии и отмеченных входов.
          Перед отправкой фабрика заново проверит состав входов и цену в пределах лимита.</p>
          ${future.map(option => quotePermission(approvals, option)).join("")}</details>` : ""}</section>`;
    }).join("");
    const ready = rows.every(([,data]) => data.preview.plan_sha && data.preview.approval_sha);
    const selected = rows.some(([,data]) => scope.stage === "render" ? data.plan.assembly?.status === "ready"
      : scope.mode === "full" || estimateItems(data, scope).some(item => item.status === "ready"));
    const checkProblem = needsCheck ? factCheckServiceProblem() : "";
    owner.estimates = estimates;
    owner.options = approvals;
    owner.episodes = [...episodes];
    owner.canLaunch = ready && selected && !checkProblem;
    const budget = rows[0][1].preview.budget || {};
    const knownLocal = `Операций · ${summary.local}${summary.frames ? ` · Кадров и референсов · ${summary.frames}` : ""}
      ${summary.seconds ? ` · ${Math.round(summary.seconds * 100) / 100} с` : ""}${summary.lines ? ` · Реплик · ${summary.lines}` : ""}`;
    $("#prod-quote").innerHTML = `<div class="prod-quote-total">
      <div class="prod-grid"><div><b>Внешние работы · известная оценка ${money(summary.external)}</b>
      ${summary.unknown ? `<p>Операций с неизвестной ценой · ${summary.unknown}</p>` : ""}
      ${summary.waiting ? `<p>Внешние операции, ожидающие входов · ${summary.waiting}</p>` : ""}
      <p>Использование текстовых движков учитывается отдельно от этой сметы.</p>
      ${needsCheck ? `<p>${FACT_CHECK_NOTICE}</p>` : ""}
      ${checkProblem ? `<p class="err">${esc(checkProblem)}</p>` : ""}</div>
      <div><b>Без оплаты внешнему API</b><p>${scope.stage === "render" ? "Монтаж и сведение" : knownLocal}</p></div></div>
      <p>Учтено ${money(budget.spent || 0)} · зарезервировано ${money(budget.reserved || 0)} · по оценке ${money(budget.estimated || 0)}
        · остаток ${budget.left == null ? "без общего лимита" : money(budget.left)}</p>
      </div>${body}
      <div class="prod-quote-footer">
      <p>По умолчанию производство медиа остаётся локальным. Разрешения на передачу выдаются отдельно для каждой операции или явно выбранной будущей роли.</p>
      ${approvals.length ? field("limit_usd", "Лимит разрешённых внешних работ, USD", "", 'type="number" min="0" step="0.0001" placeholder="Введите сумму"') : ""}
      <div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>
      <button type="submit" class="btn primary" ${owner.canLaunch ? "" : "disabled"}>${scope.stage === "render" ? "Собрать" : "Подтвердить запуск"}</button></div>
      </div>`;
  }

  function invalidateEstimate(owner, message) {
    owner.estimates = null;
    owner.options = [];
    owner.episodes = [];
    owner.canLaunch = false;
    $("#prod-quote").innerHTML = empty(message);
    return owner.quoteRequest = {};
  }

  async function launch(scope, episode = context?.episode) {
    const ctx = context;
    if (!ctx || !active(ctx) || !episode) return;
    if (running(ctx)) throw new Error("Дождитесь окончания текущего прогона или остановите его");
    const titlesByMode = {full: "Полный прогон", checkpoints: "Согласование запуска"};
    const unit = list(ctx.plan?.units).find(unit => unit.item_id === scope.item_id);
    const label = unit && episode === ctx.episode ? materialInfo(ctx, unit).title
      : scope.item_id || stages[scope.stage] || titlesByMode[scope.mode];
    const canChoose = scope.mode === "full";
    scope = {...scope, bypass_permission: canChoose && ctx.overview.bypass_permission === true};
    dialog(ctx, `${label} · ${ctx.project}`, scope.bypass_permission
      ? "Включён byPass permission. Первые образы, голоса и дальнейшие результаты пройдут автоматическую приёмку в пределах выбранных разрешений."
      : "Просмотрите операции, входы и разрешения перед запуском.",
    `<form data-prod-form="launch">
      ${canChoose ? `<fieldset class="prod-fieldset prod-episodes"><legend>Серии для прогона</legend>${list(ctx.overview.episodes).map(ep =>
        check("run-episode", ep.id, ep.id === episode, `value="${esc(ep.id)}"`)).join("")}
        ${btn("estimate-episodes", "Пересчитать смету", "", "sm", "refresh-cw")}</fieldset>` : ""}
      <div id="prod-quote">${empty("Проверяем план и выбранные дубли…")}</div>
      </form>`, {scope}, true);
    await loadEstimate(ctx, scope, [episode]);
  }

  function sceneGroup(ctx, rows, scope) {
    if (!list(rows).length) return "";
    const frame = scope === "frame";
    const portrait = ctx.overview.aspect === "9:16";
    const units = new Map(list(ctx.plan?.units).map(unit => [unit.item_id, unit]));
    return `<section class="prod-scene-group"><div class="prod-subheading">
      ${icon(stageIcons[frame ? "storyboard" : "segments"], 19)}<h3>${frame ? "Кадры" : "Отрезки"}</h3></div>
      <div class="prod-scenes">${rows.map(row => {
        const scene = frame ? null : byId(row.id, ctx.plan?.segments);
        const item = frame ? `${ctx.episode}/storyboard/${row.id}` : scene?.video_item_id;
        const unit = units.get(item);
        const camera = cameras[scene?.camera?.id || row.camera?.id || ""];
        const duration = seconds(scene?.duration ?? row.duration ?? unit?.selected?.properties?.duration_s);
        const title = `${frame ? "Кадр" : "Отрезок"} ${row.n}`;
        const file = unit?.selected?.file;
        const preview = frame ? file : startFrame(units.get(scene?.base_item_id) || unit, units);
        const sync = syncs[scene?.sync || row.sync || "none"];
        const sound = (sounds[scene?.sound?.mode] || sounds.project)[0];
        return `<article class="prod-scene">
          ${thumbnail(ctx.project, preview, stageIcons[frame ? "storyboard" : "segments"], frame ? title : "Стартовый кадр", portrait)}
          <div class="prod-card-body">
            <header class="prod-line"><h4>${esc(title)}</h4>${unit ? badge(unit.status) : ""}
              ${duration ? `<small class="prod-scene-duration">${icon("clock-3", 14)}${esc(duration)}</small>` : ""}</header>
            <p class="prod-scene-description">${esc(row.prompt)}</p>
            <p class="muted">${esc((frame ? [camera] : [camera, sync, sound]).filter(Boolean).join(" · "))}</p>
            ${scene?.sound?.reason ? `<small class="muted">${esc(scene.sound.reason)}</small>` : ""}
            ${!frame && file ? `<details class="prod-media-disclosure">${disclosure("Смотреть выбранный отрезок", "play")}
              ${player(ctx.project, file, title, {portrait})}</details>` : ""}
            <div class="prod-actions">
              ${btn("scene", "Редактировать", `data-scope="${scope}" data-key="${esc(row.id)}"`, "sm", "pencil")}
              ${frame ? "" : btn("sound", "Звук отрезка", `data-key="${esc(row.id)}"`, "sm ghost", "volume-2")}
              ${unit ? btn("history", "Дубли", `data-item="${esc(unit.item_id)}"`, "sm ghost", "history") : ""}
            </div>
          </div></article>`;
      }).join("")}</div></section>`;
  }

  function speakerName(ctx, id) {
    return id === "narrator" ? "Диктор" : ctx.edits?.characters?.[id]?.name || id;
  }

  function scenesPage(ctx) {
    if (!ctx.edits) return ctx.errors.edits ? emptyState("circle-alert", "Раскадровка недоступна", ctx.errors.edits)
      : empty("Загружаем раскадровку…");
    const {frames, segments, voice_lines: voices} = ctx.edits;
    return `<section class="prod-section">
      <div class="prod-section-head prod-page-head"><h2>Раскадровка и звук</h2>${btn("audio-preview", "Свести звук для прослушивания",
        ctx.plan?.assembly?.status === "ready" ? "" : "disabled", "sm", "audio-lines")}</div>
      <div id="prod-preview"></div>
      ${sceneGroup(ctx, segments, "segment")}${sceneGroup(ctx, frames, "frame")}
      ${list(segments).length || list(frames).length ? "" : emptyState("clapperboard", "Раскадровка ещё не готова",
        "Здесь появятся кадры и отрезки после сохранения раскадровки.")}
      <div class="prod-subheading">${icon("mic", 19)}<h3>Реплики</h3></div>
      ${list(voices).length ? `<div class="prod-stage prod-voices">${voices.map(line => {
        const shot = byId(line.segment_id, segments) || byId(line.segment_id, frames);
        const place = shot ? `${list(segments).length ? "Отрезок" : "Кадр"} ${shot.n}` : line.segment_id;
        return `<article class="prod-unit"><div>
          <div class="prod-line"><h4>${esc(speakerName(ctx, line.speaker_id))}</h4>
            <small>${esc([place, seconds(line.offset ?? 0)].filter(Boolean).join(" · "))}</small></div>
          <p>${esc(line.text)}</p>${line.direction ? `<small class="muted">${esc(line.direction)}</small>` : ""}</div>
          <div class="prod-actions">${btn("voice-line", "Редактировать реплику", `data-key="${esc(line.id)}"`, "sm", "pencil")}
            ${btn("history", "Записи", `data-item="${esc(`${ctx.episode}/audio/${line.id}`)}"`, "sm ghost", "history")}</div></article>`;
      }).join("")}</div>` : emptyState("mic", "Реплик пока нет", "Сохранённые реплики появятся после звукового плана.")}
      </section>`;
  }

  function cameraFields(camera, frame, selected) {
    const id = selected ?? camera?.id ?? "";
    if (!id) return "";
    if (frame) return id === "push_in" ? field("zoom", "Конечный масштаб", camera?.zoom ?? 1.08,
      'type="number" min="1" max="2" step="0.01" required') : "";
    return `<div class="prod-grid">
      ${field("focus", "Объект внимания", camera?.focus || camera?.subject || camera?.target, id === "orbit" ? "required" : "")}
      ${["pan", "orbit", "parallax"].includes(id) ? field("direction", "Направление", camera?.direction,
        ["pan", "orbit"].includes(id) ? "required" : "") : ""}
      ${id !== "static" ? field("tempo", "Темп", camera?.tempo || camera?.pace) : ""}
      ${field("end_composition", "Конечная композиция", camera?.end_composition || camera?.end)}
      ${id === "parallax" ? field("foreground", "Передний план", camera?.foreground, "required") +
        field("background", "Дальний план", camera?.background, "required") : ""}</div>`;
  }

  function exceptionFields(ctx, scope, row) {
    const frame = scope === "frame";
    const unit = list(ctx.plan?.units).find(unit => unit.item_id === `${ctx.episode}/${frame ? "storyboard" : "segments"}/${row.id}`);
    const cast = list(unit?.characters);
    if (cast.length < 2) return "";
    const stage = frame ? "image" : "video";
    const adapters = [...new Map(cast.flatMap(id => list(ctx.edits.characters?.[id]?.loras))
      .filter(entry => (entry.stages || [entry.stage]).includes(stage))
      .map(entry => [entry.id, entry])).values()];
    if (!adapters.length) return "";
    return `<fieldset class="prod-fieldset"><legend>Исключение LoRA для общей сцены</legend>
      ${adapters.map(entry => check("omit-lora", entry.file || entry.id,
        list(row.lora_exception?.omit).includes(entry.id), `value="${esc(entry.id)}"`)).join("")}
      ${check("omit-confirmed", "Подтверждаю исключение для этой сцены", row.lora_exception?.confirmed)}</fieldset>`;
  }

  function sceneDialog(ctx, id, scope) {
    const frame = scope === "frame";
    const row = byId(id, frame ? ctx.edits?.frames : ctx.edits?.segments);
    if (!row) return;
    const choices = labels(cameras).filter(({id}) => !frame || ["", "static", "push_in"].includes(id));
    const planned = byId(id, ctx.plan?.segments);
    const sync = planned?.sync || row.sync || "none";
    const voices = list(ctx.edits.voice_lines).filter(line => line.segment_id === id);
    dialog(ctx, `${frame ? "Кадр" : "Отрезок"} ${row.n}`, "Камера, действие и реплика сохраняются отдельно.",
      `<form data-prod-form="scene">${textarea("prompt", "Подсказка", row.prompt, "required")}
      ${textarea("action", "Действие героя", row.action)}
      ${select("camera", "Камера", choices, row.camera?.id || "")}
      <div data-camera-fields>${cameraFields(row.camera, frame)}</div>
      ${frame ? "" : `${select("sync", "Синхронизация", labels(syncs), sync)}
      <div data-sync-fields${sync === "none" ? " hidden" : ""}>${select("voice_line_id", "Реплика синхронизации",
        [{id: "", label: "Выберите реплику"}, ...voices.map(v => ({id: v.id, label: `${v.id} · ${v.text}`}))],
        planned?.voice_line_id || row.voice_line_id)}</div>
      <div class="prod-grid">${field("fps", "Кадров в секунду", row.fps, 'type="number" min="0.01" step="any"')}
      ${field("num_frames", "Число кадров", row.num_frames, 'type="number" min="1" step="1"')}
      ${field("duration", "Длительность, с", row.duration, 'type="number" min="0.001" step="any"')}</div>`}
      ${exceptionFields(ctx, scope, row)}
      <div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>${submit()}</div></form>`,
      {row, scope, revision: ctx.edits.revision});
  }

  function captionRow(row = {}) {
    return `<div data-caption-row class="prod-caption-row">
      ${field("caption-text", "Текст субтитра", row.text, "required")}
      ${field("caption-offset", "Начало, с", row.offset ?? 0, 'type="number" min="0" step="any" required')}
      ${field("caption-duration", "Длительность, с", row.duration, 'type="number" min="0.001" step="any" required')}
      ${btn("remove-row", "Убрать", "data-row-type=caption", "sm ghost")}</div>`;
  }

  function soundDialog(ctx, id) {
    const row = byId(id, ctx.edits?.segments);
    if (!row) return;
    const scene = byId(id, ctx.plan?.segments);
    const video = list(ctx.plan?.units).find(unit => unit.item_id === scene?.video_item_id && unit.current)?.selected;
    const usable = !!video?.take_id && video.properties?.has_audio === true;
    const original = row.sound?.take_id === video?.take_id && row.sound?.confirmed === true ? row.sound : null;
    const current = usable ? scene.sound?.mode || "project" : "project";
    const required = ctx.overview.genre?.captions === "always";
    const voices = list(ctx.plan?.voice_lines).filter(line => line.segment_id === id);
    const uri = mediaUrl(ctx.project, video?.file);
    dialog(ctx, `Звук отрезка ${row.n}`, `Выбор относится к выбранному дублю${video ? ` ${short(video.take_id)}` : ""}.`,
      `<div class="prod-compare">
      ${uri && usable ? `<div class="prod-preview"><h4>Встроенный звук</h4><audio controls preload="none" src="${esc(uri)}" aria-label="Встроенный звук отрезка"></audio></div>`
        : `<p class="muted">Для оригинала нужен актуальный принятый MP4 с исправным звуковым потоком.</p>`}
      ${voices.map(line => {
        const unit = list(ctx.plan?.units).find(unit => unit.item_id === line.item_id);
        return unit?.current && unit.selected?.file ? `<div class="prod-preview"><b>${esc(line.text)}</b>
          ${player(ctx.project, unit.selected.file, line.id)}</div>` : "";
      }).join("")}</div>
      <form data-prod-form="sound">
      <fieldset class="prod-fieldset prod-sound-options"><legend>Режим звука</legend>
      ${Object.entries(sounds).map(([key, info]) => `<label class="prod-sound-option">
        <input type="radio" name="sound-mode" value="${key}" ${current === key ? "checked" : ""} ${key !== "project" && !usable ? "disabled" : ""}>
        <span><b>${info[0]}</b><small>${info[1]}</small></span></label>`).join("")}</fieldset>
      <div data-sound-settings>${soundFields(original || {}, current, required)}</div>
      <div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>${submit("Сохранить звук")}</div></form>`,
      {row, video, original, required, revision: ctx.edits.revision});
  }

  function soundFields(saved, mode, required) {
    if (mode === "project") return "";
    if (mode === "background") {
      return `<p>Выбранные дорожки проекта заглушаются на время отрезка. Фоновая дорожка приглушается во время речи.</p>
        ${field("volume", "Громкость фона", saved.mode === mode ? saved.volume : 0.2, 'type="number" min="0" max="2" step="0.01" required')}
        <fieldset class="prod-fieldset"><legend>Заменить на этом интервале</legend>
        ${Object.entries(replaceable).map(([key, label]) => check("replacement", label, list(saved.replace).includes(key),
          `value="${key}"`)).join("")}</fieldset>
        ${check("confirmed", "Во встроенном звуке нет речи, которая повторяет голоса проекта", saved.mode === mode && saved.confirmed, "required")}`;
    }
    const state = required ? "confirmed" : saved.subtitles || "off";
    return `<p>Все дорожки проекта заглушаются на время отрезка и продолжаются за его границей.</p>
      ${field("volume", "Громкость оригинала", saved.mode === mode ? saved.volume : 1, 'type="number" min="0" max="2" step="0.01" required')}
      ${check("confirmed", "Я прослушал встроенный звук и выбираю его для этого дубля", saved.mode === mode && saved.confirmed, "required")}
      ${select("subtitles", "Субтитры оригинала", [{id: "confirmed", label: "Подтвердить текст и время"},
        ...required ? [] : [{id: "off", label: "Выключить на этом отрезке"}]], state)}
      <fieldset class="prod-fieldset" data-caption-fields${state === "confirmed" ? "" : " hidden disabled"}>
        <legend>Текст и время субтитров</legend>
        <div data-caption-rows>${(list(saved.captions).length ? saved.captions : [{}]).map(captionRow).join("")}</div>
        ${btn("add-caption", "Добавить субтитр", "", "sm ghost")}</fieldset>`;
  }

  function soundChoice(mode, takeId, volume = 1, confirmed = false, details = {}) {
    if (mode === "project") return {mode};
    if (!takeId || !confirmed) throw new Error("Подтвердите встроенный звук конкретного дубля");
    if (mode === "background") return {mode, take_id: takeId, confirmed: true, volume, replace: details.replace || []};
    if (mode === "original") return {mode, take_id: takeId, confirmed: true, volume, subtitles: details.subtitles,
      ...(details.subtitles === "confirmed" ? {captions: details.captions} : {})};
    throw new Error("Выберите режим звука");
  }

  function voiceLineDialog(ctx, id) {
    const row = byId(id, ctx.edits?.voice_lines);
    if (!row) return;
    const scenes = list(ctx.edits.segments).length ? ctx.edits.segments : list(ctx.edits.frames);
    const speakers = {narrator: "Диктор", ...Object.fromEntries(Object.entries(ctx.edits.characters || {})
      .map(([id, card]) => [id, card.name || id]))};
    if (!speakers[row.speaker_id]) speakers[row.speaker_id] = row.speaker_id;
    dialog(ctx, `Реплика ${id}`, "Текст произносится вслух. Ремарка передаётся исполнителю отдельно.",
      `<form data-prod-form="voice-line">
      ${select("speaker_id", "Говорящий", labels(speakers), row.speaker_id)}
      ${select("segment_id", "Место в серии", scenes.map(s => ({id: s.id, label: `${s.n} · ${s.id}`})), row.segment_id)}
      ${textarea("text", "Текст реплики", row.text, "required")}
      ${field("direction", "Ремарка", row.direction)}
      ${field("offset", "Начало внутри отрезка, с", row.offset || 0, 'type="number" min="0" step="any" required')}
      <div data-crosscut${row.speaker_id === "narrator" ? "" : " hidden"}>${check("allow_cross_cut",
        "Разрешить диктору продолжить реплику через склейку", row.allow_cross_cut)}</div>
      <div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>${submit()}</div>
      </form>`, {row, revision: ctx.edits.revision});
  }

  async function loadCatalog(ctx) {
    if (ctx.catalog) return ctx.catalog;
    if (!ctx.catalogPromise) ctx.catalogPromise = get(ctx, "catalog").then(data => {
      ctx.catalog = data;
      return data;
    }).finally(() => { ctx.catalogPromise = null; });
    return ctx.catalogPromise;
  }

  function voiceFields(ctx, saved = {}, required = true) {
    const voices = ctx.catalog?.voices || {};
    const engines = list(voices.engines).map(engine => ({id: engine.id,
      label: `${engine.name || engine.id} · ${engine.id}`,
      disabled: !engine.available || !engine.capabilities?.supports_cloning}));
    if (saved.engine && !engines.some(engine => engine.id === saved.engine))
      engines.push({id: saved.engine, label: `${saved.engine} · каталог недоступен`, disabled: true});
    const stored = list(voices.profiles);
    const profiles = stored.map(profile => ({id: profile.profile_id || profile.id,
      label: `${profile.name || profile.id} · ${profile.profile_id || profile.id}`}));
    if (saved.profile_id && !profiles.some(profile => profile.id === saved.profile_id))
      profiles.push({id: saved.profile_id, label: `${saved.profile_id} · сохранённая привязка`, disabled: true});
    const choose = {id: "", label: "Выберите…"};
    const selected = stored.find(profile => (profile.profile_id || profile.id) === saved.profile_id);
    const serverRevision = selected?.revision;
    const attributes = required ? "required" : "";
    return `<div class="prod-grid">
      ${select("engine", "Движок VoiceStudio", [choose, ...engines], saved.engine, attributes)}
      ${select("profile_id", "ID сохранённого профиля", [choose, ...profiles], saved.profile_id, attributes)}
      ${field("revision", "Ревизия привязки", serverRevision ?? saved.revision ?? "1",
        `${attributes}${serverRevision == null ? "" : " readonly"}`)}
      </div><p data-revision-hint class="muted"${serverRevision == null ? "" : " hidden"}>
      Если VoiceStudio не сообщает ревизию, укажите её вручную. После изменения профиля увеличьте ревизию и подтвердите новую пробу.</p>
      ${!profiles.length ? '<p class="muted">Откройте VoiceStudio и снова откройте форму, чтобы обновить список профилей.</p>' : ""}`;
  }

  function readProfile(ctx, form, existing = {}) {
    const engine = list(ctx.catalog?.voices?.engines).find(row => row.id === value(form, "engine"));
    const profile = list(ctx.catalog?.voices?.profiles).find(row => (row.profile_id || row.id) === value(form, "profile_id"));
    if (!engine?.available || !engine.capabilities?.supports_cloning || !profile)
      throw new Error("Выберите доступный движок и точный ID сохранённого профиля");
    const revision = profile.revision ?? value(form, "revision").trim();
    if (!String(revision).trim()) throw new Error("Укажите ревизию сохранённого профиля");
    const sameEngine = existing.engine === engine.id;
    const sameProfile = existing.profile_id === (profile.profile_id || profile.id);
    const engineVersion = engine.version ?? (sameEngine ? existing.engine_version : null);
    const profileSha = profile.sha256 ?? (sameProfile ? existing.profile_sha : null);
    return {provider: "voicestudio", engine: engine.id, profile_id: profile.profile_id || profile.id,
      revision,
      ...(engineVersion != null ? {engine_version: engineVersion} : {}),
      ...(profileSha ? {profile_sha: profileSha} : {}), supports_direction: engine.capabilities.supports_direction === true,
      ...(existing.sample_text ? {sample_text: existing.sample_text} : {})};
  }

  function castPage(ctx, heading = "Персонажи и голоса") {
    if (!ctx.edits) return ctx.errors.edits ? emptyState("circle-alert", "Карточки недоступны", ctx.errors.edits)
      : empty("Загружаем карточки и голоса…");
    const edits = ctx.edits;
    const chars = edits.characters || {};
    const saved = edits.voice_profiles || {};
    const units = new Map(list(ctx.plan?.units).map(unit => [unit.item_id, unit]));
    const speakers = Array.from(new Set(["narrator", ...Object.keys(chars), ...Object.keys(saved),
      ...list(edits.voice_lines).map(line => line.speaker_id)])).filter(Boolean);
    return `<section class="prod-section">
      <div class="prod-section-head prod-page-head"><h2>${heading}</h2>${btn("queue", "Очередь голосов", "", "sm", "list-ordered")}</div>
      <div class="prod-cast-grid">${speakers.map(id => {
        const voice = saved[id];
        const char = chars[id];
        const unit = units.get(`bible/voices/${id}`);
        const portrait = units.get(`bible/characters/${id}`);
        const name = speakerName(ctx, id);
        return `<article class="prod-cast">
          <div class="prod-cast-head">
            ${thumbnail(ctx.project, portrait?.current && portrait.selected?.file, id === "narrator" ? "mic" : "user-round")}
            <div class="prod-unit-info"><div class="prod-line"><h3>${esc(name)}</h3>${unit ? badge(unit.status) : ""}</div>
              <p>${voice ? `${esc(voice.engine)} · ${esc(voice.profile_id)}` : "Голос ещё не выбран"}</p>
              ${voice?.revision != null ? `<small>Ревизия ${esc(voice.revision)}</small>` : ""}</div>
          </div>
          ${char?.appearance ? `<p class="prod-excerpt">${esc(char.appearance)}</p>` : ""}
          ${unit?.current && unit.selected?.file ? `<details class="prod-media-disclosure">${disclosure("Слушать принятую пробу", "play")}
            ${player(ctx.project, unit.selected.file, "Принятая проба голоса")}</details>` : ""}
          <div class="prod-actions">
            ${btn("profile", "Выбрать голос", `data-key="${esc(id)}"`, "sm", "mic")}
            ${id === "narrator" ? "" : btn("character", "Карточка", `data-key="${esc(id)}"`, "sm ghost", "pencil")}
            ${portrait ? btn("history", "Дубли портрета", `data-item="${esc(portrait.item_id)}"`, "sm ghost") : ""}
            ${unit ? btn("history", "Проба голоса", `data-item="${esc(unit.item_id)}"`, "sm ghost") : ""}
            ${unit?.status === "ready" ? btn("estimate", "Запустить пробу", `data-item="${esc(unit.item_id)}"`, "sm primary") : ""}
          </div></article>`;
      }).join("")}</div>
      <div class="prod-subheading">${icon("list-ordered", 19)}<h3>Очередь голосов</h3></div>
      ${list(edits.voice_queue).length ? `<ol class="prod-queue-display">${edits.voice_queue.map(profile =>
        `<li><b>${esc(profile.profile_id)}</b><span>${esc(profile.engine)}</span></li>`).join("")}</ol>`
        : emptyState("list-ordered", "Очередь пуста", "Добавьте сохранённые профили для новых говорящих персонажей в полном прогоне.")}
      </section>`;
  }

  async function profileDialog(ctx, id) {
    const request = ++dialogRequest;
    await loadCatalog(ctx);
    if (!active(ctx) || request !== dialogRequest) return;
    const saved = ctx.edits?.voice_profiles?.[id] || {};
    dialog(ctx, id === "narrator" ? "Голос диктора" : `Голос · ${ctx.edits?.characters?.[id]?.name || id}`,
      "Выберите сохранённый профиль. Новую версию голоса сначала подтверждают по пробе.",
      `<form data-prod-form="profile">${voiceFields(ctx, saved)}
        <div class="prod-actions">${saved.profile_id ? btn("clear-profile", "Снять привязку", "", "ghost danger") : ""}
        <button type="button" class="btn ghost" data-close>Отмена</button>${submit("Сохранить голос")}</div></form>`,
      {id, saved, revision: ctx.edits.revision});
  }

  function queueRow(profile, index) {
    return `<li data-queue-row data-index="${index}"><span class="mono">${esc(profile.profile_id)}</span><span>${esc(profile.engine)}</span>
      <div class="prod-actions">${btn("move-row", "Выше", 'data-shift="-1" data-row-type="queue"')}
      ${btn("move-row", "Ниже", 'data-shift="1" data-row-type="queue"')}
      ${btn("remove-row", "Убрать", 'data-row-type="queue"', "sm ghost")}</div></li>`;
  }

  async function queueDialog(ctx) {
    const request = ++dialogRequest;
    await loadCatalog(ctx);
    if (!active(ctx) || request !== dialogRequest) return;
    const queue = [...list(ctx.edits?.voice_queue)];
    dialog(ctx, "Очередь голосов", "Профили назначаются новым говорящим персонажам по порядку. Уже назначенные голоса сохраняются.",
      `<form data-prod-form="queue">
      <ol data-queue-rows class="prod-queue-edit">${queue.map(queueRow).join("")}</ol>
      <details class="prod-case">${disclosure("Добавить сохранённый профиль", "mic")}
      ${voiceFields(ctx, {}, false)}${btn("queue-add", "Добавить в очередь")}</details>
      <div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>${submit("Сохранить очередь")}</div>
      </form>`, {queue, revision: ctx.edits.revision});
  }

  function loraRow(adapter, index) {
    const inStages = list(adapter.stages).length ? adapter.stages : [adapter.stage];
    return `<div class="prod-lora-row" data-lora-row data-index="${index}">
      <div class="prod-line"><b>${esc(adapter.name || adapter.file || adapter.id)}</b>
        <small>версия ${esc(adapter.version)} · <span class="mono" title="${esc(adapter.sha256)}">${esc(short(adapter.sha256))}</span></small>
        ${btn("remove-row", "Убрать", 'data-row-type="lora"', "sm ghost")}</div>
      <div class="prod-grid">${field("lora-strength", "Сила", adapter.strength ?? 1, 'type="number" step="any" min="0" max="2" required')}
      ${field("lora-trigger", "Триггер", adapter.trigger)}</div><div class="prod-line">
      ${Object.entries({portrait: "Портрет", image: "Кадр", video: "Видео"}).map(([id, label]) =>
        check("lora-stage", label, inStages.includes(id), `value="${id}"`)).join("")}
      ${check("lora-required", "Обязательная", adapter.required !== false)}</div>
      ${list(adapter.models).length ? `<small class="muted">${esc(adapter.models.join(", "))}</small>` : ""}</div>`;
  }

  function characterDialog(ctx, id) {
    const row = ctx.edits?.characters?.[id] || {};
    const adapters = [...list(row.loras)];
    const modelIds = [...new Set([ctx.overview.models?.image, ctx.overview.models?.video]
      .filter(model => model?.provider === "wangp" && model.model).map(model => model.model))];
    dialog(ctx, `Персонаж · ${row.name || id}`, "Внешность и привязки применяются по постоянному ID персонажа.",
      `<form data-prod-form="character">
      ${field("name", "Имя", row.name || id, "required")}
      ${textarea("appearance", "Внешность", row.appearance, "required")}
      ${check("approved", "Утвердить описание внешности", row.approved)}
      <h4>LoRA по стадиям</h4><div data-lora-rows>${adapters.map(loraRow).join("")}</div>
      ${modelIds.length ? `<div class="prod-grid">${select("lora-model", "Коллекция модели WanGP", modelIds.map(id => ({id, label: id})), modelIds[0])}
        ${btn("list-loras", "Открыть каталог LoRA")}</div><div data-lora-catalog></div>`
        : '<p class="muted">Для подключения новых адаптеров выберите модель WanGP на вкладке «Модели».</p>'}
      <div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>${submit("Сохранить карточку")}</div></form>`,
      {row, id, adapters, revision: ctx.edits.revision});
  }

  function workerPanel(ctx) {
    const worker = ctx.worker || ctx.catalog?.workers?.wangp || {status: "unavailable"};
    return `<section class="prod-worker"><div class="prod-section-head">
      <div class="prod-line"><span class="prod-stage-icon">${icon("cpu", 18)}</span><h3>WanGP</h3>${badge(worker.status)}
        ${worker.version ? `<small>Версия ${esc(worker.version)}</small>` : ""}</div>
      <div class="prod-actions">
        ${worker.status === "idle" ? btn("worker", "Остановить WanGP", 'data-operation="stop"', "sm danger")
          : worker.status === "busy" ? btn("show-run", "Открыть прогон")
          : btn("worker", "Запустить WanGP", `data-operation="start" ${["starting", "stopping"].includes(worker.status) ? "disabled" : ""}`, "sm", "play")}
        ${btn("refresh-models", "Обновить список", "", "sm ghost", "refresh-cw")}
      </div></div>
      ${errors(worker.error ? [worker.error] : [])}
      ${worker.status === "busy" ? '<p class="muted">Дождитесь результата или запросите отмену задания в прогоне.</p>' : ""}</section>`;
  }

  function modelForm(role, chosenProvider = role.current?.provider || (role.role.startsWith("audio.") ? "" : "wangp"),
                     chosenModel = role.current?.model || "") {
    const names = new Set(list(role.candidates).map(c => c.provider).filter(Boolean));
    if (chosenProvider) names.add(chosenProvider);
    if (["image", "video", "audio.lipsync"].includes(role.role)) names.add("wangp");
    const providers = [{id: "", label: "Не выбран"}, ...[...names].map(id => ({id, label: providerName(id)}))];
    const candidates = list(role.candidates).filter(row => row.provider === chosenProvider);
    const models = [{id: "", label: "Модель не выбрана"}, ...candidates.map(row => ({id: row.model,
      label: `${row.name && row.name !== row.model ? `${row.name} · ` : ""}${row.model} · ${localProviders.has(row.provider)
        ? "локально" : row.price == null ? "цена неизвестна" : `${money(row.price)}${row.price_unit ? ` / ${row.price_unit}` : ""}`}`,
      disabled: row.selectable === false}))];
    if (chosenModel && !models.some(row => row.id === chosenModel)) models.push({id: chosenModel,
      label: `${chosenModel} · текущая привязка`, disabled: true});
    const candidate = candidates.find(row => row.model === chosenModel);
    const selectionId = `prod-model-selection-${esc(role.role)}`;
    const selectedLabel = chosenModel && models.find(row => row.id === chosenModel)?.label;
    const selection = selectedLabel ? `${providerName(chosenProvider)} · ${selectedLabel}` : "";
    const roleIcon = {image: "image", video: "film", "audio.tts": "mic", "audio.music": "music-2",
      "audio.sfx": "audio-lines", "audio.foley": "volume-2", "audio.lipsync": "mic"}[role.role] || "cpu";
    return `<section class="prod-stage prod-model" data-model-card="${esc(role.role)}"><header class="prod-model-head">
      <span class="prod-stage-icon">${icon(roleIcon, 18)}</span>
      <div><h3>${esc(role.label)}</h3><p class="muted">${esc(role.current?.model
        ? `${providerName(role.current.provider)} · ${role.current.model}` : "Модель не выбрана")}</p></div></header>
      <form data-prod-form="model" data-model-role="${esc(role.role)}">
        <div class="prod-grid">${select("provider", "Исполнитель", providers, chosenProvider)}
          <div class="prod-model-choice">
            ${select("model", "Модель", models, chosenModel,
              `aria-describedby="${selectionId}" title="${esc(selection)}" ${chosenProvider ? "" : "disabled"}`)}
            <small id="${selectionId}" data-model-selection${selection ? "" : " hidden"}>${esc(selection)}</small>
          </div></div>
        <div data-capabilities>${modelCapabilities(candidate)}</div>
        ${chosenProvider === "wangp" && !candidates.length ? '<p class="muted">Запустите WanGP и обновите список локальных моделей.</p>' : ""}
        ${candidates.some(row => row.reason) ? `<details class="prod-unit-details">${disclosure("Причины недоступности")}
          ${errors(candidates.filter(row => row.reason).map(row => `${row.model} · ${row.reason}`))}</details>` : ""}
        <div class="prod-actions">${btn("model-reset", "Отмена", "", "ghost")}${submit("Сохранить пару")}</div>
      </form></section>`;
  }

  function modelCapabilities(candidate) {
    if (!candidate) return "";
    const caps = candidate.capabilities || {};
    const known = [["Стартовый кадр", caps.supports_start_frame],
      ["Конечный кадр", caps.supports_end_frame ?? candidate.start_end], ["Референсы", caps.supports_refs ?? candidate.refs],
      ["Управление по WAV", caps.supports_audio_input], ["LoRA", caps.supports_lora]]
      .filter(([,supported]) => typeof supported === "boolean");
    return known.length ? `<ul class="prod-capabilities" aria-label="Возможности модели">${known.map(([label, supported]) =>
      `<li data-supported="${supported}" title="${supported ? "Доступно" : "Недоступно"}">
        ${icon(supported ? "check" : "minus", 14)}<span>${label}<span class="prod-sr-only"> · ${supported ? "доступно" : "недоступно"}</span></span></li>`).join("")}</ul>` : "";
  }

  async function models() {
    const ctx = context;
    if (!ctx || !active(ctx)) return;
    const root = $("#tab-models");
    if (!ctx.catalog) root.innerHTML = empty("Загружаем исполнителей и модели…");
    try {
      const catalog = await loadCatalog(ctx);
      if (!active(ctx)) return;
      ctx.worker ||= catalog.workers?.wangp;
      const text = catalog.text;
      state.textChoice = text ? {engine: text.engine, model: text.model, effort: text.effort} : null;
      root.innerHTML = `<div class="production prod-model-page"><div class="prod-section-head prod-page-head"><h2>Исполнители и модели</h2></div>
        <div id="prod-worker">${workerPanel(ctx)}</div>${text ? textModelsBlock(text) : ""}
        <div class="prod-subheading">${icon("layers", 19)}<h3>Медиа</h3></div>
        <div class="prod-models">${list(catalog.roles).map(role => modelForm(role)).join("")}</div></div>`;
    } catch (error) { if (active(ctx)) root.innerHTML = `<div class="production">${emptyState("circle-alert", "Каталог недоступен", error.message)}</div>`; }
  }

  async function checkWorker(ctx) {
    if (!active(ctx) || state.tab !== "models") return;
    try {
      ctx.worker = await get(ctx, "worker");
      if (!active(ctx) || state.tab !== "models") return;
      $("#prod-worker").innerHTML = workerPanel(ctx);
      if (["starting", "stopping"].includes(ctx.worker.status)) setTimeout(() => checkWorker(ctx), 1000);
      else { ctx.catalog = null; await models(); }
    } catch (error) { if (active(ctx)) toast(error.message, true); }
  }

  function displayVoices(ctx) {
    if (state.tab !== "voices" || !active(ctx)) return;
    $("#tab-voices").innerHTML = `<div class="production">${castPage(ctx, "Голоса")}</div>`;
  }

  async function voices() {
    if (context) displayVoices(context);
  }

  function buildsPage(ctx) {
    if (!ctx.builds) return ctx.errors.builds ? emptyState("circle-alert", "Сборки недоступны", ctx.errors.builds)
      : empty("Загружаем сборки…");
    const ready = ctx.plan?.assembly?.status === "ready";
    return `<section class="prod-section"><div class="prod-section-head prod-page-head"><h2>Сборки серии</h2>
      ${ready ? btn("estimate", "Проверить и собрать", 'data-stage-id="render"', "primary", "layers") : ""}</div>
      ${ctx.builds.length ? `<div class="prod-builds">${ctx.builds.map(build => `<article class="prod-build">
        <div class="prod-line"><span class="prod-stage-icon">${icon("film", 18)}</span>
          <h3>Сборка ${build.format === "9x16" ? "9:16" : "16:9"}</h3>
          ${build.active ? '<span class="prod-status" data-status="current">Текущая</span>' : ""}</div>
        ${build.created_at ? `<time datetime="${esc(build.created_at)}">${esc(new Date(build.created_at).toLocaleString("ru-RU"))}</time>` : ""}
        <details class="prod-media-disclosure">${disclosure("Посмотреть выпуск", "play")}
          ${player(ctx.project, build.file, `Сборка ${short(build.build_id)}`, {portrait: build.format === "9x16"})}</details>
        <details class="prod-unit-details">${disclosure("Файл и версия")}<p>${esc(build.file)}</p>
          <small>План <span class="mono" title="${esc(build.plan_sha)}">${esc(short(build.plan_sha) || "из прежнего проекта")}</span>
          ${build.sha256 ? ` · SHA-256 <span class="mono" title="${esc(build.sha256)}">${esc(short(build.sha256))}</span>` : ""}</small></details>
        ${build.restorable && !build.active ? btn("restore", "Вернуться к сборке", `data-build="${esc(build.build_id)}"`)
          : build.legacy ? '<small class="muted">Архив прежнего проекта</small>' : ""}</article>`).join("")}</div>`
        : emptyState("layers", "Готовых сборок пока нет", "После экспорта серии здесь можно будет посмотреть выпуск и сохранить историю версий.")}
      </section>`;
  }

  function previewStatus(ctx) {
    const root = $("#prod-preview");
    if (!root || !ctx.audioPreview) return;
    const {task, file} = ctx.audioPreview;
    root.innerHTML = `<div class="prod-preview"><div class="prod-line"><b>Сведение для прослушивания</b>
      ${badge(task.status)}</div>${task.status === "done"
        ? player(ctx.project, file, "Сведённый звук эпизода", {revision: task.id || task.task_id || ctx.audioPreview.at})
        : task.status === "running" ? "<p>Сводим принятые дорожки…</p>" : errors(task.lines?.slice(-4))}</div>`;
  }

  async function audioPreview(ctx) {
    const assemblySha = ctx.plan?.assembly?.input_sha;
    const preview = await send(ctx, "audio-preview");
    if (!active(ctx)) return;
    const job = ctx.audioPreview = {...preview, assemblySha, at: Date.now()};
    previewStatus(ctx);
    const tick = async () => {
      if (!active(ctx) || ctx.audioPreview !== job) return;
      try {
        const {task} = await api("/api/task");
        if (!active(ctx) || ctx.audioPreview !== job) return;
        if (task && task.kind === "audio_preview" && task.id === job.task.id) {
          job.task = task;
          previewStatus(ctx);
          if (task.status === "running") setTimeout(tick, 1200);
        }
      } catch (error) { if (active(ctx)) toast(error.message, true); }
    };
    setTimeout(tick, 700);
  }

  function inputComparison(take, selected) {
    const normalize = (row) => {
      const inputs = new Map();
      const positions = new Map();
      for (const [index, item] of list(row?.input_versions).entries()) {
        const field = item.field || item.kind || `Вход ${index + 1}`;
        const position = (positions.get(field) || 0) + 1;
        positions.set(field, position);
        const name = inputTitles[field] || field;
        inputs.set(`${field}/${position}`, {
          name: position === 1 ? name : `${name} ${position}`,
          value: item.text || item.file || item.item_id,
          sha: item.sha256 || item.input_sha, take: item.take_id,
        });
      }
      const params = row?.request_params || {};
      const archived = params.unit?.params || params.request || params;
      for (const [field, value] of Object.entries(archived)) {
        if (Object.hasOwn(requestTitles, field) && !positions.has(field) && value !== ""
            && ["number", "string"].includes(typeof value)) {
          inputs.set(`${field}/1`, {name: requestTitles[field], value});
        }
      }
      const attempt = row?.attempt;
      if (attempt?.model) {
        inputs.set("model", {name: "Модель", value: [providerName(attempt.provider), attempt.model,
          attempt.version != null ? `версия ${attempt.version}` : ""].filter(Boolean).join(" · ")});
      }
      return inputs;
    };
    const proposed = normalize(take);
    const current = normalize(selected);
    return [...new Set([...proposed.keys(), ...current.keys()])].map(key => {
      const next = proposed.get(key), previous = current.get(key);
      return {name: next?.name || previous?.name, next, previous,
        label: !next ? "Удалён из запроса" : !previous ? "Добавлен" :
          next.value === previous.value && next.sha === previous.sha && next.take === previous.take
            ? "Совпадает" : "Изменился"};
    });
  }

  function inputVersion(entry, label = "") {
    return `<span>${label ? `${label} ` : ""}${esc(entry.value)}${entry.take ? ` · ${esc(short(entry.take))}` : ""}${
      entry.sha ? ` · SHA-256 ${esc(short(entry.sha))}` : ""}</span>`;
  }

  function comparisonCard(ctx, take, label, selected = null, playbackLabel = label) {
    if (!take) return `<div class="prod-take prod-take-empty"><h4>${esc(label)}</h4>
      <div>${icon("history", 23)}<p>Дубль ещё не выбран</p></div></div>`;
    const diff = inputComparison(take, selected);
    const params = take.request_params || {};
    const loras = list(params.unit?.params?.lora || params.lora);
    const reshootReason = take.attempt?.reshoot?.reason;
    const lastReview = list(take.reviews).at(-1);
    const props = take.properties || {};
    const facts = [props.width && props.height ? `${props.width}×${props.height}` : null,
      props.fps ? `${props.fps} кадр/с` : null, props.duration_s ? `${Number(props.duration_s).toFixed(2)} с` : null,
      props.sample_rate ? `${props.sample_rate} Гц` : null, props.has_audio && props.width ? "Есть звук" : null].filter(Boolean);
    return `<div class="prod-take"><div class="prod-line"><h4>${esc(label)}</h4>${badge(take.status)}</div>
      ${player(ctx.project, take.file, playbackLabel, {portrait: props.width > 0 && props.width < props.height}) ||
        "<p>Файл недоступен.</p>"}
      ${facts.length ? `<p class="prod-unit-facts">${esc(facts.join(" · "))}</p>` : ""}
      ${take.legacy ? '<p class="muted">Материал из прежнего проекта</p>' : ""}
      ${reshootReason ? `<p><b>Причина пересъёмки</b> ${esc(reshootReason)}</p>` : ""}
      ${lastReview?.reason ? `<p>${esc(lastReview.reason)}</p>` : ""}
      ${errors(take.warnings, "warning")}${errors(list(take.lora_omitted).map(row => `${row.id} · ${row.reason}`), "warning")}
      <details class="prod-unit-details">${disclosure("Входы и параметры")}
        <p class="mono" title="${esc(take.take_id)}">Дубль ${esc(short(take.take_id))}</p>
        ${take.input_sha ? `<small class="mono" title="${esc(take.input_sha)}">Входы ${esc(short(take.input_sha))}</small>` : ""}
        <ul class="prod-inputs">${diff.map(item => `<li><b>${esc(item.name)}${selected ? ` · ${esc(item.label)}` : ""}</b>
          ${item.previous && item.label !== "Совпадает" ? inputVersion(item.previous, "Было") : ""}
          ${item.next ? inputVersion(item.next, selected && item.label !== "Совпадает" ? "Стало" : "") : ""}</li>`).join("")}</ul>
        ${loras.length ? `<h4>Передано · LoRA</h4><ul class="prod-inputs">${loras.map(adapter => `<li>
          <b>${esc(adapter.file || adapter.id)}</b>
          <span>Версия ${esc(adapter.version)} · сила ${esc(adapter.strength)}${adapter.trigger ? ` · триггер ${esc(adapter.trigger)}` : ""}</span>
          <small class="mono" title="${esc(adapter.sha256)}">SHA-256 ${esc(short(adapter.sha256))}</small>
        </li>`).join("")}</ul>` : ""}</details>
      </div>`;
  }

  function decisionPayload(itemId, take, decision, reason) {
    if (!take?.take_id || !Number.isInteger(take.selection_revision)) throw new Error("Обновите данные приёмки");
    if (decision === "reject" && !reason.trim()) throw new Error("Укажите причину отклонения дубля");
    return {item_id: itemId, take_id: take.take_id, selection_revision: take.selection_revision,
      input_sha: take.input_sha ?? null, decision, reason: reason.trim()};
  }

  function oldTake(history) {
    return [history.selected, ...list(history.candidates)].find(take => take?.legacy && !take.input_sha);
  }

  function attemptActions(attempt) {
    const id = `data-attempt="${esc(attempt.attempt_id)}"`;
    const unfinished = ["queued", "running", "submitted", "unknown", "cancel_requested"].includes(attempt.status);
    const imported = attempt.request?.origin === "import";
    const unknown = attempt.status === "unknown" && !imported;
    return `
      ${unfinished ? btn("reconcile", "Сверить состояние", id) : ""}
      ${unfinished && !attempt.cancel_requested_at && attempt.status !== "cancel_requested" &&
        (attempt.status !== "unknown" || attempt.external_id)
        ? btn("cancel-attempt", "Запросить отмену", id, "sm danger") : ""}
      ${unknown && attempt.dispatch !== "reserved" ? btn("resolve-job", "Указать номер задания", id) : ""}
      ${unknown && !attempt.external_id && !attempt.credits_spent ? btn("resolve-not-sent", "Подтвердить отсутствие отправки", id) : ""}
      ${unknown && !attempt.retry_authorized_at ? btn("resolve-retry", "Разрешить новую попытку", id, "sm danger") : ""}
      ${attempt.funds_status === "estimated" && !imported ? btn("resolve-cost", "Подтвердить фактическое списание", id) : ""}
      ${attempt.status === "copy_failed" ? btn("repeat-copy", "Повторить получение файла", id) : ""}`;
  }

  function historyBody(ctx, history, unit) {
    const candidates = list(history.candidates).filter(take => take.legacy || take.input_sha === unit?.input_sha);
    const archive = list(history.takes).filter(take => take.take_id !== history.selected?.take_id &&
      !candidates.some(candidate => candidate.take_id === take.take_id));
    const attemptRows = list(history.attempts).slice().reverse();
    const attempts = new Map(attemptRows.map(attempt => [attempt.attempt_id, attempt]));
    const withAttempt = take => take && {...take, attempt: attempts.get(take.attempt_id)};
    const selected = withAttempt(history.selected);
    return `<div class="prod-compare">${comparisonCard(ctx, selected, "Выбранный дубль")}
      ${candidates.map(take => `<article class="prod-review-card">${comparisonCard(ctx, withAttempt(take), "Новый дубль", selected, "Кандидат")}
        <form data-prod-form="decide" data-take="${esc(take.take_id)}" class="prod-decision">
        ${field("reason", "Примечание или причина отклонения", "")}
        <div class="prod-actions">
          <button type="submit" class="btn primary sm" value="accept" ${take.input_sha && take.input_sha === unit?.input_sha ? "" : "disabled"}>Принять</button>
          <button type="submit" class="btn sm" value="accept-notes" ${take.input_sha && take.input_sha === unit?.input_sha ? "" : "disabled"}>Принять с замечаниями</button>
          <button type="submit" class="btn sm danger" value="reject">Отклонить</button>
        </div></form></article>`).join("")}</div>
      ${archive.length ? `<details class="prod-case">${disclosure(`Прежние дубли · ${archive.length}`, "history")}
        <div class="prod-compare">${archive.map(take => comparisonCard(ctx, withAttempt(take), "Прежний дубль", selected)).join("")}</div></details>` : ""}
      ${errors(unit?.problems)}
      ${oldTake(history) && (unit?.input_sha || list(history.migration_choices).length)
        ? `<form data-prod-form="legacy" class="prod-case"><p>Сверьте этот файл с текущим планом перед подтверждением.</p>
        ${list(history.migration_choices).length ? select("target_id", "Совпадающий ID материала",
          [{id: "", label: "Выберите соответствие"}, ...history.migration_choices.map(id => ({id, label: id}))], "", "required") : ""}
        ${check("confirmed", "Проверено соответствие файла текущим входам", false, "required")}
        ${submit("Подтвердить прежний материал")}</form>` : ""}
      ${unit?.input_sha ? `<div class="prod-grid">
        <form data-prod-form="import" class="prod-case"><h4>Импорт локального файла</h4>
          <label class="fld"><span>Изображение, MP4 или звук до 47 МиБ</span>
           <input name="file" type="file" accept="image/png,image/jpeg,image/webp,video/mp4,audio/wav,audio/mpeg,.wav,.mp3" required></label>
          <p class="muted">Файлы большего размера можно импортировать через <code>scripts/production_control.py</code>.</p>
          ${submit("Загрузить для приёмки")}</form>
        ${history.selected ? `<form data-prod-form="reshoot" class="prod-case"><h4>Ещё дубль</h4>
          ${field("reason", "Причина пересъёмки", history.reshoot?.reason)}${submit("Запланировать дубль")}</form>` : ""}</div>` : ""}
      ${attemptRows.length ? `<details class="prod-case" ${attemptRows.some(a => a.status === "unknown" ||
        a.status === "copy_failed" || a.funds_status === "estimated") ? "open" : ""}>
        ${disclosure(`Попытки · ${attemptRows.length}`, "list-ordered")}${attemptRows.map(attempt => `<div class="prod-attempt">
          <div class="prod-line">${badge(attempt.status)}<span>${esc(providerName(attempt.provider))} · ${esc(attempt.model || "Импорт")}</span>
          <small class="mono" title="${esc(attempt.attempt_id)}">${esc(short(attempt.attempt_id))}</small></div>
          ${errors(attempt.errors)}${attempt.funds_status === "confirmed" ? `<p>Учтено ${money(attempt.credits_spent || 0)}</p>`
            : ["estimated", "reserved"].includes(attempt.funds_status)
              ? `<p>${attempt.funds_status === "estimated" ? "Расход по оценке" : "Зарезервировано"} ${money(attempt.estimate || 0)}</p>` : ""}
          ${attempt.retry_authorized_at ? "<p>Новая попытка разрешена для отдельного прогона. Исход старого заказа ещё можно сверить.</p>" : ""}
          <div class="prod-actions">${attemptActions(attempt)}</div></div>`).join("")}</details>` : ""}`;
  }

  async function historyDialog(ctx, item, episode = ctx.episode) {
    const request = ++dialogRequest;
    const [history, {plan}] = await Promise.all([get(ctx, "history", {item_id: item, episode}),
      get(ctx, "plan", {episode})]);
    if (!active(ctx) || request !== dialogRequest) return;
    if (history.plan_sha && history.plan_sha !== plan.plan_sha)
      throw new Error("План изменился при открытии истории. Откройте её заново");
    const unit = list(plan?.units).find(unit => unit.item_id === item);
    const material = unit && episode === ctx.episode ? materialInfo(ctx, unit).title : item;
    dialog(ctx, `Дубли · ${material}`, "Сравните выбранный файл с кандидатом и проверьте версии входов.",
      historyBody(ctx, history, unit), {item, episode, history, unit, plan}, true);
  }

  function resolveDialog(data, attempt, outcome) {
    const row = list(data.history.attempts).find(row => row.attempt_id === attempt);
    if (!row) return;
    const choices = {
      job_known: ["Указать номер задания", "Укажите подтверждённый номер заказа у исполнителя.",
        field("external_id", "Номер задания у исполнителя", row.external_id, "required")],
      not_sent: ["Подтвердить отсутствие отправки", "Укажите это только после сверки у исполнителя.", ""],
      cost_confirmed: ["Подтвердить фактическое списание", "Введите сумму, которую подтвердил исполнитель.",
        field("actual_cost_usd", "Подтверждённый расход, USD", "", 'type="number" min="0" step="any" required')],
      allow_retry: ["Разрешить новую попытку", "Старый заказ может завершиться позже. Возможны дубликат и повторное списание. Резерв по старой попытке сохраняется. Новая попытка требует отдельного запуска.", ""],
    };
    const [title, lead, fields] = choices[outcome];
    dialog(data.ctx, title, lead,
      `<form data-prod-form="resolve">
      ${fields}
      ${check("confirmed", outcome === "allow_retry" ? "Понимаю риск дублирования и повторного списания" :
        "Я сверил эти сведения у исполнителя", false, "required")}
      <div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>${submit(title)}</div>
      </form>`, {...data, attempt, outcome});
  }

  async function edit(data, scope, id, changes) {
    await send(data.ctx, "edit", {revision: data.revision, scope, id, changes});
    if (!active(data.ctx)) return;
    closeDialog();
    toast("Изменения сохранены");
    await loadProject();
  }

  async function refreshHistory(data) {
    if (active(data.ctx)) {
      await loadSection(data.ctx);
      if (!veil.hidden && (dialogData === data ||
          dialogData?.ctx === data.ctx && dialogData.item === data.previousItem))
        await historyDialog(data.ctx, data.item, data.episode);
    }
  }

  const checkedValues = (root, name) => $$(`input[name="${name}"]:checked`, root).map(input => input.value);

  function readScene(data, form) {
    const frame = data.scope === "frame";
    const id = value(form, "camera");
    let camera = null;
    if (id) {
      camera = {id};
      for (const key of ["focus", "direction", "tempo", "end_composition", "foreground", "background"]) {
        if (value(form, key).trim()) camera[key] = value(form, key).trim();
      }
      if (frame && id === "push_in") camera.zoom = optionalNumber(form, "zoom");
      if (id === data.row.camera?.id && data.row.camera.recipe) camera.recipe = data.row.camera.recipe;
    }
    const changes = {prompt: value(form, "prompt"), action: value(form, "action").trim() || null, camera};
    const omission = checkedValues(form, "omit-lora");
    if (omission.length) {
      if (!enabled(form, "omit-confirmed")) throw new Error("Подтвердите исключение LoRA для сцены");
      changes.lora_exception = {confirmed: true, stage: frame ? "image" : "video", omit: omission};
    } else if (data.row.lora_exception) changes.lora_exception = null;
    if (!frame) {
      const sync = value(form, "sync");
      const voice = sync === "none" ? null : value(form, "voice_line_id");
      if (sync !== "none" && !voice) throw new Error("Выберите реплику для синхронизации");
      Object.assign(changes, {sync, voice_line_id: voice, fps: optionalNumber(form, "fps"),
        num_frames: optionalNumber(form, "num_frames"), duration: optionalNumber(form, "duration")});
    }
    return changes;
  }

  function readSound(data, form) {
    const mode = value(form, "sound-mode");
    const details = {replace: checkedValues(form, "replacement"), subtitles: value(form, "subtitles")};
    if (mode === "original" && details.subtitles === "confirmed") {
      details.captions = $$("[data-caption-row]", form).map(row => ({
        text: $("[name=caption-text]", row).value.trim(), offset: Number($("[name=caption-offset]", row).value),
        duration: Number($("[name=caption-duration]", row).value),
      }));
      if (!details.captions.length) throw new Error("Добавьте текст и время субтитров оригинала");
    }
    return soundChoice(mode, data.video?.take_id, optionalNumber(form, "volume"), enabled(form, "confirmed"), details);
  }

  function readLoras(data, form) {
    return $$("[data-lora-row]", form).map(node => {
      const row = {...data.adapters[Number(node.dataset.index)]};
      delete row.name;
      delete row.stage;
      row.stages = checkedValues(node, "lora-stage");
      row.strength = Number($("[name=lora-strength]", node).value);
      row.required = $("[name=lora-required]", node).checked;
      const trigger = $("[name=lora-trigger]", node).value.trim();
      if (trigger) row.trigger = trigger;
      else delete row.trigger;
      if (!row.stages.length) throw new Error("Укажите стадии для каждого адаптера LoRA");
      return row;
    });
  }

  function importData(file) {
    if (!file || file.size > 47 * 1024 * 1024) throw new Error("Выберите локальный файл до 47 МиБ");
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
      reader.onerror = () => reject(new Error("Не удалось прочитать файл"));
      reader.readAsDataURL(file);
    });
  }

  function permitChoices(form, options) {
    return options.flatMap((option, index) => {
      if (!enabled(form, `grant-${index}`)) return [];
      const fields = option.fields.filter(name => enabled(form, `transfer-${index}-${name}`));
      if (option.fields.length && !fields.length) throw new Error("Выберите разрешённые входы внешней операции");
      return [{...option, fields}];
    });
  }

  async function handleSubmit(form, submitter) {
    const action = form.dataset.prodForm;
    if (action === "model") {
      const ctx = context;
      if (!ctx || !active(ctx)) return;
      const provider = value(form, "provider");
      if (!provider) throw new Error("Выберите исполнителя");
      const model = value(form, "model") || null;
      await post("/api/models", {project: ctx.project, models: {[form.dataset.modelRole]: {provider, model}}});
      if (active(ctx)) { toast("Пара сохранена"); await loadProject(); }
      return;
    }
    if (action === "settings") {
      const ctx = context;
      if (!ctx || !active(ctx)) return;
      const autonomy = value(form, "autonomy");
      const settings = {project: ctx.project, autonomy, bypass_permission: autonomy === "full" && enabled(form, "bypass_permission"),
        resolution: value(form, "resolution").trim(), fps: optionalNumber(form, "fps"), num_frames: optionalNumber(form, "num_frames"),
        segment_seconds: optionalNumber(form, "segment_seconds"), budget_usd: optionalNumber(form, "budget_usd")};
      if (value(form, "visual_mode")) settings.visual_mode = value(form, "visual_mode");
      if (value(form, "language")) settings.language = value(form, "language");
      if (value(form, "episode_duration_sec")) settings.episode_duration_sec = optionalNumber(form, "episode_duration_sec");
      const saved = await post("/api/settings", settings);
      if (active(ctx)) { await loadProject(); toast("Настройки сохранены"); errorsToToast(saved.warnings); }
      return;
    }
    const data = dialogData;
    if (!activeDialog(data)) throw new Error("Проект или серия изменились. Откройте форму заново");
    const ctx = data.ctx;
    if (action === "launch") {
      if (!data.estimates || !data.canLaunch) return;
      if (running(ctx)) throw new Error("Дождитесь окончания текущего прогона или остановите его");
      if (data.scope.mode === "full" && checkedValues(form, "run-episode").sort().join() !== [...data.episodes].sort().join())
        throw new Error("Пересчитайте смету для выбранных серий");
      const approvals = permitChoices(form, data.options);
      const limit = optionalNumber(form, "limit_usd");
      if (approvals.length && (limit === null || !Number.isFinite(limit) || limit < 0))
        throw new Error("Укажите лимит внешних работ в USD");
      const payload = launchPayload(ctx, data.scope, data.estimates, approvals, limit);
      pendingLaunches.add(ctx.project);
      invalidateEstimate(data, "Подтверждаем запуск…");
      displayRun(ctx);
      try {
        const response = await post("/api/production/run", payload);
        if (context?.project === ctx.project) {
          const current = context;
          current.runRequest = {};
          current.run = response.run;
          if (activeDialog(data)) closeDialog();
          clearTimeout(poll);
          poll = setTimeout(() => checkRun(current), 800);
          toast("Прогон запущен");
        }
      } finally {
        pendingLaunches.delete(ctx.project);
        if (context?.project === ctx.project) displayRun(context);
      }
    } else if (action === "scene") await edit(data, data.scope, data.row.id, readScene(data, form));
    else if (action === "sound") await edit(data, "segment", data.row.id, {sound: readSound(data, form)});
    else if (action === "voice-line") {
      const speaker = value(form, "speaker_id");
      await edit(data, "voice_line", data.row.id, {speaker_id: speaker, segment_id: value(form, "segment_id"),
        text: value(form, "text"), direction: value(form, "direction").trim() || null,
        offset: optionalNumber(form, "offset"), allow_cross_cut: speaker === "narrator" && enabled(form, "allow_cross_cut")});
    } else if (action === "profile") await edit(data, "voice_profile", data.id, readProfile(ctx, form, data.saved));
    else if (action === "queue") {
      const profiles = $$("[data-queue-row]", form).map(row => data.queue[Number(row.dataset.index)]);
      await edit(data, "voice_queue", undefined, {profiles});
    } else if (action === "character") await edit(data, "character", data.id, {
      name: value(form, "name"), appearance: value(form, "appearance"), approved: enabled(form, "approved"), loras: readLoras(data, form)});
    else if (action === "decide") {
      if (!submitter?.value) return;
      const take = list(data.history.candidates).find(row => row.take_id === form.dataset.take);
      await send(ctx, "decide", {episode: data.episode, ...decisionPayload(data.item, take, submitter.value, value(form, "reason"))});
      toast("Решение сохранено");
      await refreshHistory(data);
    } else if (action === "reshoot") {
      await send(ctx, "reshoot", {episode: data.episode, item_id: data.item, input_sha: data.unit.input_sha,
        selection_revision: data.history.selected?.selection_revision, reason: value(form, "reason")});
      toast("Новая попытка появится в смете");
      await refreshHistory(data);
    } else if (action === "import") {
      const file = form.elements.namedItem("file").files[0];
      showMessage("Загружаем и проверяем файл…");
      const encoded = await importData(file);
      if (!activeDialog(data)) return;
      if (!Number.isInteger(data.history.selection_revision)) throw new Error("Обновите данные приёмки");
      await send(ctx, "import", {episode: data.episode, item_id: data.item, input_sha: data.unit.input_sha,
        selection_revision: data.history.selection_revision, name: file.name, data: encoded});
      toast("Кандидат добавлен в приёмку");
      await refreshHistory(data);
    } else if (action === "legacy") {
      const target = value(form, "target_id");
      const current = list(data.plan?.units).find(unit => unit.item_id === (target || data.item));
      if (!current?.input_sha) throw new Error("Сначала примите входы этого материала для текущего плана");
      const take = oldTake(data.history);
      if (!take) throw new Error("Прежний материал изменился. Откройте историю дублей заново");
      await send(ctx, "confirm-legacy", {episode: data.episode, item_id: data.item, target_id: target || undefined,
        input_sha: current.input_sha, take_id: take.take_id, selection_revision: take.selection_revision,
        plan_sha: data.plan.plan_sha});
      await refreshHistory({...data, item: target || data.item, previousItem: data.item});
    } else if (action === "resolve") {
      const {outcome} = data;
      if (!enabled(form, "confirmed")) throw new Error("Подтвердите результат сверки");
      const external = value(form, "external_id").trim();
      if (outcome === "job_known" && !external) throw new Error("Укажите подтверждённый номер задания");
      const cost = optionalNumber(form, "actual_cost_usd");
      if (outcome === "cost_confirmed" && (cost === null || !Number.isFinite(cost) || cost < 0))
        throw new Error("Укажите подтверждённую сумму");
      await send(ctx, "reconcile", {episode: data.episode, item_id: data.item, attempt_id: data.attempt, outcome,
        ...(outcome === "job_known" ? {external_id: external} : {}),
        ...(outcome === "cost_confirmed" ? {actual_cost_usd: cost} : {}),
        ...(outcome === "allow_retry" ? {acknowledge_duplicate: true} : {})});
      await checkRun(ctx);
      await refreshHistory(data);
    }
  }

  function errorsToToast(messages) { for (const message of list(messages)) toast(message, true); }

  async function click(button) {
    const action = button.dataset.prod;
    if (action === "migrate") {
      const target = {project: state.project, episode: state.episode};
      if (!target.project || !target.episode) throw new Error("Выберите проект и серию");
      dialog(target, "Перенести прежний проект", "Фабрика сохранит файлы и зарегистрирует прежние материалы в истории.",
        `<div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>${btn("migrate-confirm", "Перенести", "", "primary")}</div>`);
      return;
    }
    if (action === "migrate-confirm") {
      const target = dialogData?.ctx;
      if (!target || target.project !== state.project || target.episode !== state.episode) throw new Error("Заново откройте перенос проекта");
      await send(target, "migrate");
      closeDialog();
      await loadProject();
      return;
    }
    const ctx = context;
    if (!ctx || !active(ctx)) return;
    const form = button.closest("form");
    const data = dialogData;
    if (action === "section") {
      section = button.dataset.section;
      if (state.tab !== "pipe") $('.tab[data-tab="pipe"]').click();
      $$('.prod-nav [data-prod="section"]').forEach(control =>
        control.setAttribute("aria-pressed", String(control.dataset.section === section)));
      renderSection(ctx);
      displayRun(ctx);
      $(".workspace")?.scrollTo?.({top: 0});
    } else if (action === "refresh") await loadProject();
    else if (action === "next-text") {
      const {run, stage, episode, kind} = ctx.overview.next || {};
      if (kind !== "text") return;
      const prompt = $("#prompt");
      const draft = prompt.value;
      const started = await runTextStage(run || stage, draft.trim(), episode || ctx.episode);
      if (started === true && state.project === ctx.project && prompt.value === draft) {
        prompt.value = "";
        if ((run || stage) === "factcheck") renderFactCheckComposer();
      }
    } else if (action === "show-artifacts") {
      const artifactList = $("#prod-artifacts");
      if (artifactList) { artifactList.open = true; artifactList.scrollIntoView({block: "nearest"}); }
    }
    else if (action === "artifact") await showArtifact(button.dataset.file);
    else if (action === "estimate") {
      const {item, stageId, modeId, episodeId} = button.dataset;
      await launch({mode: modeId || "checkpoints", ...(item ? {item_id: item} : {}), ...(stageId ? {stage: stageId} : {})},
        episodeId || ctx.episode);
    } else if (action === "estimate-episodes") {
      const selected = checkedValues(form, "run-episode");
      if (!activeDialog(data) || running(ctx)) return;
      if (!selected.length) throw new Error("Выберите хотя бы одну серию");
      await loadEstimate(ctx, data.scope, selected);
    } else if (action === "check-run") await checkRun(ctx, true);
    else if (action === "cancel-run") {
      dialog(ctx, "Остановить прогон?", "Пульт запросит отмену у исполнителя и покажет подтверждённый результат.",
        `<div class="prod-actions"><button type="button" class="btn ghost" data-close>Продолжить</button>
          ${btn("cancel-run-confirm", "Остановить", "", "danger")}</div>`, {runId: ctx.run.run_id});
    } else if (action === "cancel-run-confirm") {
      if (!activeDialog(data) || !data.runId) return;
      ctx.runRequest = {};
      const result = await send(ctx, "cancel", {run_id: data.runId});
      if (active(ctx)) { ctx.run = result.run; if (activeDialog(data)) closeDialog(); displayRun(ctx); await checkRun(ctx, true); }
    } else if (action === "scene") sceneDialog(ctx, button.dataset.key, button.dataset.scope);
    else if (action === "voice-line") voiceLineDialog(ctx, button.dataset.key);
    else if (action === "sound") soundDialog(ctx, button.dataset.key);
    else if (action === "add-caption") $("[data-caption-rows]", form).insertAdjacentHTML("beforeend", captionRow());
    else if (action === "remove-row") button.closest(`[data-${button.dataset.rowType}-row]`).remove();
    else if (action === "move-row") {
      const row = button.closest("[data-queue-row]");
      if (button.dataset.shift === "-1") row.previousElementSibling?.before(row);
      else row.nextElementSibling?.after(row);
    } else if (action === "audio-preview") await audioPreview(ctx);
    else if (["history", "attempt"].includes(action)) await historyDialog(ctx, button.dataset.item, button.dataset.episodeId || ctx.episode);
    else if (action === "profile") await profileDialog(ctx, button.dataset.key);
    else if (action === "clear-profile") await edit(data, "voice_profile", data.id, {profile: null});
    else if (action === "queue") await queueDialog(ctx);
    else if (action === "queue-add") {
      const row = readProfile(ctx, form);
      if ($$("[data-queue-row]", form).some(node => {
        const previous = data.queue[Number(node.dataset.index)];
        return previous.engine === row.engine && previous.profile_id === row.profile_id;
      })) throw new Error("Этот профиль уже в очереди");
      $("[data-queue-rows]", form).insertAdjacentHTML("beforeend", queueRow(row, data.queue.push(row) - 1));
    } else if (action === "character") characterDialog(ctx, button.dataset.key);
    else if (action === "list-loras") {
      const response = await get(ctx, "loras", {model: value(form, "lora-model")});
      if (data !== dialogData || !active(ctx)) return;
      data.loras = list(response.loras);
      $("[data-lora-catalog]", form).innerHTML = data.loras.length ? `<div class="prod-grid">
        ${select("lora-choice", "Проверенные файлы", data.loras.map((row, id) => ({id, label: `${row.file} · ${short(row.sha256)}`})), 0)}
        ${btn("add-lora", "Добавить привязку")}</div>` : empty("В коллекции модели нет доступных LoRA");
    } else if (action === "add-lora") {
      const row = data.loras[Number(value(form, "lora-choice"))];
      $("[data-lora-rows]", form).insertAdjacentHTML("beforeend", loraRow(row, data.adapters.push(row) - 1));
    } else if (action === "show-run") {
      $('.tab[data-tab="pipe"]').click();
      $("#prod-run").scrollIntoView({block: "nearest"});
    } else if (action === "refresh-models") await checkWorker(ctx);
    else if (action === "worker") {
      ctx.worker = await send(ctx, "worker", {operation: button.dataset.operation});
      if (!active(ctx) || state.tab !== "models") return;
      $("#prod-worker").innerHTML = workerPanel(ctx);
      if (["starting", "stopping"].includes(ctx.worker.status)) setTimeout(() => checkWorker(ctx), 1000);
      else { ctx.catalog = null; await models(); }
    } else if (action === "model-reset") {
      const role = list(ctx.catalog?.roles).find(role => role.role === form.dataset.modelRole);
      form.closest("[data-model-card]").outerHTML = modelForm(role);
    } else if (action === "restore") {
      const build = list(ctx.builds).find(row => row.build_id === button.dataset.build);
      dialog(ctx, "Вернуться к сборке?", "Будут восстановлены план, выбранные дубли и настройки монтажа этой серии.",
        `<div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>
          ${btn("restore-confirm", "Вернуться к сборке", "", "primary")}</div>`, {build});
    } else if (action === "restore-confirm") {
      if (!activeDialog(data) || !data.build?.build_id) return;
      await send(ctx, "restore", {build_id: data.build.build_id});
      if (active(ctx)) { if (activeDialog(data)) closeDialog(); await loadProject(); toast("Сборка восстановлена"); }
    } else if (["resolve-job", "resolve-not-sent", "resolve-cost", "resolve-retry"].includes(action)) {
      if (!activeDialog(data)) return;
      const outcomes = {"resolve-job": "job_known", "resolve-not-sent": "not_sent",
        "resolve-cost": "cost_confirmed", "resolve-retry": "allow_retry"};
      resolveDialog(data, button.dataset.attempt, outcomes[action]);
    }
    else if (["reconcile", "repeat-copy", "cancel-attempt"].includes(action)) {
      if (!activeDialog(data)) return;
      await send(ctx, action, {episode: data.episode, item_id: data.item, attempt_id: button.dataset.attempt});
      await refreshHistory(data);
    }
  }

  document.addEventListener("submit", async event => {
    const form = event.target.closest("form[data-prod-form]");
    if (!form) return;
    event.preventDefault();
    const button = event.submitter;
    if (form.dataset.busy) return;
    form.dataset.busy = "true";
    if (button) button.disabled = true;
    try { await handleSubmit(form, button); }
    catch (error) { showMessage(error.message, true); }
    finally { delete form.dataset.busy; if (button) button.disabled = false; }
  });

  document.addEventListener("click", async event => {
    const button = event.target.closest("button[data-prod]");
    if (!button || button.disabled) return;
    event.stopImmediatePropagation();
    if (pendingButtons.has(button)) return;
    const lock = button.dataset.prod !== "section";
    if (lock) {
      pendingButtons.add(button);
      button.setAttribute?.("aria-disabled", "true");
    }
    try { await click(button); }
    catch (error) { showMessage(error.message, true); }
    finally {
      if (lock) {
        pendingButtons.delete(button);
        button.removeAttribute?.("aria-disabled");
      }
    }
  });

  document.addEventListener("change", event => {
    const control = event.target;
    const form = control.closest("form[data-prod-form]");
    if (!form) return;
    const name = control.name;
    if (name === "provider" && form.dataset.prodForm === "model") {
      const role = list(context?.catalog?.roles).find(role => role.role === form.dataset.modelRole);
      form.closest("[data-model-card]").outerHTML = modelForm(role, control.value, "");
      $(`[data-model-card="${CSS.escape(role.role)}"] select[name="model"]`)?.focus();
    } else if (name === "model" && form.dataset.prodForm === "model") {
      const role = list(context?.catalog?.roles).find(role => role.role === form.dataset.modelRole);
      const provider = value(form, "provider");
      const candidate = list(role?.candidates).find(row => row.provider === provider && row.model === control.value);
      const selection = $("[data-model-selection]", form);
      control.title = control.value ? `${providerName(provider)} · ${control.selectedOptions[0].textContent}` : "";
      selection.textContent = control.title;
      selection.hidden = !control.title;
      $("[data-capabilities]", form).innerHTML = modelCapabilities(candidate);
    } else if (name === "profile_id") {
      const profile = list(context?.catalog?.voices?.profiles).find(row => (row.profile_id || row.id) === control.value);
      const revision = form.elements.namedItem("revision");
      revision.readOnly = profile?.revision != null;
      revision.value = profile?.revision ?? ((profile?.profile_id || profile?.id) === dialogData?.saved?.profile_id
        ? dialogData?.saved?.revision ?? "1" : "1");
      $("[data-revision-hint]", form).hidden = revision.readOnly;
    } else if (name === "autonomy") $("[data-bypass]", form).hidden = control.value !== "full";
    else if (name === "camera") {
      const saved = control.value === dialogData.row.camera?.id ? dialogData.row.camera : {};
      $("[data-camera-fields]", form).innerHTML = cameraFields(saved, dialogData.scope === "frame", control.value);
    } else if (name === "sync") $("[data-sync-fields]", form).hidden = control.value === "none";
    else if (name === "sound-mode") $("[data-sound-settings]", form).innerHTML =
      soundFields(dialogData.original || {}, control.value, dialogData.required);
    else if (name === "subtitles") {
      const captions = $("[data-caption-fields]", form);
      captions.hidden = captions.disabled = control.value !== "confirmed";
    } else if (name === "speaker_id") $("[data-crosscut]", form).hidden = control.value !== "narrator";
    else if (name === "run-episode" && activeDialog(dialogData)) invalidateEstimate(dialogData, "Пересчитайте смету для выбранных серий");
    else if (control.matches("[data-grant]")) $("[data-grant-fields]", control.closest("fieldset")).hidden = !control.checked;
  });

  return {mount, unmount, navigation, launch, models, voices, mediaUrl, modelForm, launchPayload, soundChoice, decisionPayload};
})();
