# Build context is the heal-vlmd-AI-pipeline repo root (see vlmd-app's
# docker-compose.yml), not this directory — the server imports the pipeline
# modules at the repo root directly, so they have to be in the image.
FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# 0.0.0.0, unlike server.py's 127.0.0.1 default: inside a container, loopback
# can't be reached from the ai-pipeline container that calls this server. Keep
# it private by not publishing the port beyond the host's loopback
# (docker-compose) and by a ClusterIP Service with no ingress (Helm).
# /data is the volume this container shares with ai-pipeline; every path a
# tool is given must be under it. MCP_ALLOWED_HOSTS is deliberately not set
# here: the name callers use depends on the deployment, so set it there.
ENV MCP_SERVER_HOST=0.0.0.0 \
    MCP_SERVER_PORT=8090 \
    MCP_DATA_ROOT=/data

EXPOSE 8090

CMD ["python", "-m", "mcp_server.server"]
