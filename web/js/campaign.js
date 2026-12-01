
const state = {
  lists: [],
  segments: [],
  selected: new Set(),
  outputCache: {},
  running: false,
};

async function loadCampaignData() {
  const [listData, segmentData, statusData] = await Promise.all([
    fetchJson("/api/brevo/lists"),
    fetchJson("/api/mailer/segments"),
    fetchJson("/api/status"),
  ]);

  state.lists = listData.lists || [];
  state.segments = segmentData.segments || [];

  if (
    !$("brevo-template-id").value &&
    statusData.brevo_campaign?.shared_template_id
  ) {
    $("brevo-template-id").value =
      statusData.brevo_campaign.shared_template_id;
  }

  renderTargetLists();
  renderSourceLists();
  validateForm();
}


// ============================================================
// TARGET LISTS
// ============================================================

function renderTargetLists() {
  const select = $("target-list");

  select.innerHTML =
    '<option value="">Choose campaign destination list</option>';

  for (const list of state.lists) {
    const option = document.createElement("option");

    option.value = list.id;
    option.textContent = `${list.name} (${list.totalSubscribers} contacts · ID ${list.id})`;

    select.appendChild(option);
  }
}


// ============================================================
// SOURCE LISTS
// ============================================================

function makeSelect(items, valueKey, labelFn, selectedValue) {
  const select = document.createElement("select");

  for (const item of items) {
    const option = document.createElement("option");

    option.value = item[valueKey];
    option.textContent = labelFn(item);

    if (String(item[valueKey]) === String(selectedValue)) {
      option.selected = true;
    }

    select.appendChild(option);
  }

  return select;
}


function renderSourceLists() {
  const root = $("source-lists");

  root.innerHTML = "";

  if (!state.lists.length) {
    root.textContent = "No Brevo lists found.";
    return;
  }

  if (!state.segments.length) {
    root.textContent = "No saved segments found.";
    return;
  }

  for (const list of state.lists) {
    const row = document.createElement("div");

    row.className = "campaign-row";
    row.dataset.listId = list.id;

    // -----------------------------
    // LIST HEADER
    // -----------------------------

    const top = document.createElement("div");
    top.className = "campaign-row-top";

    const checkbox = document.createElement("input");

    checkbox.type = "checkbox";
    checkbox.checked = state.selected.has(Number(list.id));

    const title = document.createElement("strong");

    title.textContent =
      `${list.name} · ${list.totalSubscribers ?? "?"} contacts · ID ${list.id}`;

    top.append(checkbox, title);
    row.appendChild(top);

    // -----------------------------
    // SEGMENT AND EMAIL SELECTION
    // -----------------------------

    const mapping = document.createElement("div");

    mapping.className = "mapping-grid";
    mapping.hidden = !checkbox.checked;

    // Segment dropdown
    const segmentLabel = document.createElement("label");

    segmentLabel.textContent = "Saved segment";

    const segmentSelect = makeSelect(
      state.segments,
      "id",
      segment => segment.name,
      inferSegment(list.name)
    );

    segmentLabel.appendChild(segmentSelect);

    // Generated email dropdown
    const emailLabel = document.createElement("label");

    emailLabel.textContent = "Generated email from output folder";

    const emailSelect = document.createElement("select");

    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Choose a generated email";

    emailSelect.appendChild(placeholder);
    emailSelect.disabled = true;

    emailLabel.appendChild(emailSelect);

    mapping.append(segmentLabel, emailLabel);
    row.appendChild(mapping);

    row._segmentSelect = segmentSelect;
    row._emailSelect = emailSelect;

    // -----------------------------
    // EVENTS
    // -----------------------------

    checkbox.addEventListener("change", async () => {
      if (checkbox.checked) {
        state.selected.add(Number(list.id));
        mapping.hidden = false;

        await loadOutputFiles(
          row,
          segmentSelect.value
        );
      } else {
        state.selected.delete(Number(list.id));
        mapping.hidden = true;
      }

      validateForm();
    });

    segmentSelect.addEventListener("change", async () => {
      emailSelect.value = "";

      await loadOutputFiles(
        row,
        segmentSelect.value
      );

      validateForm();
    });

    emailSelect.addEventListener("change", validateForm);

    root.appendChild(row);

    // Load saved email options for already-selected lists.
    if (checkbox.checked) {
      loadOutputFiles(row, segmentSelect.value);
    }
  }
}


// ============================================================
// FIND MATCHING SEGMENT
// ============================================================

function inferSegment(listName) {
  const normalized = String(listName)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();

  const found = state.segments.find(segment => {
    const name = segment.name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, " ")
      .trim();

    return (
      normalized === name ||
      normalized.includes(name) ||
      name.includes(normalized)
    );
  });

  return found
    ? found.id
    : state.segments[0]?.id;
}


// ============================================================
// LOAD GENERATED EMAILS FOR A SEGMENT
// ============================================================

async function loadOutputFiles(row, segmentId) {
  const emailSelect = row._emailSelect;

  emailSelect.innerHTML = "";

  const placeholder = document.createElement("option");

  placeholder.value = "";
  placeholder.textContent = "Loading generated emails…";

  emailSelect.appendChild(placeholder);
  emailSelect.disabled = true;

  if (!segmentId) {
    placeholder.textContent = "Choose a segment first";
    return;
  }

  try {
    let files = state.outputCache[segmentId];

    if (!files) {
      const result = await fetchJson(
        `/api/brevo/output-files/${encodeURIComponent(segmentId)}`
      );

      files = result.files || [];
      state.outputCache[segmentId] = files;
    }

    emailSelect.innerHTML = "";

    const firstOption = document.createElement("option");

    firstOption.value = "";

    if (!files.length) {
      firstOption.textContent =
        "No generated HTML files found for this segment";

      emailSelect.appendChild(firstOption);
      emailSelect.disabled = true;

      validateForm();
      return;
    }

    firstOption.textContent = "Choose a generated email";

    emailSelect.appendChild(firstOption);

    for (const file of files) {
      const option = document.createElement("option");

      option.value = file.path;

      option.textContent = file.template_folder
        ? `${file.template_folder} / ${file.name}`
        : file.name;

      emailSelect.appendChild(option);
    }

    emailSelect.disabled = false;

  } catch (err) {
    emailSelect.innerHTML = "";

    const option = document.createElement("option");

    option.value = "";
    option.textContent = `Could not load emails: ${err.message}`;

    emailSelect.appendChild(option);
    emailSelect.disabled = true;
  }

  validateForm();
}


// ============================================================
// VALIDATION
// ============================================================

function validateForm() {
  const target = $("target-list").value;
  const templateId = $("brevo-template-id").value.trim();

  const selectedRows = [
    ...document.querySelectorAll(".campaign-row"),
  ].filter(row =>
    state.selected.has(Number(row.dataset.listId))
  );

  const allHaveEmails =
    selectedRows.length > 0 &&
    selectedRows.every(row =>
      row._emailSelect &&
      row._emailSelect.value
    );

  const okay =
    selectedRows.length > 0 &&
    target &&
    templateId &&
    allHaveEmails &&
    !state.running;

  $("start-campaign").disabled = !okay;

  if (state.running) {
    $("start-note").textContent =
      "Campaign is being processed.";
  } else if (!selectedRows.length) {
    $("start-note").textContent =
      "Select at least one source list.";
  } else if (!target || !templateId) {
    $("start-note").textContent =
      "Choose a campaign destination and shared Brevo template ID.";
  } else if (!allHaveEmails) {
    $("start-note").textContent =
      "Choose a generated HTML email for every selected list.";
  } else {
    $("start-note").textContent =
      "Ready to prepare the campaign.";
  }
}


// ============================================================
// REFRESH AND START
// ============================================================

for (const id of ["target-list", "brevo-template-id"]) {
  $(id).addEventListener("input", validateForm);
}

$("target-list").addEventListener("change", validateForm);

$("refresh-lists").addEventListener("click", async () => {
  $("source-lists").textContent = "Refreshing…";

  state.outputCache = {};

  try {
    await loadCampaignData();
  } catch (err) {
    $("source-lists").textContent = err.message;
  }
});

$("start-campaign").addEventListener(
  "click",
  startCampaign
);


// ============================================================
// START CAMPAIGN
// ============================================================

async function startCampaign() {
  const targetId = Number($("target-list").value);

  const rows = [
    ...document.querySelectorAll(".campaign-row"),
  ];

  const selectedLists = rows
    .filter(row =>
      state.selected.has(Number(row.dataset.listId))
    )
    .map(row => {
      const list = state.lists.find(
        item => Number(item.id) === Number(row.dataset.listId)
      );

      return {
        list_id: Number(row.dataset.listId),
        list_name: list?.name || String(row.dataset.listId),
        segment_id: row._segmentSelect.value,
        output_file: row._emailSelect.value,
      };
    });

  if (selectedLists.some(item => item.list_id === targetId)) {
    alert(
      "The campaign destination list cannot also be selected as a source list."
    );
    return;
  }

  if (selectedLists.some(item => !item.output_file)) {
    alert(
      "Choose a generated email for every selected list."
    );
    return;
  }

  state.running = true;
  validateForm();

  $("run-section").hidden = false;
  $("run-error").hidden = true;
  $("run-summary").innerHTML = "";
  $("progress-log").innerHTML = "";

  $("run-status").textContent =
    "Starting campaign preparation…";

  try {
    const { job_id } = await postJson(
      "/api/brevo/campaign",
      {
        selected_lists: selectedLists,
        target_list_id: targetId,
        brevo_template_id: Number(
          $("brevo-template-id").value
        ),
      }
    );

    const job = await pollJob(job_id, {
      onUpdate: current => {
        $("run-status").textContent =
          current.status === "running"
            ? "Processing selected lists in order…"
            : "Campaign job queued…";

        renderProgress(current.progress || []);
      },
    });

    renderProgress(job.progress || []);

    const result = job.segments || [];

    $("run-status").textContent =
      "Campaign preparation finished.";

    $("run-summary").innerHTML = `
      <p>
        <strong>${job.successful_segments}</strong> segment(s) successful ·
        <strong>${job.failed_segments}</strong> failed ·
        <strong>${job.total_contacts_verified}</strong>
        contact memberships verified in campaign list.
      </p>
    `;

    for (const segment of result) {
      const line = document.createElement("p");

      line.className =
        segment.status === "success"
          ? "status-success"
          : "status-failed";

      line.textContent =
        `${segment.list_name}: ${segment.status}` +
        (
          segment.error
            ? ` — ${segment.error}`
            : ` — ${segment.contacts_verified_in_campaign} contacts verified`
        );

      $("run-summary").appendChild(line);
    }

  } catch (err) {
    $("run-status").textContent =
      "Campaign preparation encountered an error.";

    $("run-error").hidden = false;
    $("run-error").textContent = err.message;

    if (err.job?.progress) {
      renderProgress(err.job.progress);
    }

  } finally {
    state.running = false;
    validateForm();
  }
}


// ============================================================
// PROGRESS
// ============================================================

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


// ============================================================
// INITIALIZE
// ============================================================

(async function boot() {
  await showPageStatus("mailer");

  try {
    await loadCampaignData();
  } catch (err) {
    $("source-lists").textContent =
      `Could not load campaign data: ${err.message}`;
  }
})();
