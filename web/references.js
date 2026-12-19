"use strict";

const FactoryReferences = (() => {
  const maxFiles = 4;
  const maxBytes = 64 * 1024 * 1024;
  const formats = ".jpg,.jpeg,.png,.webp,.mp4,.mov,.webm";
  const maxPrompt = 2000;
  const maxInstructions = 6000;
  const projects = new Map();
  const cancelling = new Set();
  let shown = null;
  let renderedMarkup = "";

  function storeFor(project) {
    if (!projects.has(project)) {
      const storageKey = `content-factory.reference-drafts.${project}`;
      let drafts = new Map();
      try { drafts = new Map(JSON.parse(sessionStorage.getItem(storageKey) || "[]")); } catch { /* Tab storage can be disabled. */ }
      projects.set(project, {project, storageKey, drafts, records: [], loaded: false});
    }
    return projects.get(project);
  }

  function rememberDrafts(store) {
    try { sessionStorage.setItem(store.storageKey, JSON.stringify([...store.drafts])); } catch { /* Keep edits in memory. */ }
  }

  function editDraft(store, changes) {
    const id = store.selection;
    store.drafts.set(id, {...store.drafts.get(id), ...changes});
    rememberDrafts(store);
  }

  function clearDraft(store, id, fields) {
    const draft = store.drafts.get(id);
    if (!draft) return;
    if (fields) fields.forEach(field => delete draft[field]);
    if (!fields || !Object.keys(draft).length) store.drafts.delete(id);
    rememberDrafts(store);
  }

  function instructionChanges(record, draft) {
    const changes = {};
    const instructions = draft.instructions?.trim();
    if (instructions !== undefined && instructions !== record.instructions) changes.instructions = instructions;
    if (Object.hasOwn(draft, "episode") && draft.episode !== record.episode) changes.episode = draft.episode;
    return changes;
  }

  const recordFor = (store) => store.records.find(record => record.id === store.selection);
  const isDraft = (record) => !record?.instructions;
  const active = (record) => Boolean(record.enabled && record.instructions);
  const fileLabel = (record) => record.files[0]?.name || "Набор референсов";
  const scopeLabel = (episode) => episode ? `Серия ${episode}` : "Весь проект";
  const requestUrl = (store) => `/api/references?${new URLSearchParams({project: store.project})}`;
  const isRunning = (store, record) => Boolean(record && state.task?.kind === "references" && state.task.project === store.project &&
    state.task.reference_id === record.id && state.task.status === "running");
  const projectLocked = store => Boolean(productionPanel() && projectBusy(store.project));

  function updateCount() {
    const count = state.project ? projects.get(state.project)?.records.filter(active).length ?? 0 : 0;
    const button = $("#references-open");
    button.hidden = false;
    button.setAttribute?.("aria-label", `Референсы, активных наборов ${count}`);
    const badge = $("#references-count");
    badge.textContent = String(count);
    badge.toggleAttribute?.("data-active", count > 0);
  }

  function previewUrl(project, path) {
    if (typeof path !== "string") return null;
    const parts = path.split("/");
    if (!parts.every(part => part && part !== "." && part !== ".." && !/[\\:]/.test(part))) return null;
    return `/media/${encodeURIComponent(project)}/${parts.map(encodeURIComponent).join("/")}`;
  }

  function mediaMarkup(project, files, removable, locked) {
    return files.map((file, index) => {
      const video = file.kind === "video";
      const kind = video ? "Видео" : "Фото";
      const dimensions = file.width && file.height ? ` · ${file.width}×${file.height}` : "";
      const timing = video && Number.isFinite(file.duration_sec) ? ` · ${seconds(file.duration_sec)}` : "";
      const frames = file.frames.map((frame, i) => {
        const url = previewUrl(project, frame.path);
        const time = Number.isFinite(frame.at_sec) ? seconds(frame.at_sec) : "";
        return url ? `<li><img src="${esc(url)}" alt="${esc(video ? `Кадр ${i + 1} из видео ${file.name}` : file.name)}" decoding="async">
          ${time ? `<span>${time}</span>` : ""}</li>` : "";
      }).join("");
      return `<li class="reference-media${video ? " video" : ""}"${file.width < file.height ? " data-portrait" : ""}>
        <div class="reference-media-heading"><span class="reference-order" aria-label="Референс ${index + 1}">${index + 1}</span>
          <div><strong title="${esc(file.name)}">${esc(file.name)}</strong><small>${kind}${esc(dimensions + timing)}</small></div>
          ${removable ? `<button class="icon-btn" type="button" data-ref-action="remove-file" data-index="${index}"
            aria-label="Убрать ${esc(file.name)}" title="Убрать файл"${locked}>${icon("x", 16)}</button>` : ""}</div>
        <ol class="reference-frames" aria-label="${video ? "Кадры видео" : "Предпросмотр"}">${frames}</ol>
      </li>`;
    }).join("");
  }

  const seconds = (value) => `${Number(value.toFixed(2)).toLocaleString("ru-RU")} с`;

  function analysisDestination(choice) {
    const {engine, model, modelId, effort} = choice;
    if (engine === "openrouter") {
      return {title: ["OpenRouter", model?.label || model?.id].filter(Boolean).join(" · "),
        limits: model ? textModelInfo(model) : TEXT_ENGINE_INFO.openrouter.limits,
        problem: model?.supports_images === true ? "" : "Выберите в OpenRouter модель с поддержкой изображений."};
    }
    if (engine === "codex") {
      return {title: ["Codex", model?.label || modelId || "модель по настройкам CLI",
        effort ? `усилие ${codexEffortLabel(effort)}` : "усилие по умолчанию"].join(" · "),
        limits: TEXT_ENGINE_INFO.codex.limits,
        problem: model?.supports_images === false ? "Выберите в Codex модель с поддержкой изображений." : ""};
    }
    if (engine === "claude-code") {
      return {title: ["Claude Code", modelId || "модель по настройкам CLI"].join(" · "),
        limits: TEXT_ENGINE_INFO[engine].limits, problem: ""};
    }
    return {title: "Движок разбора", limits: "", problem: "Выберите доступный движок для разбора референсов."};
  }

  function statusOf(store, record) {
    const task = store.task;
    if (!record || task?.reference_id !== record.id) return "";
    if (task.status === "running") return `<div class="reference-job" role="status">
      <span>${esc(cancelling.has(task.id) ? "Останавливаем разбор…" : "Модель разбирает референсы…")}</span>
      <button class="btn sm" type="button" data-ref-action="cancel"${cancelling.has(task.id) ? " disabled" : ""}>Отменить разбор</button></div>`;
    if (task.status === "failed") return `<p class="reference-message err" role="alert">Не удалось разобрать набор.${task.lines?.length ? ` ${esc(task.lines.at(-1))}` : ""}</p>`;
    if (task.status === "cancelled") return '<p class="reference-message" role="status">Разбор отменён.</p>';
    return "";
  }

  function referenceMarkup(store) {
    if (!store.loaded && !store.readError) return '<p class="page-state" role="status">Загружаем наборы…</p>';
    const record = recordFor(store);
    const files = record?.files || [];
    const draft = store.drafts.get(store.selection) || {};
    const selectedEpisode = Object.hasOwn(draft, "episode") ? draft.episode : record?.episode;
    const currentEpisode = state.episode;
    const prompt = draft.prompt ?? record?.prompt ?? "";
    const request = $("#prompt").value?.trim();
    const instructions = draft.instructions ?? record?.instructions ?? "";
    const running = isRunning(store, record);
    const locked = store.busy || running || projectLocked(store) ? " disabled" : "";
    const choice = textSelection();
    const destination = analysisDestination(choice);
    const engineProblem = textSelectionProblem(choice) || destination.problem;
    const problem = engineProblem || ((projectLocked(store) || state.task?.status === "running") && !running
      ? "Сначала завершите текущую задачу." : "");
    const frames = files.reduce((total, file) => total + file.frames.length, 0);
    const hint = frames ? `${frames} ${plural(frames, "кадр", "кадра", "кадров")}` : "Кадры из набора";
    const message = store.message;
    const canUpload = isDraft(record) && files.length < maxFiles;

    return `<div class="reference-layout">
      <aside class="reference-library" aria-label="Наборы референсов">
        <div class="reference-library-head"><h4>Наборы</h4>
          <button class="btn sm ghost" type="button" data-ref-action="new" ${store.busy ? "disabled" : ""}>${icon("plus", 15)} Новый</button></div>
        <div class="reference-list">
          ${store.selection === null || store.selection === undefined ? `<button class="reference-row" aria-current="true" type="button" data-ref-action="new">
            <strong>Новый набор</strong><small>Черновик</small></button>` : ""}
          ${store.records.map(item => `<button class="reference-row" type="button" data-ref-action="select" data-id="${esc(item.id)}"
            aria-current="${item === record}" ${store.busy ? "disabled" : ""}>
            <strong title="${esc(fileLabel(item))}">${esc(fileLabel(item))}</strong>
            <small>${esc(scopeLabel(item.episode))} · ${active(item) ? "Активен" : isDraft(item) ? "Черновик" : "Отключён"}</small>
          </button>`).join("")}
        </div>
      </aside>
      <div class="reference-editor">
        ${store.readError ? `<p class="reference-message err" role="alert">${esc(store.readError)} <button class="linkish" type="button" data-ref-action="reload">Обновить список</button></p>` : ""}
        ${message ? `<p class="reference-message${message.error ? " err" : ""}" role="${message.error ? "alert" : "status"}">${esc(message.text)}</p>` : ""}
        ${store.busy ? `<p class="reference-message" role="status">${esc(store.busy)}</p>` : ""}
        ${statusOf(store, record)}
        ${files.length ? `<ol class="reference-media-list" aria-label="Файлы в порядке передачи модели">${mediaMarkup(store.project, files, isDraft(record), locked)}</ol>` : ""}
        ${canUpload ? `<div class="reference-drop${files.length ? " compact" : ""}" data-reference-drop>
          <input type="file" id="references-files" accept="${formats}" multiple hidden${locked}>
          <button class="btn" type="button" id="references-add" data-ref-action="pick"${locked}>${icon("plus", 17)} Добавить файлы</button>
          <div><p>Перетащите фото или видео сюда</p><small>До ${maxFiles} файлов по 64 МиБ · видео до 2 мин<br>JPG, PNG, WebP, MP4, MOV, WebM</small></div>
        </div>` : ""}
        ${record && !isDraft(record) ? `<section class="reference-result" aria-labelledby="references-result-title">
          <div class="reference-result-head"><h4 id="references-result-title" tabindex="-1">Инструкции</h4>
            <span class="reference-status${active(record) ? " active" : ""}">${active(record) ? "Активны" : "Отключены"}</span></div>
          <label class="sr-only" for="references-instructions">Инструкции для следующих стадий</label>
          <textarea class="field" id="references-instructions" rows="4" maxlength="${maxInstructions}"${locked}>
${esc(instructions)}</textarea>
          <div class="reference-actions">
            <button class="btn sm" type="button" id="references-save" data-ref-action="save"${locked || (Object.keys(instructionChanges(record, draft)).length ? "" : " disabled")}>Сохранить правки</button>
            <button class="btn sm ghost" type="button" data-ref-action="toggle"${locked}>${active(record) ? "Отключить" : "Включить"}</button>
          </div>
        </section>` : ""}
        <div class="reference-fields">
          <label class="fld"><span>Подсказка модели <small>необязательно</small></span>
            <textarea id="references-prompt" rows="2" maxlength="${maxPrompt}" placeholder="Цвет из первого, движение камеры из второго"${locked}>
${esc(prompt)}</textarea>
          </label>
          <label class="fld"><span>Область применения</span><select id="references-scope"${locked}>
            <option value=""${selectedEpisode ? "" : " selected"}>Весь проект</option>
            ${currentEpisode ? `<option value="${esc(currentEpisode)}"${selectedEpisode === currentEpisode ? " selected" : ""}>Текущая серия · ${esc(currentEpisode)}</option>` : ""}
            ${selectedEpisode && selectedEpisode !== currentEpisode ? `<option value="${esc(selectedEpisode)}" selected>${esc(scopeLabel(selectedEpisode))}</option>` : ""}
          </select></label>
          ${request ? `<button class="linkish" type="button" id="references-copy" data-ref-action="copy"${prompt ? " hidden" : ""}${locked}>Взять текст запроса</button>` : ""}
        </div>
        <div class="reference-destination">
          <div><strong>${esc(destination.title)}</strong><p>В запрос войдут ${esc(hint.toLowerCase())} и подсказка. Если поле пустое, модель сама предложит приёмы с учётом формата ${esc(state.data?.aspect || "проекта")}.</p>
            <p>В проекте сохраняются подготовленные кадры. Из видео берутся до 6 кадров без звука.</p>
            ${destination.limits ? `<p>${esc(destination.limits)}</p>` : ""}</div>
          ${state.text?.engines?.length ? '<button class="linkish" type="button" data-ref-action="engine">Выбрать модель</button>' : ""}
        </div>
        ${problem ? `<p class="reference-problem" id="references-problem">${esc(problem)}</p>` : ""}
        <div class="reference-actions reference-footer">
          <button class="btn primary" id="references-analyze" type="button" data-ref-action="analyze"${problem ? ' aria-describedby="references-problem"' : ""}
            ${isDraft(record) ? "" : ' title="Разбор заменит инструкции набора"'}
            ${locked || problem || !files.length ? "disabled" : ""}>${icon("sparkles", 16)} ${isDraft(record) ? "Разобрать" : "Разобрать заново"}</button>
          ${record ? `<button class="btn ghost" type="button" data-ref-action="confirm-delete"${locked}>Удалить набор</button>` : ""}
        </div>
        ${store.confirmDelete && record ? `<div class="reference-confirm" role="group" aria-label="Подтверждение удаления">
          <p>Удалить набор «${esc(fileLabel(record))}»?</p>
          <button class="btn sm danger" type="button" id="references-delete" data-ref-action="delete"${locked}>Удалить</button>
          <button class="btn sm ghost" type="button" data-ref-action="keep">Отмена</button></div>` : ""}
      </div>
    </div>`;
  }

  function render(store, focusId) {
    if (state.project === store.project) updateCount();
    if (shown !== store || state.project !== store.project) return;
    const root = $("#references-body");
    const previous = document.activeElement;
    const restore = previous?.id && root.contains(previous) ? previous.id : null;
    const selection = previous?.matches("textarea") ? [previous.selectionStart, previous.selectionEnd] : null;
    const markup = referenceMarkup(store);
    if (renderedMarkup === markup && !focusId) return;
    renderedMarkup = markup;
    root.innerHTML = markup;
    const focused = focusId || restore ? document.getElementById(focusId || restore) : null;
    focused?.focus({preventScroll: !focusId});
    if (selection && !focusId && focused?.matches("textarea")) focused.setSelectionRange(...selection);
  }

  function sync() {
    if (shown) render(shown);
  }

  function projectChanged() {
    if (shown && shown.project !== state.project) closeDialog(false);
    updateCount();
  }

  async function refresh(store, {focusId} = {}) {
    if (store.busy) {
      store.refreshAfterWrite = {focusId: focusId || store.refreshAfterWrite?.focusId};
      return;
    }
    const read = store.read = {};
    try {
      const {references} = await api(requestUrl(store));
      if (store.read !== read) return;
      store.records = references;
      store.loaded = true;
      store.readError = "";
      if (store.selection !== null && !recordFor(store)) store.selection = references[0]?.id ?? null;
    } catch (error) {
      if (store.read !== read) return;
      if (store.selection === undefined) store.selection = null;
      store.readError = `Не удалось получить наборы. ${error.message}`;
    }
    store.read = null;
    render(store, focusId);
  }

  function writeRecord(store, reference) {
    const before = store.records.findIndex(record => record.id === reference.id);
    if (before === -1) store.records.unshift(reference);
    else store.records[before] = reference;
  }

  function checkedFiles(files, slots) {
    const valid = [], errors = [];
    for (const file of files) {
      const extension = file.name.toLowerCase().match(/\.[^.]+$/)?.[0];
      if (!formats.split(",").includes(extension)) errors.push(`${file.name} · формат недоступен`);
      else if (!file.size || file.size > maxBytes) errors.push(`${file.name} · нужен непустой файл до 64 МиБ`);
      else if (valid.length >= slots) errors.push(`${file.name} · в наборе до ${maxFiles} файлов`);
      else valid.push(file);
    }
    return {valid, errors};
  }

  function startWrite(store, status) {
    if (store.read) {
      store.read = null;
      store.refreshAfterWrite ||= {};
    }
    store.busy = status;
    render(store);
  }

  function finishWrite(store, retryRead = false) {
    store.busy = null;
    const pending = store.refreshAfterWrite;
    store.refreshAfterWrite = null;
    render(store);
    if (pending || retryRead) void refresh(store, pending || {});
  }

  async function upload(store, files) {
    if (shown !== store || store.busy || projectLocked(store)) return;
    let record = recordFor(store);
    if (!isDraft(record) || isRunning(store, record)) return;
    const {valid, errors} = checkedFiles(files, maxFiles - (record?.files.length || 0));
    const versioned = Boolean(productionPanel());
    const release = versioned && valid.length ? beginProjectAction(store.project) : null;
    if (versioned && valid.length && !release) return;
    store.message = null;
    try {
      for (const [index, file] of valid.entries()) {
        startWrite(store, `Загружаем ${index + 1} из ${valid.length} · ${file.name}`);
        const query = new URLSearchParams({project: store.project, name: file.name});
        if (record) { query.set("id", record.id); query.set("revision", record.revision); }
        try {
          const {reference} = await api(`/api/references/upload?${query}`, {
            method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file,
          });
          if (!record && store.drafts.has(store.selection)) {
            store.drafts.set(reference.id, store.drafts.get(store.selection));
            clearDraft(store, store.selection);
          }
          writeRecord(store, reference);
          store.selection = reference.id;
          record = reference;
        } catch (error) {
          errors.push(`${file.name} · ${error.message}`);
          break;
        }
      }
      if (errors.length) store.message = {text: errors.join(". "), error: true};
      finishWrite(store, errors.length > 0 && valid.length > 0);
    } finally { release?.(); }
  }

  async function changeRecord(store, action, changes = {}) {
    const record = recordFor(store);
    if (!record || store.busy || isRunning(store, record) || projectLocked(store)) return;
    const versioned = Boolean(productionPanel());
    const release = versioned ? beginProjectAction(store.project, action === "analyze"
      ? {kind: "references", episode: record.episode} : {}) : null;
    if (versioned && !release) return;
    store.message = null;
    if (action === "analyze") store.task = null;
    startWrite(store, action === "analyze" ? "Запускаем разбор…" : "Сохраняем изменения…");
    try {
      const result = await post("/api/references", {project: store.project, id: record.id, revision: record.revision, action, ...changes});
      if (action === "analyze") {
        store.submittedTask = result.task.id;
        trackTask(result.task);
      }
      else if (action === "delete") {
        store.records = store.records.filter(item => item.id !== record.id);
        store.selection = store.records[0]?.id ?? null;
        clearDraft(store, record.id);
      } else {
        writeRecord(store, result.reference);
        if (action === "update") clearDraft(store, record.id, Object.keys(changes));
      }
      store.confirmDelete = false;
    } catch (error) {
      store.message = {text: error.message, error: true};
    } finally {
      finishWrite(store, Boolean(store.message?.error));
      release?.();
    }
  }

  async function cancel(task) {
    if (!task || state.task?.id !== task.id || state.task.status !== "running" || cancelling.has(task.id)) return;
    const store = storeFor(task.project);
    cancelling.add(task.id);
    render(store);
    try {
      const response = await post("/api/cancel", {task_id: task.id});
      if (response.task && state.task?.id === task.id) trackTask(response.task);
      if (!response.cancelled) cancelling.delete(task.id);
    } catch (error) {
      cancelling.delete(task.id);
      store.message = {text: error.message, error: true};
      if (shown !== store) toast(error.message, true);
    }
    render(store);
  }

  function taskChanged(previous, task) {
    if (previous?.kind === "references" && previous.status === "running" && previous.id !== task?.id) {
      const store = storeFor(previous.project);
      cancelling.delete(previous.id);
      store.task = null;
      void refresh(store);
    }
    if (task?.kind === "references" && task.project) {
      const store = storeFor(task.project);
      store.task = task;
      if (task.status !== "running") {
        cancelling.delete(task.id);
        const observed = previous?.id === task.id && previous.status === "running";
        if (task.status === "done" && (observed || store.submittedTask === task.id))
          clearDraft(store, task.reference_id, ["prompt", "instructions", "episode"]);
        const highlight = previous?.id === task.id && previous.status === "running" && task.status === "done" &&
          store.selection === task.reference_id;
        store.submittedTask = null;
        void refresh(store, {focusId: highlight ? "references-result-title" : null});
      }
    }
    sync();
  }

  function updateEditControls(store) {
    const draft = store.drafts.get(store.selection) || {};
    const record = recordFor(store);
    const save = $("#references-save");
    if (save && record) save.disabled = Boolean(store.busy || projectLocked(store) || isRunning(store, record))
      || !Object.keys(instructionChanges(record, draft)).length;
    const copy = $("#references-copy");
    if (copy) copy.hidden = Boolean(draft.prompt ?? record?.prompt);
  }

  function handleClick(store, button) {
    const action = button.dataset.refAction;
    const record = recordFor(store);
    const draft = store.drafts.get(store.selection) || {};
    if (action === "engine") {
      closeDialog();
      const model = $("#composer-ctx :is(#text-codex-model, #text-model, #text-claude-model):enabled");
      (model || $("#composer-provider:enabled") || $("#prompt-help > summary"))?.focus({preventScroll: true});
    } else if (action === "reload") void refresh(store);
    else if (action === "pick") $("#references-files").click();
    else if (action === "copy") {
      const text = $("#prompt").value.trim();
      editDraft(store, {prompt: text.slice(0, maxPrompt)});
      if (text.length > maxPrompt) store.message = {text: "Из запроса взяты первые 2 000 символов."};
      render(store, "references-prompt");
    } else if (action === "new" || action === "select") {
      store.selection = action === "new" ? null : button.dataset.id;
      store.message = null;
      store.confirmDelete = false;
      render(store, action === "new" ? "references-add" : "references-prompt");
    } else if (action === "confirm-delete" || (action === "remove-file" && record?.files.length === 1)) {
      store.confirmDelete = true;
      render(store, "references-delete");
    } else if (action === "keep") {
      store.confirmDelete = false;
      render(store);
    } else if (action === "delete") void changeRecord(store, "delete");
    else if (action === "remove-file") void changeRecord(store, "remove_file", {index: Number(button.dataset.index)});
    else if (action === "toggle") void changeRecord(store, "update", {enabled: !active(record)});
    else if (action === "save") {
      const changes = instructionChanges(record, draft);
      if (changes.instructions === "") {
        store.message = {text: "Введите инструкции или отключите набор.", error: true};
        render(store, "references-instructions");
      } else if (Object.keys(changes).length) void changeRecord(store, "update", changes);
    } else if (action === "cancel") void cancel(store.task);
    else if (action === "analyze") {
      const choice = textSelection();
      const problem = textSelectionProblem(choice) || analysisDestination(choice).problem;
      if (problem || !record?.files.length || state.task?.status === "running") { render(store); return; }
      void changeRecord(store, "analyze", {
        prompt: (draft.prompt ?? record.prompt ?? "").trim(),
        episode: Object.hasOwn(draft, "episode") ? draft.episode : record.episode,
        ...textChoicePayload(choice),
      });
    }
  }

  function open(opener, id) {
    if (!state.project) return;
    const store = storeFor(state.project);
    if (id) store.selection = id;
    openDialog(`<div class="references-dialog"><h3>Референсы</h3>
      <p class="lead">Активные инструкции действуют при следующих запусках творческих стадий и автопилота.</p>
      <div id="references-body"></div></div>`, true, false, {
      opener, onDismiss: () => { shown = null; renderedMarkup = ""; store.confirmDelete = false; },
    });
    shown = store;
    const root = $("#references-body");
    root.addEventListener("click", event => {
      const button = event.target.closest("button[data-ref-action]");
      if (shown === store && button && !button.disabled) handleClick(store, button);
    });
    root.addEventListener("input", event => {
      const field = event.target;
      if (field.id === "references-prompt") editDraft(store, {prompt: field.value.slice(0, maxPrompt)});
      if (field.id === "references-instructions") editDraft(store, {instructions: field.value.slice(0, maxInstructions)});
      updateEditControls(store);
    });
    root.addEventListener("change", event => {
      const field = event.target;
      if (field.id === "references-files") void upload(store, Array.from(field.files));
      if (field.id === "references-scope") editDraft(store, {episode: field.value || null});
      updateEditControls(store);
    });
    root.addEventListener("dragover", event => {
      const zone = event.target.closest("[data-reference-drop]");
      if (!zone || !event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      const locked = store.busy || projectLocked(store) || isRunning(store, recordFor(store));
      event.dataTransfer.dropEffect = locked ? "none" : "copy";
      if (!locked) zone.classList.add("dragging");
    });
    root.addEventListener("dragleave", event => {
      const zone = event.target.closest("[data-reference-drop]");
      if (zone && !zone.contains(event.relatedTarget)) zone.classList.remove("dragging");
    });
    root.addEventListener("drop", event => {
      if (!event.dataTransfer.files.length) return;
      event.preventDefault();
      const zone = event.target.closest("[data-reference-drop]");
      if (!zone) return;
      zone.classList.remove("dragging");
      void upload(store, Array.from(event.dataTransfer.files));
    });
    render(store);
    void refresh(store);
    void pollTask();
  }

  return {open, cancel, taskChanged, projectChanged, isOpen: () => Boolean(shown), sync,
    refreshProject: project => refresh(storeFor(project))};
})();
