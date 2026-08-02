from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .contracts import (
    HSRController,
    HSRNativeControlProvider,
    HSRTaskCatalogProvider,
    HSRUpdateProvider,
)


class HSRAdapterPlugin:
    """Shared atomic lifecycle for one HSR task-catalog/controller pair."""

    needs = ["hsr.registry.v1"]
    task_catalog_factory: Callable[[], HSRTaskCatalogProvider]
    controller_factory: Callable[[], HSRController]
    update_provider_factory: Callable[[], HSRUpdateProvider] | None = None
    native_control_factory: Callable[[], HSRNativeControlProvider] | None = None
    task_catalog_service: str
    controller_service: str
    update_service: str | None = None
    native_control_service: str | None = None
    display_name: str

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.catalog = self.task_catalog_factory()
        self.controller = self.controller_factory()
        self.update_provider = (
            self.update_provider_factory()
            if self.update_provider_factory is not None
            else None
        )
        self.native_control = (
            self.native_control_factory()
            if self.native_control_factory is not None
            else None
        )

    async def on_start(self) -> None:
        registry = self.ctx.get("hsr.registry.v1")
        if registry is None:
            raise RuntimeError("hsr.registry.v1 不可用")

        registered = False
        try:
            registration = {
                "owner": self.ctx.instance_id,
                "task_catalog": self.catalog,
                "controller": self.controller,
                "update_provider": self.update_provider,
            }
            if self.native_control is not None:
                registration["native_control"] = self.native_control
            registry.register_group(
                **registration,
            )
            registered = True
            self.ctx.set(self.task_catalog_service, self.catalog)
            self.ctx.set(self.controller_service, self.controller)
            if self.update_service is not None:
                self.ctx.set(self.update_service, self.update_provider)
            if self.native_control_service is not None:
                self.ctx.set(self.native_control_service, self.native_control)
        except Exception:
            if registered:
                registry.unregister_owner(self.ctx.instance_id)
            self._clear_services()
            raise
        self.ctx.logger.info(f"{self.display_name} ready")

    async def on_stop(self, reason: str) -> None:
        await self._stop(reason=reason, final=False)

    async def on_unload(self) -> None:
        await self._stop(reason="unload", final=True)

    async def _stop(self, *, reason: str, final: bool) -> None:
        registry = self.ctx.get("hsr.registry.v1")
        if registry is not None:
            cleanup_errors = await registry.close_owner_sessions(self.ctx.instance_id)
            if cleanup_errors:
                self.ctx.logger.error(
                    f"{self.display_name} 活动会话清理失败: {'；'.join(cleanup_errors)}"
                )
                if not final:
                    return
            registry.unregister_owner(self.ctx.instance_id)

        self._clear_services()
        self.ctx.logger.info(f"{self.display_name} stopped, reason={reason}")

    def _clear_services(self) -> None:
        self.ctx.set(self.task_catalog_service, None)
        self.ctx.set(self.controller_service, None)
        if self.update_service is not None:
            self.ctx.set(self.update_service, None)
        if self.native_control_service is not None:
            self.ctx.set(self.native_control_service, None)
