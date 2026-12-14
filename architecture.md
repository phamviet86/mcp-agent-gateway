# Architecture: mcp-agent-gateway

What this project changes or adds to blueprint `0705-mcp-agent-gateway-py@0.5.0/bp-01-default`, and the reason for each choice. The gateway's own design (12 tools, job core, runtime adapters, store, keys, delegation limits, approvals, background work, the Codex completion message, `gw-admin register`) is the blueprint's, unchanged; the stack documents linked under [Stack decisions](#stack-decisions) own it.

## Contents

- [Starting point](#starting-point)
- [Layout](#layout)
- [Changes from the blueprint](#changes-from-the-blueprint)
- [Continuous integration](#continuous-integration)
- [Release](#release)
- [Deployment](#deployment)
- [Taking blueprint fixes](#taking-blueprint-fixes)
- [Stack decisions](#stack-decisions)

## Starting point

- The library repository is `phamviet86/viets-programming` (private). The blueprint lives there at `stacks/07-ai-apps/0705-mcp-agent-gateway-py/blueprints/bp-01-default`, and its seven module packages at `modules/<xx>-<slug>/<xxyy>-<type>/<module-id>/`.
- This folder is pushed as-is to its own GitHub repository, whose root is this folder. So it must build, test, and release with no path outside itself.
- The source code of `mcp-gateway` and of every package is the blueprint's 0.5.0 code. The project adds no feature of its own; the project's feature list equals the blueprint's brief (see [brief.md](brief.md)).

## Layout

```text
project.yaml  brief.md  architecture.md  README.md  CHANGELOG.md  test-report.md
SECURITY.md  CONTRIBUTING.md
Dockerfile  compose.yaml  pytest.ini  .dockerignore  .gitignore
app/                  uv project "mcp-gateway" 0.5.0
  pyproject.toml  uv.lock  .python-version  config.example.toml
  src/mcp_gateway/    the gateway: server, admin CLI, job core, settings, registry
  service/            launchd and systemd templates
  packages/<module-id>/   vendored module packages, each with pyproject.toml, src/, tests/, README.md, module.yaml
tests/
  conftest.py  check_case_ids.py  config/  contract/  harness_samples/  typecheck/
  cases/<xxyy>/README.md   copies of the stack's contract-test tables
deployment/README.md  runbook for the real host
docs/                 usage.md (how-to), tools.md and configuration.md (reference), troubleshooting.md
.github/workflows/    test.yml, release.yml
```

## Changes from the blueprint

| Change | Choice | Reason |
| --- | --- | --- |
| Module packages | Copy the seven packages into `app/packages/<module-id>/` (`sqlite`, `gateway-api-keys`, `fastmcp`, `claude-agent-sdk`, `codex-app-server`, `antigravity-acp`, `pytest`) with `pyproject.toml`, `src/`, `tests/`, `README.md`, and `module.yaml` | The blueprint reaches them through `../../../../../modules/...`, which does not exist in a standalone repository. `module.yaml` stays unchanged as the record of the library version and status each copy came from. |
| Path dependencies | Point `[tool.uv.sources]` of `app/pyproject.toml` at `packages/<module-id>`, and each package's own sources at `../<module-id>` | Keeps the same local, locked install as the blueprint; only the paths move. |
| `uv.lock` | Regenerated in Docker with `uv lock` | Only the `source` and `requires-dist` directory paths of the seven local packages changed; every version and hash stayed the same. |
| App folder | Put the uv project in `app/` and the suite in `tests/`, as the library's project layout names them | Separates the installable app from the test suite and the documents. |
| Pytest configuration | Move `[tool.pytest.ini_options]` from `pyproject.toml` to `pytest.ini` at the project root | The suite runs from the project root (`pytest tests`), which is not an ancestor of `app/pyproject.toml`; pytest finds its configuration only in the arguments' folders and their parents. |
| Test paths | Replace `BP_DIR` and `STACK_DIR` with `ROOT` (project root), `APP_DIR` (`app/`), and `CASES_DIR` (`tests/cases/`) in `conftest.py`, `check_case_ids.py`, and the 0607, 0701, and 0903 tests | The blueprint read its files relative to the stack folder. |
| Case-id check (T0701-02) | Copy the stack's `system-design/contract-tests/<xxyy>/README.md` tables to `tests/cases/<xxyy>/README.md`, add a provenance note, and turn their relative links into GitHub links to the library repository | `check_case_ids.py` needs the tables; the case rows are unchanged, so the check is the same check. |
| Test image | Move `Dockerfile` and `compose.yaml` to the project root; drop the `modules` and `contract-tests` extra build contexts; keep the optional `extra-ca` context for a TLS-inspecting proxy | The build context is the project folder alone. |
| Paths in the image | Project at `/project`, dev environment at `/opt/venv`, production environment at `/opt/prod-venv` (were `/app/.venv` and `/app/prod-venv`); `tests/config/config.toml` and T0903-02 follow | Avoids reading `/app` in the image as the project's `app/` folder. |
| Compose services | Add `packages` (one `pytest` run per vendored package) and `build` (sdist and wheel of every package into `out/dist`) | Gives CI and the release one command each, and lets the release be checked locally. |
| Service templates | `{{PROJECT_DIR}}` now names the `app/` folder of the checkout; T0903-05 to 07 render it as `/home/tester/mcp-agent-gateway/app` | `uv sync` runs in `app/`, so `.venv` lands in `app/.venv`. |
| Package description and docstring | `mcp-gateway` describes the app instead of the blueprint | Package metadata is visible in releases. |

## Continuous integration

`.github/workflows/test.yml` runs on every push to `main`, on every pull request, and when `release.yml` calls it (`on.workflow_call`). Its `concurrency` group `test-<ref>` cancels an older run of the same ref:

1. Build the test image with `docker compose build`.
2. Run each vendored package's unit tests: `docker compose run --rm packages`.
3. Start the shared gateway and run the contract suite: `docker compose up -d --wait gateway`, then `docker compose run --rm tests` (`-m "unit or integration"`). `live` and `vps` cases need the user's CLI logins or a VPS and stay out of CI.
4. Upload `out/junit.xml` as an artifact.

Reason: the same commands run locally under `~/Dev/mcp-agent-gateway` and in CI, so a green local run predicts a green CI run.

## Release

`.github/workflows/release.yml` runs on a pushed tag `v*`:

1. Job `check-version`: the tag equals `v` plus `version` in `app/pyproject.toml`, `__version__` in `app/src/mcp_gateway/__init__.py` equals that version, and `CHANGELOG.md` has a `## <version>` heading.
2. Job `test` (`needs: check-version`): the whole `test.yml` workflow, reused through `on.workflow_call`.
3. Job `release` (`needs: test`): install uv with `astral-sh/setup-uv`, run `uv build` for `app/` and for each `app/packages/<module-id>/`, all into `dist/`, then create the GitHub release of the tag with `gh release create` and attach every file in `dist/`, using `GITHUB_TOKEN` with `contents: write` on this job only.

- The packages are not published to PyPI (out of scope in [brief.md](brief.md)); the release wheels are the install source for a host without a checkout ([deployment/README.md](deployment/README.md#install-from-release-wheels)).
- `gh release create` needs no third-party action beyond checkout and setup-uv.
- Bump `version` in `app/pyproject.toml` and `app/src/mcp_gateway/__init__.py`, add a `CHANGELOG.md` section, and tag `v<version>`.

## Deployment

The platform is the user's own host, as the stack decided: a Mac with launchd, or a Linux VPS with systemd and Cloudflare Tunnel for the claude.ai connector. Install natively with `uv sync --locked --no-dev --no-editable` in `app/` of a checkout. [deployment/README.md](deployment/README.md) is the runbook.

## Taking blueprint fixes

When the blueprint gets a fix, copy the changed files from the library repository into the matching path here (`src/` to `app/src/`, a module to `app/packages/<module-id>/`, a contract-test table to `tests/cases/<xxyy>/`), keep the path changes above, run the suite in Docker, and record the fix in `project.yaml` `based_on` and `CHANGELOG.md`.

## Stack decisions

Paths in the library repository `phamviet86/viets-programming`, under `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/`:

- `0001-python-and-fastmcp.md`
- `0002-native-runtimes-on-the-gateway-host.md`
- `0003-http-only-no-stdio.md`
- `0004-api-keys-always-no-oauth.md`
- `0005-cloudflare-tunnel-instead-of-caddy.md`
- `0006-gateway-scope-excludes-git-and-file-transfer.md`
- `0007-twelve-tools-with-cwd-and-allowed-roots.md`
- `0008-sqlite-state-store.md`
- `0009-delegation-through-the-gateway-with-limits.md`
- `0010-serve-both-mcp-revisions.md`
- `0011-runtime-owned-sandbox-and-approvals.md`
- `0012-optional-auto-approval-per-runtime.md`
- `0013-unrestricted-workers-under-auto.md`
- `0014-background-work-tracked-by-the-gateway.md`
- `0015-codex-completion-message.md`
- `0016-gw-admin-register.md`

The skeleton (`stacks/07-ai-apps/0705-mcp-agent-gateway-py/skeleton.md`), the contracts (`system-design/contracts/`), and the blueprint's `features.md` hold the rest of the design.
