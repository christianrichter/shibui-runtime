"""The factory on k8s (docs/specs/k8s.md): A4's Dockerfile part (R5, D18). The manifests' tests come with them."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_image_has_tini_and_kubectl_from_v1_36() -> None:
    """R5: kubectl from the Kubernetes apt repository of v1.36, the cluster's minor version (kubectl supports one minor
    version of skew); D18: `tini`, the first process on k8s, installed with the other apt packages."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    install = dockerfile[dockerfile.index('apt-get install -y --no-install-recommends \\') :]
    packages = install[: install.index('apt-get clean')].split()
    assert 'tini' in packages
    assert 'kubectl' in packages
    assert 'curl -fsSL https://pkgs.k8s.io/core:/stable:/v1.36/deb/Release.key | gpg --dearmor' in dockerfile
    source = (
        'deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/v1.36/deb/ /'
    )
    assert source in dockerfile
    assert re.findall(r'pkgs\.k8s\.io/core:/stable:/(v[\d.]+)/', dockerfile) == ['v1.36', 'v1.36']
    assert 'v1.32' not in dockerfile
