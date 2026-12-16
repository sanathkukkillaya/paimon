(function (root) {
  "use strict";

  function formatElapsed(createdAt, now = Date.now()) {
    const start = Date.parse(createdAt || "");
    const seconds = Number.isFinite(start) ? Math.max(0, Math.floor((now - start) / 1000)) : 0;
    const minutes = Math.floor(seconds / 60);
    const remainder = seconds % 60;
    return minutes ? `${minutes}m ${remainder}s` : `${remainder}s`;
  }

  function formatProgress(events, createdAt, now = Date.now()) {
    const progress = [...(events || [])].reverse().find((event) =>
      event && event.type === "worker.progress" && event.payload
    );
    const payload = progress ? progress.payload : {};
    let stage = "Starting up";
    if (payload.stage === "thinking") stage = "Thinking";
    else if (payload.stage === "tool") stage = `Running tool: ${String(payload.tool || "unknown")}`;
    else if (payload.stage === "summarizing") {
      stage = payload.tool ? `Summarizing result from ${String(payload.tool)}` : "Summarizing result";
    }
    const elapsed = formatElapsed(createdAt, now);
    return { elapsed, stage, message: `Still working · ${elapsed} elapsed · ${stage}` };
  }

  const api = { formatElapsed, formatProgress };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.PaimonProgress = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
