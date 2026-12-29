FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build
RUN pip wheel --wheel-dir /wheels \
    "numpy>=1.26.4" \
    "pandas>=2.2.2" \
    "pyarrow>=17.0.0" \
    "duckdb>=1.1.0" \
    "scipy>=1.14.0" \
    "psutil>=6.0.0"

FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    TMP=/tmp \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1

# Dedicated unprivileged UID/GID completely distinct from the API container user
RUN groupadd -g 65532 sandbox && useradd -u 65532 -g 65532 -M -s /usr/sbin/nologin sandbox

WORKDIR /sandbox
COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels /wheels/*.whl && rm -rf /wheels

COPY runner.py server.py ./
RUN chown -R 65532:65532 /sandbox

USER 65532:65532
EXPOSE 9000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9000/health')" || exit 1

CMD ["python", "/sandbox/server.py"]
