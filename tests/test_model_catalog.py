from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx
import pytest

from carapace.model_catalog import CatalogError, CatalogModel, ModelKind, TokenPrice, fetch_litellm_catalog

BASE_URL = "https://llm.example.com/v1"


def _answering(response: httpx.Response, requests: list[httpx.Request] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return response

    return httpx.MockTransport(handler)


async def _litellm_models(*groups: dict[str, Any]) -> list[CatalogModel]:
    return await fetch_litellm_catalog(
        BASE_URL, "sk-test", transport=_answering(httpx.Response(200, json={"data": groups}))
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "base_url", ["https://llm.example.com/v1", "https://llm.example.com/v1/", "https://llm.example.com"]
)
async def test_litellm_is_asked_next_to_the_openai_api(base_url: str) -> None:
    requests: list[httpx.Request] = []

    assert (
        await fetch_litellm_catalog(
            base_url, "sk-test", transport=_answering(httpx.Response(200, json={"data": []}), requests)
        )
        == []
    )

    assert [str(request.url) for request in requests] == ["https://llm.example.com/model_group/info"]
    assert requests[0].headers["Authorization"] == "Bearer sk-test"


@pytest.mark.asyncio
async def test_litellm_metadata_is_taken_over() -> None:
    models = await _litellm_models(
        {
            "model_group": "gemini/gemini-3.5-flash",
            "providers": ["gemini"],
            "mode": "chat",
            "max_input_tokens": 1048576.0,
            "supports_vision": True,
            "supports_function_calling": True,
            "supports_reasoning": True,
            "supported_reasoning_efforts": ["none", "low", "high"],
        }
    )

    assert models == [
        CatalogModel(
            name="gemini/gemini-3.5-flash",
            kind=ModelKind.chat,
            context_window=1_048_576,
            vision=True,
            tools=True,
            thinking=True,
            thinking_optional=True,
            thinking_efforts=("low", "high"),
        )
    ]


@pytest.mark.asyncio
async def test_litellm_model_without_metadata_is_unknown_not_unsupported() -> None:
    bare = {"mode": None, "max_input_tokens": None, "supports_vision": False, "supports_function_calling": False}
    models = await _litellm_models(
        {"model_group": "self-hosted", **bare},
        {"model_group": "self-hosted-vision", **bare, "supports_vision": True},
        # What LiteLLM reports if the proxy's config has neither model info nor a mode.
        {"model_group": "without-info", **bare, "mode": "chat", "supports_reasoning": False},
    )

    assert models == [
        CatalogModel(name="self-hosted"),
        CatalogModel(name="self-hosted-vision", vision=True),
        CatalogModel(name="without-info", kind=ModelKind.chat),
    ]


@pytest.mark.asyncio
async def test_a_litellm_price_of_zero_only_counts_with_metadata() -> None:
    known = {"mode": "chat", "max_input_tokens": 8192}
    free = {"input_cost_per_token": 0.0, "output_cost_per_token": 0.0}
    models = await _litellm_models(
        {"model_group": "a-priced", **known, "input_cost_per_token": 2e-06, "output_cost_per_token": 1e-05},
        {"model_group": "b-free", **known, **free},
        {"model_group": "c-without-metadata", "mode": "chat", **free},
        # An admin can set the price of a model that LiteLLM knows nothing else about.
        {"model_group": "d-only-priced", "mode": None, "input_cost_per_token": 3e-07, "output_cost_per_token": 0.0},
        {"model_group": "e-silent", **known},
    )

    assert [model.price for model in models] == [
        TokenPrice(input=Decimal(2), output=Decimal(10)),
        TokenPrice(input=Decimal(0), output=Decimal(0)),
        None,
        TokenPrice(input=Decimal("0.3"), output=Decimal(0)),
        None,
    ]


@pytest.mark.asyncio
async def test_litellm_efforts_decide_over_the_reasoning_flag() -> None:
    models = await _litellm_models(
        {"model_group": "a", "mode": "chat", "supports_reasoning": False, "supported_reasoning_efforts": ["low"]},
        {"model_group": "b", "mode": "chat", "supports_reasoning": True, "supported_reasoning_efforts": []},
        {
            "model_group": "c",
            "mode": "chat",
            "max_input_tokens": 8192,
            "supports_reasoning": False,
            "supported_reasoning_efforts": [],
        },
    )

    assert [(model.thinking, model.thinking_optional, model.thinking_efforts) for model in models] == [
        (True, False, ("low",)),
        (True, None, None),
        (False, None, None),
    ]


@pytest.mark.asyncio
async def test_litellm_kinds() -> None:
    modes = ["responses", "image_edit", "audio_speech", "ocr"]
    models = await _litellm_models(*({"model_group": mode, "mode": mode} for mode in modes))

    assert {model.name: model.kind for model in models} == {
        "responses": ModelKind.chat,
        "image_edit": ModelKind.image,
        "audio_speech": ModelKind.audio,
        "ocr": ModelKind.other,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(401), "rejected the API key"),
        (httpx.Response(404), "answered with HTTP 404"),
        (httpx.Response(302, headers={"Location": "https://login.example.com"}), "answered with HTTP 302"),
        (httpx.Response(200, text="<html>"), "did not answer with a model list"),
        (httpx.Response(200, json={"object": "list"}), "did not answer with a model list"),
    ],
)
async def test_catalog_errors_say_what_is_wrong(response: httpx.Response, message: str) -> None:
    with pytest.raises(CatalogError, match=message):
        await fetch_litellm_catalog(BASE_URL, "sk-wrong", transport=_answering(response))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "problem"),
    [("llm.example.com", "is not reachable"), ("https://llm.example.com:port", "is not a valid URL")],
)
async def test_catalog_reports_an_unusable_base_url(base_url: str, problem: str) -> None:
    with pytest.raises(CatalogError, match=problem):
        await fetch_litellm_catalog(base_url, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", ["sk-secret\n", "sk-secret ", "sk-se\ncret", "sk-secret…"])
async def test_an_unusable_key_is_not_quoted(api_key: str) -> None:
    with pytest.raises(CatalogError, match="The API key has characters") as error:
        await fetch_litellm_catalog(BASE_URL, api_key)

    assert "sk-" not in str(error.value)
    assert error.value.__cause__ is None
