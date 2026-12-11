# The engine image: one image for engine-api and engine-worker (command: python -m engine.worker).
# Build: make image (the commit and the version from git), docker compose build, or
#   docker build --build-arg QTWIN_GIT_COMMIT=$(git rev-parse --short HEAD) --build-arg QTWIN_VERSION=0.0.1 .
# No setting and no secret is built in: they come from the environment when the container starts.
# The base image is pinned by digest (python:3.12-slim, Debian 13). To move it: docker pull python:3.12-slim, then
#   docker inspect --format '{{index .RepoDigests 0}}' python:3.12-slim
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# The commit is reported by GET /v1/health. The version, when given, must be the package's own version.
ARG QTWIN_GIT_COMMIT=unknown
ARG QTWIN_VERSION=
LABEL org.opencontainers.image.title="q-twin engine" \
      org.opencontainers.image.revision="${QTWIN_GIT_COMMIT}" \
      org.opencontainers.image.version="${QTWIN_VERSION}" \
      org.opencontainers.image.licenses="FSL-1.1-ALv2"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /app
# The dependencies, from the lock only (`make lock` writes it): pip refuses a file whose hash is not listed and
# installs nothing the lock does not name. The lock holds the `engine` and `sentry` extras, so error reports are
# switched on by their setting alone, and the build backend. No other package is installed: no plug-in.
COPY constraints/engine.txt ./constraints/engine.txt
RUN pip install --require-hashes --no-deps -r constraints/engine.txt
COPY pyproject.toml ./
COPY engine ./engine
COPY qmemory_sim ./qmemory_sim
COPY studies ./studies
COPY theme ./theme
# The project itself, built with the locked backend and nothing fetched; `pip check` stops the build when the lock
# no longer fits pyproject.toml.
RUN pip install --no-deps --no-build-isolation --no-index . \
    && pip check \
    && rm -rf build ./*.egg-info \
    && python -c "import sys, engine; v = sys.argv[1]; \
sys.exit(f'QTWIN_VERSION {v} is not the package version {engine.__version__}' if v not in ('', engine.__version__) \
else None)" "${QTWIN_VERSION}"
COPY alembic.ini ./
COPY migrations ./migrations

# A user without a login and without root rights. /data is the data folder, a volume in compose.yaml.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin engine \
    && mkdir /data && chown engine:engine /data
USER engine
ENV QTWIN_GIT_COMMIT=${QTWIN_GIT_COMMIT} \
    QTWIN_DATA=/data

EXPOSE 8000
# engine-api: bring the database to the latest migration once, then serve with QTWIN_API_PROCESSES processes
# (engine.serve checks the settings first). engine-worker sets its own command.
CMD ["sh", "-c", "alembic upgrade head && exec python -m engine.serve"]
