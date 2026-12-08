const CACHE_KEY = "melti-campaign-data";
const state = { lists: [], segments: [], selected: new Set(), running: false, ready: false, missing: [] };

function readCampaignCache() {
  try {
    const cached = JSON.parse(sessionStorage.getItem(CACHE_KEY) || "null");
    if (!cached || !Array.isArray(cached.lists) || !Array.isArray(cached.segments)) return null;
    return cached;
  } catch (err) {
    console.warn("Could not read cached campaign data:", err);
    return null;
  }
}

function writeCampaignCache() {
  try {
    sessionStorage.setItem(CACHE_KEY, JSON.stringify({
      lists: state.lists,
      segments: state.segments,
      ready: state.ready,
      missing: state.missing,
    }));
  } catch (err) {
    console.warn("Could not cache campaign data:", err);
  }
}

async function loadCampaignData() {
  $("list-refresh-status").textContent = state.lists.length ? "Updating lists…" : "";
  const [listData, segmentData, statusData] = await Promise.all([
    fetchJson("/api/brevo/lists"),
    fetchJson("/api/brevo/output-segments"),
    fetchJson("/api/status"),
  ]);
  state.lists = listData.lists || [];
  state.segments = segmentData.segments || [];
  state.ready = Boolean(statusData.brevo_campaign?.ready);
  state.missing = statusData.brevo_campaign?.missing || [];
  writeCampaignCache();
  renderSourceLists();
  validateForm();
  $("list-refresh-status").textContent = "";
}

function normalizeFolderName(value) {
  return String(value || "").trim().toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
}

function matchOutputSegment(listName) {
  const exactId = String(listName).trim().toLowerCase();
  const idMatches = state.segments.filter(segment =>
    String(segment.id).trim().toLowerCase() === exactId
  );
  if (idMatches.length === 1) return idMatches[0];

  const normalizedName = normalizeFolderName(listName);
  const matches = new Map(state.segments.filter(segment =>
    normalizeFolderName(segment.id) === normalizedName ||
    normalizeFolderName(segment.name) === normalizedName
  ).map(segment => [segment.id, segment]));
  return matches.size === 1 ? [...matches.values()][0] : null;
}

function renderSourceLists() {
  const root = $("source-lists");
  root.innerHTML = "";
  if (!state.lists.length) { root.textContent = "No Brevo lists found."; return; }
  for (const list of state.lists) {
    const row = document.createElement("div");
    row.className = "campaign-row";
    const matchedSegment = matchOutputSegment(list.name);
    row._segmentId = matchedSegment?.id || "";
    const top = document.createElement("div");
    top.className = "campaign-row-top";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = state.selected.has(Number(list.id));
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.selected.add(Number(list.id));
      else state.selected.delete(Number(list.id));
      mapping.hidden = !checkbox.checked;
      if (checkbox.checked) loadPreviews();
      validateForm();
    });
    const title = document.createElement("strong");
    title.textContent = `${list.name} · ${list.totalContacts ?? 0} contacts · ID ${list.id}`;
    top.append(checkbox, title);
    row.appendChild(top);

    const mapping = document.createElement("div");
    mapping.className = "mapping-grid";
    mapping.hidden = !checkbox.checked;

    const segmentLabel = document.createElement("div");
    segmentLabel.className = "matched-segment";
    segmentLabel.textContent = matchedSegment
      ? `Matched output folder: ${matchedSegment.name}`
      : `No matching output folder. Name this Brevo list to match an output folder.`;

    const htmlPreviews = document.createElement("div");
    htmlPreviews.className = "html-sections";
    row._selectedHtmlFile = "";
    mapping.append(segmentLabel, htmlPreviews);

    const loadPreviews = async () => {
      row._selectedHtmlFile = "";
      if (!row._segmentId) {
        htmlPreviews.textContent = "No matching output folder found for this Brevo list.";
      } else {
        await loadHtmlPreviews(row._segmentId, htmlPreviews, row);
      }
      validateForm();
    };
    row.appendChild(mapping);
    row.dataset.listId = list.id;
    root.appendChild(row);
    if (checkbox.checked) loadPreviews();
  }
}

function fitHtmlPreview(iframe) {
  const previewDocument = iframe.contentDocument;
  const viewport = iframe.parentElement;
  if (!previewDocument || !viewport || !previewDocument.documentElement || !previewDocument.body) return;
  const contentWidth = Math.max(
    previewDocument.documentElement.scrollWidth,
    previewDocument.body.scrollWidth,
    1,
  );
  const styleTarget = previewDocument.head || previewDocument.documentElement;
  if (styleTarget && !previewDocument.getElementById("melti-preview-scrollbar-style")) {
    const style = previewDocument.createElement("style");
    style.id = "melti-preview-scrollbar-style";
    style.textContent = `
      html, body {
        overflow-x: hidden !important;
        scrollbar-width: none !important;
        -ms-overflow-style: none !important;
      }
      html::-webkit-scrollbar, body::-webkit-scrollbar, *::-webkit-scrollbar {
        display: none !important;
        width: 0 !important;
        height: 0 !important;
      }
    `;
    styleTarget.appendChild(style);
  }
  const scale = Math.min(1, viewport.clientWidth / contentWidth);
  iframe.style.width = `${contentWidth}px`;
  iframe.style.height = `${viewport.clientHeight / scale}px`;
  iframe.style.transform = `scale(${scale})`;
  iframe.style.visibility = "visible";
}

window.addEventListener("resize", () => {
  document.querySelectorAll(".html-preview-card iframe").forEach(fitHtmlPreview);
});

async function loadHtmlPreviews(segmentId, container, row) {
  const requestId = (row._previewRequestId || 0) + 1;
  row._previewRequestId = requestId;
  container.textContent = "Loading HTML previews…";
  try {
    const data = await fetchJson(`/api/brevo/output-files/${encodeURIComponent(segmentId)}`);
    const files = data.files || data.html_files || [];
    if (requestId !== row._previewRequestId) return;
    container.innerHTML = "";
    if (!files.length) {
      container.textContent = "No HTML files found for this segment.";
      return;
    }
    const sections = new Map();
    for (const file of files) {
      const section = file.section && file.section !== "." ? file.section : "Other";
      if (!sections.has(section)) sections.set(section, []);
      sections.get(section).push(file);
    }
    for (const [section, sectionFiles] of sections) {
      const sectionElement = document.createElement("section");
      sectionElement.className = "html-preview-section";
      const heading = document.createElement("h4");
      heading.textContent = section.split(/[\\/]+/).map(part =>
        part.replace(/[_-]+/g, " ").replace(/\b\w/g, char => char.toUpperCase())
      ).join(" / ");
      const previews = document.createElement("div");
      previews.className = "html-previews";
      sectionElement.append(heading, previews);
      container.appendChild(sectionElement);
      for (const file of sectionFiles) {
        const card = document.createElement("article");
        card.className = "html-preview-card";
        if (row._selectedHtmlFile === file.relative_path) card.classList.add("selected");
        const choice = document.createElement("button");
        choice.type = "button";
        choice.className = "html-preview-choice";
        choice.textContent = file.name.replace(/\.html$/i, "");
        choice.setAttribute("aria-label", `Select ${file.name.replace(/\.html$/i, "")}`);
        choice.addEventListener("click", () => {
          row._selectedHtmlFile = file.relative_path;
          container.querySelectorAll(".html-preview-card").forEach(item => item.classList.remove("selected"));
          card.classList.add("selected");
          validateForm();
        });

        const iframe = document.createElement("iframe");
        iframe.title = `Preview: ${file.relative_path || file.name}`;
        iframe.loading = "lazy";
        iframe.setAttribute("sandbox", "allow-same-origin");
        iframe.addEventListener("load", () => fitHtmlPreview(iframe));
        const viewport = document.createElement("div");
        viewport.className = "html-preview-viewport";
        const query = new URLSearchParams({ file: file.relative_path });
        iframe.src = `/api/brevo/output-files/${encodeURIComponent(segmentId)}/preview?${query}`;
        viewport.appendChild(iframe);
        viewport.appendChild(choice);
        card.appendChild(viewport);
        previews.appendChild(card);
      }
    }
  } catch (err) {
    if (requestId === row._previewRequestId) {
      container.textContent = `Could not load HTML previews: ${err.message}`;
    }
  }
}

function validateForm() {
  const selected = state.selected.size > 0;
  const okay = state.ready && selected && !state.running &&
    [...document.querySelectorAll(".campaign-row")]
      .filter(row => state.selected.has(Number(row.dataset.listId)))
      .every(row => row._segmentId && row._selectedHtmlFile);
  $("start-campaign").disabled = !okay;
  if (!state.ready) {
    $("start-note").textContent = `Campaign configuration is incomplete in .env${state.missing.length ? `: ${state.missing.join(", ")}` : "."}`;
  } else {
    $("start-note").textContent = okay ? "Ready to start the campaign." : "Choose source lists with matching output folders and one HTML file for each.";
  }
}

$("refresh-lists").addEventListener("click", async () => {
  try {
    await loadCampaignData();
  } catch (err) {
    showLoadError(err);
  }
});

$("start-campaign").addEventListener("click", startCampaign);

async function startCampaign() {
  const rows = [...document.querySelectorAll(".campaign-row")];
  const selectedLists = rows.filter(row => state.selected.has(Number(row.dataset.listId))).map(row => {
    const list = state.lists.find(x => Number(x.id) === Number(row.dataset.listId));
    return {
      list_id: Number(row.dataset.listId),
      list_name: list?.name || String(row.dataset.listId),
      segment_id: row._segmentId,
      html_file: row._selectedHtmlFile,
    };
  });
  state.running = true;
  validateForm();
  $("run-section").hidden = false;
  $("run-error").hidden = true;
  $("run-summary").innerHTML = "";
  $("progress-log").innerHTML = "";
  $("run-status").textContent = "Starting campaign…";

  try {
    const { job_id } = await postJson("/api/brevo/campaign", {
      selected_lists: selectedLists,
    });
    const job = await pollJob(job_id, {
      onUpdate: j => {
        $("run-status").textContent = j.status === "running" ? "Processing selected lists in order…" : "Campaign job queued…";
        renderProgress(j.progress || []);
      },
    });
    renderProgress(job.progress || []);
    const result = job.segments || [];
    $("run-status").textContent = "Campaign finished.";
    $("run-summary").innerHTML = `<p><strong>${job.successful_segments}</strong> segment(s) successful · <strong>${job.failed_segments}</strong> failed · <strong>${job.total_contacts_verified}</strong> contact memberships verified in campaign list.</p>`;
    for (const segment of result) {
      const line = document.createElement("p");
      line.className = segment.status === "success" ? "status-success" : "status-failed";
      line.textContent = `${segment.list_name}: ${segment.status}${segment.error ? ` — ${segment.error}` : ` — ${segment.contacts_verified_in_campaign} contacts verified`}`;
      $("run-summary").appendChild(line);
    }
  } catch (err) {
    $("run-status").textContent = "Campaign encountered an error.";
    $("run-error").hidden = false;
    $("run-error").textContent = err.message;
    if (err.job?.progress) renderProgress(err.job.progress);
  } finally {
    state.running = false;
    validateForm();
  }
}

function renderProgress(items) {
  const root = $("progress-log");
  root.innerHTML = "";
  for (const item of items) {
    const line = document.createElement("div");
    line.className = "progress-item";
    line.textContent = item.message || "Working…";
    root.appendChild(line);
  }
}

function showLoadError(err) {
  if (state.lists.length) {
    $("list-refresh-status").textContent = `Could not refresh lists: ${err.message}`;
  } else {
    $("source-lists").textContent = `Could not load campaign data: ${err.message}`;
  }
}

(async function boot() {
  const cached = readCampaignCache();
  if (cached) {
    state.lists = cached.lists;
    state.segments = cached.segments;
    state.ready = Boolean(cached.ready);
    state.missing = cached.missing || [];
    renderSourceLists();
    validateForm();
  }
  showPageStatus("brevo_campaign");
  try { await loadCampaignData(); }
  catch (err) {
    showLoadError(err);
  }
})();
