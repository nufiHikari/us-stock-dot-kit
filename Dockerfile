FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml requirements.txt README.md ./
COPY tvdot ./tvdot
COPY alerts.example.json ./alerts.json

RUN pip install --no-cache-dir -e ".[mcp]"

ENV PORT=8000
EXPOSE 8000

CMD ["python", "-m", "tvdot.mcp_server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000"]
