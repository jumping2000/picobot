FROM python:3.12-slim

ARG WITH_SKILL_DEPS=true

WORKDIR /app
ENV UV_LINK_MODE=copy UV_NO_CACHE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    NODE_PATH=/usr/local/lib/node_modules

# base: curl (healthcheck), git (skill da chat); Node/npm/npx dall'immagine ufficiale (evita ~370 pacchetti Debian)
RUN apt-get update && apt-get install -y --no-install-recommends curl git \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node:20-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:20-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && rm -rf /usr/local/lib/node_modules/corepack

# uv per le dipendenze Python, uvx per i server MCP scritti in Python
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /uvx /usr/local/bin/

# layer dipendenze del bot (cache): solo metadati
COPY pyproject.toml README.md ./
RUN mkdir -p src/picobot && touch src/picobot/__init__.py && uv sync --no-dev \
    && find /app/.venv/lib/python*/site-packages -type d \( -name tests -o -name __pycache__ \) -prune -exec rm -rf {} +

# ---- PUNTI DI ESTENSIONE: librerie richieste dalle skill (vedi deps/*.txt; WITH_SKILL_DEPS=false le salta) ----
COPY deps/ /tmp/deps/
# 1) pacchetti di sistema
RUN if [ "${WITH_SKILL_DEPS:-true}" = "true" ]; then \
    pkgs="$(grep -v '^[[:space:]]*#' /tmp/deps/apt.txt | grep -v '^[[:space:]]*$' || true)"; \
    if [ -n "$pkgs" ]; then apt-get update && apt-get install -y --no-install-recommends $pkgs \
    && rm -rf /var/lib/apt/lists/*; fi; fi
# 2) librerie Python nel venv del bot
RUN if [ "${WITH_SKILL_DEPS:-true}" = "true" ] && grep -qv '^[[:space:]]*\(#\|$\)' /tmp/deps/pip.txt; then \
    uv pip install --python /app/.venv/bin/python -r /tmp/deps/pip.txt \
    && find /app/.venv/lib/python*/site-packages -type d \( -name tests -o -name __pycache__ \) -prune -exec rm -rf {} +; fi
# 3) pacchetti Node globali (gli script li trovano tramite NODE_PATH)
RUN [ "$(npm root -g)" = "$NODE_PATH" ] || { echo "NODE_PATH ($NODE_PATH) diverso da 'npm root -g'"; exit 1; }; \
    if [ "${WITH_SKILL_DEPS:-true}" = "true" ]; then \
    pkgs="$(grep -v '^[[:space:]]*#' /tmp/deps/npm.txt | grep -v '^[[:space:]]*$' || true)"; \
    if [ -n "$pkgs" ]; then npm install -g --cache /tmp/npm-cache --no-audit --no-fund $pkgs && rm -rf /tmp/npm-cache; \
    if [ -d "$NODE_PATH/react-icons" ] && [ -w "$NODE_PATH/react-icons" ]; then \
    find "$NODE_PATH" -type f \( -name '*.d.ts' -o -name '*.d.mts' -o -name '*.map' \) -delete \
    && find "$NODE_PATH/react-icons" -type f -name '*.mjs' -delete; fi; fi; fi
# 4) hook libero
RUN if [ "${WITH_SKILL_DEPS:-true}" = "true" ]; then bash /tmp/deps/setup.sh; fi && rm -rf /tmp/deps

COPY src/ ./src/
# --inexact: non rimuovere le librerie delle skill installate da deps/pip.txt (non sono nel lock)
RUN uv sync --no-dev --inexact \
    && find /app/.venv/lib/python*/site-packages -type d -name __pycache__ -prune -exec rm -rf {} +

# utente non-root. src/ e .venv restano di root (il codice generato non puo' modificarli);
# scrivibili solo data/ (DB, stato), workspace/ (file dell'agente) e skills/ (installazione da chat)
RUN useradd -m -u 1000 picobot && mkdir -p /app/data /app/workspace /app/skills \
    && chown picobot /app/data /app/workspace /app/skills
USER picobot
ENV PATH="/app/.venv/bin:$PATH" DATA_DIR=/app/data WORKSPACE_DIR=/app/workspace SKILLS_DIR=/app/skills API_HOST=0.0.0.0

EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s CMD curl -fs http://localhost:8000/health || exit 0
CMD ["python", "-m", "picobot", "serve"]
