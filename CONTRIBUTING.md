# Contributing

This repository has one owner and takes no outside contributions. These rules are for the owner and the coding agents that change it. The repository mirrors the project folder `projects/mcp-agent-gateway/` of the private library repository `phamviet86/viets-programming`; make every change there first, then mirror it here.

## Make a change

1. Change application code only by taking a blueprint fix: copy the changed files from the library repository as [architecture.md](architecture.md#taking-blueprint-fixes) describes (`src/` to `app/src/`, a module to `app/packages/<module-id>/`, a contract-test table to `tests/cases/<xxyy>/`), and keep the project's path changes.
2. Run the tests in Docker, never on the host (next section).
3. Record the change under `## Unreleased` in [CHANGELOG.md](CHANGELOG.md), and update `project.yaml` `based_on` when the blueprint version changes.
4. Update every document whose facts changed: [README.md](README.md), [docs/](docs/), [deployment/README.md](deployment/README.md), and [SECURITY.md](SECURITY.md). Check each parameter name, default, and command against the code.

## Run the tests

Run from the repository root. Docker Compose builds the test image from this folder alone.

```bash
docker compose build
docker compose run --rm packages
docker compose up -d --wait gateway
mkdir -p out && chmod 777 out
docker compose run --rm tests
docker compose down -v
```

- Expect every `unit` and `integration` case to pass. `live` cases need real CLI logins or a Mac and are deselected in Docker; list them with `docker compose run --rm tests pytest -m live -rs`.
- The shared test gateway listens on port 8767 inside the harness, so the side-by-side case can hold 8765 and 8766.
- Behind a TLS-inspecting proxy, set `GW_EXTRA_CA_DIR` to a folder with its `*.crt` files and `GW_BUILD_NETWORK=host`.
- Regenerate `app/uv.lock` after a dependency change with `docker compose build`, then `docker compose --profile lock run --rm lock`.
- Build the release files locally with `docker compose --profile build run --rm build`; they land in `out/dist/`.
- Record the counts in [test-report.md](test-report.md).

GitHub Actions runs the same commands on every push to `main` and on every pull request (`.github/workflows/test.yml`).

## Write documents

- Write in English, in plain imperative sentences.
- Keep `README.md` short and link `docs/` for detail: `docs/usage.md` (how-to), `docs/tools.md` and `docs/configuration.md` (reference), `docs/troubleshooting.md` (reference by symptom).
- Use relative links, one H1 per file, and a language on every code fence.
- Write no secret, personal path, or personal email; use `<placeholder>` values and variable names.

## Release

Follow [deployment/README.md](deployment/README.md#release): bump the version in `app/pyproject.toml` and `app/src/mcp_gateway/__init__.py`, rename `## Unreleased` in `CHANGELOG.md` to `## <version> - <date>`, wait for the `test` workflow, then push the tag `v<version>`.
