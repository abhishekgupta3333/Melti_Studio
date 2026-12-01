// Template Mailer page — pick template + saved segment, post /api/mailer/generate,
// poll the job, render the filled HTML in a sandboxed iframe.

const state = { template_id: null, segment_id: null, html: "", file: "email" };

async function loadTemplates() {
  const grid = $("template-grid");
  const { templates } = await fetchJson("/api/mailer/templates");
  grid.innerHTML = "";
  if (!templates.length) { grid.textContent = "No templates found. Add a folder under templates/."; return; }
  for (const t of templates) {
    const el = document.createElement("div");
    el.className = "template-card";
    el.dataset.id = t.id;
    el.innerHTML = `<div class="tname"></div><div class="tdesc"></div>
      <div class="tmeta"><span></span><button type="button">Preview</button></div>`;
    el.querySelector(".tname").textContent = t.name;
    el.querySelector(".tdesc").textContent = t.description || "";
    el.querySelector(".tmeta span").textContent = `${t.ai_placeholders.length} AI slots`;
    el.addEventListener("click", () => pick("template", t.id));
    el.querySelector("button").addEventListener("click", (e) => { e.stopPropagation(); openPreview(t); });
    grid.appendChild(el);
  }
}

async function loadSegments() {
  const list = $("segment-list");
  const { segments } = await fetchJson("/api/mailer/segments");
  list.innerHTML = "";
  if (!segments.length) { list.textContent = "No segments found. Add a JSON file under segments_docs/."; return; }
  for (const s of segments) {
    const el = document.createElement("div");
    el.className = "segment-card";
    el.dataset.id = s.id;
    el.innerHTML = `<div class="sname"></div><div class="sinfo"></div>`;
    el.querySelector(".sname").textContent = s.name;
    el.querySelector(".sinfo").textContent = s.info || "";
    el.addEventListener("click", () => pick("segment", s.id));
    list.appendChild(el);
  }
}

function pick(kind, id) {
  state[`${kind}_id`] = id;
  for (const el of document.querySelectorAll(`.${kind}-card`)) el.classList.toggle("selected", el.dataset.id === id);
  refreshGenerateButton();
}

function refreshGenerateButton() {
  const ready = state.template_id && state.segment_id && $("purpose").value.trim();
  $("generate").disabled = !ready;
  $("generate-note").textContent = ready ? "" : "Pick a template, a segment, and write the email purpose.";
}
$("purpose").addEventListener("input", refreshGenerateButton);

// ── preview modal ──
function openPreview(tpl) {
  $("preview-title").textContent = `${tpl.name} — sample preview`;
  $("preview-frame").src = `/api/mailer/templates/${encodeURIComponent(tpl.id)}/preview`;
  $("preview-modal").hidden = false;
}
function closePreview() { $("preview-modal").hidden = true; $("preview-frame").src = "about:blank"; }
$("preview-close").addEventListener("click", closePreview);
$("preview-modal").addEventListener("click", (e) => { if (e.target === e.currentTarget) closePreview(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePreview(); });

// ── generate ──
$("generate").addEventListener("click", startGenerate);

async function startGenerate() {
  $("step-result").hidden = false;
  $("error").hidden = true;
  $("result").hidden = true;
  $("status").innerHTML = `<span class="dot"></span> Starting job…`;
  $("generate").disabled = true;
  const t0 = Date.now();
  try {
    const { job_id } = await postJson("/api/mailer/generate", {
      template_id: state.template_id,
      segment_id: state.segment_id,
      email_purpose: $("purpose").value.trim(),
      additional_instructions: $("instructions").value.trim(),
    });
    const job = await pollJob(job_id, {
      onUpdate: (j) => {
        if (j.status === "running" || j.status === "queued") {
          const last = j.ticks && j.ticks[j.ticks.length - 1];
          $("status").innerHTML = `<span class="dot"></span> Running… t+${Math.round((Date.now() - t0) / 1000)}s (poll ${last ? last.attempt : 0})`;
        }
      },
    });
    $("status").textContent = `Done in ${Math.round((Date.now() - t0) / 1000)}s.`;
    showResult(job);
  } catch (err) {
    $("status").textContent = "";
    if (err.job && err.job.error_kind === "placeholders_missing") showError(err.message, err.job.raw_excerpt);
    else if (err.job) showError(err.message, err.job.traceback);
    else showError(err.lostConnection ? `Lost connection to the server: ${err.message}` : `Could not start job: ${err.message}`);
  } finally {
    refreshGenerateButton();
  }
}

function showResult(job) {
  $("result").hidden = false;
  const meta = [];
  if (job.saved_to) meta.push(`Saved to <code>${escapeHtml(job.saved_to)}</code>`);
  if (job.run_id) meta.push(`runId <code>${escapeHtml(job.run_id)}</code>`);
  if (job.unfilled_tokens && job.unfilled_tokens.length) {
    meta.push(`<span style="color:#8a5a2e">Note: ${job.unfilled_tokens.length} token(s) left in the HTML (person-level or system): ${job.unfilled_tokens.map(escapeHtml).join(", ")}</span>`);
  }
  $("result-meta").innerHTML = meta.join(" · ");
  state.html = job.html;
  state.file = slugify(`${state.segment_id}_${state.template_id}`, "email");
  $("result-frame").srcdoc = job.html;
  $("result").scrollIntoView({ behavior: "smooth", block: "start" });
}

$("dl-html").addEventListener("click", () => downloadText(`${state.file}.html`, state.html, "text/html"));
$("open-tab").addEventListener("click", () => {
  const url = URL.createObjectURL(new Blob([state.html], { type: "text/html;charset=utf-8" }));
  window.open(url, "_blank");
  setTimeout(() => URL.revokeObjectURL(url), 60000);
});

function showError(message, excerpt) {
  const err = $("error");
  err.hidden = false;
  let html = `<strong>Something went wrong.</strong><br>${escapeHtml(message)}`;
  if (excerpt) html += `<details><summary>Details</summary><pre>${escapeHtml(excerpt)}</pre></details>`;
  err.innerHTML = html;
}

// ── boot ──
(async function boot() {
  showPageStatus("mailer").then(showConfigBanner);
  try { await Promise.all([loadTemplates(), loadSegments()]); }
  catch (err) { showError(`Could not load templates/segments: ${err.message}`); $("step-result").hidden = false; }
  refreshGenerateButton();
})();
