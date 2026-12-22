"""Server facts for clients: version, enabled models, VAPID public key."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..model_catalog import TokenPrice
from ..models.config import AvailableModelEntry
from ..notifications.vapid import derive_vapid_public_key
from .auth import require
from .model_catalogs import estimated_price, ordered_models
from .state import server_module

server = server_module()

router = APIRouter()


class ServerMeta(BaseModel):
    version: str


class SelectableModel(AvailableModelEntry):
    """A model as users see it, with the values that apply.

    The provider's record and the rest of its connection stay out.
    """

    # Of its connection. A migrated model can have an ID that starts differently.
    prefix: str
    # What the provider reports.
    price: TokenPrice | None
    # See estimated_price().
    estimated_price: TokenPrice | None


class VapidPublicKeyResponse(BaseModel):
    vapid_public_key: str


@router.get("/meta", response_model=ServerMeta)
async def get_meta(_user: Annotated[UserIdentity, Depends(require(Scope.sessions, Access.read))]) -> ServerMeta:
    return ServerMeta(version=server._APP_VERSION)


@router.get("/config/vapid-public-key", response_model=VapidPublicKeyResponse)
async def get_vapid_public_key() -> VapidPublicKeyResponse:
    vapid_private_key = server._config.notifications.vapid_private_key
    assert vapid_private_key is not None
    vapid_public_key = derive_vapid_public_key(vapid_private_key)
    return VapidPublicKeyResponse(vapid_public_key=vapid_public_key)


def selectable_models() -> list[SelectableModel]:
    return [
        SelectableModel(
            **dict(entry.with_applied_values()),
            prefix=entry.connection.prefix,
            price=entry.catalog.price if entry.catalog is not None else None,
            estimated_price=estimated_price(entry.origin, entry.catalog),
        )
        for entry in ordered_models(server._config.agent, server._engine.offered_model_entries)
    ]


@router.get("/models")
async def list_models(
    _user: Annotated[UserIdentity, Depends(require(Scope.sessions, Access.read))],
) -> list[SelectableModel]:
    """The models offered for selection. Of their connections, only the prefix leaves the server."""
    return selectable_models()
