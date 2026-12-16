FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOME=/data/home SE_AVOID_STATS=true

# Debian installs a matched Chromium/driver pair. apt versions are captured in
# /app/image-versions.txt; rebuilds can change them, so promote the tested image digest.
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium chromium-driver ca-certificates fonts-liberation \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 collector \
    && useradd --uid 10001 --gid 10001 --create-home collector \
    && mkdir -p /app /data /input && chown collector:collector /data
WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check \
    && python -m pip freeze > /app/requirements.resolved.txt \
    && (chromium --version && chromedriver --version) > /app/image-versions.txt
# Chromium's Debian sandbox helper is only recommended by the browser package;
# install it explicitly because this image disables apt's recommended packages.
RUN apt-get update && apt-get install -y --no-install-recommends chromium-sandbox \
    && rm -rf /var/lib/apt/lists/*
COPY collector ./collector
COPY config ./config
COPY tests ./tests
COPY tools/receive_bundle.py tools/bundle_validation.py tools/validation_records.py ./tools/
COPY core_provenance.json ./
USER 10001:10001
ENTRYPOINT ["python", "-m", "collector.cli"]
CMD ["supervise", "--config", "/app/config/collector.json", "--cooldown-seconds", "300"]
