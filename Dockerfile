# ── Build: dependencies go into a virtualenv, uv itself stays behind ──
FROM python:3.12-alpine AS build
COPY --from=ghcr.io/astral-sh/uv:0.10 /uv /usr/local/bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY radar/ ./radar/
RUN python -m compileall -q radar

# ── Runtime ──
FROM python:3.12-alpine
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/app/.venv/bin:$PATH"
RUN adduser -D -u 1000 radar
WORKDIR /app
COPY --from=build /app/.venv ./.venv
COPY --from=build /app/radar ./radar
COPY profiles/ ./profiles/
COPY scripts/ ./scripts/
COPY schema.sql ./
USER radar

# The watcher touches this file on every poll. Checking its age costs no Python start-up.
# Quiet-hour polls are at most 11 minutes apart.
HEALTHCHECK --interval=5m --timeout=5s --start-period=2m --retries=3 \
    CMD test -n "$(find /tmp/radar-alive -mmin -15 2>/dev/null)"

ENTRYPOINT ["python", "-m", "radar"]
CMD ["run"]
