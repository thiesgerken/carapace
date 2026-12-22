"""A database that rejects writes, for tests on what ends up in the log then."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import event

from carapace.database.engine import SessionFactory


def reject_writes(factory: SessionFactory, table: str) -> None:
    """Let every INSERT and UPDATE of *table* fail with an error that quotes the row, as PostgreSQL does."""

    def refuse(_cursor: Any, statement: str, parameters: Any, context: Any) -> None:
        if re.match(rf"(INSERT INTO|UPDATE) {table}\b", statement):
            raise context.dialect.loaded_dbapi.IntegrityError(f"Failing row contains {parameters}")

    for execution in ("do_execute", "do_executemany"):
        event.listen(factory.kw["bind"], execution, refuse)
