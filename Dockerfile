FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md requirements.lock ./
COPY src ./src
RUN python -m pip install -c requirements.lock . && mkdir -p /app/storage/uploads && chown -R 10001:10001 /app/storage
COPY alembic.ini ./
COPY alembic ./alembic
COPY scripts ./scripts
COPY seeds ./seeds
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "neareast_api.main:createApp", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-access-log"]
