# Optional registry prefix for the base image (e.g. docker.arvancloud.ir/library/). Must end with a slash.
ARG REGISTRY=
FROM ${REGISTRY}python:3.12-slim

ARG PIP_INDEX_URL=
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN if [ -n "$PIP_INDEX_URL" ]; then pip install --index-url "$PIP_INDEX_URL" -r requirements.txt; else pip install -r requirements.txt; fi

COPY . .
RUN python scripts/compile_messages.py \
 && DJANGO_SECRET_KEY=build-only python manage.py collectstatic --noinput \
 && chmod +x docker/entrypoint.sh \
 && useradd --system --uid 10001 --home /app stp \
 && mkdir -p /data/media && chown -R stp /data /app/staticfiles

USER stp
ENV MEDIA_ROOT=/data/media
EXPOSE 8000
ENTRYPOINT ["docker/entrypoint.sh"]
CMD ["web"]
