from datetime import datetime, timezone, timedelta
from sqlalchemy.orm import Session
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from app.models import Notification, Event, EventDay, User
import logging
from app.services.firebase_service import send_push_notification
import threading

logger = logging.getLogger(__name__)

_sent_notifications = set()

PH_TZ = timezone(timedelta(hours=8))


def notify_today_events(db: Session):
    now = datetime.now(PH_TZ).replace(tzinfo=None)
    today = now.date()

    # Multi-day aware: events whose range covers today
    events_today = (
        db.query(Event)
        .filter(Event.start_date <= today)
        .filter(Event.end_date >= today)
        .all()
    )
    if not events_today:
        return

    users = db.query(User).all()

    for event in events_today:
        # Today's specific time window
        day_window = (
            db.query(EventDay)
            .filter(EventDay.event_id == event.id)
            .filter(EventDay.day_date == today)
            .first()
        )
        if not day_window:
            continue

        event_datetime = datetime.combine(today, day_window.start_time)
        time_diff = (event_datetime - now).total_seconds()

        # Only notify if starting within next 30 min (or just started <60s ago)
        if not (-60 < time_diff <= 1800):
            continue

        event_title = event.event_title.name if event.event_title else "Event"
        event_desc = event.description or ""

        sent_tokens = set()

        for user in users:
            notification_key = f"event_{event.id}_user_{user.id}_{today.isoformat()}"

            if notification_key in _sent_notifications:
                continue

            # Date-aware: only skip if this user already got notified for this
            # event TODAY. Previous days' notifications must NOT block today's.
            existing = (
                db.query(Notification)
                .filter(
                    Notification.user_id == user.id,
                    Notification.event_id == event.id,
                    Notification.type == "event",
                    func.date(Notification.timestamp) == today,
                )
                .first()
            )

            if existing:
                _sent_notifications.add(notification_key)
                continue

            notification = Notification(
                user_id=user.id,
                event_id=event.id,
                title=event_title,
                message=(
                    f"{event_desc}\n\n"
                    f"Starts at {day_window.start_time.strftime('%I:%M %p')}"
                ),
                type="event",
                is_read=False,
            )

            try:
                db.add(notification)
                db.commit()
                db.refresh(notification)

                _sent_notifications.add(notification_key)

                logger.info(
                    f"Notification {notification.id} created for user {user.id}, event {event.id}"
                )

                if user.device_token and user.device_token not in sent_tokens:
                    sent_tokens.add(user.device_token)
                    minutes_remaining = max(1, int(time_diff // 60))
                    threading.Thread(
                        target=send_push_notification,
                        args=(
                            user.device_token,
                            f"EVENT REMINDER: {event_title}",
                            f"Starting in {minutes_remaining} minute"
                            f"{'s' if minutes_remaining != 1 else ''} at "
                            f"{day_window.start_time.strftime('%I:%M %p')}\n{event_desc}",
                        ),
                        daemon=True,
                    ).start()

            except IntegrityError:
                db.rollback()
                _sent_notifications.add(notification_key)
                logger.warning(
                    f"Duplicate prevented by DB constraint: {notification_key}"
                )

            except Exception as e:
                db.rollback()
                logger.error(f"Failed to create notification: {e}")


def clear_notification_cache():
    global _sent_notifications
    count = len(_sent_notifications)
    _sent_notifications.clear()
    logger.info(f"Notification cache cleared ({count} entries removed)")