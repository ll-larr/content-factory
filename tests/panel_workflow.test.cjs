const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../web/workflow.js"), "utf8");
const {estimateRemaining, formatRemaining} = vm.runInNewContext(`${source}\nFactoryWorkflow`);
const now = Date.parse("2026-12-24T12:00:00Z");
const at = seconds => new Date(now + seconds * 1000).toISOString();
const frame = id => `ep01/storyboard/${id}`;
const model = {provider: "wangp", model: "vace_1.3B"};
const reservation = (id, fields) => ({attempt_id: id, item_id: frame(id), episode: "ep01", stage: "storyboard_generate",
  status: "published", ...model, ...fields});
const activeRun = reservations => ({status: "active", current_episode: "ep01", current_stage: "storyboard_generate",
  episodes: ["ep01"], reservations});
const unit = (id, status = "ready") => ({item_id: frame(id), status, required: true});
const estimate = (run, working, units = [], sampleTime = now) => ({...estimateRemaining({run, working, units, now: sampleTime})});

test("remaining time switches units at minutes and hours without wrapping days", () => {
  assert.equal(formatRemaining(0), "0 сек");
  assert.equal(formatRemaining(59), "59 сек");
  assert.equal(formatRemaining(60), "1 мин 00 сек");
  assert.equal(formatRemaining(3599), "59 мин 59 сек");
  assert.equal(formatRemaining(3600), "1 ч 00 мин 00 сек");
  assert.equal(formatRemaining(90061), "25 ч 01 мин 01 сек");
  assert.equal(formatRemaining(0.05), "1 сек");
  for (const invalid of [null, undefined, -1, NaN, Infinity, "60"]) assert.equal(formatRemaining(invalid), "");
});

test("stage forecast uses published durations and counts each eligible frame once", () => {
  const working = reservation("f005", {status: "running", started_at: at(-480), progress: 59, history_seconds: 60});
  const run = activeRun([
    reservation("f001", {started_at: at(-3000), finished_at: at(-2061), updated_at: at(-1500)}),
    reservation("f002", {started_at: at(-2061), finished_at: at(-1354)}),
    reservation("f003", {started_at: at(-1354), updated_at: at(-565)}),
    reservation("invalid", {started_at: at(-600), finished_at: at(-601)}),
    reservation("too-soon", {started_at: at(-100), finished_at: at(10)}),
    reservation("f004", {status: "failed", started_at: at(-5000), updated_at: at(-2000)}),
    reservation("cancelled", {status: "cancelled", started_at: at(-5000), updated_at: at(-2000)}),
    reservation("other-model", {model: "different", started_at: at(-530), finished_at: at(-529)}),
    reservation("other-stage", {stage: "segments", started_at: at(-530), finished_at: at(-500)}),
    reservation("other-episode", {episode: "ep02", started_at: at(-530), finished_at: at(-529)}),
    working,
  ]);
  const queued = Array.from({length: 111}, (_value, index) => unit(`new-${index}`));
  const preview = [...queued, queued[0], unit("f005"), unit("f003"), unit("awaiting", "review"), unit("blocked", "blocked"),
    unit("duplicate-review"), unit("duplicate-review", "review"), {...unit("optional"), required: false},
    {...unit("foreign"), item_id: "ep02/storyboard/foreign"}, {...unit("segment"), item_id: "ep01/segments/s001"}];
  const expected = (939 + 707 + 789) / 3;
  const {itemSeconds, stageSeconds} = estimate(run, working, preview);

  assert.ok(Math.abs(itemSeconds - (480 / 0.59 - 480)) < 1e-8);
  assert.ok(Math.abs(stageSeconds - (itemSeconds + 111 * expected)) < 1e-8);
  assert.match(formatRemaining(stageSeconds), /^25 ч /);
});

test("uses previous timings and respects a run targeting a single unit", () => {
  const working = reservation("f005", {status: "running", started_at: at(-10), history_seconds: 100});
  const run = {...activeRun([working]), item_id: working.item_id};
  const ready = [unit("f006"), unit("f005")];

  assert.deepEqual(estimate(run, working, ready), {itemSeconds: 90, stageSeconds: 90});
  assert.deepEqual(estimate(run, working, ready, now + 1000), {itemSeconds: 89, stageSeconds: 89});
  assert.deepEqual(estimate({...run, item_id: frame("f006")}, working, ready), {itemSeconds: null, stageSeconds: null});
});

test("uses the observed progress when history is unavailable", () => {
  const working = reservation("f001", {status: "running", started_at: at(-100), progress: 50});
  const run = activeRun([working]);

  assert.deepEqual(estimate(run, working, [unit("f002")]), {itemSeconds: 100, stageSeconds: 300});
  assert.deepEqual(estimate(run, {...working, progress: 0}), {itemSeconds: null, stageSeconds: null});
  assert.deepEqual(estimate(run, {...working, progress: 150}), {itemSeconds: null, stageSeconds: null});
  assert.deepEqual(estimate(run, {...working, started_at: "invalid"}), {itemSeconds: null, stageSeconds: null});
  assert.deepEqual(estimate({...run, status: "cancelled"}, working), {itemSeconds: null, stageSeconds: null});
  assert.deepEqual(estimate(run, null), {itemSeconds: null, stageSeconds: null});
});

test("an unusually slow item keeps a positive forecast if progress is still incomplete", () => {
  const working = reservation("f002", {status: "running", started_at: at(-160), progress: 80});
  const run = activeRun([reservation("f001", {started_at: at(-260), finished_at: at(-160)}), working]);
  const forecast = estimate(run, working, [unit("f003")]);

  assert.ok(Math.abs(forecast.itemSeconds - 40) < 1e-8);
  assert.ok(Math.abs(forecast.stageSeconds - 140) < 1e-8);
  assert.deepEqual(estimate(run, {...working, progress: null}, [unit("f003")]), {itemSeconds: null, stageSeconds: null});
});

test("uses the start of an older run only for an uninterrupted batch of the same jobs", () => {
  const working = reservation("f003", {status: "running", progress: 50});
  const completed = [reservation("f001"), reservation("f002")];
  const run = {...activeRun([...completed, working]), started_at: at(-450)};
  const ready = [unit("f004")];

  assert.deepEqual(estimate(run, working, ready), {itemSeconds: 90, stageSeconds: 270});
  assert.deepEqual(estimate({...run, text_events: [{stage: "script"}]}, working, ready),
    {itemSeconds: null, stageSeconds: null});
  assert.deepEqual(estimate({...run, reservations: [...run.reservations, reservation("failed", {status: "failed"})]},
    working, ready), {itemSeconds: null, stageSeconds: null});
  assert.deepEqual(estimate({...run, reservations: [...run.reservations, reservation("elsewhere", {episode: "ep02"})]},
    working, ready), {itemSeconds: null, stageSeconds: null});
});

test("uses the duration of each known model within the episode being produced", () => {
  const working = reservation("f003", {status: "running", started_at: at(-10), progress: 25});
  const run = {...activeRun([
    reservation("f001", {started_at: at(-120), finished_at: at(-20)}),
    reservation("f002", {model: "different", started_at: at(-200), finished_at: at(-120)}),
    reservation("other-episode", {episode: "ep02", started_at: at(-120), finished_at: at(-119)}), working,
  ]), episodes: ["ep01", "ep02"]};
  const ready = [{...unit("f004"), ...model, model: "different"}, {item_id: "ep02/storyboard/f004", status: "ready"}];

  assert.deepEqual(estimate(run, working, ready), {itemSeconds: 75, stageSeconds: 155});
  assert.deepEqual(estimate(run, null, ready), {itemSeconds: null, stageSeconds: 80});
  assert.deepEqual(estimate(run, working, [{...ready[0], model: "unknown"}]), {itemSeconds: 75, stageSeconds: null});
});
