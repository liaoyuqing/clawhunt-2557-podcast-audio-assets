"""FastAPI application factory."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import __version__
from app.api.audio_assets import router as audio_assets_router
from app.config import get_settings


def create_app() -> FastAPI:
    """Build the ASGI application."""

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    application = FastAPI(
        title="Podcast audio assets",
        version=__version__,
        description=(
            "Upload registration for podcast audio: presigned PUT into the "
            "customer owned S3 compatible bucket, ffprobe metadata probing and "
            "sha256 deduplication."
        ),
    )
    application.include_router(audio_assets_router)

    @application.exception_handler(RequestValidationError)
    async def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "detail": {
                    "code": "VALIDATION_ERROR",
                    "message": "request payload failed validation",
                    "errors": [
                        {"loc": list(item.get("loc", [])), "msg": item.get("msg", "")}
                        for item in exc.errors()
                    ],
                }
            },
        )

    @application.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    return application


app = create_app()
