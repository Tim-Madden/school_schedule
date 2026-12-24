// Pyodide runs here so the page never freezes. Files arrive as transferable ArrayBuffers and never leave the tab.
// Module worker: Pyodide 314+ refuses to run in classic workers.
import { loadPyodide } from "./pyodide/pyodide.mjs";

const PYODIDE_VERSION = "314.0.8"; // keep in sync with tools/build_site.py
// Self-hosted by tools/build_site.py: no third-party requests, so tracker blockers can't break it.
const PYODIDE_BASE = new URL("pyodide/", self.location.href).href;

let pyodide = null;
let runValidation = null;

const PY_SETUP = `
import gc, json, logging
logging.getLogger().addHandler(logging.NullHandler())  # keep rule chatter (may include IDs) out of the console

import schedule_validator
from schedule_validator import list_schemas, validate_workbook

def _sv_validate(buffer, schema, progress):
    data = bytes(buffer.to_py())
    try:
        report = validate_workbook(data, schema, progress=progress)
        return json.dumps({"report": report.to_dict(), "csv": report.to_csv(), "text": report.to_text()})
    finally:
        del data
        gc.collect()

json.dumps({"version": schedule_validator.__version__, "schemas": list_schemas()})
`;

function progress(step) {
  self.postMessage({ type: "progress", step });
}

async function sha256Hex(bytes) {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

async function fetchManifest() {
  const response = await fetch("wheels/manifest.json", { cache: "no-store" });
  if (!response.ok) throw new Error(`Could not load wheels/manifest.json (HTTP ${response.status}).`);
  const manifest = await response.json();
  if (manifest.pyodide_version !== PYODIDE_VERSION) {
    throw new Error(`Wheels were built for Pyodide ${manifest.pyodide_version}, page uses ${PYODIDE_VERSION}.`);
  }
  return manifest;
}

class WheelOutOfDateError extends Error {}

async function loadVerifiedWheels(manifest, bypassCache = false) {
  const wheels = [];
  for (const wheel of manifest.wheels) {
    const name = encodeURIComponent(wheel.file);
    const url = manifest.content_addressed
      ? `wheels/sha256/${wheel.sha256}/${name}`
      : `wheels/${name}?sha256=${encodeURIComponent(wheel.sha256)}`;
    const response = await fetch(url, { cache: bypassCache || !manifest.content_addressed ? "no-store" : "default" });
    if (!response.ok) {
      if (response.status === 404) throw new WheelOutOfDateError(`Could not download ${wheel.file} (HTTP 404).`);
      throw new Error(`Could not download ${wheel.file} (HTTP ${response.status}).`);
    }
    const bytes = new Uint8Array(await response.arrayBuffer());
    if ((await sha256Hex(bytes)) !== wheel.sha256) throw new WheelOutOfDateError(`Checksum mismatch for ${wheel.file}.`);
    wheels.push({ file: wheel.file, bytes });
  }
  return wheels;
}

async function loadWheelsWithRefresh(manifest) {
  try {
    return { manifest, wheels: await loadVerifiedWheels(manifest) };
  } catch (error) {
    if (!(error instanceof WheelOutOfDateError)) throw error;
    const refreshed = await fetchManifest();
    return { manifest: refreshed, wheels: await loadVerifiedWheels(refreshed, true) };
  }
}

async function installWheels(wheels) {
  pyodide.FS.mkdirTree("/tmp/wheels");
  const paths = [];
  for (const wheel of wheels) {
    const path = `/tmp/wheels/${wheel.file}`;
    pyodide.FS.writeFile(path, wheel.bytes);
    paths.push(`emfs:${path}`);
  }
  const micropip = pyodide.pyimport("micropip");
  try {
    await micropip.install.callKwargs(paths, { deps: false });
  } finally {
    micropip.destroy();
  }
}

async function start() {
  try {
    progress("python");
    const manifestPromise = fetchManifest();
    pyodide = await loadPyodide({ indexURL: PYODIDE_BASE });

    const { manifest, wheels } = await loadWheelsWithRefresh(await manifestPromise);
    progress("pandas");
    await pyodide.loadPackage(manifest.pyodide_packages);

    progress("validator");
    await installWheels(wheels);
    const info = JSON.parse(await pyodide.runPythonAsync(PY_SETUP));
    runValidation = pyodide.globals.get("_sv_validate");

    self.postMessage({ type: "ready", version: info.version, schemas: info.schemas });
  } catch (error) {
    self.postMessage({ type: "fatal", message: String(error && error.message ? error.message : error) });
  }
}

function validate({ id, buffer, schema }) {
  if (!runValidation) {
    self.postMessage({ type: "error", id, message: "The validator is not ready yet." });
    return;
  }
  const bytes = new Uint8Array(buffer);
  try {
    const result = runValidation(bytes, schema, (completed, total) => {
      if (completed === 0 || completed % 10 === 0 || completed === total) {
        self.postMessage({ type: "validation-progress", id, completed, total });
      }
    });
    self.postMessage({ type: "result", id, ...JSON.parse(result) });
  } catch (error) {
    self.postMessage({ type: "error", id, message: String(error && error.message ? error.message : error) });
  } finally {
    bytes.fill(0);
  }
}

self.onmessage = (event) => {
  const message = event.data || {};
  if (message.type === "validate") validate(message);
  else if (message.type === "clear" && pyodide) pyodide.runPython("import gc; gc.collect()");
};

start();
