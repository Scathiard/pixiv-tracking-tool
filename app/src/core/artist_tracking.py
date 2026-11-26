"""Tracking stop-loss based on distinct, confirmed Pixiv homepage checks."""
from .models import ApplicationState, Operation, TaskRound, TrackingPolicy, utcnow

ISSUES_KEY = "cfg:artist_issue_meta_v1"


def artist_issues(session):
    record = session.get(ApplicationState, ISSUES_KEY)
    return record.value if record is not None else {}


def clear_artist_issue(session, artist_id):
    record = session.get(ApplicationState, ISSUES_KEY)
    key = str(artist_id)
    if record is not None and key in record.value:
        record.value = {name: issue for name, issue in record.value.items() if name != key}


def record_artist_round(session, artist_id, operation_id, *, unavailable, failure_code=None):
    """A settled round can contribute at most one confirmed miss per artist."""
    operation = session.get(Operation, operation_id)
    if operation is None or operation.round_id is None:
        return
    policy = session.get(TrackingPolicy, artist_id)
    if policy is None or policy.mode != "active":
        return
    round_record = session.get(TaskRound, operation.round_id)
    if round_record.created_at < policy.updated_at:
        return  # The user changed tracking after this round began.

    record = session.get(ApplicationState, ISSUES_KEY)
    issues = record.value if record is not None else {}
    key = str(artist_id)
    previous = issues.get(key)
    started_at = round_record.created_at.isoformat()
    if previous:
        if previous["last_round_at"] > started_at:
            return
        if previous["last_round_id"] == round_record.id and (not unavailable or previous["consecutive_unavailable"]):
            return
    elif not unavailable:
        return

    count = 0
    if unavailable:
        count = (previous["consecutive_unavailable"] if previous else 0) + 1
    issue = {"last_round_id": round_record.id, "last_round_at": started_at,
             "consecutive_unavailable": count, "last_error": failure_code, "auto_paused": count >= 3}
    if issue["auto_paused"]:
        now = utcnow()
        policy.mode, policy.updated_at = "paused", now
        issue.update(pause_reason="连续 3 轮核对确认 Pixiv 主页无法访问", paused_at=now.isoformat() + "Z")
        session.info["catalogue_data_changed"] = True
    if record is None:
        session.add(ApplicationState(key=ISSUES_KEY, value={key: issue}))
    else:
        record.value = {**issues, key: issue}
