FROM python:3.12-slim-bookworm

WORKDIR /app
COPY agent/requirements.txt agent/requirements.txt
RUN python -m pip install --no-cache-dir -r agent/requirements.txt \
    && groupadd --gid 10001 agent \
    && useradd --no-log-init --uid 10001 --gid 10001 --no-create-home agent \
    && mkdir -p /var/lib/opencode-stats-agent /app/agent/scripts \
    && touch /var/lib/opencode-stats-agent/.volume-owner \
    && chown -R agent:agent /var/lib/opencode-stats-agent \
    && chmod 700 /var/lib/opencode-stats-agent

COPY agent/__init__.py agent/client.py agent/policy.py agent/runtime.py \
     agent/protocol.py agent/model_library.py agent/llama_server_controller.py \
     agent/llama_server_supervisor.py agent/
COPY agent/scripts/llama_supervisor.py agent/scripts/container_start.py agent/scripts/

USER agent
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "agent.scripts.container_start"]
