"""The result sidecar's `main` in a child process, for the SIGTERM cases of test_factory_sidecar (worker R40):
`python -m tests.factory_sidecar_child <scenario> <dir>`, with the account directory `<dir>/serviceaccount` and the
result directory `<dir>/result`, which the test makes, and the Kubernetes API faked. Scenarios: `wait` (no result.json
comes), `try` (the call touches `<dir>/trying` and gets no answer for a minute), `answered` (the call gets a 200)."""

import sys
import time
from pathlib import Path

import httpx

from shibui_runtime.factory.sidecar.main import main

scenario, base = sys.argv[1], Path(sys.argv[2])


def api(request: httpx.Request) -> httpx.Response:
    if scenario == 'try':
        (base / 'trying').touch()
        time.sleep(60)
    return httpx.Response(200)


sys.exit(
    main(
        env={'FACTORY_RESULT_DIR': str(base / 'result'), 'FACTORY_RESULT_NAME': 'factory-job'},
        account_dir=base / 'serviceaccount',
        transport=httpx.MockTransport(api),
    )
)
