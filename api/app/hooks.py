"""Extension points that later specs fill in.

`on_generation_succeeded` is called by the result consumer, inside the same database
transaction that records a successful generation, once the graph and artifacts are stored. The
validation-and-packaging spec registers a hook here that enqueues validation. Until then the
list is empty and nothing happens.

A hook receives the tenant repositories for the version's partner and the version row. It may
write through them (for example `repos.outbox.add_message`); everything commits or rolls back
together with the generation result. A hook that raises rolls the result back, so the message
is retried.
"""

from collections.abc import Callable
from typing import Any

from app.data.database import TenantRepositories

# The version is the repository row (`ProjectVersion`); typed loosely because only the data
# package may import the models.
GenerationSucceededHook = Callable[[TenantRepositories, Any], None]

_generation_succeeded: list[GenerationSucceededHook] = []


def register_generation_succeeded(hook: GenerationSucceededHook) -> None:
    _generation_succeeded.append(hook)


def on_generation_succeeded(repos: TenantRepositories, version: Any) -> None:
    for hook in list(_generation_succeeded):
        hook(repos, version)
