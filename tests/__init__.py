"""The factory's tests run against a fixture workspace, `tests/fixtures/factory/conf/`, never Shibui's files (worker
D29): made-up repos, and one playbook of its own, `sample` (playbooks R1). The package reads the conf directory from
`FACTORY_CONF_DIR`, set here before anything imports it. Python runs this file before `tests/conftest.py`, and the
subprocess servers (`tests.factory_api_server`, `tests.factory_linear_server`) run it too and inherit the variable.
`tests/test_factory_conf.py` and `tests/test_factory_blog_post.py` check runtime's own `conf/` by its path."""

import os
from pathlib import Path

os.environ['FACTORY_CONF_DIR'] = str(Path(__file__).resolve().parent / 'fixtures' / 'factory' / 'conf')
