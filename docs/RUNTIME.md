# Claude Code Runtime

Docker image for running Claude Code with access to all Shibui repos, Nextcloud config sync, and development tooling.

## What the entrypoint does

1. Clones three repos into `/home/richter/work/shibui/`:
   - `shibuihq` from GitHub
   - `gamble` from GitLab
   - `gamble2sql` from GitLab
2. Mounts the Nextcloud `/claude` folder via WebDAV (rclone FUSE) at `/home/richter/Nextcloud/claude`
3. Runs the provided command

## Environment variables

Stored in `.env.docker` (not committed):

| Variable | Source | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | GitHub PAT | Clone shibuihq |
| `GITLAB_TOKEN` | GitLab PAT | Clone gamble, gamble2sql |
| `NEXTCLOUD_USER` | Nextcloud app password | WebDAV auth |
| `NEXTCLOUD_PASS` | Nextcloud app password | WebDAV auth |

## Build

```bash
docker build --network=host --secret id=env,src=.env.docker -t shibui-runtime .
```

## Run with Docker

### Interactive mode

```bash
docker run -it --init --env-file .env.docker \
    --cap-add SYS_ADMIN --security-opt apparmor:unconfined --device /dev/fuse \
    -v /home/richter/.claude.json:/home/richter/.claude.json \
    shibui-runtime claude
```

### Print mode (non-interactive)

```bash
docker run --env-file .env.docker \
    --cap-add SYS_ADMIN --security-opt apparmor:unconfined --device /dev/fuse \
    -v /home/richter/.claude.json:/home/richter/.claude.json \
    shibui-runtime claude -p "your prompt here"
```

### Shell access

```bash
docker run -it --env-file .env.docker \
    --cap-add SYS_ADMIN --security-opt apparmor:unconfined --device /dev/fuse \
    -v /home/richter/.claude.json:/home/richter/.claude.json \
    shibui-runtime /bin/bash
```

### Flags explained

- `--init` -- required for interactive mode (proper signal handling as PID 1)
- `--cap-add SYS_ADMIN` -- required for FUSE mount (Nextcloud WebDAV)
- `--security-opt apparmor:unconfined` -- allows FUSE inside the container
- `--device /dev/fuse` -- exposes the FUSE device
- `.claude.json` -- Claude Code session state (must be writable for interactive mode)

## Run with Docker Compose (RabbitMQ worker)

The default CMD runs `worker.py`, which fetches one message from RabbitMQ, runs Claude, publishes the result, and exits.

```bash
# Start RabbitMQ (management UI at http://localhost:15672, admin/admin)
docker compose -f docker/docker-compose.yml up rabbitmq -d

# Send a prompt via the CLI client
srt send "What are the top 5 S&P 500 stocks by dividend yield?"

# Run the worker (fetches one message, runs claude, publishes result)
docker compose -f docker/docker-compose.yml run claude

# Read the result
srt read
```

You can override the default CMD to run Claude directly:

```bash
docker compose -f docker/docker-compose.yml run claude claude -p "your prompt"
```

## Run on Kubernetes (microk8s)

Manifest at `k8s/pod.yaml`. Fill in the Secret values first:

```bash
kubectl apply -f k8s/pod.yaml
```

Requires `SYS_ADMIN` capability and `/dev/fuse` hostPath volume for the Nextcloud FUSE mount.

## Installed tooling

- Claude Code (native installer, ~/.local/bin/claude)
- Python 3.12+ with pip, venv, dev headers
- uv (Astral)
- Node.js 22
- kubectl
- rclone + fuse3
- ripgrep, jq, git, curl, zsh, sudo, build-essential
- ubuntu-standard meta package
