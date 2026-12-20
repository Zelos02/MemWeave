ARG PYTHON_IMAGE=python:3.13-slim
FROM ${PYTHON_IMAGE} AS builder
ARG PIP_EXTRA_ARGS=""
WORKDIR /build
RUN python -m venv /opt/venv
COPY pyproject.toml build_backend.py MANIFEST.in LICENSE ./
COPY docs/PYPI_README.md docs/
COPY src/ src/
RUN /opt/venv/bin/pip install --no-cache-dir ${PIP_EXTRA_ARGS} ".[postgres]"

FROM ${PYTHON_IMAGE} AS runtime
RUN groupadd --gid 10001 memweave \
    && useradd --no-create-home --home-dir /data --uid 10001 --gid 10001 --shell /usr/sbin/nologin memweave \
    && install -d -m 0700 -o memweave -g memweave /data
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MEMWEAVE_SQLITE_PATH=/data/memweave.db QDRANT_PATH=/data/qdrant
USER memweave
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["/opt/venv/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=3).close()"]
ENTRYPOINT ["memweave"]
CMD ["--host", "0.0.0.0", "--port", "8000"]
