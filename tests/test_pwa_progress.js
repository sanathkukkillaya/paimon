"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const { formatElapsed, formatProgress } = require("../ui/pwa/progress.js");

const now = Date.parse("2026-12-13T12:00:00Z");

test("formats elapsed time using seconds then minutes and seconds", () => {
  assert.equal(formatElapsed("2026-12-13T11:59:35Z", now), "25s");
  assert.equal(formatElapsed("2026-12-13T11:57:50Z", now), "2m 10s");
  assert.equal(formatElapsed("invalid", now), "0s");
});

test("uses the latest ledger progress event for each stage", () => {
  const base = [{ type: "worker.progress", payload: { stage: "thinking" } }];
  assert.equal(formatProgress(base, "2026-12-13T11:59:00Z", now).message,
    "Still working · 1m 0s elapsed · Thinking");
  assert.equal(formatProgress([...base, { type: "worker.progress", payload: { stage: "tool", tool: "web_search" } }],
    "2026-12-13T11:59:00Z", now).stage, "Running tool: web_search");
  assert.equal(formatProgress([{ type: "worker.progress", payload: { stage: "summarizing", tool: "web_search" } }],
    "2026-12-13T11:59:00Z", now).stage, "Summarizing result from web_search");
});

test("shows a useful startup stage before the first progress event", () => {
  assert.equal(formatProgress([], "2026-12-13T11:59:55Z", now).message,
    "Still working · 5s elapsed · Starting up");
});
