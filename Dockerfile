FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE run.py ./
COPY src ./src

RUN pip install --no-cache-dir .

ENV HOST=0.0.0.0
ENV PORT=8765
ENV BLOGGER_DATA_DIR=/data

VOLUME ["/data"]
EXPOSE 8765

CMD ["sh", "-c", "msa-blogger-mcp --transport http --host ${HOST} --port ${PORT}"]
