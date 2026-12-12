FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    CONTRACTOR_OPS_DATA_DIR=/app/data \
    CONTRACTOR_OPS_SEED_DEMO=true
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY frontend ./frontend
COPY mcp_server ./mcp_server
COPY examples ./examples
RUN useradd -m appuser && mkdir -p /app/data && chown -R appuser /app
USER appuser
VOLUME ["/app/data"]
EXPOSE 8000
HEALTHCHECK CMD sh -c "python -c \"import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/health')\"" || exit 1
CMD ["sh", "-c", "if [ \"$CONTRACTOR_OPS_SEED_DEMO\" = \"true\" ] && [ ! -f \"$CONTRACTOR_OPS_DATA_DIR/contractor_ops.db\" ]; then python -m backend.seed; fi && exec uvicorn backend.api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
