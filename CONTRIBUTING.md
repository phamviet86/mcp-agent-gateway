# Contributing

This repository has one owner and takes no outside contributions. These rules are for the owner and the coding agents that change it. The code lives here: make every code change in this repository first. The folder `projects/mcp-agent-gateway/` of the private library repository `phamviet86/viets-programming` holds only the brief, the architecture, and a summary.

## Make a change

1. Change application code here. Copy a blueprint fix in from the library repository as [architecture.md](architecture.md#taking-blueprint-fixes) describes, and keep the project's path changes. Report a feature made here, such as `public_path`, back to the library, so the blueprint can take it.
2. Run the tests in Docker, never on the host (next section).
3. Record the change under `## Unreleased` in [CHANGELOG.md](CHANGELOG.md), and update `project.yaml` `based_on` when the blueprint version changes.
4. Update every document whose facts changed: [README.md](README.md), [docs/](docs/), [deployment/README.md](deployment/README.md), and [SECURITY.md](SECURITY.md). Check each parameter name, default, and command against the code. Keep every name, folder, and port as the MCP service layout v3 of the library says (`references/mcp-service-layout.md`): eight folder categories, secrets as files, team folders as data. Keep secret values and personal paths out of every file.

## Run the tests

Run from the repository root. Docker Compose builds the test image from this folder alone. The harness is `tests/docker/compose.yaml`; the `compose.yaml` at the root is the Docker install of the gateway (see [deployment/README.md](deployment/README.md#docker-install-linux-vps)), not the tests.

```bash
docker compose -f tests/docker/compose.yaml build
docker compose -f tests/docker/compose.yaml run --rm packages
docker compose -f tests/docker/compose.yaml up -d --wait gateway
mkdir -p out && chmod 777 out
docker compose -f tests/docker/compose.yaml run --rm tests
docker compose -f tests/docker/compose.yaml down -v
```

- Expect every `unit` and `integration` case to pass. `live` cases need real CLI logins or a Mac and are deselected in Docker; list them with `docker compose -f tests/docker/compose.yaml run --rm tests pytest -m live -rs`.
- The shared test gateway listens on port 8767 inside the harness, so the install-layout case can serve on 8766 (the registry port of this project) in the `tests` container.
- Behind a TLS-inspecting proxy, set `GW_EXTRA_CA_DIR` to a folder with its `*.crt` files and `GW_BUILD_NETWORK=host`.
- Regenerate `app/uv.lock` after a dependency change with `docker compose -f tests/docker/compose.yaml build`, then `docker compose -f tests/docker/compose.yaml --profile lock run --rm lock`.
- Build the release files locally with `docker compose -f tests/docker/compose.yaml --profile build run --rm build`; they land in `out/dist/`.
- Record the counts in [test-report.md](test-report.md).

GitHub Actions runs the same commands on every push to `main` and on every pull request (`.github/workflows/test.yml`).

## Write documents

- Write in English, in plain imperative sentences.
- Keep `README.md` short and link `docs/` for detail: `docs/usage.md` (how-to), `docs/tools.md` and `docs/configuration.md` (reference), `docs/troubleshooting.md` (reference by symptom).
- Use relative links, one H1 per file, and a language on every code fence.
- Write no secret, personal path, or personal email; use `<placeholder>` values and variable names.

## Release

Follow [deployment/README.md](deployment/README.md#release): bump the version in `app/pyproject.toml` and `app/src/mcp_gateway/__init__.py`, rename `## Unreleased` in `CHANGELOG.md` to `## <version> - <date>`, wait for the `test` workflow, then push the tag `v<version>`.
