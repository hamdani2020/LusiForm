"""Per-request identity. The only place handlers and repositories read `partner_id` from."""

import uuid
from dataclasses import dataclass

from app.enums import Role

# The "user" of background work. It is not a row in `users`; audit rows written under a system
# context have no actor.
SYSTEM_USER_ID = uuid.UUID(int=0)


@dataclass(frozen=True, slots=True)
class RequestContext:
    user_id: uuid.UUID
    partner_id: uuid.UUID
    roles: frozenset[Role]
    request_id: str
    # True only for background work (`Database.system_tenant`): no user, no roles.
    system: bool = False

    def has_role(self, *roles: Role) -> bool:
        return any(r in self.roles for r in roles)
