from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from alembic import command
from sqlalchemy import JSON, BigInteger, Boolean, Integer, String, column, insert, select, table

from carapace.database.base import UtcDateTime
from carapace.database.engine import _alembic_config, create_engine_and_factory, migration_connection
from carapace.models.config import DatabaseConfig
from carapace.models.session import SessionFork, SessionState

_NOW = datetime(2026, 12, 5, tzinfo=UTC)
_users = table(
    "users",
    column("username", String),
    column("password_hash", String),
    column("enabled", Boolean),
    column("token_version", Integer),
    column("display_name", String),
    column("roles", JSON),
    column("config", JSON),
    column("created_at", UtcDateTime(timezone=True)),
    column("updated_at", UtcDateTime(timezone=True)),
    column("password_changed_at", UtcDateTime(timezone=True)),
)
_sessions = table(
    "sessions",
    column("session_id", String),
    column("user", String),
    column("origin", String),
    column("created_at", UtcDateTime(timezone=True)),
    column("last_active", UtcDateTime(timezone=True)),
    column("archived", Boolean),
    column("pinned", Boolean),
    column("favorite", Boolean),
    column("state", JSON),
)
_events = table("session_events", column("session_id", String), column("seq", Integer), column("data", JSON))
_extractions = table(
    "memory_session_extractions",
    column("id", BigInteger),
    column("user", String),
    column("session_id", String),
    column("week_key", String),
    column("month_key", String),
    column("is_current", Boolean),
    column("input_hash", String),
    column("model", String),
    column("prompt_version", String),
    column("input_format_version", Integer),
    column("provenance", JSON),
    column("extraction", JSON),
    column("created_at", UtcDateTime(timezone=True)),
)
_facts = table(
    "memory_facts",
    column("id", BigInteger),
    column("user", String),
    column("extraction_id", BigInteger),
    column("session_id", String),
    column("category", String),
    column("statement", String),
    column("source_kind", String),
    column("confidence", String),
    column("durability", String),
    column("source_seqs", JSON),
    column("week_key", String),
    column("created_at", UtcDateTime(timezone=True)),
)


def _user(content: str) -> dict[str, Any]:
    return {"role": "user", "content": content}


def _command(name: str) -> dict[str, Any]:
    return {"role": "command", "command": name, "data": {"message": "done"}}


def _assistant(content: str) -> dict[str, Any]:
    return {"role": "assistant", "content": content}


def _session(conn, session_id: str, events: list[dict[str, Any]], *, forked_from: SessionFork | None = None) -> None:
    state = SessionState.now(origin="user", session_id=session_id).model_copy(update={"forked_from": forked_from})
    conn.execute(
        insert(_sessions),
        [
            {
                "session_id": session_id,
                "user": "thies",
                "origin": "user",
                "created_at": _NOW,
                "last_active": _NOW,
                "archived": False,
                "pinned": False,
                "favorite": False,
                "state": state.model_dump(mode="json"),
            }
        ],
    )
    conn.execute(insert(_events), [{"session_id": session_id, "seq": seq, "data": e} for seq, e in enumerate(events)])


def _fact(conn, fact_id: int, session_id: str, source_seqs: list[int]) -> None:
    conn.execute(
        insert(_extractions),
        [
            {
                "id": fact_id,
                "user": "thies",
                "session_id": session_id,
                "week_key": "2026-W49",
                "month_key": "2026-12",
                "is_current": True,
                "input_hash": "h" * 64,
                "model": "m",
                "prompt_version": "1",
                "input_format_version": 1,
                "provenance": {},
                "extraction": {"facts": [{"statement": "Anna moves to Lisbon.", "source_seqs": source_seqs}]},
                "created_at": _NOW,
            }
        ],
    )
    conn.execute(
        insert(_facts),
        [
            {
                "id": fact_id,
                "user": "thies",
                "extraction_id": fact_id,
                "session_id": session_id,
                "category": "person",
                "statement": "Anna moves to Lisbon.",
                "source_kind": "user",
                "confidence": "high",
                "durability": "lasting",
                "source_seqs": source_seqs,
                "week_key": "2026-W49",
                "created_at": _NOW,
            }
        ],
    )


def _events_of(conn, session_id: str) -> list[tuple[int, dict[str, Any]]]:
    return [
        (seq, data)
        for seq, data in conn.execute(
            select(_events.c.seq, _events.c.data).where(_events.c.session_id == session_id).order_by(_events.c.seq)
        )
    ]


def test_slash_events_go_and_what_points_at_later_events_moves_with_them(tmp_path) -> None:
    engine, _ = create_engine_and_factory(DatabaseConfig(url=f"sqlite+pysqlite:///{tmp_path}/m.db"))
    cfg = _alembic_config(str(engine.url))
    with migration_connection(engine) as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0025")
        conn.execute(
            insert(_users),
            [
                {
                    "username": "thies",
                    "password_hash": "x",
                    "enabled": True,
                    "token_version": 1,
                    "display_name": "",
                    "roles": [],
                    "config": {},
                    "created_at": _NOW,
                    "updated_at": _NOW,
                    "password_changed_at": _NOW,
                }
            ],
        )
        mixed = [
            _user("/model haiku"),  # 0: gone
            _command("model"),  # 1: gone
            _user("My sister Anna moves to Lisbon."),  # 2 -> 0
            _assistant("Noted."),  # 3 -> 1
            _user("/compact"),  # 4: gone
            _command("compact"),  # 5: gone
            _user("/etc/hosts is broken, fix it"),  # 6 -> 2: no command answered it, the agent did
            _assistant("Fixed."),  # 7 -> 3
        ]
        _session(conn, "mixed", mixed)
        _fact(conn, 1, "mixed", [2, 6])
        # Its first five events are copies of "mixed", one of the slash pairs included.
        _session(
            conn,
            "fork",
            [*mixed[:5], _command("compact"), _user("more")],
            forked_from=SessionFork(session_id="mixed", event_count=5),
        )
        _session(conn, "only-commands", [_user("/help"), _command("help"), _user("/usage"), _command("usage")])
        _session(conn, "untouched", [_user("/tmp is full"), _assistant("Cleaned.")])

        command.upgrade(cfg, "0026")

        assert _events_of(conn, "mixed") == [
            (0, _user("My sister Anna moves to Lisbon.")),
            (1, _assistant("Noted.")),
            (2, _user("/etc/hosts is broken, fix it")),
            (3, _assistant("Fixed.")),
        ]
        assert conn.scalar(select(_facts.c.source_seqs).where(_facts.c.id == 1)) == [0, 2]
        extraction = conn.scalar(select(_extractions.c.extraction).where(_extractions.c.id == 1))
        assert extraction["facts"][0]["source_seqs"] == [0, 2]
        assert [seq for seq, _ in _events_of(conn, "fork")] == [0, 1, 2]
        fork_state = conn.scalar(select(_sessions.c.state).where(_sessions.c.session_id == "fork"))
        assert SessionState.model_validate(fork_state).forked_from == SessionFork(session_id="mixed", event_count=2)
        assert _events_of(conn, "only-commands") == []
        assert _events_of(conn, "untouched") == [(0, _user("/tmp is full")), (1, _assistant("Cleaned."))]
        # The extraction's input hash stays: the spawner extracts the changed sessions once more.
        assert conn.scalar(select(_extractions.c.input_hash)) == "h" * 64
