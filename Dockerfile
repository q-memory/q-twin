# The engine image: one image for engine-api and engine-worker (the worker arrives with the job queue).
# Build: docker compose build, or
#   docker build --build-arg QTWIN_GIT_COMMIT=$(git rev-parse --short HEAD) --build-arg QTWIN_VERSION=0.0.1 .
# No setting and no secret is built in: they come from the environment when the container starts.
FROM python:3.12-slim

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
COPY pyproject.toml ./
COPY engine ./engine
COPY qmemory_sim ./qmemory_sim
COPY studies ./studies
RUN pip install ".[engine]" \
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
# engine-api: bring the database to the latest migration, then serve. The worker will use its own command.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn engine.app:create_app --factory --host 0.0.0.0 --port 8000"]
