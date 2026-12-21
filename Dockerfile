FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY backend/src ./backend/src
COPY mcp_server ./mcp_server
COPY data ./data
COPY scripts ./scripts
COPY migrations ./migrations
RUN pip install --no-cache-dir .
ENV DATA_DIR=/app/data PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["uvicorn", "claimsense.main:app", "--host", "0.0.0.0", "--port", "8000"]
