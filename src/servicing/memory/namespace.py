"""Who a memory belongs to.

Borrowers are keyed by borrower id, so a borrower's preferences follow them across
sign-ins. Staff are keyed by their own subject and never share a namespace with a
borrower. The namespace template is the one the Terraform memory strategy declares.
"""

from __future__ import annotations

import re

from servicing.identity import Principal
from servicing.memory.base import MemoryError

ACTOR_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,99}$")
PREFERENCES_NAMESPACE_TEMPLATE = "/borrowers/{actorId}/preferences"


def actor_id_for(principal: Principal) -> str:
    actor = principal.borrower_id if principal.role == "borrower" else f"staff-{principal.subject}"
    if actor is None or not ACTOR_ID.fullmatch(actor):
        raise MemoryError("the caller's identity cannot be used as a memory actor id")
    return actor


def preferences_namespace(actor_id: str) -> str:
    if not ACTOR_ID.fullmatch(actor_id):
        raise MemoryError("invalid actor id")
    return PREFERENCES_NAMESPACE_TEMPLATE.replace("{actorId}", actor_id)
