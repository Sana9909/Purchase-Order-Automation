# One image for all eight services and the API. The command chooses what runs.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY web/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates clamav-daemon clamav-freshclam \
      libreoffice-calc-nogui libreoffice-writer-nogui fonts-liberation fonts-noto-core tini \
    && rm -rf /var/lib/apt/lists/*
COPY docker/clamd.conf /etc/clamav/clamd.conf
COPY docker/freshclam.conf /etc/clamav/freshclam.conf
WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
COPY pyproject.toml alembic.ini ./
COPY migrations ./migrations
COPY src ./src
RUN pip install --no-cache-dir --no-deps .
COPY --from=web /web/dist ./web/dist
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod 755 /entrypoint.sh && useradd --uid 10001 --create-home app \
    && mkdir -p /run/clamav && chown -R app /run/clamav /var/lib/clamav /var/log/clamav
USER app
ENV PYTHONUNBUFFERED=1 PORT=8080 HOME=/home/app
EXPOSE 8080
ENTRYPOINT ["tini", "-g", "--", "/entrypoint.sh"]
CMD ["api", "--port", "8080"]
