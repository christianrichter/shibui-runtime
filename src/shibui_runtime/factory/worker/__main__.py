"""`python3 -m shibui_runtime.factory.worker`: one job, then the exit code of worker R22."""

import sys

from shibui_runtime.factory.worker.main import main

sys.exit(main())
