/* Pure helpers (no DOM). Used by the app and tested with `node --test`. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.Lib = factory();
})(typeof self !== "undefined" ? self : this, function () {
  function parseRepo(input) {
    const s = String(input || "").trim().replace(/^https?:\/\/github\.com\//i, "").replace(/\.git$/i, "").replace(/\/+$/, "");
    return /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(s) ? s : null;
  }

  function parseEvents(text) {
    const out = [];
    for (const line of String(text || "").split("\n")) {
      const t = line.trim();
      if (!t) continue;
      try { out.push(JSON.parse(t)); } catch (e) { /* skip broken line */ }
    }
    return out;
  }

  const byTsDesc = (a, b) => String(b.ts).localeCompare(String(a.ts));
  const published = (events) => events.filter((e) => e.event === "published").sort(byTsDesc);
  const failures = (events) => events.filter((e) => e.event === "failed").sort(byTsDesc);

  function dayKey(iso, tz) {
    return new Date(iso).toLocaleDateString("en-CA", { timeZone: tz });
  }

  function postedToday(events, tz, now) {
    const today = dayKey((now || new Date()).toISOString(), tz);
    return published(events).filter((e) => dayKey(e.ts, tz) === today).length;
  }

  // kind: doctor | dry | post | postforce | refresh
  function dispatchFor(kind) {
    switch (kind) {
      case "doctor": return { file: "doctor.yml", inputs: null };
      case "refresh": return { file: "refresh-token.yml", inputs: null };
      case "dry": return { file: "daily-reel.yml", inputs: { dry_run: "true", force: "false" } };
      case "post": return { file: "daily-reel.yml", inputs: { dry_run: "false", force: "false" } };
      case "postforce": return { file: "daily-reel.yml", inputs: { dry_run: "false", force: "true" } };
      default: throw new Error("unknown action " + kind);
    }
  }

  function dispatchBody(kind, ref) {
    const d = dispatchFor(kind);
    const body = { ref };
    if (d.inputs) body.inputs = d.inputs;
    return { file: d.file, body };
  }

  function runBadge(run) {
    if (run.status !== "completed") return { icon: "⏳", text: run.status === "queued" ? "queued" : "running", cls: "warn" };
    const map = { success: ["✅", "ok", "ok"], failure: ["❌", "failed", "bad"], cancelled: ["⚪", "cancelled", "warn"], skipped: ["⚪", "skipped", "warn"] };
    const m = map[run.conclusion] || ["❔", String(run.conclusion), "warn"];
    return { icon: m[0], text: m[1], cls: m[2] };
  }

  function daysLeft(tokenStatus, now) {
    if (!tokenStatus || !tokenStatus.expires_at) return null;
    return (new Date(tokenStatus.expires_at) - (now || new Date())) / 86400000;
  }

  function b64decodeUtf8(b64) {
    const bin = atob(String(b64).replace(/\s/g, ""));
    const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
    return new TextDecoder().decode(bytes);
  }

  function b64encodeUtf8(text) {
    const bytes = new TextEncoder().encode(text);
    let bin = "";
    bytes.forEach((b) => (bin += String.fromCharCode(b)));
    return btoa(bin);
  }

  function explainHttp(status, body) {
    const msg = (body && body.message) || "";
    if (status === 401) return "Token galat ya expire ho gaya. Settings mein naya token daalo.";
    if (status === 403) return "Permission nahi mili (ya rate limit). Token mein Actions aur Contents Read+Write do. " + msg;
    if (status === 404) return "Repo / file nahi mili, ya token ko is repo ka access nahi hai. " + msg;
    if (status === 409 || status === 422) return "GitHub ne request reject ki: " + msg;
    return "GitHub error " + status + ": " + msg;
  }

  return { parseRepo, parseEvents, published, failures, postedToday, dispatchFor, dispatchBody, runBadge, daysLeft,
           b64decodeUtf8, b64encodeUtf8, explainHttp };
});
