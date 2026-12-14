"""Artist order is shared configuration, independent of tracking and membership."""
import hashlib
import json

from sqlalchemy import select

from .models import ApplicationState, Artist, utcnow

KEY = "cfg:artist_order_v1"


def _version(ids):
    # Only another reorder conflicts. New/deleted artists are reconciled on save.
    return hashlib.sha256(json.dumps(ids).encode()).hexdigest()


def saved_order(session):
    record = session.get(ApplicationState, KEY)
    value = record.value if record else []
    ids = value if isinstance(value, list) else value["ids"]
    return ids, _version(ids)


def ordered_ids(preferred, chronological):
    remaining = dict.fromkeys(chronological)
    result = []
    for identity in preferred:
        if identity in remaining:
            result.append(identity)
            del remaining[identity]
    return result + list(remaining)


def save_order(session, ids, expected_version):
    if expected_version is not None and expected_version != saved_order(session)[1]:
        return None
    chronological = session.scalars(select(Artist.id).order_by(Artist.added_at, Artist.id))
    ordered = ordered_ids(ids, chronological)
    session.merge(ApplicationState(key=KEY, value={"ids": ordered, "updated_at": utcnow().isoformat() + "Z"}))
    return {"ids": ordered, "order_version": _version(ordered)}
