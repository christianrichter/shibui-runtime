# Build: docker build --secret id=env,src=.env.docker -t shibui-runtime .
FROM ubuntu:24.04

# Add external repos (Node.js, Kubernetes, GitHub CLI)
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl ca-certificates gnupg && \
    curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && \
    curl -fsSL https://pkgs.k8s.io/core:/stable:/v1.32/deb/Release.key | gpg --dearmor -o /etc/apt/keyrings/kubernetes-apt-keyring.gpg && \
    echo "deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/v1.32/deb/ /" > /etc/apt/sources.list.d/kubernetes.list && \
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null && \
    chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg && \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list

# Install all apt packages
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ubuntu-standard \
        build-essential \
        software-properties-common \
        git jq ripgrep sudo openssh-client zsh unzip zip less \
        glab gh \
        nodejs \
        kubectl \
        python3-pip python3-dev python3-venv && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# uv, the version of the CI builder image (disco-builder); it meets the target repos' required-version floors
COPY --from=ghcr.io/astral-sh/uv:0.12.21 /uv /uvx /usr/local/bin/

# User setup
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && userdel -r ubuntu && useradd -m -u 1000 -s /bin/zsh richter && \
    usermod -aG sudo richter && echo "richter ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/richter && \
    mkdir -p /home/richter/.claude /home/richter/.local/bin /home/richter/.local/share /shared_runner && \
    chown -R richter:richter /home/richter/.claude /home/richter/.local /shared_runner

USER richter

# Install Claude Code (native installer), at a pinned version with auto-update off (factory worker R23): a session
# resumes reliably only on the version that wrote it. The build fails if the installed version isn't the pinned one
ARG CLAUDE_CODE_VERSION=2.1.316
ENV PATH="/home/richter/.local/bin:$PATH" DISABLE_AUTOUPDATER=1
RUN curl -fsSL https://claude.ai/install.sh | bash -s "${CLAUDE_CODE_VERSION}" && \
    { claude --version | grep -q "^${CLAUDE_CODE_VERSION} " || \
      { echo "claude --version is not ${CLAUDE_CODE_VERSION}: $(claude --version)" >&2; exit 1; }; } && \
    claude plugin marketplace add anthropics/claude-plugins-official && \
    claude plugin marketplace add anthropics/knowledge-work-plugins

# Pre-cache MCP server packages (avoids download on first run)
RUN sudo npm install -g @modelcontextprotocol/server-postgres gemini-mcp-tool @upstash/context7-mcp && \
    uvx mcp-email-server@0.6.2 --help > /dev/null 2>&1 || true && \
    uvx mcp-atlassian@0.21.0 --help > /dev/null 2>&1 || true

# Pre-clone repos at build time; entrypoint.sh does git pull at runtime
RUN --mount=type=secret,id=env,uid=1000 \
    GITHUB_TOKEN=$(grep '^GITHUB_TOKEN=' /run/secrets/env | cut -d= -f2-) && \
    GITLAB_TOKEN=$(grep '^GITLAB_TOKEN=' /run/secrets/env | cut -d= -f2-) && \
    git config --global url."https://x-access-token:${GITHUB_TOKEN}@github.com/".insteadOf "https://github.com/" && \
    git config --global url."https://oauth2:${GITLAB_TOKEN}@gitlab.com/".insteadOf "https://gitlab.com/" && \
    mkdir -p /home/richter/work/shibui && \
    git clone https://github.com/Shibui-Finance/shibuihq.git /home/richter/work/shibui/shibuihq && \
    git clone https://gitlab.com/stock2market/gamble.git /home/richter/work/shibui/gamble && \
    git clone https://gitlab.com/stock2market/gamble2sql.git /home/richter/work/shibui/gamble2sql && \
    git clone https://gitlab.com/stock2market/runtime.git /home/richter/work/shibui/runtime && \
    git config --global --remove-section "url.https://x-access-token:${GITHUB_TOKEN}@github.com/" && \
    git config --global --remove-section "url.https://oauth2:${GITLAB_TOKEN}@gitlab.com/"

# Pre-install Python dependencies (entrypoint re-runs make init for deltas only)
RUN make -C /home/richter/work/shibui/shibuihq init && \
    make -C /home/richter/work/shibui/gamble init && \
    make -C /home/richter/work/shibui/gamble2sql init && \
    make -C /home/richter/work/shibui/runtime init

# The factory's uv package cache (worker D9, R23): a job's `make init` installs from ~/.cache/uv. Filled from shallow
# clones of the target repos that the same step deletes with their environments, so no layer keeps them. Until M2
# drops the pre-clones above, their `make init` fills the same cache already. UV_LINK_MODE=copy: a hardlink to a file
# of a lower layer copies it into this one (overlayfs), which duplicated the whole cache (931 MB)
RUN --mount=type=secret,id=env,uid=1000 \
    export UV_LINK_MODE=copy && \
    GITHUB_TOKEN=$(grep '^GITHUB_TOKEN=' /run/secrets/env | cut -d= -f2-) && \
    GITLAB_TOKEN=$(grep '^GITLAB_TOKEN=' /run/secrets/env | cut -d= -f2-) && \
    git config --global url."https://x-access-token:${GITHUB_TOKEN}@github.com/".insteadOf "https://github.com/" && \
    git config --global url."https://oauth2:${GITLAB_TOKEN}@gitlab.com/".insteadOf "https://gitlab.com/" && \
    fill=$(mktemp -d) && \
    git clone --depth 1 https://github.com/Shibui-Finance/shibuihq.git "$fill/shibuihq" && \
    git clone --depth 1 https://gitlab.com/stock2market/gamble.git "$fill/gamble" && \
    git clone --depth 1 https://gitlab.com/stock2market/gamble2sql.git "$fill/gamble2sql" && \
    git clone --depth 1 https://gitlab.com/stock2market/runtime.git "$fill/runtime" && \
    for repo in shibuihq gamble gamble2sql runtime; do make -C "$fill/$repo" init || exit 1; done && \
    rm -rf "$fill" && \
    git config --global --remove-section "url.https://x-access-token:${GITHUB_TOKEN}@github.com/" && \
    git config --global --remove-section "url.https://oauth2:${GITLAB_TOKEN}@gitlab.com/"

# Install shibui-runtime package (system-wide so it works outside venvs). Only the files the package build reads:
# never `COPY .`, which would bake .env.docker and the checkout into a layer (.dockerignore is the other guard)
COPY --chown=richter:richter pyproject.toml README.md /tmp/runtime-pkg/
COPY --chown=richter:richter src /tmp/runtime-pkg/src
RUN sudo uv pip install --system --break-system-packages /tmp/runtime-pkg/ && rm -rf /tmp/runtime-pkg/

# MCP config (Claude needs a file path to this)
COPY --chown=richter:richter docker/mcp-pipeline.json /home/richter/worker/

# Claude config. settings.json comes before the plugins: `claude plugin install --scope user` records the plugin in it
COPY --chown=richter:richter docker/settings.json /home/richter/.claude/settings.json

# Plugins at build time (factory worker D13, R23), so a job sees its image's plugins and nothing that changed since.
# shibui-workflow's marketplace is private: the step takes the GitHub token from the build secret, and its insteadOf
# rules don't outlive the step. The old pipeline's entrypoint still adds and installs it at every start
RUN --mount=type=secret,id=env,uid=1000 \
    GITHUB_TOKEN=$(grep '^GITHUB_TOKEN=' /run/secrets/env | cut -d= -f2-) && \
    git config --global url."https://x-access-token:${GITHUB_TOKEN}@github.com/".insteadOf "https://github.com/" && \
    git config --global --add url."https://x-access-token:${GITHUB_TOKEN}@github.com/".insteadOf "git@github.com:" && \
    claude plugin marketplace add Shibui-Finance/shibui-workflow && \
    claude plugin install --scope user shibui-workflow@shibui-workflow && \
    git config --global --remove-section "url.https://x-access-token:${GITHUB_TOKEN}@github.com/"

COPY --chown=richter:richter docker/claude.json /home/richter/.claude.json

# The factory's MCP catalog (worker D15, R14): a job gets the servers its tool policy names, from here
COPY --chown=richter:richter docker/mcp-servers.json /home/richter/factory/mcp-servers.json

WORKDIR /home/richter

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python3", "-m", "shibui_runtime.server.pipeline_worker"]
