"""What a request that doesn't match its route's model is answered with, on every app of the server."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


async def _answer_without_values(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's own answer also has the submitted value, which for a missing field is the whole body, secrets included.
    detail = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": detail})


def hide_submitted_values(app: FastAPI) -> None:
    app.exception_handler(RequestValidationError)(_answer_without_values)
