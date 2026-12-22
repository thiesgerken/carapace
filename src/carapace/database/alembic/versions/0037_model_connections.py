"""move endpoints and credentials from models to connections

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-22 09:00:00.000000

"""

from __future__ import annotations

import json
import re
from collections.abc import Container, Sequence
from itertools import count
from typing import Any
from urllib.parse import urlsplit

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

_models = sa.table(
    "models",
    sa.column("id", sa.String),
    sa.column("provider", sa.String),
    sa.column("connection", sa.String),
    sa.column("name", sa.Text),
    sa.column("data", _JSON),
)
_connections = sa.table(
    "model_connections",
    sa.column("prefix", sa.String),
    sa.column("type", sa.String),
    sa.column("name", sa.Text),
    sa.column("base_url", sa.Text),
    sa.column("api", sa.String),
    sa.column("other_provider", sa.String),
    sa.column("api_key", _JSON),
)

_OPENAI_PROVIDERS = {"openai", "openai-chat", "openai-responses"}
# provider -> (type, name)
_TYPES = {
    "anthropic": ("anthropic", "Anthropic"),
    "google": ("google", "Google AI Studio"),
    "google-gla": ("google", "Google AI Studio"),
    "google-cloud": ("google-vertex", "Google Vertex"),
    "google-vertex": ("google-vertex", "Google Vertex"),
    "openrouter": ("openrouter", "OpenRouter"),
    "openai-codex": ("chatgpt", "ChatGPT subscription"),
}
_PROVIDERS = {
    "anthropic": "anthropic",
    "google": "google-gla",
    "google-vertex": "google-vertex",
    "openrouter": "openrouter",
    "chatgpt": "openai-codex",
}
# What moved out of the model's data: into the connection, or into columns of their own.
_MOVED = {"provider", "name", "id", "base_url", "api_key"}


class _Connection:
    """Models with the same provider, endpoint and credential."""

    # No dataclass: Alembic loads revisions without registering them as modules, which dataclasses look up.
    def __init__(self, fields: dict[str, Any], provider: str) -> None:
        self.fields = fields
        self.provider = provider
        self.model_ids: list[str] = []

    @property
    def host(self) -> str | None:
        """The host (and port) of the endpoint, for connections that have one."""
        base_url = self.fields["base_url"]
        if base_url is None:
            return None
        parts = urlsplit(base_url)
        return parts.netloc.rpartition("@")[2] or base_url

    def prefix(self, taken: Container[str]) -> str:
        prefixes = {model_id.partition(":")[0] if ":" in model_id else None for model_id in self.model_ids}
        shared = prefixes.pop() if len(prefixes) == 1 else None
        if self.host is not None and (not shared or shared in _OPENAI_PROVIDERS):
            # Such a prefix would make a proxy look like OpenAI itself, and take its natural prefix. It need not be the
            # model's own provider: that could be changed while the ID stayed.
            shared = re.sub(r"[^A-Za-z0-9]+", "-", self.host).strip("-")
        base = shared or self.provider
        return base if base not in taken else next(p for n in count(2) if (p := f"{base}-{n}") not in taken)


def _connection_fields(provider: str, data: dict[str, Any]) -> dict[str, Any]:
    base_url, api_key = data.get("base_url"), data.get("api_key")
    fields: dict[str, Any] = {"base_url": base_url, "api": None, "other_provider": None, "api_key": api_key}
    if provider in _OPENAI_PROVIDERS:
        # A plain `openai` model went through the Responses API, one with an endpoint or key of its own did not.
        plain = provider == "openai" and base_url is None and api_key is None
        fields["api"] = "responses" if plain or provider == "openai-responses" else "chat"
        return fields | {"type": "openai" if base_url is None else "openai-compatible", "name": "OpenAI"}
    if provider in _TYPES:
        connection_type, name = _TYPES[provider]
        return fields | {"type": connection_type, "name": name}
    return fields | {"type": "other", "name": provider, "other_provider": provider}


def _named(connections: list[_Connection]) -> list[dict[str, Any]]:
    """The rows of *connections*, each with its unique prefix and a name that tells them apart."""
    rows: dict[str, dict[str, Any]] = {}
    names: set[str] = set()
    for connection in connections:
        prefix = connection.prefix(rows)
        name = connection.host or connection.fields["name"]
        if name in names:
            name = f"{name} ({prefix})"
        names.add(name)
        rows[prefix] = connection.fields | {"prefix": prefix, "name": name}
    return list(rows.values())


def _move_to_connections() -> None:
    bind = op.get_bind()
    by_endpoint: dict[str, _Connection] = {}
    models = bind.execute(sa.select(_models.c.id, _models.c.provider, _models.c.data).order_by(_models.c.id)).all()
    for model_id, provider, data in models:
        fields = _connection_fields(provider, data)
        connection = by_endpoint.setdefault(json.dumps(fields, sort_keys=True), _Connection(fields, provider))
        connection.model_ids.append(model_id)
    # A provider's own endpoint first: its natural prefix must not go to a proxy.
    connections = sorted(by_endpoint.values(), key=lambda c: (c.fields["base_url"] is not None, c.model_ids[0]))
    data_by_id = {model_id: data for model_id, _, data in models}
    for connection, row in zip(connections, _named(connections), strict=True):
        api_key = row["api_key"] if row["api_key"] is not None else sa.null()
        bind.execute(_connections.insert().values(row | {"api_key": api_key}))
        for model_id in connection.model_ids:
            settings = {key: value for key, value in data_by_id[model_id].items() if key not in _MOVED}
            bind.execute(
                _models.update().where(_models.c.id == model_id).values(connection=row["prefix"], data=settings)
            )


def _move_to_models() -> None:
    bind = op.get_bind()
    connections = {row.prefix: row for row in bind.execute(sa.select(_connections)).all()}
    for model in bind.execute(sa.select(_models.c.id, _models.c.connection, _models.c.name, _models.c.data)).all():
        connection = connections[model.connection]
        provider = connection.other_provider or (
            f"openai-{connection.api}" if connection.api else _PROVIDERS[connection.type]
        )
        endpoint = {"base_url": connection.base_url, "api_key": connection.api_key}
        # Neither Anthropic nor Google models could have a key of their own.
        if connection.api is None and connection.type != "openrouter":
            endpoint = {}
        data = {"id": model.id, "provider": provider, "name": model.name} | model.data
        data |= {key: value for key, value in endpoint.items() if value is not None}
        bind.execute(_models.update().where(_models.c.id == model.id).values(provider=provider, data=data))


def upgrade() -> None:
    op.create_table(
        "model_connections",
        sa.Column("prefix", sa.String(length=256), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=True),
        sa.Column("api", sa.String(length=16), nullable=True),
        sa.Column("other_provider", sa.String(length=128), nullable=True),
        sa.Column("api_key", _JSON, nullable=True),
        sa.PrimaryKeyConstraint("prefix"),
    )
    op.add_column("models", sa.Column("connection", sa.String(length=256), nullable=True))
    _move_to_connections()
    with op.batch_alter_table("models", schema=None) as batch_op:
        batch_op.drop_index("ix_models_provider")
        batch_op.drop_column("provider")
        batch_op.alter_column("connection", existing_type=sa.String(length=256), nullable=False)
        batch_op.create_foreign_key("fk_models_connection", "model_connections", ["connection"], ["prefix"])
        batch_op.create_index("ix_models_connection", ["connection"], unique=False)


def downgrade() -> None:
    op.add_column("models", sa.Column("provider", sa.String(length=128), nullable=True))
    _move_to_models()
    with op.batch_alter_table("models", schema=None) as batch_op:
        batch_op.drop_index("ix_models_connection")
        batch_op.drop_constraint("fk_models_connection", type_="foreignkey")
        batch_op.drop_column("connection")
        batch_op.alter_column("provider", existing_type=sa.String(length=128), nullable=False)
        batch_op.create_index("ix_models_provider", ["provider"], unique=False)
    op.drop_table("model_connections")
