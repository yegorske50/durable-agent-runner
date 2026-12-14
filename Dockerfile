# The sandbox image: one container per step runs the agent against /work.
# The Claude Agent SDK wheel bundles the Claude Code CLI, so no Node install is needed.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git bash ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*'

WORKDIR /opt/dar
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

WORKDIR /work
ENTRYPOINT ["python", "-m", "durable_agent_runner.runner"]
