from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from fastapi.responses import JSONResponse
from app.core.database import get_db
from app.models.user import User, FingerprintStatus
from app.models.attendance import Attendance, AttendanceStatus
from app.models.events import Event
from app.models.programs import Program
from pydantic import BaseModel
from sqlalchemy import extract
from app.utils.event_time import find_ongoing_event, utc_now_naive, to_ph_iso, ph_now

router = APIRouter(prefix="/attendance", tags=["Attendance"])


# ------------------- UPDATE ATTENDANCE STATUS -------------------
class AttendanceUpdateRequest(BaseModel):
    student_id_no: str
    status: str


@router.post("/update-status")
def update_attendance_status(
    request: AttendanceUpdateRequest,
    db: Session = Depends(get_db),
):
    user = db.query(User).filter(User.student_id_no == request.student_id_no).first()
    if not user:
        raise HTTPException(status_code=404, detail="Student not found")

    if user.status != FingerprintStatus.ENROLLED:
        raise HTTPException(status_code=400, detail="Student not enrolled")

    ongoing_event = find_ongoing_event(db)

    if not ongoing_event:
        raise HTTPException(status_code=400, detail="No active event")

    if ongoing_event.program_id is not None and user.program_id != ongoing_event.program_id:
        raise HTTPException(
            status_code=400, detail="Student is not part of this event's program"
        )

    attendance = (
        db.query(Attendance)
        .filter(Attendance.user_id == user.id)
        .filter(Attendance.event_id == ongoing_event.id)
        .first()
    )

    if attendance:
        attendance.status = AttendanceStatus.PRESENT
    else:
        attendance = Attendance(
            user_id=user.id,
            event_id=ongoing_event.id,
            status=AttendanceStatus.PRESENT,
            attendance_time=utc_now_naive(),
        )
        db.add(attendance)

    try:
        db.commit()
        db.refresh(attendance)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Attendance already marked for this event")
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")

    return JSONResponse(
        {"student_id_no": user.student_id_no, "status": attendance.status.value}
    )


# ------------------- GET ATTENDANCE UPDATES -------------------
@router.get("/updates")
def get_attendance_updates(event_id: int | None = None, db: Session = Depends(get_db)):
    if event_id:
        target_event = db.query(Event).filter(Event.id == event_id).first()
        if not target_event:
            return []
    else:
        target_event = find_ongoing_event(db)
        if not target_event:
            return []

    records = (
        db.query(Attendance, User)
        .join(User, Attendance.user_id == User.id)
        .filter(Attendance.event_id == target_event.id)
        .all()
    )

    return [
        {
            "student_id_no": user.student_id_no,
            "status": record.status.value,
            "year_level": user.year_level,
            "time": to_ph_iso(record.attendance_time),
        }
        for record, user in records
    ]


# ------------------- GET ATTENDANCE BY EVENT -------------------
@router.get("/by-event/{event_id}")
def get_attendance_by_event(event_id: int, db: Session = Depends(get_db)):
    records = (
        db.query(Attendance, User)
        .join(User, Attendance.user_id == User.id)
        .filter(Attendance.event_id == event_id)
        .all()
    )

    return [
        {
            "student_id_no": user.student_id_no,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "program_id": user.program_id,
            "year_level": user.year_level.value if user.year_level else None,
            "status": record.status.value,
            "attendance_time": to_ph_iso(record.attendance_time),
        }
        for record, user in records
    ]


# ------------------- GET ATTENDANCE PER EVENT (FOR CHARTS) -------------------
@router.get("/per-event")
def get_attendance_per_event(year: int | None = None, db: Session = Depends(get_db)):
    query = db.query(Event).order_by(Event.start_date.asc())

    if year:
        query = query.filter(extract("year", Event.start_date) == year)

    events = query.all()

    return [
        {
            "event": event.event_title.name if event.event_title else "",
            "students": (
                db.query(Attendance)
                .filter(Attendance.event_id == event.id)
                .filter(Attendance.status == AttendanceStatus.PRESENT)
                .count()
            ),
        }
        for event in events
    ]


# ------------------- GET ATTENDANCE PER PROGRAM (LATEST EVENT) -------------------
@router.get("/per-program")
def get_attendance_per_program(db: Session = Depends(get_db)):
    # Ignore future events: they would show 0 attendance and skew percentages.
    latest_event = (
        db.query(Event)
        .filter(Event.start_date <= ph_now().date())
        .order_by(Event.start_date.desc(), Event.id.desc())
        .first()
    )

    programs = db.query(Program).all()
    result = []

    for program in programs:
        total_students = (
            db.query(User)
            .filter(User.program_id == program.id)
            .filter(User.status == FingerprintStatus.ENROLLED)
            .count()
        )

        present_students = 0
        if latest_event:
            present_students = (
                db.query(Attendance)
                .join(User, Attendance.user_id == User.id)
                .filter(User.program_id == program.id)
                .filter(Attendance.event_id == latest_event.id)
                .filter(Attendance.status == AttendanceStatus.PRESENT)
                .count()
            )

        percentage = (
            round((present_students / total_students) * 100)
            if total_students > 0
            else 0
        )

        result.append(
            {
                "program": program.name,
                "code": program.code,
                "present": present_students,
                "total_students": total_students,
                "percentage": percentage,
                "event": (
                    latest_event.event_title.name
                    if latest_event and latest_event.event_title
                    else None
                ),
            }
        )

    return result


# ------------------- SHARED ATTENDANCE SUMMARY -------------------
def _attendance_summary(db: Session) -> list[dict]:
    """Per-student present/absent counts.

    Only events that have already started count, and program-specific events
    only count for students in that program. Counting every event (including
    future ones) made absences meaningless.
    """
    today = ph_now().date()
    past_events = (
        db.query(Event.id, Event.program_id).filter(Event.start_date <= today).all()
    )
    programs = {p.id: p for p in db.query(Program).all()}

    present_by_user: dict[int, set[int]] = {}
    rows = (
        db.query(Attendance.user_id, Attendance.event_id)
        .filter(Attendance.status == AttendanceStatus.PRESENT)
        .all()
    )
    for user_id, event_id in rows:
        present_by_user.setdefault(user_id, set()).add(event_id)

    users = db.query(User).filter(User.status == FingerprintStatus.ENROLLED).all()

    result = []
    for user in users:
        eligible = {
            event_id
            for event_id, program_id in past_events
            if program_id is None or program_id == user.program_id
        }
        present = len(present_by_user.get(user.id, set()) & eligible)
        program = programs.get(user.program_id)
        result.append(
            {
                "student_id_no": user.student_id_no,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "program": program.name if program else "N/A",
                "program_code": program.code if program else "N/A",
                "year_level": user.year_level.value if user.year_level else None,
                "present": present,
                "absences": len(eligible) - present,
                "total_events": len(eligible),
            }
        )
    return result


# ------------------- GET ALL STUDENTS ATTENDANCE SUMMARY -------------------
@router.get("/all-students-attendance")
def get_all_students_attendance(db: Session = Depends(get_db)):
    result = _attendance_summary(db)
    result.sort(key=lambda x: x["absences"], reverse=True)
    return result


# ------------------- GET AT-RISK STUDENTS (3+ ABSENCES) -------------------
@router.get("/at-risk")
def get_at_risk_students(db: Session = Depends(get_db)):
    result = [row for row in _attendance_summary(db) if row["absences"] >= 3]
    result.sort(key=lambda x: x["absences"], reverse=True)
    return result


# ------------------- GET STUDENT POPULATION PER PROGRAM -------------------
@router.get("/students-per-program")
def get_students_per_program(db: Session = Depends(get_db)):
    programs = db.query(Program).all()
    result = []

    for program in programs:
        if "osa" in program.name.lower():
            continue

        count = (
            db.query(User)
            .filter(User.program_id == program.id)
            .filter(User.status == FingerprintStatus.ENROLLED)
            .count()
        )

        result.append(
            {
                "program": program.code,
                "students": count,
            }
        )

    return result