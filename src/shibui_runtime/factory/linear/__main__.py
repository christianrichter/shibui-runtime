"""`python -m shibui_runtime.factory.linear`: from M12's step 3 it reads no `repos.toml` and its start doesn't ask for
it: the repos' names come from the API's `GET /repos` (linear D33, R49; worker D29)."""

import sys

from shibui_runtime.factory.linear.main import main

sys.exit(main())
