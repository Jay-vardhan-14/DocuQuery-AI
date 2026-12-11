"""Vercel ASGI entrypoint exposing the FastAPI application."""

import logging
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from app.main import app
except Exception as exc:
    logging.exception("Failed to import app.main: %s", exc)
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    # Redact credentials if a connection URI appears in the error message
    safe_msg = re.sub(r"://[^:@/\s]+:[^@/\s]+@", "://***:***@", str(exc))
    err_type = type(exc).__name__

    app = FastAPI(title="DocuQuery AI (Startup Error)")

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def startup_error(full_path: str):
        return JSONResponse(
            status_code=500,
            content={
                "status": "startup_error",
                "error_type": err_type,
                "detail": safe_msg,
            },
        )

__all__ = ["app"]
