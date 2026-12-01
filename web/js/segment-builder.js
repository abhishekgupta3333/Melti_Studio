// Segment Builder page — upload respondents, filter, build brief, send, show the email.
// Server endpoints: /api/segment-builder/{meta,upload,preview,brief,send}; jobs via /api/jobs/{id}.

const S = {
  meta: null,
  status: null,
  ds: null,            // { dataset_id, filename, rows, categories, schema }
  filters: [],
  brief: null,         // { brief_id, payload, audit, key }
  result: null,
  previewSeq: 0,
  previewTimer: null,
  sending: false,
};

const SEP = " | ";

// ───────────────────────── helpers ─────────────────────────
const titleCase = (k) => String(k).replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
const setNotice = (el, kind, text) => { el.hidden = false; el.className = `notice ${kind}`; el.textContent = text; };
const showErr = (el, msg) => { el.hidden = false; el.textContent = msg; };

function describeFilter(f) {
  return f.op === "between"
    ? `${f.attribute} between ${f.value[0]} and ${f.value[1]}`
    : `${f.attribute}: ${f.value.join(", ")}`;
}

function unlock(ids, on) { ids.forEach((id) => $(id).classList.toggle("locked", !on)); }

// ───────────────────────── 1. upload ─────────────────────────
const dz = $("dropzone"), fileInput = $("file-input");
dz.addEventListener("click", () => fileInput.click());
dz.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileInput.click(); } });
dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag"); });
dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
dz.addEventListener("drop", (e) => {
  e.preventDefault(); dz.classList.remove("drag");
  if (e.dataTransfer.files[0]) uploadFile(e.dataTransfer.files[0]);
});
fileInput.addEventListener("change", () => { if (fileInput.files[0]) uploadFile(fileInput.files[0]); fileInput.value = ""; });
$("replace-file").addEventListener("click", () => fileInput.click());

async function uploadFile(file) {
  $("upload-error").hidden = true;
  $("dz-title").textContent = `Reading ${file.name}…`;
  const form = new FormData();
  form.append("file", file);
  try {
    const ds = await fetchJson("/api/segment-builder/upload", { method: "POST", body: form });
    S.ds = ds;
    S.filters = [];
    resetBrief();
    $("dropzone").hidden = true;
    $("loaded").hidden = false;
    $("loaded-text").textContent = `Loaded ${ds.filename}: ${ds.rows.toLocaleString()} respondents`;
    unlock(["step-filters", "step-segment", "step-brief"], true);
    fillCategories();
    renderFilters();
    refreshPreview();
    refreshBriefState();
  } catch (err) {
    showErr($("upload-error"), err.message);
    if (!S.ds) $("dz-title").textContent = "Drop the .xlsx here, or click to choose";
    else $("dz-title").textContent = "Drop the .xlsx here, or click to choose";
  }
}

// ───────────────────────── 2. filters ─────────────────────────
let pending = null;   // the filter currently being composed, or null

function fillCategories() {
  const sel = $("cat-sel");
  sel.innerHTML = "";
  for (const c of S.ds.categories) sel.add(new Option(c, c));
  fillAttributes();
}

const attrsOf = (cat) => S.ds.schema.filter((a) => a.category === cat);

function fillAttributes() {
  const sel = $("attr-sel");
  sel.innerHTML = "";
  for (const a of attrsOf($("cat-sel").value)) sel.add(new Option(a.attribute + (a.sensitive ? "  (sensitive)" : ""), a.attribute));
  renderValueArea();
}

$("cat-sel").addEventListener("change", fillAttributes);
$("attr-sel").addEventListener("change", renderValueArea);

function currentAttr() { return S.ds.schema.find((a) => a.attribute === $("attr-sel").value); }

function setPending(f, msg = "") {
  pending = f;
  $("add-filter").disabled = !f;
  $("filter-msg").textContent = msg;
}

function renderValueArea() {
  const a = currentAttr();
  const area = $("value-area");
  area.innerHTML = "";
  $("sensitive-note").hidden = !a || !a.sensitive;
  setPending(null);
  if (!a) return;

  if (a.type === "numeric") {
    if (a.min === null || a.max === null) { area.textContent = "This column has no numeric values."; return; }
    area.innerHTML = `<div class="grid2">
      <label class="field"><span>Minimum</span><input type="number" id="num-lo" step="any"></label>
      <label class="field"><span>Maximum</span><input type="number" id="num-hi" step="any"></label></div>`;
    const lo = $("num-lo"), hi = $("num-hi");
    lo.min = hi.min = a.min; lo.max = hi.max = a.max;
    lo.value = a.min; hi.value = a.max;
    const update = () => {
      const l = parseFloat(lo.value), h = parseFloat(hi.value);
      if (Number.isNaN(l) || Number.isNaN(h)) return setPending(null, "Enter both numbers.");
      if (l > h) return setPending(null, "Minimum must not exceed maximum.");
      setPending({ attribute: a.attribute, op: "between", value: [l, h] });
    };
    lo.addEventListener("input", update); hi.addEventListener("input", update);
    update();
    return;
  }

  const hint = a.multi ? "Matches respondents who selected any of these." : "Matches respondents with any of these answers.";
  area.innerHTML = `<label class="field"><span>Values <em>${escapeHtml(hint)}</em></span>
      <input type="text" class="opt-search" id="opt-search" placeholder="Search ${a.options.length} options…"></label>
      <div class="opt-list" id="opt-list"></div>`;
  const list = $("opt-list");
  const chosen = new Set();
  for (const o of a.options) {
    const lab = document.createElement("label");
    lab.innerHTML = `<input type="checkbox"><span></span>`;
    lab.querySelector("span").textContent = o;
    lab.querySelector("input").addEventListener("change", (e) => {
      e.target.checked ? chosen.add(o) : chosen.delete(o);
      setPending(chosen.size ? { attribute: a.attribute, op: "in", value: [...chosen] } : null,
                 chosen.size ? `${chosen.size} selected` : "");
    });
    lab.dataset.text = o.toLowerCase();
    list.appendChild(lab);
  }
  $("opt-search").addEventListener("input", (e) => {
    const q = e.target.value.trim().toLowerCase();
    for (const lab of list.children) lab.hidden = q && !lab.dataset.text.includes(q);
  });
}

$("add-filter").addEventListener("click", () => {
  if (!pending) return;
  S.filters.push(pending);
  renderFilters();
  renderValueArea();
  onFiltersChanged();
});

$("clear-filters").addEventListener("click", () => { S.filters = []; renderFilters(); onFiltersChanged(); });

function renderFilters() {
  const box = $("filter-chips");
  box.innerHTML = "";
  if (!S.filters.length) {
    box.innerHTML = `<span class="muted">None yet. The segment is all respondents.</span>`;
  }
  S.filters.forEach((f, i) => {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.innerHTML = `<span class="txt"></span><button type="button" aria-label="Remove filter">×</button>`;
    chip.querySelector(".txt").textContent = describeFilter(f);
    chip.title = describeFilter(f);
    chip.querySelector("button").addEventListener("click", () => { S.filters.splice(i, 1); renderFilters(); onFiltersChanged(); });
    box.appendChild(chip);
  });
  $("clear-row").hidden = S.filters.length === 0;
  $("m-filters").textContent = S.filters.length;
}

function onFiltersChanged() {
  clearTimeout(S.previewTimer);
  S.previewTimer = setTimeout(refreshPreview, 150);
  refreshBriefState();
}

// ───────────────────────── segment preview ─────────────────────────
async function refreshPreview() {
  if (!S.ds) return;
  const seq = ++S.previewSeq;
  try {
    const p = await postJson("/api/segment-builder/preview", { dataset_id: S.ds.dataset_id, filters: S.filters });
    if (seq !== S.previewSeq) return;       // a newer request is in flight
    S.size = p.size;
    $("m-size").textContent = p.size.toLocaleString();
    $("m-share").textContent = `${(p.share * 100).toFixed(1)}%`;
    const w = $("seg-warning");
    if (p.warning) setNotice(w, p.warning.level, p.warning.message); else w.hidden = true;

    const table = $("preview-table");
    table.innerHTML = "";
    $("preview-wrap").hidden = $("preview-caption").hidden = p.rows.length === 0;
    if (p.rows.length) {
      const head = table.createTHead().insertRow();
      for (const c of p.columns) { const th = document.createElement("th"); th.textContent = c; head.appendChild(th); }
      const body = table.createTBody();
      for (const r of p.rows) {
        const tr = body.insertRow();
        for (const c of p.columns) tr.insertCell().textContent = r[c] ?? "";
      }
      $("preview-caption").textContent = `First ${p.rows.length} of ${p.size.toLocaleString()} respondents.`;
    }
    refreshBriefState();
  } catch (err) {
    if (seq !== S.previewSeq) return;
    setNotice($("seg-warning"), "error", err.message);
  }
}

// ───────────────────────── 3. brief ─────────────────────────
function fillAgents() {
  const sel = $("agent-sel");
  for (const [id, label] of Object.entries(S.meta.agents)) sel.add(new Option(label, id));
  $("custom-text").maxLength = S.meta.max_custom_chars;
  updateCustom();
}

function updateCustom() {
  const custom = $("agent-sel").value === "custom";
  $("custom-text").disabled = !custom;
  $("custom-count").textContent = custom ? `${$("custom-text").value.length} / ${S.meta.max_custom_chars}` : "";
}

const briefInputs = () => ({
  dataset_id: S.ds && S.ds.dataset_id,
  filters: S.filters,
  segment_name: $("seg-name").value.trim(),
  respondent_id: $("resp-id").value.trim(),
  agent_id: $("agent-sel").value,
  custom_instructions: $("agent-sel").value === "custom" ? $("custom-text").value.trim() : "",
});
const briefKey = () => JSON.stringify(briefInputs());

for (const id of ["seg-name", "resp-id", "agent-sel", "custom-text"]) {
  $(id).addEventListener("input", () => { updateCustom(); refreshBriefState(); });
}

function resetBrief() { S.brief = null; S.result = null; $("result").hidden = true; $("send-error").hidden = true; $("send-status").hidden = true; $("progress-log").hidden = true; }

function refreshBriefState() {
  const hasData = !!S.ds;
  $("build-brief").disabled = !hasData || !S.size;
  $("brief-msg").textContent = hasData && !S.size ? "No one matches these filters." : "";

  const built = !!S.brief;
  const stale = built && S.brief.key !== briefKey();
  $("stale-warning").hidden = !stale;
  $("brief-ready").hidden = !built || stale;
  const canSend = built && !stale && !S.sending;
  unlock(["step-send"], built && !stale);
  $("confirm").disabled = !canSend;
  if (!canSend) $("confirm").checked = false;
  $("send").disabled = !(canSend && $("confirm").checked && (S.status ? S.status.ready || S.status.stub : true));
}
$("confirm").addEventListener("change", refreshBriefState);

$("build-brief").addEventListener("click", async () => {
  $("brief-error").hidden = true;
  const inputs = briefInputs();
  const key = JSON.stringify(inputs);
  $("build-brief").disabled = true;
  try {
    const r = await postJson("/api/segment-builder/brief", inputs);
    S.brief = { ...r, key };
    S.result = null;
    $("result").hidden = true; $("send-error").hidden = true; $("send-status").hidden = true; $("progress-log").hidden = true;
    $("brief-ready-text").textContent =
      `Brief ready for ${r.audit.size.toLocaleString()} respondents. The local audit below is kept in the app and not sent.`;
    $("brief-json").textContent = JSON.stringify(r.payload, null, 2);
    const ul = $("audit-list");
    ul.innerHTML = "";
    const lines = r.audit.filters_applied.length ? r.audit.filters_applied : ["No filters: all respondents."];
    for (const l of lines) { const li = document.createElement("li"); li.textContent = l; ul.appendChild(li); }
  } catch (err) {
    showErr($("brief-error"), err.message);
  } finally {
    refreshBriefState();
  }
});

$("dl-brief").addEventListener("click", () => {
  if (!S.brief) return;
  downloadText(`${slugify(S.brief.audit.segment_name, "segment")}_brief.json`, JSON.stringify(S.brief.payload, null, 2), "application/json");
});

// ───────────────────────── 4. send ─────────────────────────
$("send").addEventListener("click", async () => {
  if (!S.brief) return;
  S.sending = true;
  refreshBriefState();
  $("send-error").hidden = true;
  $("result").hidden = true;
  const status = $("send-status"), log = $("progress-log");
  status.hidden = false; status.innerHTML = `<span class="dot"></span> Sending brief to the workflow…`;
  log.hidden = false; log.innerHTML = "";
  const t0 = Date.now();
  try {
    const { job_id } = await postJson("/api/segment-builder/send", { brief_id: S.brief.brief_id });
    const job = await pollJob(job_id, {
      every: 2000,
      onUpdate: (j) => {
        const msgs = j.progress || [];
        log.innerHTML = "";
        for (const m of msgs) { const li = document.createElement("li"); li.textContent = m; log.appendChild(li); }
        log.scrollTop = log.scrollHeight;
        if (j.status !== "done" && j.status !== "error") {
          status.innerHTML = `<span class="dot"></span> Working… ${Math.round((Date.now() - t0) / 1000)}s`;
        }
      },
    });
    status.textContent = "Email ready.";
    showResult(job.result);
  } catch (err) {
    status.hidden = true;
    showErr($("send-error"), err.lostConnection ? `Lost connection to the server: ${err.message}` : err.message);
  } finally {
    S.sending = false;
    refreshBriefState();
  }
});

function showResult(r) {
  S.result = r;
  $("result").hidden = false;
  $("result-text").textContent =
    `Job ${r.job_id} complete. Saved to ${r.run_folder}  ·  Agent: ${S.meta.agents[r.agent_id] || r.agent_id}  ·  Estimated cost: $${Number(r.estimated_cost_usd || 0).toFixed(4)}`;
  renderEmail($("email-out"), r);
  $("result").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderEmail(root, r) {
  root.innerHTML = "";
  if (r.format === "text") {
    const pre = document.createElement("pre");
    pre.className = "plain";
    pre.textContent = r.content;
    root.appendChild(pre);
    return;
  }
  for (const [key, value] of Object.entries(r.content)) {
    const h = document.createElement("h4");
    h.textContent = titleCase(key);
    root.appendChild(h);
    if (Array.isArray(value)) {
      const ul = document.createElement("ul");
      for (const v of value) {
        const li = document.createElement("li");
        li.textContent = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v);
        ul.appendChild(li);
      }
      root.appendChild(ul);
    } else if (value && typeof value === "object") {
      const dl = document.createElement("dl");
      for (const [k, v] of Object.entries(value)) {
        const dt = document.createElement("dt"); dt.textContent = titleCase(k);
        const dd = document.createElement("dd"); dd.textContent = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v);
        dl.append(dt, dd);
      }
      root.appendChild(dl);
    } else {
      const p = document.createElement("p");
      p.textContent = String(value);
      root.appendChild(p);
    }
  }
}

$("dl-email").addEventListener("click", () => {
  if (S.result) downloadText(`email_${S.result.job_id || "run"}.md`, S.result.markdown, "text/markdown");
});

// ───────────────────────── boot ─────────────────────────
(async function boot() {
  S.status = await showPageStatus("segment_builder");
  showConfigBanner(S.status);
  try {
    S.meta = await fetchJson("/api/segment-builder/meta");
    fillAgents();
  } catch (err) {
    showErr($("upload-error"), `Could not load settings: ${err.message}`);
  }
  renderFilters();
  refreshBriefState();
})();
