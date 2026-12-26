from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.core.clock import now_utc
from app.models import AuditEvent, User


def record_audit(
    db: Session,
    *,
    action: str,
    entity_kind: str,
    entity_id: str | uuid.UUID,
    actor: User | None = None,
    actor_label: str | None = None,
    property_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    label = actor_label or (f"{actor.name} ({actor.email})" if actor else "system")
    event = AuditEvent(
        actor_id=actor.id if actor else None,
        actor_label=label,
        property_id=property_id,
        action=action,
        entity_kind=entity_kind,
        entity_id=str(entity_id),
        details_json=details or {},
        occurred_at=now_utc(),
    )
    db.add(event)
    return event
