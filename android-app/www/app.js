/* AutoReels Control - talks only to api.github.com with YOUR token. No other servers. */
(function () {
  const $ = (id) => document.getElementById(id);
  const store = {
    get: (k, d = "") => { try { return localStorage.getItem(k) ?? d; } catch (e) { return d; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} },
    del: (k) => { try { localStorage.removeItem(k); } catch (e) {} },
  };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let cfgSha = null, defaultBranch = null;

  function toast(msg, ms = 3500) {
    const t = $("toast"); t.textContent = msg; t.style.display = "block";
    clearTimeout(toast.h); toast.h = setTimeout(() => (t.style.display = "none"), ms);
  }
  const repo = () => Lib.parseRepo(store.get("repo"));
  const token = () => store.get("token");
  const tz = () => store.get("tz", "Asia/Kolkata") || "Asia/Kolkata";

  async function gh(path, opts = {}) {
    if (!repo() || !token()) throw new Error("Pehle Settings mein repo aur token daalo.");
    let res;
    try {
      res = await fetch("https://api.github.com" + path, {
        ...opts,
        headers: { Accept: "application/vnd.github+json", Authorization: "Bearer " + token(), "X-GitHub-Api-Version": "2022-11-28",
                   ...(opts.body ? { "Content-Type": "application/json" } : {}), ...(opts.headers || {}) },
      });
    } catch (e) { throw new Error("Internet / GitHub tak pahunch nahi paaye."); }
    if (res.status === 204) return null;
    let body = null; try { body = await res.json(); } catch (e) {}
    if (!res.ok) throw new Error(Lib.explainHttp(res.status, body));
    return body;
  }

  async function fileText(path) {
    const j = await gh(`/repos/${repo()}/contents/${path}`);
    return { text: Lib.b64decodeUtf8(j.content), sha: j.sha };
  }

  async function branch() {
    if (!defaultBranch) defaultBranch = (await gh(`/repos/${repo()}`)).default_branch;
    return defaultBranch;
  }

  // ---------------- actions ----------------
  async function runAction(kind) {
    const labels = { doctor: "Doctor", dry: "Dry run", post: "Post", refresh: "Token refresh" };
    if (kind === "post" && !confirm("Abhi ek real Reel Instagram par post hogi. Pakka?")) return;
    try {
      const { file, body } = Lib.dispatchBody(kind, await branch());
      await gh(`/repos/${repo()}/actions/workflows/${file}/dispatches`, { method: "POST", body: JSON.stringify(body) });
      toast(`✅ ${labels[kind]} shuru ho gaya. 10-20 sec baad Recent runs dekho.`);
      setTimeout(loadRuns, 8000);
    } catch (e) { toast("❌ " + e.message, 6000); }
  }

  async function loadRuns() {
    try {
      const j = await gh(`/repos/${repo()}/actions/runs?per_page=8`);
      $("runs").innerHTML = j.workflow_runs.length ? j.workflow_runs.map((r) => {
        const b = Lib.runBadge(r);
        return `<div class="item"><a href="${esc(r.html_url)}" target="_blank" rel="noopener">${b.icon} ${esc(r.name)}</a>
          <span class="${b.cls}"> ${b.text}</span><div class="mut">${new Date(r.created_at).toLocaleString()} · ${esc(r.event)}</div></div>`;
      }).join("") : '<span class="mut">Abhi koi run nahi.</span>';
    } catch (e) { $("runs").innerHTML = `<span class="bad">${esc(e.message)}</span>`; }
  }

  async function loadStatus() {
    try {
      const { text } = await fileText("data/posts.jsonl").catch(() => ({ text: "" }));
      const ev = Lib.parseEvents(text);
      const n = Lib.postedToday(ev, tz());
      const last = Lib.published(ev)[0];
      $("today").innerHTML = (n ? `<span class="ok">✅ Aaj ${n} Reel post hui.</span>` : `<span class="warn">Aaj abhi koi Reel post nahi hui.</span>`) +
        (last ? `<div class="mut">Last: ${esc(last.title)}</div>` : "");
      const posts = Lib.published(ev).slice(0, 20), fails = Lib.failures(ev).slice(0, 10);
      $("posts").innerHTML = posts.length ? posts.map((p) => `<div class="item"><a href="${esc(p.permalink)}" target="_blank" rel="noopener">${esc(p.title)}</a>
        <div class="mut">${new Date(p.ts).toLocaleString()} · ${esc(p.topic)}</div></div>`).join("") : '<span class="mut">Abhi koi post nahi.</span>';
      $("fails").innerHTML = fails.length ? fails.map((f) => `<div class="item bad">${new Date(f.ts).toLocaleString()} · ${esc(f.stage)}
        <div class="mut">${esc(String(f.error).slice(0, 220))}</div></div>`).join("") : '<span class="mut">Koi failure nahi. 👍</span>';
    } catch (e) { $("today").innerHTML = `<span class="bad">${esc(e.message)}</span>`; }
    try {
      const { text } = await fileText("data/token_status.json");
      const d = Lib.daysLeft(JSON.parse(text));
      $("token").innerHTML = d == null ? "" : d < 7 ? `<span class="bad">⚠️ Instagram token ${d.toFixed(0)} din mein expire. Token refresh chalao.</span>` : `Instagram token: ~${d.toFixed(0)} din baaki.`;
    } catch (e) { $("token").textContent = ""; }
  }

  async function loadSched() {
    try {
      const w = await gh(`/repos/${repo()}/actions/workflows/daily-reel.yml`);
      const on = w.state === "active";
      $("sched").innerHTML = on ? '<span class="ok">● ON: roz apne aap post hoga.</span>' : '<span class="bad">● OFF: schedule band hai.</span>';
      $("btn-sched").dataset.on = on ? "1" : "0";
    } catch (e) { $("sched").innerHTML = `<span class="bad">${esc(e.message)}</span>`; }
  }

  async function toggleSched() {
    const on = $("btn-sched").dataset.on === "1";
    if (!confirm(on ? "Auto-posting band karni hai?" : "Auto-posting chalu karni hai?")) return;
    try {
      await gh(`/repos/${repo()}/actions/workflows/daily-reel.yml/${on ? "disable" : "enable"}`, { method: "PUT" });
      toast(on ? "Auto-posting band." : "Auto-posting chalu."); loadSched();
    } catch (e) { toast("❌ " + e.message, 6000); }
  }

  async function loadCfg() {
    try { const f = await fileText("config.yaml"); $("cfg").value = f.text; cfgSha = f.sha; toast("config.yaml load hui."); }
    catch (e) { toast("❌ " + e.message, 6000); }
  }
  async function saveCfg() {
    if (!cfgSha) return toast("Pehle Reload dabao.");
    const text = $("cfg").value;
    if (text.trim().length < 20) return toast("Config khaali lag rahi hai, save nahi kiya.");
    try {
      const r = await gh(`/repos/${repo()}/contents/config.yaml`, { method: "PUT",
        body: JSON.stringify({ message: "config: edited from AutoReels Control app", content: Lib.b64encodeUtf8(text), sha: cfgSha, branch: await branch() }) });
      cfgSha = r.content.sha; toast("✅ Save ho gaya.");
    } catch (e) { toast("❌ " + e.message, 6000); }
  }

  async function saveSettings() {
    const r = Lib.parseRepo($("repo").value);
    if (!r) return toast("Repo aise likho: username/repo-name");
    store.set("repo", r); store.set("tz", $("tz").value.trim() || "Asia/Kolkata");
    if ($("token-in").value.trim()) store.set("token", $("token-in").value.trim());
    $("token-in").value = ""; defaultBranch = null;
    try { await branch(); toast("✅ Connected."); reloadAll(); show("home"); } catch (e) { toast("❌ " + e.message, 6000); }
  }

  function reloadAll() { if (repo() && token()) { loadStatus(); loadRuns(); loadSched(); } }
  function show(tab) {
    document.querySelectorAll("main > section").forEach((s) => s.classList.toggle("hidden", s.id !== "tab-" + tab));
    document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
    if (tab === "config" && !cfgSha && repo() && token()) loadCfg();
  }

  document.querySelectorAll("nav button").forEach((b) => (b.onclick = () => show(b.dataset.tab)));
  document.querySelectorAll("[data-act]").forEach((b) => (b.onclick = () => runAction(b.dataset.act)));
  $("btn-reload").onclick = reloadAll; $("btn-sched").onclick = toggleSched;
  $("btn-cfg-save").onclick = saveCfg; $("btn-cfg-load").onclick = loadCfg;
  $("btn-save").onclick = saveSettings;
  $("btn-clear").onclick = () => { store.del("token"); toast("Token hata diya."); };
  $("repo").value = store.get("repo"); $("tz").value = tz();
  if (!repo() || !token()) show("settings"); else reloadAll();
})();
