"""The Linear adapter (docs/specs/linear.md): the Compose service `linear` (`python -m shibui_runtime.factory.linear`),
the only part of the factory that talks to Linear. Built are its start (`main.py`, R1, R2), its webhook (`webhook.py`,
R3 to R6), its one worker loop (`worker.py`, R7 to R10), the prompts' rules (`prompts.py`, R9 to R22; `start.py`,
R21 to R23; `timeline.py`, a task as it reads it), its sweep (`sweep.py`, R35 to R37), and its two lower layers: its own
record in the factory's Postgres (`record/`, R38, D14) and its client for Linear's GraphQL API (`client.py`, R24, R26
and the reads; `posts.py`, R25 to R27). The pass (R28 to R34), which posts what a task does, comes with the next MR:
the worker calls it on each tick, and it does nothing yet."""
