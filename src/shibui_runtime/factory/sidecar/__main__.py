"""`python3 -m shibui_runtime.factory.sidecar`, after `tini --` (worker R40)."""

import sys

from shibui_runtime.factory.sidecar.main import main

sys.exit(main())
