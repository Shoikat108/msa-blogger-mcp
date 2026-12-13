# Stage 1: Build wheel artifact in an isolated builder image
FROM python:3.12-slim AS builder

WORKDIR /build
RUN pip install --no-cache-dir build setuptools wheel

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN python -m build --wheel --outdir /wheels

# Stage 2: Minimal non-root production runtime
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8765 \
    BLOGGER_DATA_DIR=/data

# Create unprivileged group/user (UID 10001) and owned data volume directory
RUN groupadd --gid 10001 mcpuser \
    && useradd --uid 10001 --gid mcpuser --create-home --shell /usr/sbin/nologin mcpuser \
    && mkdir -p /data \
    && chown -R mcpuser:mcpuser /data

COPY --from=builder /wheels/*.whl /tmp/wheels/
RUN pip install --no-cache-dir /tmp/wheels/*.whl && rm -rf /tmp/wheels

WORKDIR /home/mcpuser
USER mcpuser

VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os, urllib.request; p=os.getenv('PORT','8765'); t=os.getenv('MCP_HTTP_AUTH_TOKEN') or os.getenv('MCP_API_KEY',''); req=urllib.request.Request(f'http://127.0.0.1:{p}/health', headers={'Authorization': f'Bearer {t}'}); urllib.request.urlopen(req, timeout=3)" || exit 1

ENTRYPOINT ["msa-blogger-mcp"]
CMD ["--transport", "http", "--host", "0.0.0.0", "--port", "8765"]
