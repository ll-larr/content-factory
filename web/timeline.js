/* Ручная дорожка и просмотр выпуска для остальных режимов. */
(() => {
  "use strict";

  const views = new Map();
  const sessions = new Map();
  const maxBytes = 32 * 1024 * 1024;
  const dndType = "application/x-content-factory-frame";
  const fullscreenLabel = "На весь экран";
  const exitFullscreenLabel = "Выйти из полноэкранного режима";
  let currentTask = null;

  const list = value => Array.isArray(value) ? value : [];
  const escape = value => String(value ?? "").replace(/[&<>"']/g,
    char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]);
  const icon = (name, size = 16) => window.cfIcon?.(name, size) || "";
  const number = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 1});
  const seconds = value => `${number.format(value)} с`;
  const disabled = value => value ? " disabled" : "";
  const slot = (ctx, name) => ctx.root.querySelector(`[data-tl-slot="${name}"]`);
  const actionNode = (ctx, action) => ctx.root.querySelector(`[data-tl-action="${action}"]`);
  const alive = ctx => views.get(ctx.root) === ctx;
  const clips = ctx => list(ctx.session.data?.clips);
  const selected = ctx => clips(ctx).find(row => row.id === ctx.session.selected);
  const foundTask = ctx => currentTask?.kind === "timeline" && currentTask.project === ctx.project &&
    currentTask.episode === ctx.episode ? currentTask : null;
  const runningTask = ctx => foundTask(ctx)?.status === "running" ? foundTask(ctx) : null;
  const occupied = ctx => ctx.busy || (typeof projectBusy === "function" && projectBusy(ctx.project)) || !!runningTask(ctx);
  const locked = ctx => occupied(ctx) || ctx.session.pending || ctx.session.loading || !ctx.session.data;
  const url = (ctx, action = "", values = {}) => `/api/timeline${action}?${new URLSearchParams({
    project: ctx.project, episode: ctx.episode, ...values,
  })}`;
  const media = (ctx, kind, id) => url(ctx, "/media", {kind, id});

  function button(action, label, {glyph = "", classes = "sm", attrs = ""} = {}) {
    return `<button type="button" class="btn ${classes}" data-tl-action="${action}" ${attrs}>${glyph ? icon(glyph) : ""}<span>${escape(label)}</span></button>`;
  }

  function iconButton(action, glyph, label, attrs = "") {
    return `<button type="button" class="tl-icon-btn" data-tl-action="${action}" aria-label="${escape(label)}" title="${escape(label)}" ${attrs}>${icon(glyph)}</button>`;
  }

  function clock(value) {
    const ticks = Math.round(value * 10);
    const min = String(Math.floor(ticks / 600)).padStart(2, "0");
    const sec = String(Math.floor(ticks / 10) % 60).padStart(2, "0");
    return `${min}:${sec}${ticks % 10 ? `.${ticks % 10}` : ""}`;
  }

  function projectMedia(project, file) {
    if (typeof file !== "string") return null;
    const parts = file.split("/");
    if (parts.some(part => !part || part === "." || part === ".." || /[\\:]/.test(part))) return null;
    return `/media/${encodeURIComponent(project)}/${parts.map(encodeURIComponent).join("/")}`;
  }

  function autoPreview(ctx) {
    const builds = list(ctx.builds?.builds || ctx.builds).filter(row => row?.file);
    const episode = list(ctx.overview.episodes).find(ep => ep.id === ctx.episode);
    const fresh = episode?.production?.render_current;
    const finals = list(episode?.final);
    const build = builds.find(row => row.active) || (finals.length ? null : builds[0]);
    if (build) {
      const source = /^[a-f0-9]{32}$/.test(build.build_id)
        ? media(ctx, "automatic", build.build_id) : projectMedia(ctx.project, build.file);
      return source && {source, caption: build.active && fresh !== false ? "Текущая сборка" : "Предыдущая сборка",
        aspect: build.format === "9x16" ? "9:16" : "16:9"};
    }
    const aspect = ctx.overview.aspect === "9:16" ? "9:16" : "16:9";
    if (!finals.length) return null;
    const portrait = finals.some(file => file?.endsWith?.("-9x16.mp4")) && (aspect === "9:16" || finals.length === 1);
    return {source: media(ctx, "automatic", portrait ? "legacy-short" : "legacy-wide"),
      caption: fresh === false ? "Предыдущая сборка" : "Готовое видео", aspect: portrait ? "9:16" : "16:9"};
  }

  function placeholder(glyph, headline, detail = "") {
    return `<div class="tl-placeholder"><span class="tl-guide" aria-hidden="true"></span>
      <span class="tl-placeholder-icon">${icon(glyph, 23)}</span><strong>${escape(headline)}</strong>
      ${detail ? `<span>${escape(detail)}</span>` : ""}</div>`;
  }

  function playback(ctx) {
    const video = ctx.root.querySelector("video");
    const control = actionNode(ctx, "playback");
    if (!video || !control) return;
    const playing = video.paused === false && !video.ended;
    const label = playing ? "Пауза" : "Воспроизвести";
    const glyph = playing ? `<svg class="cf-icon" width="16" height="16" viewBox="0 0 24 24" fill="none"
      stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true" focusable="false">
      <path d="M8 5v14m8-14v14"/></svg>` : icon("play");
    control.setAttribute("aria-label", label);
    control.innerHTML = `${glyph}<span>${label}</span>`;
  }

  function monitorShell() {
    return `<div class="tl-monitor" data-tl-slot="monitor" role="group" aria-label="Монитор просмотра">
      <div class="tl-monitor-bar"><div class="tl-monitor-controls" data-tl-slot="monitor-controls"></div>
        <button type="button" class="btn sm tl-fullscreen" data-tl-action="fullscreen" aria-label="${fullscreenLabel}">
          <svg class="cf-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
            <path class="tl-expand-icon" d="M8 3H3v5m13-5h5v5M3 16v5h5m8 0h5v-5"/>
            <path class="tl-shrink-icon" d="M3 8h5V3m8 0v5h5M8 21v-5H3m18 0h-5v5"/>
          </svg><span data-tl-slot="fullscreen-label">${fullscreenLabel}</span><span class="tl-exit-compact" aria-hidden="true">Выйти</span>
        </button></div>
      <div class="tl-screen" data-tl-slot="screen"></div></div>`;
  }

  function nativeFullscreen(ctx) {
    const active = document.fullscreenElement;
    return active === ctx.monitor || (active && ctx.monitor.matches?.(":fullscreen"));
  }

  function renderFullscreen(ctx, mode) {
    if (mode) {
      ctx.monitor.dataset.fullscreen = mode;
      ctx.monitor.setAttribute("role", "dialog");
      ctx.monitor.setAttribute("aria-modal", "true");
    } else {
      delete ctx.monitor.dataset.fullscreen;
      ctx.monitor.setAttribute("role", "group");
      ctx.monitor.removeAttribute("aria-modal");
    }
    const label = mode ? exitFullscreenLabel : fullscreenLabel;
    actionNode(ctx, "fullscreen").setAttribute("aria-label", label);
    slot(ctx, "fullscreen-label").textContent = label;
  }

  function isolateMonitor(ctx) {
    const changed = [];
    for (let node = ctx.monitor; node.parentElement && node !== document.body; node = node.parentElement) {
      for (const sibling of node.parentElement.children) {
        if (sibling === node || sibling.inert) continue;
        sibling.inert = true;
        changed.push(sibling);
      }
    }
    return changed;
  }

  function finishFullscreen(ctx, fullscreen, restoreFocus) {
    if (ctx.fullscreen !== fullscreen) return;
    ctx.fullscreen = null;
    renderFullscreen(ctx, "");
    for (const node of fullscreen.inert || []) node.inert = false;
    if (!restoreFocus || !alive(ctx) || ctx.root.closest?.("[hidden]")) return;
    if (fullscreen.workspace) fullscreen.workspace.scrollTop = fullscreen.scrollTop;
    ctx.fitMonitor?.();
    actionNode(ctx, "fullscreen").focus({preventScroll: true});
  }

  async function exitNativeFullscreen(ctx) {
    try {
      // The video's own fullscreen control can add another element above the monitor.
      while (nativeFullscreen(ctx)) {
        const active = document.fullscreenElement;
        await document.exitFullscreen();
        if (document.fullscreenElement === active) break;
      }
    } catch { /* The browser may already have exited or removed the fullscreen element. */ }
  }

  async function exitFullscreen(ctx, restoreFocus = true) {
    const fullscreen = ctx.fullscreen;
    if (!fullscreen) return;
    if (!restoreFocus || !nativeFullscreen(ctx)) finishFullscreen(ctx, fullscreen, restoreFocus);
    if (!nativeFullscreen(ctx)) return;
    await exitNativeFullscreen(ctx);
    if (!nativeFullscreen(ctx)) finishFullscreen(ctx, fullscreen, restoreFocus);
  }

  async function toggleFullscreen(ctx) {
    if (ctx.fullscreen) {
      if (ctx.fullscreen.mode) await exitFullscreen(ctx);
      return;
    }
    const workspace = ctx.workspace;
    const fullscreen = ctx.fullscreen = {workspace, scrollTop: workspace?.scrollTop};
    let mode = "fallback";
    if (document.fullscreenEnabled !== false && ctx.monitor.requestFullscreen && document.exitFullscreen) {
      try {
        await ctx.monitor.requestFullscreen();
        mode = "native";
      } catch { /* Keep the same player in the viewport when the browser denies the request. */ }
    }
    if (ctx.fullscreen !== fullscreen) {
      if (!ctx.fullscreen && nativeFullscreen(ctx)) await exitNativeFullscreen(ctx);
      return;
    }
    if (ctx.root.closest?.("[hidden]") || mode === "native" && !nativeFullscreen(ctx)) {
      await exitFullscreen(ctx, false);
      return;
    }
    fullscreen.mode = mode;
    fullscreen.inert = isolateMonitor(ctx);
    renderFullscreen(ctx, mode);
    actionNode(ctx, "fullscreen").focus({preventScroll: true});
  }

  function monitor(ctx) {
    const view = ctx.session;
    const data = view?.data;
    const film = ctx.manual ? data?.build : autoPreview(ctx);
    const clip = ctx.manual ? selected(ctx) : null;
    const showFilm = ctx.manual ? view.preview === "video" && !!film : !!film;
    const format = (showFilm ? film.format?.aspect || film.aspect : null) || data?.format?.aspect ||
      (ctx.overview.aspect === "9:16" ? "9:16" : "16:9");
    const label = film?.fresh === false ? "Предыдущая сборка" : (ctx.manual ? "Сборка с дорожки" : film?.caption);
    const source = showFilm ? film.source || media(ctx, "build", film.id) :
      clip?.image_id ? media(ctx, "frame", clip.image_id) : null;
    const failed = source && ctx.failedMedia === source;
    const title = failed ? "Не удалось открыть файл" : ctx.manual ? (clip ? "Кадр без изображения" : "Просмотр кадров") : "Видео серии";
    const detail = failed ? "Обновите материалы проекта" : ctx.manual ?
      (clip ? "Сгенерируйте или подставьте изображение" : "Добавьте кадр на дорожку") : "Появится после сборки";
    const screen = slot(ctx, "screen");
    screen.dataset.aspect = format;
    const key = JSON.stringify(source && !failed ? [showFilm, source] : [showFilm, title, detail]);
    if (key !== ctx.monitorKey) {
      ctx.monitorKey = key;
      screen.innerHTML = `<div class="tl-frame">${source && !failed ? showFilm
        ? `<video controls playsinline preload="metadata" src="${escape(source)}" aria-label="${escape(label)}"></video>`
        : `<img src="${escape(source)}" alt="${escape(clip.label)}" decoding="async">`
        : placeholder(showFilm || !ctx.manual ? "film" : "image", title, detail)}</div>`;
    }
    if (source && !failed) {
      const medium = screen.querySelector?.(showFilm ? "video" : "img");
      medium?.setAttribute(showFilm ? "aria-label" : "alt", showFilm ? label : clip.label);
    }
    const foot = slot(ctx, "monitor-controls");
    const play = showFilm && !failed
      ? button("playback", "Воспроизвести", {glyph: "play", classes: "sm ghost tl-playback"}) : "";
    if (ctx.manual) {
      foot.innerHTML = `<div class="tl-switch" role="group" aria-label="Просмотр">
        ${button("frame-view", "Кадр", {glyph: "image", classes: "sm ghost", attrs: `aria-pressed="${!showFilm}"`})}
        ${button("video-view", "Видео", {glyph: "film", classes: "sm ghost", attrs: `aria-pressed="${showFilm}"${disabled(!film)}`})}</div>
        ${play}
        ${showFilm && film.fresh === false ? '<span class="tl-outdated" title="Дорожка или формат серии изменились">Предыдущая сборка</span>' :
          `<span class="tl-ratio">${escape(format)}</span>`}`;
      const download = slot(ctx, "download");
      download.innerHTML = film ? `<a class="btn sm ${film.fresh ? "primary" : "ghost"}"
        href="${escape(media(ctx, "build", film.id))}" download="${escape(ctx.episode)}-montage.mp4"
        title="${film.fresh ? "Скачать сборку" : "Скачать предыдущую сборку"}"
        aria-label="${film.fresh ? "Скачать MP4" : "Скачать предыдущий MP4"}">${icon("arrow-up-right")}
        <span class="tl-wide-label">${film.fresh ? "Скачать MP4" : "Предыдущий MP4"}</span><span class="tl-compact-label" aria-hidden="true">MP4</span></a>` : "";
    } else {
      foot.innerHTML = `<span class="tl-auto-caption">${film ? icon("film", 14) + escape(label) : "Ждёт сборки"}</span>
        ${play}<span class="tl-ratio">${escape(format)}</span>`;
    }
    if (play) playback(ctx);
  }

  function autoShell(ctx) {
    ctx.root.innerHTML = `<section class="tl-shell tl-auto" aria-label="Видео серии">
      ${monitorShell()}</section>`;
    monitor(ctx);
  }

  function manualShell(ctx) {
    ctx.root.innerHTML = `<section class="tl-shell tl-manual" aria-label="Монтажный стол">
      <header class="tl-head"><div class="tl-counter" data-tl-slot="counter"></div>
        <div class="tl-head-actions"><span data-tl-slot="download"></span>
          <button type="button" class="btn primary" data-tl-action="build" aria-label="Собрать видео" disabled>
            ${icon("layers")}<span class="tl-wide-label">Собрать видео</span><span class="tl-compact-label" aria-hidden="true">Собрать</span></button>
        </div></header>
      <div class="tl-studio">
        ${monitorShell()}
        <div class="tl-tools">
          <form class="tl-prompt" data-tl-form="prompt">
            <label for="tl-prompt">Описание кадра</label>
            <textarea id="tl-prompt" name="prompt" rows="2" maxlength="2000" placeholder="Например, общий план ночного города под дождём" required>${escape(ctx.session.draft)}</textarea>
            <div class="tl-prompt-actions"><button class="btn sm" type="submit" data-tl-slot="add" disabled>${icon("plus")}<span>На дорожку</span></button>
              ${iconButton("reset-prompt", "x", "Отменить правку описания", "hidden")}</div>
          </form>
          <div class="tl-import-actions">
            ${button("import", "Загрузить", {glyph: "folder-open", attrs: "disabled"})}
            ${button("sources", "Кадры проекта", {glyph: "image", attrs: 'aria-expanded="false" disabled'})}
            <input data-tl-slot="file" type="file" accept="image/png,image/jpeg,image/webp,.png,.jpeg,.jpg,.webp" multiple hidden>
          </div>
          <div class="tl-sources" data-tl-slot="sources" hidden></div>
          <div class="tl-model" data-tl-slot="model"></div>
          <button type="button" class="btn sm tl-track-jump" data-tl-action="track-jump" aria-controls="tl-track">
            ${icon("film")}<span>К дорожке</span><span data-tl-slot="track-count">0</span></button>
        </div>
        <div class="tl-deck">
          <div class="tl-deck-head"><div class="tl-track-title">${icon("film", 17)}<h3 id="tl-track-heading">Дорожка кадров</h3></div></div>
          <div class="tl-track" id="tl-track" data-tl-slot="track" tabindex="-1" role="group" aria-labelledby="tl-track-heading"></div>
          <div data-tl-slot="status" class="tl-status" role="status" aria-live="polite"></div>
        </div>
        <div class="tl-inspector" data-tl-slot="inspector" hidden></div>
      </div></section>`;
    refresh(ctx);
  }

  function lane(ctx) {
    const data = ctx.session.data;
    const rail = slot(ctx, "track");
    const scroll = rail.scrollLeft;
    const activeId = rail.contains(document.activeElement) ? document.activeElement?.dataset?.clipId : null;
    let time = 0;
    const items = clips(ctx);
    rail.innerHTML = !items.length ? `<div class="tl-lane-empty">${icon("plus", 18)}<div><strong>${data ? "Добавьте первый кадр" : "Загружаем дорожку"}</strong>
      ${data ? "<span>Введите описание или перетащите изображение сюда</span>" : ""}</div></div>`
      : `<ol class="tl-clips" aria-label="Кадры от начала к концу">${items.map(row => {
        const start = time;
        time += row.duration_sec;
        return `<li class="tl-clip" data-tl-clip="${escape(row.id)}" draggable="${!locked(ctx)}">
          <span class="tl-ruler" aria-hidden="true">${clock(start)}</span>
          <button type="button" class="tl-clip-card" data-tl-action="select" data-clip-id="${escape(row.id)}"
            aria-pressed="${ctx.session.selected === row.id}" title="${escape(row.label)}"
            aria-label="${escape(`${row.label}, ${seconds(row.duration_sec)}${row.image_id ? "" : ", без изображения"}`)}">
            <span class="tl-thumb">${row.image_id
              ? `<img src="${escape(media(ctx, "frame", row.image_id))}" alt="" loading="lazy" decoding="async">`
              : `<span>${icon("image", 21)}</span>`}<span class="tl-grip" aria-hidden="true"></span></span>
            <span class="tl-clip-meta"><span>${escape(row.label)}</span><time>${seconds(row.duration_sec)}</time></span>
          </button></li>`;
      }).join("")}<li class="tl-track-end" aria-hidden="true"><span class="tl-ruler">${clock(time)}</span><span class="tl-track-tail"></span></li></ol>`;
    rail.querySelectorAll(".tl-clip").forEach((node, index) => {
      node.style.flexBasis = `${Math.max(108, Math.min(256, items[index].duration_sec * 43))}px`;
    });
    if (activeId) [...rail.querySelectorAll("[data-clip-id]")].find(node => node.dataset.clipId === activeId)?.focus({preventScroll: true});
    rail.scrollLeft = scroll;
  }

  function inspector(ctx) {
    const node = slot(ctx, "inspector");
    const clip = selected(ctx);
    node.hidden = !clip;
    if (!clip) { node.replaceChildren(); return; }
    const index = clips(ctx).indexOf(clip);
    const isLocked = locked(ctx);
    node.innerHTML = `<div class="tl-inspector-name"><b title="${escape(clip.label)}">${escape(clip.label)}</b>
      <span>${escape(clip.model || (!clip.image_id ? "Ждёт изображения" : clip.kind === "source" ? "Кадр проекта" : "Кадр на дорожке"))}</span></div>
      <form class="tl-duration" data-tl-form="duration"><label for="tl-duration">Длительность, с</label>
        <input id="tl-duration" type="number" name="duration" inputmode="decimal" step="0.1" min="0.1" max="120" value="${escape(clip.duration_sec)}" required${disabled(isLocked)}></form>
      <div class="tl-inspector-actions" role="group" aria-label="Действия с кадром">
        ${button("replace", clip.image_id ? "Заменить" : "Подставить", {glyph: "folder-open", attrs: disabled(isLocked)})}
        ${clip.kind === "prompt" ? iconButton("edit-prompt", "pencil", "Изменить описание кадра", disabled(isLocked)) : ""}
        ${iconButton("left", "chevron-right", "Передвинуть кадр влево", disabled(isLocked || index === 0))}
        ${iconButton("right", "chevron-right", "Передвинуть кадр вправо", disabled(isLocked || index === clips(ctx).length - 1))}
        ${iconButton("remove", "trash-2", "Убрать кадр с дорожки", disabled(isLocked))}
      </div>`;
  }

  function model(ctx) {
    const view = ctx.session;
    const local = list(view.catalog?.models);
    const root = slot(ctx, "model");
    const refresh = iconButton("models", "refresh-cw", "Обновить список моделей WanGP", disabled(view.modelsLoading || occupied(ctx)));
    if (!local.some(row => row.available)) {
      const notice = view.modelsLoading ? "Проверяем локальные модели WanGP…" : view.catalog?.message ||
        "Для локальной генерации нужна доступная модель WanGP.";
      root.innerHTML = `<div class="tl-model-empty"><p class="tl-hint">${escape(notice)}</p><div>
        <button type="button" class="linkish" data-go-tab="models">Открыть модели</button>${refresh}</div></div>`;
      return;
    }
    const active = local.some(row => row.id === view.model && row.available);
    const projectModel = view.data?.project_model;
    const notice = view.modelsLoading ? "Проверяем модели WanGP…" : view.catalog?.message ||
      (projectModel?.model && projectModel.provider !== "wangp" ? "Здесь доступны локальные модели WanGP." : "Локальная генерация через WanGP");
    const caption = selected(ctx)?.image_id ? "Перегенерировать" : "Сгенерировать";
    root.innerHTML = `<div class="tl-model-head"><label for="tl-model">Модель кадра</label>${refresh}</div>
      <div class="tl-model-input"><select id="tl-model" data-tl-slot="model-select"${disabled(view.modelsLoading || locked(ctx))}>
        <option value="">Выберите модель</option>${local.map(row => `<option value="${escape(row.id)}"${row.id === view.model ? " selected" : ""}${disabled(!row.available)}>${escape(row.name)}${row.available ? "" : " · нет весов"}</option>`).join("")}</select>
        ${button("generate", caption, {glyph: "sparkles", attrs: disabled(!active || selected(ctx)?.kind !== "prompt" || locked(ctx))})}</div>
      <p class="tl-hint">${escape(notice)}</p>`;
  }

  function sources(ctx) {
    const view = ctx.session;
    const pane = slot(ctx, "sources");
    pane.hidden = !view.sourcesOpen;
    actionNode(ctx, "sources").setAttribute("aria-expanded", String(view.sourcesOpen));
    if (!view.sourcesOpen) return;
    if (view.sourcesLoading) { pane.textContent = "Загружаем кадры…"; return; }
    const rows = list(view.sources);
    if (!rows.length) { pane.textContent = view.sourcesError || "В раскадровке серии пока нет готовых кадров."; return; }
    pane.innerHTML = `<ul aria-label="Кадры проекта">${rows.map((row, index) => {
      const preview = projectMedia(ctx.project, row.file);
      return `<li><button type="button" class="tl-source" data-tl-action="use-source" data-source="${index}"${disabled(locked(ctx))}
        aria-label="Добавить на дорожку: ${escape(row.label)}" title="${escape(row.label)}">${preview ? `<img src="${escape(preview)}" alt="" loading="lazy" decoding="async">` : icon("image")}
        <span>${escape(row.label)} ${icon("plus", 13)}</span></button></li>`;
    }).join("")}</ul>`;
  }

  function progress(ctx) {
    const view = ctx.session;
    const data = view.data;
    const task = runningTask(ctx);
    const status = slot(ctx, "status");
    const lines = list(task?.lines);
    const last = lines.map(line => /^TIMELINE_PROGRESS (\d{1,3}) (.+)$/.exec(line)).filter(Boolean).at(-1);
    const ready = data?.ready_count || 0;
    const total = clips(ctx).length;
    let message = total ? (ready === total ? data.build?.fresh ? "Видео собрано" : "Готово к сборке" : `${ready} из ${total} кадров готовы`) :
      (data ? "Дорожка сохраняется в этой серии" : view.loading ? "Загружаем дорожку…" : "Дорожка недоступна");
    if (view.pending) message = view.pending;
    else if (occupied(ctx) && !task) message = "Идёт другая задача проекта";
    if (task) message = last?.[2] || task.stage || "Готовим задачу…";
    const error = view.error;
    const counter = slot(ctx, "counter");
    const summary = !total ? "Дорожка пуста" : data?.build?.fresh ? "Видео готово"
      : `Кадры ${ready}/${total}${ready === total ? " · Осталась сборка" : ""}`;
    const countKey = JSON.stringify([summary, data?.duration_sec]);
    const trackCount = slot(ctx, "track-count");
    if (trackCount.textContent !== String(total)) trackCount.textContent = String(total);
    if (counter.dataset.value !== countKey) {
      counter.dataset.value = countKey;
      counter.innerHTML = `<span>${summary}</span><progress class="tl-readiness" max="${total + 1}"
        value="${ready + (data?.build?.fresh ? 1 : 0)}" aria-label="Готовность монтажа: кадры и итоговое видео"
        title="${escape(summary)}"></progress><b aria-label="Общая длительность">${clock(data?.duration_sec || 0)}</b>`;
    }
    status.dataset.error = String(!!error);
    const markup = `<div class="tl-status-line"><span>${error ? icon("circle-alert", 15) : task || view.pending ? icon("loader-circle", 15) : icon("info", 15)}</span>
      <span>${escape(error || message)}</span>${task && !view.cancelling ? button("cancel-task", "Отменить", {classes: "sm ghost"}) : ""}
      ${!data && error ? button("reload", "Обновить", {classes: "sm ghost"}) : ""}</div>
      ${task ? `<progress max="100"${last ? ` value="${Math.min(100, Number(last[1]))}"` : ""} aria-label="Ход задачи">${last?.[1] || ""}</progress>` : ""}`;
    if (ctx.statusMarkup !== markup) {
      ctx.statusMarkup = markup;
      status.innerHTML = markup;
    }
  }

  function controls(ctx) {
    const view = ctx.session;
    const isLocked = locked(ctx);
    const data = view.data;
    const build = actionNode(ctx, "build");
    build.hidden = data?.build?.fresh === true;
    build.disabled = build.hidden || isLocked || !data?.clips?.length || data.ready_count !== data.clips.length;
    actionNode(ctx, "import").disabled = isLocked;
    actionNode(ctx, "sources").disabled = isLocked;
    const input = slot(ctx, "file");
    input.disabled = isLocked;
    slot(ctx, "add").disabled = isLocked || !view.draft.trim();
    slot(ctx, "add").innerHTML = `${icon(view.editing ? "check" : "plus")}<span>${view.editing ? "Сохранить" : "На дорожку"}</span>`;
    actionNode(ctx, "reset-prompt").hidden = !view.editing;
    ctx.root.querySelector('label[for="tl-prompt"]').textContent = view.editing ? "Правка описания" : "Описание кадра";
    ctx.root.querySelectorAll("[data-tl-clip]").forEach(node => { node.draggable = !isLocked; });
  }

  function refresh(ctx, {full = true} = {}) {
    if (!alive(ctx) || !ctx.manual) return;
    const active = document.activeElement;
    const focusAction = ctx.root.contains(active) && active?.dataset?.tlAction;
    if (full) {
      monitor(ctx);
      lane(ctx);
    }
    inspector(ctx);
    model(ctx);
    sources(ctx);
    controls(ctx);
    progress(ctx);
    if (focusAction && focusAction !== "select" && !ctx.root.contains(active)) {
      const updated = actionNode(ctx, focusAction);
      if (updated && !updated.disabled && !updated.hidden) updated.focus({preventScroll: true});
    }
  }

  async function request(path, options) {
    const response = await fetch(path, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(data.error || "Не удалось выполнить действие с дорожкой.");
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function everyEditor(session, callback) {
    for (const ctx of views.values()) if (ctx.session === session) callback(ctx);
  }

  function apply(ctx, data, options = {}) {
    const view = ctx.session;
    if (view.data && data.revision < view.data.revision) return;
    const current = view.selected;
    view.data = data;
    if (options.added) view.selected = data.clips.at(-1)?.id;
    else if (!data.clips.some(row => row.id === current)) view.selected = data.clips[options.index ?? 0]?.id || data.clips.at(-1)?.id;
    if (options.preview) view.preview = options.preview;
    else if (!view.preview) view.preview = data.build ? "video" : "frame";
    if (view.editing && !data.clips.some(row => row.id === view.editing)) view.editing = null;
    everyEditor(view, editor => refresh(editor));
  }

  async function load(ctx, options = {}) {
    const view = ctx.session;
    const previous = view.read;
    if (previous && !options.retry) return previous;
    const read = async () => {
      view.loading = true;
      everyEditor(view, editor => refresh(editor, {full: false}));
      try {
        const data = await request(url(ctx));
        if (view.read !== pending) return;
        apply(ctx, data, options);
      } catch (error) {
        if (view.read === pending) view.error = error.message;
      } finally {
        if (view.read === pending) {
          view.read = null;
          view.loading = false;
          everyEditor(view, editor => refresh(editor, {full: !view.data}));
        }
      }
    };
    const pending = Promise.resolve().then(read);
    view.read = pending;
    return pending;
  }

  async function loadModels(ctx) {
    const view = ctx.session;
    if (view.modelsLoading) return;
    view.modelsLoading = true;
    everyEditor(view, model);
    try {
      view.catalog = await request(url(ctx, "/models"));
      const local = list(view.catalog.models).filter(row => row.available);
      if (!local.some(row => row.id === view.model)) {
        const configured = view.data?.project_model || ctx.overview.models?.image;
        view.model = configured?.provider === "wangp" && local.some(row => row.id === configured.model) ? configured.model : "";
      }
    } catch (error) {
      view.catalog = {models: [], message: error.message};
    } finally {
      view.modelsLoading = false;
      everyEditor(view, model);
    }
  }

  async function loadSources(ctx) {
    const view = ctx.session;
    if (view.sourcesLoading) return;
    view.sourcesLoading = true;
    everyEditor(view, sources);
    try {
      view.sources = (await request(url(ctx, "/sources"))).sources;
      view.sourcesError = "";
    } catch (error) {
      view.sources = [];
      view.sourcesError = error.message;
    } finally {
      view.sourcesLoading = false;
      everyEditor(view, sources);
    }
  }

  function post(ctx, action, extra = {}) {
    return request("/api/timeline", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({
      project: ctx.project, episode: ctx.episode, revision: ctx.session.data.revision, action, ...extra,
    })});
  }

  async function operate(ctx, message, work) {
    const view = ctx.session;
    if (locked(ctx)) return;
    view.pending = message;
    view.error = "";
    everyEditor(view, editor => refresh(editor, {full: false}));
    try {
      await work();
    } catch (error) {
      if (error.status === 409) {
        await load(ctx, {retry: true});
        if (view.sourcesOpen) await loadSources(ctx);
      }
      view.error = error.message;
    } finally {
      view.pending = "";
      everyEditor(view, editor => refresh(editor, {full: false}));
    }
  }

  function change(ctx, action, payload, options) {
    return operate(ctx, "Сохраняем дорожку…", async () => { apply(ctx, await post(ctx, action, payload), options); });
  }

  function launch(ctx, action) {
    const view = ctx.session;
    const clip = selected(ctx);
    if (action === "build" && (view.data.build?.fresh || !view.data.clips.length || view.data.ready_count !== view.data.clips.length)) return;
    if (action === "generate" && (clip?.kind !== "prompt" || !view.model)) return;
    return operate(ctx, action === "build" ? "Запускаем сборку…" : "Запускаем генерацию…", async () => {
      const end = typeof beginProjectAction === "function"
        ? beginProjectAction(ctx.project, {kind: "timeline", timeline_action: action, episode: ctx.episode}) : () => {};
      if (!end) throw new Error("Идёт другая задача проекта.");
      try {
        const {task} = await post(ctx, action, action === "generate" ? {clip_id: clip.id, model: view.model} : {});
        currentTask = task;
        if (typeof trackTask === "function") trackTask(task);
      } finally {
        end();
      }
    });
  }

  function files(ctx, collection, clipId = null) {
    const incoming = Array.from(collection);
    const view = ctx.session;
    if (!incoming.length) return;
    const errors = [];
    return operate(ctx, "Загружаем изображения…", async () => {
      for (const file of incoming) {
        if (file.size === 0 || file.size > maxBytes) { errors.push(`${file.name}: нужен файл до 32 МБ.`); continue; }
        try {
          const extra = clipId ? {clip_id: clipId} : {};
          const data = await request(url(ctx, "/upload", {name: file.name, revision: view.data.revision, ...extra}), {
            method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file,
          });
          apply(ctx, data, {added: !clipId, preview: "frame"});
        } catch (error) {
          if (error.status === 409) throw error;
          errors.push(`${file.name}: ${error.message}`);
        }
      }
      if (errors.length) throw new Error(errors.join(" "));
    });
  }

  function promptForm(ctx, editing = null) {
    const view = ctx.session;
    view.editing = editing?.id || null;
    view.draft = editing?.prompt || "";
    everyEditor(view, editor => {
      editor.root.querySelector("#tl-prompt").value = view.draft;
      controls(editor);
    });
  }

  async function submitPrompt(ctx) {
    const view = ctx.session;
    const prompt = view.draft.trim();
    if (!prompt) return;
    const editing = view.editing;
    await operate(ctx, "Сохраняем кадр…", async () => {
      if (editing) view.selected = editing;
      const response = await post(ctx, editing ? "edit" : "add", {prompt, ...(editing ? {clip_id: editing} : {})});
      if (view.draft.trim() === prompt && view.editing === editing) promptForm(ctx);
      apply(ctx, response, {added: !editing, preview: "frame"});
    });
    if (alive(ctx) && !view.error) ctx.root.querySelector("#tl-prompt").focus({preventScroll: true});
  }

  async function cancel(ctx) {
    const task = runningTask(ctx);
    const view = ctx.session;
    if (!task || view.cancelling) return;
    view.cancelling = true;
    progress(ctx);
    try {
      await request("/api/cancel", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({task_id: task.id})});
    } catch (error) { view.error = error.message; }
    finally {
      view.cancelling = false;
      if (alive(ctx)) progress(ctx);
    }
  }

  function move(ctx, clipId, beforeId) {
    const ids = clips(ctx).map(row => row.id);
    const index = ids.indexOf(clipId);
    const adjacent = ids[index + 1] || null;
    if (index < 0 || beforeId === clipId || beforeId === adjacent) return;
    ctx.session.selected = clipId;
    return change(ctx, "move", {clip_id: clipId, before_id: beforeId});
  }

  function click(ctx, event) {
    const target = event.target.closest("[data-tl-action]");
    if (!target || target.disabled) return;
    const view = ctx.session;
    const clip = selected(ctx);
    const index = clips(ctx).indexOf(clip);
    switch (target.dataset.tlAction) {
      case "track-jump": {
        const track = slot(ctx, "track");
        track.focus({preventScroll: true});
        track.scrollIntoView({block: "nearest", inline: "nearest"});
        break;
      }
      case "select":
        view.selected = target.dataset.clipId;
        view.preview = "frame";
        ctx.failedMedia = null;
        refresh(ctx);
        break;
      case "video-view":
      case "frame-view": {
        view.preview = target.dataset.tlAction === "video-view" ? "video" : "frame";
        ctx.failedMedia = null;
        monitor(ctx);
        actionNode(ctx, target.dataset.tlAction)?.focus({preventScroll: true});
        break;
      }
      case "import":
      case "replace": {
        ctx.fileTarget = target.dataset.tlAction === "replace" ? clip?.id : null;
        const input = slot(ctx, "file");
        input.multiple = !ctx.fileTarget;
        input.click();
        break;
      }
      case "sources":
        view.sourcesOpen = !view.sourcesOpen;
        sources(ctx);
        if (view.sourcesOpen) loadSources(ctx);
        break;
      case "use-source": {
        const row = view.sources?.[Number(target.dataset.source)];
        if (row) change(ctx, "source", {source_id: row.id, source_sha: row.sha256}, {added: true, preview: "frame"});
        break;
      }
      case "edit-prompt":
      case "reset-prompt":
        promptForm(ctx, target.dataset.tlAction === "edit-prompt" ? clip : null);
        ctx.root.querySelector("#tl-prompt").focus();
        break;
      case "left": move(ctx, clip.id, clips(ctx)[index - 1]?.id); break;
      case "right": move(ctx, clip.id, clips(ctx)[index + 2]?.id || null); break;
      case "remove": change(ctx, "remove", {clip_id: clip.id}, {index}); break;
      case "models": loadModels(ctx); break;
      case "build":
      case "generate": launch(ctx, target.dataset.tlAction); break;
      case "cancel-task": cancel(ctx); break;
      case "reload": view.error = ""; load(ctx, {retry: true}); break;
    }
  }

  function duration(ctx, form) {
    const input = form.elements.namedItem("duration");
    const clip = selected(ctx);
    if (!clip || !input.reportValidity() || input.valueAsNumber === clip.duration_sec) return;
    change(ctx, "edit", {clip_id: clip.id, duration_sec: input.valueAsNumber});
  }

  function dragTarget(ctx, event) {
    const track = slot(ctx, "track");
    if (!track.contains(event.target)) return null;
    const file = Array.from(event.dataTransfer.types || []).includes("Files");
    if (file) event.preventDefault();
    if (locked(ctx)) return null;
    if (!file && !ctx.dragClip) return null;
    const tile = event.target.closest("[data-tl-clip]");
    const after = tile && event.clientX > tile.getBoundingClientRect().left + tile.offsetWidth / 2;
    return {track, file, tile, after};
  }

  function clearDrop(ctx) {
    ctx.drop?.track.removeAttribute("data-drop");
    ctx.drop?.tile?.removeAttribute("data-drop");
    ctx.drop = null;
  }

  function watchMonitor(ctx) {
    const {workspace} = ctx;
    if (!workspace || typeof ResizeObserver !== "function") return;
    const screen = slot(ctx, "screen");
    ctx.fitMonitor = () => {
      if (ctx.fullscreen || nativeFullscreen(ctx) || !screen.getClientRects().length) return;
      // Use the screen's position at the start of the scroll area so scrolling cannot resize it.
      const top = screen.getBoundingClientRect().top + workspace.scrollTop;
      const available = `${Math.floor(workspace.getBoundingClientRect().bottom - top - 8)}px`;
      if (screen.style.getPropertyValue("--tl-available-height") !== available) {
        screen.style.setProperty("--tl-available-height", available);
      }
    };
    const observer = new ResizeObserver(ctx.fitMonitor);
    observer.observe(workspace);
    for (let node = screen; node && node !== workspace; node = node.parentElement) {
      for (let before = node.previousElementSibling; before; before = before.previousElementSibling) observer.observe(before);
    }
    ctx.events.signal.addEventListener("abort", () => observer.disconnect(), {once: true});
    ctx.fitMonitor();
  }

  function connect(ctx) {
    const signal = ctx.events.signal;
    ctx.monitor = slot(ctx, "monitor");
    ctx.workspace = ctx.root.closest?.(".workspace");
    watchMonitor(ctx);
    document.addEventListener("fullscreenchange", () => {
      const fullscreen = ctx.fullscreen;
      if (fullscreen?.mode === "native" && !nativeFullscreen(ctx)) finishFullscreen(ctx, fullscreen, true);
    }, {signal});
    document.addEventListener("keydown", event => {
      if (event.key !== "Escape" || !ctx.fullscreen?.mode) return;
      event.preventDefault();
      event.stopPropagation();
      void exitFullscreen(ctx);
    }, {signal, capture: true});
    document.addEventListener("focusin", event => {
      if (ctx.fullscreen?.mode && !ctx.monitor.contains(event.target)) {
        actionNode(ctx, "fullscreen").focus({preventScroll: true});
      }
    }, {signal});
    window.addEventListener("pagehide", () => { void exitFullscreen(ctx, false); }, {signal});
    ctx.root.addEventListener("error", event => {
      if (!slot(ctx, "screen")?.contains(event.target)) return;
      const failed = event.target.getAttribute("src");
      if (failed) { ctx.failedMedia = failed; monitor(ctx); }
    }, {signal, capture: true});
    for (const event of ["play", "pause", "ended"]) {
      ctx.root.addEventListener(event, () => playback(ctx), {signal, capture: true});
    }
    ctx.root.addEventListener("click", event => {
      const target = event.target.closest("[data-tl-action]");
      if (target?.dataset.tlAction === "fullscreen") {
        void toggleFullscreen(ctx);
      } else if (target?.dataset.tlAction === "playback") {
        const video = ctx.root.querySelector("video");
        if (!video) return;
        if (video.paused || video.ended) void video.play().catch(() => playback(ctx));
        else video.pause();
      } else if (ctx.manual) click(ctx, event);
    }, {signal});
    if (!ctx.manual) return;
    ctx.root.addEventListener("input", event => {
      if (event.target.id !== "tl-prompt") return;
      ctx.session.draft = event.target.value;
      controls(ctx);
    }, {signal});
    ctx.root.addEventListener("submit", event => {
      const kind = event.target.dataset.tlForm;
      if (!kind) return;
      event.preventDefault();
      if (kind === "prompt") submitPrompt(ctx);
      if (kind === "duration") duration(ctx, event.target);
    }, {signal});
    ctx.root.addEventListener("change", event => {
      if (event.target === slot(ctx, "file")) {
        files(ctx, event.target.files, ctx.fileTarget);
        event.target.value = "";
        ctx.fileTarget = null;
      } else if (event.target.id === "tl-model") {
        ctx.session.model = event.target.value;
        actionNode(ctx, "generate").disabled = locked(ctx) || !ctx.session.model || selected(ctx)?.kind !== "prompt";
      } else if (event.target.id === "tl-duration") duration(ctx, event.target.form);
    }, {signal});
    ctx.root.addEventListener("dragstart", event => {
      const clip = event.target.closest("[data-tl-clip]");
      if (!clip || locked(ctx)) { event.preventDefault(); return; }
      ctx.dragClip = clip.dataset.tlClip;
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData(dndType, ctx.dragClip);
    }, {signal});
    ctx.root.addEventListener("dragover", event => {
      const target = dragTarget(ctx, event);
      if (!target) return;
      event.preventDefault();
      clearDrop(ctx);
      ctx.drop = target;
      const {track, file, tile, after} = target;
      event.dataTransfer.dropEffect = file ? "copy" : "move";
      if (tile) tile.dataset.drop = file ? "file" : after ? "after" : "before";
      else track.dataset.drop = "track";
    }, {signal});
    ctx.root.addEventListener("dragleave", event => {
      if (!slot(ctx, "track").contains(event.relatedTarget)) clearDrop(ctx);
    }, {signal});
    ctx.root.addEventListener("dragend", () => { clearDrop(ctx); ctx.dragClip = null; }, {signal});
    ctx.root.addEventListener("drop", event => {
      const target = dragTarget(ctx, event);
      clearDrop(ctx);
      if (!target) return;
      event.preventDefault();
      const {file, tile, after} = target;
      if (file) {
        const replace = event.dataTransfer.files.length === 1 && tile;
        if (replace) ctx.session.selected = tile.dataset.tlClip;
        files(ctx, event.dataTransfer.files, replace ? tile.dataset.tlClip : null);
      } else {
        const drag = ctx.dragClip;
        ctx.dragClip = null;
        if (event.dataTransfer.getData(dndType) !== drag) return;
        const ids = clips(ctx).map(row => row.id);
        const before = tile ? ids[ids.indexOf(tile.dataset.tlClip) + (after ? 1 : 0)] : null;
        move(ctx, drag, before || null);
      }
    }, {signal});
  }

  function sessionFor(project, episode) {
    const key = JSON.stringify([project, episode]);
    if (!sessions.has(key)) sessions.set(key, {project, episode, data: null, draft: "", preview: null, error: ""});
    return sessions.get(key);
  }

  function mount({root, project, episode, overview = {}, builds, manual = false, busy = false}) {
    project = typeof project === "string" ? project : project?.id || project?.name;
    episode = episode?.id || episode;
    if (typeof episode === "number") episode = `ep${String(episode).padStart(2, "0")}`;
    if (!root || !project || !episode) return;
    for (const old of views.values()) if (old.root.isConnected === false && old.root !== root) unmount(old.root);
    const previous = views.get(root);
    if (previous?.project === project && previous.episode === episode && previous.manual === manual) {
      Object.assign(previous, {overview, builds, busy});
      if (manual) refresh(previous, {full: false});
      else monitor(previous);
      return;
    }
    if (previous) unmount(root);
    const session = manual ? sessionFor(project, episode) : null;
    if (session) session.preview = null;
    const ctx = {root, project, episode, overview, builds, manual, busy, session, events: new AbortController()};
    views.set(root, ctx);
    if (manual) {
      manualShell(ctx);
      load(ctx);
      if (!list(session.catalog?.models).some(row => row.available)) loadModels(ctx);
    } else autoShell(ctx);
    connect(ctx);
  }

  function setBusy(root, busy) {
    for (const ctx of views.values()) {
      if (typeof root !== "boolean" && ctx.root !== root) continue;
      const next = typeof root === "boolean" ? root : !!busy;
      if (next === ctx.busy) continue;
      ctx.busy = next;
      refresh(ctx, {full: false});
    }
  }

  function unmount(root) {
    for (const ctx of views.values()) {
      if (root && ctx.root !== root) continue;
      void exitFullscreen(ctx, false);
      ctx.events.abort();
      ctx.root.querySelector("video")?.pause();
      views.delete(ctx.root);
    }
  }

  function closeFullscreen(root) {
    const ctx = views.get(root);
    if (ctx) void exitFullscreen(ctx, false);
  }

  function forgetProject(project) {
    for (const ctx of views.values()) if (ctx.project === project) unmount(ctx.root);
    for (const [key, session] of sessions) if (session.project === project) sessions.delete(key);
  }

  function taskChanged(previous, task) {
    const lastRunning = currentTask?.status === "running";
    currentTask = task;
    for (const ctx of views.values()) {
      if (!ctx.manual) continue;
      if (foundTask(ctx) && task.status !== "running" && previous?.status === "running" && previous.id === task.id) {
        const view = ctx.session;
        view.error = task.status === "failed" ? list(task.lines).filter(line => !line.startsWith("TIMELINE_PROGRESS") &&
          !line.startsWith("— ")).at(-1) || "Задача завершилась с ошибкой." : "";
        if (task.status === "cancelled") view.error = "Задача отменена.";
        load(ctx, {retry: true, preview: task.status === "done" ? task.timeline_action === "build" ? "video" : "frame" : undefined});
      }
      if (lastRunning !== (task?.status === "running") || previous?.id !== task?.id) refresh(ctx, {full: false});
      else progress(ctx);
    }
  }

  window.FactoryTimeline = {mount, setBusy, unmount, closeFullscreen, forgetProject, taskChanged};
})();
