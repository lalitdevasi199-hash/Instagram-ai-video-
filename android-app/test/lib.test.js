const test = require("node:test");
const assert = require("node:assert");
const L = require("../www/lib.js");

test("parseRepo accepts owner/repo and URLs, rejects junk", () => {
  assert.strictEqual(L.parseRepo("me/my-repo"), "me/my-repo");
  assert.strictEqual(L.parseRepo("https://github.com/me/my-repo.git"), "me/my-repo");
  assert.strictEqual(L.parseRepo(" https://github.com/me/my-repo/ "), "me/my-repo");
  assert.strictEqual(L.parseRepo("just-a-name"), null);
  assert.strictEqual(L.parseRepo("a/b/c"), null);
  assert.strictEqual(L.parseRepo(""), null);
});

test("parseEvents skips broken lines; published/failures sorted newest first", () => {
  const text = [
    '{"ts":"2026-12-18T12:00:00Z","event":"published","title":"A"}', "not json",
    '{"ts":"2026-12-20T12:00:00Z","event":"published","title":"B"}',
    '{"ts":"2026-12-19T12:00:00Z","event":"failed","stage":"render","error":"x"}', "",
  ].join("\n");
  const ev = L.parseEvents(text);
  assert.strictEqual(ev.length, 3);
  assert.deepStrictEqual(L.published(ev).map((e) => e.title), ["B", "A"]);
  assert.strictEqual(L.failures(ev).length, 1);
});

test("postedToday uses the given timezone (IST day boundary)", () => {
  // 2026-12-20 19:00 UTC = 2026-12-21 00:30 IST
  const ev = [{ ts: "2026-12-20T19:00:00Z", event: "published" }];
  assert.strictEqual(L.postedToday(ev, "Asia/Kolkata", new Date("2026-12-20T20:00:00Z")), 1); // still 'today' in IST (Dec 21)
  assert.strictEqual(L.postedToday(ev, "UTC", new Date("2026-12-21T01:00:00Z")), 0);
});

test("dispatch bodies match the workflow inputs", () => {
  assert.deepStrictEqual(L.dispatchBody("doctor", "main"), { file: "doctor.yml", body: { ref: "main" } });
  assert.deepStrictEqual(L.dispatchBody("dry", "main"), { file: "daily-reel.yml", body: { ref: "main", inputs: { dry_run: "true", force: "false" } } });
  assert.deepStrictEqual(L.dispatchBody("post", "dev").body.inputs, { dry_run: "false", force: "false" });
  assert.deepStrictEqual(L.dispatchBody("refresh", "main").file, "refresh-token.yml");
  assert.throws(() => L.dispatchBody("nope", "main"));
});

test("runBadge", () => {
  assert.strictEqual(L.runBadge({ status: "completed", conclusion: "success" }).cls, "ok");
  assert.strictEqual(L.runBadge({ status: "completed", conclusion: "failure" }).cls, "bad");
  assert.strictEqual(L.runBadge({ status: "in_progress" }).text, "running");
});

test("base64 round trip keeps Hindi text", () => {
  const s = "niche: \"विज्ञान और तकनीक\"\nposts_per_day: 1\n";
  assert.strictEqual(L.b64decodeUtf8(L.b64encodeUtf8(s)), s);
  assert.strictEqual(L.b64decodeUtf8(Buffer.from(s).toString("base64").replace(/(.{20})/g, "$1\n")), s); // GitHub wraps lines
});

test("daysLeft and explainHttp", () => {
  const now = new Date("2026-12-20T00:00:00Z");
  assert.strictEqual(Math.round(L.daysLeft({ expires_at: "2026-12-30T00:00:00Z" }, now)), 10);
  assert.strictEqual(L.daysLeft(null), null);
  assert.match(L.explainHttp(401, {}), /Token/);
  assert.match(L.explainHttp(404, { message: "Not Found" }), /Repo/);
});
