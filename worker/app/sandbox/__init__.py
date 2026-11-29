"""Sandbox workers: verify, plan and apply (and destroy) in the partner's sandbox account.

Two processes with two roles (`WORKER_ROLE=plan` and `WORKER_ROLE=apply`). The plan worker holds
the partner's read-only plan role; the apply worker holds the full-policy apply role. Neither
reads the database. Each one trusts only what it can check itself: file hashes, the plan hash,
the state serial, and the account it actually reached.
"""
