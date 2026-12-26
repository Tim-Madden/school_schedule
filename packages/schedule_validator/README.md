# schedule_validator

The single source of truth for validating the scheduling input workbook. It is pure Python (pandas + pandera + openpyxl), so it runs:

- **in the desktop solver app**: `ScheduleInputFrames` delegates to it and raises one aggregated error;
- **in the browser** through Pyodide, on the free static validator site (`packages/schedule_validator/web`). Files never leave the browser.

The validator's proprietary terms are in [LICENSE.txt](LICENSE.txt). Third-party components, including the
bundled fonts and downloaded Python and Pyodide dependencies, have their own licenses.

## Website manager

Activate the project's Python environment, then from the solver repository root open the desktop window:

```powershell
python packages\schedule_validator\website.py
```

Choose **Build and open local site** to build the site and open it at `http://127.0.0.1:8000/`. Keep the window
open while testing; **Stop local site** or closing the window stops the server. The first build downloads
dependencies and may take a while. If the browser does not open, use the address shown in the window. Build
details are also printed in the terminal.

**Export validator** copies committed validator files into the displayed export folder, configured by
`VALIDATOR_EXPORT_DIR` in the solver repository's `config.py`. **Export status** shows the last exported commit
and Git changes to review. The folder can be edited
in the window or overridden with `--destination`. Export does not commit or push anything; read the privacy and setup
instructions in [Export a validator-only repository](#export-a-validator-only-repository) before sharing it.
If the repository has no `config.py` or no `VALIDATOR_EXPORT_DIR` setting, the default is `validator-export` in
the current user's home directory.

The same actions are available without the window:

```powershell
python packages\schedule_validator\website.py serve
python packages\schedule_validator\website.py export
python packages\schedule_validator\website.py status
```

The `serve` command runs until Ctrl+C. For another export folder, add `--destination "C:\path\to\folder"` to
`export` or `status`; `export --revision <commit>` selects a committed revision other than `HEAD`.

## API

```python
from schedule_validator import validate_workbook, validate_frames, list_schemas

report = validate_workbook(xlsx_bytes)             # bytes or a binary file object; never raises on bad content
report = validate_workbook(xlsx_bytes, "v1", warnings=False)
report = validate_frames({"courses": df, ...})      # already-loaded raw tables, keyed by lower-case table name

report.ok                  # no errors (warnings allowed)
report.checklist           # [CheckStatus] in dependency order (alphabetical tie-break)
report.issues              # [Issue(severity, check_id, table, sheet, excel_row, column, check, value, message)]
report.frames              # validated, typed DataFrames (desktop reuse)
report.to_dict()           # JSON-safe, excludes frames
report.to_csv(); report.to_text()

from schedule_validator.errors import report_to_exception
exc = report_to_exception(report)  # MissingTableError / ReferentialIntegrityError / TableValidationError / None
```

`list_schemas()` returns `[{"key": "v1", "label": ..., "default": True}]`. These are the versioned workbook templates.
`validate_workbook` also accepts `progress=callback`, called with `(completed, total)` after the workbook is
loaded and after each checklist entry, including skipped checks. An unreadable workbook returns its error report
without calling the callback.

## What is checked (v1)

Checks run in this order:

1. **Tabs.** Every required named range exists and has a header row. Each tab is then validated against its Pandera
   schema: strict columns, types, nulls, unique keys, and the per-table rules. Description columns are mapped to
   scores through their lookup tabs (for example `preference_description` → `Preference_Scores`). Tables wait
   (are skipped) when their lookup tab fails.
2. **Links between tabs.** Foreign-key rules include
   `teacher_period_block_preferences.block_reason → block_reasons`. Teacher–room checks require coverage and a
   matching room type for each preference. If a course has different room types across semesters, a room must match
   at least one of its offerings. Every student must have exactly one requirement row per semester, and its
   elective count cannot exceed the number of non-core ranks in `Wishes`. These checks also run with
   `warnings=False`. A check is skipped when its required tables failed.
3. **Solver readiness and warnings** (`warnings=True` only, and only when there are no errors):
   - courses with positive minimum sections have a possible teacher and room;
   - capacity feasibility (teachers, rooms, room types, seats, periods);
   - student-request sanity.

   A missing possible teacher or room for a course with positive minimum sections is an error; capacity and
   student-request checks produce warnings. For each `Student_Semester` row, student wishes are counted against
   `core_count` and `elective_count`: priority 0 is core, other priorities are elective, regardless of subject.
   Semesters with no wishes count as zero.
   A teacher is eligible for a course when a teacher-course preference row exists, regardless of score. A room is
   eligible for that teacher and course when a teacher-room preference row exists, regardless of score. Home subject
   is not used to determine eligibility or teacher capacity, although it remains a required input field for active
   teachers. These eligibility rules may differ from older master solver versions.
   The seat-availability check sums each request's `wish_probability` by course and semester: for example, a 5%
   wish contributes 0.05 estimated seats. It compares that total with the maximum sections times room capacity.
   The 1c-inspired readiness checks use each semester offering's `sections_expected`. They assume each teacher
   has a planning period, which a required block can satisfy. Eligibility also follows the record-based rules above rather than
   necessarily matching older 1c solver versions.
   They check room-type availability, shared eligible-teacher capacity, and shared room-period capacity using
   qualified teachers' listed room preferences and availability. They also flag offerings with no eligible
   teacher, insufficient eligible-teacher time, no compatible teacher-room-period combination, insufficient
   room-period slots, and incompatible fixed counts for linked offerings. A missing matching room is reported
   separately because the current master model can schedule such an offering without a room.
   These are necessary-condition checks under their stated assumptions, not a complete solver: passing them does
   not prove a schedule exists. They are not proofs of infeasibility for solve modes that use different section
   counts or do not require a planning period.

`Schedule_Long` is not required. Extra named ranges are ignored.

For every course offering, `sections_min <= sections_expected <= sections_max`. A maximum of zero permits
zero sections only.

The `Wishes` lookup must contain exactly one row whose `wish_description` is `Any` (ignoring case and surrounding
whitespace), reserved for the weight of unrequested placeholder classes. Its priority cannot be zero.

`Student_Semester` is required with columns `student_id`, `semester`, `core_count`, and `elective_count`.
Counts must be nonnegative integers; students and semesters must exist in their lookup tables. Exact duplicate
and differing duplicate rows are rejected: every student-semester must have exactly one row. Each nonzero wish
priority can appear at most once per student-semester; priority 0 may be repeated for core requests. The counts
are used for warnings and satisfaction reporting, but are not yet enforced by scheduling. Database persistence requires migration
`031_student_semester_requirements.sql`; older caches and snapshots load with an empty requirements frame and a
warning rather than invented counts.

Each `Issue` carries the real spreadsheet location (sheet name and Excel row), even when the named range is offset,
has title rows above the header, or contains blank rows.

## Command line

```console
python -m schedule_validator workbook.xlsx [--schema v1] [--csv issues.csv] [--json report.json] [--no-warnings]
```

The exit code is 0 when the workbook passes and 1 otherwise.

## Development

```console
pip install -e packages/schedule_validator --no-deps
python -m pytest packages/schedule_validator/tests
```

The tests build synthetic workbooks with openpyxl (`tests/conftest.py`). They contain no real school data.

## Static site build and deploy

```console
python packages/schedule_validator/tools/build_site.py   # -> packages/schedule_validator/web/wheels/ + pyodide/
cd packages/schedule_validator/web/tests && npm install && npm run smoke
```

What the build does:

- It builds this package's wheel and downloads pinned pure-Python wheels that Pyodide does not ship: pandera, openpyxl,
  et_xmlfile, typeguard, typing_inspect, and mypy_extensions.
- It stages the wheels and publishes `manifest.json` last. Wheels live at SHA-256-addressed paths, so a rebuilt wheel
  has a new URL even when its package version is unchanged. Earlier wheel files in the output directory are retained;
  the original unversioned paths are also updated for older clients.
- `worker.js` verifies every wheel before installing with `micropip` (`deps=False`). If a wheel is missing or fails
  verification during an update, the worker refreshes the manifest and retries once without using the browser cache.
- It self-hosts Pyodide in `packages/schedule_validator/web/pyodide/`: the runtime plus the 12 Pyodide packages needed, about 23 MB. `worker.js` is a module worker that imports `pyodide.mjs`, because Pyodide 314 rejects classic workers.
  Package files are checked against `pyodide-lock.json`, and downloads are cached between builds. The site makes
  no third-party requests, so tracker blockers can't break it and the CSP is `'self'`-only.
- Nunito web fonts are included in `web/fonts` under the SIL Open Font License. They are served locally with a
  system-font fallback; the browser downloads only the character ranges needed for the page.
- The Pyodide version is pinned in three places: `tools/build_site.py`, `web/worker.js`, and
  `web/tests/package.json` within this package. The smoke test fails if they drift.

### Export a validator-only repository

**Do not connect the solver repository to Cloudflare.** GitHub app access is granted per repository, not per
directory: setting the Workers build root to `packages/schedule_validator/web` does not hide the rest of the
repository or its history. The root `.env` is Git-ignored, but an ignored file can still be force-added or have
appeared in history; do not rely on `.gitignore` to hide committed secrets.

The export tool creates a new snapshot from a **committed** revision, without solver files outside this package,
local uncommitted changes, `.env`, or the original Git history. It includes validator source, tests, and site
files; the validator includes solver-readiness and dimension logic, so review that code too. Cloudflare can read
everything in the repository you connect, and site visitors can download the validator wheel. Do not export
anything you are unwilling to share.

1. Commit the desired validator changes in the solver repository first, including the export tool and this README.
   From the solver repository root, export to a directory outside the repository:

   ```powershell
   python packages\schedule_validator\website.py export
   ```

   The directory must not already exist for the first export. The default revision is `HEAD`; add
   `--revision <commit>` to export another committed revision. The tool reports the commit and fails if a tracked
   package file is outside its explicit allowlist. It does not commit, create a GitHub repository, or push.
   The export includes the validator's `LICENSE.txt`. Review all exported content for secrets and private code;
   the allowlist is not a content or secret scanner. A license does not prevent site visitors from downloading
   the validator code.
2. After reviewing the snapshot, make it an independent Git repository with a fresh history. Replace
   `<export-folder>` with the folder displayed in the website manager:

   ```powershell
   Set-Location "<export-folder>"
   git init
   git add -- .gitignore .validator-export.json packages\schedule_validator
   git status --short
   git diff --cached --stat
   git diff --cached
   ```

   Inspect the staged files, including binary assets, before committing. Create an **empty** separate GitHub
   repository, then follow GitHub's instructions to commit and push this new repository. Do not add the original
   repository as a remote or copy its `.git` directory. The generated `.gitignore` excludes local environment
   files, common workbook data, and generated site assets; still inspect what you stage each time.
3. For each update, commit the source changes, run the same export command from the solver repository root, then
   review the validator-only repository's Git changes before committing and pushing them:

   ```powershell
   python packages\schedule_validator\website.py export
   git -C "<export-folder>" status --short
   git -C "<export-folder>" diff
   ```

   The exporter updates or removes only files recorded in `.validator-export.json`; Cloudflare-generated Wrangler
   configuration and other unmanaged files are left alone. It stops if a previously exported file was locally
   edited or deleted, or if a new export file would overwrite an existing file. Resolve such conflicts in the
   separate checkout before retrying. Review newly added files as well as the diff, then stage and inspect the
   staged changes before committing and pushing.

The exported repository retains the `packages/schedule_validator` layout, so the build settings below still apply.
When installing the Cloudflare Workers & Pages GitHub app, choose **Only select repositories** and grant access
only to the validator-only repository. If the app already has access to the solver repository or all repositories,
remove that access in [GitHub's installed app settings](https://github.com/settings/installations).

### Cloudflare Workers Builds with GitHub

For new Git-connected sites, Cloudflare [recommends Workers Builds](https://developers.cloudflare.com/pages/get-started/git-integration/)
rather than Pages. Workers Builds can build this site from GitHub and deploy it as static assets at a free
`*.workers.dev` address. No server-side Worker code is needed: the site's `worker.js` runs in the visitor's browser.

The Workers Free plan is appropriate for a small site: static asset requests and asset storage are free, and
Workers Builds currently includes 3,000 build minutes per month, one concurrent build, and a 20-minute timeout per
build. The Free plan allows 20,000 assets per Worker version and 25 MiB per asset. Check the current
[build limits](https://developers.cloudflare.com/workers/ci-cd/builds/limits-and-pricing/) and
[static asset pricing and limits](https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/);
other Cloudflare services and custom domains can have separate costs.

1. Push the reviewed validator-only repository described above to GitHub. The generated `web/wheels/` and
   `web/pyodide/` directories are ignored by Git and do not need to be committed; the cloud build generates them.
2. Create or sign in to a [Cloudflare account](https://dash.cloudflare.com/). Under **Compute > Workers & Pages**, select
   **Create application**, choose **GitHub**, authorize access only to the validator-only repository, and select it. Do not select the
   separate Pages import flow. See Cloudflare's [Workers Builds guide](https://developers.cloudflare.com/workers/ci-cd/builds/).
   A private GitHub repository is supported, but the deployed site and preview URLs are public unless access is
   restricted separately.
3. Configure the Worker and build settings:

   | Setting | Value |
   | --- | --- |
   | Worker name | A name such as `school-schedule-validator` |
   | Production branch | The GitHub branch you want to publish, such as `main` or `full-year` |
   | Root directory | `packages/schedule_validator/web` |
   | Build command | `python ../tools/build_site.py --build-isolation --out wheels` |
   | Deploy command | `npx wrangler deploy` |
   | Build variable | `PYTHON_VERSION` = `3.11.5` |

   Use the forward slashes shown above in Cloudflare's Linux build settings. The root is relative to the repository;
   commands run from that root. Workers Builds uses the Wrangler configuration, not a Pages-style build output
   directory setting, to select assets. The build downloads Pyodide and Python wheels and builds the validator
   wheel using isolated build dependencies. It does not need the local conda environment, database, or `.env`.
4. Select **Save and Deploy**. Because the initial snapshot has no Wrangler configuration, Cloudflare's automatic
   configuration should detect a static site and open a GitHub pull request. The default deploy command above is
   required for that pull request; see [automatic pull requests](https://developers.cloudflare.com/workers/ci-cd/builds/automatic-prs/).
   Review its changes before merging: the generated Wrangler configuration should use the same Worker name and
   point `assets.directory` to the `web` directory containing `index.html`, `_headers`, `wheels`, and `pyodide`.
   If the configuration file is in `web`, that directory is `.`. This publishes files under `web`, including
   `web/tests`; do not put secrets or private data there. Check any generated asset exclusions do not exclude the
   runtime or wheels. If detection or the build fails, inspect the build logs and Cloudflare's linked guidance
   rather than merging an incorrect configuration.
5. Test the pull request's preview if provided, then merge the configuration into the production branch. Cloudflare
   may update the build and deploy commands when the pull request is merged: check **Settings > Build** and restore
   the build and deploy commands above if necessary, then trigger a new build. Once deployment succeeds, open the
   production `*.workers.dev` URL and validate a non-sensitive test workbook. The first load downloads the runtime;
   workbook contents are processed in the browser, not uploaded to the site. Check the deployed response headers:
   Workers Static Assets supports `web/_headers`, including its security and caching rules.
6. Later pushes to the production branch trigger a build and deployment. Preview builds for other branches can be
   enabled under **Settings > Build > Branch control** and also consume build minutes. Check the
   [branch settings](https://developers.cloudflare.com/workers/ci-cd/builds/build-branches/) to control them.

The cloud build does not automatically restore prior content-addressed wheels. During deployment, a browser using
an older manifest can therefore need the worker's refresh-and-retry mechanism; retaining old wheels as described
below requires a separate build/deployment process. On Workers, multiple matching `_headers` rules can combine
header values; verify the deployed `Cache-Control` for `/wheels/manifest.json` as well as the security headers.

### Other deploy target

- **GitHub Pages.** A workflow can run the build script and upload `packages/schedule_validator/web` as the Pages artifact. GitHub Pages
  ignores `_headers`, so the page also sends `<meta name="referrer">`. For a strict CSP, use Cloudflare.

Publish the complete build atomically, not the manifest and wheels as separate uploads. For builds on a clean CI runner,
restore the previous deployment's `wheels/sha256` directory before building and include it in the new deployment;
otherwise previous content-addressed files are not retained across deployments. The worker's refresh-and-retry still
handles an older manifest whose wheel is no longer available, but retention avoids interrupting a load in progress.
The host must serve fresh `manifest.json` and JavaScript rather than applying a long-lived cache to those URLs;
GitHub Pages does not honor `_headers`, so configure this behavior in the hosting layer if applicable.

To release a template change:

1. Bump `_version.py`.
2. Rebuild the site.
3. For incompatible workbook layouts, add `schemas/v2.py` and register it in `schemas/__init__.py`.
