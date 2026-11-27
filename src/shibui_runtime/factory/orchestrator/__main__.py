"""`python -m shibui_runtime.factory.orchestrator`: without the workspace's repos.toml, it stops at start with one line
and exit 1, before `main` is imported (worker D29)."""

import sys

from shibui_runtime.factory.repos import missing_workspace_file

if (missing := missing_workspace_file()) is not None:
    raise SystemExit(missing)

from shibui_runtime.factory.orchestrator.main import main

sys.exit(main())
