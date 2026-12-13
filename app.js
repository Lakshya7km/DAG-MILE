const API_BASE = window.DAG_MILE_API || (window.location.protocol.startsWith("http") ? window.location.origin : "http://127.0.0.1:8000");

const state = {
  sessionId: null,
  pendingFiles: [],
  uploadedFiles: [],
  lastMergedFile: null,
  relationships: [],
  resolutions: {},
  currentPreprocessFile: null,
  suggestions: null,
};

function $(sel) { return document.querySelector(sel); }
function $all(sel) { return Array.from(document.querySelectorAll(sel)); }
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, ch => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[ch]);
}

async function api(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, options);
  if (!res.ok) {
    let msg = res.statusText;
    let detailObj = null;
    try {
      const j = await res.json();
      detailObj = j.detail;
      if (typeof j.detail === "string") msg = j.detail;
      else if (j.detail && j.detail.message) msg = j.detail.message;
    } catch (e) {}
    const err = new Error(msg);
    err.status = res.status;
    err.detail = detailObj;
    throw err;
  }
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) return res.json();
  return res;
}

function showStep(name) {
  $all(".panel").forEach(p => p.classList.add("hidden"));
  $(`#panel-${name}`).classList.remove("hidden");
  $all(".step").forEach(s => {
    s.classList.toggle("active", s.dataset.step === name);
  });
}

$all("[data-back]").forEach(btn => {
  btn.addEventListener("click", () => showStep(btn.dataset.back));
});

const dropzone = $("#dropzone");
const fileInput = $("#fileInput");

dropzone.addEventListener("click", () => fileInput.click());
dropzone.addEventListener("keydown", e => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    fileInput.click();
  }
});
dropzone.addEventListener("dragover", e => { e.preventDefault(); dropzone.classList.add("dragover"); });
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone.addEventListener("drop", e => {
  e.preventDefault();
  dropzone.classList.remove("dragover");
  addPendingFiles(e.dataTransfer.files);
});
fileInput.addEventListener("change", () => {
  addPendingFiles(fileInput.files);
  fileInput.value = "";
});

function addPendingFiles(fileList) {
  const allowed = [".csv", ".tsv", ".xlsx", ".xls", ".xlsm", ".xlsb", ".json", ".ods"];

  for (const f of fileList) {
    const name = f.name.toLowerCase();
    if (name.startsWith("~$")) continue;
    if (allowed.some(ext => name.endsWith(ext))) {
      state.pendingFiles.push(f);
    }
  }

  renderPendingFiles();
}

function renderPendingFiles() {
  const ul = $("#pendingFiles");
  ul.innerHTML = "";
  state.pendingFiles.forEach((f, i) => {
    const li = document.createElement("li");
    li.innerHTML = `<span>${escapeHtml(f.name)}</span>`;
    const rm = document.createElement("button");
    rm.textContent = "✕";
    rm.addEventListener("click", () => {
      state.pendingFiles.splice(i, 1);
      renderPendingFiles();
    });
    li.appendChild(rm);
    ul.appendChild(li);
  });
  $("#analyzeBtn").disabled = state.pendingFiles.length === 0;
}

$("#analyzeBtn").addEventListener("click", async () => {
  const btn = $("#analyzeBtn");
  btn.disabled = true;
  btn.textContent = "Uploading…";
  try {
    const form = new FormData();
    if (state.sessionId) form.append("session_id", state.sessionId);
    state.pendingFiles.forEach(f => form.append("files", f));

    const uploadRes = await api("/api/upload", { method: "POST", body: form });
    state.sessionId = uploadRes.session_id;
    state.uploadedFiles = state.uploadedFiles.concat(uploadRes.files);
    state.pendingFiles = [];
    renderPendingFiles();

    if (uploadRes.errors && uploadRes.errors.length) {
      alert("Some files could not be read:\n" + uploadRes.errors.map(e => `${e.filename}: ${e.error}`).join("\n"));
    }

    await runAnalysis();
    showStep("analysis");
  } catch (err) {
    alert("Upload failed: " + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Analyze →";
  }
});

async function runAnalysis() {
  const data = await api(`/api/analyze/${state.sessionId}`);
  state.relationships = data.relationships;
  state.profiles = data.profiles;

  $("#fileCount").textContent = Object.keys(data.profiles).length;
  const tbody = $("#fileTable tbody");
  tbody.innerHTML = "";
  for (const [fname, p] of Object.entries(data.profiles)) {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="mono-cell">${escapeHtml(fname)}</td>
      <td class="mono-cell">${p.n_rows.toLocaleString()} × ${p.n_cols}</td>
      <td>${p.missing_cells_pct}%</td>
      <td>${p.duplicate_rows} (${p.duplicate_pct}%)</td>
    `;
    tbody.appendChild(tr);
  }
}

$("#toSchemaBtn").addEventListener("click", () => {
  renderConflicts();
  populateMergeSelectors();
  showStep("schema");
});

$("#runAiHarmonizeBtn")?.addEventListener("click", runAiHarmonizer);

async function runAiHarmonizer() {
  const btn = $("#runAiHarmonizeBtn");
  const resBox = $("#aiHarmonizeResults");
  btn.disabled = true;
  btn.textContent = "Analyzing with AI…";
  resBox.classList.add("hidden");
  resBox.innerHTML = "";

  try {
    const data = await api(`/api/llm/harmonize-schema/${state.sessionId}`, {
      method: "POST"
    });

    if (!data.configured) {
      alert("Groq LLM is not configured yet. Add GROQ_API_KEY in your .env file to enable this free-tier AI feature!");
      return;
    }

    if (data.error) {
      alert("AI Harmonizer notice: " + data.error);
      return;
    }

    renderAiMatches(data);
  } catch (err) {
    alert("AI Matcher failed: " + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "✨ Run AI Matcher";
  }
}

function renderAiMatches(data) {
  const resBox = $("#aiHarmonizeResults");
  resBox.innerHTML = "";
  resBox.classList.remove("hidden");

  if (!data.matches || data.matches.length === 0) {
    resBox.innerHTML = `<div class="empty-state">✓ AI found no ambiguous column synonyms across datasets.</div>`;
    return;
  }

  const header = document.createElement("div");
  header.className = "schema-summary";
  header.textContent = `✨ AI identified ${data.matches.length} semantic column mapping${data.matches.length > 1 ? "s" : ""}${data.domain_detected ? ` (Domain: ${data.domain_detected})` : ""} — select which mappings to approve:`;
  resBox.appendChild(header);

  data.matches.forEach((m, idx) => {
    const card = document.createElement("div");
    card.className = "ai-match-card";
    const confPct = Math.round((m.confidence || 0.9) * 100);
    const defaultChecked = (m.confidence ?? 0.9) >= 0.75 ? "checked" : "";

    let mappingLines = "";
    for (const [fname, col] of Object.entries(m.columns_by_file || {})) {
      mappingLines += `<div><strong>${escapeHtml(fname)}</strong> → <code>${escapeHtml(col)}</code></div>`;
    }

    card.innerHTML = `
      <div class="ai-match-header">
        <label style="display:flex;align-items:center;gap:8px;cursor:pointer;">
          <input type="checkbox" class="ai-match-checkbox" data-match-idx="${idx}" ${defaultChecked}>
          <span class="ai-match-title">Canonical: <code>${escapeHtml(m.canonical_name)}</code></span>
        </label>
        <span class="ai-match-conf">${confPct}% match</span>
      </div>
      <div class="ai-match-reason">${escapeHtml(m.reason || "Semantic synonym identified across files.")}</div>
      <div class="ai-match-mapping">${mappingLines}</div>
    `;
    resBox.appendChild(card);
  });

  const actionsBar = document.createElement("div");
  actionsBar.className = "ai-actions-bar";
  actionsBar.innerHTML = `
    <button class="btn primary" id="applyAllAiRenamesBtn">✓ Apply Selected Standardized Names</button>
    <span class="muted">Only checked mappings are applied (Human-in-the-Loop approval).</span>
  `;
  resBox.appendChild(actionsBar);

  $("#applyAllAiRenamesBtn")?.addEventListener("click", async () => {
    const selectedRenames = [];
    $all(".ai-match-checkbox:checked").forEach(cb => {
      const m = data.matches[Number(cb.dataset.matchIdx)];
      if (!m) return;
      for (const [fname, col] of Object.entries(m.columns_by_file || {})) {
        selectedRenames.push({
          file: fname,
          old_name: col,
          new_name: m.canonical_name,
          confidence: m.confidence ?? 0.9,
          human_approved: true,
        });
      }
    });

    if (selectedRenames.length === 0) {
      alert("Select at least one column mapping checkbox to apply.");
      return;
    }

    const applyBtn = $("#applyAllAiRenamesBtn");
    applyBtn.disabled = true;
    applyBtn.textContent = "Applying Renames…";
    try {
      await api(`/api/llm/apply-renames/${state.sessionId}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ renames: selectedRenames })
      });
      alert(`Standardized ${selectedRenames.length} approved columns to canonical names!`);
      const sessInfo = await api(`/api/session/${state.sessionId}`);
      state.uploadedFiles = sessInfo.files;
      await runAnalysis();
      populateMergeSelectors();
      renderConflicts();
      resBox.classList.add("hidden");
    } catch (err) {
      alert("Failed applying renames: " + err.message);
    } finally {
      applyBtn.disabled = false;
      applyBtn.textContent = "✓ Apply All Standardized Names";
    }
  });
}

function renderConflicts() {
  const container = $("#conflictList");
  const empty = $("#noConflicts");
  container.innerHTML = "";

  if (!state.relationships.length) {
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  const summary = document.createElement("div");
  summary.className = "schema-summary";
  summary.textContent = `${state.relationships.length} meaningful schema relationship${state.relationships.length === 1 ? "" : "s"} found`;
  container.appendChild(summary);

  state.relationships.forEach((r) => {
    const key = `${r.file_a}:${r.column_a}::${r.file_b}:${r.column_b}`;
    const card = document.createElement("div");
    const cls = r.relationship === "conflict" ? "" : r.relationship === "join_key" ? "join-key" : "same-feature";
    card.className = `conflict-card ${cls}`;

    const headlineText = r.relationship === "conflict" ? "⚠ POSSIBLE FEATURE CONFLICT"
      : r.relationship === "join_key" ? "🔗 POSSIBLE JOIN KEY"
      : "≈ POSSIBLY THE SAME FEATURE";

    card.innerHTML = `
      <div class="headline">${headlineText}</div>
      <div class="cols">${escapeHtml(r.file_a)} → ${escapeHtml(r.column_a)}  /  ${escapeHtml(r.file_b)} → ${escapeHtml(r.column_b)}${r.files_count > 2 ? ` · present in ${r.files_count} files` : ""}</div>
      <div class="note">${escapeHtml(r.note)}</div>
      <div class="confidence">Recommendation: <strong>${escapeHtml(r.recommendation)}</strong> · Confidence: ${Math.round(r.confidence * 100)}%</div>
      <div class="row-actions" data-key="${escapeHtml(key)}"></div>
    `;

    const actions = card.querySelector(".row-actions");
    if (r.relationship === "conflict") {
      addActionButton(actions, key, "keep_separate", "Keep Separate", r);
      addActionButton(actions, key, "rename_a", `Rename '${r.column_a}' in ${r.file_a}`, r);
      addActionButton(actions, key, "rename_b", `Rename '${r.column_b}' in ${r.file_b}`, r);
    } else {
      addActionButton(actions, key, "keep_separate", "Acknowledge", r);
    }
    container.appendChild(card);
  });
}

function addActionButton(container, key, decision, label, r) {
  const btn = document.createElement("button");
  btn.textContent = label;
  btn.addEventListener("click", async () => {
    let newName = null;
    if (decision.startsWith("rename")) {
      const current = decision === "rename_a" ? r.column_a : r.column_b;
      newName = prompt(`New name for '${current}':`, `${current}_${decision === "rename_a" ? r.file_a.split(".")[0] : r.file_b.split(".")[0]}`);
      if (!newName) return;
    }
    try {
      await api(`/api/resolve-conflict/${state.sessionId}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          file_a: r.file_a, column_a: r.column_a,
          file_b: r.file_b, column_b: r.column_b,
          decision, new_name: newName,
        }),
      });
      container.querySelectorAll("button").forEach(b => b.classList.remove("chosen"));
      btn.classList.add("chosen");
      if (newName) refreshFileColumnsAfterRename();
    } catch (err) {
      alert("Could not apply: " + err.message);
    }
  });
  container.appendChild(btn);
}

async function refreshFileColumnsAfterRename() {
  const sessInfo = await api(`/api/session/${state.sessionId}`);
  state.uploadedFiles = sessInfo.files;
  populateMergeSelectors();
  await runAnalysis();
}

function populateMergeSelectors() {
  const fileNames = state.uploadedFiles.map(f => f.filename);
  fillSelect($("#mergeFileA"), fileNames);
  fillSelect($("#mergeFileB"), fileNames.length > 1 ? [fileNames[1], ...fileNames.filter((_, i) => i !== 1)] : fileNames);
  updateMergeColumnOptions();
}

function fillSelect(select, options) {
  select.innerHTML = "";
  options.forEach(o => {
    const opt = document.createElement("option");
    opt.value = o; opt.textContent = o;
    select.appendChild(opt);
  });
}

function updateMergeColumnOptions() {
  const fa = state.uploadedFiles.find(f => f.filename === $("#mergeFileA").value);
  const fb = state.uploadedFiles.find(f => f.filename === $("#mergeFileB").value);
  fillSelect($("#mergeColA"), fa ? fa.columns : []);
  fillSelect($("#mergeColB"), fb ? fb.columns : []);
}
$("#mergeFileA").addEventListener("change", updateMergeColumnOptions);
$("#mergeFileB").addEventListener("change", updateMergeColumnOptions);
$("#mergeOp").addEventListener("change", () => {
  $("#joinKeysRow").classList.toggle("hidden", $("#mergeOp").value !== "join");
});

async function executeMerge(body) {
  const status = $("#mergeStatus");
  const conflictBox = $("#unitConflictBox");
  status.textContent = "Merging…";
  try {
    const res = await api(`/api/merge/${state.sessionId}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    conflictBox.classList.add("hidden");
    conflictBox.innerHTML = "";
    state.uploadedFiles.push(res.new_file);
    state.lastMergedFile = res.new_file.filename;
    const previewMergedBtn = $("#previewMergedBtn");
    previewMergedBtn.classList.remove("hidden");
    const downloadMergedBtn = $("#downloadMergedBtn");
    downloadMergedBtn.classList.remove("hidden");
    downloadMergedBtn.title = `Download ${res.new_file.filename} before preprocessing`;
    status.textContent = `✓ Created ${res.new_file.filename} (${res.new_file.rows} rows × ${res.new_file.cols} cols)`;
    populateMergeSelectors();
    await runAnalysis();
  } catch (err) {
    status.textContent = "";
    if (err.status === 409 && err.detail && err.detail.unit_conflicts) {
      renderUnitConflicts(body, err.detail.unit_conflicts);
    } else {
      alert("Merge failed: " + err.message);
    }
  }
}

function renderUnitConflicts(baseBody, conflicts) {
  const box = $("#unitConflictBox");
  box.classList.remove("hidden");
  box.innerHTML = `<strong>⚠ Measurement Unit Mismatch Detected</strong><p class="muted" style="margin:4px 0 10px;">Choose a valid action for each conflicting column before merging:</p>`;

  conflicts.forEach(c => {
    const row = document.createElement("div");
    row.className = "unit-conflict-row";
    const opts = c.available_actions.map(a => `<option value="${escapeHtml(a.action)}">${escapeHtml(a.label)}</option>`).join("");
    row.innerHTML = `
      <div class="unit-conflict-description">
        <strong>${escapeHtml(c.base_name)}</strong>: <code>${escapeHtml(c.col_a)}</code> (${escapeHtml(c.unit_a)}) vs <code>${escapeHtml(c.col_b)}</code> (${escapeHtml(c.unit_b)})
        ${!c.convertible ? `<span class="muted"> — non-convertible units</span>` : ""}
      </div>
      <select class="unit-resolution-select" data-base-key="${escapeHtml(c.base_key)}">
        ${opts}
      </select>
    `;
    box.appendChild(row);
  });

  const confirmBtn = document.createElement("button");
  confirmBtn.className = "btn primary";
  confirmBtn.textContent = "✓ Confirm Unit Choices & Merge";
  confirmBtn.addEventListener("click", () => {
    const unitResolutions = {};
    box.querySelectorAll(".unit-resolution-select").forEach(sel => {
      unitResolutions[sel.dataset.baseKey] = sel.value;
    });
    executeMerge({ ...baseBody, unit_resolutions: unitResolutions });
  });
  box.appendChild(confirmBtn);
}

$("#mergeBtn").addEventListener("click", async () => {
  const op = $("#mergeOp").value;
  const fileA = $("#mergeFileA").value;
  const fileB = $("#mergeFileB").value;
  const newName = $("#mergeName").value.trim() || `merged_${Date.now()}.csv`;
  if (fileA === fileB) { alert("Choose two different files."); return; }

  const body = { operation: op, file_a: fileA, file_b: fileB, new_name: newName };
  if (op === "join") {
    body.column_a = $("#mergeColA").value;
    body.column_b = $("#mergeColB").value;
    body.how = $("#mergeHow").value;
  }
  await executeMerge(body);
});

$("#downloadMergedBtn").addEventListener("click", () => {
  if (!state.lastMergedFile) return;
  window.open(`${API_BASE}/api/download-merged/${state.sessionId}/${encodeURIComponent(state.lastMergedFile)}`, "_blank");
});

$("#previewMergedBtn").addEventListener("click", async () => {
  if (!state.lastMergedFile) return;
  const preview = $("#csvPreview");
  preview.classList.remove("hidden");
  preview.textContent = "Loading preview…";
  try {
    const filename = encodeURIComponent(state.lastMergedFile);
    const result = await api(`/api/preview/${state.sessionId}/${filename}?limit=100`);
    const heading = document.createElement("div");
    heading.className = "csv-preview-heading";
    const title = document.createElement("strong");
    title.textContent = `${result.filename} — first ${result.preview_rows} of ${result.total_rows} rows`;
    const close = document.createElement("button");
    close.className = "btn ghost";
    close.type = "button";
    close.textContent = "Close preview";
    close.addEventListener("click", () => preview.classList.add("hidden"));
    heading.append(title, close);

    const wrap = document.createElement("div");
    wrap.className = "csv-preview-table-wrap";
    const table = document.createElement("table");
    const thead = table.createTHead().insertRow();
    result.columns.forEach(column => {
      const th = document.createElement("th");
      th.textContent = column;
      thead.appendChild(th);
    });
    const tbody = table.createTBody();
    result.rows.forEach(record => {
      const tr = tbody.insertRow();
      result.columns.forEach(column => {
        const td = tr.insertCell();
        td.textContent = record[column] == null ? "—" : String(record[column]);
      });
    });
    wrap.appendChild(table);
    preview.replaceChildren(heading, wrap);
  } catch (err) {
    preview.textContent = `Preview failed: ${err.message}`;
  }
});

$("#toPreprocessBtn").addEventListener("click", async () => {
  fillSelect($("#preprocessFileSelect"), state.uploadedFiles.map(f => f.filename));
  if (state.lastMergedFile && state.uploadedFiles.some(f => f.filename === state.lastMergedFile)) {
    $("#preprocessFileSelect").value = state.lastMergedFile;
  }
  state.currentPreprocessFile = $("#preprocessFileSelect").value;
  await loadSuggestions();
  showStep("preprocess");
});

$("#preprocessFileSelect").addEventListener("change", async () => {
  state.currentPreprocessFile = $("#preprocessFileSelect").value;
  await loadSuggestions();
});

async function loadSuggestions() {
  if (!state.currentPreprocessFile) return;
  const data = await api(`/api/preprocess-suggestions/${state.sessionId}/${encodeURIComponent(state.currentPreprocessFile)}`);
  state.suggestions = data;
  renderQualitySummary(data);
  renderSuggestTable(data);
  $("#dupCount").textContent = data.duplicate_rows;
  $("#dropDupCheckbox").checked = data.duplicate_rows > 0;
}

function renderQualitySummary(data) {
  const box = $("#qualitySummary");
  box.innerHTML = `
    <div class="metric"><span class="value">${data.n_rows.toLocaleString()}</span><span class="label">ROWS</span></div>
    <div class="metric"><span class="value">${data.duplicate_pct}%</span><span class="label">DUPLICATE ROWS</span></div>
    <div class="metric"><span class="value">${data.outlier_rows_estimate}</span><span class="label">POTENTIAL OUTLIERS</span></div>
  `;
}

const MISSING_OPTIONS = {
  numeric: ["none", "median", "mean", "constant", "drop_rows"],
  mixed_numeric: ["none", "constant", "drop_rows"],
  categorical: ["none", "most_frequent", "constant", "drop_rows"],
  boolean: ["none", "most_frequent", "constant", "drop_rows"],
  identifier: ["none", "drop_rows"],
  text: ["none", "drop_rows"],
  datetime: ["none", "drop_rows"],
};
const MIXED_NUMERIC_APPROVED_MISSING_OPTIONS = ["none", "median", "mean", "constant", "drop_rows"];
const ENCODE_OPTIONS = ["none", "onehot", "label"];
const SCALE_OPTIONS = ["none", "standard", "minmax"];
const OUTLIER_OPTIONS = ["none", "keep", "winsorize", "remove"];

function setSelectOptions(sel, options, selected) {
  const target = options.includes(selected) ? selected : options[0];
  sel.innerHTML = options.map(o => `<option value="${o}" ${o === target ? "selected" : ""}>${o}</option>`).join("");
}

function renderSuggestTable(data) {
  const tbody = $("#suggestTable tbody");
  tbody.innerHTML = "";
  data.columns.forEach(col => {
    const tr = document.createElement("tr");
    tr.dataset.column = col.column;
    tr.dataset.type = col.feature_type;

    const missingCell = col.missing_count > 0
      ? `${col.missing_count} (${col.missing_pct}%)` : "—";
    const outlierCell = col.outlier_count !== undefined
      ? (col.outlier_count > 0 ? `${col.outlier_count} (${col.outlier_pct}%)` : "—")
      : "—";
    const numberWordCount = Number(col.number_word_count || 0);
    const numberWordPreview = (col.number_word_preview || []).slice(0, 5);

    const previewHtml = numberWordCount > 0
      ? `
        <div style="font-size:12px;margin-top:6px;">
          ${numberWordPreview.map(item => `
            <div>
              ${escapeHtml(item.original)}
              →
              <strong>${escapeHtml(item.converted)}</strong>
            </div>
          `).join("")}
        </div>
      `
      : "";

    const approvalLabel = numberWordCount > 0
      ? `Approve number conversion (${numberWordCount})`
      : "Approve numeric coercion (non-numeric → NaN)";

    const numberWordControl = `
      <div style="margin-top:8px;">
        <label style="display:flex;align-items:center;gap:6px;cursor:pointer;">
          <input
            type="checkbox"
            data-field="normalize_number_words"
          >
          <strong>${approvalLabel}</strong>
        </label>
        ${previewHtml}
      </div>
    `;

    const reviewCell = col.feature_type === "mixed_numeric"
      ? `
        <span class="review-flag"
          title="${escapeHtml(col.note || "Review values before changing this column type.")}">
          Needs review
        </span>
        ${numberWordControl}
      `
      : col.feature_type === "identifier"
        ? `<span class="review-note" title="${escapeHtml(col.note || "Scaling and encoding are disabled by default.")}">Protected</span>`
        : "—";

    const isNumericOrMixed = col.feature_type === "numeric" || col.feature_type === "mixed_numeric";
    const outlierControl = col.feature_type === "numeric"
      ? selectHtml("outlier", OUTLIER_OPTIONS, col.outlier_action || "none")
      : col.feature_type === "mixed_numeric"
        ? selectHtml("outlier", OUTLIER_OPTIONS, "none", true)
        : "—";
    const scaleControl = col.feature_type === "numeric"
      ? selectHtml("scale", SCALE_OPTIONS, col.scale || "none")
      : col.feature_type === "mixed_numeric"
        ? selectHtml("scale", SCALE_OPTIONS, "none", true)
        : "—";

    tr.innerHTML = `
      <td class="mono-cell">${escapeHtml(col.column)}</td>
      <td class="mono-cell">${escapeHtml(col.feature_type)}</td>
      <td>${reviewCell}</td>
      <td>${missingCell}</td>
      <td>${selectHtml("missing", MISSING_OPTIONS[col.feature_type] || ["none"], col.missing_strategy || "none")}</td>
      <td>${outlierCell}</td>
      <td>${outlierControl}</td>
      <td>${col.feature_type === "categorical" || col.feature_type === "boolean" ? selectHtml("encode", ENCODE_OPTIONS, col.encode || "none") : "—"}</td>
      <td>${scaleControl}</td>
    `;

    if (col.feature_type === "mixed_numeric" && isNumericOrMixed) {
      const cb = tr.querySelector('input[data-field="normalize_number_words"]');
      const missingSel = tr.querySelector('select[data-field="missing"]');
      const outlierSel = tr.querySelector('select[data-field="outlier"]');
      const scaleSel = tr.querySelector('select[data-field="scale"]');

      cb?.addEventListener("change", () => {
        const approved = cb.checked;
        const currentMissing = missingSel.value;
        if (approved) {
          const nextDefault = currentMissing === "none" && col.missing_count > 0 ? "median" : currentMissing;
          setSelectOptions(missingSel, MIXED_NUMERIC_APPROVED_MISSING_OPTIONS, nextDefault);
          outlierSel.disabled = false;
          scaleSel.disabled = false;
        } else {
          setSelectOptions(missingSel, MISSING_OPTIONS.mixed_numeric, currentMissing);
          outlierSel.value = "none";
          outlierSel.disabled = true;
          scaleSel.value = "none";
          scaleSel.disabled = true;
        }
      });
    }

    tbody.appendChild(tr);
  });
}

function selectHtml(name, options, selected, disabled = false) {
  const opts = options.map(o => `<option value="${o}" ${o === selected ? "selected" : ""}>${o}</option>`).join("");
  return `<select data-field="${name}" ${disabled ? "disabled" : ""}>${opts}</select>`;
}

$("#applyBtn").addEventListener("click", async () => {
  const btn = $("#applyBtn");
  btn.disabled = true;
  btn.textContent = "Applying…";
  try {
    const columns = {};
    $all("#suggestTable tbody tr").forEach(tr => {
      const col = tr.dataset.column;
      const cfg = {};
      tr.querySelectorAll("select[data-field]").forEach(sel => {
        if (sel.disabled) return;
        const field = sel.dataset.field;
        const val = sel.value;
        if (field === "missing") cfg.missing_strategy = val;
        if (field === "outlier") cfg.outlier_action = val;
        if (field === "encode") cfg.encode = val;
        if (field === "scale") cfg.scale = val;
      });
      const normalizeCheckbox = tr.querySelector(
        'input[data-field="normalize_number_words"]'
      );

      if (normalizeCheckbox?.checked) {
        cfg.normalize_number_words = true;
      }
      columns[col] = cfg;
    });

    const body = { drop_duplicates: $("#dropDupCheckbox").checked, columns };
    await api(`/api/preprocess/${state.sessionId}/${encodeURIComponent(state.currentPreprocessFile)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });

    await loadFinalPanel();
    showStep("final");
  } catch (err) {
    alert("Preprocessing failed: " + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Apply →";
  }
});

async function loadFinalPanel() {
  const sessionData = await api(`/api/session/${state.sessionId}`);
  fillSelect($("#finalFileSelect"), sessionData.files.map(f => f.filename));
  $("#finalFileSelect").value = state.currentPreprocessFile;

  const logBox = $("#transformLog");
  logBox.innerHTML = "";
  for (const [fname, entries] of Object.entries(sessionData.log)) {
    const heading = document.createElement("div");
    heading.className = "file-heading";
    heading.textContent = `[${fname}]`;
    logBox.appendChild(heading);
    entries.forEach(e => {
      const line = document.createElement("div");
      line.textContent = "  " + e;
      if (e.startsWith("⚠")) line.classList.add("log-line-warn");
      logBox.appendChild(line);
    });
  }
}

$("#downloadDataBtn").addEventListener("click", () => {
  const fname = $("#finalFileSelect").value;
  window.open(`${API_BASE}/api/download/${state.sessionId}/${encodeURIComponent(fname)}`, "_blank");
});

$("#downloadLogBtn").addEventListener("click", () => {
  window.open(`${API_BASE}/api/download-log/${state.sessionId}`, "_blank");
});

$("#downloadAuditBtn")?.addEventListener("click", () => {
  window.open(`${API_BASE}/api/download-audit/${state.sessionId}`, "_blank");
});
