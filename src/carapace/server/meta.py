"""Server facts for clients: version, enabled models, VAPID public key."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..api_keys import Access, Scope
from ..auth import UserIdentity
from ..models.config import AvailableModelEntry
from ..notifications.vapid import derive_vapid_public_key
from .auth import require
from .state import server_module

server = server_module()

router = APIRouter()


class ServerMeta(BaseModel):
    version: str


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


@router.get("/models")
async def list_models(
    _user: Annotated[UserIdentity, Depends(require(Scope.sessions, Access.read))],
) -> list[AvailableModelEntry]:
    """The models offered for selection; ``api_key`` never leaves the server."""
    return [entry.with_applied_values() for entry in server._engine.offered_model_entries]
