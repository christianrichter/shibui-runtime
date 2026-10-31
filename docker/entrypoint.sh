#!/bin/bash
set -e

if [ -z "$GITHUB_TOKEN" ]; then
    echo "Error: GITHUB_TOKEN environment variable is required"
    exit 1
fi

if [ -z "$GITLAB_TOKEN" ]; then
    echo "Error: GITLAB_TOKEN environment variable is required"
    exit 1
fi

# Configure git credentials and identity
git config --global url."https://x-access-token:${GITHUB_TOKEN}@github.com/".insteadOf "https://github.com/"
git config --global --add url."https://x-access-token:${GITHUB_TOKEN}@github.com/".insteadOf "git@github.com:"
git config --global url."https://oauth2:${GITLAB_TOKEN}@gitlab.com/".insteadOf "https://gitlab.com/"
git config --global user.name "Claude"
git config --global user.email "claude@shibui.finance"

WORK_DIR=/home/richter/work/shibui
mkdir -p "$WORK_DIR"

declare -A REPO_URLS=(
    [shibuihq]="https://github.com/Shibui-Finance/shibuihq.git"
    [gamble]="https://gitlab.com/stock2market/gamble.git"
    [gamble2sql]="https://gitlab.com/stock2market/gamble2sql.git"
    [runtime]="https://gitlab.com/stock2market/runtime.git"
)

for repo in shibuihq gamble gamble2sql runtime; do
    repo_path="$WORK_DIR/$repo"
    if [ -d "$repo_path/.git" ]; then
        echo "Pulling $repo..." >&2
        git -C "$repo_path" fetch --progress >&2
        git -C "$repo_path" reset --hard FETCH_HEAD >&2
    else
        echo "Cloning $repo (not pre-cloned in image)..." >&2
        git clone --depth 1 --progress "${REPO_URLS[$repo]}" "$repo_path" >&2
    fi
    shared_repo_dir="/shared_runner/$repo"
    mkdir -p "$shared_repo_dir"
    ln -sfn "$shared_repo_dir" "$repo_path/local_state"
    if [ -f "$repo_path/Makefile" ]; then
        echo "Running make init for $repo..." >&2
        make -C "$repo_path" init >&2
    fi
done

# Workspace rules: same layout as the host, where work/shibui/CLAUDE.md links to
# shibuihq's WORKSPACE.md and loads as the ancestor CLAUDE.md in every repo.
ln -sfn shibuihq/WORKSPACE.md "$WORK_DIR/CLAUDE.md"

echo "Installing Claude plugins..."
claude plugin marketplace add Shibui-Finance/shibui-workflow
claude plugin install --scope user shibui-workflow@shibui-workflow

mkdir -p /home/richter/.claude/projects

exec "$@"
