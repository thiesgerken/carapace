# Notifications

## Push on one device

Push is a subscription for one browser, not a switch for the whole account. The browser or installed PWA needs a secure context (HTTPS or localhost), Web Push, a service worker and notification permission.

Enable push in **Preferences** on the device you want to notify. **Send test notification** targets just that subscription. Each device has its own [preferences](#subscription-model). For example, successful unattended runs are quiet by default, failed ones aren't.

A test can arrive while a real chat stays quiet. If any device [reports the chat as visible](#presence-model), carapace [suppresses](#suppression-and-clear-behavior) escalation and turn notifications. [Background sessions](#overview) don't announce turn outcomes either.

For server defaults and VAPID keys, see [Configuration](#configuration).

## Overview

- Subscription storage, presence tracking, routing, suppression, clearing, and Web Push delivery are implemented on the backend.
- The web frontend reports interactive presence for active sessions.
- The web frontend registers a service worker, can create browser push subscriptions from Preferences, and can receive `notification_clear` payloads to close matching notifications.

carapace also keeps a separate notification state for each session. This state is not part of `SessionState`; it lives in a dedicated notification store plus a runtime presence registry.

The notification system has two separate concerns:

- subscription and delivery state: subscriptions in the `notification_subscriptions` database table, pushes that still need a [clear](#suppression-and-clear-behavior) in `pending_notifications`, the generated VAPID key under `$CARAPACE_DATA_DIR/notifications/`
- interactive presence, tracked in memory so the server can suppress or clear notifications when a session is already being handled

### Calls for attention

```mermaid
---
config:
  flowchart:
    nodeSpacing: 12
    rankSpacing: 26
    padding: 6
    diagramPadding: 3
---
flowchart TD
    E[Escalation] --> P[Escalation alert]
    T[Plain approval] -->|Only if brought<br/>forward for it| F[Foreground alert]
```

Domain, credential and git push escalations (`escalation_pending`) get no second alert for the move. The agent can also ask for attention, even from the foreground. A foreground alert (`session_foreground`) opens the session at the move and says “Needs approval” or gives the agent's reason. Your own moves send nothing.

### Turn outcomes

```mermaid
---
config:
  flowchart:
    useMaxWidth: true
    nodeSpacing: 12
    rankSpacing: 26
    padding: 6
    diagramPadding: 3
---
flowchart TD
    B[Ends in<br/>background?] -->|Yes| Q[No alert]
    B -->|No| F[Unattended<br/>failure?]
    F -->|Completed| A[Foreground alert<br/>attempted?]
    F -->|Yes| U[Failure alert]
    A -->|No| C[Completion<br/>alert]
    A -->|Yes| S[No alert]
```

An attended turn that ends without an answer (the model had nothing to say) sends no `attended_turn_completed`. A background failure shows a marker on the session's hint instead. An unattended turn fails when it raises or when its agent ends it with `task_failed`; either sends `unattended_turn_failed`, the error or the agent's problem as its body.

An attempt to send `session_foreground` to even one subscription suppresses the turn's completion alert for all devices. The [device preferences](#subscription-model) distinguish attended and unattended completions.

## Subscription model

Push subscriptions are stored in the `notification_subscriptions` database table, one row per subscription, unique per user and endpoint.

Each subscription records:

- `id`
- `user`
- `device_name`
- `endpoint`
- `p256dh`
- `auth`
- `notification_prefs`
- `subscribed_at`
- `last_heartbeat`
- `expires_at`

`user` is the normalized authenticated username. Notification APIs list and update subscriptions owned by the current user.

Default per-device preferences:

| Kind                        | Default |
| --------------------------- | ------- |
| `escalation_pending`        | on      |
| `session_foreground`        | on      |
| `attended_turn_completed`   | on      |
| `unattended_turn_completed` | off     |
| `unattended_turn_failed`    | on      |

## Notification ids

Notification ids are stable so clients can deduplicate, replace, and clear them across devices.

- Escalations: `esc:{session_id}:{request_id}`
- Turn outcomes: `done:{session_id}:{assistant_event_index}:{kind}`
- Coming to the foreground: `fg:{session_id}:{event_index}`, the index of the move's event

The router sends `notification_clear` with the original notification id so clients can close matching notifications by tag.

## Presence model

Presence is runtime-only and is not stored in `SessionState`.

Each presence entry includes:

- `session_id`
- `source_id`
- `focus_state`: `visible`, `hidden`, or `inactive`
- `last_activity`

A session is considered actively handled when at least one presence entry has `focus_state == visible`.

Presence uses a TTL (`notifications.presence_ttl_seconds`, default `60`). Stale entries are ignored.

Presence also decides whether a session is unread in the web UI's session list: a reply that lands while the session is actively handled is read at once, and a heartbeat that marks it active marks its last reply read. See [session status](session-controls.md#session-status).

## Suppression and clear behavior

```mermaid
---
config:
  flowchart:
    nodeSpacing: 12
    rankSpacing: 26
    padding: 6
    diagramPadding: 3
---
flowchart TD
    A[Alert] -->|Visible on<br/>any device| N[Suppress]
    C[Clear by ID] -->|Even if visible| D[Remove matching<br/>notification]
```

When `is_session_actively_handled(session_id)` is false, the router checks each device's preferences for the alert. A `notification_clear` goes to the devices that received the original notification.

The `pending_notifications` table holds one row per session, notification id and subscription for every push the push service accepted. A clear removes the rows of the devices whose push service accepted it; a rejected one stays pending, and the next event below sends it again. The rows outlast a restart, and the session doesn't have to be loaded for its clear. They go when the session or the subscription is deleted.

Pending notifications are cleared when the session becomes active again or ends, including:

- a new user message in the session
- a web presence heartbeat that marks the session active
- a websocket reconnect that marks the session active
- escalation resolution
- archiving or deleting the session

## Delivery behavior

The Web Push sender uses `pywebpush` with the VAPID settings from the notifications config. Browser subscriptions and per-user notification ownership are managed through the web UI and notification APIs.

Behavior:

- auto-generates and persists a VAPID keypair when none is configured
- deletes subscriptions on `404` or `410`
- retries `429` and transient transport errors with exponential backoff
- rejects payloads larger than `notifications.max_payload_bytes`
- uses `notifications.delivery_ttl_seconds` as push TTL for alerts; a `notification_clear` gets at least 24 hours, so that it still reaches a phone that dozed for longer than an alert lives
- sends clears at normal urgency: a dozing phone closes the notification when it next wakes up
- sets no `Topic` header, although a clear could then replace an alert that is still on its way: FCM keeps [four collapse keys per registration token](https://firebase.google.com/docs/cloud-messaging/customize-messages/collapsible-message-types) and doesn't say which ones. That page doesn't say either whether web push topics count towards the limit. If they do, a sleeping phone could lose real alerts

Payload shape includes:

- `kind`
- `notif_id`
- `title`
- `body`
- `session_id`
- `event_index` (turn outcomes only: where the chat opens, see below)
- `tag` (defaults to `notif_id`)
- `badge`
- `icon`
- `actions`

Current payload actions use a single `open` action with title `Open session`.

Clicking a turn-outcome notification opens `/?session=<id>&event=<event_index>` with that event at the top, so the reader scrolls down from there instead of starting below the turn's last message. For a turn the user started the event is its first message, which they want as context. A turn counts as the user's when one of its starting messages is theirs, also next to automation runs; a message handed over mid-turn ([send now](session-controls.md#message-queue)) does not change that. For an automation turn, in an attended session or not, it is the turn's terminal event: the final answer, or the error a failed automation ended with. The automation's invocation prompt is boilerplate and its tool calls are the way there, so the reader starts at the outcome.

## Configuration

Notification config comes from environment variables with the `CARAPACE_NOTIFICATIONS_` prefix (nested fields use `__`). The defaults work for local deployments; carapace can generate and persist a VAPID keypair automatically.

With Compose, set these variables in the `carapace` service's [environment](#compose-override), not just in `.env`. Delivery is on by default and needs at least one [subscription](#subscription-lifecycle) for the user. These are the defaults:

```bash
CARAPACE_NOTIFICATIONS_ENABLED=true
CARAPACE_NOTIFICATIONS_PRESENCE_TTL_SECONDS=60
CARAPACE_NOTIFICATIONS_SUBSCRIPTION_TTL_DAYS=30
# Optional. If omitted, carapace generates and persists a private key automatically.
# CARAPACE_NOTIFICATIONS_VAPID_PRIVATE_KEY="<private-key-pem>"
# Optional. Defaults to "mailto:carapace@localhost".
# CARAPACE_NOTIFICATIONS_VAPID_SUBJECT="mailto:you@example.com"
CARAPACE_NOTIFICATIONS_SEND_TIMEOUT_SECONDS=10
CARAPACE_NOTIFICATIONS_RETRY_ATTEMPTS=2
CARAPACE_NOTIFICATIONS_RETRY_BACKOFF_SECONDS=1.0
CARAPACE_NOTIFICATIONS_MAX_PAYLOAD_BYTES=4096
CARAPACE_NOTIFICATIONS_DELIVERY_TTL_SECONDS=600
CARAPACE_NOTIFICATIONS_DEFAULT_PREFERENCES__ESCALATION_PENDING=true
CARAPACE_NOTIFICATIONS_DEFAULT_PREFERENCES__SESSION_FOREGROUND=true
CARAPACE_NOTIFICATIONS_DEFAULT_PREFERENCES__ATTENDED_TURN_COMPLETED=true
CARAPACE_NOTIFICATIONS_DEFAULT_PREFERENCES__UNATTENDED_TURN_COMPLETED=false
CARAPACE_NOTIFICATIONS_DEFAULT_PREFERENCES__UNATTENDED_TURN_FAILED=true
```

VAPID behavior:

- If `vapid_private_key` is omitted, carapace generates one on startup.
- Generated private keys are persisted at `$CARAPACE_DATA_DIR/notifications/vapid_private_key.pem` and reused on later restarts.
- If `vapid_subject` is omitted, carapace uses `mailto:carapace@localhost`.
- The public key is derived from the private key and exposed through `/api/config/vapid-public-key`.

### Compose override

Compose uses `.env` for interpolation. The supplied `docker-compose.yml` does not pass cookie or notification settings through to the server. To set them, create `docker-compose.override.yml` alongside it, for example:

```yaml
services:
  carapace:
    environment:
      CARAPACE_NOTIFICATIONS_DEFAULT_PREFERENCES__UNATTENDED_TURN_COMPLETED: "true"
      # Only when serving the UI over HTTPS:
      # CARAPACE_AUTH_COOKIE__SECURE: "true"
```

Run `docker compose up -d carapace` to recreate the server with the changed environment.

## API

Notification subscription and presence endpoints use the same auth as the rest of the server: the `carapace_session` cookie, or an API key with the `notifications` scope (`read` to list subscriptions, `write` otherwise). The VAPID public key endpoint needs no auth.

### Public config

| Endpoint                       | Method | Purpose                                                                                       |
| ------------------------------ | ------ | --------------------------------------------------------------------------------------------- |
| `/api/config/vapid-public-key` | `GET`  | Expose the configured VAPID public key to browsers so they can call `PushManager.subscribe()` |

### Subscription lifecycle

| Endpoint                                                         | Method   | Purpose                                      |
| ---------------------------------------------------------------- | -------- | -------------------------------------------- |
| `/api/notifications/subscriptions`                               | `GET`    | List subscriptions of the current user       |
| `/api/notifications/subscriptions`                               | `POST`   | Create or update a push subscription         |
| `/api/notifications/subscriptions/{subscription_id}`             | `DELETE` | Delete a subscription                        |
| `/api/notifications/subscriptions/{subscription_id}/preferences` | `PATCH`  | Update per-device preferences                |
| `/api/notifications/subscriptions/{subscription_id}/test`        | `POST`   | Send a test notification to one subscription |

### Presence updates

| Endpoint                                                      | Method | Purpose                                                                    |
| ------------------------------------------------------------- | ------ | -------------------------------------------------------------------------- |
| `/api/notifications/subscriptions/{subscription_id}/presence` | `POST` | Heartbeat for subscription-backed presence and subscription expiry refresh |
| `/api/notifications/presence`                                 | `POST` | Heartbeat for interactive presence not tied to a push subscription         |

Presence request fields:

- `session_id`
- `focus_state`
- `source_id` for `/api/notifications/presence`

## WebSocket interaction

The session WebSocket does not carry a dedicated notification protocol.

It participates in notification state in two ways:

- the client may supply `client_id=<stable-id>` on `/api/chat/{session_id}`
- websocket connect and disconnect update the same shared presence registry used by the notification router, unless the client connects with `observe=true` (the debug view) or with an API key: only a browser session counts as the user looking at it

The web client also posts REST presence heartbeats alongside the WebSocket connection. See [websocket-session.md](websocket-session.md) for transport details.

## Current limitations

- Browser push still depends on secure-context support in the current browser or installed PWA.
- On iOS, clears may cost the device its subscription: a clear shows nothing, and Safari may revoke the subscription of a site that receives such silent pushes.
- Notification clicks currently route back into the session view, but there is no richer in-app notification center or foreground toast layer yet.

## Related docs

- [quickstart.md](quickstart.md) for deployment and config setup
- [Session model](sessions.md#session-model) and [session status](session-controls.md#session-status)
- [websocket-session.md](websocket-session.md) for WebSocket transport details
