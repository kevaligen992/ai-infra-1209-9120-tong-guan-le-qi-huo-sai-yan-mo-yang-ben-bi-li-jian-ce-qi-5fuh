FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    BRASS_AB_DB_PATH=/app/data/brass_horn_ab.sqlite

WORKDIR /app

COPY pyproject.toml requirements.txt ./
COPY src ./src
COPY configs ./configs
COPY sample_data ./sample_data

RUN mkdir -p /app/data

COPY tests ./tests
EXPOSE 8000

CMD ["python3", "-m", "brass_horn_ab.server", "--host", "0.0.0.0", "--port", "8000"]
