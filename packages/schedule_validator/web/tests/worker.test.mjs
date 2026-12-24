import assert from "node:assert/strict";
import { createHash, webcrypto } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../worker.js", import.meta.url), "utf8")
  .replace(/^import .*;\r?\n/m, "")
  .replace(/\nstart\(\);\s*$/, "\nglobalThis.testApi = { loadWheelsWithRefresh };\n");
const filename = "schedule_validator-0.1.0-py3-none-any.whl";
const hash = (bytes) => createHash("sha256").update(bytes).digest("hex");
const manifest = (bytes, addressed = true) => ({
  pyodide_version: "314.0.8",
  content_addressed: addressed,
  wheels: [{ file: filename, sha256: hash(bytes) }],
});

function createWorker(fetch) {
  const context = {
    self: { location: { href: "http://localhost/worker.js" } },
    URL, Uint8Array, crypto: webcrypto, fetch,
  };
  runInNewContext(source, context);
  return context.testApi;
}

function wheelResponse(bytes, status = 200) {
  return {
    ok: status === 200,
    status,
    arrayBuffer: async () => Uint8Array.from(bytes).buffer,
  };
}

test("changed wheel bytes use different immutable paths even at the same package version", async () => {
  const oldBytes = Buffer.from("old");
  const newBytes = Buffer.from("new");
  const calls = [];
  const api = createWorker(async (url, options) => {
    calls.push({ url, options });
    return wheelResponse(url.includes(hash(oldBytes)) ? oldBytes : newBytes);
  });
  await api.loadWheelsWithRefresh(manifest(oldBytes));
  await api.loadWheelsWithRefresh(manifest(newBytes));
  assert.notEqual(calls[0].url, calls[1].url);
  assert.match(calls[0].url, new RegExp(hash(oldBytes)));
  assert.match(calls[1].url, new RegExp(hash(newBytes)));
});

test("missing old deployment automatically refreshes the manifest and retries", async () => {
  const old = manifest(Buffer.from("old"));
  const bytes = Buffer.from("new");
  const current = manifest(bytes);
  const calls = [];
  const api = createWorker(async (url, options) => {
    calls.push({ url, options });
    if (url === "wheels/manifest.json") return { ok: true, json: async () => current };
    if (url.includes(old.wheels[0].sha256)) return wheelResponse([], 404);
    return wheelResponse(bytes);
  });
  const result = await api.loadWheelsWithRefresh(old);
  assert.equal(result.manifest, current);
  assert.equal(Buffer.from(result.wheels[0].bytes).toString(), "new");
  assert.equal(calls.length, 3);
  assert.equal(calls[1].options.cache, "no-store");
  assert.equal(calls[2].options.cache, "no-store");
});

test("checksum mismatch refreshes once but never installs unverified bytes", async () => {
  const expected = manifest(Buffer.from("expected"));
  const calls = [];
  const api = createWorker(async (url) => {
    calls.push(url);
    if (url === "wheels/manifest.json") return { ok: true, json: async () => expected };
    return wheelResponse(Buffer.from("wrong"));
  });
  await assert.rejects(api.loadWheelsWithRefresh(expected), /Checksum mismatch/);
  assert.equal(calls.length, 3);
});

test("legacy manifests use a cache-busted URL without relying on cached wheel bytes", async () => {
  const bytes = Buffer.from("legacy");
  const old = manifest(bytes, false);
  let call;
  const api = createWorker(async (url, options) => {
    call = { url, options };
    return wheelResponse(bytes);
  });
  await api.loadWheelsWithRefresh(old);
  assert.equal(call.url, `wheels/${filename}?sha256=${hash(bytes)}`);
  assert.equal(call.options.cache, "no-store");
});
