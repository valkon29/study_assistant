FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/services/app

WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends graphviz fonts-dejavu-core fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
COPY services/app/requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY services/app/study_assistant services/app/study_assistant
COPY services/db/migrations services/db/migrations
RUN mkdir -p /app/study-blobs && chown 10001:10001 /app/study-blobs

USER 10001:10001
CMD ["python", "-m", "study_assistant"]
