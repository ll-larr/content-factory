/* Пульт конвейера: запуск стадий, приёмка, ключи, балансы.
 *
 * Панель — единственный интерфейс продукта, поэтому здесь есть всё, что тратит
 * деньги. Правило одно: смету человек видит ДО траты, а сервер запускает те же
 * CLI, что и терминал. Никакой логики конвейера в браузере нет — только показ.
 */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const esc = (s) => String(s ?? "").replace(/[&<>"]/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const money = (v) => "$" + Number(v).toFixed(4).replace(/(\.\d\d)00$/, "$1");
const icon = (name, size = 18) => window.cfIcon?.(name, size) || "";

const state = {
  text: null,          // движки, модели и текстовые стадии проекта
  textOverride: null,
  project: null,
  episode: null,
  data: null,
  task: null,
  tab: "pipe",
  poll: null,
};
const projectDrafts = new Map();

const productionPanel = () => state.data?.schema_version === 2 &&
  typeof FactoryProduction !== "undefined" ? FactoryProduction : null;
const referencesPanel = typeof FactoryReferences === "undefined" ? null : FactoryReferences;
const productionTasks = new Set(["running", "queued", "cancelling", "cancel_requested"]);
const productionRuns = new Set(["active", "cancelling", "cancel_requested"]);
const pendingProjectActions = new Map();
const refreshingProjects = new Set();
let taskStatusKnown = false;

const taskIsActive = task => productionTasks.has(task?.status);

function projectBusy(project = state.project) {
  return Boolean(project && (pendingProjectActions.size || taskIsActive(state.task) || refreshingProjects.has(project)
    || state.project === project && state.data?.schema_version === 2 &&
      (!taskStatusKnown || productionRuns.has(state.data.production_run?.status))));
}

function beginProjectAction(project, details = {}) {
  if (!project || projectBusy(project)) return null;
  pendingProjectActions.set(project, details);
  syncProjectActivity();
  return () => {
    pendingProjectActions.delete(project);
    syncProjectActivity();
  };
}

function setBusyControls(root, selector, locked) {
  if (!root) return;
  for (const control of $$(selector, root)) {
    if (locked && !control.disabled) {
      control.dataset.busyLock = "true";
      control.disabled = true;
    } else if (!locked && control.dataset.busyLock) {
      delete control.dataset.busyLock;
      control.disabled = false;
    }
  }
}

function syncProjectActivity() {
  const panel = productionPanel();
  if (!panel) return;
  panel.syncActivity();
  syncComposerActivity();
  referencesPanel?.sync();
  setBusyControls($("#tab-mixer"), "input", projectBusy());
  setBusyControls($("#tab-models"), ".text-settings :is(button[data-text-engine], select, input)", projectBusy());
}

function renderProjectMode() {
  const root = $("#project-mode");
  if (!root) return;
  root.hidden = !productionPanel();
  if (root.hidden) return;
  const mode = FactoryWorkflow.mode(state.data);
  const running = projectBusy();
  for (const radio of $$('input[name="project-autonomy"]', root)) {
    radio.checked = radio.value === mode;
    radio.disabled = running;
  }
  const toggle = $("#bypass-permission");
  toggle.checked = mode === "full" && state.data.bypass_permission === true;
  toggle.disabled = running || mode !== "full";
  const hint = mode === "full"
    ? "Принимать новые дубли автоматически в пределах согласованных разрешений и лимита."
    : "Автоматическая приёмка доступна в режиме Авто.";
  $("#bypass-hint").textContent = hint;
  $("#project-bypass").title = hint;
}

// Платные стадии в порядке конвейера. Названия человеческие, id — те, что
// понимает CLI. Какие из них показывать, решает жанр проекта: у познавательного
// нет липсинка, а в режиме кадров нечего снимать отрезками.
const ALL_STAGES = [
  { id: "characters", label: "Референсы", icon: "folder-open" },
  { id: "storyboard", label: "Кадры", icon: "panels-top-left" },
  { id: "segments", label: "Отрезки", icon: "clapperboard" },
  { id: "audio", label: "Звук", icon: "headphones" },
  { id: "foley", label: "Фоли", icon: "volume-2" },
  { id: "lipsync", label: "Липсинк", icon: "mic" },
  { id: "render", label: "Монтаж", icon: "film" },
];

function stagesForProject() {
  const d = state.data;
  if (!d) return ALL_STAGES;
  return ALL_STAGES.filter((s) => {
    if (s.id === "characters") return d.genre.has_characters;
    if (s.id === "lipsync") return d.genre.lipsync;
    if (s.id === "segments") return d.visual_mode !== "stills";
    return true;
  });
}

async function api(path, options) {
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({ error: "ответ не разобрать" }));
  if (!res.ok) throw Object.assign(new Error(data.error || res.statusText), {status: res.status, code: data.code});
  return data;
}

const post = (path, body) => api(path, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

function toast(message, isError = false) {
  if (productionPanel()) $$(".toast").forEach((el) => el.remove());
  const el = document.createElement("div");
  el.className = "toast" + (isError ? " err" : "");
  el.setAttribute?.("role", isError ? "alert" : "status");
  el.textContent = message;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), isError ? 8000 : 4000);
}

/* ── Диалоги и мобильное меню ─────────────────────── */
const veil = $("#veil");
const veilBody = $("#veil-body");
const rail = $("#rail");
const mobileRail = window.matchMedia?.("(max-width: 900px)");
let dialogOpener;
let dialogDismiss;
let drawerOpen = false;

function syncModality() {
  const dialogOpen = veil.hidden === false;
  $(".main").inert = dialogOpen || drawerOpen;
  rail.inert = dialogOpen || (Boolean(mobileRail?.matches) && !drawerOpen);
}

function setDrawer(open, restoreFocus = true) {
  if (open && !mobileRail?.matches) return;
  drawerOpen = open;
  rail.toggleAttribute("data-open", open);
  if (open) {
    rail.setAttribute("role", "dialog");
    rail.setAttribute("aria-modal", "true");
  } else {
    rail.removeAttribute("role");
    rail.removeAttribute("aria-modal");
  }
  const toggle = $("#rail-toggle");
  toggle.setAttribute("aria-expanded", String(open));
  $("#rail-shade").hidden = !open;
  syncModality();
  if (open) $("#rail-close").focus();
  else if (restoreFocus) toggle.focus();
}

function openDialog(html, wide = false, production = false, {opener, onDismiss} = {}) {
  if (veil.hidden !== false) dialogOpener = opener || document.activeElement;
  dialogDismiss?.();
  dialogDismiss = onDismiss;
  veil.classList.toggle("prod-veil", production);
  if (productionPanel() || production) $$(".toast").forEach((el) => el.remove());
  veilBody.innerHTML = `<span class="sr-only" tabindex="0" data-focus-guard="start"></span>
    <div class="dlg${wide ? " wide" : ""}" role="dialog" aria-modal="true" tabindex="-1">
      <button class="closex icon-btn" type="button" data-close aria-label="Закрыть">${icon("x") || "×"}</button>
      ${html}<p class="note err dialog-error" role="alert" hidden></p>
    </div>
    <span class="sr-only" tabindex="0" data-focus-guard="end"></span>`;
  veil.hidden = false;
  syncModality();

  const dialog = veilBody.querySelector?.(".dlg");
  if (!dialog) return;
  const heading = dialog.querySelector("h2, h3");
  if (heading) {
    heading.id ||= "dialog-title";
    dialog.setAttribute("aria-labelledby", heading.id);
  } else {
    dialog.setAttribute("aria-label", "Диалог");
  }
  dialog.focus({preventScroll: true});
}

function closeDialog(restoreFocus = true) {
  if (veil.hidden) return;
  veil.hidden = true;
  veilBody.innerHTML = "";
  syncModality();
  if (restoreFocus) {
    const opener = dialogOpener?.isConnected && !dialogOpener.disabled && dialogOpener.getClientRects().length &&
      !dialogOpener.closest("[inert]") ? dialogOpener : $(drawerOpen ? "#rail-close" : "#workspace");
    opener?.focus?.({preventScroll: true});
  }
  const dismiss = dialogDismiss;
  dialogOpener = null;
  dialogDismiss = null;
  dismiss?.();
}

function wrapFocus(event) {
  const guard = event.target.dataset?.focusGuard;
  if (!guard) return;
  if (event.currentTarget === rail && !drawerOpen) return;
  const items = $$('button, input, select, textarea, a[href], summary, audio[controls], video[controls], [tabindex]',
    event.currentTarget).filter((element) =>
    !element.hasAttribute("data-focus-guard") && !element.disabled &&
    element.tabIndex >= 0 && element.getClientRects().length);
  const next = guard === "start" ? items.at(-1) : items[0];
  next?.focus();
}

function showDialogError(box, message) {
  if (!box?.isConnected || veil.hidden) { toast(message, true); return; }
  box.textContent = message;
  box.hidden = false;
  box.scrollIntoView({block: "nearest"});
}

veil.addEventListener("focusin", wrapFocus);
rail.addEventListener("focusin", wrapFocus);
veil.addEventListener("click", (e) => {
  if (e.target === veil || e.target.closest("[data-close]")) closeDialog();
});
$("#rail-toggle").addEventListener("click", () => setDrawer(!drawerOpen));
$("#rail-close").addEventListener("click", () => setDrawer(false));
$("#rail-shade").addEventListener("click", () => setDrawer(false));
rail.addEventListener("click", (e) => {
  if (drawerOpen && e.target.closest('[data-prod="section"]')) {
    setDrawer(false);
    scrollWorkspace(true);
  }
});
mobileRail?.addEventListener("change", () => {
  if (drawerOpen && !mobileRail.matches) {
    setDrawer(false, false);
    if (veil.hidden) scrollWorkspace(true);
  } else syncModality();
});

/* ── Рейка ─────────────────────────────────────────── */
const PROJECT_FORMATS = [
  {id: "wide_16x9", title: "Кино и сериал", aspect: "16:9", frame: "rectangle-horizontal",
    cover: "/cover-wide.svg", width: 576, height: 324, description: "Горизонтальный кадр для фильма или нескольких серий."},
  {id: "shorts_9x16", title: "Короткое видео", aspect: "9:16", frame: "rectangle-vertical",
    cover: "/cover-short.svg", width: 360, height: 640, description: "Вертикальный кадр для короткого ролика."},
];

function renderWelcome() {
  $("#tab-pipe").innerHTML = `<section class="welcome" id="welcome" aria-labelledby="welcome-title">
    <h1 id="welcome-title">Создайте первый проект</h1>
    <p>Выберите формат кадра. Затем задайте жанр, тему и длительность.</p>
    <div class="format-grid">${PROJECT_FORMATS.map(({id, title, aspect, frame, cover, width, height, description}) => `
      <button class="format-card" type="button" data-new-format="${id}" aria-labelledby="format-title-${id}"
        aria-describedby="format-aspect-${id} format-description-${id}">
        <img class="format-cover" src="${cover}" width="${width}" height="${height}" alt="">
        <span class="format-body">
          <span class="format-corners">
            <span class="format-aspect" id="format-aspect-${id}">${icon(frame, 14)} ${aspect}</span>
            <span class="format-arrow" aria-hidden="true">${icon("arrow-right", 17)}</span>
          </span>
          <span class="format-copy">
            <span class="format-title" id="format-title-${id}">${title}</span>
            <span class="format-description" id="format-description-${id}">${description}</span>
          </span>
        </span>
      </button>`).join("")}</div>
  </section>`;
}

function needProject(title, description) {
  return `<header class="page-heading"><h1>${title}</h1></header>
    <div class="need-project">
      <h2>Сначала создайте проект</h2><p>${description}</p>
      <button class="btn primary" type="button" data-open-project>${icon("plus", 16)} Новый проект</button>
    </div>`;
}

function selectProject(name) {
  const prompt = $("#prompt");
  if (state.project) projectDrafts.set(state.project, prompt.value);
  textRequest++;
  state.project = name;
  state.episode = null;
  state.data = null;
  state.text = null;
  state.textChoice = null;
  state.textOverride = null;
  $("#ladder-block").hidden = true;
  $("#budget").hidden = true;
  $("#episodes").hidden = true;
  $("#composer-say").hidden = true;
  prompt.value = projectDrafts.get(name) || "";
  setPipeCount(0);
  referencesPanel?.projectChanged();
  renderTextComposer();
  if (typeof FactoryProduction !== "undefined") FactoryProduction.unmount();
}

let projectIndexRevision = 0;

async function loadProjects() {
  const revision = projectIndexRevision;
  const { projects, names = {} } = await api("/api/projects", {cache: "no-store"});
  // Запрос, начатый до подтверждённого удаления, мог вернуть старый список.
  if (revision !== projectIndexRevision) return loadProjects();
  if (!projects.includes(state.project)) selectProject(projects[0] || null);
  closeProjectMenu();
  $("#projects").innerHTML = projects.map((project) => {
    const name = Object.hasOwn(names, project) ? names[project] : project;
    return `<div class="project-card">
      <button class="proj" type="button" data-project="${esc(project)}" aria-current="false">
        <span data-project-icon aria-hidden="true"></span>
        <span class="project-name" title="${esc(name)}">${esc(name)}</span>
      </button>
      <button class="icon-btn project-settings" type="button" data-project-settings
        aria-label="Действия проекта «${esc(name)}»" aria-expanded="false" aria-haspopup="menu"
        title="Действия проекта">${icon("settings", 16)}</button>
    </div>`;
  }).join("");
  updateProjectSelection();
  if (!projects.length) renderWelcome();
}

function updateProjectSelection() {
  $$(".proj[data-project]").forEach((button) => {
    const active = button.dataset.project === state.project;
    button.setAttribute("aria-current", String(active));
    const glyph = button.querySelector("[data-project-icon]");
    if (glyph) glyph.innerHTML = icon(active ? "folder-open" : "folder", 17);
  });
}

let projectMenu = null;

function watchProjectActivity(session, project, notice, onChange) {
  let closed = false;
  let timer;
  const setStatus = (message) => {
    if (session.blocked === message) return;
    session.blocked = message;
    notice.hidden = !message;
    notice.textContent = message || "";
    onChange(Boolean(message));
  };
  async function check() {
    try {
      const {busy, reason} = await api(`/api/project-status?project=${encodeURIComponent(project)}`);
      if (!closed) setStatus(busy ? `Проект занят. ${reason}` : null);
    } catch {
      // Сервер повторяет проверку при записи. Сохраняем уже полученный запрет.
      if (!closed && session.blocked === "Проверяем состояние проекта…") setStatus(null);
    }
    if (!closed) timer = setTimeout(check, 1500);
  }
  session.stopWatching = () => {
    closed = true;
    clearTimeout(timer);
  };
  setStatus("Проверяем состояние проекта…");
  void check();
}

function closeProjectMenu(restoreFocus = false) {
  if (!projectMenu) return;
  const {menu, opener} = projectMenu;
  projectMenu.stopWatching?.();
  projectMenu = null;
  menu.remove();
  opener.setAttribute("aria-expanded", "false");
  opener.removeAttribute("aria-controls");
  if (restoreFocus) opener.focus({preventScroll: true});
}

function openProjectMenu(card, point) {
  const opener = $("[data-project-settings]", card);
  const select = $(".proj[data-project]", card);
  const {project} = select.dataset;
  closeProjectMenu();
  const menu = document.createElement("div");
  menu.className = "project-menu";
  menu.innerHTML = `
    <div id="project-menu" role="menu" aria-label="${esc(opener.getAttribute("aria-label"))}">
      <button type="button" role="menuitem" tabindex="-1" data-project-action="edit">
        ${icon("pencil", 16)} Редактировать бриф
      </button>
      <button type="button" role="menuitem" tabindex="-1" class="project-menu-danger" data-project-action="delete">
        ${icon("trash-2", 16)} Удалить проект
      </button>
    </div>
    <p class="project-menu-reason" role="status" hidden></p>`;
  card.appendChild(menu);
  const items = $$("[role=menuitem]", menu);
  projectMenu = {menu, opener, project};
  watchProjectActivity(projectMenu, project, $(".project-menu-reason", menu), (busy) => {
    for (const item of items) item.setAttribute("aria-disabled", String(busy));
    const rect = opener.getBoundingClientRect();
    const left = point?.x ?? rect.right - menu.offsetWidth;
    const top = point?.y ?? rect.bottom + 5;
    menu.style.left = `${Math.max(8, Math.min(left, document.documentElement.clientWidth - menu.offsetWidth - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(top, document.documentElement.clientHeight - menu.offsetHeight - 8))}px`;
  });
  opener.setAttribute("aria-expanded", "true");
  opener.setAttribute("aria-controls", "project-menu");
  items[0].focus({preventScroll: true});
}

rail.addEventListener("contextmenu", (event) => {
  const card = event.target.closest(".project-card");
  if (!card || event.target.closest(".project-menu")) return;
  event.preventDefault();
  const point = event.clientX || event.clientY ? {x: event.clientX, y: event.clientY} : undefined;
  openProjectMenu(card, point);
});

rail.addEventListener("keydown", (event) => {
  const {key} = event;
  const card = event.target.closest(".project-card");
  if (card && (key === "ContextMenu" || (event.shiftKey && key === "F10"))) {
    event.preventDefault();
    openProjectMenu(card);
    return;
  }
  if (!projectMenu) return;
  if (key === "Escape" || key === "Tab") {
    closeProjectMenu(true);
    if (key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
    }
    return;
  }
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(key)) return;
  const items = $$("[role=menuitem]", projectMenu.menu);
  const index = items.indexOf(document.activeElement);
  const direction = key === "ArrowDown" ? 1 : -1;
  const next = key === "Home" ? 0 : key === "End" ? items.length - 1
    : (index + direction + items.length) % items.length;
  event.preventDefault();
  items[next].focus({preventScroll: true});
});

rail.addEventListener("scroll", () => closeProjectMenu(), true);
window.addEventListener("resize", () => closeProjectMenu());

function renderLadder() {
  const d = state.data;
  if (productionPanel()) {
    $("#ladder-block").hidden = true;
    return;
  }
  $("#ladder-label").textContent = "Стадии";
  $("#ladder-block").hidden = !state.episode;
  const next = d.next?.kind === "paid" ? d.next.run : null;
  const counts = {};
  const ep = currentEpisode();
  (ep ? ep.items : []).forEach((item) => {
    const stage = item.id.split("/")[1];
    counts[stage] = counts[stage] || { total: 0, waiting: 0, done: 0 };
    counts[stage].total += 1;
    if (item.status === "generated") counts[stage].waiting += 1;
    if (item.status === "done" || item.status === "accepted_with_notes") counts[stage].done += 1;
  });

  const rows = stagesForProject().map((s) => {
    const c = counts[s.id] || null;
    let cls = "";
    let amt = "—";
    if (c) {
      amt = `${c.done}/${c.total}`;
      cls = c.waiting ? "s-wait" : (c.done === c.total ? "s-done" : "s-now");
      if (c.waiting) amt = `${c.waiting} ждут`;
    }
    if (next === s.id) cls = cls || "s-now";
    return `<li class="${cls}"><i class="pip"></i><span class="nm">${esc(s.label)}</span>
      <span class="amt">${esc(amt)}</span></li>`;
  }).join("");
  $("#ladder").innerHTML = `<ul class="ladder">${rows}</ul>`;
}

function renderBudget() {
  const b = state.data.budget;
  const limit = b.limit === null ? null : Number(b.limit);
  const spent = Number(b.spent || 0);
  const box = $("#budget");
  box.hidden = false;
  $("#budget").innerHTML = `
    <div class="row"><span class="cap">Бюджет проекта</span>
      <span class="val">${money(spent)}${limit === null ? "" : " / " + money(limit)}</span></div>
    ${limit === null
      ? '<div class="cap budget-note">Лимит не задан</div>'
      : limit > 0 ? `<progress class="meter" max="${limit}" value="${spent}"
          aria-label="Расход бюджета проекта"></progress>` : ""}`;
}

async function loadBalances() {
  const box = $("#balances");
  const refresh = $("#refresh-balances");
  refresh.disabled = true;
  box.innerHTML = '<div class="muted hint-inline">Обновляем…</div>';
  try {
    const { balances } = await api("/api/balances");
    box.innerHTML = balances.map((row) => {
      const known = row.balance !== null && row.balance !== undefined;
      const low = known && row.balance < 5;
      const cls = known ? (low ? "low" : "") : (row.reason === "ключ не задан" ? "off" : "unknown");
      const contents = `
        <span class="who"><i></i>${esc(row.provider)}</span>
        <span class="amt">${known ? money(row.balance) : "—"}
          ${row.reason ? icon("chevron-down", 12) : ""}</span>`;
      return row.reason ? `<details class="bal-details"><summary class="bal ${cls}">${contents}</summary>
        <p class="bal-reason">${esc(row.reason)} ${providerConsole(row)}</p></details>`
        : `<div class="bal ${cls}">${contents}</div>`;
    }).join("");
  } catch (e) {
    box.innerHTML = `<div class="err hint-inline">${esc(e.message)}</div>`;
  } finally {
    refresh.disabled = false;
  }
}

/* ── Конвейер ──────────────────────────────────────── */
const currentEpisode = () =>
  (state.data.episodes || []).find((e) => e.id === state.episode)
  || (state.data.episodes || [])[0];

function renderEpisodes() {
  const eps = state.data.episodes || [];
  if (!eps.some((e) => e.id === state.episode)) state.episode = eps.length ? eps[0].id : null;
  const box = $("#episodes");
  const keepEpisodeFocus = box.contains?.(document.activeElement);
  box.hidden = !eps.length;
  box.toggleAttribute?.("data-single", eps.length === 1);
  box.innerHTML = eps.map((e) =>
    `<button type="button" data-episode="${esc(e.id)}" aria-label="Эпизод ${esc(e.id)}"
      aria-pressed="${e.id === state.episode}">${esc(e.id)}</button>`
  ).join("");
  const active = box.querySelector?.('[aria-pressed="true"]');
  active?.scrollIntoView({block: "nearest", inline: "nearest"});
  if (keepEpisodeFocus) active?.focus({preventScroll: true});
}

function setPipeCount(count) {
  const badge = $("[data-tab-count]");
  badge.hidden = !count;
  badge.textContent = count || "";
}

function renderPipe() {
  setPipeCount(0);
  renderProjectMode();
  if (productionPanel()) {
    return productionPanel().mount(state.project, state.episode, state.data);
  }
  if (typeof FactoryProduction !== "undefined") FactoryProduction.unmount();
  const d = state.data;
  const ep = currentEpisode();
  const waiting = ep ? ep.items.filter((i) => i.status === "generated") : [];

  // Остаток по платной стадии называется вслух: прерванная съёмка запускается
  // снова и доснимает недостающее, но подпись у неё та же, что в первый раз, —
  // и «раскадровка» во второй раз читается как «всё заново за мои деньги»
  // (живой прогон 2026-09-11). Число считает сервер той же сметой.
  const left = d.next && typeof d.next.remaining === "number"
    ? ` · осталось ${d.next.remaining} шт`
    : "";
  const nextText = d.next
    ? `<b>${esc(d.next.stage)}</b> ${esc(d.next.episode || "")} — ${esc(d.next.label)}${left}`
    : "нечего делать: всё закрыто или ждёт приёмки";

  // Автономный режим ведёт конвейер сам, ручной — по шагу за нажатие. Режим
  // живёт в брифе (`autonomy`), потому что его же читает код, держащий потолок
  // трат: панель не заводит для этого второго имени.
  const auto = d.autonomy === "full";
  const checkNext = !auto && (d.next?.run || d.next?.stage) === "factcheck";
  const checkProblem = checkNext ? factCheckActionProblem(d.next.episode) : "";

  // В шапке формат, а не легаси-type: у познавательного сериала type всё ещё
  // animated_series, и показывать это человеку значит врать о жанре, который
  // тут же назван отдельной строкой.
  const head = `<header class="next">
    <div>
      <span class="eyebrow">${esc(d.format_label || d.format)} · ${esc(d.aspect)}</span>
      <h1>${esc(d.theme || state.project)}</h1>
      <p>Следующий шаг: ${nextText}</p>
      ${checkNext ? `<p class="note" id="fc-next-detail">${FACT_CHECK_NOTICE}</p>
        <p class="note err" id="fc-next-status"${checkProblem ? "" : " hidden"}>${esc(checkProblem)}</p>` : ""}
      <p class="muted sub-line">
        ${durationLine(ep)} ·
        ${d.forecast ? `готовое видео от ~${money(d.forecast.total)} ·` : ""}
        отрезок ${esc(d.segment_seconds)} с ·
        кадр ${esc(d.models.image?.model || d.models.image)} ·
        видео ${esc(d.models.video?.model || d.models.video)}</p>
    </div>
    <div class="go">
      ${d.next || (auto && (d.awaiting_text?.length || d.episodes.some(e => e.awaiting)))
        ? `<button class="btn primary" id="run-pipeline"
             ${checkNext ? `data-fc-episode="${esc(d.next.episode)}" data-fc-status="fc-next-status"
               aria-describedby="fc-next-detail fc-next-status"` : ""}
             title="${esc(auto
               ? "идёт по шагам сам, пока не упрётся в человека или в потолок бюджета"
               : checkNext ? checkProblem || FACT_CHECK_NOTICE
               : d.next?.kind === "paid"
                 ? "платная стадия — сначала смета"
                 : "текстовая стадия, провайдерам видео не платит")}"
             ${d.next?.kind === "unknown" || checkProblem ? "disabled" : ""}
             >${auto ? "Запустить конвейер" : "Следующий шаг"}${
               d.next ? " · " + esc(d.next.stage) : " · одобрить и дальше"}</button>`
        : `<span class="muted">Конвейер прошёл: делать нечего или всё ждёт приёмки</span>`}
      <button class="btn" id="estimate-btn">${icon("wallet", 16)} Смета эпизода</button>
    </div>
  </header>

  <details class="section-panel"><summary>Настройки проекта</summary>
  <div class="settings-row">
    <label class="setting">
      <span class="eyebrow">Жанр</span>
      <span class="pill-static">${esc(d.genre.label)}${d.genre.problem
        ? ' <span class="err">· карточка не прочитана</span>' : ""}</span>
    </label>

    <label class="setting">
      <span class="eyebrow">Язык контента</span>
      <select class="field" id="language">${d.languages.map((l) =>
        `<option value="${esc(l.code)}"${l.code === d.language ? " selected" : ""}
          >${esc(l.label)}</option>`).join("")}</select>
    </label>

    <div class="setting">
      <span class="eyebrow">Как выглядит серия</span>
      ${d.visual_modes.length > 1
        ? `<div class="chip-ep">
            <button data-mode="video" aria-pressed="${d.visual_mode === "video"}">Видеоряд</button>
            <button data-mode="stills" aria-pressed="${d.visual_mode === "stills"}">Кадры</button>
          </div>`
        : `<span class="pill-static">${d.visual_mode === "stills"
            ? "Кадры под озвучку" : "Видеоряд"} · жанр другого не допускает</span>`}
      <span class="hint-inline muted">${d.visual_mode === "stills"
        ? "отрезки не снимаются: кадр висит столько, сколько говорит его реплика"
        : "снимаются отрезки — это дороже кадров примерно в десять раз"}</span>
    </div>

    <div class="setting">
      <span class="eyebrow">Кто ведёт конвейер</span>
      <div class="chip-ep">
        <button data-autonomy="checkpoints" aria-pressed="${!auto}">Вручную</button>
        <button data-autonomy="full" aria-pressed="${auto}">Автономно</button>
      </div>
      <span class="hint-inline muted">${auto
        ? "смета всего остатка и одно подтверждение на старте; дальше шаги идут подряд, пока не кончится работа, не откажет стадия или не понадобится человек"
        : "по шагу за нажатие: перед платной стадией показывается смета"}</span>
    </div>

    <label class="setting">
      <span class="eyebrow">Длительность серии, с</span>
      <input class="field" id="episode-seconds" type="number" min="1" step="1"
        value="${ep && ep.duration.target_sec ? esc(ep.duration.target_sec) : ""}">
      <span class="hint-inline muted">цель из брифа; из неё считается прогноз
        стоимости до раскадровки</span>
    </label>

    <label class="setting">
      <span class="eyebrow">Длительность отрезка</span>
      ${d.segment_options.length
        ? `<select class="field" id="segment-seconds">${d.segment_options.map((v) =>
            `<option value="${v}"${v === d.segment_seconds ? " selected" : ""}
              >${v} с</option>`).join("")}</select>`
        : `<input class="field" id="segment-seconds" type="number" min="1" step="1"
             value="${esc(d.segment_seconds)}">`}
      <span class="hint-inline muted">${d.segment_options.length
        ? "сетка объявлена карточкой видеомодели — другое число она не снимет"
        : "сетка у этой модели не объявлена; последнее слово за гейтом модели"}</span>
    </label>

    <label class="setting">
      <span class="eyebrow">Потолок бюджета, $</span>
      <input class="field" id="budget-limit" type="number" min="0" step="1"
        placeholder="нет" value="${d.budget.limit === null ? "" : esc(d.budget.limit)}">
      <span class="hint-inline muted">потрачено ${money(d.budget.spent)}; не
        задан — ограничения нет, задан — стадия за него не вылезет</span>
    </label>

    <div class="setting">
      <span class="eyebrow">Проект</span>
      <button class="btn sm danger ghost" id="delete-project">${icon("trash-2", 16)} Удалить проект</button>
      ${typeof FactoryProduction !== "undefined"
        ? '<button class="btn sm ghost" data-prod="migrate">Перенести дубли в формат 2</button>' : ""}
      <span class="hint-inline muted">удаляет всё дерево вместе с оплаченными
        генерациями; спросит имя целиком</span>
    </div>
  </div></details>`;

  const stages = `<h2 class="sec">Запустить стадию
      <span class="hint">смета показывается до траты</span></h2>
    <div class="stages">${stagesForProject().map((s) => `
      <button class="stage-btn" data-stage="${s.id}">
        ${icon(s.icon, 17)}<b>${esc(s.label)}</b></button>`).join("")}</div>`;

  const taskBox = `<div id="task-box"></div>`;

  // Тексты ждут человека так же, как кадры: разница только в том, чем их
  // принимают — кадр кнопкой ревью, сценарий одобрением. Держать их в разных
  // концах экрана значит прятать половину очереди.
  const texts = d.awaiting_text || [];
  const textRows = texts.length
    ? `<div class="tbl-wrap"><table>
        <thead><tr><th>артефакт</th><th>состояние</th><th></th></tr></thead>
        <tbody>${texts.map((a) => `<tr>
          <td class="mono"><button class="linkish artifact"
            data-artifact="${esc(a.path)}" title="открыть">${esc(a.path)}</button></td>
          <td><span class="badge s-${esc(a.state.split("_")[0])}">${esc(a.state)}</span></td>
          <td><button class="btn sm" data-approve="${esc(a.path)}">Одобрить</button></td>
        </tr>`).join("")}</tbody></table></div>`
    : "";

  const review = (waiting.length ? `<div class="cards">${waiting.map(cardHtml).join("")}</div>` : "")
    + textRows
    + (waiting.length || texts.length ? "" : `<div class="empty">На приёмке ничего нет.</div>`);

  const arts = `<div class="tbl-wrap"><table>
    <thead><tr><th>артефакт</th><th>состояние</th><th>правки</th><th></th></tr></thead>
    <tbody>${d.artifacts.map((a) => `<tr>
      <td class="mono">${a.state === "missing"
        ? esc(a.path)
        : `<button class="linkish artifact" data-artifact="${esc(a.path)}"
             title="открыть">${esc(a.path)}</button>`}</td>
      <td><span class="badge s-${esc(a.state.split("_")[0])}">${esc(a.state)}</span></td>
      <td class="muted">${esc(a.feedback)}</td>
      <td>${a.state === "draft" || a.state.startsWith("stale")
        ? `<button class="btn sm" data-approve="${esc(a.path)}">Одобрить</button>` : ""}</td>
    </tr>`).join("")}</tbody></table></div>`;

  const finals = ep && ep.final.length
    ? `<h2 class="sec">Файлы монтажа</h2><div class="cards">${ep.final.map((f) =>
        `<div class="card"${d.aspect === "9:16" ? " data-portrait" : ""}><video src="/media/${encodeURIComponent(state.project)}/${f}"
          controls playsinline preload="metadata"></video>
          <div class="meta"><span class="id">${esc(f)}</span></div></div>`).join("")}</div>`
    : "";

  const queue = waiting.length + texts.length;
  // Кнопки на весь ряд: семьдесят кадров по одному — это не решение, а работа
  // кликами. Отклонение спрашивает причину, одну на весь ряд.
  const bulk = queue
    ? `<span class="bulk">
        <button class="btn sm" id="accept-all">Принять всё (${queue})</button>
        ${waiting.length
          ? `<button class="btn sm ghost danger" id="reject-all"
               >Отклонить генерации (${waiting.length})</button>` : ""}
      </span>`
    : "";
  $("#tab-pipe").innerHTML = head + stages + taskBox + factCheckBlock(ep) +
    `<h2 class="sec">Ждёт приёмки${bulk}</h2>` + review +
    `<h2 class="sec">Тексты</h2>` + arts +
    finals;

  setPipeCount(queue);
  renderTask();
  fitComposer();
}

/* Плановая длительность серии. Точное число даёт только режим отрезков: там
   длительность задаём мы. В режиме кадров её задаёт реплика, а меряет её
   монтаж — поэтому «не меньше», а не выдуманное точное число. */
function durationLine(ep) {
  const d = ep && ep.duration;
  const target = d && d.target_sec ? ` (цель ${Math.round(d.target_sec)} с)` : "";
  if (!d || d.planned_sec === null || d.planned_sec === undefined) {
    return `длительность: нет плана съёмки${target}`;
  }
  // Секунды везде: в брифе, в поле настройки и здесь. Перевод в минуты по
  // дороге заставлял бы человека считать в уме, сверяя экран с файлом.
  return `${d.exact ? "" : "не меньше "}${Math.round(d.planned_sec)} с${target}`;
}

function fitComposer() {
  const composer = $(".composer");
  composer.hidden = state.tab !== "pipe" || !state.data;
  if (composer.hidden) closeComposerMenus();
}

// Блок проверки фактов: только там, где жанр её требует, — ключа у остальных
// нет вовсе. Вердикт приходит с сервера от той же функции, которой отказывает
// approve: два ответа об одном состоянии человек прочитал бы как ошибку панели.
function factCheckBlock(ep) {
  const fc = ep && ep.fact_check;
  if (!fc) return "";

  const state_ = fc.passed
    ? `<span class="fc-ok">проверено</span>`
    : `<span class="fc-no">не пройдена</span>`;
  const meta = fc.exists
    ? `<span class="mono">${fc.claims ?? "?"} утв. · ${esc(fc.judge === "jev" ? "Codex + Jev" : fc.engine || "—")}${
        fc.checked_at ? " · " + esc(fc.checked_at.slice(0, 16).replace("T", " ")) : ""}</span>`
    : "";

  // Источники СЧИТАЮТСЯ, но не перечисляются: человеку у пульта важен вердикт,
  // а не то, чем его получили. Перечень занимал пол-экрана после каждой
  // проверки; сами ссылки никуда не делись — они в отчёте, который открывается
  // кнопкой рядом.
  const sources = fc.sources.length
    ? `<span class="muted">· ${fc.sources.length} ${plural(fc.sources.length,
        "источник", "источника", "источников")}</span>`
    : "";

  // Блокеры приходят от того же гейта, которым отказывает запуск. Пока они
  // есть, кнопки нет вовсе: нажатие всё равно кончится отказом сервера, а
  // проверяющий, позванный на серию без сценария, честно откажется выносить
  // вердикт — и это читается как поломка движка, а не как «сначала сценарий».
  const blocked = (fc.blockers || []).length > 0;
  const why = blocked ? fc.blockers.join("; ") : fc.problem;
  const engineProblem = fc.passed || blocked ? "" : factCheckActionProblem(ep.id);

  return `<h2 class="sec">Проверка фактов
      <span class="hint">без неё сценарий не одобрится</span></h2>
    <div class="fc">
      <div class="fc-head">${state_}${meta}${sources}
        ${fc.exists ? `<button class="linkish" id="fc-report">отчёт</button>` : ""}
        ${fc.passed || blocked ? "" : `<button class="btn sm ghost" id="fc-run"
          ${engineProblem || textLaunching.has(state.project) ? "disabled" : ""} data-fc-episode="${esc(ep.id)}"
          data-fc-status="fc-engine-status" aria-describedby="fc-detail fc-engine-status"
          >${fc.exists ? "Проверить заново" : "Проверить факты"}</button>`}</div>
      ${fc.passed ? "" : `<p class="note">${esc(why)}</p>`}
      ${fc.passed || blocked ? "" : `<p class="note" id="fc-detail">${FACT_CHECK_NOTICE}</p>
        <p class="note err" id="fc-engine-status"${engineProblem ? "" : " hidden"}>
        ${esc(engineProblem)}</p>`}
    </div>`;
}

/* Русское склонение по числу: «1 источник», «2 источника», «5 источников».
   Без него счётчик читается как машинный вывод, а панель — продукт. */
function plural(n, one, few, many) {
  const mod100 = n % 100;
  if (mod100 >= 11 && mod100 <= 14) return many;
  const mod10 = n % 10;
  if (mod10 === 1) return one;
  if (mod10 >= 2 && mod10 <= 4) return few;
  return many;
}

// Артефакт открывается той же ручкой, что отдаёт кадры и готовые серии:
// containment проверяет сервер (`webapp.media_path`), панель только показывает.
async function showArtifact(rel, title = "") {
  const project = state.project;
  const episode = state.episode;
  const url = `/media/${encodeURIComponent(project)}/${rel.split("/").map(encodeURIComponent).join("/")}`;
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error("файл не читается");
    const text = await res.text();
    if (state.project !== project || state.episode !== episode) return;
    openDialog(`<h3>${esc(title || rel)}</h3>
      <pre class="fc-report">${esc(text)}</pre>`, true);
  } catch (e) { if (state.project === project) toast(e.message, true); }
}

async function showFactCheckReport() {
  const ep = currentEpisode();
  if (!ep || !ep.fact_check) return;
  const project = state.project;
  const url = `/media/${encodeURIComponent(project)}/${ep.fact_check.report}`;
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error("отчёт не читается");
    const text = await res.text();
    if (state.project !== project || state.episode !== ep.id) return;
    openDialog(`<h3>Отчёт проверки · ${esc(ep.id)}</h3>
      <p class="lead">В отчёте указаны вердикт, источники и версия сценария, к которой относится проверка.</p>
      <pre class="fc-report">${esc(text)}</pre>`, true);
  } catch (e) { toast(e.message, true); }
}

/* Чем показывать единицу приёмки, решает РАСШИРЕНИЕ её файла: в очереди рядом
   стоят кадр, отрезок и реплика диктора. До 2026-09-11 всё, кроме .mp4,
   рисовалось тегом <img>, и реплика приезжала битой иконкой — принять её можно
   было только не слушав, то есть приёмки звука не существовало. */
const AUDIO_EXT = [".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"];
const VIDEO_EXT = [".mp4", ".webm", ".mov"];
const ends = (file, list) => list.some((ext) => file.toLowerCase().endsWith(ext));

function cardHtml(item) {
  const src = item.file
    ? `/media/${encodeURIComponent(state.project)}/${item.file}`
    : null;
  const video = src && ends(item.file, VIDEO_EXT);
  const portrait = state.data?.aspect === "9:16" && (video || item.id.split("/")[1] === "storyboard");
  const media = !src ? `<div class="empty plain">файла нет</div>`
    : video
      ? `<video src="${src}" controls playsinline preload="metadata" data-item="${esc(item.id)}"></video>`
    : ends(item.file, AUDIO_EXT)
      // Звук показать нечем — его слушают. Плеер с controls и есть та самая
      // кнопка play; preload="none" потому, что реплик в серии сотни и тянуть
      // их все ради полоски прогресса значит платить трафиком за картинку.
      ? `<div class="sound"><audio src="${src}" controls preload="none"
           data-item="${esc(item.id)}"></audio></div>`
      : `<img src="${src}" loading="lazy" alt="" data-zoom="${esc(item.id)}">`;
  return `<div class="card"${portrait ? " data-portrait" : ""}>${media}
    <div class="meta">
      <span class="id">${esc(item.id.split("/").slice(-2).join("/"))}</span>
      <div class="row">
        <button class="btn sm" data-review="accept" data-item="${esc(item.id)}">Принять</button>
        <button class="btn sm danger" data-review="reject" data-item="${esc(item.id)}">Отклонить</button>
      </div>
    </div></div>`;
}

/* ── Задача ────────────────────────────────────────── */
function renderTask() {
  const box = $("#task-box");
  if (!box) return;
  const t = state.task;
  const references = t?.kind === "references";
  if (!t || ["production", "audio_preview", "timeline"].includes(t.kind) || (references && t.project !== state.project)) {
    box.innerHTML = "";
    return;
  }

  const running = t.status === "running";
  const label = { running: "идёт", done: "готово", failed: "не получилось",
                  cancelled: "прервано" }[t.status] || t.status;
  box.innerHTML = `<div class="task ${esc(t.status)}">
    <div class="head">
      ${running ? '<span class="spin"></span>' : ""}
      <b>${references ? "Разбор референсов" : esc(t.stage || t.kind)}</b>
      <span class="muted">${esc(label)}${t.exit_code === null || t.exit_code === undefined
        ? "" : " · код " + t.exit_code}</span>
      <span class="spacer"></span>
      ${references && referencesPanel ? '<button class="btn sm" type="button" id="references-task-open">Открыть набор</button>' : ""}
      ${running ? '<button class="btn sm danger" id="cancel-task">Отменить</button>' : ""}
    </div>
    <div class="log" id="task-log">${esc((t.lines || []).join("\n")) || "…"}</div>
  </div>`;
  const log = $("#task-log");
  if (log) log.scrollTop = log.scrollHeight;
}

let taskPollRequest = 0;

function showTask(task) {
  const previous = state.task;
  state.task = task;
  renderTask();
  if (previous?.id !== task?.id || previous?.status !== task?.status) referencesPanel?.taskChanged(previous, task);
  window.FactoryTimeline?.taskChanged?.(previous, task);
  productionPanel()?.taskChanged(previous, task);
  syncProjectActivity();
}

function trackTask(task) {
  taskStatusKnown = true;
  taskPollRequest++;
  showTask(task);
  clearTimeout(state.poll);
  state.poll = setTimeout(pollTask, 700);
}

async function pollTask({hydrate = false} = {}) {
  const request = ++taskPollRequest;
  clearTimeout(state.poll);
  try {
    const { task } = await api("/api/task");
    if (request !== taskPollRequest) return;
    taskStatusKnown = true;
    const previous = state.task;
    const stopped = taskIsActive(previous) && (task?.id !== previous.id || !taskIsActive(task));
    const finished = stopped && task && task.id === previous.id;
    const project = state.project;
    const versioned = Boolean(productionPanel());
    const refresh = stopped && !hydrate && previous?.project === project
      && !["references", "production", "audio_preview", "timeline"].includes(previous.kind);
    if (refresh && versioned) refreshingProjects.add(project);
    try {
      showTask(task);
      if (refresh) {
        await loadProject({refreshText: !versioned});
        if (finished && state.project === project) announceTask(task, versioned);
      } else if (finished && !hydrate && !versioned && task.kind === "voices") {
        await loadProject();
        announceTask(task, false);
      }
    } finally {
      if (refresh && versioned) {
        refreshingProjects.delete(project);
        syncProjectActivity();
      }
    }
  } catch (e) {
    if (request !== taskPollRequest) return;
    if (!hydrate && !productionPanel()) toast(e.message, true);
  } finally {
    if (request === taskPollRequest && (hydrate || productionPanel() || taskIsActive(state.task))) {
      state.poll = setTimeout(pollTask, taskIsActive(state.task) ? 1000 : 3500);
    }
  }
}

function announceTask(task, versioned) {
  const label = versioned ? FactoryWorkflow.forStep(task.stage)?.title || task.stage : task.stage;
  const success = task.status === "done";
  if (!versioned) toast(success ? `Стадия ${label} завершена`
    : `Стадия ${label}: ${task.status}, код ${task.exit_code}`, !success);
  if (versioned && (task.kind !== "text" || task.status === "cancelled")) {
    $("#composer-say").hidden = true;
    return;
  }
  const draft = task.episode ? `episodes/${task.episode}/.last-answer.md` : ".last-answer.md";
  say(`${success ? "Готово" : "Стадия завершилась с ошибкой"} · <b>${esc(label)}</b>
    <button class="linkish" data-artifact="${esc(draft)}">Открыть ответ</button>`, !success);
}

/* Подтверждение автономного прогона: смета остатка ПО ВСЕМУ проекту и один
   вопрос. Дальше режим не спрашивает ничего — ни сметы по шагам, ни одобрений,
   — поэтому единственное честное место для вопроса здесь.

   Ответ ждём обещанием: диалог живёт до нажатия, а решение человека нужно
   раньше, чем уйдёт первый платный запрос. */
function confirmAutonomous(project) {
  return new Promise(async (resolve) => {
    const needsCheck = (state.data?.episodes || []).some(ep => ep.fact_check && !ep.fact_check.passed);
    let est;
    try {
      est = await api(`/api/estimate?project=${encodeURIComponent(project)}`);
    } catch (e) {
      toast("смету не посчитать: " + e.message, true);
      resolve(false);
      return;
    }
    const rows = est.episodes.map((ep) => `<tr><td>${esc(ep.episode)}</td>
      <td class="muted">${esc(ep.rows.map((r) => r.stage).join(", ") || "—")}</td>
      <td class="mono right">${money(ep.total)}</td></tr>`).join("")
      // Серии без плана съёмки: их цену называет прогноз по брифу. Отказ
      // отвечать («станет известно после раскадровки») хуже честного «от».
      + (est.forecast
        ? `<tr><td>${esc(est.forecast.episodes_without_plan.join(", "))}</td>
             <td class="muted">по брифу: ${esc(est.forecast.rows
               .map((r) => `${r.stage} ×${r.count}`).join(", ") || "—")}</td>
             <td class="mono right">от ~${money(est.forecast.total)}</td></tr>`
        : "");
    const problems = est.problems.length
      ? `<p class="note err">${est.problems.map(esc).join("<br>")}</p>` : "";
    // Прогноз — не замер, и допущения, из которых он собран, человек обязан
    // видеть рядом с числом: иначе «от ~$12» читается как обещание.
    const assumptions = est.forecast
      ? `<p class="note">Прогноз по брифу считан так: ${
          esc(est.forecast.assumptions.join("; "))}. Музыка, эффекты и фоли в
         него не входят — их в плане может не быть вовсе.</p>`
      : "";
    const total = est.total + (est.forecast?.total ?? 0);
    const budget = est.budget
      ? `<p class="note">Потолок ${money(est.budget.limit)}, потрачено
         ${money(est.budget.spent)}; после этой сметы останется
         ${money(est.budget.left - total)}. Стадия, вылезающая за потолок,
         остановится сама.</p>`
      : `<p class="note">Потолок бюджета не задан — режим остановится только
         сам: когда работы кончатся, стадия откажет или понадобится человек.</p>`;
    if (needsCheck && !state.text) await loadText();
    if (state.project !== project) { resolve(false); return; }
    const checkProblem = needsCheck ? factCheckServiceProblem() : "";

    openDialog(`<h3>Запустить проект «${esc(project)}» автономно?</h3>
      <p class="lead">Шаги пойдут подряд без подтверждений: панель будет
        одобрять чекпоинты сама (в файле останется <span class="mono">approved_by:
        auto</span>) и запускать платные стадии без сметы по каждой. Ниже —
        остаток работ по всем сериям на сейчас; по ходу он может вырасти:
        раскадровка следующих серий ещё не написана.</p>
      <div class="tbl-wrap"><table>
        <thead><tr><th>серия</th><th>стадии</th><th class="right">сумма</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="3" class="muted">платить пока не за что</td></tr>'}</tbody>
        <tfoot><tr><td>Итого</td><td class="muted">тексты платятся токенами движка
          и в сумму не входят</td>
          <td class="mono right">${est.forecast ? "от ~" : ""}${
            money(total)}</td></tr></tfoot>
      </table></div>${assumptions}${problems}${budget}
      ${needsCheck ? `<p class="note">${FACT_CHECK_NOTICE}</p>` : ""}
      ${checkProblem ? `<p class="note err">${esc(checkProblem)}</p>` : ""}
      <div class="actions">
        <button class="btn ghost" data-close id="auto-cancel">Отмена</button>
        <span class="spacer"></span>
        <button class="btn primary" id="auto-confirm" ${checkProblem ? "disabled" : ""}>Запустить автономно</button>
      </div>`, false, false, {onDismiss: () => resolve(false)});

    $("#auto-confirm").addEventListener("click", () => {
      resolve(true);
      closeDialog();
    });
  });
}

/* Автономный режим ведёт СЕРВЕР (`factory/autopilot.py`): он одобряет
   чекпоинты, принимает сгенерированное и запускает следующий шаг сам. В
   браузере этой логики нет намеренно — закрытая вкладка не должна
   останавливать прогон, а две цепочки (тут и там) спорили бы за одну задачу. */

/* Попросить сервер начать автономный прогон. Смета показана и подтверждена
   здесь же; дальше вопросов не будет — в этом и смысл режима. */
async function startAutonomous() {
  if (productionPanel()) { await productionPanel().launch({mode: "full"}); return; }
  const project = state.project;
  if (!(await confirmAutonomous(project))) return;
  try {
    const result = await post("/api/autopilot", { project });
    (result.lines || []).forEach((line) => toast(line));
    if (result.started) {
      trackTask(result.started);
      toast(`Запущено автономно: ${result.started.stage}`);
    } else {
      toast("Автономный режим: запускать нечего — смотри журнал");
    }
    await loadProject();
  } catch (e) { toast(e.message, true); }
}

async function runStage(stage, episode = state.episode) {
  if (productionPanel()) { await productionPanel().launch({mode: "checkpoints", stage}, episode); return; }
  const project = state.project;
  // Смета — до траты. Монтаж ничего не тратит, его спрашивать незачем.
  if (stage === "render") {
    await startStage(project, episode, stage);
    return;
  }
  let est;
  try {
    est = await api(`/api/estimate?project=${encodeURIComponent(project)}` +
                    `&episode=${encodeURIComponent(episode)}`);
  } catch (e) {
    toast("смету не посчитать: " + e.message, true);
    return;
  }
  const rows = est.rows.map((r) => `<tr><td>${esc(r.stage)}</td>
    <td class="mono">${r.count}</td>
    <td class="mono right">${money(r.cost)}</td></tr>`).join("");
  const budget = est.budget
    ? `<p class="note">Потрачено ${money(est.budget.spent)} из ${money(est.budget.limit)};
       после этой сметы останется ${money(est.budget.left - est.total)}.</p>`
    : `<p class="note">Потолок бюджета не задан (<span class="mono">budget_usd</span>
       в project.json).</p>`;
  const problems = est.problems.length
    ? `<p class="note err">${est.problems.map(esc).join("<br>")}</p>` : "";

  openDialog(`
    <h3>Смета остатка · ${esc(project)} · ${esc(episode)}</h3>
    <p class="lead">Считается по фактическим ценам карточек; уже снятое и принятое
      не считается. Запускается стадия <b>${esc(stage)}</b> — она возьмёт из этого
      остатка свою часть.</p>
    <div class="tbl-wrap"><table>
      <thead><tr><th>стадия</th><th>шт</th><th class="right">сумма</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="3" class="muted">платить не за что</td></tr>'}</tbody>
      <tfoot><tr><td>Итого</td><td></td>
        <td class="mono right">${money(est.total)}</td></tr></tfoot>
    </table></div>${problems}${budget}
    <div class="actions">
      <button class="btn ghost" data-close>Отмена</button><span class="spacer"></span>
      <button class="btn primary" id="confirm-run">Запустить ${esc(stage)}</button>
    </div>`);

  $("#confirm-run").addEventListener("click", async () => {
    closeDialog();
    await startStage(project, episode, stage);
  });
}

async function startStage(project, episode, stage) {
  if (productionPanel()) return;
  try {
    const { task } = await post("/api/run", {
      project, episode, stage,
    });
    trackTask(task);
    toast(`Запущено: ${stage}`);
  } catch (e) {
    toast(e.message, true);
  }
}

/* ── Ключи ─────────────────────────────────────────── */
function providerConsole(provider) {
  return provider.console_url ? `<a class="linkish" href="${esc(provider.console_url)}"
    target="_blank" rel="noopener noreferrer">Кабинет TypeSafe</a>` : "";
}

async function renderKeys() {
  const box = $("#tab-keys");
  box.innerHTML = '<div class="page-state muted" role="status">Загружаем ключи…</div>';
  try {
    const { keys } = await api("/api/keys");
    box.innerHTML = `
      <header class="page-heading"><div>
        <h1>Ключи провайдеров</h1>
        <p>Ключи хранятся в локальном файле <code>.env</code>. Панель показывает только маски значений.</p>
      </div></header>
      <div class="key-grid">${keys.map((k) => `<article class="key-card section-panel">
        <div class="key-head">${icon("key-round", 18)}<h2>${esc(k.provider)}</h2></div>
        <p class="key-role">${esc(k.roles)}</p>
        <p class="key-env muted">${esc(k.env)}</p>
        ${providerConsole(k)}
        <div class="key-value">
          ${k.set ? `<span class="mask" aria-label="Маска ключа">${esc(k.mask)}</span>`
            : '<span class="badge">Ключ не задан</span>'}
          <button class="btn sm ${k.set ? "" : "primary"}" data-key="${esc(k.provider)}"
            aria-label="${k.set ? "Заменить" : "Задать"} ключ ${esc(k.provider)}">${k.set ? "Заменить" : "Задать"}</button>
        </div>
      </article>`).join("")}</div>`;
  } catch (e) {
    box.innerHTML = `<div class="empty err">${esc(e.message)}</div>`;
  }
}

function askKey(provider) {
  openDialog(`
    <h3>Ключ ${esc(provider)}</h3>
    <p class="lead">После сохранения ключ доступен сразу.</p>
    <label class="fld"><span>Ключ провайдера</span>
      <input id="key-input" type="password" autocomplete="off" spellcheck="false">
    </label>
    <div class="actions">
      <button class="btn ghost" data-close>Отмена</button><span class="spacer"></span>
      <button class="btn primary" id="save-key">Сохранить</button>
    </div>`);
  const input = $("#key-input");
  const error = $(".dialog-error");
  input.focus({preventScroll: true});
  $("#save-key").addEventListener("click", async () => {
    const value = input.value.trim();
    if (!value) { showDialogError(error, "Введите ключ провайдера"); input.focus(); return; }
    try {
      await post("/api/keys", { provider, value });
      closeDialog();
      toast(`Ключ ${provider} сохранён`);
      await Promise.all([renderKeys(), loadBalances(), state.project ? loadText() : undefined]);
      if (state.tab === "keys" && veil.hidden && document.activeElement === document.body)
        $(`#tab-keys [data-key="${CSS.escape(provider)}"]`)?.focus();
    } catch (e) {
      showDialogError(error, e.message);
    }
  });
}

/* ── Текстовые стадии ──────────────────────────────── */
const TEXT_ENGINE_INFO = {
  "claude-code": {label: "Claude Code", limits: "Запрос использует лимиты сессии Claude Code."},
  codex: {label: "Codex", limits: "Запрос использует лимиты подписки ChatGPT."},
  openrouter: {label: "OpenRouter", limits: "OpenRouter списывает токены по тарифу выбранной модели."},
};
const FACT_CHECK_NOTICE = "Codex + Jev. Codex соберёт утверждения и отрывки из источников и передаст их в TypeSafe. Jev вынесет вердикт. Проверка расходует лимиты обоих сервисов.";
const textEngineLabel = (option) => TEXT_ENGINE_INFO[option.name]?.label || option.label || option.name;
const unavailableTextEngine = (option) => option.reason || "Движок недоступен.";
const textChoiceSaving = new Set();
const textLaunching = new Set();
let textRequest = 0;
let claudeModels = null;
let composerControlsMarkup = "";
let composerStagesMarkup = "";
const stageMenu = $("#composer-stages");
const composerMenus = [stageMenu, $("#prompt-help")];

function closeComposerMenus(except) {
  for (const menu of composerMenus) {
    if (menu !== except && menu.open) menu.open = false;
  }
}

for (const menu of composerMenus) {
  menu.addEventListener("toggle", () => {
    if (menu.open) closeComposerMenus(menu);
    if (menu === stageMenu) renderFactCheckComposer();
  });
}
$("#prompt").addEventListener("input", renderFactCheckComposer);

function openTextRequest() {
  $("#prompt").focus({preventScroll: true});
}

function textRate(value) {
  return Number.isFinite(value) ? money(value) : "";
}

function textModelInfo(model) {
  const input = textRate(model.input_per_million);
  const output = textRate(model.output_per_million);
  const rates = [input && `вход ${input}`, output && `выход ${output}`].filter(Boolean).join(" · ");
  return rates ? `За 1 млн токенов · ${rates}` : "Тариф модели недоступен.";
}

function openRouterModelOption(model, selectedId) {
  const input = textRate(model.input_per_million);
  const output = textRate(model.output_per_million);
  const rate = input && output ? ` · ${input}/${output} за млн` : "";
  return `<option value="${esc(model.id)}"${model.id === selectedId ? " selected" : ""}>${esc(model.label || model.id)}${rate}</option>`;
}

const CODEX_EFFORT_LABELS = new Map([
  ["none", "Выключено"], ["minimal", "Минимальное"], ["low", "Низкое"], ["medium", "Среднее"],
  ["high", "Высокое"], ["xhigh", "Очень высокое"], ["max", "Максимальное"],
  ["ultra", "Ультра"], ["persistent", "Продолжительное"],
]);
const CODEX_COMMON_EFFORTS = ["low", "medium", "high", "xhigh", "max"];

const codexEffortLabel = (effort) => CODEX_EFFORT_LABELS.has(effort) ? `${CODEX_EFFORT_LABELS.get(effort)} (${effort})` : effort;

function codexEfforts(modelId) {
  const catalog = state.text?.codex_models || [];
  const model = catalog.find(entry => entry.id === modelId);
  if (model) return model.efforts;
  return catalog.length ? catalog[0].efforts.filter(value => catalog.every(entry => entry.efforts.includes(value))) : CODEX_COMMON_EFFORTS;
}

function codexTextFields(scope, modelId, effort, disabled = "") {
  const catalog = state.text?.codex_models || [];
  const model = catalog.find(entry => entry.id === modelId);
  const efforts = codexEfforts(modelId);
  const project = scope === "project-codex";
  const defaultEffort = model?.default_effort ? ` · ${codexEffortLabel(model.default_effort)}` : "";
  const defaultModelLabel = project ? "По умолчанию" : "Из CLI";
  const effortTitle = effort ? codexEffortLabel(effort) : "По умолчанию" + defaultEffort;
  const heading = project ? "eyebrow" : "sr-only";
  const modelControl = catalog.length ? `<select class="field" id="${scope}-model"
      title="${esc(model?.label || modelId || "Модель из настроек Codex CLI")}"${disabled}>
      <option value=""${modelId ? "" : " selected"}>${defaultModelLabel}</option>
      ${modelId && !model ? `<option value="${esc(modelId)}" selected>${esc(modelId)} · вне каталога</option>` : ""}
      ${catalog.map(entry => `<option value="${esc(entry.id)}"${entry.id === modelId ? " selected" : ""}>${esc(entry.label || entry.id)}</option>`).join("")}
    </select>` : `<input class="field" type="text" id="${scope}-model" value="${esc(modelId)}"
      placeholder="${project ? "По умолчанию или ID" : defaultModelLabel}" title="Каталог CLI недоступен. Можно указать ID модели."
      spellcheck="false" autocomplete="off" maxlength="256"${disabled}>`;
  return `<label class="setting" for="${scope}-model">
      <span class="${heading}">Модель Codex</span>
      ${modelControl}
      ${project && !catalog.length ? '<span class="hint-inline muted">Каталог CLI недоступен. Можно указать ID модели.</span>' : ""}
    </label>
    <label class="setting" for="${scope}-effort">
      <span class="${heading}">Усилие Codex</span>
      <select class="field" id="${scope}-effort" title="Усилие Codex · ${esc(effortTitle)}"${disabled}>
        <option value=""${effort ? "" : " selected"}>${project ? "По умолчанию" + esc(defaultEffort) : "Авто"}</option>
        ${effort && !efforts.includes(effort) ? `<option value="${esc(effort)}" selected disabled>${esc(project ? codexEffortLabel(effort) + " · сохранено" : effort)}</option>` : ""}
        ${efforts.map(value => `<option value="${esc(value)}"${value === effort ? " selected" : ""}>${esc(project ? codexEffortLabel(value) : value)}</option>`).join("")}
      </select>
    </label>`;
}

function textEngineIssues(engines, active) {
  const others = engines.filter(option => option.available === false && option.name !== active);
  if (!others.length) return "";
  const title = others.length === 1 ? `${textEngineLabel(others[0])} недоступен` : "Недоступные движки";
  return `<details class="engine-issues"><summary>${esc(title)}</summary>
    <ul>${others.map(option => `<li><b>${esc(textEngineLabel(option))}</b> · ${esc(unavailableTextEngine(option))}</li>`).join("")}</ul>
  </details>`;
}

function projectTextEngine(saved = state.data?.text) {
  return state.data?.text_engine_explicit || saved?.model || saved?.effort ? saved?.engine : null;
}

function textSelection({projectOnly = false} = {}) {
  const engines = state.text?.engines || [];
  const saved = state.data?.text;
  const override = projectOnly ? null : state.textOverride;
  const defaultEngine = projectTextEngine(saved) || engines.find(option => option.available)?.name;
  const engine = override?.engine || defaultEngine;
  const selected = engines.find(option => option.name === engine);
  const models = state.text?.models || [];
  if (engine === "codex") {
    const codexOverride = Boolean(override?.codexOverride);
    const configured = codexOverride ? override : saved?.engine === engine ? saved : null;
    const modelId = configured?.model || null;
    const effort = configured?.effort || null;
    const model = state.text?.codex_models?.find(entry => entry.id === modelId);
    return {engines, engine, selected, models, model, modelId, effort, codexOverride};
  }
  if (engine === "claude-code") {
    const modelId = (override?.engine === engine && override.model) || (saved?.engine === engine && saved.model) || null;
    return {engines, engine, selected, models, model: null, modelId, effort: null};
  }
  const modelId = (override?.engine === "openrouter" ? override.model : null) ||
    (saved?.engine === "openrouter" ? saved.model : null);
  const model = engine === "openrouter" ? (modelId ? models.find(entry => entry.id === modelId) : models[0]) : null;
  return {engines, engine, selected, models, model, modelId: model?.id || null, effort: null};
}

function textChoicePayload(choice) {
  return {engine: choice.engine, model: choice.modelId, ...(choice.engine === "codex" ? {
    effort: choice.effort, ...(choice.codexOverride ? {codex_override: true} : {}),
  } : {})};
}

function chooseManualCodex(field, value) {
  const choice = textSelection();
  if (choice.engine !== "codex" || choice[field] === value) return;
  const model = field === "modelId" ? value : choice.modelId;
  const effort = field === "effort" ? value : codexEfforts(model).includes(choice.effort) ? choice.effort : null;
  state.textOverride = {engine: "codex", model, effort, codexOverride: true};
  renderTextComposer();
}

function textSelectionProblem({engine, selected, model, models}) {
  if (!state.text) return "Настройки движков ещё загружаются.";
  if (textChoiceSaving.has(state.project)) return "Сохраняем движок проекта…";
  if (!selected?.available) {
    if (selected) return `${textEngineLabel(selected)} · ${unavailableTextEngine(selected)}`;
    return state.text.problem || "Выберите доступный движок для текста.";
  }
  if (engine === "openrouter" && !model) {
    return models.length ? "Выберите модель OpenRouter." : (state.text.problem || "Каталог моделей OpenRouter недоступен.");
  }
  return "";
}

function factCheckServiceProblem() {
  if (!state.text) return "Проверяем доступность Codex и Jev…";
  const check = state.text.fact_check;
  return check?.available ? "" : check?.reason || state.text.problem || "Проверка фактов недоступна.";
}

function factCheckActionProblem(episode = state.episode) {
  const check = state.data?.episodes?.find(ep => ep.id === episode)?.fact_check;
  return check?.blockers?.join(". ") || factCheckServiceProblem();
}

function textActionProblem(stageId, choice, episode = state.episode) {
  if (stageId === "factcheck") return factCheckActionProblem(episode);
  const stage = state.text?.stages?.find(option => option.id === stageId);
  return textSelectionProblem(choice) || stage?.blocked || "";
}

function composerLocked() {
  return textLaunching.has(state.project) || Boolean(productionPanel() && projectBusy());
}

function renderFactCheckComposer() {
  const stages = state.text?.stages || [];
  const check = stages.some(stage => stage.id === "factcheck");
  const inPrompt = check && guessStage($("#prompt").value || "") === "factcheck";
  const problem = check ? factCheckActionProblem() : "";
  const notice = $("#composer-factcheck");
  const factCheckText = check ? [FACT_CHECK_NOTICE, problem].filter(Boolean).join(" ") : "";
  notice.hidden = !check || (!inPrompt && !stageMenu.open);
  if (notice.textContent !== factCheckText) notice.textContent = factCheckText;

  const regular = stages.filter(stage => stage.id !== "factcheck");
  const unavailable = textSelectionProblem(textSelection()) || (regular.some(stage => !stage.blocked)
    ? "" : regular[0]?.blocked || "Текстовые стадии пока недоступны.");
  const limits = $("#composer-limits");
  limits.hidden = !unavailable || inPrompt;
  if (limits.textContent !== unavailable) limits.textContent = unavailable;

  const locked = composerLocked();
  const send = $("#send");
  send.disabled = locked || Boolean(inPrompt ? problem : unavailable);
  const caption = inPrompt ? "Проверить факты" : "Запустить";
  send.title = locked ? "Дождитесь завершения текущей задачи" : (inPrompt ? problem : unavailable) || caption;
  send.setAttribute?.("aria-describedby", inPrompt ? "composer-factcheck" : "composer-limits");
  const label = send.querySelector?.("[data-send-label]");
  if (label && label.textContent !== caption) label.textContent = caption;
  fitComposer();
}

function syncComposerActivity() {
  const stages = $("#text-stages");
  const blocked = textSelectionProblem(textSelection());
  const buttons = (state.text?.stages || []).map(stage => {
    const factcheck = stage.id === "factcheck";
    const reason = factcheck ? factCheckActionProblem() : blocked || stage.blocked;
    const title = reason || (factcheck ? FACT_CHECK_NOTICE : (stage.outputs || []).join(", ") || "разговор, файлы не пишутся");
    return `<button type="button" data-text="${esc(stage.id)}" ${reason ? "disabled" : ""}
      ${factcheck ? 'aria-describedby="composer-factcheck"' : ""} title="${esc(title)}"
      >${esc(factcheck ? `${stage.label} · Codex + Jev` : stage.label)}</button>`;
  }).join("");
  const markup = buttons || "<p>Текстовые стадии пока недоступны.</p>";
  if (composerStagesMarkup !== markup) {
    composerStagesMarkup = markup;
    stages.innerHTML = markup;
  }
  setBusyControls(stages, "button[data-text]", composerLocked());
  renderFactCheckComposer();
}

async function loadText() {
  const project = state.project;
  const request = ++textRequest;
  let t;
  try {
    t = await api(`/api/text?project=${encodeURIComponent(project)}`);
  } catch (e) {
    t = { stages: [], engines: [], models: [], problem: e.message };
  }
  if (state.project !== project || request !== textRequest) return;
  state.text = t;
  renderTextComposer();
  if (claudeModels || !t.engines?.some(option => option.name === "claude-code" && option.available)) return;
  // Алиасы одинаковы для всех проектов и приходят вместе с настройками моделей.
  try {
    const {text} = await api(`/api/models?project=${encodeURIComponent(project)}`);
    if (Array.isArray(text?.models)) claudeModels = text.models;
  } catch {
    // У Claude Code остаётся рабочее значение из проекта или CLI.
    return;
  }
  if (claudeModels && state.project === project && request === textRequest) renderTextComposer();
}

function composerModelControl({engine, selected, models, model, modelId, effort}) {
  if (engine === "codex") {
    return `<div class="composer-codex">${codexTextFields("text-codex", modelId, effort, selected?.available ? "" : " disabled")}</div>`;
  }
  if (engine === "openrouter") {
    return `<select class="field" id="text-model" aria-label="Модель OpenRouter" aria-describedby="composer-limits"
      title="${esc(model?.label || model?.id || "Модель OpenRouter")}" ${models.length && selected?.available ? "" : "disabled"}>
      ${model ? "" : `<option value="" selected disabled>${models.length ? "Выберите модель" : "Нет доступных моделей"}</option>`}
      ${models.map(entry => openRouterModelOption(entry, model?.id)).join("")}</select>`;
  }
  if (engine === "claude-code") {
    const aliases = claudeModels || [];
    const savedModel = state.data?.text?.engine === engine ? state.data.text.model : null;
    const choices = [...new Set([savedModel, ...aliases, modelId].filter(Boolean))];
    return `<select class="field" id="text-claude-model" aria-label="Модель Claude Code"
      title="${esc(modelId || "Модель из настроек Claude Code")}" ${selected?.available && aliases.length ? "" : "disabled"}>
      ${savedModel ? "" : `<option value=""${modelId ? "" : " selected"}>Модель CLI</option>`}
      ${choices.map(id => `<option value="${esc(id)}"${id === modelId ? " selected" : ""}>${esc(id)}</option>`).join("")}</select>`;
  }
  return '<select class="field" id="composer-model" aria-label="Текстовая модель" disabled><option>Модель</option></select>';
}

function renderTextComposer() {
  const choice = textSelection();
  const {engines, engine, selected, model} = choice;
  const blocked = textSelectionProblem(choice);
  const markup = `<select class="field" id="composer-provider" aria-label="Движок для ручных запросов"
    aria-describedby="composer-limits" title="${esc(blocked || (selected ? textEngineLabel(selected) : "Текстовый движок"))}"
    ${engines.some(option => option.available) ? "" : "disabled"}>
    ${selected ? "" : `<option value="" selected disabled>${engine ? esc(TEXT_ENGINE_INFO[engine]?.label || engine) : "Движок"}</option>`}
    ${engines.map(option => `<option value="${esc(option.name)}"${option.name === engine ? " selected" : ""}${option.available ? "" : " disabled"}>
      ${esc(option.name === "claude-code" ? "Claude" : textEngineLabel(option))}</option>`).join("")}</select>
    ${composerModelControl(choice)}`;
  if (composerControlsMarkup !== markup) {
    const controls = $("#composer-ctx");
    const focused = controls.contains(document.activeElement) ? document.activeElement.id : null;
    composerControlsMarkup = markup;
    controls.innerHTML = markup;
    if (focused) document.getElementById(focused)?.focus({preventScroll: true});
  }
  $("#composer-rate").textContent = blocked || (model && engine === "openrouter"
    ? textModelInfo(model) : TEXT_ENGINE_INFO[engine]?.limits || "");
  $("#composer-scope").textContent = "Этот выбор действует для ручных запросов. Автопилот берёт настройки из проекта.";
  $("#composer-engine-issues").innerHTML = textEngineIssues(engines, engine);
  for (const button of $$("[data-fc-episode]")) {
    const problem = factCheckActionProblem(button.dataset.fcEpisode);
    button.disabled = Boolean(problem) || textLaunching.has(state.project);
    const status = document.getElementById(button.dataset.fcStatus);
    status.textContent = problem;
    status.hidden = !problem;
    if (button.hasAttribute("title")) button.title = problem || FACT_CHECK_NOTICE;
  }
  referencesPanel?.sync();
  syncComposerActivity();
  productionPanel()?.syncActivity();
}

// `episode` передаётся явно там, где стадия его не имеет: у исследования и
// библии серии нет, и подпись «серия ep01» в журнале была бы выдумкой.
/* Что стало с последним запросом из строки промпта. Тост живёт секунды и
   исчезает — человек, отошедший от экрана, не узнавал ни об отказе («идёт
   другая стадия»), ни о том, что стадию не удалось угадать по тексту, и видел
   ровно ничего. Эта строка остаётся, пока не появится следующий ответ. */
function say(html, bad = false) {
  const box = $("#composer-say");
  if (!box) return;
  box.innerHTML = html;
  box.classList.toggle("err", bad);
  box.hidden = false;
}

async function runTextStage(stageId, request, episode = state.episode) {
  const project = state.project;
  const versioned = Boolean(productionPanel());
  if (!project || composerLocked()) return false;
  const choice = textSelection();
  const problem = textActionProblem(stageId, choice, episode);
  if (problem) {
    say(esc(problem), true);
    if ($(".composer").hidden) toast(problem, true);
    return false;
  }
  const release = versioned ? beginProjectAction(project, {kind: "text", stage: stageId, episode}) : null;
  if (versioned && !release) return false;
  textLaunching.add(project);
  if (!versioned) renderTextComposer();
  const label = state.text?.stages?.find(stage => stage.id === stageId)?.label || stageId;
  say(`Запускаю <b>${esc(label)}</b>${episode ? " · " + esc(episode) : ""}…`);
  try {
    const selection = stageId === "factcheck" && choice.engine !== "codex" ? {engine: "codex"} : textChoicePayload(choice);
    const { task } = await post("/api/text", {
      project, episode, stage: stageId, request: request || "", ...selection,
    });
    trackTask(task);
    if (state.project === project) {
      if (versioned) $("#composer-say").hidden = true;
      else {
        say(`Идёт <b>${esc(label)}</b>${episode ? " · " + esc(episode) : ""} — ход видно в журнале ниже`);
        $("#task-box")?.scrollIntoView({block: "nearest"});
      }
    }
    return true;
  } catch (e) {
    if (e.status === 409 && versioned) await pollTask({hydrate: true});
    if (state.project === project) say(`Не удалось запустить. ${esc(e.message)}`, true);
    if (state.project !== project || $(".composer").hidden) toast(e.message, true);
    return false;
  } finally {
    textLaunching.delete(project);
    release?.();
    if (state.project === project) renderTextComposer();
  }
}

async function submitTextDraft(stageId, draftText) {
  const project = state.project;
  if (!await runTextStage(stageId, draftText.trim())) return;
  if (state.project === project) {
    const prompt = $("#prompt");
    if (prompt.value === draftText) {
      prompt.value = "";
      renderFactCheckComposer();
    }
  } else if (projectDrafts.get(project) === draftText) {
    projectDrafts.delete(project);
  }
}

// Что человек имел в виду: стадия из текста запроса, иначе спросим кнопкой.
function guessStage(text) {
  const map = [
    // Раньше сценария: «проверь факты в сценарии» — это проверка, а не новый
    // сценарий, и переписать вместо проверки было бы дорогой ошибкой.
    [/факт|достоверн|фактчек/i, "factcheck"],
    [/питч|вариант/i, "pitch"],
    [/иссл|research|источник/i, "research"],
    [/библи|иде[юя]|арк[уа]|стайл|стиль/i, "story"],
    [/сценар/i, "script"],
    [/персонаж|герой|карточк/i, "characters"],
    [/раскадр|кадр/i, "storyboard"],
    [/звук|озвуч|реплик/i, "audio_plan"],
  ];
  for (const [re, id] of map) {
    if (re.test(text) && (state.text?.stages || []).some((s) => s.id === id)) return id;
  }
  return null;
}

/* ── Окружение ─────────────────────────────────────── */
// Баннер говорит ровно то же, что скажет render.py, отказываясь собирать
// эпизод: формулировки живут в factory/environment.py, здесь только показ.
async function loadEnvironment() {
  let tools;
  try {
    ({ tools } = await api("/api/environment"));
  } catch { return; }
  const missing = tools.filter((t) => !t.found);
  const box = $("#env-warn");
  box.hidden = !missing.length;
  if (!missing.length) return;
  box.innerHTML = `${icon("info", 16)}<span>${missing.map((t) =>
    `Установите ${esc(t.label)}, чтобы работали ${esc(t.breaks)}.`).join(" ")}</span>`;
}

/* ── Загрузка состояния ────────────────────────────── */
let projectRequest = 0;

async function loadProject({refreshText = true, verifyTask = false} = {}) {
  if (!state.project) return;
  const project = state.project;
  const request = ++projectRequest;
  try {
    const data = await api(`/api/project/${encodeURIComponent(project)}`);
    if (state.project !== project || request !== projectRequest) return;
    if (data.schema_version === 2 && (!state.data || verifyTask)) {
      await pollTask({hydrate: true});
      if (state.project !== project || request !== projectRequest) return;
    }
    const previous = state.data?.text;
    if (previous && (previous.engine !== data.text?.engine || previous.model !== data.text?.model ||
        previous.effort !== data.text?.effort || state.data.text_engine_explicit !== data.text_engine_explicit)) {
      state.textOverride = null;
    }
    state.data = data;
    renderEpisodes();
    void referencesPanel?.refreshProject(project);
    renderLadder();
    renderBudget();
    const production = renderPipe();
    fitComposer();
    if (refreshText) await loadText();
    await production;
    if (state.project !== project || request !== projectRequest) return;
    const renderTab = {models: renderModels, voices: renderVoices, mixer: renderMixer}[state.tab];
    await renderTab?.();
    syncProjectActivity();
  } catch (e) {
    if (state.project === project && request === projectRequest) {
      if (state.data) toast(e.message, true);
      else $("#tab-pipe").innerHTML = `<div class="empty err">${esc(e.message)}</div>`;
    }
  }
}

/* ── Модели по ролям ───────────────────────────────── */
// Последнее, что заставляло править project.json руками. Логика выбора здесь
// не живёт: что можно взять и почём, решает сервер — панель только показывает.
function textModelsBlock(text) {
  if (!text) return "";
  const configured = projectTextEngine(text);
  const claude = configured === "claude-code";
  const openrouter = configured === "openrouter";
  const routerModels = openrouter ? state.text?.models || [] : [];
  const savedModelMissing = openrouter && text.model && !routerModels.some(model => model.id === text.model);
  const availability = state.text?.engines || [];
  const engines = (text.engines || Object.keys(TEXT_ENGINE_INFO)).map(name =>
    availability.find(option => option.name === name) || {name});
  const current = configured ? engines.find(option => option.name === configured) : availability.find(option => option.available);
  const saving = textChoiceSaving.has(state.project) ? " disabled" : "";
  const limits = TEXT_ENGINE_INFO[current?.name]?.limits || "";
  return `<section class="section-panel text-settings">
    <h2>Текстовые стадии</h2>
    <p class="text-settings-scope">Эти настройки сохраняются в проекте и используются в конвейере. Для отдельных запусков их можно изменить в поле «Текстовый запрос».</p>
    <div class="settings-row">
      <div class="setting">
        <span class="eyebrow">Движок проекта</span>
        <div class="chip-ep" role="group" aria-label="Движок проекта" aria-describedby="text-engine-limits">
          ${engines.map(option => `<button type="button" data-text-engine="${esc(option.name)}"
            aria-pressed="${option.name === configured}" title="${esc(option.reason || textEngineLabel(option))}"${saving}>
            ${esc(textEngineLabel(option))}${option.available === false ? icon("circle-alert", 13) : ""}
          </button>`).join("")}
        </div>
        <p class="hint-inline muted" id="text-engine-limits">
          ${configured ? "" : `Выбор по доступности${current ? ` · ${esc(textEngineLabel(current))}` : ""}. `}
          ${esc(limits)}${current?.name === "codex" ? " Вход через аккаунт ChatGPT в Codex CLI." : ""}</p>
        ${current?.available === false ? `<p class="hint-inline err">${esc(unavailableTextEngine(current))}</p>` : ""}
        ${textEngineIssues(engines, current?.name)}
      </div>

      ${claude ? `<label class="setting">
        <span class="eyebrow">Модель Claude Code</span>
        <select class="field" id="text-model-choice"${saving}>
          <option value="">По настройкам CLI</option>
          ${text.models.map((m) => `<option value="${esc(m)}"${
            m === text.model ? " selected" : ""}>${esc(m)}</option>`).join("")}
        </select>
      </label>

      <label class="setting">
        <span class="eyebrow">Усилие Claude Code</span>
        <select class="field" id="text-effort"${saving}>
          <option value="">По умолчанию</option>
          ${text.efforts.map((e) => `<option value="${esc(e)}"${
            e === text.effort ? " selected" : ""}>${esc(e)}</option>`).join("")}
        </select>
        <span class="hint-inline muted">Более высокое усилие увеличивает время ответа и расход токенов.</span>
      </label>` : ""}
      ${configured === "codex" ? codexTextFields("project-codex", text.model, text.effort, saving) : ""}
      ${openrouter ? `<label class="setting">
        <span class="eyebrow">Модель OpenRouter</span>
        <select class="field" id="text-model-choice" aria-describedby="openrouter-model-hint"${routerModels.length ? saving : " disabled"}>
          <option value="" disabled${text.model ? "" : " selected"}>Выберите модель</option>
          ${savedModelMissing ? `<option value="${esc(text.model)}" selected disabled>${esc(text.model)} · сохранена в проекте</option>` : ""}
          ${routerModels.map(model => openRouterModelOption(model, text.model)).join("")}
        </select>
        <span class="hint-inline muted" id="openrouter-model-hint">${!routerModels.length
          ? "Каталог моделей OpenRouter недоступен."
          : savedModelMissing ? "Сохранённая модель отсутствует в каталоге. Можно выбрать другую модель."
            : text.model ? "Тариф указан за 1 млн входных и выходных токенов."
              : "Выберите модель для запуска текстовых стадий проекта."}</span>
      </label>` : ""}
    </div>
  </section>`;
}

async function renderModels() {
  if (productionPanel()) { await productionPanel().models(); return; }
  const project = state.project;
  const box = $("#tab-models");
  if (!project) {
    box.innerHTML = needProject("Модели", "Модели для изображения, видео и звука выбираются в настройках конкретного проекта.");
    return;
  }
  let roles;
  let text;
  try {
    ({ roles, text } = await api(
      `/api/models?project=${encodeURIComponent(project)}`));
  } catch (e) {
    if (state.project === project) box.innerHTML = `<div class="empty err">${esc(e.message)}</div>`;
    return;
  }
  if (state.project !== project || productionPanel()) return;

  // Текущий выбор держим в состоянии: сохраняется он целиком, и без этого
  // правка усилия затирала бы выбранную модель.
  state.textChoice = text ? {engine: text.engine, model: text.model,
                             effort: text.effort} : null;
  // Цена без единицы обманывает: у звука по секунде «$0.0100» и у кадра
  // «$0.0100» — разные деньги. Ноль знаков после точки не режем: $0.005 и
  // $0.0017 отличаются втрое, а округлённые до цента оба станут «$0.01».
  const price = (v, unit) => v === null || v === undefined
    ? "цена неизвестна"
    : "$" + Number(v).toFixed(4) + (unit ? " / " + unit : "");
  const key = (c) => `${c.model}|${c.provider || ""}`;

  box.innerHTML = `
    <header class="page-heading"><div>
      <h1>Модели</h1>
      <p>Выберите исполнителя для каждой задачи. Цены рассчитаны по параметрам проекта.</p>
    </div></header>
    ${textModelsBlock(text)}
    <h2 class="sec">Модели по ролям</h2>
    <div class="model-grid">${roles.map((r) => `<section class="mrole-card section-panel">
      <h2>${esc(r.label)}</h2>
      ${r.note ? `<p class="mnote">${esc(r.note)}</p>` : ""}
      <div class="mrole">
        <select data-role="${esc(r.role)}" aria-label="${esc(r.label || "Модель")}">
          ${r.current.model ? "" : '<option value="" selected disabled>Выберите модель</option>'}
          ${r.candidates.map((c) => `<option value="${esc(key(c))}"
            ${c.selectable ? "" : "disabled"}
            ${c.model === r.current.model && c.provider === r.current.provider
              ? " selected" : ""}
            title="${esc(c.reason || c.status)}"
            >${esc(c.model)}${c.provider ? " · " + esc(c.provider) : ""} · ${price(c.price, c.price_unit)}${
              // Статус показываем, только когда он что-то меняет: `verified` у
              // серой строки читался как «проверено, но почему-то нельзя».
              // Почему нельзя — это причина, и её место здесь, а не статуса.
              c.selectable ? (c.status === "verified" ? "" : " · " + esc(c.status))
                           : " · недоступно"}${
              c.native_audio ? " · со своим звуком" : ""}${
              c.start_end === false ? " · без стыка кадров" : ""}${
              c.refs === false ? " · без референсов" : ""}</option>`).join("")}
        </select>
      </div>
      ${(() => {
        // Причины свёрнуты: развёрнутый список из десяти серых строк заслоняет
        // сам выбор, ради которого сюда пришли. Но и прятать совсем нельзя —
        // «почему нельзя» это половина ответа.
        const blocked = r.candidates.filter((c) => !c.selectable && c.reason);
        return blocked.length ? `<details class="mwhy">
          <summary>недоступно: ${blocked.length}</summary>
          ${blocked.map((c) =>
            `<div><b>${esc(c.model)}</b> — ${esc(c.reason)}</div>`).join("")}
        </details>` : "";
      })()}
    </section>`).join("")}</div>`;
}

async function chooseModel(role, value) {
  const [model, provider] = value.split("|");
  try {
    await post("/api/models", {
      project: state.project, models: { [role]: { model, provider } },
    });
    toast(`${role}: ${model}`);
    await renderModels();
    await loadProject();
  } catch (e) { toast(e.message, true); await renderModels(); }
}

/* ── Микшер ────────────────────────────────────────── */
// Громкости и их дефолты живут в montage.py — там же, откуда их берёт
// монтажный лист. Панель только показывает и пишет: своей копии значений здесь
// нет, иначе сведение на экране и сведение в рендере однажды разойдутся.
async function renderMixer() {
  const project = state.project;
  const box = $("#tab-mixer");
  if (!project) {
    box.innerHTML = needProject("Микшер", "Создайте проект, чтобы настроить громкость дорожек, голоса персонажей и мастеринг.");
    return;
  }
  let m;
  try {
    m = await api(`/api/mixer?project=${encodeURIComponent(project)}`);
  } catch (e) {
    if (state.project === project) box.innerHTML = `<div class="empty err">${esc(e.message)}</div>`;
    return;
  }
  if (state.project !== project) return;

  const fader = (id, label, value, extra) => `
    <div class="fader">
      <span class="fname">${esc(label)}</span>
      <input type="range" min="0" max="${m.max_volume}" step="0.01"
        value="${value}" data-mix="${esc(id)}" aria-label="${esc(label)}">
      <span class="fval mono" data-mixval="${esc(id)}">${Number(value).toFixed(2)}</span>
      ${extra ? `<span class="fader-extra">${extra}</span>` : ""}
    </div>`;

  const focused = document.activeElement;
  let restore;
  if (box.contains?.(focused)) {
    if (focused.dataset.mix) restore = `[data-mix="${CSS.escape(focused.dataset.mix)}"]`;
    else if (focused.dataset.mute) restore = `[data-mute="${CSS.escape(focused.dataset.mute)}"]`;
    else if (focused.id === "lufs-on") restore = "#lufs-on";
  }

  box.innerHTML = `
    <header class="page-heading"><div>
      <h1>Микшер</h1>
      <p>Изменения уровня и громкости сохраняются в текущем проекте.</p>
    </div></header>

    <section class="mixer-group section-panel">
      <h2 class="sec">Дорожки</h2>
      ${m.tracks.map((t) => fader("track:" + t.id, t.label, t.volume,
        `<label class="fmute"><input type="checkbox" data-mute="${esc(t.id)}"
          aria-label="Выключить дорожку ${esc(t.label)}" ${t.muted ? "checked" : ""}> Выключить</label>
         <span class="fdef">По умолчанию ${t.default.toFixed(2)}</span>`)).join("")}
    </section>

    <section class="mixer-group section-panel">
      <h2 class="sec">Голоса персонажей <span class="hint">Относительно дорожки речи</span></h2>
      ${m.speakers.length
        ? m.speakers.map((s) => fader("speaker:" + s.name, s.name, s.gain, "")).join("")
        : '<p class="muted">Голоса появятся здесь, когда в сценарии будут указаны персонажи.</p>'}
    </section>

    <section class="mixer-group section-panel">
      <h2 class="sec">Дакинг <span class="hint">Снижает громкость музыки во время речи</span></h2>
      <div class="fader">
        <span class="fname">Глубина</span>
        <input type="range" min="0" max="1" step="0.01" value="${m.duck.gain}"
          data-mix="duck:gain" aria-label="Глубина дакинга">
        <span class="fval mono" data-mixval="duck:gain">${m.duck.gain.toFixed(2)}</span>
        <span class="fader-extra fdef">При 1.00 громкость музыки сохраняется</span>
      </div>
      <div class="fader">
        <span class="fname">Атака, мс</span>
        <input type="range" min="0" max="1000" step="10" value="${m.duck.attackMs}"
          data-mix="duck:attack_ms" aria-label="Атака, миллисекунды">
        <span class="fval mono" data-mixval="duck:attack_ms">${m.duck.attackMs}</span>
      </div>
      <div class="fader">
        <span class="fname">Спад, мс</span>
        <input type="range" min="0" max="2000" step="10" value="${m.duck.releaseMs}"
          data-mix="duck:release_ms" aria-label="Спад, миллисекунды">
        <span class="fval mono" data-mixval="duck:release_ms">${m.duck.releaseMs}</span>
      </div>
    </section>

    <section class="mixer-group section-panel">
      <h2 class="sec">Мастеринг <span class="hint">Громкость готовой серии</span></h2>
      <div class="fader">
        <span class="fname">LUFS</span>
        <input type="range" min="-36" max="-6" step="0.5"
          value="${m.target_lufs === null ? -14 : m.target_lufs}" data-mix="target_lufs"
          aria-label="Целевая громкость, LUFS" ${m.target_lufs === null ? "disabled" : ""}>
        <span class="fval mono" data-mixval="target_lufs">${m.target_lufs === null ? "выкл" : m.target_lufs}</span>
        <span class="fader-extra">
          <label class="fmute"><input type="checkbox" id="lufs-on"
            ${m.target_lufs === null ? "" : "checked"}> Включить мастеринг</label>
          <span class="fdef">Ориентир для YouTube — −14 LUFS</span>
        </span>
      </div>
    </section>`;
  if (restore) $(restore)?.focus({preventScroll: true});
}

// Ползунок отпускают редко, а двигают часто: значение показываем на каждый
// сдвиг, а на сервер шлём только по отпусканию (change), иначе каждая правка
// громкости переписывала бы project.json десятки раз.
function previewMix(input) {
  const box = $(`[data-mixval="${CSS.escape(input.dataset.mix)}"]`);
  if (!box) return;
  const step = Number(input.step);
  box.textContent = step < 1 ? Number(input.value).toFixed(2) : input.value;
}

async function saveMix(body) {
  const project = state.project;
  const versioned = Boolean(productionPanel());
  const release = versioned ? beginProjectAction(project) : null;
  if (versioned && !release) return;
  try {
    await post("/api/mixer", { project, ...body });
  } catch (e) { toast(e.message, true); }
  finally {
    try { if (state.project === project) await renderMixer(); }
    finally { release?.(); }
  }
}

function commitMix(input) {
  const [kind, name] = input.dataset.mix.split(":");
  const value = Number(input.value);
  if (kind === "track") return saveMix({ volumes: { [name]: value } });
  if (kind === "speaker") return saveMix({ speakers: { [name]: value } });
  if (kind === "duck") return saveMix({ duck: { [name]: value } });
  return saveMix({ target_lufs: value });
}

/* ── Кастинг голосов ───────────────────────────────── */
// Язык проб живёт отдельно от языка проекта: слушают голоса до того, как проект
// выбран, а иногда и вовсе на другом языке — сравнить тембр.
let voiceLang = "ru";

// Имена пресетов о тембре не говорят ничего, а описание сужает выбор, но не
// решает его: Vindemiatrix подходил Устинье по всем словам и на слух по-русски
// оказался негодным. Поэтому вкладка — про прослушивание, а не про список имён:
// дерево «модель → пол → голос», у каждого голоса маркеры и кнопка «играть».
async function renderVoices() {
  if (productionPanel()) { await productionPanel().voices(); return; }
  const project = state.project;
  const language = voiceLang;
  let data;
  try {
    data = await api(`/api/voices?language=${encodeURIComponent(language)}`);
  } catch (e) {
    if (state.project === project && voiceLang === language)
      $("#tab-voices").innerHTML = `<div class="empty err">${esc(e.message)}</div>`;
    return;
  }
  if (state.project !== project || voiceLang !== language || productionPanel()) return;

  // Модель раскрыта, если она одна: лишний клик до единственного списка —
  // это не «компактно», это спрятанное содержимое.
  const models = data.models.map((m) => `
    <details class="vmodel"${data.models.length === 1 ? " open" : ""}>
      <summary>
        ${icon("chevron-right", 16)}
        <b>${esc(m.label)}</b>
        <span class="mono">${m.total - m.missing} / ${m.total} проб</span>
        ${m.missing ? `<button class="btn sm ghost" data-voice-gen-model="${esc(m.id)}"
          >Создать пробы (${m.missing})</button>` : ""}
      </summary>
      ${m.groups.map((g) => `
        <details class="vgroup" open>
          <summary>${icon("chevron-right", 14)}${esc(g.label)} <span class="badge">${g.voices.length}</span></summary>
          <ul class="vlist">${g.voices.map((v) => `
            <li>
              <button class="vplay icon-btn${v.sample ? "" : " off"}"
                ${v.sample ? `data-play="${esc(v.sample_url)}"` : "disabled"}
                title="${v.sample ? "Слушать пробу" : "Пробы ещё нет"}" aria-pressed="false"
                aria-label="Проба ${esc(v.preset)}">${icon("play", 15)}</button>
              <span class="vname">${esc(v.preset)}</span>
              ${v.sample ? '<span></span>' : `<button class="linkish"
                data-voice-gen="${esc(v.preset)}" data-voice-model="${esc(m.id)}"
                >Создать пробу</button>`}
              <span class="vmarks">${(v.markers || []).map((x) =>
                `<i>${esc(x)}</i>`).join("")}</span>
            </li>`).join("")}</ul>
        </details>`).join("")}
    </details>`).join("");

  $("#tab-voices").innerHTML = `
    <header class="page-heading">
      <div>
        <h1>Голоса</h1>
        <p>Послушайте, как разные голоса произносят одну фразу: «${esc(data.phrase)}».</p>
      </div>
      <div class="go">
        <select id="voice-lang" aria-label="Язык голосовых проб">${["ru", "en"].map((l) =>
          `<option value="${l}"${l === voiceLang ? " selected" : ""}
            >${l === "ru" ? "Русский" : "English"}</option>`).join("")}</select>
        ${data.missing
          ? `<button class="btn primary" id="voice-gen-all"
              >Создать пробы (${data.missing})</button>`
          : ""}
      </div>
    </header>
    ${models}`;
}

// Плеер один на всю вкладку, а не по одному на каждый из тридцати голосов:
// тридцать <audio controls> — это тридцать полос прокрутки и ни одной причины
// слушать два голоса разом. Повторный клик по играющему голосу останавливает.
const voicePlayer = new Audio();
let voicePlaying = null;

function playVoice(url, button) {
  const same = voicePlaying === button;
  voicePlayer.pause();
  if (voicePlaying) {
    voicePlaying.classList.remove("on");
    voicePlaying.setAttribute("aria-pressed", "false");
  }
  if (same) { voicePlaying = null; return; }
  voicePlayer.src = url;
  voicePlayer.currentTime = 0;
  voicePlayer.play().catch((e) => {
    if (voicePlaying === button) {
      button.classList.remove("on");
      button.setAttribute("aria-pressed", "false");
      voicePlaying = null;
    }
    toast("Не удалось воспроизвести пробу. " + e.message, true);
  });
  voicePlaying = button;
  button.classList.add("on");
  button.setAttribute("aria-pressed", "true");
}
voicePlayer.addEventListener("ended", () => {
  if (voicePlaying) {
    voicePlaying.classList.remove("on");
    voicePlaying.setAttribute("aria-pressed", "false");
  }
  voicePlaying = null;
});

async function generateVoices(presets, model) {
  try {
    const { task } = await post("/api/voices",
      { language: voiceLang, voices: presets || null, model: model || null });
    trackTask(task);
    toast(presets ? `Снимаю пробу: ${presets.join(", ")}` : "Снимаю пробы");
  } catch (e) { toast(e.message, true); }
}

/* ── Мастер нового проекта ─────────────────────────── */
const projectRetentionModes = [
  {id: "off", label: "Выключено", description: "История следует брифу без специальных приёмов удержания."},
  {id: "natural", label: "Естественное", description: "Интерес поддерживают сюжет и естественный темп."},
  {id: "enhanced", label: "Усиленное", description: "Быстрая завязка. Каждый ответ подводит к следующему вопросу."},
  {id: "maximum", label: "Максимальное", description: "Интрига с первых секунд, быстрый темп и короткие развязки."},
];
const defaultProjectRetentionIndex = 1;

function projectRetentionIndex(mode) {
  const index = projectRetentionModes.findIndex(({id}) => id === mode);
  return index < 0 ? defaultProjectRetentionIndex : index;
}

// Черновик формы живёт здесь, а не в DOM: тело диалога перерисовывается при
// смене жанра или формата (у сериала спрашивают серии, у метра — длительность),
// и набранное человеком не должно при этом пропадать.
const newProjectDefaults = {
  format: "wide_16x9", genre: "animation", name: "", theme: "",
  language: "ru", audience: "", episodes: 6, episode_duration_sec: 60,
  duration_sec: 300, visual_mode: "", retention_mode: projectRetentionModes[defaultProjectRetentionIndex].id,
};
const newProjectDraft = {...newProjectDefaults};
let projectForm = null;
let projectDialogRequest = 0;
let creatingProject = false;

async function openNewProject(format, opener, project = null) {
  const request = ++projectDialogRequest;
  let newOptions, target;
  try {
    [newOptions, target] = await Promise.all([
      api("/api/new"),
      project === null ? null : api(`/api/project-edit?project=${encodeURIComponent(project)}`),
    ]);
  } catch (e) { toast(e.message, true); return; }
  if (request !== projectDialogRequest || creatingProject || !opener.isConnected || opener.closest("[inert]")) return;
  const draft = target ? {
    episodes: 1, duration_sec: target.fields.episode_duration_sec,
    episode_duration_sec: target.fields.duration_sec, ...target.fields,
  } : newProjectDraft;
  draft.retention_mode = projectRetentionModes[projectRetentionIndex(draft.retention_mode)].id;
  if (newOptions.formats.some((entry) => entry.id === format)) draft.format = format;
  const session = {newOptions, draft, target, confirmation: null};
  openDialog(`
    <h3 id="np-title">${target ? "Настройки проекта" : "Новый проект"}</h3>
    ${target ? "" : '<p class="lead">Эти параметры определят этапы работы и размер кадра.</p>'}
    <form id="np-form">
      <fieldset id="np-controls">
        <div id="np-body"></div>
        <p id="np-warning" class="project-warning" role="status" hidden></p>
        <div id="np-review" class="project-warning" hidden></div>
      </fieldset>
      ${target ? '<p id="np-project-status" class="project-warning" role="status" hidden></p>' : ""}
      <p class="err" id="np-error" role="alert" hidden></p>
      <div class="crow np-actions">
        <button class="btn" type="button" data-close>Отмена</button>
        <button class="btn primary" id="np-create" type="submit">${target ? "Сохранить бриф" :
          `Создать проект${icon("arrow-right", 16)}`}</button>
      </div>
    </form>`, false, false, {opener, onDismiss: () => {
      session.stopWatching?.();
      if (projectForm === session) projectForm = null;
    }});
  projectForm = session;
  if (target) {
    const submit = $("#np-create");
    watchProjectActivity(session, target.project, $("#np-project-status"), (busy) => {
      submit.disabled = creatingProject || busy;
    });
  }
  renderNewProject();
  renderProjectEpisodeWarning();
  if (!window.matchMedia?.("(max-width: 460px), (pointer: coarse)").matches)
    $('[data-np="name"]')?.focus?.({preventScroll: true});
}

function renderProjectRetention(mode, editing) {
  const index = projectRetentionIndex(mode);
  const {label, description} = projectRetentionModes[index];
  const resetLabel = "Сбросить режим удержания внимания";
  return `<div class="np-retention">
    <div class="np-retention-heading">
      <label for="np-retention">Удержание внимания</label>
      <strong id="np-retention-value" aria-hidden="true">${label}</strong>
    </div>
    <div class="np-retention-slider" data-level="${index}">
      <div class="np-retention-scale" aria-hidden="true">
        ${projectRetentionModes.map(() => "<span></span>").join("")}
        <div class="np-retention-fill"><div class="np-retention-thumb"></div></div>
      </div>
      <input id="np-retention" type="range" data-np="retention_mode" min="0" max="${projectRetentionModes.length - 1}"
        step="1" value="${index}" aria-valuetext="${label}"
        aria-describedby="np-retention-description${editing ? " np-retention-scope" : ""}">
    </div>
    <button class="icon-btn np-retention-reset" id="np-retention-reset" type="button"
      aria-label="${resetLabel}" title="${resetLabel}">${icon("refresh-cw", 16)}</button>
    <p class="np-retention-help">
      <span id="np-retention-description">${description}</span>
      ${editing ? '<span id="np-retention-scope">Влияет на новые генерации. Готовые материалы сохраняются.</span>' : ""}
    </p>
  </div>`;
}

function renderNewProject() {
  const {newOptions, draft, target} = projectForm;
  const genre = newOptions.genres.find((g) => g.id === draft.genre)
    || newOptions.genres[0];
  draft.genre = genre.id;
  // Горизонтальный проект — всегда сериал, у которого может быть одна серия:
  // «полный метр» отдельным форматом больше не существует.
  const series = draft.format === "wide_16x9";
  // В варианте редактирования остаётся доступна и необязательная аудитория.
  const needsAudience = genre.animated && draft.format !== "shorts_9x16";
  const modes = genre.visual_modes || [];
  const limits = newOptions.limits || {episodes: 200, duration_sec: 10800};
  const maxEpisodes = Math.max(limits.episodes, target?.fields.episodes || 0);
  const maxDuration = Math.max(limits.duration_sec, target?.fields.duration_sec || 0,
    target?.fields.episode_duration_sec || 0);

  $("#np-body").innerHTML = `<div class="np-fields">
    <label class="fld np-select-main"><span>Формат</span>
      <select data-np="format">${newOptions.formats.map((entry) => {
        const format = PROJECT_FORMATS.find(({id}) => id === entry.id);
        const label = format ? `${format.title} · ${format.aspect}` : entry.label;
        return `<option value="${esc(entry.id)}"${entry.id === draft.format ? " selected" : ""}>${esc(label)}</option>`;
      }).join("")}</select></label>

    <label class="fld np-select-main"><span>Жанр</span>
      <select data-np="genre">${newOptions.genres.map((g) =>
        `<option value="${esc(g.id)}"${g.id === draft.genre ? " selected" : ""}
          >${esc(g.label)}</option>`).join("")}</select></label>

    <label class="fld"><span>Название проекта</span>
      <input data-np="name" value="${esc(draft.name)}" required></label>

    <label class="fld"><span>Язык контента</span>
      <select data-np="language">${newOptions.languages.map((l) =>
        `<option value="${esc(l.id)}"${l.id === draft.language ? " selected" : ""}
          >${esc(l.label)}</option>`).join("")}</select></label>

    <label class="fld np-wide"><span>Тема</span>
      <textarea data-np="theme" rows="2" placeholder="О чём фильм или ролик? Это поможет модели лучше понять сюжет."
        required>${esc(draft.theme)}</textarea></label>

    ${needsAudience || target ? `<label class="fld"><span>Аудитория</span>
      <input data-np="audience" value="${esc(draft.audience)}"
        placeholder="Например, 6–9 или 12+"${needsAudience ? " required" : ""}></label>` : ""}

    ${series ? `<label class="fld"><span>Количество серий</span>
        <input data-np="episodes" type="number" min="1" max="${maxEpisodes}" required value="${esc(draft.episodes)}"></label>
      <label class="fld"><span>Длительность серии, с</span>
        <input data-np="episode_duration_sec" type="number" min="1" max="${maxDuration}" required
          value="${esc(draft.episode_duration_sec)}"></label>`
    : `<label class="fld"><span>Длительность, с</span>
        <input data-np="duration_sec" type="number" min="1" max="${maxDuration}" required
          value="${esc(draft.duration_sec)}"></label>`}

    ${modes.length > 1 || target ? `<label class="fld"><span>Видеоряд</span>
      <select data-np="visual_mode"${modes.length < 2 ? " disabled" : ""}>${modes.map((m) =>
        `<option value="${esc(m)}"${m === (draft.visual_mode || genre.default_visual_mode)
          ? " selected" : ""}>${m === "stills" ? "Кадры под озвучку"
          : "Видео"}</option>`).join("")}</select></label>` : ""}
    </div>

    ${renderProjectRetention(draft.retention_mode, Boolean(target))}

    <p class="np-genre-note">${icon("info", 16)}<span>${genre.has_characters ? "В проекте будут карточки и референсы персонажей."
      : "Для озвучки используется голос диктора."}${
      genre.fact_check === "required"
        ? " Перед утверждением сценария потребуется проверка фактов."
        : ""}</span></p>`;
}

function renderProjectEpisodeWarning() {
  const {draft, target} = projectForm;
  const count = draft.format === "wide_16x9" ? draft.episodes : 1;
  const warning = $("#np-warning");
  warning.hidden = !Number.isInteger(count) || count >= (target?.fields.episodes ?? 1);
  warning.textContent = warning.hidden ? "" :
    "Часть серий будет скрыта. Их файлы сохранятся, а серии снова появятся при увеличении числа серий.";
}

function showProjectArchiveReview(session, review) {
  session.confirmation = review.confirm_archive;
  const notice = $("#np-review");
  notice.innerHTML = `<p>Прежние исходники будут сохранены в папке <code>brief-history</code> внутри проекта.
    Для выпуска по новому брифу обновите исходники и пройдите приёмку.</p>
    <details><summary>Исходники для архива (${review.files.length})</summary>
      <ul>${review.files.map((file) => `<li>${esc(file)}</li>`).join("")}</ul>
    </details>
    <label class="project-archive-check"><input id="np-archive-ok" type="checkbox" required>
      Согласен перенести исходники в архив</label>`;
  notice.hidden = false;
  $("#np-create").textContent = "Сохранить и архивировать";
  $("#np-archive-ok").focus();
}

async function createProject() {
  const session = projectForm;
  if (creatingProject || !session || session.blocked) return;
  const {draft, target, confirmation} = session;
  const button = $("#np-create");
  const controls = $("#np-controls");
  const error = $("#np-error");
  creatingProject = true;
  button.disabled = true;
  controls.disabled = true;
  error.hidden = true;
  // Горизонтальный проект — всегда сериал, у которого может быть одна серия:
  // «полный метр» отдельным форматом больше не существует.
  const series = draft.format === "wide_16x9";
  const body = { name: draft.name, theme: draft.theme, genre: draft.genre,
                 format: draft.format, language: draft.language,
                 audience: draft.audience, retention_mode: draft.retention_mode,
                 visual_mode: draft.visual_mode || "" };
  if (series) {
    body.episodes = draft.episodes;
    body.episode_duration_sec = draft.episode_duration_sec;
  } else {
    body.duration_sec = draft.duration_sec;
  }
  let made;
  try {
    made = target ? await post("/api/project-edit", {
      project: target.project, revision: target.revision, fields: body, confirm_archive: confirmation,
    }) : await post("/api/new", body);
  } catch (e) {
    showDialogError(error, e.message);
    return;
  } finally {
    creatingProject = false;
    button.disabled = Boolean(session.blocked);
    controls.disabled = false;
  }

  if (made.review) {
    if (projectForm === session) showProjectArchiveReview(session, made.review);
    return;
  }
  const wasCurrent = projectForm === session;
  if (wasCurrent) closeDialog(false);
  if (target) {
    try {
      await loadProjects();
      if (state.project === made.project) await loadProject();
      if (wasCurrent && veil.hidden) {
        const row = $$(".proj[data-project]").find((item) => item.dataset.project === made.project);
        row?.parentElement.querySelector("[data-project-settings]")?.focus({preventScroll: true});
      }
      const archive = made.archive ? ` Исходники перенесены в «${made.archive}».` : "";
      toast([`Бриф проекта «${made.name}» сохранён.${archive}`, ...made.warnings].join(" "));
    } catch (e) { toast(`Бриф сохранён. Не удалось обновить проект. ${e.message}`, true); }
    return;
  }
  if (drawerOpen) setDrawer(false, false);
  Object.assign(newProjectDraft, newProjectDefaults);
  selectProject(made.project);
  $("#tab-pipe").innerHTML = '<div class="page-state muted" role="status">Открываем проект…</div>';
  await activateTab("pipe", true);
  try {
    await loadProjects();
    await loadProject();
    toast(`Создан проект ${made.project}`);
  } catch (e) {
    $("#tab-pipe").innerHTML = `<div class="empty err">${esc(e.message)}</div>`;
    toast(e.message, true);
  }
}

/* ── События ───────────────────────────────────────── */
function scrollWorkspace(focus = false) {
  const workspace = $("#workspace");
  workspace.scrollTop = 0;
  if (focus) workspace.focus?.({preventScroll: true});
}

async function activateTab(name, focusPage = false) {
  const changed = state.tab !== name;
  state.tab = name;
  $$(".tab").forEach((tab) => {
    const active = tab.dataset.tab === name;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
  });
  $$(".page").forEach((page) => {
    const active = page.id === "tab-" + name;
    page.classList.toggle("on", active);
    page.hidden = !active;
  });
  fitComposer();
  syncProjectActivity();
  if (changed || focusPage) scrollWorkspace(focusPage);
  if (name === "keys") await renderKeys();
  if (name === "models") await renderModels();
  if (name === "mixer") await renderMixer();
  if (name === "voices") await renderVoices();
  syncProjectActivity();
}

document.addEventListener("keydown", (e) => {
  if (!veil.hidden || drawerOpen) {
    if (e.key === "Escape") {
      e.preventDefault();
      if (!veil.hidden) closeDialog();
      else setDrawer(false);
    }
    return;
  }
  if (e.target.id === "prompt" && e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.isComposing) {
    e.preventDefault();
    $("#send").click();
    return;
  }
  const menu = e.key === "Escape" && e.target.closest?.(".composer-menu[open]");
  if (menu) {
    e.preventDefault();
    menu.open = false;
    menu.querySelector("summary")?.focus({preventScroll: true});
    return;
  }
  const tab = e.target.closest?.(".tab");
  if (!tab || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
  const tabs = $$(".tab");
  const position = tabs.indexOf(tab);
  const step = e.key === "ArrowLeft" ? -1 : 1;
  const index = e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1
    : (position + step + tabs.length) % tabs.length;
  e.preventDefault();
  tabs[index].focus();
  activateTab(tabs[index].dataset.tab);
});

document.addEventListener("submit", (event) => {
  if (!["np-form", "dp-form"].includes(event.target.id)) return;
  event.preventDefault();
  if (event.target.id === "np-form") createProject();
  else deleteProject();
});

document.addEventListener("click", async (e) => {
  if (!e.target.closest(".composer-menu")) closeComposerMenus();
  const projectSettings = e.target.closest("[data-project-settings]");
  if (projectSettings) {
    if (projectSettings === projectMenu?.opener) closeProjectMenu(true);
    else openProjectMenu(projectSettings.closest(".project-card"));
    return;
  }
  const projectAction = e.target.closest("[data-project-action]");
  if (projectAction && projectMenu?.menu.contains(projectAction)) {
    if (projectMenu.blocked) return;
    const {project, opener} = projectMenu;
    closeProjectMenu(true);
    if (projectAction.dataset.projectAction === "edit") await openNewProject(undefined, opener, project);
    else await askDeleteProject(project, opener);
    return;
  }
  closeProjectMenu();

  const newButton = e.target.closest("[data-new-format], #new-project, [data-open-project]");
  if (newButton) { await openNewProject(newButton.dataset.newFormat, newButton); return; }
  const editButton = e.target.closest("[data-edit-project]");
  if (editButton && state.project) { await openNewProject(undefined, editButton, state.project); return; }
  if (e.target.closest("#np-retention-reset:enabled")) {
    const slider = $("#np-retention");
    if (slider.valueAsNumber !== defaultProjectRetentionIndex) {
      slider.valueAsNumber = defaultProjectRetentionIndex;
      slider.dispatchEvent(new Event("input", {bubbles: true}));
    }
    return;
  }

  const proj = e.target.closest("[data-project]");
  if (proj) {
    projectDialogRequest++;
    if (drawerOpen) setDrawer(false, false);
    scrollWorkspace(true);
    if (state.project === proj.dataset.project && state.data) return;
    closeDialog(false);
    selectProject(proj.dataset.project);
    updateProjectSelection();
    for (const id of ["pipe", "models", "voices", "mixer"])
      $(`#tab-${id}`).innerHTML = '<div class="page-state muted" role="status">Загружаем проект…</div>';
    await loadProject();
    return;
  }
  const ep = e.target.closest("[data-episode]");
  if (ep) {
    if (state.episode !== ep.dataset.episode) closeDialog();
    state.episode = ep.dataset.episode;
    renderEpisodes();
    renderLadder();
    renderPipe();
    renderTextComposer();
    scrollWorkspace();
    return;
  }

  const tab = e.target.closest(".tab");
  if (tab) { await activateTab(tab.dataset.tab); return; }
  const goTab = e.target.closest("[data-go-tab]");
  if (goTab) { await activateTab(goTab.dataset.goTab, true); return; }

  const textBtn = e.target.closest("[data-text]");
  if (textBtn) {
    if (textBtn.disabled) return;
    stageMenu.open = false;
    stageMenu.querySelector("summary")?.focus({preventScroll: true});
    await submitTextDraft(textBtn.dataset.text, $("#prompt").value);
    return;
  }
  const play = e.target.closest("[data-play]");
  if (play) { playVoice(play.dataset.play, play); return; }
  const genOne = e.target.closest("[data-voice-gen]");
  if (genOne) {
    if (!productionPanel()) await generateVoices([genOne.dataset.voiceGen], genOne.dataset.voiceModel);
    return;
  }
  const genModel = e.target.closest("[data-voice-gen-model]");
  if (genModel) { if (!productionPanel()) await generateVoices(null, genModel.dataset.voiceGenModel); return; }
  if (e.target.closest("#voice-gen-all")) { if (!productionPanel()) await generateVoices(null); return; }

  if (e.target.closest("#send")) {
    if (composerLocked()) return;
    const draftText = $("#prompt").value;
    const text = draftText.trim();
    const stage = guessStage(text);
    if (!stage) {
      say(text ? "Выберите стадию для этого задания." : "Введите задание или выберите стадию.");
      stageMenu.open = true;
      stageMenu.querySelector("summary")?.focus({preventScroll: true});
      return;
    }
    await submitTextDraft(stage, draftText);
    return;
  }

  const mode = e.target.closest("[data-mode]");
  if (mode) { await saveSettings({ visual_mode: mode.dataset.mode }); return; }

  const textEngine = e.target.closest("[data-text-engine]");
  if (textEngine && !textEngine.disabled) { await saveTextChoice({ engine: textEngine.dataset.textEngine }); return; }

  const autonomy = e.target.closest("[data-autonomy]");
  if (autonomy) { await saveSettings({ autonomy: autonomy.dataset.autonomy }); return; }

  const deleteProjectButton = e.target.closest("#delete-project");
  if (deleteProjectButton) { await askDeleteProject(state.project, deleteProjectButton); return; }

  const stage = e.target.closest("[data-stage]");
  if (stage) { await runStage(stage.dataset.stage); return; }

  if (e.target.closest("#cancel-task")) {
    if (state.task?.kind === "references" && referencesPanel) { await referencesPanel.cancel(state.task); return; }
    try { await post("/api/cancel", {}); toast("Прервано"); } catch (err) { toast(err.message, true); }
    return;
  }

  const refs = e.target.closest("#references-open, #references-task-open");
  if (refs) {
    const task = refs.id === "references-task-open";
    referencesPanel?.open(task ? $("#references-open") : refs, task ? state.task?.reference_id : undefined);
    return;
  }

  const artifact = e.target.closest("[data-artifact]");
  if (artifact) { await showArtifact(artifact.dataset.artifact); return; }
  if (e.target.closest("#fc-report")) { await showFactCheckReport(); return; }
  // Кнопка рядом с состоянием: человек, прочитавший «не пройдена», не должен
  // искать ту же стадию в полосе внизу экрана.
  if (e.target.closest("#fc-run")) { await runTextStage("factcheck", ""); return; }
  // «Запустить конвейер» — это всегда СЛЕДУЮЩИЙ шаг резолвера: на пустом
  // проекте он и есть первая фаза, а какая именно — решает жанр. Панель не
  // выбирает стадию сама, иначе у конвейера появился бы второй порядок.
  if (e.target.closest("#run-pipeline")) {
    // Автономный режим не спрашивает сметы перед каждым шагом: человек уже
    // выбрал его тумблером, а тратами там правит потолок бюджета. В ручном
    // режиме смета показывается, как и раньше.
    const auto = state.data?.autonomy === "full";
    // Автономный прогон ведёт СЕРВЕР: панель показывает смету, спрашивает один
    // раз и просит начать. Своей цепочки шагов у браузера нет — закрытая
    // вкладка не должна её обрывать.
    if (auto) { await startAutonomous(); return; }
    const next = state.data?.next;
    if (!next) { toast("Делать нечего: всё закрыто или ждёт приёмки"); return; }
    if (next.kind === "paid") await runStage(next.run || next.stage, next.episode);
    else if (next.kind === "text") {
      if (next.episode) state.episode = next.episode;
      await runTextStage(next.run || next.stage, "", next.episode);
    } else toast(`панель не умеет запускать стадию ${next.stage}`, true);
    return;
  }
  if (e.target.closest("#estimate-btn")) { await showEstimate(); return; }
  if (e.target.closest("#refresh-balances")) { await loadBalances(); return; }
  if (e.target.closest("#reload")) { await refreshWorkspace(); return; }

  const keyBtn = e.target.closest("[data-key]");
  if (keyBtn) { askKey(keyBtn.dataset.key); return; }

  const zoom = e.target.closest("[data-zoom]");
  if (zoom) {
    openDialog(`<h3>${esc(zoom.dataset.zoom)}</h3>
      <div class="frame"><img src="${zoom.getAttribute("src")}" alt=""></div>`, true);
    return;
  }

  if (e.target.closest("#accept-all")) { if (!productionPanel()) await acceptAll(); return; }
  if (e.target.closest("#reject-all")) { if (!productionPanel()) await rejectAll(); return; }

  const review = e.target.closest("[data-review]");
  if (review) { if (!productionPanel()) await doReview(review.dataset.review, review.dataset.item); return; }

  const approve = e.target.closest("[data-approve]");
  if (approve) {
    if (approve.disabled) return;
    const project = state.project;
    const versioned = Boolean(productionPanel());
    const release = versioned ? beginProjectAction(project) : null;
    if (versioned && !release) return;
    try {
      await post("/api/approve", { project, path: approve.dataset.approve });
      if (state.project === project) {
        toast("Утверждено");
        await loadProject({refreshText: !versioned});
      }
    } catch (err) {
      if (err.status === 409 && versioned) await pollTask({hydrate: true});
      if (state.project === project) toast(err.message, true);
    } finally { release?.(); }
  }
});

/* Диалог хранит цель операции независимо от выбранной серии или проекта. */
let pendingDeletion = null;
const deletingProjects = new Set();

async function askDeleteProject(project, opener) {
  if (!project || deletingProjects.has(project)) return;
  const request = ++projectDialogRequest;
  const canOpen = () => request === projectDialogRequest && opener.isConnected && !opener.closest("[inert]");
  let target;
  try { target = await api(`/api/delete?project=${encodeURIComponent(project)}`); }
  catch (e) {
    if (canOpen()) toast(e.message, true);
    return;
  }
  if (!canOpen() || deletingProjects.has(project)) return;
  const session = {target, opener};
  openDialog(`<h3>Удалить проект «${esc(target.name)}»?</h3>
    <p class="lead">Проект вместе со всеми исходниками, оплаченной генерацией и готовыми выпусками
      будет удалён с диска. Восстановление невозможно.</p>
    <form id="dp-form">
      <label class="fld"><span>Введите полное название проекта</span>
        <input id="dp-name" type="text" autocomplete="off" autocapitalize="off" spellcheck="false"
          placeholder="${esc(target.name)}" required></label>
      <p class="project-warning" id="dp-project-status" role="status" hidden></p>
      <div class="crow np-actions">
        <button class="btn" type="button" data-close>Отмена</button>
        <button class="btn danger" id="dp-confirm" type="submit" disabled>${icon("trash-2", 16)} Удалить навсегда</button>
      </div>
    </form>`, false, false, {opener, onDismiss: () => {
      session.stopWatching?.();
      if (pendingDeletion === session) pendingDeletion = null;
    }});
  pendingDeletion = session;
  const field = $("#dp-name");
  const submit = $("#dp-confirm");
  watchProjectActivity(session, target.project, $("#dp-project-status"), (busy) => {
    if (!deletingProjects.has(target.project)) submit.disabled = busy || field.value !== target.name;
  });
  if (!window.matchMedia?.("(max-width: 460px), (pointer: coarse)").matches)
    field.focus({preventScroll: true});
}

async function projectMissingFromIndex(project) {
  try {
    const index = await api("/api/projects", {cache: "no-store"});
    return Array.isArray(index?.projects) && !index.projects.includes(project);
  } catch { return false; }
}

async function deleteProject() {
  const session = pendingDeletion;
  if (!session || session.blocked) return;
  const {project, name, revision} = session.target;
  const field = $("#dp-name");
  if (deletingProjects.has(project) || field.value !== name) return;
  const button = $("#dp-confirm");
  const error = $(".dialog-error");
  const buttonLabel = button.innerHTML;
  deletingProjects.add(project);
  button.setAttribute("aria-disabled", "true");
  button.innerHTML = `${icon("trash-2", 16)} Удаляем…`;
  field.readOnly = true;
  error.hidden = true;
  let warning = "";
  try {
    const result = await post("/api/delete", {project, revision, confirm: field.value});
    if (result?.deleted !== project) throw new Error(result?.error || "Сервер не подтвердил удаление проекта.");
    if (result.cleanup_pending === true) warning = result.warning || "Часть файлов проекта осталась на диске.";
  } catch (e) {
    if (!await projectMissingFromIndex(project)) {
      if (pendingDeletion === session) {
        button.removeAttribute("aria-disabled");
        button.innerHTML = buttonLabel;
        button.disabled = Boolean(session.blocked) || field.value !== name;
        field.readOnly = false;
        showDialogError(error, e.message);
      } else toast(e.message, true);
      return;
    }
    warning = "Удаление файлов с диска не подтверждено.";
  } finally {
    deletingProjects.delete(project);
  }

  await finishProjectDeletion(session, warning);
}

async function finishProjectDeletion(session, warning) {
  const {project, name} = session.target;
  projectIndexRevision++;
  const wasCurrent = pendingDeletion === session;
  if (wasCurrent) closeDialog(false);

  if (projectMenu?.project === project) closeProjectMenu();
  const projects = $$(".proj[data-project]");
  projects.find(button => button.dataset.project === project)?.closest(".project-card")?.remove();
  const clearedSelection = state.project === project;
  if (clearedSelection) {
    selectProject(projects.find(button => button.dataset.project !== project)?.dataset.project ?? null);
    updateProjectSelection();
    if (state.project) {
      for (const id of ["pipe", "models", "voices", "mixer"])
        $(`#tab-${id}`).innerHTML = '<div class="page-state muted" role="status">Загружаем проект…</div>';
      fitComposer();
    } else {
      renderWelcome();
      void activateTab("pipe");
    }
  }
  projectDrafts.delete(project);
  window.FactoryTimeline?.forgetProject?.(project);

  if (wasCurrent && veil.hidden) {
    const next = drawerOpen || session.opener.hasAttribute("data-project-settings")
      ? $('.proj[aria-current="true"]') || $("#new-project") : $("#workspace");
    next.focus({preventScroll: true});
  }
  if (warning) toast(`Проект «${name}» убран из списка. ${warning}`, true);
  else toast(`Проект «${name}» удалён`);
  if (clearedSelection && state.project) await loadProject();
}

/* Выбор движка текста пишется тем же маршрутом, что и модели медиа: вопрос
   один — «какой моделью это делается», — и разводить его по двум ручкам значит
   однажды получить два разных ответа. Проверяет выбор сервер. */
async function saveTextChoice(patch) {
  const project = state.project;
  if (!project || textChoiceSaving.has(project)) return;
  const versioned = Boolean(productionPanel());
  const release = versioned ? beginProjectAction(project) : null;
  if (versioned && !release) return;
  const current = state.textChoice || state.data?.text || {};
  const choice = patch.engine && patch.engine !== current.engine ? {engine: patch.engine} : {...current, ...patch};
  if (choice.engine === "codex") {
    choice.model ||= null;
    choice.effort ||= null;
    if (choice.model !== current.model && !codexEfforts(choice.model).includes(choice.effort)) choice.effort = null;
  }
  textChoiceSaving.add(project);
  const focused = document.activeElement?.id;
  const controls = versioned ? [] : $$(".text-settings :is([data-text-engine], select, input):enabled");
  controls.forEach(control => { control.disabled = true; });
  let saved;
  try {
    saved = await post("/api/models", {project, models: {text: choice}});
  } catch (e) { toast(e.message, true); }
  finally { textChoiceSaving.delete(project); }
  try {
    if (state.project !== project) return;
    if (!saved) { await renderModels(); return; }
    state.textOverride = null;
    state.textChoice = saved.models?.text || choice;
    if (state.data) {
      state.data.text = state.textChoice;
      state.data.text_engine_explicit = true;
    }
    toast("Сохранено в project.json");
    renderTextComposer();
    await loadProject();
    if (state.project === project && state.tab === "models" && document.activeElement === document.body &&
        ["project-codex-model", "project-codex-effort"].includes(focused)) $(`#${focused}`)?.focus({preventScroll: true});
  } finally {
    controls.forEach(control => { if (control.isConnected) control.disabled = false; });
    release?.();
  }
}

async function saveSettings(changes) {
  try {
    const saved = await post("/api/settings", { project: state.project, ...changes });
    await loadProject();
    toast("Сохранено в project.json");
    // Смена режима флагом не переписывает уже написанный план съёмки, а
    // конвейер идёт по плану. Промолчать значит дать человеку решить, что
    // отрезки сниматься не будут, — и всё равно списать за них деньги.
    (saved.warnings || []).forEach((w) => toast(w, true));
  } catch (e) { toast(e.message, true); }
}

async function saveProductionMode(changes) {
  if (!productionPanel()) return;
  const project = state.project;
  const opener = document.activeElement;
  const release = beginProjectAction(project);
  if (!release) { renderProjectMode(); return; }
  try {
    const saved = await post("/api/settings", {project, ...changes});
    if (state.project !== project) return;
    state.data.autonomy = saved.autonomy;
    state.data.bypass_permission = saved.bypass_permission;
    renderPipe();
    await loadProject({refreshText: false});
  } catch (error) {
    if (error.status === 409) await pollTask({hydrate: true});
    if (state.project === project) toast(error.message, true);
  } finally {
    release();
    renderProjectMode();
    if (state.project === project && opener?.isConnected && !opener.disabled && document.activeElement === document.body)
      opener.focus({preventScroll: true});
  }
}

/* Принять всё, что ждёт человека в этой серии: и снятые кадры, и написанные
   тексты. Медиа уходит одним запросом (их бывают десятки), тексты — по одному:
   их единицы, а общего «одобрить всё» на стороне сервера нет и заводить его
   ради трёх файлов незачем. */
async function acceptAll() {
  const ep = currentEpisode();
  const texts = state.data?.awaiting_text || [];
  const media = ep ? ep.items.filter((i) => i.status === "generated").length : 0;
  if (!confirm(`Принять всё: кадров и дорожек ${media}, текстов ${texts.length}?`)) return;
  try {
    if (media) {
      const r = await post("/api/review-all", {
        project: state.project, episode: ep.id, action: "accept" });
      toast(`Принято генераций: ${r.count}`);
    }
    for (const art of texts) {
      await post("/api/approve", { project: state.project, path: art.path });
    }
    if (texts.length) toast(`Одобрено текстов: ${texts.length}`);
    await loadProject();
  } catch (e) { toast(e.message, true); }
}

/* Отклонить весь ряд кадров одной причиной. Тексты сюда не входят: отклонения
   у артефакта нет вовсе — его либо одобряют, либо переписывают стадией. */
async function rejectAll() {
  const ep = currentEpisode();
  if (!ep) return;
  const reason = prompt("Причина отклонения — одна на весь ряд:");
  if (!reason || !reason.trim()) return;
  try {
    const r = await post("/api/review-all", {
      project: state.project, episode: ep.id, action: "reject",
      reason: reason.trim() });
    toast(`Отклонено: ${r.count}`);
    await loadProject();
  } catch (e) { toast(e.message, true); }
}

async function doReview(action, item) {
  // Отклонение без причины бесполезно: причина уходит в манифест и потом
  // объясняет, почему кадр переснимали.
  const reason = action === "reject" ? prompt("Причина отклонения:") : null;
  if (action === "reject" && !reason) return;
  try {
    await post("/api/review", { project: state.project, item, action, reason });
    await loadProject();
  } catch (e) { toast(e.message, true); }
}

async function showEstimate() {
  try {
    const est = await api(`/api/estimate?project=${encodeURIComponent(state.project)}` +
                          `&episode=${encodeURIComponent(state.episode)}`);
    const rows = est.rows.map((r) => `<tr><td>${esc(r.stage)}</td>
      <td class="mono">${r.count}</td>
      <td class="mono right">${money(r.cost)}</td></tr>`).join("");
    openDialog(`<h3>Смета остатка · ${esc(state.episode)}</h3>
      <p class="lead">Сколько ещё стоит доснять эпизод. Уже снятое и принятое не считается.</p>
      <div class="tbl-wrap"><table>
        <thead><tr><th>стадия</th><th>шт</th><th class="right">сумма</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="3" class="muted">платить не за что</td></tr>'}</tbody>
        <tfoot><tr><td>Итого</td><td></td>
          <td class="mono right">${money(est.total)}</td></tr></tfoot>
      </table></div>
      ${est.problems.length ? `<p class="note err">${est.problems.map(esc).join("<br>")}</p>` : ""}`);
  } catch (e) { toast(e.message, true); }
}

document.addEventListener("change", async (e) => {
  if (e.target.name === "project-autonomy" && e.target.checked && productionPanel()) {
    const autonomy = e.target.value;
    await saveProductionMode(autonomy === "full" ? {autonomy} : {autonomy, bypass_permission: false});
    return;
  }
  if (e.target.id === "bypass-permission" && productionPanel()) {
    if (FactoryWorkflow.mode(state.data) !== "full") { renderProjectMode(); return; }
    await saveProductionMode({bypass_permission: e.target.checked});
    return;
  }
  if (e.target.id === "language") await saveSettings({ language: e.target.value });
  if (e.target.id === "episode-seconds") {
    // Секунды и только секунды: бриф хранит их, прогноз считает по ним, и
    // перевод в минутах по дороге означал бы, что человек вводит одно число, а
    // в файле лежит другое.
    const seconds = Number.parseInt(e.target.value, 10);
    if (!Number.isFinite(seconds) || seconds < 1) {
      toast("Длительность серии — целое число секунд", true);
      return;
    }
    await saveSettings({ episode_duration_sec: seconds });
  }
  if (e.target.id === "budget-limit") {
    // Пустое поле снимает потолок в обоих режимах.
    const raw = e.target.value.trim();
    await saveSettings({ budget_usd: raw === "" ? null : Number(raw) });
  }
  if (e.target.id === "segment-seconds") {
    // Число уходит числом: сервер проверит его сеткой видеомодели — той же,
    // которой отказывает платная стадия.
    const seconds = Number.parseInt(e.target.value, 10);
    if (!Number.isFinite(seconds)) { toast("Длительность — целое число секунд", true); return; }
    await saveSettings({ segment_seconds: seconds });
  }
  if (e.target.id === "composer-provider") {
    const engine = e.target.value;
    if (state.text?.engines?.some(option => option.name === engine && option.available)) {
      state.textOverride = {engine};
      renderTextComposer();
    }
    return;
  }
  if (e.target.id === "text-model" || e.target.id === "text-claude-model") {
    const engine = e.target.id === "text-model" ? "openrouter" : "claude-code";
    state.textOverride = {engine, model: e.target.value || null};
    renderTextComposer();
    return;
  }
  if (e.target.id === "text-codex-model" || e.target.id === "text-codex-effort") {
    chooseManualCodex(e.target.id.endsWith("model") ? "modelId" : "effort", e.target.value.trim() || null);
    return;
  }
  if (e.target.id === "project-codex-model" || e.target.id === "project-codex-effort") {
    await saveTextChoice({ [e.target.id.endsWith("model") ? "model" : "effort"]: e.target.value.trim() || null });
    return;
  }
  if (e.target.id === "voice-lang") { voiceLang = e.target.value; await renderVoices(); }
  if (e.target.id === "text-model-choice") {
    await saveTextChoice({ model: e.target.value });
    return;
  }
  if (e.target.id === "text-effort") {
    await saveTextChoice({ effort: e.target.value });
  }
  const roleSelect = e.target.closest("[data-role]");
  if (roleSelect) await chooseModel(roleSelect.dataset.role, roleSelect.value);
  const slider = e.target.closest("[data-mix]");
  if (slider) await commitMix(slider);
  // Выключенный мастеринг нельзя было включить обратно: ползунок был
  // заблокирован, а другого способа поменять null в брифе панель не давала.
  if (e.target.id === "lufs-on") {
    await saveMix({ target_lufs: e.target.checked
      ? Number($('[data-mix="target_lufs"]').value) : null });
    return;
  }
  const mute = e.target.closest("[data-mute]");
  if (mute) {
    const muted = $$("[data-mute]").filter((b) => b.checked)
      .map((b) => b.dataset.mute);
    await saveMix({ muted });
  }
});

// Поля мастера пишутся в черновик на каждый ввод: смена жанра или формата
// перерисовывает тело диалога, и без этого набранное пропадало бы.
document.addEventListener("input", (e) => {
  const slider = e.target.closest("[data-mix]");
  if (slider) { previewMix(slider); return; }
  if (e.target.id === "dp-name" && pendingDeletion) {
    const {blocked, target} = pendingDeletion;
    if (!deletingProjects.has(target.project))
      $("#dp-confirm").disabled = Boolean(blocked) || e.target.value !== target.name;
    return;
  }
  const field = e.target.closest("[data-np]");
  if (!field || !projectForm) return;
  const key = field.dataset.np;
  const {draft, confirmation} = projectForm;
  if (key === "retention_mode") {
    const index = field.valueAsNumber;
    const {id, label, description} = projectRetentionModes[index];
    draft[key] = id;
    field.setAttribute("aria-valuetext", label);
    field.parentElement.dataset.level = String(index);
    $("#np-retention-value").textContent = label;
    $("#np-retention-description").textContent = description;
  } else {
    draft[key] = field.type === "number" && field.value ? field.valueAsNumber : field.value;
  }
  if (confirmation) {
    projectForm.confirmation = null;
    $("#np-review").hidden = true;
    $("#np-review").replaceChildren();
    $("#np-create").textContent = "Сохранить бриф";
  }
  // Жанр и формат меняют состав полей — только они перерисовывают форму.
  if (key === "genre" || key === "format") {
    if (key === "genre") draft.visual_mode = "";
    const focused = document.activeElement === field;
    renderNewProject();
    if (focused) $(`[data-np="${key}"]`).focus({preventScroll: true});
  }
  if (key === "format" || key === "episodes") renderProjectEpisodeWarning();
});

function renderThemeControl() {
  const dark = window.cfTheme?.current() === "dark";
  const button = $("#theme");
  const action = dark ? "Включить светлую тему" : "Включить тёмную тему";
  button.setAttribute?.("aria-label", action);
  button.title = action;
  const glyph = button.querySelector?.("[data-icon]");
  if (glyph) glyph.innerHTML = icon(dark ? "sun" : "moon");
}

$("#theme").addEventListener("click", () => {
  const theme = window.cfTheme;
  if (!theme) return;
  theme.set(theme.current() === "dark" ? "light" : "dark");
  renderThemeControl();
});

let refreshing = false;
async function refreshWorkspace() {
  if (refreshing) return;
  refreshing = true;
  const button = $("#reload");
  button.setAttribute("aria-busy", "true");
  try {
    await loadProjects();
    if (state.project) await loadProject({verifyTask: true});
    else await activateTab(state.tab);
    await loadEnvironment();
  } catch (error) {
    toast(error.message, true);
  } finally {
    refreshing = false;
    button.removeAttribute("aria-busy");
  }
}

document.addEventListener("visibilitychange", () => {
  const panel = productionPanel();
  if (document.visibilityState !== "visible" || !panel) return;
  taskStatusKnown = false;
  syncProjectActivity();
  void pollTask({hydrate: true});
  void panel.probeRun();
});

/* ── Старт ─────────────────────────────────────────── */
(async () => {
  $$("[data-icon]").forEach((element) => {
    element.innerHTML = icon(element.dataset.icon, Number(element.dataset.size) || 18);
  });
  renderThemeControl();
  syncModality();
  fitComposer();
  try { await loadProjects(); }
  catch (error) { $("#tab-pipe").innerHTML = `<div class="empty err">${esc(error.message)}</div>`; }
  await loadEnvironment();
  await loadProject();
  await loadBalances();
  if (!productionPanel()) await pollTask();
})();
