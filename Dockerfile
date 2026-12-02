# Web service: API + dashboard. Works on any free container host (the port comes from $PORT).
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FOREMAN_DB=/tmp/foreman/foreman.db
WORKDIR /app
COPY pyproject.toml README.md ./
COPY foreman ./foreman
COPY bench ./bench
RUN pip install --no-cache-dir . && useradd -m runner && mkdir -p /tmp/foreman && chown runner /tmp/foreman
USER runner
EXPOSE 7860
CMD ["sh", "-c", "uvicorn foreman.api:app --host 0.0.0.0 --port ${PORT:-7860}"]
