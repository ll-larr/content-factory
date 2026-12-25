/* Presentation of the selected episode. The server still owns every gate. */
"use strict";

const FactoryWorkflow = (() => {
  const modes = {manual: "Ручной", checkpoints: "По шагам", full: "Авто"};
  const activeRuns = new Set(["active", "cancelling", "cancel_requested"]);
  const activeAttempts = new Set(["running", "queued", "submitted", "cancel_requested"]);
  const approvalStates = new Set(["draft", "stale_self", "stale_deps"]);

  const textSteps = [
    {id: "research", title: "Источники", glyph: "folder-open", action: "Собрать источники",
      description: "Подберём источники и соберём факты, на которые сможет опираться сценарий."},
    {id: "story", title: "Идея и стиль", glyph: "sparkles", action: "Подготовить идею и стиль",
      description: "Подготовим идею, сюжетную арку и визуальный стиль для всех серий."},
    {id: "script", title: "Сценарий", glyph: "file-text", action: "Написать сценарий",
      description: "Напишем сценарий этой серии с действиями и репликами."},
    {id: "factcheck", title: "Проверка фактов", glyph: "circle-check", action: "Проверить факты",
      description: "Сверим утверждения сценария с источниками и сохраним отчёт."},
    {id: "characters", title: "Персонажи", glyph: "users-round", action: "Подготовить персонажей",
      description: "Зафиксируем внешний вид и особенности персонажей серии."},
    {id: "storyboard", title: "Раскадровка", glyph: "layout-list", action: "Подготовить раскадровку",
      description: "Разобьём сценарий на сцены и подготовим описания кадров."},
    {id: "audio_plan", title: "Звуковой план", glyph: "audio-lines", action: "Подготовить звуковой план",
      description: "Распределим реплики, музыку и эффекты по сценам."},
  ];
  const mediaSteps = [
    {id: "characters_generate", title: "Образы", glyph: "user-round",
      description: "Сделаем портреты, чтобы внешность персонажей сохранялась в кадрах."},
    {id: "storyboard_generate", title: "Кадры", glyph: "image",
      description: "Создадим изображения по раскадровке и выбранным референсам."},
    {id: "segments", title: "Видеоотрезки", glyph: "clapperboard",
      description: "Превратим подготовленные кадры в короткие видеоотрывки."},
    {id: "audio", title: "Звук", glyph: "headphones",
      description: "Подготовим голоса, музыку и звуковые эффекты для серии."},
    {id: "foley", title: "Фоли", glyph: "volume-2",
      description: "Добавим шаги, шорохи и другие звуки действий в кадре."},
    {id: "lipsync", title: "Липсинк", glyph: "mic",
      description: "Синхронизируем движение губ персонажей с их репликами."},
    {id: "render", title: "Сборка", glyph: "film",
      description: "Соберём принятые кадры и звук в итоговое видео серии."},
  ];

  const kindStage = {
    character_ref: "characters_generate", frame: "storyboard_generate", segment: "segments",
    voice_sample: "audio", audio_unit: "audio", foley: "foley", lipsync: "lipsync",
  };
  const mediaFolders = {characters: "characters_generate", storyboard: "storyboard_generate",
    segments: "segments", audio: "audio", foley: "foley", lipsync: "lipsync", voices: "audio", voice_samples: "audio"};
  const storyFiles = ["bible/idea.md", "bible/season-arc.md", "bible/style-guide.md"];
  const list = value => Array.isArray(value) ? value : [];
  const forFile = (artifacts, path) => artifacts.get(path) || {path, state: "missing", written: false};
  const forStep = id => [...textSteps, ...mediaSteps].find(step => step.id === id);
  const mode = overview => Object.hasOwn(modes, overview?.autonomy) ? overview.autonomy : "checkpoints";
  const bypassEnabled = overview => mode(overview) === "full" && overview?.bypass_permission === true;
  const isWritten = row => row.written === true || row.state === "approved";

  function mediaStatus(unit, bypass) {
    if (!bypass || unit.status !== "review") return unit.status;
    return unit.current ? "current" : "auto_review";
  }

  function stageId(stage, kind) {
    if (kind === "paid") return {characters: "characters_generate", storyboard: "storyboard_generate", video: "segments"}[stage] || stage;
    return stage === "video" ? "segments" : stage;
  }

  function unitStage(unit) {
    const parts = unit?.item_id?.split("/") || [];
    return kindStage[unit?.kind] || stageId(unit?.stage, "paid") || mediaFolders[parts[1]];
  }

  function formatRemaining(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return "";
    const total = Math.ceil(seconds);
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor(total / 60) % 60;
    const remainder = total % 60;
    const pad = value => String(value).padStart(2, "0");
    if (hours) return `${hours} ч ${pad(minutes)} мин ${pad(remainder)} сек`;
    if (minutes) return `${minutes} мин ${pad(remainder)} сек`;
    return `${remainder} сек`;
  }

  function timestamp(value) {
    const parsed = typeof value === "string" ? Date.parse(value) : NaN;
    return Number.isFinite(parsed) ? parsed : null;
  }

  function attemptModel(row) {
    return row?.provider && row.model ? JSON.stringify([row.provider, row.model]) : null;
  }

  function publishedMeans(rows, now) {
    const byModel = new Map();
    for (const row of rows) {
      const key = attemptModel(row);
      const start = timestamp(row.started_at);
      const end = timestamp(row.finished_at) ?? timestamp(row.updated_at);
      if (!key || start === null || end === null || end <= start || end > now) continue;
      const sample = byModel.get(key) || {seconds: 0, count: 0};
      sample.seconds += (end - start) / 1000;
      sample.count++;
      byModel.set(key, sample);
    }
    return new Map([...byModel].map(([key, {seconds, count}]) => [key, seconds / count]));
  }

  function legacyMean(run, working, progress, published, now) {
    if (progress === null || list(run.text_events).length) return null;
    const start = timestamp(run.started_at);
    const reservations = list(run.reservations);
    const active = reservations.filter(row => row === working || working.attempt_id && row.attempt_id === working.attempt_id);
    const completes = published.length + progress;
    // This fallback can attribute the whole run only to one batch of identical jobs.
    if (start === null || start >= now || completes <= 0 || active.length !== 1 ||
        published.length + active.length !== reservations.length) return null;
    return (now - start) / 1000 / completes;
  }

  function estimateRemaining({run, working, units, now = Date.now()} = {}) {
    const unknown = {itemSeconds: null, stageSeconds: null};
    if (run?.status !== "active" || !Number.isFinite(now)) return unknown;
    const episodes = list(run.episodes);
    const episode = run.current_episode || working?.episode || (episodes.length === 1 ? episodes[0] : null);
    const stage = stageId(run.current_stage) || unitStage(working) || stageId(run.stage, "paid");
    if (!stage || !episode || episodes.length && !episodes.includes(episode)) return unknown;
    if (working && (!activeAttempts.has(working.status) || working.status === "cancel_requested" ||
        working.episode !== episode || unitStage(working) !== stage || run.item_id && run.item_id !== working.item_id)) return unknown;

    const completed = list(run.reservations).filter(row =>
      row.status === "published" && row.episode === episode && unitStage(row) === stage);
    const means = publishedMeans(completed, now);
    const model = attemptModel(working);
    const historical = working?.history_seconds;
    const progress = Number.isFinite(working?.progress) && working.progress >= 0 && working.progress <= 100
      ? working.progress / 100 : null;
    const start = timestamp(working?.started_at);
    const elapsed = start !== null && start <= now && working.status === "running" ? (now - start) / 1000 : 0;
    // The caller supplies the time of the progress observation for the projection.
    const projected = elapsed > 0 && progress > 0 ? elapsed / progress : null;
    const ordinary = means.get(model) ?? (Number.isFinite(historical) && historical > 0 ? historical : projected);
    const typical = ordinary ?? (working && model && start === null
      ? legacyMean(run, working, progress, completed.filter(row => attemptModel(row) === model), now) : null);
    let itemSeconds = null;
    if (progress === 1) itemSeconds = 0;
    else if (progress > 0 && typical !== null) itemSeconds = Math.max(typical, projected ?? 0) * (1 - progress);
    else if (typical !== null && typical > elapsed) itemSeconds = typical - elapsed;

    const counted = new Set(completed.map(row => row.item_id));
    if (working) counted.add(working.item_id);
    const ready = new Map();
    for (const unit of list(units)) {
      if (!unit?.item_id || unit.required === false || unitStage(unit) !== stage) continue;
      const unitEpisode = unit.episode || (!unit.item_id.startsWith("bible/") && unit.item_id.split("/", 1)[0]);
      if (unitEpisode && unitEpisode !== episode || run.item_id && unit.item_id !== run.item_id) continue;
      if (unit.status === "ready") ready.set(unit.item_id, unit);
      else counted.add(unit.item_id);
    }
    let stageSeconds = itemSeconds;
    if (!working || itemSeconds !== null) {
      const soleMean = means.size === 1 ? means.values().next().value : null;
      for (const [id, unit] of ready) {
        if (counted.has(id)) continue;
        const key = attemptModel(unit) || model;
        const duration = means.get(key) ?? (key === model ? typical : null) ?? (!key ? soleMean : null);
        if (duration === null) return {itemSeconds, stageSeconds: null};
        stageSeconds = (stageSeconds ?? 0) + duration;
      }
    }
    return {itemSeconds, stageSeconds};
  }

  function nextFor(overview, episode) {
    const current = list(overview.episodes).find(ep => ep.id === episode);
    if (current && Object.hasOwn(current, "next")) return current.next;
    const next = overview.next;
    return next && (!next.episode || next.episode === episode) ? next : null;
  }

  function runStep(run, plan, fallback) {
    if (!activeRuns.has(run?.status)) return null;
    if (run.current_stage) return {id: stageId(run.current_stage), episode: run.current_episode};
    const attempt = list(run.reservations).find(row => activeAttempts.has(row.provider_status) || activeAttempts.has(row.status));
    if (attempt) {
      const unit = list(plan?.units).find(unit => unit.item_id === attempt.item_id);
      return {id: unitStage(unit || attempt), episode: attempt.episode};
    }
    if (run.stage) return {id: stageId(run.stage, "paid"), episode: list(run.episodes)[0]};
    if (!fallback?.episode || list(run.episodes).includes(fallback.episode))
      return {id: stageId(fallback?.stage || fallback?.run, fallback?.kind), episode: fallback?.episode};
    return null;
  }

  function castArtifacts(cast, artifacts, edits, units) {
    const ids = Array.isArray(cast) ? cast.map(name => {
      const profile = Object.entries(edits?.characters || {}).find(([id, row]) =>
        id === name || row.name === name || list(row.aliases).includes(name));
      return profile?.[0] || name;
    }) : units.filter(unit => unitStage(unit) === "characters_generate").map(unit => unit.item_id.split("/").at(-1));
    return [...new Set(ids)].map(id => ({
      ...forFile(artifacts, `bible/characters/${id}.md`),
      profile: edits?.characters?.[id],
    })).filter(row => !(row.profile?.appearance && row.profile.approved !== false));
  }

  function textRows({episode, data, overview, plan, edits, units, next, nextId, bypass}) {
    const genre = overview.genre || {};
    const arts = new Map([...list(overview.artifacts), ...list(overview.awaiting_text)].map(row => [row.path, row]));
    const research = forFile(arts, "research.md");
    const script = forFile(arts, `episodes/${episode}/script.md`);
    const story = storyFiles.map(path => forFile(arts, path));
    const fact = data.fact_check;
    const wantsResearch = genre.requires_research ?? (nextId === "research" || isWritten(research));
    const wantsCast = genre.has_characters === true &&
      (!Array.isArray(data.cast) || data.cast.length > 0 || !isWritten(script) || nextId === "characters");
    const researchReady = !wantsResearch || research.state === "approved";
    const storyReady = story.every(row => row.state === "approved") && nextId !== "story";
    const scriptReady = script.state === "approved" && (!fact || fact.passed);
    const castRows = wantsCast ? castArtifacts(data.cast, arts, edits, units) : [];
    const castReady = !wantsCast || castRows.every(row => row.state === "approved") && nextId !== "characters";
    const needsResearch = bypass ? "Ожидает завершения сбора источников." : "Сначала согласуйте источники.";
    const needsStory = bypass ? "Ожидает подготовки идеи и стиля." : "Сначала согласуйте идею и стиль.";
    const needsScript = bypass ? "Ожидает готового сценария." : "Сначала согласуйте сценарий.";
    const needsFacts = bypass ? "Ожидает автоматической проверки фактов." : "Сначала пройдите проверку фактов.";
    const prerequisites = {
      research: "",
      story: researchReady ? "" : needsResearch,
      script: !storyReady ? needsStory : fact && !fact.passed && isWritten(script) ? needsFacts : "",
      factcheck: !isWritten(script) ? "Сначала подготовьте сценарий." : list(fact?.blockers)[0] || "",
      characters: scriptReady ? "" : needsScript,
      storyboard: !scriptReady ? needsScript : !castReady ? "Сначала подготовьте персонажей." : "",
      audio_plan: plan?.shots_plan_exists ? "" : "Сначала подготовьте раскадровку.",
    };
    const allArtifacts = {research: [research], story, script: [script], characters: castRows};
    const completed = {
      research: research.state === "approved", story: storyReady, script: scriptReady, factcheck: fact?.passed,
      characters: castReady && scriptReady, storyboard: plan?.shots_plan_exists === true,
      audio_plan: (plan?.audio_plan_valid ?? plan?.audio_plan_exists) === true && plan?.shots_plan_exists === true,
    };
    return textSteps.filter(({id}) => {
      if (id === "research") return wantsResearch;
      if (id === "factcheck") return Boolean(fact);
      if (id === "characters") return wantsCast;
      return !Array.isArray(genre.stages) || genre.stages.includes(id === "audio_plan" ? "storyboard" : id);
    }).map(step => {
      const artifacts = list(allArtifacts[step.id]).filter(isWritten);
      const pending = artifacts.filter(row => approvalStates.has(row.state));
      const blocked = prerequisites[step.id];
      // The resolver may legitimately skip a draft awaiting human approval.
      const nextText = next?.kind === "text" && nextId === step.id;
      const needsAudioRepair = step.id === "audio_plan" && plan?.audio_plan_exists && plan.audio_plan_valid === false;
      const needsBoardRepair = step.id === "storyboard" && next?.stage === "production_blocked" && !plan?.shots_plan_exists;
      const repair = (needsAudioRepair || needsBoardRepair) && mode(overview) === "checkpoints";
      const canGenerate = !blocked && (nextText || repair || !next && !completed[step.id] && !pending.length &&
        !Object.hasOwn(data, "next") && ["research", "story", "script"].includes(step.id));
      const canApprove = !blocked && pending.length > 0;
      const approved = completed[step.id] && !pending.length;
      const problem = step.id === "factcheck" && !approved ? blocked || fact?.problem
        : needsBoardRepair ? list(plan?.problems)[0]
          : needsAudioRepair ? "Звуковой план нужно привести в соответствие с раскадровкой." : "";
      const review = canApprove && pending.some(row => row.state !== "stale_deps");
      const stale = pending.some(row => row.state.startsWith("stale"));
      const action = needsAudioRepair ? "Исправить звуковой план" : needsBoardRepair ? "Исправить раскадровку" : step.action;
      const fault = repair || (problem && !canGenerate && (step.id !== "factcheck" || isWritten(script)));
      const status = approved ? "done" : review ? "review" : fault ? "blocked" : canGenerate ? "ready" : canApprove ? "review" : "waiting";
      const autoApprove = bypass && status !== "blocked" && canApprove;
      return {...step, action, group: "text", artifacts, pending, canApprove, canGenerate,
        problem: problem || blocked, stale, autoApprove, status: bypass && status === "review" ? "ready" : status};
    });
  }

  function mediaRows({data, overview, plan, units, nextId, text, bypass}) {
    const genre = overview.genre || {};
    const mediaMode = plan?.mode || overview.visual_mode;
    const script = text.find(row => row.id === "script");
    const needsScript = script && script.status !== "done";
    const textBlock = (needsScript ? text.find(row => row.id === "factcheck" && row.status !== "done") : null) || (needsScript ? script : null);
    const hasPlan = plan?.shots_plan_exists && (plan.audio_plan_valid ?? plan.audio_plan_exists);
    const assembly = plan?.assembly;
    const pendingMedia = units.some(unit => unit.required !== false && ["review", "auto_review"].includes(mediaStatus(unit, bypass)));

    return mediaSteps.flatMap(step => {
      const applicable = units.filter(unit => unitStage(unit) === step.id && unit.required !== false);
      const render = step.id === "render";
      if (!render && !applicable.length) {
        if (hasPlan) return [];
        if (step.id === "characters_generate" && (genre.has_characters !== true || Array.isArray(data.cast) && !data.cast.length)) return [];
        if (mediaMode === "stills" && ["segments", "lipsync", "foley"].includes(step.id)) return [];
        if (step.id === "lipsync" && genre.lipsync !== true) return [];
        if (step.id === "foley" && nextId !== "foley") return [];
      }

      const reviewed = bypass ? [] : applicable.filter(unit => unit.status === "review");
      const autoApprove = bypass ? applicable.filter(unit => mediaStatus(unit, bypass) === "auto_review").length : 0;
      const ready = applicable.some(unit => unit.status === "ready");
      const blocked = applicable.find(unit => ["blocked", "unknown"].includes(unit.status));
      const waiting = applicable.find(unit => unit.status === "waiting");
      const current = applicable.filter(unit => mediaStatus(unit, bypass) === "current").length;
      const currentRender = data.production?.render_current ??
        (assembly?.status === "ready" && Boolean(list(data.final).length) && nextId !== "render");
      const complete = !textBlock && (render ? currentRender && !pendingMedia
        : applicable.length > 0 && current === applicable.length);
      const canGenerate = !textBlock && !complete && (render ? assembly?.status === "ready" && !pendingMedia : ready);
      const problem = (textBlock ? `Сначала завершите этап «${textBlock.title}».` : "")
        || list(blocked?.problems)[0] || list(waiting?.problems)[0]
        || (render ? pendingMedia && !bypass ? "Сначала примите ожидающие дубли." : list(assembly?.problems)[0] : "")
        || (!hasPlan && !applicable.length && !render ? "Нужны раскадровка и звуковой план." : "");
      const status = complete ? "done" : reviewed.length ? "review" : canGenerate || autoApprove && !textBlock ? "ready"
        : blocked || render && hasPlan && assembly?.status === "blocked" ? "blocked" : "waiting";
      return [{...step, group: "media", units: applicable, reviewed, autoApprove, canGenerate, problem, current, status}];
    });
  }

  function describe({overview, episode, plan, edits, run, task, pending}) {
    const data = list(overview.episodes).find(row => row.id === episode) || {};
    const next = nextFor(overview, episode);
    const nextId = stageId(next?.stage || next?.run, next?.kind);
    const units = plan ? list(plan.units) : Object.entries(data.production?.statuses || {})
      .map(([item_id, status]) => ({item_id, status, required: true}));
    const bypass = bypassEnabled(overview);
    const context = {episode, data, overview, plan: plan || data.production, edits, units, next, nextId, bypass};
    const text = textRows(context);
    const rows = [...text, ...mediaRows({...context, text})];
    const running = runStep(run, plan, next) || (task?.stage ? {id: stageId(task.stage,
      task.kind === "stage" || task.kind === "production" ? "paid" : "text"), episode: task.episode} : null)
      || (pending?.stage ? {id: pending.stage, episode: pending.episode} : null);
    const current = running && (!running.episode || running.episode === episode) ? running.id : "";
    const review = rows.find(row => row.status === "review");
    const nextRow = rows.find(row => row.id === nextId && row.status !== "done");
    const requiredInput = rows.find(row => row.group === "text" && ["review", "ready"].includes(row.status));
    const autoReview = bypass && rows.find(row => row.group === "media" && row.autoApprove && row.status === "ready");
    const focus = rows.find(row => row.id === current) || requiredInput || review || autoReview || nextRow
      || rows.find(row => row.status === "ready") || rows.find(row => row.status !== "done") || rows.at(-1);
    const done = rows.filter(row => row.status === "done").length;
    return {data, rows, done, focus, running, current, next};
  }

  return {modes, mode, bypassEnabled, mediaStatus, forStep, unitStage, activeRuns, describe, formatRemaining, estimateRemaining};
})();
