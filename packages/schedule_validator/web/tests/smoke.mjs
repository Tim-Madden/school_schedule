// Smoke test: install the built wheels into Pyodide (Node) and validate synthetic good/bad workbooks.
//
//   python packages/schedule_validator/tools/build_site.py
//   cd packages/schedule_validator/web/tests && npm install && npm run smoke
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { loadPyodide } from "pyodide";

const here = dirname(fileURLToPath(import.meta.url));
const site = join(here, "..");
const packageDir = join(site, "..");
const wheelsDir = join(site, "wheels");

const manifest = JSON.parse(await readFile(join(wheelsDir, "manifest.json"), "utf8"));
const pkg = JSON.parse(await readFile(join(here, "node_modules", "pyodide", "package.json"), "utf8"));
assert.equal(pkg.version, manifest.pyodide_version, "npm pyodide version must match manifest.pyodide_version");
const workerSource = await readFile(join(site, "worker.js"), "utf8");
assert.ok(workerSource.includes(`PYODIDE_VERSION = "${manifest.pyodide_version}"`), "worker.js Pyodide version drift");

console.log(`Pyodide ${pkg.version}; installing ${manifest.wheels.length} wheels…`);
const started = Date.now();
const pyodide = await loadPyodide();
await pyodide.loadPackage(manifest.pyodide_packages);

pyodide.FS.mkdirTree("/tmp/wheels");
const paths = [];
for (const wheel of manifest.wheels) {
  const bytes = await readFile(join(wheelsDir, "sha256", wheel.sha256, wheel.file));
  assert.equal(createHash("sha256").update(bytes).digest("hex"), wheel.sha256, `checksum ${wheel.file}`);
  pyodide.FS.writeFile(`/tmp/wheels/${wheel.file}`, bytes);
  paths.push(`emfs:/tmp/wheels/${wheel.file}`);
}
const micropip = pyodide.pyimport("micropip");
await micropip.install.callKwargs(paths, { deps: false });
console.log(`Ready in ${((Date.now() - started) / 1000).toFixed(1)}s (${pyodide.runPython("import sys; sys.version")})`);

// Reuse the package's synthetic workbook builder; it only needs pytest.fixture as a no-op decorator.
const conftest = await readFile(join(packageDir, "tests", "conftest.py"), "utf8");
pyodide.FS.writeFile("/tmp/sv_fixtures.py", conftest);

const result = JSON.parse(
  await pyodide.runPythonAsync(`
import json, sys, types
sys.modules.setdefault("pytest", types.SimpleNamespace(fixture=lambda f: f))
sys.path.insert(0, "/tmp")
import sv_fixtures
import schedule_validator
from schedule_validator import list_schemas, validate_workbook

good = sv_fixtures.build_workbook(sv_fixtures.valid_dfs())
with open("/tmp/good.xlsx", "wb") as file:
    file.write(good)
bad_dfs = sv_fixtures.valid_dfs()
bad_dfs["teachers"].loc[1, "home_room"] = "999"
bad_dfs["teacher_period_block_preferences"].loc[0, "block_reason"] = "Lunch duty"
bad = sv_fixtures.build_workbook(bad_dfs, omit=("rooms",))

json.dumps({
    "version": schedule_validator.__version__,
    "schemas": list_schemas(),
    "good": validate_workbook(good).to_dict(),
    "bad": validate_workbook(bad).to_dict(),
    "bad_csv": validate_workbook(bad).to_csv(),
    "garbage": validate_workbook(b"not a workbook").to_dict(),
})
`),
);

assert.equal(result.version, manifest.package_version);
assert.ok(result.schemas.some((s) => s.key === "v1" && s.default));

assert.equal(result.good.ok, true, JSON.stringify(result.good.issues.slice(0, 5)));
assert.equal(result.good.summary.errors, 0);
assert.ok(result.good.checklist.length > 40);

const status = (report, id) => report.checklist.find((c) => c.check_id === id)?.status;
assert.equal(result.bad.ok, false);
assert.equal(status(result.bad, "table:rooms"), "failed");
assert.equal(result.bad.issues.find((i) => i.check_id === "table:rooms").check, "missing_range");
assert.equal(status(result.bad, "fk:teacher_period_block_preferences.block_reason->block_reasons"), "failed");
assert.ok(result.bad.issues.some((i) => i.value === "Lunch duty" && Number.isInteger(i.excel_row)));
assert.ok(result.bad_csv.startsWith("severity,check_id,check_title"));

assert.equal(result.garbage.ok, false);
assert.equal(result.garbage.checklist[0].check_id, "load:workbook");

// Exercise the same JavaScript callback bridge used by the browser worker.
const setup = workerSource.match(/const PY_SETUP = `([\s\S]*?)`;/);
assert.ok(setup, "worker Python setup is present");
await pyodide.runPythonAsync(setup[1]);
const runValidation = pyodide.globals.get("_sv_validate");
const updates = [];
const workerResult = JSON.parse(runValidation(pyodide.FS.readFile("/tmp/good.xlsx"), "v1", (completed, total) => {
  updates.push([completed, total]);
}));
runValidation.destroy();
assert.equal(workerResult.report.checklist.length, result.good.checklist.length);
assert.deepEqual(updates, Array.from(
  { length: workerResult.report.checklist.length + 1 },
  (_, completed) => [completed, workerResult.report.checklist.length],
));

console.log(
  `PASS: good workbook ${result.good.summary.passed} checks passed; ` +
    `bad workbook ${result.bad.summary.errors} error(s) found; total ${((Date.now() - started) / 1000).toFixed(1)}s`,
);
