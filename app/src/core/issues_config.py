"""User decisions are independent of the automatic tracking and repair ledgers."""
from .models import ApplicationState, Artist, utcnow

EXEMPT_KEY = "cfg:exempt_incomplete_works_v1"
NOTES_KEY = "cfg:artist_notes_v1"


def exempt_ids(session):
    record = session.get(ApplicationState, EXEMPT_KEY)
    return set(record.value["work_ids"]) if record else set()


def artist_notes(session):
    record = session.get(ApplicationState, NOTES_KEY)
    return record.value if record else {}


def save_note(session, artist_id, note):
    if session.get(Artist, artist_id) is None:
        raise KeyError(artist_id)
    notes = dict(artist_notes(session))
    key = str(artist_id)
    note = note.strip()
    if note:
        notes[key] = {"note": note, "updated_at": utcnow().isoformat() + "Z"}
    else:
        notes.pop(key, None)
    session.merge(ApplicationState(key=NOTES_KEY, value=notes))
    return {"artist_id": artist_id, "note": note}
