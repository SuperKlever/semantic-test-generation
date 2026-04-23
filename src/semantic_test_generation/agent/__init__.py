from __future__ import annotations

from typing import Any

__all__ = ["LangGraphSemanticTestAgent"]


def __getattr__(name: str) -> Any:
    if name == "LangGraphSemanticTestAgent":
        from .core import LangGraphSemanticTestAgent

        return LangGraphSemanticTestAgent
    raise AttributeError(name)
