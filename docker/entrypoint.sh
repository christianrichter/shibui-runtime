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
git config --global url."https://oauth2:${GITLAB_TOKEN}@gitlab.com/".insteadOf "https://gitlab.com/"
git config --global user.name "Claude"
git config --global user.email "claude@shibui.finance"

WORK_DIR=/home/richter/work/shibui
mkdir -p "$WORK_DIR"

declare -A REPO_URLS=(
    [shibuihq]="https://github.com/Shibui-Finance/shibuihq.git"
    [gamble]="https://gitlab.com/chrrichter/gamble.git"
    [gamble2sql]="https://gitlab.com/stock2market/gamble2sql.git"
    [runtime]="https://github.com/Shibui-Finance/runtime.git"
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
    if [ -f "$repo_path/Makefile" ]; then
        echo "Running make init for $repo..." >&2
        make -C "$repo_path" init >&2
    fi
done

echo "Mounting Nextcloud..."
mkdir -p /home/richter/Nextcloud/claude
OBSCURED_PASS=$(rclone obscure "$NEXTCLOUD_PASS")
sudo rclone mount :webdav:/claude /home/richter/Nextcloud/claude \
    --webdav-url "https://api.crichter.io/remote.php/dav/files/$NEXTCLOUD_USER" \
    --webdav-user "$NEXTCLOUD_USER" \
    --webdav-pass "$OBSCURED_PASS" \
    --vfs-cache-mode full --vfs-write-back 0s --rc \
    --allow-other --uid 1000 --gid 1000 &

echo "Waiting for Nextcloud mount..."
MOUNT_TIMEOUT=30
MOUNT_ELAPSED=0
while ! mountpoint -q /home/richter/Nextcloud/claude; do
    if [ "$MOUNT_ELAPSED" -ge "$MOUNT_TIMEOUT" ]; then
        echo "Error: Nextcloud mount timed out after ${MOUNT_TIMEOUT}s"
        exit 1
    fi
    sleep 0.5
    MOUNT_ELAPSED=$((MOUNT_ELAPSED + 1))
done
echo "Nextcloud mounted (${MOUNT_ELAPSED} attempts)"

echo "Linking Nextcloud Claude config..."
ln -sf /home/richter/Nextcloud/claude/projects /home/richter/.claude/projects
ln -sf /home/richter/Nextcloud/claude/settings.json /home/richter/.claude/settings.json

echo "Installing Claude plugins..."
claude plugin marketplace add Shibui-Finance/shibui-workflow

# Ensure rclone sync + unmount runs on any exit (error, signal, normal)
CMD_EXIT=0
cleanup() {
    echo "Waiting for rclone uploads to complete..."
    while true; do
        stats=$(rclone rc vfs/stats 2>/dev/null) || break
        in_progress=$(echo "$stats" | jq '.diskCache.uploadsInProgress // 0')
        queued=$(echo "$stats" | jq '.diskCache.uploadsQueued // 0')
        [ "$in_progress" -eq 0 ] && [ "$queued" -eq 0 ] && break
        echo "  uploads: in_progress=$in_progress queued=$queued"
        sleep 1
    done
    fusermount -u /home/richter/Nextcloud/claude 2>/dev/null || true
    echo "Done."
    exit $CMD_EXIT
}
trap cleanup EXIT

"$@" || CMD_EXIT=$?
