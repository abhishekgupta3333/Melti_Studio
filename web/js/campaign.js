const state = { lists: [], segments: [], selected: new Set(), filesBySegment: new Map(), running: false };

async function loadCampaignData() {
  const [listData, segmentData, statusData] = await Promise.all([
    fetchJson("/api/brevo/lists"),
    fetchJson("/api/mailer/segments"),
    fetchJson("/api/status"),
  ]);
  state.lists = listData.lists || [];
  state.segments = segmentData.segments || [];
  if (!$("brevo-template-id").value && statusData.brevo_campaign?.shared_template_id) {
    $("brevo-template-id").value = statusData.brevo_campaign.shared_template_id;
  }
  renderTargetLists();
  renderSourceLists();
  validateForm();
}

function renderTargetLists() {
  const select = $("target-list");
  select.innerHTML = '<option value="">Choose campaign destination list</option>';
  for (const list of state.lists) {
    const option = document.createElement("option");
    option.value = list.id;
    option.textContent = `${list.name} (ID: ${list.id})`;
    select.appendChild(option);
  }
}

function makeSelect(items, valueKey, labelFn, selectedValue) {
  const select = document.createElement("select");
  for (const item of items) {
    const option = document.createElement("option");
    option.value = item[valueKey];
    option.textContent = labelFn(item);
    if (String(item[valueKey]) === String(selectedValue)) option.selected = true;
    select.appendChild(option);
  }
  return select;
}

function renderSourceLists() {
  const root = $("source-lists");
  root.innerHTML = "";
  if (!state.lists.length) { root.textContent = "No Brevo lists found."; return; }
  if (!state.segments.length) {
    root.textContent = "Add at least one saved segment before preparing a campaign.";
    return;
  }
  for (const list of state.lists) {
    const row = document.createElement("div");
    row.className = "campaign-row";
    const top = document.createElement("div");
    top.className = "campaign-row-top";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = state.selected.has(Number(list.id));
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.selected.add(Number(list.id));
      else state.selected.delete(Number(list.id));
      mapping.hidden = !checkbox.checked;
      validateForm();
    });
    const title = document.createElement("strong");
    title.textContent = `${list.name} · ${list.totalContacts ?? 0} contacts · ID ${list.id}`;
    top.append(checkbox, title);
    row.appendChild(top);

    const mapping = document.createElement("div");
    mapping.className = "mapping-grid";
    mapping.hidden = !checkbox.checked;

    const segmentLabel = document.createElement("label");
    segmentLabel.textContent = "Saved segment";
    const segmentSelect = makeSelect(state.segments, "id", s => s.name, inferSegment(list.name));
    segmentLabel.appendChild(segmentSelect);

    const htmlLabel = document.createElement("label");
    htmlLabel.textContent = "Local HTML file";
    const htmlSelect = document.createElement("select");
    htmlSelect.innerHTML = '<option value="">Loading HTML files…</option>';
    htmlSelect.disabled = true;
    htmlLabel.appendChild(htmlSelect);
    mapping.append(segmentLabel, htmlLabel);

    const loadFiles = async () => {
      await loadHtmlFiles(segmentSelect.value, htmlSelect);
      validateForm();
    };
    segmentSelect.addEventListener("change", loadFiles);
    loadFiles();
    row.appendChild(mapping);
    row.dataset.listId = list.id;
    row._segmentSelect = segmentSelect;
    row._htmlFileSelect = htmlSelect;
    root.appendChild(row);
  }
}

async function loadHtmlFiles(segmentId, select) {
  select.disabled = true;
  select.innerHTML = '<option value="">Loading HTML files…</option>';
  try {
    let files = state.filesBySegment.get(segmentId);
    if (!files) {
      const data = await fetchJson(`/api/brevo/output-files/${encodeURIComponent(segmentId)}`);
      files = data.files || data.html_files || [];
      state.filesBySegment.set(segmentId, files);
    }
    select.innerHTML = "";
    if (!files.length) {
      select.innerHTML = '<option value="">No HTML files found for this segment</option>';
      select.disabled = true;
      return;
    }
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Choose an HTML file";
    select.appendChild(placeholder);
    for (const file of files) {
      const option = document.createElement("option");
      option.value = file.relative_path;
      option.textContent = file.relative_path || file.name;
      select.appendChild(option);
    }
    select.disabled = false;
  } catch (err) {
    select.innerHTML = `<option value="">Could not load HTML files: ${err.message}</option>`;
    select.disabled = true;
  }
}

function inferSegment(listName) {
  const normalized = String(listName).toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const found = state.segments.find(s => {
    const name = s.name.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
    return normalized === name || normalized.includes(name) || name.includes(normalized);
  });
  return found ? found.id : state.segments[0]?.id;
}

function validateForm() {
  const selected = state.selected.size > 0;
  const target = $("target-list").value;
  const templateId = $("brevo-template-id").value.trim();
  const okay = selected && target && templateId && !state.running &&
    [...document.querySelectorAll(".campaign-row")]
      .filter(row => state.selected.has(Number(row.dataset.listId)))
      .every(row => row._htmlFileSelect && !row._htmlFileSelect.disabled && row._htmlFileSelect.value);
  $("start-campaign").disabled = !okay;
  $("start-note").textContent = okay ? "Ready to send the selected HTML files to the selected segment lists." : "Choose a destination list, shared Brevo template ID, source lists and one HTML file for each selected segment.";
}

for (const id of ["target-list", "brevo-template-id"]) $(id).addEventListener("input", validateForm);
$("target-list").addEventListener("change", validateForm);
$("refresh-lists").addEventListener("click", async () => {
  $("source-lists").textContent = "Refreshing…";
  try { await loadCampaignData(); } catch (err) { $("source-lists").textContent = err.message; }
});

$("start-campaign").addEventListener("click", startCampaign);

async function startCampaign() {
  const targetId = Number($("target-list").value);
  const rows = [...document.querySelectorAll(".campaign-row")];
  const selectedLists = rows.filter(row => state.selected.has(Number(row.dataset.listId))).map(row => {
    const list = state.lists.find(x => Number(x.id) === Number(row.dataset.listId));
    return {
      list_id: Number(row.dataset.listId),
      list_name: list?.name || String(row.dataset.listId),
      segment_id: row._segmentSelect.value,
      html_file: row._htmlFileSelect.value,
    };
  });
  if (selectedLists.some(x => x.list_id === targetId)) {
    alert("The campaign destination list cannot also be selected as a source list.");
    return;
  }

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
      target_list_id: targetId,
      brevo_template_id: Number($("brevo-template-id").value),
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

(async function boot() {
  await showPageStatus("mailer");
  try { await loadCampaignData(); }
  catch (err) {
    $("source-lists").textContent = `Could not load campaign data: ${err.message}`;
  }
})();
