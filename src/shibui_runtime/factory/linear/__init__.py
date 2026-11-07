"""The Linear adapter (docs/specs/linear.md): the Compose service `linear`, the only part of the factory that talks to
Linear. Built so far are its two lower layers, which nothing runs yet: its own record in the factory's Postgres
(`record/`, linear R38, D14) and its client for Linear's GraphQL API (`client.py`, R24 and R26; `posts.py`, R25 to R27).
The service itself, its webhook, its loop, its pass and its sweep come with the next MRs."""
