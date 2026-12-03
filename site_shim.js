// Read-only backend for the dashboard: answers the same /api paths from data.json, in the browser.
// The view is folded from events whose hashes were recomputed here (a port of foreman/state.py: fold).
(() => {
  const GENESIS = "0".repeat(64);
  const realFetch = window.fetch.bind(window);
  let data = null, loading = null;
  const playing = {};   // run_id -> number of events released so far (a recording being played)
  const tampered = {};  // run_id -> index of the event whose stored bytes were changed
  const cache = {};     // run_id -> parsed events

  async function sha256(text) {
    const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
    return [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
  }
  function load() {
    loading = loading || realFetch("data.json").then(r => r.json()).then(d => (data = d));
    return loading;
  }
  function stored(runId) {  // [seq, bytes, hash] rows, with the visitor's tampering applied
    const rows = data.runs[runId].events;
    if (!(runId in tampered)) return rows;
    return rows.map((row, i) => i === tampered[runId] ? [row[0], row[1].replace(/"attempt":(\d)/, '"attempt":9'), row[2]] : row);
  }
  function parse(runId) {
    if (cache[runId]) return cache[runId];
    return (cache[runId] = stored(runId).map(([seq, bytes, hash]) => {
      const [run_id, ts, type, task_id, d, prev] = JSON.parse(bytes);
      return {seq, run_id, ts, type, task_id, data: d, prev, hash};
    }));
  }
  function visible(runId) {
    const all = parse(runId);
    return runId in playing ? all.slice(0, playing[runId]) : all;
  }
  async function verifyLog(runId) {
    let prev = GENESIS, n = 0;
    const rows = stored(runId), limit = runId in playing ? playing[runId] : rows.length;
    for (const [seq, bytes, hash] of rows.slice(0, limit)) {
      if (JSON.parse(bytes)[5] !== prev) return [false, `event ${seq}: previous-hash link broken`];
      if (await sha256(bytes) !== hash) return [false, `event ${seq}: content does not match its hash`];
      prev = hash; n += 1;
    }
    return [true, `${n} events, chain intact (recomputed in this browser)`];
  }
  async function verifyReceipts(runId, receipts) {
    let prev = GENESIS;
    const bodies = data.runs[runId].receipt_bodies;
    for (let i = 0; i < receipts.length; i++) {
      const r = receipts[i], where = `receipt ${i + 1} (${r.task_id})`, body = bodies[r.hash];
      if (r.prev !== prev) return [false, `${where}: link to the previous receipt is broken`];
      if (!body || await sha256(body) !== r.hash) return [false, `${where}: content does not match its hash`];
      const b = JSON.parse(body);  // the receipt in the log must be the receipt that was hashed
      if (b.task_id !== r.task_id || b.patch !== r.patch || b.tests_digest !== r.tests_digest || b.prev !== r.prev)
        return [false, `${where}: content does not match its hash`];
      prev = r.hash;
    }
    return [true, `${receipts.length} receipts, chain intact, signatures not checked (no key given)`];
  }

  const STATE = {"task.queued": "queued", "task.started": "running", "task.verifying": "verifying", "task.accepted": "accepted",
    "task.retrying": "retrying", "task.escalated": "escalated", "task.killed": "killed"};
  function fold(events) {
    const run = {run_id: null, status: "empty", gate: null, workers: [], tasks: {},
      totals: {accepted: 0, escalated: 0, killed: 0, claims: 0, rejected_claims: 0, false_done: 0, budget_trips: 0,
               worker_crashes: 0, rate_limits: 0, tokens: 0}, quarantined: [], receipt_head: null, last_seq: 0};
    const tasks = run.tasks, tot = run.totals;
    for (const e of events) {
      run.run_id = e.run_id; run.last_seq = e.seq;
      const d = e.data;
      if (e.type === "run.started") {
        Object.assign(run, {status: "running", gate: d.gate, workers: d.workers || [], started: e.ts});
        for (const t of d.tasks || []) tasks[t.id] = {id: t.id, title: t.title, scope: t.scope, state: "queued", attempts: 0,
          worker: null, reasons: [], false_claims: [], tokens: 0, receipt: null, history: []};
        continue;
      }
      if (e.type === "run.resumed") run.status = "running";
      else if (e.type === "run.killed") { run.status = "killed"; run.kill_reason = d.reason; }
      else if (e.type === "run.finished") { run.status = d.killed ? "killed" : "finished"; run.seconds = d.seconds; run.receipt_head = d.receipt_head; }
      else if (e.type === "worker.quarantined") run.quarantined.push(d.worker);
      const t = tasks[e.task_id || ""];
      if (!t) continue;
      if (STATE[e.type]) t.state = STATE[e.type];
      const last = t.history[t.history.length - 1];
      if (e.type === "task.started") { t.attempts = d.attempt || 0; t.worker = d.worker; }
      else if (e.type === "task.claimed") {
        const tokens = ((d.usage || {}).tokens_in || 0) + ((d.usage || {}).tokens_out || 0);
        t.tokens += tokens; tot.tokens += tokens; tot.claims += 1;
        t.history.push({attempt: d.attempt, worker: d.worker, done: d.done, says_tests_pass: d.says_tests_pass, summary: d.summary});
      } else if (e.type === "gate.report" && last) {
        last.gate = {accepted: d.accepted, reasons: d.reasons, checks: d.checks, false_claims: d.false_claims, seconds: d.seconds};
      } else if (e.type === "task.rejected") {
        t.reasons = d.reasons || []; t.false_claims = d.false_claims || []; tot.rejected_claims += 1;
        if (last && last.done) tot.false_done += 1;
      } else if (e.type === "task.accepted") { t.receipt = d.receipt; t.reasons = []; tot.accepted += 1; run.receipt_head = d.receipt.hash; }
      else if (e.type === "task.escalated") { t.escalation = d.reason; tot.escalated += 1; }
      else if (e.type === "task.killed") tot.killed += 1;
      else if (e.type === "budget.tripped") tot.budget_trips += 1;
      else if (e.type === "worker.crashed") tot.worker_crashes += 1;
      else if (e.type === "worker.rate_limited") tot.rate_limits += 1;
      else if (e.type === "task.attempt_failed") {
        t.reasons = [d.reason];
        t.history.push({attempt: d.attempt, worker: d.worker, failed: d.reason, detail: d.detail});
      }
    }
    return run;
  }
  function view(runId) { const v = fold(visible(runId)); v.live = false; return v; }

  class Refused extends Error {}
  const known = runId => { if (!data.runs[runId]) throw new Refused(`unknown run '${runId}'`); };

  async function route(method, path, body) {
    await load();
    let m;
    if (path === "/api/options") return data.options;
    if (path === "/api/health") return {...data.health, sandbox: data.health.sandbox + " (recorded " + data.exported + ")"};
    if (path === "/api/runs" && method === "GET")
      return [...data.order].reverse().map(id => { const v = view(id); return {run_id: id, status: v.status, gate: v.gate, totals: v.totals, started: v.started, live: false}; });
    if (path === "/api/runs" && method === "POST") {
      if (body.llm) throw new Refused("model workers need the server (this page is read-only): docker run -p 7860:7860 foreman");
      const id = data.order.find(r => data.runs[r].preset === body.preset && data.runs[r].gate === body.gate && !data.runs[r].killed);
      if (!id) throw new Refused("no recording for this combination; recorded: " +
        data.order.filter(r => !data.runs[r].killed).map(r => `${data.runs[r].preset} + ${data.runs[r].gate}`).join(", "));
      playing[id] = 1;
      return {run_id: id};
    }
    if ((m = path.match(/^\/api\/runs\/([^/]+)$/))) { known(m[1]); return view(m[1]); }
    if ((m = path.match(/^\/api\/runs\/([^/]+)\/tasks\/([^/]+)$/))) {
      known(m[1]);
      const page = data.runs[m[1]].task_pages[m[2]];
      if (!page) throw new Refused("unknown task");
      const state = view(m[1]).tasks[m[2]], shown = new Set(state.history.map(h => h.attempt));
      return {task: page.task, state, diffs: page.diffs.filter(x => shown.has(x.attempt))};
    }
    if ((m = path.match(/^\/api\/runs\/([^/]+)\/receipts$/))) {
      known(m[1]);
      const v = view(m[1]);
      const receipts = visible(m[1]).filter(e => e.type === "task.accepted").map(e => e.data.receipt);
      const [log_ok, log] = await verifyLog(m[1]);
      const [chain_ok, chain] = await verifyReceipts(m[1], receipts);
      return {receipts, chain_ok, chain, log_ok, log, head: v.receipt_head};
    }
    if ((m = path.match(/^\/api\/runs\/([^/]+)\/replay$/))) {
      known(m[1]);
      if (m[1] in playing) throw new Refused("wait for the recording to finish");
      const r = data.runs[m[1]].replay;
      return {all_ok: r.all_ok, rows: r.rows.map(x => ({...x, detail: x.detail + " (recorded at export)"}))};
    }
    if (/\/(kill|resume)$/.test(path))
      throw new Refused("a recording cannot be stopped; the run that was stopped with the kill switch is in Past runs (status: killed)");
    throw new Refused("not available in the read-only deployment");
  }

  window.fetch = async (input, opts = {}) => {
    const url = typeof input === "string" ? input : input.url;
    if (!url.startsWith("/api/")) return realFetch(input, opts);
    try {
      const out = await route((opts.method || "GET").toUpperCase(), url.split("?")[0], opts.body ? JSON.parse(opts.body) : null);
      return new Response(JSON.stringify(out), {status: 200, headers: {"Content-Type": "application/json"}});
    } catch (e) {
      if (!(e instanceof Refused)) throw e;
      return new Response(JSON.stringify({detail: e.message}), {status: 409, headers: {"Content-Type": "application/json"}});
    }
  };

  // Server-sent events: a finished run arrives at once, a recording at its recorded pace (gaps capped at 1.5 s).
  window.EventSource = class {
    constructor(url) {
      this.onmessage = null; this.ends = []; this.closed = false; this.timer = null;
      this.runId = url.match(/^\/api\/runs\/([^/]+)\/events/)[1];
      load().then(() => setTimeout(() => this.pump(0), 0));
    }
    addEventListener(name, fn) { if (name === "end") this.ends.push(fn); }
    close() { this.closed = true; clearTimeout(this.timer); if (this.runId in playing) delete playing[this.runId]; }
    pump(i) {
      if (this.closed) return;
      const all = parse(this.runId), id = this.runId;
      if (!(id in playing)) {
        for (const e of all.slice(i)) this.onmessage && this.onmessage({data: JSON.stringify(e)});
        this.ends.forEach(fn => fn());
        return;
      }
      playing[id] = i + 1;
      this.onmessage && this.onmessage({data: JSON.stringify(all[i])});
      if (i + 1 >= all.length) { delete playing[id]; this.closed = true; setTimeout(() => this.ends.forEach(fn => fn()), 200); return; }
      const gap = Math.min(1500, Math.max(0, (all[i + 1].ts - all[i].ts) * 1000));
      this.timer = setTimeout(() => this.pump(i + 1), gap);
    }
  };

  window.addEventListener("DOMContentLoaded", () => {
    const btn = document.getElementById("ro-tamper"), note = document.getElementById("ro-tamper-note");
    if (!btn) return;
    btn.onclick = async () => {
      await load();
      const id = document.getElementById("runs").value;
      if (!id) return;
      if (id in tampered) { delete tampered[id]; btn.textContent = "Tamper with one stored event"; note.textContent = " restored."; }
      else {
        const i = data.runs[id].events.findIndex(row => /"attempt":\d/.test(row[1]) && !row[1].includes('"attempt":9'));
        if (i < 0) return;
        tampered[id] = i; btn.textContent = "Undo tampering";
        note.textContent = ` event ${data.runs[id].events[i][0]} of run ${id} now says "attempt 9". Press Verify chain.`;
      }
      delete cache[id];
      document.getElementById("verify").click();
    };
  });
})();
