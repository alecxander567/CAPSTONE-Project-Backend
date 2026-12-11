from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.device import DeviceState

DEFAULT_DEVICE_ID = "esp32-default"

DEVICE_STALE_SECONDS = 40
MODE_STALE_SECONDS = 25
RECOGNIZE_STALE_SECONDS = 45
# NEW: how long an attendance session stays "valid" server-side even if
# the frontend forgets to call stop-attendance. Prevents a stuck session
# from blocking a future event forever.
ATTENDANCE_STALE_SECONDS = 60 * 60 * 8  # 8 hours


def get_device_state(db: Session, device_id: str = DEFAULT_DEVICE_ID) -> DeviceState:
    state = db.query(DeviceState).filter(DeviceState.device_id == device_id).first()
    if not state:
        state = DeviceState(
            device_id=device_id,
            mode="idle",
            mode_updated_at=datetime.utcnow(),
            pending_delete_id=None,
            recognition_target_id=None,
            recognition_finger_id=None,
            recognition_matched=None,
            last_seen=None,
            target_device_id=None,
        )
        db.add(state)
        db.commit()
        db.refresh(state)
    return state


def get_all_device_states(db: Session) -> List[DeviceState]:
    return db.query(DeviceState).all()


def get_online_devices(db: Session) -> List[DeviceState]:
    """Get all online devices"""
    states = get_all_device_states(db)
    return [s for s in states if is_device_online(s)]


def get_offline_devices(db: Session) -> List[DeviceState]:
    """Get all offline devices"""
    states = get_all_device_states(db)
    return [s for s in states if not is_device_online(s)]


def is_device_online(state: DeviceState) -> bool:
    return bool(
        state.last_seen
        and datetime.utcnow() - state.last_seen
        <= timedelta(seconds=DEVICE_STALE_SECONDS)
    )


def set_mode_on_all_devices(db: Session, mode: str) -> None:
    devices = get_all_device_states(db)
    for d in devices:
        d.mode = mode
        d.mode_updated_at = datetime.utcnow()
    db.commit()


def set_device_mode(db: Session, state: DeviceState, mode: str) -> None:
    state.mode = mode
    state.mode_updated_at = datetime.utcnow()


def set_active_event_on_all_devices(db: Session, event_id: int | None) -> None:
    devices = get_all_device_states(db)
    for d in devices:
        d.active_event_id = event_id
    db.commit()


def set_system_target_device(db: Session, device_id: str) -> None:
    """Set the system-wide target device for operations"""
    devices = get_all_device_states(db)
    for d in devices:
        d.target_device_id = None

    state = get_device_state(db, device_id)
    state.target_device_id = device_id
    db.commit()


def clear_system_target_device(db: Session) -> None:
    """Clear the system-wide target device"""
    devices = get_all_device_states(db)
    for d in devices:
        d.target_device_id = None
    db.commit()


def get_system_target_device(db: Session) -> Optional[str]:
    """Get the system-wide target device"""
    devices = get_all_device_states(db)
    target_devices = [d.device_id for d in devices if d.target_device_id is not None]
    return target_devices[0] if target_devices else None


MODE_LABELS = {
    "enroll": "Enrollment",
    "delete": "Fingerprint deletion",
    "attendance": "Attendance",
    "recognize": "Recognition test",
}


def ensure_all_devices_free(
    db: Session, requested_mode: str, target_device: Optional[str] = None
) -> None:
    from fastapi import HTTPException

    devices = get_all_device_states(db)

    for state in devices:
        if target_device and state.device_id != target_device:
            continue

        if state.mode == "idle" or state.mode == requested_mode:
            continue
        if not is_device_online(state):
            continue
        current_label = MODE_LABELS.get(state.mode, state.mode)
        raise HTTPException(
            status_code=409,
            detail=f"{current_label} mode is currently ongoing on {state.device_id}. Please wait until it finishes.",
        )


def heal_stale_device_modes(db: Session) -> int:
    from app.models.user import User, FingerprintStatus, EnrollmentStep

    now = datetime.utcnow()
    cutoff = now - timedelta(seconds=MODE_STALE_SECONDS)
    recognize_cutoff = now - timedelta(seconds=RECOGNIZE_STALE_SECONDS)
    healed = 0
    healed_recognize_devices: List[str] = []

    for state in get_all_device_states(db):
        if state.mode == "idle":
            continue

        if state.mode == "attendance":
            # Keep a live session, but expire one that was never stopped
            # (or predates a restart and lost its started_at).
            if (
                state.attendance_started_at
                and now - state.attendance_started_at
                <= timedelta(seconds=ATTENDANCE_STALE_SECONDS)
            ):
                continue

        elif state.mode == "recognize":
            ref_time = state.recognition_updated_at or state.mode_updated_at
            if ref_time and ref_time >= recognize_cutoff:
                continue
        else:
            if state.mode_updated_at and state.mode_updated_at >= cutoff:
                continue

        stuck_mode = state.mode
        state.mode = "idle"
        state.mode_updated_at = now
        state.pending_delete_id = None
        state.pending_delete_user_id = None
        state.pending_delete_updated_at = None
        state.recognition_target_id = None
        state.recognition_finger_id = None
        state.recognition_matched = None
        state.recognition_updated_at = None
        state.target_device_id = None
        state.attendance_session_id = None
        state.attendance_started_at = None
        state.active_event_id = None
        healed += 1

        if stuck_mode == "enroll":
            claimed_users = (
                db.query(User)
                .filter(User.claimed_by_device == state.device_id)
                .filter(User.status == FingerprintStatus.PENDING)
                .all()
            )
            for u in claimed_users:
                u.finger_id = None
                u.enroll_status = EnrollmentStep.NOT_ENROLLED
                u.status = FingerprintStatus.NOT_ENROLLED
                u.claimed_by_device = None
                u.target_device = None

        if stuck_mode == "recognize":
            healed_recognize_devices.append(state.device_id)

    if healed:
        db.commit()

    if healed_recognize_devices:
        from app.routes.fingerprint import ws_manager

        for device_id in healed_recognize_devices:
            ws_manager.invalidate_recognition_session(device_id)

    return healed


# ── NEW: attendance session helpers ───────────────────────────────────────
def get_active_attendance_event(db: Session) -> Optional[int]:
    """
    Return the event_id currently pinned for attendance, or None if none.
    All devices share the same active event, so we read it from any device
    that has active_event_id set.
    """
    for state in get_all_device_states(db):
        if state.active_event_id is not None:
            return state.active_event_id
    return None


def clear_attendance_on_all_devices(db: Session) -> None:
    """Clear the attendance session and reset attendance-mode devices to idle."""
    devices = get_all_device_states(db)
    for d in devices:
        d.active_event_id = None
        d.attendance_session_id = None
        d.attendance_started_at = None
        if d.mode == "attendance":
            d.mode = "idle"
            d.mode_updated_at = datetime.utcnow()
    db.commit()


def set_attendance_session(db: Session, session_id: Optional[int], event_id: Optional[int]) -> None:
    """Pin (or clear) the attendance session on every device, persisted in the DB."""
    now = datetime.utcnow()
    for d in get_all_device_states(db):
        d.attendance_session_id = session_id
        d.attendance_started_at = now if session_id is not None else None
        d.active_event_id = event_id
    db.commit()


def get_attendance_session(db: Session) -> tuple[Optional[int], Optional[int], Optional[datetime]]:
    """Return (session_id, event_id, started_at) for the active session, if any."""
    for d in get_all_device_states(db):
        if d.attendance_session_id is not None:
            return d.attendance_session_id, d.active_event_id, d.attendance_started_at
    return None, None, None