"""The API sandboxes call with their session token: knowledge repo git, credentials, ``cgate``, OAuth tokens."""

from __future__ import annotations

import base64
import re
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import BaseModel
from pydantic_ai.exceptions import UsageLimitExceeded
from starlette.requests import ClientDisconnect

from ..automation_access import allowed_skills, allowed_vault_paths, resolve_access, session_rules
from ..builder.skill_builds import unbound_slot_hint
from ..credentials import CredentialBackendError
from ..credentials.oauth import NotOAuthStateError, OAuthStateRefusedError, fetch_for_sandbox
from ..credentials.oauth import access_token as oauth_access_token
from ..credentials.protocol import HiddenCredentialError, UnsupportedCredentialValueKindError
from ..credentials.registry import FileBackendDisabledError
from ..models.credentials import CredentialMetadata, CredentialRegistryProtocol, CredentialValueKind
from ..sandbox.destinations import DestinationRefusedError, ip_literal
from ..sandbox.exec_flow import EXEC_ENDED_REJECTION, ORPHANED_REQUEST_REJECTION
from ..sandbox.exec_scope import CredentialGrant, RunningExec
from ..sandbox.proxy import domain_allowed
from ..sandbox.tunnels import ExecEndedError, Tunnel, parse_tunnel
from ..security import (
    CREDENTIAL_LISTING_PATH,
    CredentialAccessEvaluation,
    SessionSecurity,
    evaluate_credential_listing_with,
    evaluate_credential_with,
    evaluate_upfront_request_with,
)
from ..security.context import AuditEntry, SkillCommandOrigin, UpfrontRequest
from ..security.sentinel import Sentinel
from ..session.types import ActiveSession
from ..usage import SessionBudgetExceededError
from .state import server_module
from .validation_errors import hide_submitted_values

server = server_module()

sandbox_app = FastAPI(title="carapace Sandbox API")
hide_submitted_values(sandbox_app)


@sandbox_app.middleware("http")
async def attach_sandbox_call_to_turn(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Sandbox API calls come from an exec in a running turn: their spans (credential, sentinel, waits) belong to it."""
    session_id = _authenticate_sandbox(request.headers.get("authorization"))
    if session_id is None:
        return await call_next(request)
    with server._engine.attach_sandbox_call(session_id):
        return await call_next(request)


async def _body_until_disconnect(request: Request) -> AsyncIterator[bytes]:
    """The request body, ending where the client left.

    Git completes a push once it has the whole pack, even if the client leaves before the end of the request.
    Such a push must be handled like any other, so leaving is no error here.
    """
    try:
        async for chunk in request.stream():
            yield chunk
    except ClientDisconnect:
        logger.info("Git client disconnected while sending its request")


@sandbox_app.api_route("/git/{path:path}", methods=["GET", "POST"])
async def git_http_backend(request: Request, path: str) -> Response:
    """Proxy Git HTTP Smart Protocol requests to ``git http-backend``."""
    auth = request.headers.get("authorization")
    principal = server._git_handler.authenticate(auth)
    if principal is None:
        return Response(
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="carapace git"'},
        )

    full_path = f"/git/{path}"
    query = str(request.query_params)

    status_code, headers, response_body = await server._git_handler.handle(
        principal=principal,
        method=request.method,
        path=full_path,
        query_string=query,
        content_type=request.headers.get("content-type"),
        content_encoding=request.headers.get("content-encoding"),
        body=_body_until_disconnect(request) if request.method == "POST" else None,
    )
    return Response(content=response_body, status_code=status_code, headers=headers)


def _authenticate_sandbox(auth: str | None) -> str | None:
    """Extract and verify session_id from Basic Auth on the sandbox API."""
    if not auth or not auth.startswith("Basic "):
        return None
    try:
        decoded = base64.b64decode(auth.removeprefix("Basic ")).decode()
    except Exception:
        return None
    session_id, _, token = decoded.partition(":")
    if not session_id or not token:
        return None
    if server._engine.sandbox_mgr.verify_session_token(session_id, token):
        return session_id
    return None


def _credential_backend_unavailable(exc: CredentialBackendError) -> Response:
    # The agent sees CLI stderr. Other backend errors may include a configured URL with credentials.
    headers = {"X-Carapace-Error": "file-backend-disabled"} if isinstance(exc, FileBackendDisabledError) else None
    return Response(status_code=503, content=str(exc), media_type="text/plain", headers=headers)


async def _gate_credential_request(
    active: ActiveSession,
    grant: CredentialGrant,
    review: Callable[[SessionSecurity, Sentinel, str, bool], Awaitable[CredentialAccessEvaluation]],
) -> Response | None:
    """Review a credential request of the running exec; returns the denial, or None to go ahead.

    An approval holds for the rest of that exec, so a script asking again does not cost another review.
    """
    sandbox_mgr = server._engine.sandbox_mgr
    running = sandbox_mgr.running_exec(active.state.session_id)
    if running is None:
        return _boundary_denied(ORPHANED_REQUEST_REJECTION)
    # What is granted needs no turn: it must not wait behind another request's question to the user.
    if grant in running.credentials:
        return None
    if active.security is None or active.sentinel is None:
        return _boundary_denied("Session not initialized")

    async with running.review_lock:
        # The exec can end while this request waits for its turn.
        if not sandbox_mgr.is_running(running):
            return _boundary_denied(EXEC_ENDED_REJECTION)
        # Again, now that nothing can change it: the request ahead may have been for the same grant.
        if grant in running.credentials:
            return None
        with server._engine.llm_request_recording(active):
            try:
                evaluation = await review(active.security, active.sentinel, running.command, running.boundary_reviewed)
            except (SessionBudgetExceededError, UsageLimitExceeded) as exc:
                return _boundary_denied(str(exc))
        if not sandbox_mgr.is_running(running):
            return _boundary_denied(EXEC_ENDED_REJECTION)
        running.boundary_reviewed = True
        if not evaluation.allowed:
            return _boundary_denied(evaluation.rejection)
        running.credentials.add(grant)
        return None


def _refuse_orphaned(session_id: str) -> Response | None:
    """The refusal for a request that no exec is running for, or None.

    Asked before anything else about the request: a process an earlier exec left behind can ask in a loop, so
    it must not reach the vault, a policy check that records its denial, or a review.
    """
    if server._engine.sandbox_mgr.running_exec(session_id) is None:
        return _boundary_denied(ORPHANED_REQUEST_REJECTION)
    return None


def _boundary_denied(rejection: str) -> Response:
    # ccred and cgate print the body on stderr: the command that asked reads why and decides how to continue.
    return Response(status_code=403, content=rejection, media_type="text/plain")


async def _credential_limit(active: ActiveSession) -> frozenset[str] | None:
    """The vault paths the session's automation lets it receive; None when nothing limits the session.

    Read per request, from the automation as it is saved now and skills/config.json at HEAD, so the user's change
    applies to a run in progress.
    """
    rules = session_rules(active.state, server._automations_store.get_automation)
    if rules is None or rules.credentials is None:
        return None
    access = await resolve_access(rules.skills, server._engine._knowledge_dir_for_session(active.state.session_id))
    return allowed_vault_paths(rules.credentials, access)


def _record_policy_denial(active: ActiveSession, vault_paths: list[str], explanation: str, operation: str) -> None:
    """A hard deny by a rule the user set beforehand, logged like a reviewed one: nobody was asked.

    Once per exec and set of vault paths: the denial grants nothing, so a command that asks in a loop
    would fill the logs with the same entry.
    """
    if active.security is None:
        raise RuntimeError(f"Session {active.state.session_id} has no security state")
    if server._engine.sandbox_mgr.credential_policy_denial_repeats(active.state.session_id, vault_paths):
        return
    active.security.record_credential_access(
        vault_paths=vault_paths,
        decision="denied",
        explanation=explanation,
        ui_label="[policy] denied",
        approval_source="policy",
        approval_verdict="deny",
        ui_explanation=explanation,
        audit_final="denied",
        audit_args={"operation": operation, "vault_paths": vault_paths},
    )


def _outside_limit(active: ActiveSession, vault_paths: list[str], operation: str) -> Response:
    paths = ", ".join(vault_paths)
    explanation = (
        f"Denied: {paths} is outside this automation's credentials, the ones bound to a slot of its skills in "
        "skills/config.json and the extra ones the user listed. Nobody can approve it during the run; the user can "
        "add it on the automation's page."
    )
    _record_policy_denial(active, vault_paths, explanation, operation)
    return _boundary_denied(explanation)


def _command_outside_skills(active: ActiveSession, command: str, skill: str) -> Response:
    explanation = (
        f"Denied: {command} is a command of {skill}, which is not one of the skills this automation may use. The user "
        "chose them on the automation's page."
    )
    if active.security is None:
        raise RuntimeError(f"Session {active.state.session_id} has no security state")
    active.security.write_audit(
        AuditEntry.now(
            kind="tool_call",
            tool="cgate request --command",
            final_decision="denied",
            args_summary={"command": command, "skill": skill, "approval_source": "policy"},
            explanation=explanation,
        )
    )
    return _boundary_denied(explanation)


def _hidden(active: ActiveSession, vault_path: str, operation: str) -> Response:
    """A credential the backend's expose/hide rules hide: logged, but to the sandbox a 404 like a missing one."""
    _record_policy_denial(
        active, [vault_path], f"{vault_path} is hidden by the credential backend's expose/hide rules.", operation
    )
    return Response(status_code=404, content="Credential not found")


@sandbox_app.get("/credentials")
async def list_credentials(request: Request, q: str = "") -> Response:
    """List/search available credentials (metadata only, no values, still sentinel-gated)."""
    session_id = _authenticate_sandbox(request.headers.get("authorization"))
    if session_id is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if (orphaned := _refuse_orphaned(session_id)) is not None:
        return orphaned

    try:
        credential_registry = await server._credential_registry_for_session(session_id)
    except KeyError:
        raise HTTPException(status_code=403, detail="Session owner is not configured") from None

    active = server._engine.get_or_activate(session_id)
    denial = await _gate_credential_request(
        active,
        (CREDENTIAL_LISTING_PATH, None),
        lambda security, sentinel, command, follow_up: evaluate_credential_listing_with(
            security,
            sentinel,
            q,
            command,
            follow_up=follow_up,
            usage_tracker=active.usage_tracker,
            assert_llm_budget_available=lambda: server._engine._assert_llm_budget_available(active),
            usage_limits=server._engine._remaining_aux_usage_limits(active),
        ),
    )
    if denial is not None:
        return denial

    try:
        items = await credential_registry.search(q)
    except FileBackendDisabledError as exc:
        return _credential_backend_unavailable(exc)
    except CredentialBackendError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    # Filtered, not refused: a skill that searches keeps working with what it may use.
    limit = await _credential_limit(active)
    return JSONResponse([i.model_dump() for i in items if limit is None or i.vault_path in limit])


class UpfrontRequestBody(BaseModel):
    """What ``cgate request`` sends; see the contract in docs/sandbox.md."""

    domains: list[str] = []
    credentials: list[str] = []
    oauth: list[str] = []
    tunnels: list[str] = []
    store_path: str | None = None
    # A skill command by name, from its wrapper (with `store_path`): its needs come from the skill's manifest.
    command: str | None = None


# A host name, or `*.` plus a name of at least two labels. A bare `*` would open the proxy to everything,
# and `*.com` almost as much.
_DECLARABLE_DOMAIN = re.compile(r"\*\.[a-z0-9-]+(\.[a-z0-9-]+)+|[a-z0-9-]+(\.[a-z0-9-]+)*")
# The caller's store path reaches the sentinel prompt, so it must not carry text of its own.
_STORE_PATH = re.compile(r"/nix/store/[0-9a-z]{32}-[^\s/]+")


@sandbox_app.post("/gate")
async def gate_request(request: Request, body: UpfrontRequestBody) -> Response:
    """Review what a command declares before its work (``cgate request``); one decision for all of it.

    Approved domains and credentials hold for the rest of the running exec. Credentials are approved as
    the password kind, the one generated wrappers fetch with ``ccred get``. Approved tunnels are opened
    before the answer, so the command can connect as soon as ``cgate`` returns.

    A skill command's wrapper names itself instead (``--command``): its needs are reviewed the same way, and
    the answer carries the skill's settings and the credentials to export, as JSON.
    """
    session_id = _authenticate_sandbox(request.headers.get("authorization"))
    if session_id is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if (orphaned := _refuse_orphaned(session_id)) is not None:
        return orphaned
    if body.command is None:
        return await _review_upfront(session_id, body)
    if body.store_path is None or body.domains or body.credentials or body.oauth or body.tunnels:
        return Response(
            status_code=400, content="--command takes --store-path and nothing else", media_type="text/plain"
        )

    knowledge_dir = server._engine._knowledge_dir_for_session(session_id)
    build = await server._skill_builds.command_build(knowledge_dir, body.store_path, body.command)
    if build is None:
        return _boundary_denied(
            f"{body.command} is not a command of a skill built for this knowledge repo, so its settings and needs "
            "are unknown: push the skill, and run it once the builder has built it"
        )
    active = server._engine.get_or_activate(session_id)
    allowed = allowed_skills(active.state, server._automations_store.get_automation)
    if allowed is not None and build.skill not in allowed:
        return _command_outside_skills(active, body.command, build.skill)
    if unbound := build.unbound(body.command):
        return _boundary_denied(unbound_slot_hint(build.skill, unbound))
    needs = build.commands[body.command].needs
    # Unbound slots were refused above.
    credentials = {slot: path for slot, path in needs.credentials.items() if path is not None}
    oauth = {slot: path for slot, path in needs.oauth.items() if path is not None}
    if needs.domains or credentials or oauth or needs.tunnels:
        declared = UpfrontRequestBody(
            domains=needs.domains,
            credentials=sorted(set(credentials.values())),
            oauth=sorted(set(oauth.values())),
            tunnels=needs.tunnels,
            store_path=body.store_path,
        )
        origin = SkillCommandOrigin(
            skill=build.skill, command=body.command, installed=body.store_path in build.store_paths
        )
        reviewed = await _review_upfront(session_id, declared, origin)
        if reviewed.status_code != 200:
            return reviewed
    # Settings are no secrets, but they only go to the wrapper, like the credentials it then fetches.
    # An OAuth slot goes to the command as its vault path, no secret: the refresh token stays here, and the
    # access token comes from `ccred get --access-token`, approved by this review.
    return JSONResponse({"settings": build.settings, "credentials": credentials, "oauth": oauth})


async def _review_upfront(
    session_id: str, body: UpfrontRequestBody, origin: SkillCommandOrigin | None = None
) -> Response:
    domains = sorted({domain.strip().lower() for domain in body.domains})
    if invalid := [domain for domain in domains if not _DECLARABLE_DOMAIN.fullmatch(domain)]:
        return Response(status_code=400, content=f"not a domain: {invalid[0]}", media_type="text/plain")
    if body.store_path is not None and not _STORE_PATH.fullmatch(body.store_path):
        return Response(status_code=400, content="not a Nix store path", media_type="text/plain")
    parsed = {raw: parse_tunnel(raw) for raw in body.tunnels}
    if invalid := [raw for raw, tunnel in parsed.items() if tunnel is None]:
        return Response(status_code=400, content=f"not a HOST:PORT: {invalid[0]}", media_type="text/plain")
    tunnels = sorted({tunnel for tunnel in parsed.values() if tunnel is not None})
    vault_paths = sorted(set(body.credentials))
    token_paths = sorted(set(body.oauth))
    if not domains and not tunnels and not vault_paths and not token_paths:
        return Response(status_code=400, content="nothing requested", media_type="text/plain")
    # An address is checked without a lookup, so an internal one never reaches the sentinel.
    if refusal := await _internal_destination(session_id, [(d, 443) for d in domains if ip_literal(d)]):
        return _boundary_denied(refusal)

    try:
        credential_registry = await server._credential_registry_for_session(session_id)
    except KeyError:
        raise HTTPException(status_code=403, detail="Session owner is not configured") from None

    active = server._engine.get_or_activate(session_id)
    limit = await _credential_limit(active)
    if limit is not None and (outside := [path for path in sorted({*vault_paths, *token_paths}) if path not in limit]):
        return _outside_limit(active, outside, "upfront")
    sandbox_mgr = server._engine.sandbox_mgr
    running = sandbox_mgr.running_exec(session_id)
    if running is None:
        return _boundary_denied(ORPHANED_REQUEST_REJECTION)
    async with running.review_lock:
        # The exec can end while this request waits for its turn.
        if not sandbox_mgr.is_running(running):
            return _boundary_denied(EXEC_ENDED_REJECTION)
        denial = await _review_ungranted(
            active,
            running,
            credential_registry,
            domains=domains,
            tunnels=tunnels,
            vault_paths=vault_paths,
            token_paths=token_paths,
            store_path=body.store_path,
            origin=origin,
        )
    if denial is not None:
        return denial
    return await _open_tunnels(running, tunnels)


async def _review_ungranted(
    active: ActiveSession,
    running: RunningExec,
    credential_registry: CredentialRegistryProtocol,
    *,
    domains: list[str],
    tunnels: list[Tunnel],
    vault_paths: list[str],
    token_paths: list[str],
    store_path: str | None,
    origin: SkillCommandOrigin | None,
) -> Response | None:
    """Review what of an up-front request *running* has not been granted yet, and grant it; returns the denial.

    Runs under the exec's review lock: what is granted must not change between the look and the grant.
    """
    session_id = active.state.session_id
    sandbox_mgr = server._engine.sandbox_mgr
    effective_domains = sandbox_mgr.get_effective_domains(session_id)
    pending_domains = [domain for domain in domains if not domain_allowed(domain, effective_domains)]
    # A tunnel whose host is already allowed adds nothing the exec could not reach: it opens without a review.
    pending_tunnels = [tunnel for tunnel in tunnels if not domain_allowed(tunnel.host, effective_domains)]
    pending_paths = [path for path in vault_paths if (path, "password") not in running.credentials]
    pending_tokens = [path for path in token_paths if (path, "oauth_access_token") not in running.credentials]
    if not pending_domains and not pending_tunnels and not pending_paths and not pending_tokens:
        return None

    metadata: dict[str, CredentialMetadata] = {}
    for path in sorted({*pending_paths, *pending_tokens}):
        try:
            metadata[path] = await credential_registry.fetch_metadata(path)
        except HiddenCredentialError:
            return _hidden(active, path, "upfront")
        except KeyError:
            return Response(status_code=404, content=f"credential not found: {path}", media_type="text/plain")
        except CredentialBackendError as exc:
            return _credential_backend_unavailable(exc)
    credentials = [metadata[path] for path in pending_paths]
    access_tokens = [metadata[path] for path in pending_tokens]
    if active.security is None or active.sentinel is None:
        return _boundary_denied("Session not initialized")

    with server._engine.llm_request_recording(active):
        try:
            evaluation = await evaluate_upfront_request_with(
                active.security,
                active.sentinel,
                UpfrontRequest(
                    domains=pending_domains,
                    credentials=credentials,
                    access_tokens=access_tokens,
                    tunnels=[str(tunnel) for tunnel in pending_tunnels],
                    store_path=store_path,
                    origin=origin,
                ),
                running.command,
                follow_up=running.boundary_reviewed,
                usage_tracker=active.usage_tracker,
                assert_llm_budget_available=lambda: server._engine._assert_llm_budget_available(active),
                usage_limits=server._engine._remaining_aux_usage_limits(active),
            )
        except (SessionBudgetExceededError, UsageLimitExceeded) as exc:
            return _boundary_denied(str(exc))
    if not sandbox_mgr.is_running(running):
        return _boundary_denied(EXEC_ENDED_REJECTION)
    running.boundary_reviewed = True
    if not evaluation.allowed:
        return _boundary_denied(evaluation.rejection)
    # Names are resolved only now, after the decision, like the proxy does: resolving first would let a sandbox
    # send data out as DNS queries for names nobody approved. The proxy would refuse them on connect anyway;
    # refusing here tells the command why instead of a bare 403 on its CONNECT.
    names = [(d, 443) for d in pending_domains if not d.startswith("*.") and not ip_literal(d)]
    if refusal := await _internal_destination(session_id, names + [(t.host, t.port) for t in pending_tunnels]):
        return _boundary_denied(refusal)
    running.domains.update(pending_domains)
    running.domains.update(tunnel.host for tunnel in pending_tunnels)
    running.credentials.update((path, "password") for path in pending_paths)
    running.credentials.update((path, "oauth_access_token") for path in pending_tokens)
    return None


async def _internal_destination(session_id: str, hosts: list[tuple[str, int]]) -> str | None:
    """The proxy's refusal for the first internal host the proxy would not connect to, or None."""
    for host, port in hosts:
        try:
            await server._destinations.resolve(host, port)
        except DestinationRefusedError as exc:
            server._engine.sandbox_mgr.notify_domain_access(session_id, host, False, str(exc))
            return str(exc)
        except OSError:
            # Unresolvable now: the proxy answers the connection itself.
            continue
    return None


async def _open_tunnels(running: RunningExec, tunnels: list[Tunnel]) -> Response:
    if not tunnels:
        return Response(status_code=200)
    try:
        failure = await server._engine.sandbox_mgr.open_tunnels(running, tunnels)
    except ExecEndedError:
        return _boundary_denied(EXEC_ENDED_REJECTION)
    if failure is not None:
        return Response(status_code=502, content=failure, media_type="text/plain")
    return Response(status_code=200)


@sandbox_app.get("/credentials/{vault_path:path}")
async def fetch_credential(
    request: Request,
    vault_path: str,
    kind: CredentialValueKind = "password",
) -> Response:
    """Fetch a credential value (sentinel-gated, may escalate to user)."""
    session_id = _authenticate_sandbox(request.headers.get("authorization"))
    if session_id is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if (orphaned := _refuse_orphaned(session_id)) is not None:
        return orphaned

    try:
        credential_registry = await server._credential_registry_for_session(session_id)
    except KeyError:
        raise HTTPException(status_code=403, detail="Session owner is not configured") from None

    active = server._engine.get_or_activate(session_id)
    # Before the vault is read, the YOLO bypass, this exec's grants and the sentinel.
    limit = await _credential_limit(active)
    if limit is not None and vault_path not in limit:
        return _outside_limit(active, [vault_path], "fetch")
    try:
        meta = await credential_registry.fetch_metadata(vault_path)
        credential_registry.require_supported(vault_path, kind)
    except HiddenCredentialError:
        return _hidden(active, vault_path, "fetch")
    except KeyError:
        return Response(status_code=404, content="Credential not found")
    except UnsupportedCredentialValueKindError as exc:
        return Response(status_code=400, content=str(exc), media_type="text/plain")
    except CredentialBackendError as exc:
        return _credential_backend_unavailable(exc)

    denial = await _gate_credential_request(
        active,
        (vault_path, kind),
        lambda security, sentinel, command, follow_up: evaluate_credential_with(
            security,
            sentinel,
            vault_path,
            meta.name,
            meta.description,
            f"`ccred get` ({kind})",
            command,
            follow_up=follow_up,
            usage_tracker=active.usage_tracker,
            assert_llm_budget_available=lambda: server._engine._assert_llm_budget_available(active),
            usage_limits=server._engine._remaining_aux_usage_limits(active),
            audit_args={"operation": "fetch", "vault_path": vault_path, "value_kind": kind},
        ),
    )
    if denial is not None:
        return denial

    try:
        # After the review, so a denial reads nothing from the vault.
        value = await fetch_for_sandbox(credential_registry, vault_path, kind)
    except KeyError:
        return Response(status_code=404, content="Credential not found")
    except (UnsupportedCredentialValueKindError, OAuthStateRefusedError) as exc:
        return Response(status_code=400, content=str(exc), media_type="text/plain")
    except CredentialBackendError as exc:
        return _credential_backend_unavailable(exc)

    active.vended_credentials.record(vault_path, kind, value)
    return Response(content=value, media_type="application/json" if kind == "json" else "text/plain")


# A forced refresh mints a new token at the provider; the bridge needs one after a 401, a loop would need many.
_SECOND_REFRESH_REJECTION = (
    "Denied: this exec already refreshed this access token once. A new exec asks again, with its own review."
)


@sandbox_app.get("/oauth-token/{vault_path:path}")
async def fetch_oauth_access_token(request: Request, vault_path: str, refresh: bool = False) -> Response:
    """A short-lived access token from an OAuth vault entry (``ccred get --access-token``).

    Carapace refreshes the entry; its refresh token never leaves the server. Reviewed like a credential and
    granted for the rest of the exec. *refresh* forces a new token, once per exec and entry.
    """
    session_id = _authenticate_sandbox(request.headers.get("authorization"))
    if session_id is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if (orphaned := _refuse_orphaned(session_id)) is not None:
        return orphaned
    try:
        credential_registry = await server._credential_registry_for_session(session_id)
    except KeyError:
        raise HTTPException(status_code=403, detail="Session owner is not configured") from None
    active = server._engine.get_or_activate(session_id)
    limit = await _credential_limit(active)
    if limit is not None and vault_path not in limit:
        return _outside_limit(active, [vault_path], "fetch")
    try:
        meta = await credential_registry.fetch_metadata(vault_path)
    except HiddenCredentialError:
        return _hidden(active, vault_path, "fetch")
    except KeyError:
        return Response(status_code=404, content="Credential not found")
    except CredentialBackendError as exc:
        return _credential_backend_unavailable(exc)

    audit_args = {"operation": "fetch", "vault_path": vault_path, "value_kind": "oauth_access_token"}
    denial = await _gate_credential_request(
        active,
        (vault_path, "oauth_access_token"),
        lambda security, sentinel, command, follow_up: evaluate_credential_with(
            security,
            sentinel,
            vault_path,
            meta.name,
            meta.description,
            "`ccred get --access-token` (short-lived OAuth access token; the refresh token stays with Carapace)",
            command,
            follow_up=follow_up,
            usage_tracker=active.usage_tracker,
            assert_llm_budget_available=lambda: server._engine._assert_llm_budget_available(active),
            usage_limits=server._engine._remaining_aux_usage_limits(active),
            audit_args=audit_args,
        ),
    )
    if denial is not None:
        return denial
    if refresh:
        running = server._engine.sandbox_mgr.running_exec(session_id)
        if running is None:
            return _boundary_denied(EXEC_ENDED_REJECTION)
        if vault_path in running.oauth_refreshed:
            return _boundary_denied(_SECOND_REFRESH_REJECTION)
        running.oauth_refreshed.add(vault_path)

    try:
        token = await oauth_access_token(credential_registry, vault_path, refresh=refresh)
    except NotOAuthStateError as exc:
        return Response(status_code=400, content=str(exc), media_type="text/plain")
    except CredentialBackendError as exc:
        return _credential_backend_unavailable(exc)
    active.vended_credentials.record(vault_path, "password", token)
    return Response(content=token, media_type="text/plain")
