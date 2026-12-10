# Build context is the heal-vlmd-AI-pipeline repo root (see vlmd-app's
# docker-compose.yml), not this directory — the server imports the pipeline
# modules at the repo root directly, so they have to be in the image.
FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The server runs as an unprivileged user, so a caller who gets past path
# confinement, or a flaw in a file parser, can't rewrite the code, the prompts
# or the installed packages, which stay owned by root. The user can write only
# where the tools write: /data, which it owns, and formats/, where
# save_format_mapping saves a study's format (for as long as the container
# lives, as before). formats/ stays owned by root, group-writable by the user
# and sticky, so the user can add a file there but not delete or rename the
# shipped ones: the sticky bit doesn't hold against the directory's owner.
# The ids are fixed and numeric so Kubernetes' runAsNonRoot can check them, and
# so other containers sharing the /data volume can run as the same user:
# vlmd-app's ai-pipeline creates each upload's directory, and the tools write
# next to it.
RUN groupadd --system --gid 10001 vlmd \
    && useradd --system --uid 10001 --gid vlmd --no-create-home --shell /usr/sbin/nologin vlmd

COPY . .
RUN mkdir -p /data && chown vlmd:vlmd /data \
    && chown root:vlmd /app/formats && chmod 1775 /app/formats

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

USER 10001:10001

CMD ["python", "-m", "mcp_server.server"]
