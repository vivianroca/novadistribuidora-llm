FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# El contexto excluye .env y los insumos oficiales mediante .dockerignore.
COPY pyproject.toml ./
COPY app ./app
RUN python -m pip install --no-cache-dir .

EXPOSE 8000

CMD ["python", "-m", "app.main"]
