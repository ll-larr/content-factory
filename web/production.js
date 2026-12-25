/* Пульт проектов формата 2. Сервер определяет очередь, актуальность и расходы. */
"use strict";

const FactoryProduction = (() => {
  const sections = {plan: "Этапы", scenes: "Материалы", cast: "Персонажи и голоса", builds: "История сборок"};
  const titles = {portrait: "Портрет", image: "Кадр", video: "Отрезок", tts: "Реплика",
    music: "Музыка", sfx: "Эффект", foley: "Фоли", lipsync: "Липсинк", voice_sample: "Проба голоса"};
  const etaItems = {character_ref: "образа", frame: "кадра", segment: "видеоотрезка",
    voice_sample: "пробы голоса", tts: "реплики", music: "музыкальной дорожки", sfx: "звукового эффекта",
    foley: "фоли", lipsync: "липсинка"};
  const etaStages = {characters_generate: "образа", storyboard_generate: "кадра", segments: "видеоотрезка",
    audio: "задания", foley: "фоли", lipsync: "липсинка"};
  const stages = {characters: "Референсы", storyboard: "Кадры", segments: "Отрезки",
    audio: "Звук", foley: "Фоли", lipsync: "Липсинк", render: "Монтаж"};
  const sectionIcons = {plan: "layout-list", scenes: "clapperboard", cast: "users-round", builds: "layers"};
  const stageIcons = {characters: "user-round", storyboard: "image", segments: "film",
    audio: "audio-lines", foley: "volume-2", lipsync: "mic", render: "layers"};
  const artifactTitles = {"research.md": "Источники", "idea.md": "Идея", "season-arc.md": "Арка сезона", "style-guide.md": "Стиль проекта",
    "script.md": "Сценарий", "shots.json": "Раскадровка", "audio.json": "Звуковой план"};
  const feedbackLabels = {none: "", pending: "Есть правки автора", recorded: "Правки учтены"};
  const phases = {loading_model: "Загрузка модели", encoding_text: "Подготовка текста", inference: "Генерация",
    decoding: "Декодирование", downloading_output: "Подготовка файла", preflight: "Проверка входов",
    ready: "Файл готов", synthesis: "Синтез речи", copy: "Копирование"};
  const statuses = {current: "Актуален", ready: "Готово к запуску", waiting: "Ждёт входов", blocked: "Заблокировано",
    review: "Ждёт приёмки", auto_review: "Будет принят автоматически", running: "Выполняется",
    unknown: "Результат неизвестен", active: "В работе",
    stopped: "Остановлено", cancelled: "Отменено", cancel_requested: "Запрошена отмена", cancelling: "Отменяется",
    completed: "Завершено", finished: "Завершено", done: "Принят", generated: "Кандидат", accepted_with_notes: "Принят с замечаниями",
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
  const workerTransitions = new Set(["starting", "stopping"]);
  const activeRun = FactoryWorkflow.activeRuns;
  const writeActions = new Set(["next-text", "run", "run-episodes", "run-permissions", "scene", "sound", "voice-line", "profile",
    "queue", "character", "audio-preview", "accept-candidate", "clear-profile", "restore", "restore-confirm",
    "resolve-job", "resolve-not-sent", "resolve-cost", "resolve-retry", "reconcile", "repeat-copy",
    "cancel-attempt", "worker", "migrate-confirm"]);
  const immediateWrites = new Set(["audio-preview", "accept-candidate", "clear-profile", "restore-confirm",
    "reconcile", "repeat-copy", "cancel-attempt"]);
  const pendingButtons = new WeakSet();
  const cancelledTasks = new Set();
  const stageAliases = {storyboard_generate: "storyboard", characters_generate: "characters"};
  let context = null;
  let section = "plan";
  let poll;
  let dialogData = null;
  let dialogRequest = 0;

  const list = (value) => Array.isArray(value) ? value : [];
  const statusText = (value) => statuses[value] || value || "—";
  const providerName = (value) => providers[value] || value || "—";
  const modelName = (item) => item.model_label || item.model ||
    (item.model_auto ? "Нет подходящей модели" : "Исполнитель не выбран");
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
    `<button type="button" class="btn ${classes}" data-prod="${action}" ${attributes}${writeActions.has(action) ? " data-prod-lock" : ""}>${glyph
      ? `${icon(glyph, 16)}<span>${esc(label)}</span>` : esc(label)}</button>`;
  const submit = (label = "Сохранить", attrs = "") => `<button type="submit" class="btn primary"${attrs}>${esc(label)}</button>`;
  const errors = (values, tone = "error") => list(values).length
    ? `<ul class="prod-errors" data-tone="${tone}">${values.map(problem => `<li>${esc(problem)}</li>`).join("")}</ul>` : "";
  const empty = (message) => `<p class="empty">${esc(message)}</p>`;
  const disclosure = (label, glyph = "") => `<summary class="prod-disclosure">${glyph ? icon(glyph, 18) : ""}<span>${esc(label)}</span>${icon("chevron-down", 16)}</summary>`;
  const emptyState = (glyph, title, description = "") => `<div class="prod-empty"${glyph === "circle-alert" ? ' data-tone="error"' : ""}>
    <span class="prod-empty-icon">${icon(glyph, 24)}</span><div><h3>${esc(title)}</h3>
    ${description ? `<p>${esc(description)}</p>` : ""}</div></div>`;
  const badge = (value, label = statusText(value)) => `<span class="prod-status" data-status="${esc(value)}">${esc(label)}</span>`;
  const active = (ctx) => context === ctx && state.project === ctx.project && state.episode === ctx.episode;
  const activeDialog = (data) => data && data === dialogData && active(data.ctx) && !veil.hidden;
  const running = (ctx) => projectBusy(ctx.project) || activeRun.has(ctx.run?.status);
  const unitStatus = (ctx, unit) => FactoryWorkflow.mediaStatus(unit, ctx.bypass);
  const unitBadge = (ctx, unit) => badge(unitStatus(ctx, unit));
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

  function navigation(ctx = context) {
    const manual = FactoryWorkflow.mode(ctx?.overview) === "manual";
    return `<nav class="prod-nav" aria-label="Разделы проекта">${Object.entries(sections)
      .filter(([id]) => id !== "cast" || !manual)
      .map(([id, title]) => btn("section", id === "plan" && manual ? "Монтажный стол" : title,
        `data-section="${id}" aria-pressed="${section === id}"`, "ghost", sectionIcons[id])).join("")}</nav>`;
  }

  function timeline() {
    return typeof window === "undefined" ? undefined : window.FactoryTimeline;
  }

  function unmount() {
    clearTimeout(poll);
    clearTimeout(context?.workerPoll);
    clearTimeout(context?.etaTimer);
    context?.stopWatchingFullscreen?.();
    if (context?.timelineNode) timeline()?.unmount(context.timelineNode);
    dialogRequest++;
    dialogData = null;
    context = null;
    section = "plan";
    const mode = $("#project-mode");
    if (mode) mode.hidden = true;
    const activity = $("#prod-background-activity");
    if (activity) activity.hidden = true;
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
    const data = dialogData = {ctx, ...more};
    openDialog(`<div class="prod-dialog">
      <h3>${esc(title)}</h3>${lead ? `<p class="lead">${esc(lead)}</p>` : ""}
      <p class="prod-message" data-prod-lock-note hidden>Дождитесь окончания текущей работы.</p>
      <div id="prod-dialog-body">${messageBody}</div>
      <p data-prod-message role="status" class="prod-message" hidden></p></div>`, wide, true, {
      onDismiss() {
        if (dialogData !== data) return;
        dialogData = null;
        dialogRequest++;
      },
    });
    if (active(ctx)) syncControls(ctx);
  }

  function runStatus(ctx) {
    const run = ctx.run;
    if (!run) return "";
    const entries = list(run.reservations);
    const scope = list(run.episodes).join(", ");
    return `<section class="prod-run" aria-label="Сведения о прогоне">
      <div class="prod-section-head"><div class="prod-line"><span class="prod-stage-icon">${icon("workflow", 17)}</span>
          <strong>${run.mode === "full" ? "Авто" : "По шагам"}</strong>
          ${badge(run.status)}${scope ? `<small>${esc(scope)}</small>` : ""}</div></div>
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

  function setRun(ctx, run) {
    ctx.run = run;
    if (active(ctx) && state.data) state.data.production_run = run;
  }

  function runState(run) {
    return JSON.stringify([run?.run_id, run?.status, run?.current_stage, run?.current_episode,
      list(run?.reservations).map(row => [row.attempt_id, row.status])]);
  }

  async function checkRun(ctx) {
    clearTimeout(poll);
    if (!active(ctx)) return;
    const request = ctx.runRequest = {};
    try {
      const previous = ctx.run;
      const {run} = await get(ctx, "run");
      if (!active(ctx) || request !== ctx.runRequest) return;
      const update = runState(previous) !== runState(run);
      const finished = activeRun.has(previous?.status) && !activeRun.has(run?.status);
      if (finished) refreshingProjects.add(ctx.project);
      try {
        setRun(ctx, run);
        syncProjectActivity();
        if (update && (activeRun.has(run?.status) || finished)) await loadProject({refreshText: false});
      } finally {
        if (finished) {
          refreshingProjects.delete(ctx.project);
          syncProjectActivity();
        }
      }
      if (active(ctx) && request === ctx.runRequest && activeRun.has(ctx.run?.status)) {
        clearTimeout(poll);
        poll = setTimeout(() => checkRun(ctx), 1800);
      }
    } catch (error) {
      if (!active(ctx) || request !== ctx.runRequest) return;
      if (activeRun.has(ctx.run?.status) || state.task?.kind === "production" && taskIsActive(state.task)) {
        poll = setTimeout(() => checkRun(ctx), 4000);
      }
    }
  }

  const artifactTitle = path => artifactTitles[path.split("/").at(-1)] || path.split("/").at(-1).replace(/\.md$/, "");

  function artwork(ctx) {
    const rows = list(ctx.overview.artifacts).filter(row => row.written &&
      (!row.path.startsWith("episodes/") || row.path.startsWith(`episodes/${ctx.episode}/`)));
    if (!rows.length) return "";
    return `<details class="prod-case" id="prod-artifacts">${disclosure("Сценарные материалы", "file-text")}
      <ul class="prod-artifacts">${rows.map(row => `<li>${btn("artifact", artifactTitle(row.path),
        `data-file="${esc(row.path)}"`, "sm ghost")}${badge(row.state)}</li>`).join("")}</ul></details>`;
  }

  function projectHeader(ctx) {
    const {overview, project, episode} = ctx;
    const episodeData = byId(episode, overview.episodes);
    const name = overview.name || overview.theme || project;
    const theme = overview.theme && overview.theme !== name ? overview.theme : "";
    const format = [overview.genre?.label, overview.format_label || overview.aspect].filter(Boolean);
    const duration = episodeData?.duration;
    const manual = FactoryWorkflow.mode(overview) === "manual";
    const time = manual ? "" : duration?.planned_sec != null
      ? `${duration.exact ? "По плану" : "По плану от"} ${seconds(duration.planned_sec)}`
      : duration?.target_sec ? `Цель ${seconds(duration.target_sec)}` : "";
    return `<div class="prod-project">
      <div class="prod-project-facts"><span>${icon("clapperboard", 15)} Серия ${esc(episode)}</span>
        ${format.map(value => `<span>${esc(value)}</span>`).join("")}
        ${time ? `<span>${icon("clock-3", 14)}${esc(time)}</span>` : ""}</div>
      <h1>${esc(name)}</h1>
      ${theme ? `<p class="prod-project-theme">${esc(theme)}</p>` : ""}
    </div>
    <div class="prod-project-actions">
      ${btn("estimate", "Смета", "data-view-only", "sm ghost", "list-ordered")}
      <button type="button" class="icon-btn" data-prod="production-settings" title="Настройки производства"
        aria-label="Настройки производства">${icon("settings-2", 19)}</button>
      <button type="button" class="icon-btn prod-delete" id="delete-project" title="Удалить проект"
        aria-label="Удалить проект">${icon("trash-2", 19)}</button>
    </div>`;
  }

  function updateMarkup(root, html) {
    if (!root || root.renderedMarkup === html) return;
    root.renderedMarkup = html;
    const selected = document.activeElement;
    const keepFocus = root.contains?.(selected);
    const keys = ["data-step-id", "data-section", "data-file", "data-approve", "id", "data-prod"];
    const key = keepFocus && keys.find(name => selected.hasAttribute(name));
    const value = key ? selected.getAttribute(key) : "";
    root.innerHTML = html;
    if (!keepFocus) return;
    const replacement = key && $$(`[${key}]`, root).find(node => node.getAttribute(key) === value && !node.disabled);
    (replacement || $("[data-workflow-focus]", root))?.focus?.({preventScroll: true});
  }

  function mount(project, episode, overview, {reload = true} = {}) {
    const same = context?.project === project && context.episode === episode;
    const mode = FactoryWorkflow.mode(overview);
    const bypass = FactoryWorkflow.bypassEnabled(overview);
    if (!same) {
      unmount();
      const tab = $("#tab-pipe");
      if (!episode) { tab.innerHTML = empty("Создайте серию, чтобы открыть производство"); return; }
      document.body.classList.add("production-body");
      tab.innerHTML = `<div class="production prod-workspace" data-production-mode="${mode}">
        <header class="prod-hero" id="prod-project-header"></header>
        <div id="prod-navigation"></div>
        <div id="prod-activity" aria-live="polite"></div>
        <div id="prod-timeline" hidden></div>
        <div id="prod-content"></div></div>`;
      context = {project, episode, mode, bypass, overview, run: overview.production_run, plan: null, edits: null,
        builds: null, catalog: null, errors: {}};
    }

    const ctx = context;
    if (ctx.mode !== mode) {
      if (ctx.timelineNode) timeline()?.closeFullscreen?.(ctx.timelineNode);
      section = "plan";
      ctx.selectedStep = "";
      ctx.mode = mode;
      const body = $(".prod-workspace");
      if (body?.dataset) body.dataset.productionMode = mode;
    }
    if (ctx.bypass !== bypass) {
      ctx.bypass = bypass;
      ctx.selectedStep = "";
      ctx.inlineReview = null;
      ctx.inlineReviewRequest = null;
    }
    ctx.overview = overview;
    if (overview.production_run || !activeRun.has(ctx.run?.status)) ctx.run = overview.production_run;
    updateMarkup($("#prod-project-header"), projectHeader(ctx));
    updateMarkup($("#prod-navigation"), navigation(ctx));
    renderProjectMode();
    fitComposer();
    const tab = $('.tab[data-tab="pipe"]');
    const tabLabel = tab?.querySelector?.("[data-tab-label]");
    if (tabLabel) tabLabel.textContent = "Конвейер";
    if (!same && activeRun.has(ctx.run?.status)) poll = setTimeout(() => checkRun(ctx), 500);
    syncActivity();
    if (reload || !same) return loadSection(ctx);
  }

  async function loadSection(ctx) {
    const request = ctx.sectionRequest = {};
    const scope = {mode: ctx.mode, bypass_permission: ctx.bypass};
    const requests = {
      plan: get(ctx, "plan").then(data => {
        if (ctx.sectionRequest === request) {
          ctx.plan = data.plan;
          ctx.preview = data.preview;
          ctx.launchSettings = data.launch;
          ctx.previewScope = {mode: data.launch?.autonomy ?? scope.mode,
            bypass_permission: data.launch?.bypass_permission ?? scope.bypass_permission};
        }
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
    syncActivity();
    displayVoices(ctx);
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

  function automaticModelInfo(unit) {
    if (!unit?.model_auto) return "";
    return `<p class="prod-unit-facts" title="${esc(unit.model)}">${esc(providerName(unit.provider))} · ${esc(modelName(unit))}${
      unit.model_reason ? ` · ${esc(unit.model_reason)}` : ""}</p>`;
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
    const review = unitStatus(ctx, unit) === "review";
    const ready = unit.status === "ready" && unit.required && ctx.mode === "checkpoints";
    const external = ready && unit.provider && !localProviders.has(unit.provider);
    const blocker = ["blocked", "unknown"].includes(unit.status) ? list(unit.problems)[0] : "";
    const details = [unit.model_auto ? "" : esc(unit.model ? `${providerName(unit.provider)} · ${modelName(unit)}` : modelName(unit)), unit.selected ?
      `Дубль <span class="mono" title="${esc(unit.selected.take_id)}">${esc(short(unit.selected.take_id))}</span>` : ""
    ].filter(Boolean).join(" · ");
    return `<article class="prod-unit prod-plan-unit">
      ${thumbnail(ctx.project, visual, stageIcons[stage], unit.kind === "segment" ? "Стартовый кадр" : "", portrait)}
      <div class="prod-unit-info">
        <div class="prod-line"><h4>${esc(title)}</h4>${unitBadge(ctx, unit)}</div>
        ${description ? `<p class="prod-excerpt">${esc(description)}</p>` : ""}
        ${facts ? `<p class="prod-unit-facts">${esc(facts)}</p>` : ""}
        ${automaticModelInfo(unit)}
        ${external ? `<p class="prod-unit-facts">Внешний сервис · ${unit.model_auto ? "" : `${esc(providerName(unit.provider))} · `}требуется разрешение</p>` : ""}
        ${blocker ? `<p class="prod-excerpt prod-unit-blocker">${esc(blocker)}</p>` : ""}
        <details class="prod-unit-details">${disclosure(detailsLabel)}
          ${description ? `<p class="prod-unit-fulltext">${esc(description)}</p>` : ""}
          ${details ? `<p>${details}</p>` : ""}
          <small class="mono">${item}</small>
          ${errors(unit.problems)}${errors(unit.warnings, "warning")}
        </details>
      </div>
      <div class="prod-actions prod-unit-actions">
        ${btn("history", review ? "Открыть приёмку" : "Дубли", `data-item="${item}"`, review ? "sm" : "sm ghost", "history")}
        ${ready ? runActions(ctx, "Запустить", {item_id: unit.item_id}, "sm primary") : ""}
      </div></article>`;
  }

  function migrationConflicts(ctx) {
    const conflicts = Object.entries(ctx.edits?.migration_conflicts || {});
    if (ctx.bypass || !conflicts.length) return "";
    return `<section class="prod-stage"><h3>Соответствие материалов прежнего проекта</h3>
      <p>Откройте прежний файл и выберите постоянный ID из текущего плана.</p>
      ${conflicts.map(([item, choices]) => `<div class="prod-unit"><div>
        <b>${esc(item)}</b><p>${esc(list(choices).join(" · "))}</p></div>
        ${btn("history", "Сверить файл", `data-item="${esc(item)}"`)}</div>`).join("")}</section>`;
  }

  const stepLabels = {running: "В работе", ready: "К запуску", done: "Готово", review: "На согласовании",
    blocked: "Заблокировано", waiting: "Ожидает", setup: "Нужен движок"};

  function stepState(ctx, row) {
    if (row.id === ctx.workflow.current) return "running";
    if (row.status === "ready" && row.engineProblem) return state.text ? "setup" : "waiting";
    return row.status;
  }

  function stepLabel(row, status) {
    if (status === "review" && row.group === "media") return "К приёмке";
    if (status === "review" && row.stale) return "Требует пересмотра";
    return stepLabels[status];
  }

  function stepList(ctx, selected) {
    return `<nav class="workflow-steps" aria-label="Этапы серии">${["text", "media"].map(group => {
      const rows = ctx.workflow.rows.filter(row => row.group === group);
      if (!rows.length) return "";
      return `<div class="workflow-phase"><h3>${group === "text" ? "Подготовка" : "Производство"}</h3>
        <ol>${rows.map(row => {
          const status = stepState(ctx, row);
          const glyph = status === "done" ? "check" : status === "running" ? "loader-circle" : row.glyph;
          return `<li><button type="button" class="workflow-step" data-prod="step" data-step-id="${row.id}"
            data-step-state="${status}" aria-pressed="${selected === row.id}" aria-controls="workflow-detail"
            ${ctx.workflow.focus?.id === row.id && status !== "done" ? 'aria-current="step"' : ""}>
            <span class="workflow-step-icon">${icon(glyph, 16)}</span>
            <span class="workflow-step-title">${row.title}</span><small>${stepLabel(row, status)}</small>
          </button></li>`;
        }).join("")}</ol></div>`;
    }).join("")}</nav>`;
  }

  function workflowArtifacts(ctx, row) {
    return row.artifacts.length ? `<ul class="workflow-artifacts">${row.artifacts.map(artifact => {
      const approve = ctx.mode === "checkpoints" && row.canApprove && row.pending.includes(artifact);
      const feedback = Object.hasOwn(feedbackLabels, artifact.feedback) ? feedbackLabels[artifact.feedback] : artifact.feedback;
      return `<li><div><strong>${esc(artifactTitle(artifact.path))}</strong>${badge(artifact.state)}
          ${feedback ? `<p>${esc(feedback)}</p>` : ""}</div>
        <div class="prod-actions">${btn("artifact", "Просмотреть", `data-file="${esc(artifact.path)}"`, "sm ghost", "file-text")}
          ${approve ? `<button type="button" class="btn sm primary" data-approve="${esc(artifact.path)}" data-prod-lock>Утвердить</button>` : ""}
        </div></li>`;
    }).join("")}</ul>` : "";
  }

  function reviewKey(ctx, unit) {
    return JSON.stringify([ctx.plan?.plan_sha, unit?.item_id, unit?.input_sha, unit?.candidate_ids]);
  }

  function reviewStage(ctx, row) {
    const unit = list(row.reviewed)[0];
    if (ctx.bypass || !unit) return "";
    const cached = ctx.inlineReview?.key === reviewKey(ctx, unit) ? ctx.inlineReview : null;
    const take = cached?.take;
    const name = materialInfo(ctx, unit).title;
    const canAccept = !running(ctx);
    if (!canAccept && ctx.run?.bypass_permission && ctx.run.status === "active") return "";
    const comparison = btn("history", take || !canAccept ? "Сравнить дубли" : "Сравнить и принять",
      `data-item="${esc(unit.item_id)}"`, take || !canAccept ? "sm ghost" : "sm primary", "history");
    const accept = take ? btn("accept-candidate", "Принять дубль",
      `data-item="${esc(unit.item_id)}" data-take="${esc(take.take_id)}"`, "sm primary", "check") : "";
    return `<div class="workflow-review">
      <div class="workflow-review-head"><strong>${esc(name)}</strong>
        <small>${row.reviewed.length === 1 ? "Дубль к приёмке" : `К приёмке · ${row.reviewed.length}`}</small></div>
      ${automaticModelInfo(unit)}
      ${take ? player(ctx.project, take.file, `Кандидат · ${name}`, {
        portrait: ctx.overview.aspect === "9:16",
      }) : ""}
      <div class="prod-actions">${accept}${comparison}</div>
      ${row.reviewed.length > 1 ? `<ul class="workflow-review-list">${row.reviewed.slice(1).map(other =>
        `<li>${btn("history", `Сравнить · ${materialInfo(ctx, other).title}`, `data-item="${esc(other.item_id)}"`, "sm ghost", "history")}
          ${automaticModelInfo(other)}</li>`
      ).join("")}</ul>` : ""}
    </div>`;
  }

  async function loadInlineReview(ctx, row) {
    const unit = list(row.reviewed)[0];
    if (ctx.bypass || !unit?.candidate_ids?.length || running(ctx)) return;
    const key = reviewKey(ctx, unit);
    if (key === ctx.inlineReview?.key || key === ctx.inlineReviewRequest?.key) return;
    const request = ctx.inlineReviewRequest = {key};
    try {
      const history = await get(ctx, "history", {item_id: unit.item_id});
      if (!active(ctx) || ctx.inlineReviewRequest !== request) return;
      const valid = history.plan_sha === ctx.plan?.plan_sha ? list(history.candidates).filter(take =>
        take.file && take.input_sha === unit.input_sha && unit.candidate_ids.includes(take.take_id) &&
        Number.isInteger(take.selection_revision)) : [];
      ctx.inlineReview = {key, take: valid.length === 1 ? valid[0] : null, unit};
      renderSection(ctx);
    } catch {
      if (active(ctx) && ctx.inlineReviewRequest === request) ctx.inlineReview = {key, take: null, unit};
    } finally { if (ctx.inlineReviewRequest === request) ctx.inlineReviewRequest = null; }
  }

  function workflowAction(ctx, row) {
    if (ctx.workflow.current === row.id || row.status === "done") return "";
    const accepts = row.status === "review" && (row.group === "media" || ctx.mode === "checkpoints");
    if (accepts && !row.canGenerate) return "";
    if (row.engineProblem) {
      if (!state.text) return `<p class="muted">${esc(row.engineProblem)}</p>`;
      const factcheck = row.id === "factcheck";
      const missingJev = factcheck && state.text.fact_check?.available === false &&
        list(state.text.engines).some(option => option.name === "codex" && option.available);
      const hint = missingJev ? "Для проверки фактов нужен ключ Jev."
        : factcheck ? "Проверьте подключение Codex и Jev." : "Выберите доступный текстовый движок для этого этапа.";
      return `<div class="workflow-engine">
        <p>${hint}</p><button type="button" class="btn sm" data-go-tab="${missingJev ? "keys" : "models"}">
          ${icon(missingJev ? "key-round" : "boxes", 16)} ${missingJev ? "Открыть ключи" : "Открыть модели"}</button>
        <details class="engine-issues"><summary>Подробности</summary><p>${esc(row.engineProblem)}</p></details>
      </div>`;
    }
    if (ctx.mode === "full") {
      if (row.id !== ctx.workflow.focus?.id || accepts || (!row.canGenerate && !row.canApprove && row.status !== "ready")) return "";
      const label = ctx.run?.status === "stopped" ? "Продолжить серию" : "Запустить серию";
      return runActions(ctx, label);
    }
    if (!row.canGenerate) return "";
    if (row.group === "media") {
      if (!ctx.plan) return "";
      const count = accepts ? row.units.filter(unit => unit.status === "ready").length : 0;
      return runActions(ctx, row.id === "render" ? "Собрать" : "Запустить этап", {stage: row.id}, accepts ? "sm" : "primary")
        + (count ? `<small>К запуску · ${count}</small>` : "");
    }
    return `<div class="workflow-text-action">
      ${btn("next-text", row.action, `data-step-id="${row.id}"`, "primary", "arrow-right")}
      ${row.id !== "factcheck" ? btn("custom-request", "Добавить уточнение", "", "sm ghost") : ""}</div>`;
  }

  function workflowDetail(ctx, row) {
    const status = stepState(ctx, row);
    const next = ctx.workflow.focus;
    const facts = ctx.workflow.data.fact_check;
    const units = list(row.units);
    const done = status === "done";
    const report = row.id === "factcheck" && facts?.exists ? btn("report", "Открыть отчёт", "", "sm ghost", "file-text") : "";
    const blockingFact = !ctx.bypass && row.id === "script" && facts && !facts.passed && row.artifacts.length;
    const reason = !done && row.problem && (!row.canGenerate || status === "blocked" || row.id === "factcheck") ? row.problem : "";
    const allUnits = units.filter(unit => {
      const state = unitStatus(ctx, unit);
      return state !== "review" && (state !== "auto_review" || unit.model_auto);
    });
    const unitsById = new Map(list(ctx.plan?.units).map(unit => [unit.item_id, unit]));
    const unresolved = units.find(unit => unit.status === "unknown");
    const progress = row.group === "media" && units.length ? `${row.current} из ${units.length} готовы` : "";
    const factNotice = ctx.mode === "full" && row.id === next?.id && facts && !facts.passed ||
      row.id === "factcheck" && !done && row.canGenerate;
    const intro = !row.autoApprove && ["ready", "waiting", "setup"].includes(status) && !list(row.artifacts).length
      && !list(row.reviewed).length ? row.description : "";
    return `<section class="workflow-detail" id="workflow-detail" aria-labelledby="workflow-step-title">
      <header class="workflow-detail-head">
        <span class="workflow-detail-icon" data-step-state="${status}">${icon(status === "done" ? "check" : row.glyph, 24)}</span>
        <div><h3 id="workflow-step-title" tabindex="-1" data-workflow-focus>${row.title}</h3>
          <div class="workflow-detail-meta"><span class="workflow-state" data-step-state="${status}">${stepLabel(row, status)}</span>
            ${progress ? `<span>${progress}</span>` : ""}</div></div>
      </header>
      ${intro ? `<p class="workflow-description">${row.description}</p>` : ""}
      ${reason ? `<p class="workflow-reason">${esc(reason)}</p>` : ""}
      ${!reason && status === "waiting" && next?.id !== row.id ? `<p class="workflow-reason">Следующий этап · ${esc(next?.title || "")}</p>` : ""}
      ${factNotice ? `<p class="workflow-reason">${FACT_CHECK_NOTICE}</p>` : ""}
      ${blockingFact ? btn("step", "К проверке фактов", 'data-step-id="factcheck"', "sm", "arrow-right") : ""}
      ${row.group === "text" ? workflowArtifacts(ctx, row) : reviewStage(ctx, row)}
      ${row.autoApprove ? `<p class="workflow-reason">${row.group === "media"
        ? `Автоприёмка в прогоне · ${row.autoApprove}` : "Материалы этапа будут согласованы автоматически."}</p>` : ""}
      ${ctx.mode === "full" && !ctx.bypass && !running(ctx) && !row.engineProblem && (row.canApprove || row.canGenerate)
        && row.id === next?.id && row.group === "text"
        ? '<p class="workflow-reason">Прогон согласует тексты и остановится, если материал требует ручной приёмки.</p>' : ""}
      <div class="workflow-action prod-actions">${workflowAction(ctx, row)}${report}
        ${ctx.mode === "full" && list(ctx.overview.episodes).length > 1
          ? btn("run-episodes", "Запустить несколько серий", "", "sm ghost") : ""}
        ${unresolved && !ctx.bypass ? btn("attempt", "Сверить попытку", `data-item="${esc(unresolved.item_id)}"`, "sm", "history") : ""}
        ${done && row.id === "storyboard" ? btn("section", "Открыть материалы", 'data-section="scenes"', "sm ghost", "folder") : ""}
        ${done && row.id === "render" ? btn("section", "История сборок", 'data-section="builds"', "sm ghost", "history") : ""}
      </div>
      ${allUnits.length ? `<details class="workflow-materials">${disclosure("Материалы этапа", "folder")}
        ${allUnits.map(unit => unitCard(ctx, unit, unitsById)).join("")}</details>` : ""}
    </section>`;
  }

  function selectedWorkflowStep(ctx) {
    return ctx.workflow.rows.find(row => row.id === ctx.selectedStep) || ctx.workflow.focus;
  }

  function planPage(ctx) {
    if (ctx.mode === "manual") return "";
    const {rows, done} = ctx.workflow;
    const row = selectedWorkflowStep(ctx);
    if (!row) return "";
    const count = `${done} из ${rows.length}`;
    return `<section class="workflow" aria-labelledby="workflow-title">
      <header class="workflow-head">
        <div class="workflow-head-line"><h2 id="workflow-title">Этапы серии</h2>
          <p class="workflow-count"><b>${count}</b> готово</p></div>
        <progress class="workflow-progress" value="${done}" max="${rows.length}" aria-label="Готовность серии">${count}</progress>
      </header>
      <div class="workflow-layout">${stepList(ctx, row.id)}${workflowDetail(ctx, row)}</div>
    </section>${ctx.errors.plan ? emptyState("circle-alert", "План серии недоступен", ctx.errors.plan) : ""}`;
  }

  function keepFullscreen(ctx, root) {
    const monitor = root.querySelector?.(".tl-monitor");
    if (!monitor || !monitor.dataset.fullscreen && !root.contains(document.fullscreenElement)) return false;
    if (!ctx.stopWatchingFullscreen) {
      const update = () => {
        if (!active(ctx)) return;
        displayTimeline(ctx);
        if (root.hidden && section === "plan" && state.tab === "pipe") $("#workflow-step-title")?.focus?.();
      };
      const observer = new MutationObserver(update);
      observer.observe(monitor, {attributes: true, attributeFilter: ["data-fullscreen"]});
      document.addEventListener("fullscreenchange", update);
      ctx.stopWatchingFullscreen = () => {
        observer.disconnect();
        document.removeEventListener("fullscreenchange", update);
        ctx.stopWatchingFullscreen = null;
      };
    }
    return true;
  }

  function displayTimeline(ctx) {
    const panel = timeline();
    if (!panel) return;
    const root = ctx.timelineNode ||= $("#prod-timeline");
    if (!root) return;
    const planOpen = section === "plan";
    const manual = planOpen && ctx.mode === "manual";
    const {production, final} = ctx.workflow.data;
    const builds = list(ctx.builds);
    const materialsOpen = section === "scenes";
    const hasFinal = list(final).length > 0;
    const hasVideo = hasFinal || builds.some(build => build.file);
    const ready = production?.render_current === true && (hasFinal || builds.some(build => build.active && build.file));
    const step = planOpen ? selectedWorkflowStep(ctx) : null;
    const workInFocus = [step, ctx.workflow.focus].some(row =>
      row && row.id !== "render" && (row.autoApprove || ["review", "running"].includes(stepState(ctx, row))));
    const visible = manual || materialsOpen && hasVideo || planOpen && (step?.id === "render" || ready && !workInFocus);
    if (!visible && state.tab === "pipe" && (planOpen || materialsOpen) && keepFullscreen(ctx, root)) return;
    ctx.stopWatchingFullscreen?.();
    root.hidden = !visible;
    if (root.hidden) {
      if (ctx.timelineKey) panel.unmount(root);
      ctx.timelineKey = null;
      return;
    }
    if (state.tab !== "pipe") panel.closeFullscreen?.(root);
    const key = JSON.stringify([manual, ctx.overview.aspect, production?.render_current,
      builds.map(build => [build.build_id, build.active, build.format, build.file]), final]);
    if (ctx.timelineKey !== key) {
      ctx.timelineKey = key;
      panel.mount({root, project: ctx.project, episode: ctx.episode, overview: ctx.overview,
        builds, manual, busy: running(ctx)});
    }
    panel.setBusy(root, running(ctx));
  }

  function renderSection(ctx) {
    const root = $("#prod-content");
    if (!root || !active(ctx)) return;
    updateMarkup(root, ({plan: planPage, scenes: scenesPage, cast: castPage, builds: buildsPage}[section])(ctx));
    if (section === "plan" && ctx.mode !== "manual") {
      const row = selectedWorkflowStep(ctx);
      if (row?.status === "review" && row.group === "media") void loadInlineReview(ctx, row);
    }
    if (section === "scenes") previewStatus(ctx);
    displayTimeline(ctx);
  }

  function taskLabel(task) {
    if (!task) return "";
    const kinds = {references: "Разбор референсов", audio_preview: "Сведение звука",
      timeline: task.timeline_action === "build" ? "Сборка видео" : "Генерация кадра", voices: "Голоса"};
    return kinds[task.kind] || FactoryWorkflow.forStep(task.stage)?.title || "Производственная задача";
  }

  function canFinishStop(ctx) {
    const run = ctx.run;
    const task = state.task;
    return activeRun.has(run?.status) && run.status !== "active" && !ctx.stopRequest && taskStatusKnown &&
      !(taskIsActive(task) && task.project === ctx.project && task.kind === "production" && (!task.run_id || task.run_id === run.run_id));
  }

  function runLog(ctx) {
    const task = state.task?.project === ctx.project ? state.task : null;
    return `${runStatus(ctx)}
      ${task?.lines?.length ? `<pre class="workflow-log" aria-label="Последние события">${esc(task.lines.slice(-80).join("\n"))}</pre>`
        : !ctx.run ? empty("Записей пока нет.") : ""}`;
  }

  function etaSnapshot(ctx, run, working, target, currentStage) {
    const episode = target || working?.episode || (list(run.episodes).length === 1 ? run.episodes[0] : null);
    const stage = currentStage || FactoryWorkflow.unitStage(working);
    const units = episode === ctx.episode ? list(ctx.plan?.units) :
      Object.entries(byId(episode, ctx.overview.episodes)?.production?.statuses || {})
        .map(([item_id, status]) => ({item_id, status, required: true}));
    const scope = [run.run_id, stage, episode, run.item_id, run.started_at];
    const sample = JSON.stringify([...scope, working?.attempt_id, working?.item_id,
      working?.progress, working?.started_at, working?.updated_at]);
    const key = JSON.stringify([sample, run.mode, list(run.text_events).length, working?.history_seconds,
      units.map(row => [row.item_id, row.episode, row.status, row.required, row.kind, row.role, row.provider, row.model]),
      list(run.reservations).map(row => [row.attempt_id, row.item_id, row.episode, row.stage, row.status,
        row.provider_status, row.provider, row.model, row.progress, row.started_at, row.updated_at, row.finished_at])]);
    const previous = ctx.etaSnapshot;
    if (previous?.key === key) return previous;
    const observedAt = previous?.sample === sample ? previous.observedAt : Date.now();
    const {itemSeconds, stageSeconds} = FactoryWorkflow.estimateRemaining({
      run: {...run, current_stage: stage, current_episode: episode}, working, units, now: observedAt,
    });
    const unit = units.find(row => row.item_id === working?.item_id);
    const item = etaItems[unit?.kind] || etaItems[unit?.role] || etaStages[stage] || "задания";
    const deadline = seconds => Number.isFinite(seconds) ? observedAt + seconds * 1000 : null;
    return {key, sample, observedAt, item, itemEnd: deadline(itemSeconds),
      stageEnd: stageSeconds === itemSeconds ? null : deadline(stageSeconds)};
  }

  function paintEta(ctx) {
    const snapshot = ctx.etaSnapshot;
    if (!active(ctx) || !snapshot || !ctx.etaTargets.length) return;
    const now = Date.now();
    const remaining = end => end !== null && end > now ? FactoryWorkflow.formatRemaining((end - now) / 1000) : "";
    const stage = remaining(snapshot.stageEnd);
    const item = remaining(snapshot.itemEnd);
    const elapsed = [snapshot.stageEnd, snapshot.itemEnd].some(end => end !== null && end <= now);
    const values = {stage: stage ? `До конца этапа ≈ ${stage}` : "",
      item: item ? `До конца ${snapshot.item} ≈ ${item}` : "",
      pending: elapsed ? "Уточняем время…" : stage || item ? "" : "Оцениваем время…"};
    for (const target of ctx.etaTargets) {
      for (const [key, label] of Object.entries(values)) {
        const node = target.querySelector(`[data-eta="${key}"]`);
        if (node.textContent !== label) node.textContent = label;
      }
    }
    if (!ctx.etaTimer && Math.max(snapshot.itemEnd ?? 0, snapshot.stageEnd ?? 0) > now) {
      ctx.etaTimer = setTimeout(() => {
        ctx.etaTimer = null;
        paintEta(ctx);
      }, 1000);
    }
  }

  function syncEta(ctx, details, ...roots) {
    ctx.etaTargets = roots.map(root => root?.querySelector?.(".workflow-eta")).filter(Boolean);
    if (!details || !ctx.etaTargets.length) {
      clearTimeout(ctx.etaTimer);
      ctx.etaTimer = ctx.etaSnapshot = null;
      return;
    }
    ctx.etaSnapshot = etaSnapshot(ctx, details.run, details.working, details.target, details.stage);
    paintEta(ctx);
  }

  function activityStatus(ctx) {
    const run = ctx.run;
    const task = state.task;
    const ownTask = task?.project === ctx.project;
    const runActive = activeRun.has(run?.status);
    const taskActive = taskIsActive(task);
    const pending = pendingProjectActions.get(ctx.project);
    const stop = ctx.stopRequest;
    const current = ctx.workflow.running;
    if (runActive || taskActive || pending?.kind) {
      const currentName = FactoryWorkflow.forStep(current?.id)?.title;
      const preparing = !runActive && !taskActive;
      const target = current?.episode || (ownTask ? task?.episode : null);
      const stopping = Boolean(stop || runActive && run.status !== "active"
        || taskActive && (["cancelling", "cancel_requested"].includes(task.status) || cancelledTasks.has(task.id)));
      const reservations = list(runActive ? run.reservations : null).filter(row => !target || row.episode === target);
      const live = reservations.filter(row => ["running", "queued", "submitted"].includes(row.status) &&
        (!run.item_id || row.item_id === run.item_id) && (!current?.id || current.id === FactoryWorkflow.unitStage(row)));
      const working = live.find(row => row.status === "running") || live[0];
      const phase = working ? phases[working.phase] || statusText(working.provider_status || working.status) : "";
      const message = preparing ? "Запускаем" : stopping ? "Останавливаем" : "В работе";
      const title = currentName || (runActive ? "Производственный прогон" : ownTask ? taskLabel(task)
        : taskActive ? "Другая задача" : taskLabel(pending));
      const progress = Number.isFinite(working?.progress) ? Math.min(100, Math.max(0, working.progress)) : null;
      const location = !ownTask && taskActive && !runActive ? task.project : target && target !== ctx.episode ? `Серия ${target}` : "";
      const finishedTask = ownTask && run?.run_id && task.run_id === run.run_id && !taskActive;
      const estimating = run?.status === "active" && !stopping && !finishedTask &&
        (working || Object.hasOwn(etaStages, current?.id));
      const eta = estimating ? {run, working, target, stage: current?.id} : null;
      const markup = `<div class="workflow-activity" data-tone="running">
        <div class="workflow-activity-copy">
          <span class="workflow-spinner">${icon("loader-circle", 18)}</span>
          <div><p><strong>${message} · ${esc(title)}</strong>${location ? `<span> · ${esc(location)}</span>` : ""}</p>
            <p class="workflow-activity-phase">${esc([phase, progress != null ? `${Math.round(progress)}%` : ""].filter(Boolean).join(" · "))}</p></div>
        </div>
        <div class="prod-actions">
          ${target && target !== ctx.episode ? btn("running-episode", `Серия ${target}`, `data-episode-id="${esc(target)}"`, "sm ghost", "arrow-right") : ""}
          ${runActive || ownTask ? btn("show-run", "Журнал", "", "sm ghost", "list-ordered") : ""}
          ${runActive ? canFinishStop(ctx) ? btn("cancel-run", "Завершить остановку", "", "sm danger")
            : btn("cancel-run", "Остановить", stopping ? "disabled" : "", "sm danger")
            : ownTask && taskActive && task.kind !== "production"
              ? btn("cancel-task", "Остановить", stopping ? "disabled" : "", "sm danger") : ""}
        </div>
        <progress class="workflow-job-progress" aria-label="Ход текущей работы" max="100"${progress == null ? "" : ` value="${progress}"`}></progress>
        ${eta ? `<div class="workflow-eta" aria-live="off">
          <span data-eta="stage"></span><span data-eta="item"></span><span data-eta="pending"></span>
        </div>` : ""}
      </div>`;
      return {markup, eta};
    }

    if (!taskStatusKnown) return {markup: `<div class="workflow-activity" role="status">${icon("clock-3", 17)}
      <strong>Проверяем состояние задач</strong>${btn("refresh-activity", "Проверить ещё раз", "", "sm ghost")}</div>`};
    const failed = ownTask && ["failed", "cancelled"].includes(task.status);
    const stopped = ["stopped", "cancelled"].includes(run?.status);
    const sameRun = task?.kind === "production" && task.run_id && task.run_id === run?.run_id;
    const newerTask = failed && (!run || !sameRun && Number(task.finished_at) * 1000 > Date.parse(run.finished_at || run.started_at));
    if (failed || stopped) {
      const review = !ctx.bypass && !newerTask && stopped && ctx.workflow.rows.some(row => row.status === "review");
      const reason = stopped && !newerTask ? run.reason : task?.lines?.at(-1);
      const text = newerTask ? `${taskLabel(task)} · ${task.status === "cancelled" ? "остановлено" : "ошибка"}`
        : review ? "Прогон ждёт приёмки" : stopped ? "Прогон остановлен" : `${taskLabel(task)} · ошибка`;
      return {markup: `<div class="workflow-activity" data-tone="${review || run?.status === "cancelled" ? "waiting" : "issue"}">
        <div class="workflow-activity-copy">${icon(review ? "clock-3" : "circle-alert", 17)}<div>
          <strong>${esc(text)}</strong>
          ${!review && reason ? `<p class="workflow-activity-phase">${esc(reason)}</p>` : ""}</div></div>
        ${btn("show-run", "Журнал", "", "sm ghost", "list-ordered")}</div>`};
    }
    return {markup: ""};
  }

  function syncControls(ctx) {
    const locked = running(ctx);
    const selector = '[data-prod-lock], ' +
      'form[data-prod-form] :is(button, input, select, textarea):not([data-close])';
    setBusyControls(document, selector, locked);
    if (activeDialog(dialogData)) {
      const note = $("[data-prod-lock-note]", veilBody);
      if (note) note.hidden = !locked || !$(selector, veilBody);
    }
    renderProjectMode();
  }

  function syncActivity() {
    const ctx = context;
    if (!ctx || !active(ctx)) return;
    const task = state.task?.project === ctx.project && taskIsActive(state.task) ? state.task : null;
    ctx.workflow = FactoryWorkflow.describe({...ctx, task, pending: pendingProjectActions.get(ctx.project)});
    if (ctx.mode !== "manual") {
      for (const row of ctx.workflow.rows.filter(row => row.group === "text" && row.canGenerate && !row.autoApprove)) {
        const choice = textSelection({projectOnly: ctx.mode === "full"});
        row.engineProblem = state.text ? textActionProblem(row.id, choice, ctx.episode) : "Проверяем доступность движка…";
      }
    }
    const {markup, eta} = activityStatus(ctx);
    const activity = $("#prod-activity");
    updateMarkup(activity, markup);
    const background = $("#prod-background-activity");
    if (background) {
      background.hidden = state.tab === "pipe" || !markup;
      if (!background.hidden) updateMarkup(background, markup);
    }
    syncEta(ctx, eta, activity, background?.hidden ? null : background);
    renderSection(ctx);
    if (activeDialog(dialogData) && dialogData.log) updateMarkup($("#prod-dialog-body", veilBody), runLog(ctx));
    syncControls(ctx);
  }

  function taskChanged(previous, task) {
    if (previous?.id && (previous.id !== task?.id || !taskIsActive(task))) cancelledTasks.delete(previous.id);
    const ctx = context;
    if (!ctx || !active(ctx)) return;
    if (task?.id && ctx.audioPreview?.task?.id === task.id) ctx.audioPreview.task = task;
    if (task?.project === ctx.project && task.kind === "production" && task.id !== previous?.id &&
        taskIsActive(task) && ctx.run?.run_id !== task.run_id) void checkRun(ctx);
  }

  function settingsForm(ctx) {
    const overview = ctx.overview;
    const seconds = list(overview.segment_options);
    const durations = seconds.map(n => ({id: n, label: n}));
    if (seconds.length && !seconds.includes(overview.segment_seconds)) {
      durations.unshift({id: overview.segment_seconds, label: `${overview.segment_seconds} · недоступно`, disabled: true});
    }
    return `<form data-prod-form="settings" class="prod-settings">
        <div class="prod-grid">
        ${field("resolution", "Размер", overview.resolution, 'list="prod-resolutions" placeholder="720p или 1280x720" required')}
        <datalist id="prod-resolutions"><option value="480p"><option value="720p"><option value="1080p"></datalist>
        ${field("fps", "Кадров в секунду", overview.fps, 'type="number" min="0.01" step="any"')}
        ${field("num_frames", "Число кадров", overview.num_frames, 'type="number" min="1" step="1"')}
        ${seconds.length ? select("segment_seconds", "Длительность отрезка, с", durations, overview.segment_seconds)
          : field("segment_seconds", "Длительность отрезка, с", overview.segment_seconds, 'type="number" min="1" step="1" required')}
        ${field("budget_usd", "Бюджет проекта, USD", overview.budget?.limit, 'type="number" min="0" step="0.0001"')}
        </div>
        <p class="muted">Язык контента, видеоряд и длительность выпуска задаются в брифе проекта.
          <button type="button" class="linkish" data-edit-project>Редактировать бриф</button></p>
        <div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>
          ${submit("Сохранить настройки")}</div>
      </form>`;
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

  function launchPayload(ctx, scope, episodes, snapshots, approvals, limit) {
    const grants = approvals.map(({episode, item, fields, future}) => ({provider: item.provider, model: item.model,
      roles: [item.role], episodes: [episode], ...(future ? {} : {item_ids: [item.item_id]}), inputs: [...fields]}));
    const payload = {project: ctx.project, episodes, ...scope, grants, limit_usd: grants.length ? limit : 0};
    if (snapshots) {
      payload.expected_plans = Object.fromEntries(episodes.map(ep => [ep, snapshots[ep].plan_sha]));
      payload.expected_inputs = Object.fromEntries(episodes.map(ep => [ep, snapshots[ep].approval_sha]));
    }
    return payload;
  }

  function futureOptions(overview, episode, plan) {
    return futureRoles.flatMap(({key, role, plan: kind, fields}) => {
      if (plan[`${kind}_plan_exists`] !== false && plan.shots_plan_exists !== false) return [];
      if (role === "portrait" && overview.genre?.has_characters === false) return [];
      if (["video", "lipsync", "foley"].includes(role) && overview.visual_mode === "stills") return [];
      if (role === "lipsync" && overview.genre?.lipsync === false) return [];
      const pair = key.startsWith("audio.") ? overview.models?.audio?.[key.split(".")[1]] : overview.models?.[key];
      if (!pair?.provider || !pair.model || localProviders.has(pair.provider)) return [];
      return [{episode, item: {provider: pair.provider, model: pair.model, model_label: pair.model_label, role}, fields, future: true}];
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

  function grantMarkup(approvals, approval, inputs) {
    const index = approvals.push(approval) - 1;
    const {item, fields, future} = approval;
    const label = `Разрешить · ${unitTitle(item)} · ${providerName(item.provider)} · ${modelName(item)}`;
    return `<fieldset class="prod-grant"><legend>${future ? "Будущая передача" : "Передача для этой операции"}</legend>
      ${check(`grant-${index}`, label, false, "data-grant")}
      ${item.item_id ? `<small class="mono">${esc(item.item_id)}</small>` : ""}
      <div data-grant-fields hidden>${fields.map(key => check(`transfer-${index}-${key}`, transferTitles[key], false)).join("")}
        ${quoteInputs(list(inputs))}</div>
      </fieldset>`;
  }

  function estimateRows(data, scope, episode) {
    const units = new Map(list(data.plan.units).map(unit => [unit.item_id, unit]));
    return estimateItems(data, scope).map(item => {
      const status = FactoryWorkflow.mediaStatus(item, scope.bypass_permission);
      const reuse = scope.stage === "render" || item.current && !["ready", "review", "auto_review"].includes(status);
      return {episode, item, unit: units.get(item.item_id), status, reuse};
    });
  }

  function grantOptions(ctx, data, scope, episode) {
    if (scope.stage === "render") return [];
    const known = data.plan && data.preview ? estimateRows(data, scope, episode).flatMap(({item, unit, reuse}) => {
      const permitted = !reuse && item.execution === "external" && item.model && item.provider &&
        (item.status === "ready" && Number.isFinite(item.estimate_usd) && !list(item.problems).length ||
          item.status === "waiting" && scope.mode === "full" && !list(unit?.generation_problems).length);
      return permitted ? [{episode, item, fields: grantFields(item, unit)}] : [];
    }) : [];
    return scope.mode === "full" && data.plan
      ? [...known, ...futureOptions(data.launch || data.launchSettings || ctx.overview, episode, data.plan)] : known;
  }

  function quoteItem(row) {
    const {item, unit, status, reuse, sharedWith} = row;
    const automatic = status === "auto_review";
    const cost = reuse ? "Используется принятый дубль" : automatic ? "" : item.execution === "local" ? "Локально"
      : Number.isFinite(item.estimate_usd) ? money(item.estimate_usd)
        : item.execution === "external" && item.model ? "Цена неизвестна" : "";
    const inputs = reuse && unit?.selected ? [{field: item.role, file: unit.selected.file, sha256: unit.selected.sha256,
      take_id: unit.selected.take_id}] : list(item.inputs);
    const number = unit?.n ?? item.n;
    return `<details class="prod-quote-item">
      <summary class="prod-disclosure">${icon(stageIcons[stageFor(unit || item)], 17)}
        <b>${esc(unitTitle(unit || item))}${number != null ? ` ${esc(number)}` : ""}</b>${badge(status)}
        ${cost ? `<small class="prod-quote-price">${esc(cost)}</small>` : ""}${icon("chevron-down", 16)}</summary>
      <p title="${esc(item.model)}">${esc(providerName(item.provider))} · ${esc(modelName(item))}
      ${item.version ? ` · ${esc(item.version)}` : ""}</p>
      ${item.model_reason ? `<p>${esc(item.model_reason)}</p>` : ""}
      <small class="mono">${esc(item.item_id)}</small>
      ${sharedWith ? `<p>Общий материал учтён в смете ${esc(sharedWith)}</p>` : ""}
      ${reuse && (item.reuse_reason || unit?.reuse_reason) ? `<p>${esc(item.reuse_reason || unit.reuse_reason)}</p>` : ""}
      ${errors(automatic ? unit?.problems : item.problems)}${errors(unit?.warnings, "warning")}${quoteInputs(inputs)}</details>`;
  }

  async function showEstimate(ctx, episode) {
    const scope = runScope(ctx);
    const canChoose = scope.mode === "full" && list(ctx.overview.episodes).length > 1;
    dialog(ctx, `Смета · ${FactoryWorkflow.modes[ctx.mode]}`, "",
      `<div data-estimate-series>${canChoose ? episodeFields(ctx, episode) : ""}</div>
      <div id="prod-quote" aria-live="polite"></div><div class="prod-actions">
        <button type="button" class="btn" data-close>Закрыть</button></div>`, {scope, estimate: true}, true);
    await loadEstimate(dialogData, [episode]);
  }

  async function loadEstimate(owner, episodes) {
    const {ctx, scope} = owner;
    const box = $("#prod-quote");
    const request = owner.quoteRequest = {};
    const current = () => activeDialog(owner) && owner.quoteRequest === request;
    showMessage("");
    box.innerHTML = empty(episodes.length ? "Загружаем смету…" : "Выберите хотя бы одну серию");
    if (!episodes.length) return;
    let rows;
    try {
      rows = await Promise.all(episodes.map(async episode => [episode, await get(ctx, "plan", {episode})]));
      if (rows.some(([, {plan, preview}]) => !plan || !preview || plan.plan_sha !== preview.plan_sha))
        throw new Error("План обновился. Откройте смету снова");
    } catch (error) {
      if (!current()) return;
      box.innerHTML = empty("Смета недоступна");
      showMessage(error.message, true);
      return;
    }
    if (!current()) return;
    const work = rows.map(([episode, data]) => ({episode, data, items: estimateRows(data, scope, episode)}));
    const summary = quoteSummary(work.flatMap(row => row.items));
    const budget = rows[0][1].preview.budget || {};
    const body = work.map(({episode, data, items}) => {
      const changed = items.filter(row => !row.reuse), reused = items.filter(row => row.reuse);
      return `<section class="prod-stage prod-quote-stage">
        <div class="prod-subheading">${icon("clapperboard", 18)}<h4>Серия ${esc(episode)}</h4></div>
        ${errors(data.preview.problems)}
        ${changed.map(quoteItem).join("")}
        ${reused.length ? `<details class="prod-case">${disclosure(`Используются принятые дубли · ${reused.length}`, "history")}
          ${reused.map(quoteItem).join("")}</details>` : ""}
      </section>`;
    }).join("");
    const knownLocal = `Операций · ${summary.local}${summary.frames ? ` · Кадров и референсов · ${summary.frames}` : ""}
      ${summary.seconds ? ` · ${Math.round(summary.seconds * 100) / 100} с` : ""}${summary.lines ? ` · Реплик · ${summary.lines}` : ""}`;
    box.innerHTML = `<div class="prod-quote-total">
      <div class="prod-grid"><div><b>Внешние работы · известная оценка ${money(summary.external)}</b>
      ${summary.unknown ? `<p>Операций с неизвестной ценой · ${summary.unknown}</p>` : ""}
      ${summary.waiting ? `<p>Внешние операции, ожидающие входов · ${summary.waiting}</p>` : ""}
      <p>Использование текстовых движков учитывается отдельно от этой сметы.</p>
      </div><div><b>Без оплаты внешнему API</b><p>${knownLocal}</p></div></div>
      <p>Учтено ${money(budget.spent || 0)} · зарезервировано ${money(budget.reserved || 0)} · по оценке ${money(budget.estimated || 0)}
        · остаток ${budget.left == null ? "без общего лимита" : money(budget.left)}</p>
      </div>${body}`;
  }

  function runScope(ctx, selection = {}) {
    const item = ctx.mode === "checkpoints" ? selection.item_id : null;
    const stage = ctx.mode === "checkpoints" ? selection.stage : null;
    return {mode: ctx.mode, ...(item ? {item_id: item} : {}), ...(stage ? {stage} : {}), bypass_permission: ctx.bypass};
  }

  function runActions(ctx, label, selection = {}, classes = "primary") {
    const {item_id, stage} = selection;
    const scope = runScope(ctx, selection);
    const attributes = [item_id && `data-item="${esc(item_id)}"`, stage && `data-stage-id="${esc(stage)}"`].filter(Boolean).join(" ");
    const canChoose = ctx.mode === "full" && list(ctx.overview.episodes).length > 1;
    const hasExternal = canChoose || grantOptions(ctx, ctx, scope, ctx.episode).length > 0;
    return btn("run", label, attributes, classes, "arrow-right")
      + (hasExternal ? btn("run-permissions", "Внешние разрешения", attributes, "sm ghost") : "");
  }

  function episodeFields(ctx, episode) {
    return `<fieldset class="prod-fieldset prod-episodes"><legend>Серии для прогона</legend>
      ${list(ctx.overview.episodes).map(ep => check("run-episode", ep.id, ep.id === episode,
        `value="${esc(ep.id)}"`)).join("")}</fieldset>`;
  }

  function runButtons(label, disabled = false) {
    return `<div class="prod-actions"><button type="button" class="btn ghost" data-close>Отмена</button>
      <button type="submit" class="btn primary"${disabled ? " disabled" : ""}>${esc(label)}</button></div>`;
  }

  async function openRunForm(ctx, scope, episode, permissions) {
    const canChoose = scope.mode === "full" && list(ctx.overview.episodes).length > 1;
    const unit = list(ctx.plan?.units).find(unit => unit.item_id === scope.item_id);
    const scopeLabel = unit && episode === ctx.episode ? materialInfo(ctx, unit).title
      : scope.item_id || FactoryWorkflow.forStep(scope.stage)?.title || stages[scope.stage];
    const title = permissions ? `Внешние разрешения${scopeLabel ? ` · ${scopeLabel}` : ""}` : "Запустить несколько серий";
    const lead = permissions ? "Выберите, какие материалы могут получить внешние исполнители, и задайте лимит прогона." : "";
    dialog(ctx, title, lead, `<form data-prod-form="launch">
      ${canChoose ? episodeFields(ctx, episode) : ""}
      ${permissions ? '<div id="prod-run-permissions" aria-live="polite"></div>' : runButtons("Запустить выбранные серии")}
      </form>`, {scope, permissions, canChoose, episodes: [episode]}, true);
    if (permissions) await loadPermissions(dialogData, [episode]);
  }

  async function loadPermissions(owner, episodes) {
    const {ctx, scope} = owner;
    const box = $("#prod-run-permissions");
    const request = owner.permissionRequest = {};
    const current = () => activeDialog(owner) && owner.permissionRequest === request;
    owner.snapshots = null;
    owner.options = [];
    showMessage("");
    box.innerHTML = empty(episodes.length ? "Загружаем операции для разрешений…" : "Выберите хотя бы одну серию");
    if (!episodes.length) return;
    try {
      const rows = await Promise.all(episodes.map(async episode => [episode, await get(ctx, "plan", {episode})]));
      if (!current()) return;
      if (rows.some(([, {plan, preview, launch}]) => !plan?.plan_sha || !preview?.approval_sha ||
          plan.plan_sha !== preview.plan_sha || launch && (launch.active_run ||
            launch.autonomy !== scope.mode || Boolean(launch.bypass_permission) !== scope.bypass_permission))) {
        throw new Error("План или настройки запуска изменились. Откройте разрешения снова");
      }
      owner.snapshots = Object.fromEntries(rows.map(([episode, data]) => [episode, data.preview]));
      owner.episodes = [...episodes];
      const content = rows.map(([episode, data]) => {
        const options = grantOptions(ctx, data, scope, episode);
        return `<section class="prod-stage"><h4>Серия ${esc(episode)}</h4>
          ${options.length ? options.map(option => grantMarkup(owner.options, option, option.item.inputs)).join("")
            : empty("Нет операций, для которых можно выдать разрешение")}</section>`;
      }).join("");
      box.innerHTML = content + (owner.options.length ?
        field("limit_usd", "Лимит разрешённых внешних работ, USD", "", 'type="number" min="0" step="0.0001"') : "") +
        runButtons("Запустить с разрешениями", !owner.options.length);
      syncControls(ctx);
    } catch (error) {
      if (!current()) return;
      box.innerHTML = empty("Внешние разрешения недоступны");
      showMessage(error.message, true);
    }
  }

  function cachedSnapshots(ctx, scope, episodes) {
    const preview = ctx.preview;
    if (episodes.length !== 1 || episodes[0] !== ctx.episode || !preview?.plan_sha || !preview.approval_sha ||
        preview.plan_sha !== ctx.plan?.plan_sha || ctx.previewScope?.mode !== scope.mode ||
        ctx.previewScope.bypass_permission !== scope.bypass_permission) return null;
    return {[ctx.episode]: preview};
  }

  async function startRun(ctx, scope, episodes, {owner, approvals = [], limit = null} = {}) {
    const snapshots = approvals.length ? owner.snapshots : cachedSnapshots(ctx, scope, episodes);
    const payload = launchPayload(ctx, scope, episodes, snapshots, approvals, limit);
    const response = await post("/api/production/run", payload);
    if (context?.project === ctx.project) {
      const current = context;
      current.runRequest = {};
      setRun(current, response.run);
      current.selectedStep = "";
      if (owner && activeDialog(owner)) closeDialog();
      clearTimeout(poll);
      poll = setTimeout(() => checkRun(current), 500);
    }
    if (response.task) trackTask(response.task);
  }

  async function launch(selection = {}, episode = context?.episode) {
    const ctx = context;
    if (!ctx || !active(ctx) || !episode || ctx.mode === "manual" || running(ctx) ||
        selection.mode && selection.mode !== ctx.mode) return;
    const scope = runScope(ctx, selection);
    const release = beginProjectAction(ctx.project, {kind: "production", stage: scope.stage || ctx.workflow.focus?.id, episode});
    if (!release) return;
    try { await startRun(ctx, scope, [episode]); }
    finally { release(); }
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
        const baseUnit = units.get(scene?.base_item_id) || unit;
        const preview = frame ? file : startFrame(baseUnit, units);
        const sync = syncs[scene?.sync || row.sync || "none"];
        const sound = (sounds[scene?.sound?.mode] || sounds.project)[0];
        return `<article class="prod-scene">
          ${thumbnail(ctx.project, preview, stageIcons[frame ? "storyboard" : "segments"], frame ? title : "Стартовый кадр", portrait)}
          <div class="prod-card-body">
            <header class="prod-line"><h4>${esc(title)}</h4>${unit ? unitBadge(ctx, unit) : ""}
              ${duration ? `<small class="prod-scene-duration">${icon("clock-3", 14)}${esc(duration)}</small>` : ""}</header>
            <p class="prod-scene-description">${esc(row.prompt)}</p>
            ${automaticModelInfo(baseUnit)}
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
    const text = artwork(ctx);
    if (!ctx.edits) return text + (ctx.errors.edits ? emptyState("circle-alert", "Раскадровка недоступна", ctx.errors.edits)
      : empty("Загружаем раскадровку…"));
    const {frames, segments, voice_lines: voices} = ctx.edits;
    return `<section class="prod-section">
      <div class="prod-section-head prod-page-head"><h2>Материалы серии</h2>${ctx.mode === "checkpoints" && ctx.plan?.assembly?.status === "ready"
        ? btn("audio-preview", "Свести звук для прослушивания", "", "sm", "audio-lines") : ""}</div>
      ${text}${migrationConflicts(ctx)}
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

  async function loadCatalog(ctx, refresh = false) {
    if (ctx.catalog && !refresh) return ctx.catalog;
    if (!ctx.catalogPromise) ctx.catalogPromise = get(ctx, "catalog").then(data => {
      ctx.catalog = data;
      return data;
    }).finally(() => { ctx.catalogPromise = null; });
    return ctx.catalogPromise;
  }

  const voiceProvider = (profile) => profile.provider || "voicestudio";
  const voiceEngineKey = (provider, engine) => `${provider}:${engine}`;
  const voiceEngineLabel = (profile) => `${providerName(voiceProvider(profile))} · ${profile.engine}`;
  const profileId = (profile) => profile.profile_id || profile.id;

  function wangpVoiceEngine(ctx) {
    const tts = list(ctx.catalog?.roles).find(role => role.role === "audio.tts");
    if (!tts || !wangpSupported(tts) || tts.current?.provider !== "wangp" || !tts.current.model) return null;
    const candidate = modelCandidate(tts, "wangp", tts.current.model);
    if (!canSelectModel(candidate, liveWanGP(ctx.catalog?.workers?.wangp)) ||
      !["number", "string"].includes(typeof candidate.version) || !String(candidate.version).trim()) return null;
    const caps = candidate.capabilities || {};
    const presets = [...new Set(list(caps.voices).filter(id => typeof id === "string" && id.trim()))];
    if (!presets.length) return null;
    const pinned = tts.current.capabilities || {};
    const pinnedVoices = new Set(list(pinned.voices));
    const available = tts.current.version === candidate.version && pinned.supports_direction === (caps.supports_direction === true)
      && presets.every(id => pinnedVoices.has(id));
    return {id: candidate.model, name: candidate.name, provider: "wangp", available, updateModel: !available,
      version: candidate.version, capabilities: caps, profiles: presets.map(id => ({id, revision: candidate.version}))};
  }

  function voiceEngines(ctx, saved) {
    const engines = list(ctx.catalog?.voices?.engines).map(engine => ({...engine, provider: "voicestudio",
      available: !!engine.available && !!engine.capabilities?.supports_cloning}));
    const local = wangpVoiceEngine(ctx);
    if (local) engines.push(local);
    if (saved.engine && !engines.some(engine => engine.provider === voiceProvider(saved) && engine.id === saved.engine)) {
      engines.push({id: saved.engine, provider: voiceProvider(saved), available: false});
    }
    return engines;
  }

  function voiceProfiles(ctx, engine) {
    if (!engine?.available) return [];
    return engine.provider === "wangp" ? engine.profiles : list(ctx.catalog?.voices?.profiles);
  }

  function voiceFields(ctx, saved = {}, required = true, engineKey) {
    const engines = voiceEngines(ctx, saved);
    const restored = engineKey == null ? saved : {};
    const key = engineKey ?? (saved.engine ? voiceEngineKey(voiceProvider(saved), saved.engine) : "");
    const hasWanGP = engines.some(engine => engine.provider === "wangp");
    const engine = engines.find(row => voiceEngineKey(row.provider, row.id) === key);
    const wangp = engine?.provider === "wangp";
    const stored = voiceProfiles(ctx, engine);
    const profiles = stored.map(profile => ({id: profileId(profile),
      label: profile.name && profile.name !== profileId(profile) ? `${profile.name} · ${profileId(profile)}` : profileId(profile)}));
    if (restored.profile_id && !profiles.some(profile => profile.id === restored.profile_id))
      profiles.push({id: restored.profile_id, label: `${restored.profile_id} · сохранённая привязка`, disabled: true});
    const choose = {id: "", label: "Выберите…"};
    const selected = stored.find(profile => profileId(profile) === restored.profile_id);
    const serverRevision = wangp && engine.available && (selected || !restored.profile_id) ? engine.version : selected?.revision;
    const attributes = required ? "required" : "";
    return `<div class="prod-grid">
      ${select("engine", hasWanGP ? "Движок" : "Движок VoiceStudio", [choose, ...engines.map(row => ({
        id: voiceEngineKey(row.provider, row.id), disabled: !row.available,
        label: [hasWanGP ? providerName(row.provider) : "", row.name || row.id,
          row.provider === "voicestudio" && row.name && row.name !== row.id ? row.id : "",
          !row.available ? "недоступен" : ""].filter(Boolean).join(" · "),
      }))], key, attributes)}
      ${select("profile_id", wangp ? "Голос WanGP" : "ID сохранённого профиля", [
        engine ? choose : {id: "", label: "Сначала выберите движок"}, ...profiles,
      ], restored.profile_id, `${attributes}${profiles.length ? "" : " disabled"}`)}
      ${field("revision", "Ревизия привязки", serverRevision ?? restored.revision ?? "1",
        `${attributes}${wangp || serverRevision != null ? " readonly" : ""}`)}
      </div><p data-revision-hint class="muted"${engine && !wangp && serverRevision == null ? "" : " hidden"}>
      Если VoiceStudio не сообщает ревизию, укажите её вручную. После изменения профиля увеличьте ревизию.
      ${ctx.bypass ? "Новая проба будет принята автоматически во время прогона." : "Подтвердите новую пробу."}</p>
      ${engines.some(row => row.updateModel) ? '<p class="muted">Обновите привязку модели озвучки WanGP на вкладке «Модели», чтобы выбрать её голос.</p>' : ""}
      ${!wangp && !list(ctx.catalog?.voices?.profiles).length && (engine || !hasWanGP)
        ? '<p class="muted">Откройте VoiceStudio и снова откройте форму, чтобы обновить список профилей.</p>' : ""}`;
  }

  function readProfile(ctx, form, existing = {}) {
    const engine = voiceEngines(ctx, existing).find(row => voiceEngineKey(row.provider, row.id) === value(form, "engine"));
    const profile = voiceProfiles(ctx, engine).find(row => profileId(row) === value(form, "profile_id"));
    if (!engine?.available || !profile) throw new Error("Выберите доступный движок и голос из его списка");
    const revision = profile.revision ?? value(form, "revision").trim();
    if (!String(revision).trim()) throw new Error("Укажите ревизию сохранённого профиля");
    const sameProvider = voiceProvider(existing) === engine.provider;
    const sameEngine = sameProvider && existing.engine === engine.id;
    const sameProfile = sameProvider && existing.profile_id === profileId(profile);
    const engineVersion = engine.version ?? (sameEngine ? existing.engine_version : null);
    const profileSha = profile.sha256 ?? (sameProfile ? existing.profile_sha : null);
    return {provider: engine.provider, engine: engine.id, profile_id: profileId(profile),
      revision,
      ...(engineVersion != null ? {engine_version: engineVersion} : {}),
      ...(engine.provider === "voicestudio" && profileSha ? {profile_sha: profileSha} : {}),
      supports_direction: engine.capabilities?.supports_direction === true,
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
            <div class="prod-unit-info"><div class="prod-line"><h3>${esc(name)}</h3>${unit ? unitBadge(ctx, unit) : ""}</div>
              <p>${voice ? `${esc(voiceEngineLabel(voice))} · ${esc(voice.profile_id)}` : "Голос ещё не выбран"}</p>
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
            ${unit?.status === "ready" && ctx.mode === "checkpoints" ? runActions(ctx, "Запустить пробу", {item_id: unit.item_id}, "sm primary") : ""}
          </div></article>`;
      }).join("")}</div>
      <div class="prod-subheading">${icon("list-ordered", 19)}<h3>Очередь голосов</h3></div>
      ${list(edits.voice_queue).length ? `<ol class="prod-queue-display">${edits.voice_queue.map(profile =>
        `<li><b>${esc(profile.profile_id)}</b><span>${esc(voiceEngineLabel(profile))}</span></li>`).join("")}</ol>`
        : emptyState("list-ordered", "Очередь пуста", "Добавьте сохранённые профили для новых говорящих персонажей в полном прогоне.")}
      </section>`;
  }

  async function profileDialog(ctx, id) {
    const request = ++dialogRequest;
    await loadCatalog(ctx, true);
    if (!active(ctx) || request !== dialogRequest) return;
    const saved = ctx.edits?.voice_profiles?.[id] || {};
    dialog(ctx, id === "narrator" ? "Голос диктора" : `Голос · ${ctx.edits?.characters?.[id]?.name || id}`,
      ctx.bypass ? "Выберите движок и голос." : "Выберите движок и голос. Новую версию голоса сначала подтверждают по пробе.",
      `<form data-prod-form="profile"><div data-voice-fields>${voiceFields(ctx, saved)}</div>
        <div class="prod-actions">${saved.profile_id ? btn("clear-profile", "Снять привязку", "", "ghost danger") : ""}
        <button type="button" class="btn ghost" data-close>Отмена</button>${submit("Сохранить голос")}</div></form>`,
      {id, saved, revision: ctx.edits.revision});
  }

  function queueRow(profile, index) {
    return `<li data-queue-row data-index="${index}"><span class="mono">${esc(profile.profile_id)}</span><span>${esc(voiceEngineLabel(profile))}</span>
      <div class="prod-actions">${btn("move-row", "Выше", 'data-shift="-1" data-row-type="queue"')}
      ${btn("move-row", "Ниже", 'data-shift="1" data-row-type="queue"')}
      ${btn("remove-row", "Убрать", 'data-row-type="queue"', "sm ghost")}</div></li>`;
  }

  async function queueDialog(ctx) {
    const request = ++dialogRequest;
    await loadCatalog(ctx, true);
    if (!active(ctx) || request !== dialogRequest) return;
    const queue = [...list(ctx.edits?.voice_queue)];
    dialog(ctx, "Очередь голосов", "Профили назначаются новым говорящим персонажам по порядку. Уже назначенные голоса сохраняются.",
      `<form data-prod-form="queue">
      <ol data-queue-rows class="prod-queue-edit">${queue.map(queueRow).join("")}</ol>
      <details class="prod-case">${disclosure("Добавить голос", "mic")}
      <div data-voice-fields>${voiceFields(ctx, {}, false)}</div>${btn("queue-add", "Добавить в очередь")}</details>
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

  const wangpSupported = (role) => role.wangp_supported !== false;
  const localCatalogRow = (row) => row.provider === "wangp" && Object.hasOwn(row, "local_available");
  const liveWanGP = (worker) => worker?.status === "idle" && !worker.error && !worker.catalog_error && !worker.cached;
  const canUseWanGP = (ctx) => liveWanGP(ctx?.catalog?.workers?.wangp) &&
    liveWanGP(ctx.worker || ctx.catalog.workers.wangp) && !ctx.modelError;

  function workerPanel(ctx, catalog, pending = false) {
    const worker = ctx.worker || {status: "unavailable"};
    const disabled = pending ? " disabled" : "";
    const local = list(catalog?.roles).filter(wangpSupported).flatMap(role => list(role.candidates).filter(localCatalogRow));
    const cached = worker.cached || catalog?.workers?.wangp?.cached;
    const problems = [...new Set([worker.error, worker.catalog_error, ctx.modelError].filter(Boolean))];
    const messages = {
      starting: "Список моделей обновится после запуска.",
      stopping: "Список моделей обновится после остановки.",
      busy: "Дождитесь результата или запросите отмену задания в прогоне.",
      stopped: "Запустите WanGP, чтобы обновить каталог и проверить веса.",
      unavailable: "Запустите WanGP, чтобы загрузить список моделей.",
    };
    let message = pending && worker.status === "idle" ? "Проверяем каталог WanGP…" : messages[worker.status];
    if (!pending && canUseWanGP(ctx)) {
      const groups = new Set(local.map(localModelGroup));
      if (!local.length) message = "В каталоге WanGP нет моделей для этих задач.";
      else if (groups.has("missing") || groups.has("partial")) {
        message = `${groups.has("ready") ? "" : "Готовых моделей пока нет. "}Установите файлы модели в WanGP, затем обновите список.`;
      }
    }
    return `<section class="prod-worker"><div class="prod-section-head">
      <div class="prod-line"><span class="prod-stage-icon">${icon("cpu", 18)}</span><h3>WanGP</h3>${badge(worker.status,
        worker.status === "idle" ? "Запущен" : statusText(worker.status))}
        ${worker.version ? `<small>Версия ${esc(worker.version)}</small>` : ""}</div>
      <div class="prod-actions">
        ${worker.status === "idle" ? btn("worker", "Остановить WanGP", `data-operation="stop"${disabled}`, "sm danger")
          : worker.status === "busy" ? btn("show-run", "Открыть прогон") : workerTransitions.has(worker.status) ? ""
          : btn("worker", "Запустить WanGP", `data-operation="start"${disabled}`, "sm", "play")}
        ${btn("refresh-models", "Обновить список", "", "sm ghost", "refresh-cw")}
      </div></div>
      ${errors(problems)}
      ${cached ? '<p class="muted">Показан последний каталог. Готовность моделей предстоит проверить.</p>' : ""}
      ${message ? `<p class="muted">${esc(message)}</p>` : ""}</section>`;
  }

  const wangpDefaultRoles = new Set(["image", "video", "audio.music", "audio.sfx", "audio.foley", "audio.lipsync"]);
  const modelNameOrder = new Intl.Collator("ru", {numeric: true, sensitivity: "base"});
  const modelGrades = {"1": "1 · Черновик", "2": "2 · Базовая", "3": "3 · Хорошая", "4": "4 · Сильная",
    "5": "5 · Подтверждённая", special: "Специализированная", unknown: "Нет оценки"};
  const modelFits = {fits: "Хватит памяти", trial: "На пределе", heavy: "Мало памяти",
    incompatible: "GPU не подходит", unknown: "Нет оценки"};
  const modelGrade = profile => Object.hasOwn(modelGrades, profile?.quality) ? String(profile.quality) : "unknown";
  const modelFit = profile => Object.hasOwn(modelFits, profile?.fit) ? profile.fit : "unknown";
  const localCatalogGroups = {ready: ["Готовые", "готово"], missing: ["Не установлены", "не установлено"],
    partial: ["Установлены частично", "установлено частично"], incompatible: ["Несовместимые с проектом", "несовместимо"],
    unavailable: ["Недоступны", "недоступно"], unsupported: ["Режим не поддерживается", "режим не поддерживается"],
    unknown: ["Готовность не подтверждена", "без проверки"]};

  function modelProvider(role) {
    const saved = role.current?.provider;
    if (saved && (saved !== "wangp" || wangpSupported(role))) return saved;
    return wangpSupported(role) && wangpDefaultRoles.has(role.role) ? "wangp" : "";
  }

  const savedModel = (role, provider) => provider !== "voicestudio" && provider === role.current?.provider ? role.current?.model || "" : "";
  const modelEdited = (role, provider, model) => provider !== modelProvider(role) || model !== savedModel(role, provider);
  const modelCandidate = (role, provider, model) => list(role?.candidates).find(row => row.provider === provider && row.model === model);

  function localModelGroup(row) {
    const status = row?.availability_status;
    if (["missing", "partial", "unavailable", "unsupported", "unknown"].includes(status)) return status;
    if (row?.local_available === false) return "missing";
    if (row?.local_available !== true && !(row?.local_available === null && status === "available")) return "unknown";
    return (row.compatible ?? row.selectable) ? "ready" : "incompatible";
  }

  function canSelectModel(row, wangpReady) {
    return !!row && (row.provider === "wangp"
      ? wangpReady && row.local_available === true && row.selectable === true && localModelGroup(row) === "ready"
      : row.selectable !== false);
  }

  function canSaveModel(role, provider, model, wangpReady) {
    if (!role || !provider) return false;
    if (provider !== "wangp" && !modelEdited(role, provider, model)) return false;
    if (provider === "voicestudio") return wangpSupported(role) && role.role === "audio.tts" && !model;
    if (provider === "wangp" && !wangpSupported(role)) return false;
    return !!model && canSelectModel(modelCandidate(role, provider, model), wangpReady);
  }

  function wavespeedAutoPairs(roles) {
    const pairs = {};
    for (const key of ["image", "video"]) {
      const role = roles.find(row => row.role === key);
      const auto = list(role?.candidates).find(row => row.provider === "wavespeed" && row.automatic && row.selectable);
      if (!auto) return null;
      pairs[key] = {provider: auto.provider, model: auto.model};
    }
    return pairs;
  }

  function modelSubmitLabel(role, provider, edited, canSave) {
    if (provider === "voicestudio" && wangpSupported(role) && role.role === "audio.tts") return "Использовать VoiceStudio";
    return canSave && !edited ? "Обновить привязку" : "Сохранить пару";
  }

  const localModelReason = (row) => row.reason?.replace(/^(?:Локальная модель недоступна|Файлы модели WanGP отсутствуют|Неполный комплект файлов модели WanGP)\.?\s*/u, "") || "";

  const positiveNumber = value => Number.isFinite(value) && value > 0;
  const memoryLabel = value => positiveNumber(value) ? `${numberFormat.format(value)} ГБ` : "Нет данных";
  const modelFact = (label, content, attributes = "") => `<div><dt>${esc(label)}</dt><dd ${attributes}>${esc(content)}</dd></div>`;

  function memoryRange(range) {
    const [min, max] = list(range);
    if (positiveNumber(min) && positiveNumber(max) && max > min)
      return `${numberFormat.format(min)}–${memoryLabel(max)}`;
    return memoryLabel(min ?? max);
  }

  function modelFiles(row) {
    const availability = row?.availability_status;
    if (availability === "partial") return "Комплект неполный";
    if (availability === "missing" || row?.local_available === false && !availability) return "Не установлены";
    if (row?.local_available === true) return "Установлены";
    if (availability === "available") return "Были установлены";
    return "Установка не проверена";
  }

  function modelFacts(row) {
    const profile = row?.profile;
    const grade = modelGrade(profile), fit = modelFit(profile);
    return `<dl class="prod-model-facts">
      ${modelFact("Качество", modelGrades[grade], `data-grade="${grade}"`)}
      ${modelFact("На этом ПК", modelFits[fit], `data-fit="${fit}"`)}
      ${modelFact("VRAM", memoryRange(profile?.vram))}
      ${modelFact("ОЗУ", memoryRange(profile?.ram))}
      ${modelFact("Файлы", modelFiles(row))}
      </dl>`;
  }

  function versionSummary(description) {
    if (description.length <= 160) return description;
    const firstSentence = description.match(/^.*?[.!?](?=\s|$)/u)?.[0];
    if (firstSentence && firstSentence.length <= 160) return firstSentence;
    const cut = description.lastIndexOf(" ", 155);
    return `${description.slice(0, cut > 0 ? cut : 155)}…`;
  }

  function modelVersion(row, {compact = false, open = false} = {}) {
    const {description, fit_reason, warning} = row?.profile || {};
    const text = typeof description === "string" ? description.trim() : "";
    const brief = compact ? versionSummary(text) : text;
    const rest = text.slice(brief.replace(/…$/u, "").length).trim();
    const detail = `${rest ? `<p class="prod-model-description">${esc(rest)}</p>` : ""}
      ${compact && fit_reason ? `<p class="prod-model-fit-reason">${esc(fit_reason)}</p>` : ""}
      ${compact && warning ? `<p class="prod-model-warning">${esc(warning)}</p>` : ""}`.trim();
    return `<p class="prod-model-description">${esc(brief || "Описание версии недоступно")}</p>
      ${!compact && fit_reason ? `<p class="prod-model-fit-reason">${esc(fit_reason)}</p>` : ""}
      ${!compact && warning ? `<p class="prod-model-warning">${esc(warning)}</p>` : ""}
      ${detail ? `<details class="prod-model-version" data-version-details="${esc(row.model)}"${open ? " open" : ""}>
        ${disclosure("Подробнее о версии")}${detail}</details>` : ""}`;
  }

  function localProfileRow(role, id) {
    const candidate = modelCandidate(role, "wangp", id);
    if (candidate?.profile || list(role.candidates).some(localCatalogRow)) return candidate || {model: id};
    const reference = list(role.reference_models).find(row => row.provider === "wangp" && row.model === id);
    if (!reference) return candidate || {model: id};
    return {...reference, ...candidate, profile: reference.profile};
  }

  function selectedModelProfiles(role, provider, model) {
    if (!wangpSupported(role)) return "";
    const chosen = provider === "wangp" && model;
    const saved = role.current?.provider === "wangp" && role.current.model;
    const render = (id, title) => {
      const row = localProfileRow(role, id);
      const reason = row.reason;
      return `<div class="prod-model-profile">${title ? `<h4>${esc(title)}</h4>` : ""}
        ${modelFacts(row)}${modelVersion(row)}
        ${reason ? `<p class="prod-model-fit-reason">${esc(reason)}</p>` : ""}</div>`;
    };
    return (chosen ? render(chosen, chosen === saved ? "" : localProfileRow(role, chosen).name || chosen) : "") +
      (saved && saved !== chosen ? render(saved, "Сохранённая модель WanGP") : "");
  }

  function hardwareProfile(hardware) {
    const gpu = typeof hardware?.gpu === "string" ? hardware.gpu : "";
    const cc = positiveNumber(hardware?.compute_capability) ? numberFormat.format(hardware.compute_capability) : "";
    const known = gpu || positiveNumber(hardware?.vram_gb) || positiveNumber(hardware?.ram_gb) || cc;
    return `<section class="prod-model-hardware" aria-labelledby="prod-hardware-title">
      <h4 id="prod-hardware-title">Этот ПК</h4>
      ${known ? `<dl class="prod-model-facts">
        ${modelFact("GPU", gpu || "Не определена")}
        ${modelFact("VRAM", memoryLabel(hardware.vram_gb))}
        ${modelFact("ОЗУ", memoryLabel(hardware.ram_gb))}
        ${cc ? modelFact("CUDA Compute Capability", cc) : ""}
        </dl>` : '<p class="muted">Характеристики ПК недоступны.</p>'}
      <p class="muted">Требования к памяти приблизительные и рассчитаны для WanGP с выгрузкой в ОЗУ.<br>
        Качество оценено по задаче. Для 5/5 в видео нужно прямое сравнение с Kling или Seedance.</p>
    </section>`;
  }

  function modelVersionGuide() {
    return `<details class="prod-model-guide">
      ${disclosure("Как читать названия версий")}
      <dl>
        <div><dt>Размер модели и кадра</dt><dd><b>4B, 14B, 33B</b> — миллиарды параметров, а <b>480p, 720p</b> — разрешение изображения.</dd></div>
        <div><dt>Скорость</dt><dd><b>4/8 Steps</b> — итерации генерации. <b>Distilled, Turbo, Lightning</b> — ускоренные варианты. <b>PDD</b> сокращает вычисления на шагах, <b>VDN</b> ускоряет длинные сцены.</dd></div>
        <div><dt>Семейство и веса</dt><dd><b>Base, Dev</b> обозначают версии внутри семейства. <b>Pruned</b> содержит меньше параметров. <b>GGUF Q4/Q6/Q8, FP8, INT4</b> экономят память за счёт точности весов. Поддержка зависит от GPU и загрузчика.</dd></div>
        <div><dt>Входы для видео</dt><dd><b>I2V</b> — видео из изображения, <b>T2V</b> — из текста. <b>FL2VA</b> принимает первый, последний кадр или оба, <b>Ref2VA и MSR</b> — изображения-референсы.</dd></div>
        <div><dt>Оценка качества</dt><dd><b>Специализированная</b> — модель для отдельной задачи, например фоли. <b>Нет оценки</b> — пока недостаточно данных для присвоения уровня.</dd></div>
      </dl>
    </details>`;
  }

  function groupBy(rows, keyOf) {
    const groups = new Map();
    for (const row of rows) {
      const key = keyOf(row);
      const group = groups.get(key);
      if (group) group.push(row);
      else groups.set(key, [row]);
    }
    return groups;
  }

  const catalogText = value => String(value || "").normalize("NFKC").toLocaleLowerCase("ru").replaceAll("ё", "е");

  function catalogRow(row, label, open) {
    const profile = row.profile;
    const search = catalogText([label, row.model, row.version, profile?.family].filter(Boolean).join(" "));
    return `<li class="prod-model-catalog-row" data-catalog-row data-model-id="${esc(row.model)}"
      data-model-search="${esc(search)}" data-grade="${modelGrade(profile)}" data-fit="${modelFit(profile)}">
      <strong>${esc(label)}</strong>
      ${label !== row.model && !label.endsWith(` · ${row.model}`) ? `<small class="mono">${esc(row.model)}</small>` : ""}
      ${modelFacts(row)}${modelVersion(row, {compact: true, open})}
      </li>`;
  }

  function localCatalogDetails(rows, role, state, wangpReady, labelForModel, reference) {
    if (!rows.length) return "";
    const groups = groupBy(rows, localModelGroup);
    const present = Object.entries(localCatalogGroups).filter(([key]) => groups.has(key));
    const total = rows.length;
    const counts = ["ready", "missing"].filter(key => groups.has(key)).map(key =>
      `${key === "ready" && !wangpReady ? "с весами" : localCatalogGroups[key][1]} ${groups.get(key).length}`);
    const caption = reference ? `Справочник WanGP · ${total} · установка не проверена` :
      [`Каталог WanGP · ${total}`, ...counts].join(" · ");
    const any = {id: "", label: "Все оценки"};
    return `<details class="prod-unit-details prod-model-catalog" data-model-catalog="${esc(role)}"${state.open ? " open" : ""}>
      ${disclosure(caption)}
      <div class="prod-model-filters">
        ${field("model-query", "Поиск по названию или ID", state.query, 'type="search" data-model-filter="query"')}
        ${select("model-fit", "На этом ПК", [any, ...labels(modelFits)], state.fit, 'data-model-filter="fit"')}
        ${select("model-grade", "Качество", [any, ...labels(modelGrades)], state.grade, 'data-model-filter="grade"')}
      </div>
      <p class="prod-model-catalog-count" data-model-count data-total="${total}" role="status">Показано ${total} из ${total}</p>
      <div class="prod-model-catalog-list" role="region" tabindex="0" aria-label="${reference ? "Справочник WanGP" : "Каталог WanGP"}">
      ${present.map(([key, [heading]]) => {
        const entries = groups.get(key);
        const reasons = groupBy(entries, localModelReason);
        return `<section data-model-group><h4>${reference ? "Модели WanGP" :
          key === "ready" && !wangpReady ? "С весами при последней проверке" : heading} · <span data-model-group-count>${entries.length}</span></h4>
          ${[...reasons].map(([reason, matches]) => `<div data-model-reason-group>
            ${reason ? `<p class="prod-model-group-reason">${esc(reason)}</p>` : ""}<ul>${matches.map(row =>
              catalogRow(row, labelForModel(row), state.versions?.has(row.model))).join("")}</ul></div>`).join("")}</section>`;
      }).join("")}
      <p class="prod-model-catalog-count" data-model-empty hidden>По этим фильтрам модели не найдены</p>
      </div></details>`;
  }

  function catalogFilters(catalog) {
    return Object.fromEntries($$("[data-model-filter]", catalog).map(control => [control.dataset.modelFilter, control.value]));
  }

  function applyCatalogFilters(catalog) {
    const {query, fit, grade} = catalogFilters(catalog);
    const terms = catalogText(query).match(/[\p{L}\p{N}]+/gu) || [];
    let count = 0;
    for (const group of $$("[data-model-group]", catalog)) {
      let groupCount = 0;
      for (const subsection of $$("[data-model-reason-group]", group)) {
        let visible = 0;
        for (const row of $$("[data-catalog-row]", subsection)) {
          const matches = (!fit || row.dataset.fit === fit) && (!grade || row.dataset.grade === grade) &&
            terms.every(term => row.dataset.modelSearch.includes(term));
          row.hidden = !matches;
          if (matches) visible++;
        }
        subsection.hidden = !visible;
        groupCount += visible;
      }
      group.hidden = !groupCount;
      $("[data-model-group-count]", group).textContent = groupCount;
      count += groupCount;
    }
    const counter = $("[data-model-count]", catalog);
    const message = `Показано ${count} из ${counter.dataset.total}`;
    if (counter.textContent !== message) counter.textContent = message;
    $("[data-model-empty]", catalog).hidden = count !== 0;
  }

  function rememberModelCatalog(ctx, catalog) {
    if (!catalog?.dataset?.modelCatalog) return;
    const states = ctx.modelCatalogStates ||= new Map();
    states.set(catalog.dataset.modelCatalog, {...catalogFilters(catalog), open: catalog.open,
      scroll: $(".prod-model-catalog-list", catalog).scrollTop,
      versions: new Set($$("details[data-version-details][open]", catalog).map(details => details.dataset.versionDetails)),
    });
  }

  function restoreModelCatalog(ctx, catalog) {
    const state = ctx.modelCatalogStates?.get(catalog?.dataset?.modelCatalog);
    if (!state) return;
    applyCatalogFilters(catalog);
    $(".prod-model-catalog-list", catalog).scrollTop = state.scroll;
  }

  function filterModelCatalog(control) {
    const catalog = control.closest("details[data-model-catalog]");
    if (!catalog) return;
    applyCatalogFilters(catalog);
    $(".prod-model-catalog-list", catalog).scrollTop = 0;
  }

  function modelForm(role, chosenProvider = modelProvider(role), chosenModel = savedModel(role, chosenProvider),
    {wangpReady = canUseWanGP(context), catalogState = {}} = {}) {
    const names = new Set(list(role.candidates).map(row => row.provider).filter(Boolean));
    if (role.current?.provider) names.add(role.current.provider);
    if (chosenProvider) names.add(chosenProvider);
    if (wangpSupported(role)) names.add("wangp");
    else names.delete("wangp");
    if (wangpSupported(role) && role.role === "audio.tts") names.add("voicestudio");
    const providers = [{id: "", label: "Выберите исполнителя"}, ...[...names].map(id => ({id, label: providerName(id)}))];
    const candidates = list(role.candidates).filter(row => row.provider === chosenProvider);
    const wangp = chosenProvider === "wangp" && wangpSupported(role);
    const voiceStudio = chosenProvider === "voicestudio" && wangpSupported(role) && role.role === "audio.tts";
    const local = wangp ? candidates.filter(localCatalogRow) : [];
    const referenceRows = wangp && !local.length ? list(role.reference_models).filter(row => row.provider === "wangp") : [];
    const catalog = (local.length ? local.slice() : referenceRows).sort((a, b) =>
      modelNameOrder.compare(a.name || a.model, b.name || b.model) || modelNameOrder.compare(a.model, b.model));
    const localNames = groupBy(catalog, row => row.name || row.model);
    const labelForModel = (row) => row.name && row.name !== row.model && localNames.get(row.name)?.length > 1
      ? `${row.name} · ${row.model}` : row.name || row.model;
    const selectable = wangp ? (local.length ? catalog.filter(row => canSelectModel(row, wangpReady)) : []) : candidates;
    let placeholder = "Модель не выбрана";
    if (wangp) {
      if (selectable.length) placeholder = "Выберите модель";
      else if (wangpReady) placeholder = local.length ? "Нет готовых моделей" : "Для этой роли в каталоге нет моделей";
      else placeholder = local.length ? "Готовность не подтверждена" : "Каталог пока недоступен";
    }
    const models = [{id: "", label: placeholder}, ...selectable.map(row => ({id: row.model,
      label: wangp ? labelForModel(row) : row.automatic ? row.name : `${row.name || row.model} · ${localProviders.has(row.provider)
        ? "локально" : row.price == null ? "цена неизвестна" : `${money(row.price)}${row.price_unit ? ` / ${row.price_unit}` : ""}`}`,
      disabled: !canSelectModel(row, wangpReady)}))];
    const candidate = modelCandidate(role, chosenProvider, chosenModel);
    if (chosenModel && !models.some(row => row.id === chosenModel)) {
      const group = wangp ? localModelGroup(candidate) : "unavailable";
      const availability = {missing: "не установлена", partial: "установлена частично", incompatible: "несовместима",
        unknown: "без проверки"}[group] || "недоступна";
      const shown = wangp ? localProfileRow(role, chosenModel) : candidate;
      models.push({id: chosenModel, label: `${shown?.name || chosenModel} · ${availability}`, disabled: true});
    }
    const selectionId = `prod-model-selection-${esc(role.role)}`;
    const selectedLabel = chosenModel ? models.find(row => row.id === chosenModel)?.label : "";
    const edited = modelEdited(role, chosenProvider, chosenModel);
    const canSave = canSaveModel(role, chosenProvider, chosenModel, wangpReady);
    const saved = role.current?.model || role.current?.provider === "voicestudio";
    const currentName = (role.current?.provider === "wangp" ? localProfileRow(role, role.current.model) :
      modelCandidate(role, role.current?.provider, role.current?.model))?.name || role.current?.model;
    const savedLabel = ["Сохранено", providerName(role.current?.provider), currentName].filter(Boolean).join(" · ");
    const roleIcon = {image: "image", video: "film", "audio.tts": "mic", "audio.music": "music-2",
      "audio.sfx": "audio-lines", "audio.foley": "volume-2", "audio.lipsync": "mic"}[role.role] || "cpu";
    return `<section class="prod-stage prod-model" data-model-card="${esc(role.role)}"><header class="prod-model-head">
      <span class="prod-stage-icon">${icon(roleIcon, 18)}</span>
      <div><h3>${esc(role.label)}</h3>${saved ? `<p class="muted">${esc(savedLabel)}</p>` : ""}</div></header>
      <form data-prod-form="model" data-model-role="${esc(role.role)}">
        <div class="prod-grid">${select("provider", "Исполнитель", providers, chosenProvider)}
          <div class="prod-model-choice">
            ${voiceStudio ? `<p class="muted">Голос выбирается в профиле говорящего на вкладке «Голоса». Здесь можно выбрать WanGP.</p>`
              : select("model", "Модель", models, chosenModel, `aria-describedby="${selectionId}" title="${esc(selectedLabel)}" ${
                chosenProvider && (!wangp || selectable.length) ? "" : "disabled"}`)}
            <small id="${selectionId}" data-model-selection${edited ? "" : " hidden"}>Не сохранено</small>
          </div></div>
        <div data-model-profile>${selectedModelProfiles(role, chosenProvider, chosenModel)}</div>
        <div data-capabilities>${modelCapabilities(candidate, role.role)}</div>
        <div class="prod-actions">${btn("model-reset", "Отмена", edited ? "" : "disabled", "ghost")}${
          submit(modelSubmitLabel(role, chosenProvider, edited, canSave), canSave ? "" : " disabled")}</div>
      </form>
      ${wangp ? localCatalogDetails(catalog, role.role, catalogState, wangpReady, labelForModel, Boolean(referenceRows.length)) :
        !voiceStudio && candidates.some(row => row.reason) ? `<details class="prod-unit-details">${disclosure("Причины недоступности")}
          ${errors(candidates.filter(row => row.reason).map(row => `${row.name || row.model} · ${row.reason}`))}</details>` : ""}
      </section>`;
  }

  function modelCapabilities(candidate, role) {
    if (!candidate) return "";
    if (candidate.automatic) return `<p class="prod-unit-facts">WaveSpeed выбирает модель для каждого материала. Выбор и его причина видны в этапах.</p>`;
    const caps = candidate.capabilities || {};
    const choices = {
      video: [["Стартовый кадр", caps.supports_start_frame], ["Конечный кадр", caps.supports_end_frame ?? candidate.start_end],
        ["Референсы", caps.supports_refs ?? candidate.refs], ["Управление по WAV", caps.supports_audio_input], ["LoRA", caps.supports_lora]],
      image: [["Референсы", caps.supports_refs ?? candidate.refs], ["LoRA", caps.supports_lora]],
      "audio.tts": [["Ремарки к репликам", caps.supports_direction]],
      "audio.foley": [["Звук по видео", caps.supports_video_input]],
      "audio.lipsync": [["Готовое видео", caps.supports_video_input], ["Запись речи", caps.supports_audio_input]],
    };
    const known = (choices[role] || []).filter(([,supported]) => typeof supported === "boolean");
    const frameInfo = [];
    if (role === "video") {
      if (Number.isFinite(caps.fps) && caps.fps > 0) frameInfo.push(`${numberFormat.format(caps.fps)} кадр/с`);
      if (Number.isInteger(caps.frames_steps) && caps.frames_steps > 0 && Number.isInteger(caps.frames_offset)) {
        frameInfo.push(`Число кадров с шагом ${caps.frames_steps} и сдвигом ${caps.frames_offset}`);
      }
    }
    return known.length || frameInfo.length ? `<ul class="prod-capabilities" aria-label="Возможности модели">${known.map(([label, supported]) =>
      `<li data-supported="${supported}" title="${supported ? "Доступно" : "Недоступно"}">
        ${icon(supported ? "check" : "minus", 14)}<span>${label}<span class="prod-sr-only"> · ${supported ? "доступно" : "недоступно"}</span></span></li>`).join("")}${
      frameInfo.map(info => `<li>${esc(info)}</li>`).join("")}</ul>` : "";
  }

  function displayModels(ctx, catalog, root) {
    const roles = list(catalog.roles);
    const drafts = new Map();
    if (ctx.renderedModelRoles) {
      for (const form of $$("form[data-model-role]", root)) {
        const role = ctx.renderedModelRoles.find(row => row.role === form.dataset.modelRole);
        const latest = roles.find(row => row.role === form.dataset.modelRole);
        if (!role || !latest) continue;
        const latestProvider = modelProvider(latest);
        if (modelEdited(role, latestProvider, savedModel(latest, latestProvider))) continue;
        const provider = value(form, "provider"), model = value(form, "model");
        if (modelEdited(role, provider, model)) drafts.set(role.role, {provider, model});
      }
    }
    const catalogs = "details[data-model-catalog]";
    const focused = document.activeElement;
    const filter = focused?.dataset?.modelFilter;
    const focusedRole = filter && focused.closest(catalogs)?.dataset.modelCatalog;
    const selection = filter === "query" ? [focused.selectionStart, focused.selectionEnd] : null;
    for (const details of $$(catalogs, root)) rememberModelCatalog(ctx, details);
    const wangpReady = canUseWanGP(ctx);
    const auto = wavespeedAutoPairs(roles);
    const autoEnabled = auto && roles.every(row => !auto[row.role] || !modelEdited(row, auto[row.role].provider, auto[row.role].model));
    const text = catalog.text;
    state.textChoice = text ? {engine: text.engine, model: text.model, effort: text.effort} : null;
    root.innerHTML = `<div class="production prod-model-page"><div class="prod-section-head prod-page-head"><h2>Исполнители и модели</h2></div>
      ${text ? textModelsBlock(text) : ""}
      <div class="prod-subheading">${icon("layers", 19)}<h3>Медиа</h3></div>
      <div id="prod-worker" aria-live="polite">${workerPanel(ctx, catalog)}</div>
      ${hardwareProfile(catalog.hardware)}
      ${modelVersionGuide()}
      ${auto ? `<form data-prod-form="models-auto" class="prod-actions prod-model-auto">
        <span class="muted">WaveSpeed — платный сервис.</span>
        ${submit(autoEnabled ? "Автоподбор для кадров и отрезков включён" : "Включить WaveSpeed Авто для кадров и отрезков",
          autoEnabled ? " disabled" : "")}</form>` : ""}
      <div class="prod-models">${roles.map(role => {
        const draft = drafts.get(role.role);
        return modelForm(role, draft?.provider, draft?.model, {wangpReady, catalogState: ctx.modelCatalogStates?.get(role.role)});
      }).join("")}</div></div>`;
    ctx.renderedModelRoles = roles;
    for (const details of $$(catalogs, root)) restoreModelCatalog(ctx, details);
    if (focusedRole) {
      const replacement = $(`[data-model-catalog="${CSS.escape(focusedRole)}"] [data-model-filter="${CSS.escape(filter)}"]`, root);
      replacement?.focus({preventScroll: true});
      if (selection) replacement?.setSelectionRange(...selection);
    }
  }

  const modelsVisible = (ctx) => active(ctx) && state.tab === "models";

  function displayWorker(ctx, pending = false) {
    const root = $("#prod-worker");
    if (root) root.innerHTML = workerPanel(ctx, ctx.catalog, pending);
  }

  function replaceModelCard(form, role, provider, model) {
    const card = form.closest("[data-model-card]");
    const ctx = context;
    rememberModelCatalog(ctx, $("details[data-model-catalog]", card));
    card.outerHTML = modelForm(role, provider, model, {catalogState: ctx.modelCatalogStates?.get(role.role)});
    restoreModelCatalog(ctx, $(`[data-model-catalog="${CSS.escape(role.role)}"]`));
  }

  function lockWanGPCards(ctx, root) {
    for (const form of $$("form[data-model-role]", root)) {
      const role = list(ctx.renderedModelRoles).find(row => row.role === form.dataset.modelRole);
      if (role && value(form, "provider") === "wangp") replaceModelCard(form, role, "wangp", value(form, "model"));
    }
  }

  function models(ctx = context, options) {
    if (!ctx || !modelsVisible(ctx)) return;
    if (!ctx.modelsRequest) {
      clearTimeout(ctx.workerPoll);
      ctx.modelsRequest = updateModels(ctx, options).finally(() => { ctx.modelsRequest = null; });
    }
    return ctx.modelsRequest;
  }

  async function updateModels(ctx, {operation, probe = false} = {}) {
    const root = $("#tab-models");
    const button = $('button[data-prod="worker"]', root);
    const wasDisabled = button?.disabled;
    if (button) button.disabled = true;
    if (!ctx.renderedModelRoles) root.innerHTML = empty("Загружаем исполнителей и модели…");
    const wasReady = canUseWanGP(ctx);
    let delay = 1000;
    try {
      if (operation || probe) {
        ctx.worker = operation ? await send(ctx, "worker", {operation}) : await get(ctx, "worker");
        if (!modelsVisible(ctx)) return;
        const transitioning = workerTransitions.has(ctx.worker.status);
        displayWorker(ctx, !transitioning);
        if (wasReady && !canUseWanGP(ctx)) lockWanGPCards(ctx, root);
        if (transitioning) return;
      }
      const catalog = await loadCatalog(ctx, true);
      ctx.worker = catalog.workers?.wangp;
      ctx.modelError = "";
      if (modelsVisible(ctx)) displayModels(ctx, catalog, root);
    } catch (error) {
      delay = 4000;
      if (!modelsVisible(ctx)) return;
      ctx.modelError = error.message;
      if (!ctx.renderedModelRoles) {
        root.innerHTML = `<div class="production">${emptyState("circle-alert", "Каталог недоступен", error.message)}
          ${btn("refresh-models", "Обновить список", "", "sm ghost", "refresh-cw")}</div>`;
      } else {
        displayWorker(ctx);
        if (wasReady) lockWanGPCards(ctx, root);
      }
    } finally {
      if (button) button.disabled = wasDisabled;
      if (modelsVisible(ctx)) syncControls(ctx);
      if (modelsVisible(ctx) && workerTransitions.has(ctx.worker?.status)) {
        ctx.workerPoll = setTimeout(() => models(ctx, {probe: true}), delay);
      }
    }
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
    return `<section class="prod-section"><div class="prod-section-head prod-page-head"><h2>История сборок</h2></div>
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
    updateMarkup(root, `<div class="prod-preview"><div class="prod-line"><b>Сведение для прослушивания</b>
      ${badge(task.status)}</div>${task.status === "done"
        ? player(ctx.project, file, "Сведённый звук эпизода", {revision: task.id || task.task_id || ctx.audioPreview.at})
        : task.status === "running" ? "<p>Сводим принятые дорожки…</p>" : errors(task.lines?.slice(-4))}</div>`);
  }

  async function audioPreview(ctx) {
    const assemblySha = ctx.plan?.assembly?.input_sha;
    const preview = await send(ctx, "audio-preview");
    if (active(ctx)) ctx.audioPreview = {...preview, assemblySha, at: Date.now()};
    trackTask(preview.task);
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
      ${ctx.bypass ? "" : candidates.map(take => `<article class="prod-review-card">${comparisonCard(ctx, withAttempt(take), "Новый дубль", selected, "Кандидат")}
        <form data-prod-form="decide" data-take="${esc(take.take_id)}" class="prod-decision">
        ${field("reason", "Примечание или причина отклонения", "")}
        <div class="prod-actions">
          <button type="submit" class="btn primary sm" value="accept" ${take.input_sha && take.input_sha === unit?.input_sha ? "" : "disabled"}>Принять</button>
          <button type="submit" class="btn sm" value="accept-notes" ${take.input_sha && take.input_sha === unit?.input_sha ? "" : "disabled"}>Принять с замечаниями</button>
          <button type="submit" class="btn sm danger" value="reject">Отклонить</button>
        </div></form></article>`).join("")}</div>
      ${archive.length ? `<details class="prod-case">${disclosure(`Прежние дубли · ${archive.length}`, "history")}
        <div class="prod-compare">${archive.map(take => comparisonCard(ctx, withAttempt(take), "Прежний дубль", ctx.bypass ? null : selected)).join("")}</div></details>` : ""}
      ${errors(unit?.problems)}
      ${!ctx.bypass && oldTake(history) && (unit?.input_sha || list(history.migration_choices).length)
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
          ${submit(ctx.bypass ? "Загрузить файл" : "Загрузить для приёмки")}</form>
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
    dialog(ctx, `Дубли · ${material}`, ctx.bypass ? "" : "Сравните выбранный файл с кандидатом и проверьте версии входов.",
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
      await loadProject({refreshText: false});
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
    if (action === "model" || action === "models-auto") {
      const ctx = context;
      if (!ctx || !active(ctx)) return;
      const roles = list(ctx.catalog?.roles);
      let changes;
      if (action === "models-auto") {
        changes = wavespeedAutoPairs(roles);
        if (!changes) throw new Error("Автоподбор WaveSpeed недоступен для кадров или отрезков");
      } else {
        const provider = value(form, "provider");
        if (!provider) throw new Error("Выберите исполнителя");
        const model = value(form, "model");
        const role = roles.find(row => row.role === form.dataset.modelRole);
        if (!canSaveModel(role, provider, model, canUseWanGP(ctx))) throw new Error("Выберите готовую модель для этого исполнителя");
        const pair = {provider, model: model || null};
        if (!modelEdited(role, provider, model) && role.current?.tier) pair.tier = role.current.tier;
        changes = {[role.role]: pair};
      }
      await post("/api/models", {project: ctx.project, models: changes});
      if (active(ctx)) {
        toast(action === "models-auto" ? "Автоподбор включён для кадров и отрезков" : "Пара сохранена");
        await loadProject();
      }
      return;
    }
    if (action === "settings") {
      const ctx = context;
      if (!ctx || !active(ctx)) return;
      const settings = {project: ctx.project, resolution: value(form, "resolution").trim(),
        fps: optionalNumber(form, "fps"), num_frames: optionalNumber(form, "num_frames"),
        segment_seconds: optionalNumber(form, "segment_seconds"), budget_usd: optionalNumber(form, "budget_usd")};
      const saved = await post("/api/settings", settings);
      if (active(ctx)) { closeDialog(); await loadProject(); toast("Настройки сохранены"); errorsToToast(saved.warnings); }
      return;
    }
    const data = dialogData;
    if (!activeDialog(data)) throw new Error("Проект или серия изменились. Откройте форму заново");
    const ctx = data.ctx;
    if (action === "launch") {
      if (data.scope.mode !== ctx.mode || data.scope.bypass_permission !== ctx.bypass)
        throw new Error("Настройки запуска изменились. Откройте форму снова");
      const episodes = data.canChoose ? checkedValues(form, "run-episode") : data.episodes;
      if (!episodes.length) throw new Error("Выберите хотя бы одну серию");
      if (data.permissions && (!data.snapshots || episodes.length !== data.episodes.length ||
          episodes.some(episode => !Object.hasOwn(data.snapshots, episode))))
        throw new Error("Дождитесь загрузки разрешений для выбранных серий");
      const approvals = data.permissions ? permitChoices(form, data.options) : [];
      if (data.permissions && !approvals.length) throw new Error("Выберите внешние операции и входы");
      const limit = optionalNumber(form, "limit_usd");
      if (approvals.length && (limit === null || !Number.isFinite(limit) || limit < 0))
        throw new Error("Укажите лимит внешних работ в USD");
      showMessage("Запускаем…");
      await startRun(ctx, data.scope, episodes, {owner: data, approvals, limit});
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
      if (ctx.bypass || !submitter?.value) return;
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
      toast(ctx.bypass ? "Файл добавлен для автоматической приёмки" : "Кандидат добавлен в приёмку");
      await refreshHistory(data);
    } else if (action === "legacy") {
      if (ctx.bypass) return;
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

  async function stopTask(ctx) {
    const task = state.task;
    if (task?.project !== ctx.project || !taskIsActive(task) || task.kind === "production"
        || ctx.stopRequest || cancelledTasks.has(task.id)) return;
    if (task.kind === "references" && referencesPanel) { await referencesPanel.cancel(task); return; }
    ctx.stopRequest = {taskId: task.id};
    syncActivity();
    try {
      const response = await post("/api/cancel", {task_id: task.id});
      if (response.task && state.task?.id === task.id) {
        if (response.cancelled && taskIsActive(response.task)) cancelledTasks.add(task.id);
        if (taskIsActive(response.task)) trackTask(response.task);
        else await pollTask();
      }
    } finally { ctx.stopRequest = null; syncActivity(); }
  }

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
      if (section !== button.dataset.section && ctx.timelineNode) timeline()?.closeFullscreen?.(ctx.timelineNode);
      section = button.dataset.section;
      if (state.tab !== "pipe") $('.tab[data-tab="pipe"]').click();
      updateMarkup($("#prod-navigation"), navigation(ctx));
      syncActivity();
      $(".workspace")?.scrollTo?.({top: 0});
    } else if (action === "step") {
      ctx.selectedStep = button.dataset.stepId === ctx.workflow.focus?.id ? "" : button.dataset.stepId;
      syncActivity();
      const heading = $("#workflow-step-title");
      heading?.focus?.({preventScroll: true});
      heading?.scrollIntoView?.({block: "nearest"});
    } else if (action === "production-settings") dialog(ctx, "Настройки производства", "", settingsForm(ctx), {}, true);
    else if (action === "refresh-activity") await pollTask({hydrate: true});
    else if (action === "running-episode") {
      if (state.tab !== "pipe") await activateTab("pipe");
      const control = $$("#episodes [data-episode]").find(node => node.dataset.episode === button.dataset.episodeId);
      control?.click();
    }
    else if (action === "next-text") {
      if (ctx.mode !== "checkpoints") return;
      const row = ctx.workflow.rows.find(row => row.id === button.dataset.stepId);
      if (!row?.canGenerate || row.group !== "text") return;
      const prompt = $("#prompt");
      const draft = prompt.value;
      const episode = ["research", "story"].includes(row.id) ? null : ctx.episode;
      const started = await runTextStage(row.id, draft.trim(), episode);
      if (started === true && state.project === ctx.project && prompt.value === draft) {
        prompt.value = "";
        renderFactCheckComposer();
      }
    } else if (action === "custom-request") {
      openTextRequest();
    } else if (action === "artifact") await showArtifact(button.dataset.file, artifactTitle(button.dataset.file));
    else if (action === "report") await showFactCheckReport();
    else if (action === "estimate") await showEstimate(ctx, button.dataset.episodeId || ctx.episode);
    else if (["run", "run-episodes", "run-permissions"].includes(action)) {
      const {item, stageId, episodeId} = button.dataset;
      const selection = {item_id: item, stage: stageId};
      const episode = episodeId || ctx.episode;
      if (action === "run") await launch(selection, episode);
      else if (ctx.mode === "full" || ctx.mode === "checkpoints" && action === "run-permissions")
        await openRunForm(ctx, runScope(ctx, selection), episode, action === "run-permissions");
    } else if (action === "cancel-task") await stopTask(ctx);
    else if (action === "cancel-run" && !ctx.stopRequest && (ctx.run?.status === "active" || canFinishStop(ctx))) {
      const finishing = canFinishStop(ctx);
      dialog(ctx, finishing ? "Завершить остановку?" : "Остановить прогон?",
        finishing ? "Пульт сверит незавершённые попытки и повторит запрос остановки."
          : "Пульт запросит отмену у исполнителя и покажет её результат.",
        `<div class="prod-actions"><button type="button" class="btn ghost" data-close>Продолжить</button>
          ${btn("cancel-run-confirm", finishing ? "Завершить остановку" : "Остановить", "", "danger")}</div>`, {runId: ctx.run.run_id});
    } else if (action === "cancel-run-confirm") {
      if (!activeDialog(data) || data.runId !== ctx.run?.run_id || ctx.stopRequest) return;
      ctx.stopRequest = {runId: data.runId};
      syncActivity();
      try {
        const result = await send(ctx, "cancel", {run_id: data.runId});
        if (active(ctx)) {
          if (activeDialog(data)) closeDialog();
          await checkRun(ctx);
        }
        if (result.task && state.task?.id === result.task.id && taskIsActive(result.task)) trackTask(result.task);
      } finally { ctx.stopRequest = null; syncActivity(); }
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
    else if (action === "accept-candidate") {
      if (ctx.bypass) return;
      const {unit, take} = ctx.inlineReview || {};
      if (!unit || take?.take_id !== button.dataset.take || unit.item_id !== button.dataset.item) return;
      await send(ctx, "decide", decisionPayload(unit.item_id, take, "accept", ""));
      ctx.inlineReview = null;
      await loadProject({refreshText: false});
    }
    else if (["history", "attempt"].includes(action)) await historyDialog(ctx, button.dataset.item, button.dataset.episodeId || ctx.episode);
    else if (action === "profile") await profileDialog(ctx, button.dataset.key);
    else if (action === "clear-profile") await edit(data, "voice_profile", data.id, {profile: null});
    else if (action === "queue") await queueDialog(ctx);
    else if (action === "queue-add") {
      const row = readProfile(ctx, form);
      if ($$("[data-queue-row]", form).some(node => {
        const previous = data.queue[Number(node.dataset.index)];
        return voiceProvider(previous) === row.provider && previous.engine === row.engine && previous.profile_id === row.profile_id;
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
      dialog(ctx, "Журнал работы", "", runLog(ctx), {log: true}, true);
    } else if (action === "refresh-models") await models(ctx);
    else if (action === "worker") await models(ctx, {operation: button.dataset.operation});
    else if (action === "model-reset") {
      const role = list(ctx.catalog?.roles).find(role => role.role === form.dataset.modelRole);
      if (!role) return;
      replaceModelCard(form, role);
      $(`[data-model-card="${CSS.escape(role.role)}"] select[name="provider"]`)?.focus();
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
    const ctx = context;
    if (!ctx || !active(ctx) || form.dataset.busy || button?.disabled || running(ctx)) return;
    const action = form.dataset.prodForm;
    const launching = action === "launch" && activeDialog(dialogData);
    const release = beginProjectAction(ctx.project, launching
      ? {kind: "production", stage: dialogData.scope.stage || ctx.workflow.focus?.id, episode: ctx.episode} : {});
    if (!release) return;
    form.dataset.busy = "true";
    try { await handleSubmit(form, button); }
    catch (error) {
      if (error.status === 409) await pollTask({hydrate: true});
      if (active(ctx)) showMessage(error.message, true);
    } finally { delete form.dataset.busy; release(); }
  });

  document.addEventListener("click", async event => {
    const button = event.target.closest("button[data-prod]");
    if (!button || button.disabled) return;
    event.stopImmediatePropagation();
    if (pendingButtons.has(button)) return;
    const ctx = context;
    const action = button.dataset.prod;
    const write = writeActions.has(action);
    if (ctx && write && running(ctx)) return;
    const release = immediateWrites.has(action) && ctx
      ? beginProjectAction(ctx.project, action === "audio-preview" ? {kind: "audio_preview", stage: "audio", episode: ctx.episode} : {}) : null;
    if (immediateWrites.has(action) && !release) return;
    const lock = !["step", "section"].includes(action);
    if (lock) {
      pendingButtons.add(button);
      button.setAttribute?.("aria-disabled", "true");
    }
    try { await click(button); }
    catch (error) {
      if (error.status === 409 && ctx && active(ctx)) await pollTask({hydrate: true});
      if (!ctx || active(ctx)) showMessage(error.message, true);
    }
    finally {
      release?.();
      if (lock) {
        pendingButtons.delete(button);
        button.removeAttribute?.("aria-disabled");
      }
    }
  });

  document.addEventListener("input", event => {
    if (event.target.dataset?.modelFilter === "query") filterModelCatalog(event.target);
  });

  document.addEventListener("change", async event => {
    const control = event.target;
    if (["fit", "grade"].includes(control.dataset?.modelFilter)) {
      filterModelCatalog(control);
      return;
    }
    if (control.name === "run-episode" && activeDialog(dialogData)) {
      const owner = dialogData;
      const estimate = control.closest("[data-estimate-series]");
      if (estimate && owner.estimate) return loadEstimate(owner, checkedValues(estimate, "run-episode"));
      const launch = control.closest('form[data-prod-form="launch"]');
      if (launch && owner.permissions) return loadPermissions(owner, checkedValues(launch, "run-episode"));
      return;
    }
    const form = control.closest("form[data-prod-form]");
    if (!form) return;
    const name = control.name;
    if (name === "provider" && form.dataset.prodForm === "model") {
      const role = list(context?.catalog?.roles).find(role => role.role === form.dataset.modelRole);
      if (!role) return;
      replaceModelCard(form, role, control.value, "");
      const cardSelector = `[data-model-card="${CSS.escape(role.role)}"]`;
      const focus = $(`${cardSelector} select[name="model"]:enabled`) || $(`${cardSelector} select[name="provider"]`);
      focus?.focus();
    } else if (name === "model" && form.dataset.prodForm === "model") {
      const role = list(context?.catalog?.roles).find(role => role.role === form.dataset.modelRole);
      if (!role) return;
      const provider = value(form, "provider");
      const edited = modelEdited(role, provider, control.value);
      const canSave = canSaveModel(role, provider, control.value, canUseWanGP(context));
      control.title = control.value ? control.selectedOptions[0]?.textContent || "" : "";
      $("[data-model-selection]", form).hidden = !edited;
      $("button[data-prod='model-reset']", form).disabled = !edited;
      const submitter = $("button[type='submit']", form);
      submitter.disabled = !canSave;
      submitter.textContent = modelSubmitLabel(role, provider, edited, canSave);
      $("[data-model-profile]", form).innerHTML = selectedModelProfiles(role, provider, control.value);
      $("[data-capabilities]", form).innerHTML = modelCapabilities(modelCandidate(role, provider, control.value), role.role);
    } else if (["engine", "profile_id"].includes(name) && ["profile", "queue"].includes(form.dataset.prodForm) && activeDialog(dialogData)) {
      const {ctx, saved = {}} = dialogData;
      if (name === "engine") {
        const fields = $("[data-voice-fields]", form);
        fields.innerHTML = voiceFields(ctx, saved, form.dataset.prodForm === "profile", control.value);
        $('select[name="engine"]', fields)?.focus();
      } else {
        const key = value(form, "engine");
        const engine = voiceEngines(ctx, saved).find(row => voiceEngineKey(row.provider, row.id) === key);
        const profile = voiceProfiles(ctx, engine).find(row => profileId(row) === control.value);
        const wangp = engine?.provider === "wangp";
        const serverRevision = wangp ? engine.version : profile?.revision;
        const original = saved.profile_id === control.value && voiceEngineKey(voiceProvider(saved), saved.engine) === key;
        const revision = form.elements.namedItem("revision");
        revision.readOnly = wangp || serverRevision != null;
        revision.value = serverRevision ?? (original ? saved.revision ?? "1" : "1");
        $("[data-revision-hint]", form).hidden = revision.readOnly;
      }
    } else if (name === "camera") {
      const saved = control.value === dialogData.row.camera?.id ? dialogData.row.camera : {};
      $("[data-camera-fields]", form).innerHTML = cameraFields(saved, dialogData.scope === "frame", control.value);
    } else if (name === "sync") $("[data-sync-fields]", form).hidden = control.value === "none";
    else if (name === "sound-mode") $("[data-sound-settings]", form).innerHTML =
      soundFields(dialogData.original || {}, control.value, dialogData.required);
    else if (name === "subtitles") {
      const captions = $("[data-caption-fields]", form);
      captions.hidden = captions.disabled = control.value !== "confirmed";
    } else if (name === "speaker_id") $("[data-crosscut]", form).hidden = control.value !== "narrator";
    else if (control.matches("[data-grant]")) $("[data-grant-fields]", control.closest("fieldset")).hidden = !control.checked;
  });

  return {mount, unmount, navigation, launch, models, voices, syncActivity, taskChanged,
    probeRun: () => { if (context) return checkRun(context); },
    mediaUrl, modelForm, soundChoice, decisionPayload};
})();
