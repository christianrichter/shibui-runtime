# Build: docker build --secret id=env,src=.env.docker -t shibui-runtime .
FROM ubuntu:24.04

# Add external repos (Node.js, Kubernetes, GitHub CLI, Docker)
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl ca-certificates gnupg && \
    curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && \
    curl -fsSL https://pkgs.k8s.io/core:/stable:/v1.32/deb/Release.key | gpg --dearmor -o /etc/apt/keyrings/kubernetes-apt-keyring.gpg && \
    echo "deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/v1.32/deb/ /" > /etc/apt/sources.list.d/kubernetes.list && \
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null && \
    chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg && \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list && \
    printf 'Package: gh\nPin: origin cli.github.com\nPin-Priority: 1001\n' > /etc/apt/preferences.d/github-cli && \
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc && \
    chmod a+r /etc/apt/keyrings/docker.asc && \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list

# Install all apt packages. The Docker CLI and its compose plugin (factory starter R11): the starter runs `docker compose
# run` per worker through the host's socket, which no other service gets; the API, the orchestrator and a worker have
# the CLI but no socket
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ubuntu-standard \
        build-essential \
        software-properties-common \
        git jq ripgrep sudo openssh-client zsh unzip zip less \
        gh \
        nodejs \
        kubectl \
        docker-ce-cli docker-compose-plugin \
        python3-pip python3-dev python3-venv && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# glab from GitLab's release, not Ubuntu's package: Ubuntu 24.04's glab 1.36.0 fails API calls such as `glab mr create`
# and `glab ci status` with "rate: Wait(n=1) exceeds limiter's burst 0" (playbooks I2, Nov 3 2026), and no apt repo
# tracks glab's releases (Christian chose the release's .deb). The version and the .deb's SHA-256, from the release's
# checksums.txt, are pinned: an upgrade changes both. gh comes from GitHub's repo above, pinned over Ubuntu's
ARG GLAB_VERSION=1.128.0
ARG GLAB_SHA256=b42db1c339cb66df2dbdaf190b8c4e359cb2ea3f7ac53e46302b04777f2cf405
RUN curl -fsSL -o /tmp/glab.deb \
        "https://gitlab.com/gitlab-org/cli/-/releases/v${GLAB_VERSION}/downloads/glab_${GLAB_VERSION}_linux_amd64.deb" && \
    echo "${GLAB_SHA256}  /tmp/glab.deb" | sha256sum -c - && \
    dpkg -i /tmp/glab.deb && rm /tmp/glab.deb && \
    { glab --version | grep -q "^glab ${GLAB_VERSION} " || \
      { echo "glab --version is not ${GLAB_VERSION}: $(glab --version)" >&2; exit 1; }; }

# uv, the version of the CI builder image (disco-builder); it meets the target repos' required-version floors
COPY --from=ghcr.io/astral-sh/uv:0.12.21 /uv /uvx /usr/local/bin/

# User setup
RUN userdel -r ubuntu && useradd -m -u 1000 -s /bin/zsh richter && \
    usermod -aG sudo richter && echo "richter ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/richter && \
    mkdir -p /home/richter/.claude /home/richter/.local/bin /home/richter/.local/share && \
    chown -R richter:richter /home/richter/.claude /home/richter/.local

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

# The factory's uv package cache (worker D9, R23): a job's `make init` installs from ~/.cache/uv. Filled from shallow
# clones of the target repos (the same list as REPO_URLS in factory/worker/repo.py; a test checks it), each one's
# `make init`, then the clones deleted with their environments in the same step, so no layer keeps them
RUN --mount=type=secret,id=env,uid=1000 \
    GITHUB_TOKEN=$(grep '^GITHUB_TOKEN=' /run/secrets/env | cut -d= -f2-) && \
    GITLAB_TOKEN=$(grep '^GITLAB_TOKEN=' /run/secrets/env | cut -d= -f2-) && \
    git config --global url."https://x-access-token:${GITHUB_TOKEN}@github.com/".insteadOf "https://github.com/" && \
    git config --global url."https://oauth2:${GITLAB_TOKEN}@gitlab.com/".insteadOf "https://gitlab.com/" && \
    fill=$(mktemp -d) && \
    git clone --depth 1 https://github.com/Shibui-Finance/shibuihq.git "$fill/shibuihq" && \
    git clone --depth 1 https://gitlab.com/stock2market/gamble.git "$fill/gamble" && \
    git clone --depth 1 https://gitlab.com/stock2market/gamble2sql.git "$fill/gamble2sql" && \
    git clone --depth 1 https://gitlab.com/stock2market/runtime.git "$fill/runtime" && \
    for repo in "$fill"/*; do make -C "$repo" init || exit 1; done && \
    rm -rf "$fill" && \
    git config --global --remove-section "url.https://x-access-token:${GITHUB_TOKEN}@github.com/" && \
    git config --global --remove-section "url.https://oauth2:${GITLAB_TOKEN}@gitlab.com/"

# Install shibui-runtime package (system-wide so it works outside venvs). Only the files the package build reads:
# never `COPY .`, which would bake .env.docker and the checkout into a layer (.dockerignore is the other guard)
COPY --chown=richter:richter pyproject.toml README.md /tmp/runtime-pkg/
COPY --chown=richter:richter src /tmp/runtime-pkg/src
RUN sudo uv pip install --system --break-system-packages /tmp/runtime-pkg/ && rm -rf /tmp/runtime-pkg/

# Claude config. settings.json comes before the plugins: `claude plugin install --scope user` records the plugin in it
COPY --chown=richter:richter docker/settings.json /home/richter/.claude/settings.json

# Plugins at build time (factory worker D13, R23), so a job sees its image's plugins and nothing that changed since.
# shibui-workflow's marketplace is private: the step takes the GitHub token from the build secret, and its insteadOf
# rules don't outlive the step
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

# The playbooks (playbooks R1, worker R23), which the orchestrator and the API load, and the factory's workspace file,
# which a worker writes above the repo with the shared rules of the task's pinned shibuihq commit (worker R31)
COPY --chown=richter:richter playbooks /home/richter/factory/playbooks
COPY --chown=richter:richter docker/workspace.md /home/richter/factory/workspace.md

WORKDIR /home/richter

# The factory worker (worker R23, R24): one job from factory.jobs.<pool>, then it exits
ENTRYPOINT ["python3", "-m", "shibui_runtime.factory.worker"]
