"""Uniform error payloads.

Every domain failure is an HTTPException whose detail is a mapping with a
machine readable code plus a human readable message; clients branch on the
code without parsing prose.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException


def api_error(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    detail: dict[str, Any] = {"code": code, "message": message}
    detail.update(extra)
    return HTTPException(status_code=status_code, detail=detail)
