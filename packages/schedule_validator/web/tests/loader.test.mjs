import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const app = readFileSync(new URL("../app.js", import.meta.url), "utf8");
const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
const css = readFileSync(new URL("../app.css", import.meta.url), "utf8");

test("Nunito fonts are local, licensed, and cover normal and bold weights", () => {
  const faces = [...css.matchAll(/@font-face\s*\{([^}]+)\}/g)].map((match) => match[1]);
  assert.equal(faces.length, 5);
  for (const face of faces) {
    assert.match(face, /font-family:\s*Nunito;/);
    assert.match(face, /font-weight:\s*400 700;/);
    assert.match(face, /font-display:\s*swap;/);
    assert.match(face, /unicode-range:/);
    const path = face.match(/url\("(fonts\/[^"]+\.woff2)"\)/)?.[1];
    assert.ok(path, "font must be self-hosted");
    const bytes = readFileSync(new URL(`../${path}`, import.meta.url));
    assert.equal(bytes.subarray(0, 4).toString("ascii"), "wOF2");
  }
  assert.match(readFileSync(new URL("../fonts/OFL.txt", import.meta.url), "utf8"), /SIL OPEN FONT LICENSE/);
  assert.match(css, /font-family:\s*Nunito,\s*"Segoe UI",\s*system-ui,\s*sans-serif/);
});

function createApp() {
  const elements = new Map();
  function element() {
    return {
      hidden: false,
      disabled: true,
      value: "",
      textContent: "",
      attributes: {},
      listeners: {},
      children: [],
      get selectedOptions() { return this.children.filter((child) => child.value === this.value); },
      classList: { add() {}, remove() {}, toggle() {} },
      setAttribute(name, value) { this.attributes[name] = value; },
      removeAttribute(name) { delete this.attributes[name]; },
      addEventListener(name, callback) { this.listeners[name] = callback; },
      replaceChildren(...children) { this.children = children; },
      appendChild(child) { this.children.push(child); },
    };
  }
  const document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, element());
      return elements.get(id);
    },
    createElement: element,
  };
  for (const id of ["schema", "file", "reload"]) document.getElementById(id);
  elements.get("reload").hidden = true;
  let worker;
  class Worker {
    constructor() { worker = this; }
    postMessage(message) { this.lastMessage = message; }
  }
  runInNewContext(app, { document, Worker, URLSearchParams, window: { location: { search: "" } } });
  return { elements, worker };
}

test("loader starts with a simple, accessible progress indicator", () => {
  assert.match(html, /<progress id="loading-progress"[^>]*max="3" value="0"[^>]*aria-valuetext="Step 1 of 3"/s);
  assert.match(html, /Getting things ready… Step 1 of 3/);
  assert.doesNotMatch(html, /Starting Python|Loading pandas|Installing validator/);
});

test("footer displays the selected template label, not its schema key", () => {
  assert.match(html, /Validator <span id="version">…<\/span> \| Excel Template: <span id="schema-label">…<\/span>/);
  const { elements, worker } = createApp();
  worker.onmessage({ data: {
    type: "ready", version: "0.1.0", schemas: [
      { key: "v1", label: "Ardent Arrow", default: true },
      { key: "v2", label: "Another template", default: false },
    ],
  } });
  assert.equal(elements.get("version").textContent, "0.1.0");
  assert.equal(elements.get("schema-label").textContent, "Ardent Arrow");
  const select = elements.get("schema");
  select.value = "v2";
  select.listeners.change();
  assert.equal(elements.get("schema-label").textContent, "Another template");
});

test("workbook progress shows real counts and ignores stale updates", async () => {
  const { elements, worker } = createApp();
  worker.onmessage({ data: { type: "ready", version: "1", schemas: [{ key: "test", label: "Test", default: true }] } });
  const file = { name: "test.xlsx", size: 1, arrayBuffer: async () => new ArrayBuffer(1) };
  await elements.get("file").listeners.change({ target: { files: [file] } });
  const progress = elements.get("checking-progress");
  assert.equal(progress.hidden, false);
  assert.equal(elements.get("status").textContent, "Checking test.xlsx…");
  const id = worker.lastMessage.id;
  worker.onmessage({ data: { type: "validation-progress", id: id - 1, completed: 30, total: 56 } });
  assert.equal(elements.get("status").textContent, "Checking test.xlsx…");
  worker.onmessage({ data: { type: "validation-progress", id, completed: 10, total: 56 } });
  assert.equal(progress.max, 56);
  assert.equal(progress.value, 10);
  assert.equal(elements.get("status").textContent, "Checks completed: 10 of 56");
  worker.onmessage({ data: {
    type: "result", id, report: {
      ok: true, summary: { passed: 56, failed: 0, warning: 0, skipped: 0, errors: 0, warnings: 0 },
      issues: [], checklist: [],
    },
  } });
  assert.equal(progress.hidden, true);
  assert.equal(elements.get("status").textContent, "Done — the workbook passed.");
  assert.equal(elements.get("file").disabled, false);

  await elements.get("file").listeners.change({ target: { files: [file] } });
  assert.equal(progress.hidden, false);
  const nextId = worker.lastMessage.id;
  assert.notEqual(nextId, id);
  worker.onmessage({ data: { type: "error", id: nextId, message: "problem" } });
  assert.equal(progress.hidden, true);
  assert.equal(elements.get("file").disabled, false);
});

test("file read errors stop progress and allow another attempt", async () => {
  const { elements, worker } = createApp();
  worker.onmessage({ data: { type: "ready", version: "1", schemas: [{ key: "test", label: "Test", default: true }] } });
  const file = { name: "test.xlsx", size: 1, arrayBuffer: async () => { throw new Error("read failed"); } };
  await elements.get("file").listeners.change({ target: { files: [file] } });
  assert.equal(elements.get("checking-progress").hidden, true);
  assert.match(elements.get("status").textContent, /read failed/);
  assert.equal(elements.get("file").disabled, false);
});

test("startup steps update progress and enable inputs only when ready", () => {
  const { elements, worker } = createApp();
  for (const [index, step] of ["python", "pandas", "validator"].entries()) {
    worker.onmessage({ data: { type: "progress", step, label: "Technical details" } });
    assert.equal(elements.get("loading-progress").value, index);
    assert.equal(elements.get("loading-progress").attributes["aria-valuetext"], `Step ${index + 1} of 3`);
    assert.equal(elements.get("status").textContent, `Getting things ready… Step ${index + 1} of 3`);
    assert.equal(elements.get("schema").disabled, true);
  }
  worker.onmessage({ data: { type: "ready", version: "1", schemas: [{ key: "test", label: "Test", default: true }] } });
  assert.equal(elements.get("loading-progress").hidden, true);
  assert.equal(elements.get("status").textContent, "Ready — choose a workbook.");
  assert.equal(elements.get("schema").disabled, false);
  assert.equal(elements.get("file").disabled, false);
});

test("startup errors stop the progress indicator and offer reload", () => {
  for (const fail of [
    (worker) => worker.onmessage({ data: { type: "fatal", message: "startup failed" } }),
    (worker) => worker.onerror({ message: "worker failed" }),
  ]) {
    const { elements, worker } = createApp();
    fail(worker);
    assert.equal(elements.get("loading-progress").hidden, true);
    assert.match(elements.get("status").textContent, /failed/);
    assert.equal(elements.get("reload").hidden, false);
    assert.equal(elements.get("schema").disabled, true);
  }
});
