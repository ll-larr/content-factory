(function () {
  "use strict";

  const minute = 60_000;
  const checkInterval = 5 * minute;
  const checkTimeout = 2 * minute;
  const endpoint = "/api/updates";
  const deferredKey = "content-factory.deferred-update";
  const headings = {
    current: "Обновлений нет",
    available: "Доступно обновление",
    blocked: "Обновление пока недоступно",
    checking: "Проверяем обновления",
    installing: "Устанавливаем обновление",
    restarting: "Перезапускаем панель",
    error: "Проблема с обновлением",
    unsupported: "Обновление недоступно",
  };
  const defaultMessages = {
    current: "Установлена актуальная версия панели.",
    available: "После установки панель перезапустится автоматически.",
    blocked: "Повторите проверку обновлений.",
    checking: "",
    installing: "Панель перезапустится автоматически.",
    restarting: "Ждём запуска обновлённой панели.",
    error: "Повторите проверку обновлений.",
    unsupported: "Эта копия Content Factory не поддерживает автообновление.",
  };
  const connectionMessage = "Не удалось связаться с панелью. Повторите проверку обновлений.";
  const byId = (id) => document.getElementById(id);
  const elements = {
    dock: byId("updates-dock"),
    card: byId("updates-card"),
    banner: byId("updates-open"),
    bannerLabel: byId("updates-banner-label"),
    check: byId("updates-check"),
    close: byId("updates-close"),
    later: byId("updates-later"),
    install: byId("updates-install"),
    actions: byId("updates-actions"),
    title: byId("updates-title"),
    release: byId("updates-release"),
    change: byId("updates-change"),
    revision: byId("updates-version"),
    message: byId("updates-message"),
    progress: byId("updates-progress"),
    live: byId("updates-live"),
  };
  const initial = {status: "current", current: null, latest: null, instance: null, mode: "none"};
  let snapshot = initial;
  let view = "hidden";
  let showResult = false;
  let checkRequest = null;
  let installation = null;
  let lastCheck = -Infinity;

  const progress = (status) => status === "installing" || status === "restarting";
  const revision = (value) => typeof value === "string" && /^[a-f0-9]{40}$/i.test(value) ? value : "";
  const candidate = (data = snapshot) =>
    data.status !== "current" && data.status !== "unsupported" && data.latest !== data.current
      ? revision(data.latest) : "";
  const canInstall = () => !installation && snapshot.status === "available" && candidate() && snapshot.instance;
  const wait = (ms) => new Promise((resolve) => window.setTimeout(resolve, ms));

  function setText(element, text) {
    if (element.textContent !== text) element.textContent = text;
  }

  function focus(element) {
    element?.focus({preventScroll: true});
  }

  function focusCheck() {
    focus(elements.check.getClientRects().length && !elements.check.closest("[inert]")
      ? elements.check : byId("rail-toggle"));
  }

  function render() {
    const {status, title} = snapshot;
    const active = progress(status);
    const retry = status === "blocked" || status === "error";
    const version = installation?.version || candidate();
    const visibleVersion = version || revision(snapshot.current);
    const message = snapshot.notice || (!["available", "checking"].includes(status) && snapshot.message) ||
      defaultMessages[status];
    const bannerLabel = active ? headings[status] : headings.available;
    const focusWasInCard = elements.card.contains(document.activeElement);
    const focusWasOnBanner = document.activeElement === elements.banner;
    elements.dock.hidden = view === "hidden";
    elements.card.hidden = view !== "expanded";
    elements.banner.hidden = view !== "collapsed";
    elements.banner.setAttribute("aria-expanded", String(view === "expanded"));
    elements.check.setAttribute("aria-disabled", String(Boolean(checkRequest || installation)));
    elements.close.hidden = active;
    elements.close.setAttribute("aria-label", version ? "Свернуть предложение обновления" : "Закрыть информацию об обновлении");
    elements.actions.hidden = active || (!version && !retry);
    elements.later.hidden = !version;
    elements.install.disabled = retry ? Boolean(checkRequest || installation) : !canInstall();
    setText(elements.install, retry ? "Проверить снова" : "Обновить");
    elements.card.dataset.status = status;
    elements.progress.hidden = !active && status !== "checking";
    elements.progress.setAttribute("aria-label", headings[status]);
    elements.message.hidden = !message;
    elements.release.hidden = !visibleVersion || status === "checking";
    setText(elements.bannerLabel, bannerLabel);
    setText(elements.title, headings[status]);
    setText(elements.change, version && typeof title === "string" ? title : "");
    setText(elements.revision, visibleVersion.slice(0, 7));
    setText(elements.message, message);
    setText(elements.live, view === "expanded" ? [headings[status], message].filter(Boolean).join(". ")
      : view === "collapsed" ? bannerLabel : "");

    if (view === "hidden" && (focusWasInCard || focusWasOnBanner)) focusCheck();
    if (view === "collapsed" && focusWasInCard) focus(elements.banner);
    if (view === "expanded" && focusWasOnBanner) focus(elements.card);
  }

  function locallyDeferred(version) {
    try { return window.localStorage.getItem(deferredKey) === version; }
    catch { return false; }
  }

  function apply(next, notice = "") {
    const previous = candidate();
    snapshot = {...next, notice};
    const version = candidate();
    if (version && version !== previous) {
      view = !showResult && (next.deferred || locallyDeferred(version)) ? "collapsed" : "expanded";
    }
    if (progress(next.status) && view === "hidden") view = "expanded";
    if (!version && !progress(next.status) && !showResult) view = "hidden";
    render();
  }

  async function request(path = endpoint, options = {}) {
    let response;
    try { response = await fetch(path, {cache: "no-store", signal: AbortSignal.timeout(10_000), ...options}); }
    catch { throw new Error(connectionMessage); }
    const body = await response.json().catch(() => null);
    const status = body && Object.hasOwn(headings, body.status) ? body : null;
    if (!response.ok || !status) {
      throw Object.assign(new Error(body?.error || connectionMessage), {reply: status, httpStatus: response.status});
    }
    return status;
  }

  function post(action, version) {
    return request(`${endpoint}/${action}`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({version}),
      keepalive: action === "defer",
    });
  }

  function dismiss() {
    if (view !== "expanded" || progress(snapshot.status)) return;
    showResult = false;
    const version = candidate();
    view = version ? "collapsed" : "hidden";
    render();
    if (!version) return;
    try { window.localStorage.setItem(deferredKey, version); } catch {}
    void post("defer", version).catch(() => {});
  }

  async function check(manual = false) {
    if (checkRequest || installation || (!manual && Date.now() - lastCheck < minute)) return;
    const pending = checkRequest = {};
    lastCheck = Date.now();
    try {
      if (manual) {
        showResult = true;
        view = "expanded";
        apply({...snapshot, status: "checking", message: ""});
        if (byId("rail").hasAttribute("data-open")) byId("rail-close").click();
        focus(elements.card);
      } else render();
      const expires = Date.now() + checkTimeout;
      let delay = 1200;
      let next = await request(manual ? `${endpoint}?refresh=1` : endpoint);
      while (checkRequest === pending && next.status === "checking" && Date.now() < expires) {
        await wait(Math.min(delay, expires - Date.now()));
        if (checkRequest !== pending) return;
        if (Date.now() >= expires) break;
        next = await request();
        delay = Math.min(5000, delay * 2);
      }
      if (checkRequest !== pending) return;
      if (next.status === "checking") {
        next = {...next, status: "error", message: "Проверка заняла слишком много времени. Повторите её позже."};
      }
      apply(next);
      const version = revision(next.latest);
      if (progress(next.status) && version && next.instance) {
        void watch(startObservation(version, false, true));
      }
    } catch (error) {
      if (checkRequest === pending) apply({...snapshot, status: "error", message: error.message || connectionMessage});
    } finally {
      if (checkRequest === pending) checkRequest = null;
      render();
    }
  }

  function startObservation(version, requested, accepted) {
    installation = {
      version, requested, accepted, current: revision(snapshot.current),
      instance: snapshot.instance, mode: snapshot.mode, started: Date.now(),
    };
    render();
    return installation;
  }

  function finish(next, notice) {
    installation = null;
    lastCheck = Date.now();
    apply(next, notice);
  }

  function isReady(data, attempt) {
    return data.current === attempt.version && data.instance && data.instance !== attempt.instance &&
      !progress(data.status);
  }

  function openUpdatedPanel(next, attempt) {
    finish(next);
    if (attempt.requested) window.location.reload();
  }

  function reconnecting(attempt) {
    apply({...snapshot, status: "restarting", message: attempt.mode === "desktop"
      ? "Обновлённая панель откроется автоматически."
      : "Связь с панелью прервалась. Ждём её запуска."});
  }

  async function watch(attempt) {
    const expires = attempt.started + (attempt.mode === "desktop" ? 15 : 25) * minute;
    let delay = 1800;
    while (Date.now() < expires) {
      await wait(Math.min(delay, expires - Date.now()));
      if (Date.now() >= expires) break;
      let next;
      try { next = await request(); }
      catch {
        reconnecting(attempt);
        delay = Math.min(8000, delay * 2);
        continue;
      }
      delay = 1800;
      if (isReady(next, attempt)) {
        openUpdatedPanel(next, attempt);
        return;
      }
      if (progress(next.status)) {
        attempt.accepted = true;
        apply(next);
      } else if (attempt.mode === "desktop" && next.mode === "desktop" && attempt.accepted && next.instance &&
                 next.instance !== attempt.instance && attempt.current && next.current === attempt.current) {
        finish({...next, status: "error"}, "Новая версия не запустилась. Открыта прежняя версия панели.");
        return;
      } else if (next.instance === attempt.instance && (next.status === "error" || next.status === "blocked")) {
        finish(next);
        return;
      } else if (!attempt.accepted && next.instance === attempt.instance && Date.now() - attempt.started >= 12_000) {
        finish({...next, status: "error", message: "Панель не подтвердила установку. Проверьте обновления и повторите попытку."});
        return;
      }
    }
    finish({...snapshot, status: "error", message: attempt.mode === "desktop"
      ? "Запустите Content Factory, если обновлённая панель не открылась автоматически."
      : "Панель не подтвердила запуск новой версии. Проверьте обновления и повторите попытку."});
  }

  async function install() {
    if (!canInstall()) return;
    const version = candidate();
    checkRequest = null;
    showResult = true;
    const restoreFocus = elements.card.contains(document.activeElement);
    const attempt = startObservation(version, true, false);
    apply({...snapshot, status: "installing", message: ""});
    if (restoreFocus) focus(elements.card);
    try {
      const next = await post("install", version);
      if (isReady(next, attempt)) {
        openUpdatedPanel(next, attempt);
        return;
      }
      if (!progress(next.status)) {
        finish(next);
        return;
      }
      attempt.accepted = true;
      apply(next);
    } catch (error) {
      if (error.reply && progress(error.reply.status) && error.reply.latest === version) {
        attempt.accepted = true;
        apply(error.reply);
      } else if (error.reply && progress(error.reply.status) && revision(error.reply.latest)) {
        finish({...error.reply, message: error.message});
        void watch(startObservation(error.reply.latest, false, true));
        return;
      } else if (error.httpStatus >= 400 && error.httpStatus < 500) {
        const next = error.reply || {...snapshot, status: "error"};
        finish(next, error.message);
        if (next.status === "checking") await check(true);
        return;
      } else reconnecting(attempt);
    }
    await watch(attempt);
  }

  elements.check.addEventListener("click", () => void check(true));
  elements.banner.addEventListener("click", () => {
    view = "expanded";
    render();
    focus(elements.card);
  });
  elements.close.addEventListener("click", dismiss);
  elements.later.addEventListener("click", dismiss);
  elements.install.addEventListener("click", () => {
    if (snapshot.status === "blocked" || snapshot.status === "error") void check(true);
    else void install();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.defaultPrevented || event.isComposing ||
        view !== "expanded" || progress(snapshot.status) || elements.dock.closest("[inert]") ||
        event.target.closest?.("input, textarea, select, [contenteditable]:not([contenteditable='false']), video, audio")) return;
    event.preventDefault();
    dismiss();
  });
  const checkOnResume = () => { if (document.visibilityState === "visible") void check(); };
  document.addEventListener("visibilitychange", checkOnResume);
  window.addEventListener("focus", checkOnResume);
  window.addEventListener("online", checkOnResume);
  window.setInterval(check, checkInterval);
  void check();
})();
