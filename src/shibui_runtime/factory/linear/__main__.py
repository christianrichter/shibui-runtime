"""`python -m shibui_runtime.factory.linear`: it reads no conf file: the repos' names come from the API's `GET /repos`
(linear D33, R49)."""

import sys

from shibui_runtime.factory.linear.main import main

sys.exit(main())
