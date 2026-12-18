FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY backend/requirements.txt backend/requirements.lock backend/
RUN pip install --no-cache-dir -r backend/requirements.lock \
    && useradd --create-home --uid 10001 agentwatch
COPY backend backend
COPY scripts scripts
COPY agents agents
COPY pyproject.toml .
USER agentwatch
CMD ["python", "-m", "uvicorn", "backend.app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
