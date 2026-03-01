FROM python:3.11-slim

# Minimal system deps for cryptography + Reticulum
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        libffi-dev \
        libsodium-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Create data directories (in-memory only, no SQLite)
RUN mkdir -p /app/data

# Default env vars (overridden per-node in docker-compose)
ENV GZ_NODE_ID="node-001" \
    GZ_NODE_NAME="Default Node" \
    GZ_NODE_ROLE="garden" \
    GZ_FALKOR_HOST="falkordb" \
    GZ_FALKOR_PORT="6379" \
    GZ_GRAPHITI_GROUP="ahupuaa" \
    GZ_MESH_MODE="tcp_client" \
    GZ_MESH_TCP_HOST="0.0.0.0" \
    GZ_MESH_TCP_PORT="4242" \
    GZ_MONITOR_PORT="8080" \
    GZ_MONITOR_ENABLED="true" \
    GZ_RNS_CONFIG_DIR="/app/data/rns" \
    PYTHONUNBUFFERED="1"

EXPOSE 4242 8080

CMD ["python", "main.py"]
