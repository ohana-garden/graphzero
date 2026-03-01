"""Minimal structlog shim.

Graph Zero uses `structlog` for structured logging (key/value pairs).
The execution environment for these artifacts may not include structlog,
so this shim provides a compatible subset of the API used in the repo.

It:
- accepts arbitrary keyword fields without crashing
- preserves `exc_info` behaviour

If you install the real `structlog` package, it will shadow this module.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional


def _render(msg: str, fields: Dict[str, Any]) -> str:
    if not fields:
        return msg
    parts = []
    for k, v in fields.items():
        try:
            parts.append(f"{k}={v!r}")
        except Exception:
            parts.append(f"{k}=<unrepr>")
    return msg + " | " + " ".join(parts)


class _ShimLogger:
    def __init__(self, name: str = "graphzero"):
        self._log = logging.getLogger(name)

    def bind(self, **_kw: Any) -> "_ShimLogger":
        # We intentionally ignore binding in the shim.
        return self

    def _emit(self, lvl: int, msg: str, *args: Any, **kw: Any) -> None:
        exc_info: Optional[Any] = kw.pop("exc_info", None)
        rendered = _render(msg, kw)
        self._log.log(lvl, rendered, *args, exc_info=exc_info)

    def info(self, msg: str, *a: Any, **kw: Any) -> None:
        self._emit(logging.INFO, msg, *a, **kw)

    def warning(self, msg: str, *a: Any, **kw: Any) -> None:
        self._emit(logging.WARNING, msg, *a, **kw)

    def error(self, msg: str, *a: Any, **kw: Any) -> None:
        self._emit(logging.ERROR, msg, *a, **kw)

    def debug(self, msg: str, *a: Any, **kw: Any) -> None:
        self._emit(logging.DEBUG, msg, *a, **kw)

    def exception(self, msg: str, *a: Any, **kw: Any) -> None:
        kw.setdefault("exc_info", True)
        self._emit(logging.ERROR, msg, *a, **kw)


def get_logger(name: str = "graphzero", **_kw: Any) -> _ShimLogger:
    return _ShimLogger(name)
