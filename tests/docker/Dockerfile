# Test image of mcp-agent-gateway (contract 0701). The gateway itself runs natively under launchd or systemd;
# Docker runs only the tests. The build context is the project root (compose.yaml here sets `context: ../..`): it holds app/ (with the vendored
# packages in app/packages/) and tests/, so nothing outside this folder is needed.
FROM python:3.13-slim

# Optional extra CA certificates (*.crt) for a TLS-inspecting proxy; the default context holds none.
RUN --mount=type=bind,from=extra-ca,target=/extra-ca \
    sh -c 'cp /extra-ca/*.crt /usr/local/share/ca-certificates/ 2>/dev/null; update-ca-certificates >/dev/null 2>&1 || true'
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    PIP_CERT=/etc/ssl/certs/ca-certificates.crt \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONDONTWRITEBYTECODE=1

RUN pip install --no-cache-dir uv==0.13.15

COPY pytest.ini /project/pytest.ini
COPY app /project/app
COPY tests /project/tests
WORKDIR /project/app

# The lockfile decides every version; --locked fails when uv.lock and pyproject.toml disagree.
# /opt/prod-venv is the production install of contract 0903 (no dev group), checked by T0903-02;
# /opt/venv adds the dev group for the tests.
RUN --mount=type=cache,target=/root/.cache/uv,id=uv-mcp-agent-gateway \
    UV_PROJECT_ENVIRONMENT=/opt/prod-venv uv sync --locked --no-dev --no-editable \
    && uv sync --locked --no-editable --group dev
ENV PATH=/opt/venv/bin:${PATH}

# Workers run as an unprivileged user, as on the real host.
RUN useradd --create-home --uid 1000 tester && mkdir -p /work /out && chown -R tester /work /out /project
USER tester
WORKDIR /project
CMD ["pytest", "-q", "-m", "unit or integration"]
