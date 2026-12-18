"""Slighty V0.1.7 — Deferred package import proxy."""
from __future__ import annotations

import importlib
import importlib.util
from typing import Any, Callable, Optional


def installed(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


class LazyModule:
    __slots__ = ("_name", "_configure", "_module")

    def __init__(self, name: str, configure: Optional[Callable[[Any], None]] = None):
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_configure", configure)
        object.__setattr__(self, "_module", None)

    def _resolve(self) -> Any:
        mod = object.__getattribute__(self, "_module")
        if mod is None:
            mod = importlib.import_module(object.__getattribute__(self, "_name"))
            object.__setattr__(self, "_module", mod)
        cfg = object.__getattribute__(self, "_configure")
        if cfg is not None:
            cfg(mod)
        return mod

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._resolve(), attr)

    def __setattr__(self, attr: str, value: Any) -> None:
        setattr(self._resolve(), attr, value)

    def __dir__(self):
        return dir(self._resolve())

    def __repr__(self) -> str:
        name = object.__getattribute__(self, "_name")
        loaded = object.__getattribute__(self, "_module") is not None
        return f"<LazyModule {name!r} {'loaded' if loaded else 'deferred'}>"
