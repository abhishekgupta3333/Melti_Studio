// MELTI Studio — helpers shared by every page.

const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

async function fetchJson(url, opts = {}) {
  const resp = await fetch(url, opts);
  if (!resp.ok) {
    let detail = "";
    try { detail = (await resp.json()).detail || ""; } catch { /* not JSON */ }
    throw new Error(detail || `${resp.status} ${resp.statusText}`);
  }
  return resp.json();
}

function postJson(url, body) {
  return fetchJson(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function downloadText(filename, text, mime = "text/plain") {
  const url = URL.createObjectURL(new Blob([text], { type: `${mime};charset=utf-8` }));
  const a = Object.assign(document.createElement("a"), { href: url, download: filename });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function slugify(s, fallback = "file") {
  return (String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 60)) || fallback;
}

/** Poll /api/jobs/{id} until it is done or errored. Resolves with the job; rejects on error. */
function pollJob(jobId, { onUpdate, every = 3000 } = {}) {
  return new Promise((resolve, reject) => {
    const tick = async () => {
      let job;
      try {
        job = await fetchJson(`/api/jobs/${encodeURIComponent(jobId)}`);
      } catch (err) {
        err.lostConnection = true;
        reject(err);
        return;
      }
      if (onUpdate) onUpdate(job);
      if (job.status === "done") resolve(job);
      else if (job.status === "error") { const e = new Error(job.error || "Job failed"); e.job = job; reject(e); }
      else setTimeout(tick, every);
    };
    tick();
  });
}

/** Fill the header pill for this page from /api/status. key: "mailer" | "segment_builder". */
async function showPageStatus(key) {
  const el = $("mode-badge");
  if (!el) return null;
  try {
    const all = await fetchJson("/api/status");
    const s = all[key];
    el.className = "pill";
    if (s.stub) { el.classList.add("stub"); el.textContent = "Stub mode (no real API calls)"; }
    else if (s.ready) { el.classList.add("ready"); el.textContent = "Connected"; }
    else { el.classList.add("off"); el.textContent = "Not configured"; }
    return s;
  } catch {
    el.textContent = "";
    return null;
  }
}

/** Banner above the page when .env values for this page are missing. */
function showConfigBanner(status) {
  const el = $("config-banner");
  if (!el || !status || status.ready || status.stub) return;
  el.hidden = false;
  el.innerHTML = `This page can't call the workflow yet. Add these to <code>.env</code> and restart: ` +
    status.missing.map((m) => `<code>${escapeHtml(m)}</code>`).join(", ") +
    `. Or set <code>STUB_MODE=true</code> to try it with fake content.`;
}
