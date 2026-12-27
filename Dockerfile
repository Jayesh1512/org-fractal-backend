# org-fractal-backend — multi-stage image.
#
# Layout in the runtime stage (must mirror the repo, because
# app/src/modules.ts resolves modules/ relative to the parent of app/,
# and each module is spawned as `python3 src/main.py` with cwd set to
# the module's own directory):
#
#   /opt/org-fractal/app/dist/       compiled server (node dist/server.js)
#   /opt/org-fractal/app/node_modules/
#   /opt/org-fractal/modules/<module>/   all 10 lego modules, tests stripped
#   /data/                volume — ledger.jsonl (and ledger.sqlite) live here
#
# Python: bookworm ships 3.11. Every module is stdlib-only and compiles
# clean under 3.11 (a `compileall` gate below fails the build otherwise),
# so no newer interpreter is needed.

# ---- stage 1: build the TypeScript app ------------------------------------
FROM node:22-bookworm-slim AS build
WORKDIR /build/app
COPY app/package.json app/package-lock.json ./
RUN npm ci
COPY app/tsconfig.json ./
COPY app/src ./src
RUN npm run build

# ---- stage 2: production-only node_modules ---------------------------------
FROM node:22-bookworm-slim AS deps
WORKDIR /build/app
COPY app/package.json app/package-lock.json ./
RUN npm ci --omit=dev

# ---- stage 3: runtime -------------------------------------------------------
FROM node:22-bookworm-slim AS runtime

# python3 = 3.11 on bookworm: the module interpreter. Nothing else needed —
# the modules are stdlib-only (urllib, hashlib, json, ...).
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/org-fractal

COPY --from=deps  /build/app/node_modules app/node_modules
COPY --from=build /build/app/dist         app/dist
COPY app/package.json app/
COPY modules/ modules/

# Fail the build, not the first request, if any module file does not parse
# on the installed python3. Also warms __pycache__.
RUN python3 --version \
    && python3 -m compileall -q modules \
    && test "$(python3 -c 'import sys; print(sys.version_info >= (3, 11))')" = "True"

# Non-root runtime user. /data is owned by uid 10001 so a fresh named
# volume inherits writable ownership; for a host bind mount, chown it once
# on the host (see app/README.md, "Docker").
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --home-dir /nonexistent --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown -R app:app /data /opt/org-fractal

# The ledger default points at the volume, not the image layer.
ENV LEDGER_PATH=/data/ledger.jsonl \
    LEDGER_SQLITE_PATH=/data/ledger.sqlite

USER app
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD node -e "fetch('http://127.0.0.1:'+(process.env.PORT||8080)+'/api/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"

CMD ["node", "app/dist/server.js"]
