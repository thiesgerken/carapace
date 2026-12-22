"""Adapters against invented models in the shape that each provider documents."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx
import pytest

from carapace.model_catalog import (
    CatalogError,
    CatalogModel,
    ModelKind,
    TokenPrice,
    fetch_anthropic_catalog,
    fetch_google_catalog,
    fetch_openai_catalog,
    fetch_openai_compatible_catalog,
    fetch_openrouter_catalog,
)
from carapace.server.model_catalogs import Listing, with_catalog
from tests.model_entries import model_entry

LOCAL_URL = "http://llm.example.com:8080/v1"


class _Server:
    """Answers by path, each path with its responses in turn, and with 404 anywhere else."""

    def __init__(self, **responses: list[dict[str, Any]]) -> None:
        self._responses = responses
        self.requests: list[httpx.Request] = []
        self.transport = httpx.MockTransport(self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        remaining = self._responses.get(request.url.path)
        return httpx.Response(200, json=remaining.pop(0)) if remaining else httpx.Response(404)


def _supported(value: bool) -> dict[str, bool]:
    return {"supported": value}


@pytest.mark.asyncio
async def test_openai_reports_only_names() -> None:
    entry = {"object": "model", "created": 1, "owned_by": "openai", "shutdown_date": None}
    server = _Server(**{"/v1/models": [{"object": "list", "data": [{"id": "b", **entry}, {"id": "a", **entry}]}]})

    models = await fetch_openai_catalog("https://api.openai.com/v1", "sk-test", transport=server.transport)

    assert models == [CatalogModel(name="a"), CatalogModel(name="b")]
    assert str(server.requests[0].url) == "https://api.openai.com/v1/models"
    assert server.requests[0].headers["Authorization"] == "Bearer sk-test"


@pytest.mark.asyncio
async def test_anthropic_reads_capabilities_and_all_pages() -> None:
    effort = {**_supported(True), "low": _supported(True), "medium": _supported(True), "high": _supported(True)}
    big = {
        "id": "claude-big",
        "max_input_tokens": 1_000_000,
        "capabilities": {
            "image_input": _supported(True),
            "thinking": {**_supported(True), "types": {"disabled": _supported(False), "adaptive": _supported(True)}},
            "effort": {**effort, "xhigh": None, "max": _supported(True)},
        },
    }
    budget = {
        "id": "claude-budget",
        "max_input_tokens": 200_000,
        "capabilities": {
            "image_input": _supported(False),
            "thinking": {**_supported(True), "types": {"disabled": _supported(True)}},
            "effort": {level: _supported(False) for level in ("low", "medium", "high", "max")} | _supported(False),
        },
    }
    bare = {"id": "claude-bare", "max_input_tokens": None, "capabilities": None}
    server = _Server(
        **{
            "/v1/models": [
                {"data": [big, budget], "has_more": True, "first_id": "claude-big", "last_id": "claude-budget"},
                {"data": [bare], "has_more": False, "first_id": "claude-bare", "last_id": "claude-bare"},
            ]
        }
    )

    models = await fetch_anthropic_catalog("https://api.anthropic.com", "sk-test", transport=server.transport)

    chat = ModelKind.chat
    assert models == [
        CatalogModel(name="claude-bare", kind=chat),
        CatalogModel(
            name="claude-big",
            kind=chat,
            context_window=1_000_000,
            vision=True,
            thinking=True,
            thinking_optional=False,
            thinking_efforts=("low", "medium", "high", "max"),
        ),
        CatalogModel(
            name="claude-budget",
            kind=chat,
            context_window=200_000,
            vision=False,
            thinking=True,
            thinking_optional=True,
        ),
    ]
    assert [dict(request.url.params) for request in server.requests] == [
        {"limit": "1000"},
        {"limit": "1000", "after_id": "claude-budget"},
    ]
    assert server.requests[0].headers["x-api-key"] == "sk-test"


@pytest.mark.asyncio
async def test_google_reads_methods_and_all_pages() -> None:
    server = _Server(
        **{
            "/v1beta/models": [
                {
                    "models": [
                        {
                            "name": "models/gemini-chat",
                            "inputTokenLimit": 1_048_576,
                            "supportedGenerationMethods": ["generateContent", "countTokens"],
                            "thinking": True,
                        }
                    ],
                    "nextPageToken": "page-2",
                },
                {
                    "models": [
                        {"name": "models/embedder", "supportedGenerationMethods": ["embedContent"]},
                        {"name": "models/answers", "supportedGenerationMethods": ["generateAnswer"]},
                        {"name": "models/unclear"},
                    ],
                    "nextPageToken": "page-3",
                },
                {},
            ]
        }
    )

    models = await fetch_google_catalog("https://generativelanguage.googleapis.com", "key", transport=server.transport)

    assert models == [
        CatalogModel(name="answers", kind=ModelKind.other),
        CatalogModel(name="embedder", kind=ModelKind.embedding),
        CatalogModel(name="gemini-chat", kind=ModelKind.chat, context_window=1_048_576, thinking=True),
        CatalogModel(name="unclear"),
    ]
    assert [request.url.params.get("pageToken") for request in server.requests] == [None, "page-2", "page-3"]
    assert server.requests[0].headers["x-goog-api-key"] == "key"


@pytest.mark.asyncio
async def test_a_listing_that_never_ends_is_an_error() -> None:
    server = _Server(**{"/v1beta/models": [{"models": [], "nextPageToken": "same"} for _ in range(100)]})

    with pytest.raises(CatalogError, match="did not come to an end after 50 pages"):
        await fetch_google_catalog("https://generativelanguage.googleapis.com", "key", transport=server.transport)


@pytest.mark.asyncio
async def test_openrouter_reads_modalities_parameters_and_reasoning() -> None:
    def entry(name: str, outputs: list[str], **fields: Any) -> dict[str, Any]:
        architecture = {"input_modalities": ["text", "image"], "output_modalities": outputs}
        return {
            "id": name,
            "context_length": 128_000,
            "architecture": architecture,
            "supported_parameters": [],
            **fields,
        }

    server = _Server(
        **{
            "/api/v1/models/user": [
                {
                    "data": [
                        entry(
                            "a/optional",
                            ["text"],
                            supported_parameters=["tools", "reasoning"],
                            reasoning={"mandatory": False, "supported_efforts": ["high", "low", "none"]},
                        ),
                        entry("b/mandatory", ["text"], reasoning={"mandatory": True}),
                        entry("c/image", ["image"]),
                        entry("d/decisions", ["decisions"], supported_parameters=["seed"]),
                        entry("e/chat", ["text"], endpoints=["/api/v1/chat/completions", "/api/v1/responses"]),
                        entry("e/chat:batch", ["text"], endpoints=["/api/v1/batches"]),
                    ]
                }
            ]
        }
    )

    models = await fetch_openrouter_catalog("https://openrouter.ai/api/v1", "sk-test", transport=server.transport)

    known = {"context_window": 128_000, "vision": True}
    assert models == [
        CatalogModel(
            name="a/optional",
            kind=ModelKind.chat,
            tools=True,
            thinking=True,
            thinking_optional=True,
            thinking_efforts=("low", "high"),
            **known,
        ),
        CatalogModel(name="b/mandatory", kind=ModelKind.chat, thinking=True, thinking_optional=False, **known),
        CatalogModel(name="c/image", kind=ModelKind.other, **known),
        CatalogModel(name="d/decisions", kind=ModelKind.other, tools=False, thinking=False, **known),
        CatalogModel(name="e/chat", kind=ModelKind.chat, **known),
        CatalogModel(name="e/chat:batch", kind=ModelKind.other, **known),
    ]


def _llama_entry(name: str, inputs: list[str], outputs: list[str], **fields: Any) -> dict[str, Any]:
    return {"id": name, "architecture": {"input_modalities": inputs, "output_modalities": outputs}, **fields}


@pytest.mark.asyncio
async def test_llama_cpp_reports_the_usable_context_and_vision() -> None:
    meta = {"n_ctx": 32_768, "n_ctx_train": 131_072, "n_vocab": 128_256}
    server = _Server(**{"/v1/models": [{"data": [_llama_entry("local", ["text", "image"], ["text"], meta=meta)]}]})

    models = (await fetch_openai_compatible_catalog(f"{LOCAL_URL}/", None, transport=server.transport)).models

    assert models == [CatalogModel(name="local", context_window=32_768, vision=True)]
    assert len(server.requests) == 1
    assert "Authorization" not in server.requests[0].headers


@pytest.mark.asyncio
async def test_llama_cpp_router_reports_the_usable_context_next_to_the_trained_one() -> None:
    entry = _llama_entry("local", ["text"], ["text"], context_length=262_144, meta={"n_ctx": 32_000})
    server = _Server(**{"/v1/models": [{"data": [entry]}]})

    [model] = (await fetch_openai_compatible_catalog(LOCAL_URL, None, transport=server.transport)).models

    assert model.context_window == 32_000


_TEXT, _VISION = (["text"], ["text"]), (["text", "image"], ["text"])
_UNLOADED, _LOADED = {"value": "unloaded", "args": ["-c", "0"]}, {"value": "loaded", "args": ["-c", "0"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entry", "window", "vision"),
    [
        (_llama_entry("m", *_TEXT, status=_UNLOADED), 32_000, True),
        (_llama_entry("m", *_TEXT, status={"value": "loading"}), 32_000, True),
        (_llama_entry("m", *_TEXT, status=_UNLOADED, context_length=16_000), 16_000, True),
        (_llama_entry("m", *_VISION, status=_LOADED, meta={"n_ctx": 8_000}, context_length=262_144), 8_000, True),
        (_llama_entry("m", *_TEXT, status=_LOADED, meta={"n_ctx": 8_000}), 8_000, False),
        (_llama_entry("m", *_TEXT, meta=None), 32_000, True),
        # What a loaded model no longer has is unknown, and so is what any other server stops to report.
        (_llama_entry("m", *_TEXT, status=_LOADED), None, None),
        ({"id": "m", "object": "model"}, None, None),
        ({"id": "m", "status": "ready"}, None, None),
        ({"id": "m", "max_model_len": 4_096}, 4_096, None),
    ],
    ids=[
        "router, unloaded",
        "router, loading",
        "router, unloaded, says the usable window",
        "router, loaded, says both windows",
        "router, loaded with a smaller window",
        "single model, still loading",
        "router, loaded without a window",
        "other server",
        "other server with a status of its own",
        "vLLM",
    ],
)
async def test_a_sync_keeps_what_is_known_about_a_model_that_is_not_loaded(
    entry: dict[str, Any], window: int | None, vision: bool | None
) -> None:
    known = CatalogModel(name="m", context_window=32_000, vision=True)
    model = model_entry("openai-chat:m", base_url=LOCAL_URL).model_copy(update={"catalog": known})
    server = _Server(**{"/v1/models": [{"data": [entry]}]})

    catalog = await fetch_openai_compatible_catalog(LOCAL_URL, None, transport=server.transport)
    listing = Listing(catalog.models, not_loaded=catalog.not_loaded)
    [synced] = with_catalog([model], model.connection.prefix, listing, listed_before={"m"})

    assert synced.catalog == CatalogModel(name="m", context_window=window, vision=vision)
    # Without a record from before there is nothing to keep.
    [added] = with_catalog(
        [model.model_copy(update={"catalog": None})], model.connection.prefix, listing, listed_before=()
    )
    assert added.catalog == catalog.models[0]


@pytest.mark.asyncio
async def test_llama_cpp_router_claims_nothing_about_models_it_has_not_loaded() -> None:
    text = ["text"]
    server = _Server(
        **{
            "/v1/models": [
                {
                    "data": [
                        _llama_entry("loaded", text, text, context_length=8192, meta={"n_ctx": 8192}),
                        _llama_entry("not-loaded", text, text, context_length=4096),
                        _llama_entry("decider", text, ["decisions"]),
                        _llama_entry("speaker", text, ["audio"]),
                    ]
                }
            ]
        }
    )

    models = (await fetch_openai_compatible_catalog(LOCAL_URL, "key", transport=server.transport)).models

    assert models == [
        CatalogModel(name="decider", kind=ModelKind.other),
        CatalogModel(name="loaded", context_window=8192, vision=False),
        CatalogModel(name="not-loaded", context_window=4096),
        CatalogModel(name="speaker", kind=ModelKind.audio),
    ]


@pytest.mark.asyncio
async def test_lm_studio_adds_metadata_from_its_own_api() -> None:
    def capabilities(options: list[str] | None) -> dict[str, Any]:
        reasoning = {"reasoning": {"allowed_options": options, "default": options[0]}} if options else {}
        return {"vision": True, "trained_for_tool_use": False, **reasoning}

    def llm(key: str, options: list[str] | None, *instances: tuple[str, int]) -> dict[str, Any]:
        loaded = [{"id": name, "config": {"context_length": context}} for name, context in instances]
        return {
            "type": "llm",
            "key": key,
            "loaded_instances": loaded,
            "max_context_length": 262_144,
            "capabilities": capabilities(options),
        }

    embedding = {"type": "embedding", "key": "embedder", "loaded_instances": [], "max_context_length": 2048}
    names = ["org/switchable", "org/always", "org/levels", "my-instance", "embedder", "unlisted"]
    server = _Server(
        **{
            "/v1/models": [{"object": "list", "data": [{"id": name, "object": "model"} for name in names]}],
            "/api/v1/models": [
                {
                    "models": [
                        llm("org/switchable", ["off", "on"], ("org/switchable", 4096)),
                        llm("org/always", ["on"]),
                        llm("org/levels", ["off", "low", "high"], ("other", 1024), ("my-instance", 8192)),
                        embedding,
                    ]
                }
            ],
        }
    )

    models = {
        model.name: model
        for model in (await fetch_openai_compatible_catalog(LOCAL_URL, "key", transport=server.transport)).models
    }

    known = {"kind": ModelKind.chat, "vision": True, "tools": False, "thinking": True}
    levels = {"thinking_optional": True, "thinking_efforts": ("low", "high")}
    assert models == {
        "org/switchable": CatalogModel(name="org/switchable", context_window=4096, thinking_optional=True, **known),
        "org/always": CatalogModel(name="org/always", context_window=262_144, thinking_optional=False, **known),
        "org/levels": CatalogModel(name="org/levels", context_window=1024, **levels, **known),
        "my-instance": CatalogModel(name="my-instance", context_window=8192, **levels, **known),
        "embedder": CatalogModel(name="embedder", kind=ModelKind.embedding, context_window=2048),
        "unlisted": CatalogModel(name="unlisted"),
    }
    assert [request.url.path for request in server.requests] == ["/v1/models", "/api/v1/models"]
    assert server.requests[1].headers["Authorization"] == "Bearer key"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "is_lm_studio"),
    [
        (httpx.Response(404), False),
        (httpx.Response(405), False),
        (httpx.Response(200, text="<html></html>"), False),
        (httpx.Response(501), False),
        # These say nothing about the server, so its models can't be listed without their metadata.
        (httpx.Response(503), None),
        (httpx.Response(429), None),
        (httpx.ReadTimeout("slow"), None),
        (httpx.ConnectError("refused"), None),
    ],
)
async def test_a_server_that_may_be_lm_studio_is_never_listed_without_its_metadata(
    answer: httpx.Response | httpx.TransportError, is_lm_studio: bool | None
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{"id": "a", "object": "model"}]})
        if isinstance(answer, httpx.TransportError):
            raise answer
        return answer

    listing = fetch_openai_compatible_catalog(LOCAL_URL, None, transport=httpx.MockTransport(respond))

    if is_lm_studio is None:
        with pytest.raises(CatalogError):
            await listing
    else:
        assert (await listing).models == [CatalogModel(name="a")]


@pytest.mark.asyncio
async def test_vllm_reports_the_context_window() -> None:
    entry = {"id": "org/model", "object": "model", "owned_by": "vllm", "root": "org/model", "max_model_len": 32_768}
    server = _Server(**{"/v1/models": [{"data": [entry]}]})

    models = (await fetch_openai_compatible_catalog(LOCAL_URL, None, transport=server.transport)).models

    assert models == [CatalogModel(name="org/model", context_window=32_768)]
    assert len(server.requests) == 1


@pytest.mark.asyncio
async def test_other_compatible_servers_list_names_without_metadata() -> None:
    server = _Server(**{"/v1/models": [{"data": [{"id": "plain", "object": "model"}]}]})

    assert (await fetch_openai_compatible_catalog(LOCAL_URL, None, transport=server.transport)).models == [
        CatalogModel(name="plain")
    ]


@pytest.mark.asyncio
async def test_the_providers_reason_is_part_of_the_error() -> None:
    body = {"error": {"code": 400, "message": "API key not valid.", "status": "INVALID_ARGUMENT"}}
    transport = httpx.MockTransport(lambda _request: httpx.Response(400, json=body))

    with pytest.raises(CatalogError, match="HTTP 400: API key not valid"):
        await fetch_google_catalog("https://generativelanguage.googleapis.com", "wrong", transport=transport)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401])
async def test_a_key_that_the_server_quotes_is_not_part_of_the_error(status: int) -> None:
    body = {"error": {"message": "Invalid key sk-secret"}}
    transport = httpx.MockTransport(lambda _request: httpx.Response(status, json=body))

    with pytest.raises(CatalogError) as error:
        await fetch_openai_compatible_catalog(LOCAL_URL, "sk-secret", transport=transport)

    assert "sk-secret" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["127.0.0.1:9", "llm.example.com:port"])
@pytest.mark.parametrize("password", ["hunter2", "hun/ter2"])
async def test_credentials_in_the_url_are_not_part_of_the_error(host: str, password: str) -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(CatalogError) as error:
        await fetch_openai_catalog(f"https://user:{password}@{host}/v1", "key", transport=httpx.MockTransport(refuse))

    assert str(error.value).startswith(f"https://{host}/v1/models is not")
    assert "hun" not in str(error.value) and "user" not in str(error.value)


@pytest.mark.asyncio
async def test_openrouter_prices_leave_out_routers_and_models_billed_per_request() -> None:
    def entry(name: str, **pricing: str) -> dict[str, Any]:
        architecture = {"input_modalities": ["text"], "output_modalities": ["text"]}
        return {"id": name, "architecture": architecture, "supported_parameters": [], "pricing": pricing}

    listing = [
        entry("a/priced", prompt="0.0000025", completion="0.00001", request="0.005", web_search="0.01"),
        entry("b/free:free", prompt="0", completion="0"),
        entry("c/router", prompt="-1", completion="-1"),
        entry("d/per-request", prompt="0", completion="0", request="0.08"),
    ]
    server = _Server(**{"/api/v1/models/user": [{"data": listing}]})

    models = await fetch_openrouter_catalog("https://openrouter.ai/api/v1", "sk-test", transport=server.transport)

    assert [model.price for model in models] == [
        TokenPrice(input=Decimal("2.5"), output=Decimal(10)),
        TokenPrice(input=Decimal(0), output=Decimal(0)),
        None,
        None,
    ]
