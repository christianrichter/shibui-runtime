# Build: make build (docker build -t shibui-runtime .)
FROM ubuntu:24.04

# Add external repos (Node.js, Kubernetes, GitHub CLI, ppa:mubiinc/ruby). kubectl from the Kubernetes apt repository of
# v1.36, which fits clusters 1.35 to 1.37 (factory k8s R5): kubectl supports one minor version of skew, and the
# starter's k8s backend runs it against the cluster (starter R12). ppa:mubiinc/ruby's signing key comes from Ubuntu's
# keyserver by its fingerprint, pinned here as Launchpad's API gives it (`signing_key_fingerprint` of
# ~mubiinc/+archive/ubuntu/ruby); the build fails unless the download holds exactly that one primary key (worker D39)
ARG RUBY_PPA_FINGERPRINT=AC06977C32894BE3E1938A0CEEC3C05259928381
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl ca-certificates gnupg && \
    curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && \
    curl -fsSL https://pkgs.k8s.io/core:/stable:/v1.36/deb/Release.key | gpg --dearmor -o /etc/apt/keyrings/kubernetes-apt-keyring.gpg && \
    echo "deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/v1.36/deb/ /" > /etc/apt/sources.list.d/kubernetes.list && \
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null && \
    chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg && \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list && \
    printf 'Package: gh\nPin: origin cli.github.com\nPin-Priority: 1001\n' > /etc/apt/preferences.d/github-cli && \
    curl -fsSL -o /tmp/mubiinc-ruby.asc "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x${RUBY_PPA_FINGERPRINT}" && \
    { [ "$(gpg --show-keys --with-colons /tmp/mubiinc-ruby.asc | grep -A1 '^pub:' | grep '^fpr:' | cut -d: -f10)" = "${RUBY_PPA_FINGERPRINT}" ] || \
      { echo "the key from keyserver.ubuntu.com is not exactly the one primary key ${RUBY_PPA_FINGERPRINT}" >&2; exit 1; }; } && \
    gpg --dearmor -o /etc/apt/keyrings/mubiinc-ruby.gpg /tmp/mubiinc-ruby.asc && rm /tmp/mubiinc-ruby.asc && \
    chmod go+r /etc/apt/keyrings/mubiinc-ruby.gpg && \
    echo "deb [signed-by=/etc/apt/keyrings/mubiinc-ruby.gpg] https://ppa.launchpadcontent.net/mubiinc/ruby/ubuntu noble main" > /etc/apt/sources.list.d/mubiinc-ruby.list

# Install all apt packages. tini is the first process of the long-running containers and the workers (`tini --`,
# factory k8s D18)
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ubuntu-standard \
        build-essential \
        software-properties-common \
        git jq ripgrep bc sudo openssh-client unzip zip less \
        gh \
        nodejs \
        kubectl \
        tini \
        ruby3.4 \
        python3-pip python3-dev python3-venv && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# Ruby 3.4 for a target repo's jobs (a Jekyll site): their `make init` installs the site's gems with bundler, some of
# which compile native extensions against Ruby's headers, and they check a change with `bundle exec jekyll build`. 3.4
# is the minor version Amplify and the site's CI build with; Ubuntu 24.04's is 3.2. The package is named by its minor
# version, not an exact build, since the PPA publishes only its newest one; it holds `ruby`, `bundle` and `gem` in
# /usr/bin and Ruby's headers, with no headers package of its own. The build fails unless `ruby` is 3.4, `bundle` runs
# and ruby.h is there. The image holds no gems: each job's `make init` installs its repo's own into its clone (Nov 22
# 2026; worker D39)
RUN { ruby -v | grep '^ruby 3\.4\.' || { echo "ruby -v is not 3.4: $(ruby -v)" >&2; exit 1; }; } && \
    { bundle -v || { echo "bundle -v failed" >&2; exit 1; }; } && \
    { test -f "$(ruby -e 'print RbConfig::CONFIG["rubyhdrdir"]')/ruby.h" || \
      { echo "no ruby.h under $(ruby -e 'print RbConfig::CONFIG["rubyhdrdir"]')" >&2; exit 1; }; }

# glab from GitLab's release, not Ubuntu's package: Ubuntu 24.04's glab 1.36.0 fails API calls such as `glab mr create`
# and `glab ci status` with "rate: Wait(n=1) exceeds limiter's burst 0" (playbooks I2, Nov 3 2026), and no apt repo
# tracks glab's releases (the release's .deb was chosen). The version and the .deb's SHA-256, from the release's
# checksums.txt, are pinned: an upgrade changes both. gh comes from GitHub's repo above, pinned over Ubuntu's
ARG GLAB_VERSION=1.128.0
ARG GLAB_SHA256=b42db1c339cb66df2dbdaf190b8c4e359cb2ea3f7ac53e46302b04777f2cf405
RUN curl -fsSL -o /tmp/glab.deb \
        "https://gitlab.com/gitlab-org/cli/-/releases/v${GLAB_VERSION}/downloads/glab_${GLAB_VERSION}_linux_amd64.deb" && \
    echo "${GLAB_SHA256}  /tmp/glab.deb" | sha256sum -c - && \
    dpkg -i /tmp/glab.deb && rm /tmp/glab.deb && \
    { glab --version | grep -q "^glab ${GLAB_VERSION} " || \
      { echo "glab --version is not ${GLAB_VERSION}: $(glab --version)" >&2; exit 1; }; }

# helm from its release tarball, for the factory's chart: a job's `make check` in runtime renders it with `helm
# template`. The version and the tarball's SHA-256, from get.helm.sh's .sha256sum, are pinned, the same as the
# workflow's (.github/workflows/ci.yml): an upgrade changes both, in both files
ARG HELM_VERSION=3.22.1
ARG HELM_SHA256=896cf63684a42a723d61c980369d6e588330927deb13676ca0d85006dd6da0ea
RUN curl -fsSL -o /tmp/helm.tar.gz "https://get.helm.sh/helm-v${HELM_VERSION}-linux-amd64.tar.gz" && \
    echo "${HELM_SHA256}  /tmp/helm.tar.gz" | sha256sum -c - && \
    tar xzf /tmp/helm.tar.gz -C /usr/local/bin --strip-components=1 linux-amd64/helm && \
    rm /tmp/helm.tar.gz && \
    { helm version --short | grep -q "^v${HELM_VERSION}+" || \
      { echo "helm version is not ${HELM_VERSION}: $(helm version --short)" >&2; exit 1; }; }

# A JDK 25 for the jobs that build the operator (operator D16, R21): they compile it and run `./gradlew check`, whose
# wrapper downloads Gradle. Eclipse Temurin's release tarball from GitHub, not a package from apt, its URL made from
# JDK_VERSION, Temurin's version with its build. The version and the tarball's SHA-256, from the release's .sha256.txt,
# are pinned, the same as the workflow's job `operator` (.github/workflows/ci.yml): an upgrade changes both, in both
# files, and operator/Dockerfile's TEMURIN_VERSION, the operator image's tag of the same JDK, the version with its `+`
# written `_`. JAVA_HOME's path holds no version, so an upgrade keeps it (worker D44)
ARG JDK_VERSION=25.0.5.1+2
ARG JDK_SHA256=760f91b22c3efc9bd1b64ff950598231be82928cc807e30691a0e7a2995a62c0
ENV JAVA_HOME=/opt/java/openjdk
ENV PATH="$JAVA_HOME/bin:$PATH"
RUN curl -fsSL -o /tmp/jdk.tar.gz \
        "https://github.com/adoptium/temurin25-binaries/releases/download/jdk-${JDK_VERSION%+*}%2B${JDK_VERSION#*+}/OpenJDK25U-jdk_x64_linux_hotspot_${JDK_VERSION%+*}_${JDK_VERSION#*+}.tar.gz" && \
    echo "${JDK_SHA256}  /tmp/jdk.tar.gz" | sha256sum -c - && \
    mkdir -p "$JAVA_HOME" && \
    tar xzf /tmp/jdk.tar.gz -C "$JAVA_HOME" --strip-components=1 --no-same-owner && \
    rm /tmp/jdk.tar.gz && \
    { java -version 2>&1 | grep -qF "Temurin-${JDK_VERSION} " || \
      { echo "java -version is not Temurin-${JDK_VERSION}: $(java -version 2>&1)" >&2; exit 1; }; } && \
    { javac -version || { echo "javac -version failed" >&2; exit 1; }; }

# uv, the version of the workflow's (.github/workflows/ci.yml); it meets the target repos' required-version floors
COPY --from=ghcr.io/astral-sh/uv:0.12.21 /uv /uvx /usr/local/bin/

# User setup
RUN userdel -r ubuntu && useradd -m -u 1000 -s /bin/bash factory && \
    usermod -aG sudo factory && echo "factory ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/factory && \
    mkdir -p /home/factory/.claude /home/factory/.local/bin /home/factory/.local/share && \
    chown -R factory:factory /home/factory/.claude /home/factory/.local

USER factory

# Install Claude Code (native installer), at a pinned version with auto-update off (factory worker R23): a session
# resumes reliably only on the version that wrote it. The build fails if the installed version isn't the pinned one
ARG CLAUDE_CODE_VERSION=2.1.316
ENV PATH="/home/factory/.local/bin:$PATH" DISABLE_AUTOUPDATER=1
RUN curl -fsSL https://claude.ai/install.sh | bash -s "${CLAUDE_CODE_VERSION}" && \
    { claude --version | grep -q "^${CLAUDE_CODE_VERSION} " || \
      { echo "claude --version is not ${CLAUDE_CODE_VERSION}: $(claude --version)" >&2; exit 1; }; } && \
    claude plugin marketplace add anthropics/claude-plugins-official && \
    claude plugin marketplace add anthropics/knowledge-work-plugins

# Install shibui-runtime package (system-wide so it works outside venvs), its dependencies at uv.lock's versions, the
# ones CI tested (factory worker R23): the lock exported with its hashes and installed, then the package without its
# dependencies. --no-cache, so the layer holds no uv cache (worker R23, D28). Only the files the build reads: never
# `COPY .`, which would bake .env.docker and the checkout into a layer (.dockerignore is the other guard)
COPY --chown=factory:factory pyproject.toml README.md uv.lock /tmp/runtime-pkg/
COPY --chown=factory:factory src /tmp/runtime-pkg/src
RUN uv export --project /tmp/runtime-pkg --frozen --no-dev --no-emit-project --no-cache -o /tmp/runtime-pkg/requirements.txt && \
    sudo uv pip install --system --break-system-packages --no-cache -r /tmp/runtime-pkg/requirements.txt && \
    sudo uv pip install --system --break-system-packages --no-cache --no-deps /tmp/runtime-pkg/ && \
    rm -rf /tmp/runtime-pkg/

# Claude config
COPY --chown=factory:factory docker/settings.json /home/factory/.claude/settings.json
COPY --chown=factory:factory docker/claude.json /home/factory/.claude.json

# The playbooks (playbooks R1, worker R23), which the orchestrator and the API load, and the factory's workspace file,
# which a worker writes above every job's repo (worker R31)
COPY --chown=factory:factory playbooks /opt/factory/playbooks
COPY --chown=factory:factory docker/workspace.md /opt/factory/workspace.md

WORKDIR /home/factory

# The factory worker (worker R23, R24): one job from factory.jobs.<pool>, then it exits
ENTRYPOINT ["python3", "-m", "shibui_runtime.factory.worker"]
