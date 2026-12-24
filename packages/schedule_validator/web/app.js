// UI thread only: renders state and talks to worker.js. Workbook content is rendered with textContent only.
"use strict";

const MAX_BYTES = 25 * 1024 * 1024;
const MAX_ROWS_SHOWN = 200;
const ICONS = { passed: "✅", failed: "❌", warning: "⚠️", skipped: "⏭️" };
const STEP_ORDER = ["python", "pandas", "validator"];

const $ = (id) => document.getElementById(id);
const worker = new Worker("worker.js", { type: "module" });

let ready = false;
let busy = false;
let requestId = 0;
let lastResult = null;
let defaultSchema = null;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function setStatus(text) {
  $("status").textContent = text;
}

function setStep(step) {
  const current = STEP_ORDER.indexOf(step);
  if (current < 0) return;
  const progress = $("loading-progress");
  progress.value = current;
  progress.setAttribute("aria-valuetext", `Step ${current + 1} of ${STEP_ORDER.length}`);
  setStatus(`Getting things ready… Step ${current + 1} of ${STEP_ORDER.length}`);
}

function setEnabled() {
  const enabled = ready && !busy;
  $("schema").disabled = !enabled;
  $("file").disabled = !enabled;
  $("dropzone").setAttribute("aria-disabled", String(!enabled));
  $("dropzone").classList.toggle("disabled", !enabled);
  $("clear").disabled = busy || !lastResult;
  $("download-csv").disabled = busy || !lastResult;
  $("download-txt").disabled = busy || !lastResult;
}

function updateSchemaLabel() {
  const option = $("schema").selectedOptions[0];
  $("schema-label").textContent = option ? option.textContent : "";
}

function populateSchemas(schemas) {
  const select = $("schema");
  select.replaceChildren();
  for (const schema of schemas) {
    const option = el("option", schema.label);
    option.value = schema.key;
    select.appendChild(option);
    if (schema.default) defaultSchema = schema.key;
  }
  const requested = new URLSearchParams(window.location.search).get("schema");
  const keys = schemas.map((s) => s.key);
  if (requested && keys.includes(requested)) {
    select.value = requested;
  } else {
    select.value = defaultSchema || keys[0];
    if (requested) {
      const warning = $("schema-warning");
      warning.textContent = `Unknown template "${requested}" — using "${select.value}" instead.`;
      warning.hidden = false;
    }
  }
  updateSchemaLabel();
}

worker.onmessage = (event) => {
  const message = event.data;
  if (message.type === "progress") {
    setStep(message.step);
  } else if (message.type === "ready") {
    ready = true;
    $("loading-progress").hidden = true;
    setStatus("Ready — choose a workbook.");
    $("version").textContent = message.version;
    populateSchemas(message.schemas);
    setEnabled();
  } else if (message.type === "fatal") {
    $("loading-progress").hidden = true;
    setStatus(`The validator could not start: ${message.message}`);
    $("reload").hidden = false;
  } else if (message.type === "validation-progress" && message.id === requestId && busy) {
    const progress = $("checking-progress");
    progress.max = message.total;
    progress.value = message.completed;
    setStatus(`Checks completed: ${message.completed} of ${message.total}`);
  } else if (message.type === "result" && message.id === requestId) {
    busy = false;
    $("checking-progress").hidden = true;
    lastResult = message;
    renderReport(message.report);
    setStatus(message.report.ok ? "Done — the workbook passed." : "Done — the workbook has problems to fix.");
    setEnabled();
  } else if (message.type === "error" && message.id === requestId) {
    busy = false;
    $("checking-progress").hidden = true;
    setStatus(`Validation failed unexpectedly: ${message.message}`);
    setEnabled();
  }
};

worker.onerror = (event) => {
  $("loading-progress").hidden = true;
  $("checking-progress").hidden = true;
  setStatus(`The validator stopped: ${event.message || "unknown error"}`);
  $("reload").hidden = false;
};

async function handleFile(file) {
  if (!ready || busy || !file) return;
  if (!file.name.toLowerCase().endsWith(".xlsx")) {
    setStatus("Please choose an .xlsx file (Google Sheets: File → Download → Microsoft Excel).");
    return;
  }
  if (file.size > MAX_BYTES) {
    setStatus(`That file is ${(file.size / 1048576).toFixed(1)} MB; the limit is 25 MB.`);
    return;
  }
  clearResults();
  busy = true;
  setEnabled();
  const progress = $("checking-progress");
  progress.removeAttribute("value");
  progress.hidden = false;
  setStatus(`Checking ${file.name}…`);
  $("file-name").textContent = `— ${file.name}`;
  try {
    const buffer = await file.arrayBuffer();
    requestId += 1;
    worker.postMessage({ type: "validate", id: requestId, buffer, schema: $("schema").value }, [buffer]);
  } catch (error) {
    busy = false;
    progress.hidden = true;
    setStatus(`Could not read the workbook: ${error.message}`);
    setEnabled();
  }
}

function clearResults() {
  lastResult = null;
  $("results").hidden = true;
  $("banner").replaceChildren();
  $("checklist").replaceChildren();
  $("file-name").textContent = "";
  $("file").value = "";
  worker.postMessage({ type: "clear" });
  setEnabled();
}

function renderBanner(report) {
  const s = report.summary;
  const banner = $("banner");
  banner.className = `banner ${report.ok ? "ok" : "bad"}`;
  banner.replaceChildren(
    el("p", report.ok ? "✅ Workbook passed" : "❌ Workbook has errors", "headline"),
    el(
      "p",
      `${ICONS.passed} ${s.passed} passed · ${ICONS.failed} ${s.failed} failed · ${ICONS.warning} ${s.warning} ` +
        `with warnings · ${ICONS.skipped} ${s.skipped} skipped — ${s.errors} error(s), ${s.warnings} warning(s)`,
    ),
  );
}

function issueTable(issues) {
  const table = el("table", null, "issues");
  const head = table.createTHead().insertRow();
  for (const title of ["Tab", "Row", "Column", "Problem", "Value"]) head.appendChild(el("th", title));
  const body = table.createTBody();
  for (const issue of issues.slice(0, MAX_ROWS_SHOWN)) {
    const row = body.insertRow();
    row.className = issue.severity;
    for (const value of [issue.sheet, issue.excel_row, issue.column, issue.message, issue.value]) {
      row.appendChild(el("td", value ?? ""));
    }
  }
  return table;
}

function renderReport(report) {
  renderBanner(report);
  const byCheck = new Map();
  for (const issue of report.issues) {
    if (!byCheck.has(issue.check_id)) byCheck.set(issue.check_id, []);
    byCheck.get(issue.check_id).push(issue);
  }
  const container = $("checklist");
  container.replaceChildren();
  let group = null;
  let list = null;
  for (const check of report.checklist) {
    if (check.group !== group) {
      group = check.group;
      container.appendChild(el("h3", group));
      list = el("ul", null, "checks");
      container.appendChild(list);
    }
    const item = el("li", null, `check ${check.status}`);
    const issues = byCheck.get(check.check_id) || [];
    let label = `${ICONS[check.status]} ${check.title}`;
    if (check.issue_count) label += ` (${check.issue_count} issue${check.issue_count === 1 ? "" : "s"})`;
    if (check.status === "skipped" && check.skipped_reason) label += ` — ${check.skipped_reason}`;
    if (issues.length) {
      const details = el("details");
      details.open = check.status === "failed";
      details.appendChild(el("summary", label));
      details.appendChild(issueTable(issues));
      if (issues.length > MAX_ROWS_SHOWN) {
        details.appendChild(
          el("p", `Showing the first ${MAX_ROWS_SHOWN} of ${issues.length}. Download the CSV for the full list.`, "hint"),
        );
      }
      item.appendChild(details);
    } else {
      item.appendChild(el("span", label));
    }
    list.appendChild(item);
  }
  $("results").hidden = false;
}

function download(text, filename, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = el("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

function baseName() {
  return ($("file-name").textContent.replace(/^— /, "").replace(/\.xlsx$/i, "") || "workbook") + "-validation";
}

const dropzone = $("dropzone");
dropzone.addEventListener("click", () => ready && !busy && $("file").click());
dropzone.addEventListener("keydown", (event) => {
  if ((event.key === "Enter" || event.key === " ") && ready && !busy) {
    event.preventDefault();
    $("file").click();
  }
});
dropzone.addEventListener("dragover", (event) => {
  event.preventDefault();
  dropzone.classList.add("over");
});
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("over"));
dropzone.addEventListener("drop", (event) => {
  event.preventDefault();
  dropzone.classList.remove("over");
  handleFile(event.dataTransfer.files[0]);
});
$("file").addEventListener("change", (event) => handleFile(event.target.files[0]));
$("schema").addEventListener("change", () => {
  updateSchemaLabel();
  clearResults();
});
$("clear").addEventListener("click", () => {
  clearResults();
  setStatus("Cleared. Ready — choose a workbook.");
});
$("download-csv").addEventListener("click", () => lastResult && download(lastResult.csv, `${baseName()}.csv`, "text/csv"));
$("download-txt").addEventListener("click", () => lastResult && download(lastResult.text, `${baseName()}.txt`, "text/plain"));
$("reload").addEventListener("click", () => window.location.reload());
