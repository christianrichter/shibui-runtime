"""The factory's tests run against a fixture workspace, `tests/fixtures/factory/conf/`, never Shibui's: its `Workspace`
file `workspaces/fixture.yaml`, with made-up repos, and one playbook of its own, `sample` (playbooks R1). `srt replay`
reads a workspace's playbooks from `FACTORY_CONF_DIR` (clients R12), set here to that directory before anything
imports the package. Python runs this file before `tests/conftest.py`, and the subprocess servers
(`tests.factory_api_server`, `tests.factory_linear_server`) run it too and inherit the variable."""

import os
from pathlib import Path

os.environ['FACTORY_CONF_DIR'] = str(Path(__file__).resolve().parent / 'fixtures' / 'factory' / 'conf')
