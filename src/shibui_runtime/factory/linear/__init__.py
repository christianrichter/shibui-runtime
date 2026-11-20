"""The Linear adapter (docs/specs/linear.md): the workload `linear` (`python -m shibui_runtime.factory.linear`), the
only part of the factory that talks to Linear. Its start (`main.py`, R1, R2), its webhook (`webhook.py`, R3 to
R6; `prompt_rows.py`, R6's row of a prompt, the sweep's too), its one worker loop (`worker.py`, R7 to R10;
`for_now.py`, what fails for now, R8), the prompts' rules (`prompts.py`, R9 to R22; `start.py`, R21 to
R23; `uploads.py`, the files uploaded to Linear in a prompt's texts, inputs R18 to R22; `timeline.py`, a task as it
reads it), the pass that posts what a task does (`render.py`, R28 and R29, pure;
`follow.py`, R30 to R32 and the running line, R34), its sweep (`sweep.py`, R35 to R37), and its two lower layers: its
own record in the factory's Postgres (`record/`, R38, D14) and its client for Linear's GraphQL API (`client.py`, R24,
R26, the reads and the issue's move; `posts.py`, R25 to R27)."""
