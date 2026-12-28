from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from ..database.engine import SessionFactory, affected_rows, saving_secrets
from ..database.models import NotificationSubscriptionRow, PendingNotificationRow, SessionRow
from .models import NotificationPreferences, NotificationSubscription


def _to_row(subscription: NotificationSubscription) -> NotificationSubscriptionRow:
    return NotificationSubscriptionRow(
        id=subscription.id,
        user=subscription.user,
        endpoint=subscription.endpoint,
        expires_at=subscription.expires_at,
        data=subscription,
    )


def _to_model(row: NotificationSubscriptionRow) -> NotificationSubscription:
    return row.data


class NotificationStore:
    def __init__(self, session_factory: SessionFactory):
        self._session_factory = session_factory

    def get_subscription(self, subscription_id: str) -> NotificationSubscription | None:
        with self._session_factory() as db:
            row = db.get(NotificationSubscriptionRow, subscription_id)
            return _to_model(row) if row is not None else None

    def list_subscriptions(
        self,
        *,
        user: str | None = None,
    ) -> list[NotificationSubscription]:
        stmt = select(NotificationSubscriptionRow).order_by(NotificationSubscriptionRow.id)
        if user is not None:
            stmt = stmt.where(NotificationSubscriptionRow.user == user)
        with self._session_factory() as db:
            rows = db.scalars(stmt).all()
        return [_to_model(row) for row in rows]

    def find_by_endpoint(self, *, user: str, endpoint: str) -> NotificationSubscription | None:
        normalized_endpoint = endpoint.strip()
        with self._session_factory() as db:
            row = db.scalars(
                select(NotificationSubscriptionRow).where(
                    NotificationSubscriptionRow.user == user,
                    NotificationSubscriptionRow.endpoint == normalized_endpoint,
                )
            ).first()
        return _to_model(row) if row is not None else None

    def save_subscription(self, subscription: NotificationSubscription) -> NotificationSubscription:
        with saving_secrets(), self._session_factory.begin() as db:
            db.merge(_to_row(subscription))
        return subscription

    def delete_subscription(self, subscription_id: str) -> bool:
        with self._session_factory.begin() as db:
            result = db.execute(
                delete(NotificationSubscriptionRow).where(NotificationSubscriptionRow.id == subscription_id)
            )
            return affected_rows(result) > 0

    def cleanup_expired(self, *, now: datetime | None = None) -> list[str]:
        current = now or datetime.now(tz=UTC)
        with self._session_factory.begin() as db:
            rows = db.scalars(
                select(NotificationSubscriptionRow).where(NotificationSubscriptionRow.expires_at <= current)
            ).all()
            deleted = [row.id for row in rows]
            for row in rows:
                db.delete(row)
        return deleted

    def add_pending(self, *, session_id: str, notif_id: str, subscription_ids: set[str]) -> None:
        with self._session_factory.begin() as db:
            # The user can delete the session or unsubscribe a device while the push is on its way.
            still_there = db.scalars(
                select(NotificationSubscriptionRow.id)
                .join(SessionRow, SessionRow.session_id == session_id)
                .where(NotificationSubscriptionRow.id.in_(subscription_ids))
            ).all()
            for subscription_id in still_there:
                # merge: a rewound session can reuse the id of a push whose clear was rejected.
                db.merge(
                    PendingNotificationRow(session_id=session_id, notif_id=notif_id, subscription_id=subscription_id)
                )

    def list_pending(
        self, *, session_id: str, notif_id: str | None = None
    ) -> dict[str, list[NotificationSubscription]]:
        """The devices that may still show each of the session's pushes, or only *notif_id*, by notification id."""
        stmt = (
            select(PendingNotificationRow.notif_id, NotificationSubscriptionRow)
            .join(NotificationSubscriptionRow, NotificationSubscriptionRow.id == PendingNotificationRow.subscription_id)
            .where(PendingNotificationRow.session_id == session_id)
            .order_by(PendingNotificationRow.notif_id, NotificationSubscriptionRow.id)
        )
        if notif_id is not None:
            stmt = stmt.where(PendingNotificationRow.notif_id == notif_id)
        pending: dict[str, list[NotificationSubscription]] = {}
        with self._session_factory() as db:
            for pending_id, row in db.execute(stmt):
                pending.setdefault(pending_id, []).append(_to_model(row))
        return pending

    def remove_pending(self, *, session_id: str, notif_id: str, subscription_ids: set[str]) -> None:
        with self._session_factory.begin() as db:
            db.execute(
                delete(PendingNotificationRow).where(
                    PendingNotificationRow.session_id == session_id,
                    PendingNotificationRow.notif_id == notif_id,
                    PendingNotificationRow.subscription_id.in_(subscription_ids),
                )
            )

    def upsert_subscription(
        self,
        *,
        user: str,
        endpoint: str,
        p256dh: str,
        auth: str,
        device_name: str,
        notification_prefs: NotificationPreferences,
        ttl: timedelta,
        now: datetime | None = None,
    ) -> NotificationSubscription:
        current = now or datetime.now(tz=UTC)
        existing = self.find_by_endpoint(user=user, endpoint=endpoint)
        if existing is None:
            subscription = NotificationSubscription(
                id=uuid.uuid4().hex,
                user=user,
                device_name=device_name,
                endpoint=endpoint,
                p256dh=p256dh,
                auth=auth,
                notification_prefs=notification_prefs,
                subscribed_at=current,
                last_heartbeat=current,
                expires_at=current + ttl,
            )
        else:
            subscription = existing.model_copy(
                update={
                    "device_name": device_name,
                    "p256dh": p256dh,
                    "auth": auth,
                    "notification_prefs": notification_prefs,
                    "last_heartbeat": current,
                    "expires_at": current + ttl,
                }
            )
        return self.save_subscription(subscription)
