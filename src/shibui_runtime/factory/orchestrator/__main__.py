"""`python -m shibui_runtime.factory.orchestrator`: it reads no conf file: a task's repo comes from the workspaces it
holds (orchestrator R70)."""

import sys

from shibui_runtime.factory.orchestrator.main import main

sys.exit(main())
