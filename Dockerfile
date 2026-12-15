# The sandbox image: one container per step runs the agent against /work.
# The Claude Agent SDK wheel bundles the Claude Code CLI, so no Node install is needed.
# Bun runs mulch (`ml`), so the agent can read and record lessons inside the container.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git bash ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*'

COPY --from=oven/bun:1 /usr/local/bin/bun /usr/local/bin/bun
ENV BUN_INSTALL=/opt/bun PATH=/opt/bun/bin:$PATH
RUN bun install -g @os-eco/mulch-cli@0.11.0 && chmod -R a+rX /opt/bun

WORKDIR /opt/dar
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

WORKDIR /work
ENTRYPOINT ["python", "-m", "durable_agent_runner.runner"]
