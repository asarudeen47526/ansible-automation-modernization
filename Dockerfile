# Build:  docker build -t aapconv:2.0.0 .
# Web:    docker run -p 8080:8080 -v aapconv-data:/data aapconv:2.0.0
# CLI:    docker run --rm -v "$PWD":/work -w /work aapconv:2.0.0 aapconv run -m repos.yml
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    AAPCONV_DATA_DIR=/data ANSIBLE_COLLECTIONS_PATH=/opt/collections \
    AAPCONV_CONFIG=/app/config/docker.yml
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY config/collections.yml /tmp/collections.yml
RUN ansible-galaxy collection install -r /tmp/collections.yml -p /opt/collections
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-deps .
COPY config ./config
# Pin the routing table of the installed ansible-core 2.16 + collections into the image.
RUN aapconv routing snapshot --out /app/config/routing-snapshot.json --collections-path /opt/collections
RUN useradd -u 10001 -m aapconv && mkdir -p /data && chown -R aapconv /data
USER aapconv
EXPOSE 8080
CMD ["aapconv", "serve", "--host", "0.0.0.0", "--port", "8080"]
