from __future__ import annotations

from typing import Any

from .registry import resolve_configured_engines


BROWSER_RUNTIME_SERVICE = "browser.runtime.v1"
BROWSER_HANDOFF_PROTOCOL = "hsr.browser-handoff.v1"


def _game_backend(script_config: Any) -> str:
    if isinstance(script_config, dict):
        game = script_config.get("Game")
        value = game.get("Backend") if isinstance(game, dict) else None
    else:
        try:
            value = script_config.get("Game", "Backend")
        except (AttributeError, KeyError, TypeError):
            value = getattr(getattr(script_config, "Game", None), "Backend", None)
    normalized = str(value or "local").strip().lower()
    return (
        normalized
        if normalized in {"local", "mas_cloud", "native_owned"}
        else "local"
    )


def build_browser_capability(
    *,
    registry: Any,
    script_config: Any,
    browser_runtime: Any | None,
) -> dict[str, Any]:
    """Report the current local-game contract.

    HSR direct control only changes which native CLI consumes the user's
    snapshot.  MAS still owns StarRail.exe startup/shutdown, so legacy backend
    selections are intentionally ignored until an external-owner bridge exists.
    """

    requested_backend = _game_backend(script_config)
    engines = resolve_configured_engines(script_config)
    adapter_bridges: list[dict[str, Any]] = []

    for engine in engines:
        try:
            descriptor = registry.get_group(engine).descriptor
        except LookupError:
            continue
        adapter_bridges.append(
            {
                "engine": engine,
                "upstream_version": descriptor.version,
                "compatibility": descriptor.browser_handoff_compatibility,
                "upstream_supported": descriptor.browser_handoff_upstream_supported,
            }
        )

    return {
        "service": BROWSER_RUNTIME_SERVICE,
        "handoff_protocol": BROWSER_HANDOFF_PROTOCOL,
        "service_available": browser_runtime is not None,
        "backend": "local",
        "requested_backend": requested_backend,
        "ready": True,
        "blockers": [],
        "adapter_bridges": adapter_bridges,
        "profile_contract": {
            "namespace": "hsr-<script_id>",
            "profile_id": "<user_id>",
            "token_persistence": "memory-only",
        },
    }


__all__ = [
    "BROWSER_HANDOFF_PROTOCOL",
    "BROWSER_RUNTIME_SERVICE",
    "build_browser_capability",
]
