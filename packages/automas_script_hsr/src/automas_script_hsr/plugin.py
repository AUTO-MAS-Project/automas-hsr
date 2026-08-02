from __future__ import annotations

import asyncio
import inspect
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.core import Config
from app.core.script_types import script_type_registry
from app.plugins import (
    PluginHttpRequest,
    PluginHttpResponse,
    ScriptAdapterDefinition,
    ScriptAdapterPlugin,
)
from app.plugins.realtime import schedule_plugin_snapshot
from app.plugins.script_config_store import ScriptConfigStore

from .browser_compat import BROWSER_RUNTIME_SERVICE, build_browser_capability
from .contracts import HSRManagedConfigProvider
from .registry import HSRRegistryService
from .runtime.config_access import resolve_script_storage
from .runtime.locks import (
    HSRExternalPathBusyError,
    acquire_external_path_locks,
    release_external_path_locks,
)
from .schema import HSRConfig, HSRUserConfig


DEFAULT_INSTANCE = {
    "name": "HSR 统一脚本入口",
    "enabled": True,
    "config": {},
}

schema = {
    "__no_plugin_config__": {
        "type": "boolean",
        "default": True,
        "hidden": True,
        "configurable": False,
        "title": "No plugin-level configuration",
    },
}


@dataclass(slots=True)
class _TrackedConfigurator:
    session: Any
    locks: list[asyncio.Lock]
    watcher: asyncio.Task[None] | None = None


class Plugin(ScriptAdapterPlugin):
    """注册 HSR 脚本类型、聚合服务和插件 HTTP 接口。"""

    provides = ["hsr.registry.v1"]
    wants = [BROWSER_RUNTIME_SERVICE]

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.registry = HSRRegistryService(on_change=self._on_registry_change)
        self.provider: Any = None
        self._configurators: dict[tuple[str, str], _TrackedConfigurator] = {}

    def build_script_adapters(self) -> list[ScriptAdapterDefinition]:
        return [
            ScriptAdapterDefinition(
                type_key="HSR",
                display_name="HSR脚本",
                hooks_factory=None,
                script_model=HSRConfig,
                user_model=HSRUserConfig,
                script_class_name="HSRPluginConfig",
                user_class_name="HSRPluginUserConfig",
                module="automas_script_hsr.schema",
                supported_modes=("AutoProxy", "ManualReview"),
                icon="HSR",
                editor_kind="plugin:automas_script_hsr",
                is_builtin=False,
                record_capability_resolver=self.registry.resolve_record_capability,
                manager_factory=self._build_manager,
                metadata={
                    "available": False,
                    "unavailable_reason": "请启用 SRA 或 M7A HSR 适配器",
                    "framework": "hsr",
                    "source": "automas_script_hsr",
                    "theme_color": "purple",
                },
            )
        ]

    async def on_start(self) -> None:
        await super().on_start()
        provider = script_type_registry.get("HSR")
        if provider is None:
            raise RuntimeError("HSR provider 注册失败")
        self.provider = provider
        self.registry.set_provider(provider)
        self.ctx.set("hsr.registry.v1", self.registry)

        self.ctx.server.http(
            "/hsr/v1/capabilities",
            self._capabilities,
            methods=("GET",),
        )
        self.ctx.server.http(
            "/hsr/v1/stage-options",
            self._stage_options,
            methods=("GET",),
        )
        self.ctx.server.http(
            "/hsr/v1/managed-config",
            self._managed_config,
            methods=("GET",),
        )
        self.ctx.server.http(
            "/hsr/v1/native-configs",
            self._native_configs,
            methods=("GET",),
        )
        self.ctx.server.http(
            "/hsr/v1/native-config/open",
            self._open_native_config,
            methods=("POST",),
        )
        self.ctx.server.http(
            "/hsr/v1/direct-config/import",
            self._import_direct_config,
            methods=("POST",),
        )
        self.ctx.server.http(
            "/hsr/v1/native-config/status",
            self._native_config_status,
            methods=("GET",),
        )
        self.ctx.server.http(
            "/hsr/v1/native-config/stop",
            self._stop_native_config,
            methods=("POST",),
        )
        self.ctx.logger.info("hsr.registry.v1 ready")

    async def on_stop(self, reason: str) -> None:
        await self._stop(reason=reason, final=False)

    async def on_unload(self) -> None:
        await self._stop(reason="unload", final=True)

    async def _stop(self, *, reason: str, final: bool) -> None:
        configurator_errors = await self._close_configurators()
        if configurator_errors:
            self.ctx.logger.error(
                "HSR 原生配置器清理失败: " + "；".join(configurator_errors)
            )
            if not final:
                return
        cleanup_errors = await self.registry.close_all_sessions()
        if cleanup_errors:
            self.ctx.logger.error(
                f"HSR 活动会话清理失败: {'；'.join(cleanup_errors)}"
            )
            if not final:
                return
        self.ctx.set("hsr.registry.v1", None)
        if final:
            await super().on_unload()
        else:
            await super().on_stop(reason)
        self.provider = None
        self.ctx.logger.info(f"HSR 统一脚本入口已停止, reason={reason}")

    def _build_manager(self, script_item, provider):
        from .runtime.manager import HSRManager

        return HSRManager(
            script_item,
            provider=provider,
            registry=self.registry,
            browser_runtime_getter=lambda: self.ctx.get(BROWSER_RUNTIME_SERVICE),
        )

    async def _capabilities(self, request: PluginHttpRequest) -> PluginHttpResponse:
        script_id = str(request.query.get("scriptId") or "").strip()
        if not script_id:
            data = self.registry.snapshot().asdict()
            data["browser"] = {
                "service": BROWSER_RUNTIME_SERVICE,
                "service_available": self.ctx.get(BROWSER_RUNTIME_SERVICE) is not None,
                "ready": False,
                "blockers": ["请指定 scriptId 以计算脚本级云游戏能力"],
            }
            return self._success(data)

        try:
            _, script_model = await self._load_script(script_id)
            snapshot = self.registry.snapshot(
                script_config=script_model,
            )
            data = snapshot.asdict()
            data["browser"] = build_browser_capability(
                registry=self.registry,
                script_config=script_model,
                browser_runtime=self.ctx.get(BROWSER_RUNTIME_SERVICE),
            )
            return self._success(data)
        except (KeyError, ValueError, LookupError) as exc:
            return self._error(422, str(exc))

    async def _stage_options(self, request: PluginHttpRequest) -> PluginHttpResponse:
        script_id = str(request.query.get("scriptId") or "").strip()
        user_id = str(request.query.get("userId") or "").strip()
        engine = str(request.query.get("engine") or "").strip().upper()
        slot = str(request.query.get("slot") or "main").strip()
        if not script_id or not engine:
            return self._error(400, "缺少 scriptId 或 engine")

        try:
            store, script_model = await self._load_script(script_id)
            snapshot = self.registry.snapshot(script_config=script_model)
            if engine not in snapshot.effective_engines:
                return self._error(409, f"{engine} 未在当前 HSR 脚本中生效")
            user_model = await store.load_user_model(user_id) if user_id else None
            result = self.registry.get_group(engine).task_catalog.list_stage_options(
                script_config=script_model,
                user_config=user_model,
                slot=slot,
            )
            if inspect.isawaitable(result):
                result = await result
            return self._success(
                {
                    "engine": engine,
                    "categories": [category.asdict() for category in result],
                }
            )
        except (KeyError, ValueError, LookupError) as exc:
            return self._error(422, str(exc))

    async def _managed_config(
        self,
        request: PluginHttpRequest,
    ) -> PluginHttpResponse:
        """Return adapter-discovered per-user forms for the installed scripts."""

        script_id = str(request.query.get("scriptId") or "").strip()
        user_id = str(request.query.get("userId") or "").strip()
        if not script_id or not user_id:
            return self._error(400, "缺少 scriptId 或 userId")

        try:
            store, script_model = await self._load_script(script_id)
            user_model = await store.load_user_model(user_id)
            snapshot = self.registry.snapshot(script_config=script_model)
            module_forms: dict[str, dict[str, Any]] = {}
            warnings: list[str] = []
            for engine in snapshot.effective_engines:
                catalog = self.registry.get_group(engine).task_catalog
                if not isinstance(catalog, HSRManagedConfigProvider):
                    warnings.append(f"{engine} 适配器未提供动态任务配置")
                    continue
                try:
                    result = catalog.list_managed_modules(
                        script_config=script_model,
                        user_config=user_model,
                    )
                    if inspect.isawaitable(result):
                        result = await result
                except (OSError, ValueError, TypeError) as exc:
                    warnings.append(f"{engine} 原生配置读取失败：{exc}")
                    continue
                for item in result:
                    module_forms.setdefault(item.key, {})[engine] = item.asdict()

            raw_mapping = user_model.get("Managed", "TaskMapping")
            if not isinstance(raw_mapping, dict):
                raw_mapping = {}
            legacy_mapping = {
                task["key"]: script_model.get("TaskMapping", task["key"])
                for task in snapshot.tasks
            }
            mapping = {
                task["key"]: raw_mapping.get(task["key"])
                or legacy_mapping.get(task["key"])
                or (task.get("engines") or [None])[0]
                for task in snapshot.tasks
            }
            tasks = []
            for task in snapshot.tasks:
                item = dict(task)
                item["forms"] = module_forms.get(task["key"], {})
                tasks.append(item)
            return self._success(
                {
                    "revision": snapshot.revision,
                    "tasks": tasks,
                    "task_mapping": mapping,
                    "warnings": [*snapshot.warnings, *warnings],
                }
            )
        except (KeyError, ValueError, LookupError) as exc:
            return self._error(422, str(exc))

    @staticmethod
    def _payload(request: PluginHttpRequest) -> dict[str, Any]:
        if isinstance(request.json, dict):
            return request.json
        return request.query

    def _native_provider(self, engine: str):
        group = self.registry.get_group(engine)
        if group.native_control is None:
            raise LookupError(f"HSR {engine} 适配器未提供原生配置/直控能力")
        return group, group.native_control

    def _native_state(
        self,
        *,
        script_id: str,
        engine: str,
        script_model: Any,
    ) -> dict[str, Any]:
        _, native_control = self._native_provider(engine)
        data = native_control.inspect(script_model).asdict()
        tracked = self._configurators.get((script_id, engine))
        data.update(
            {
                "running": bool(tracked and tracked.session.running),
                "pid": tracked.session.pid if tracked else None,
            }
        )
        return data

    async def _native_configs(
        self,
        request: PluginHttpRequest,
    ) -> PluginHttpResponse:
        payload = self._payload(request)
        script_id = str(payload.get("scriptId") or "").strip()
        engine = str(payload.get("engine") or "").strip().upper()
        if not script_id or not engine:
            return self._error(400, "缺少 scriptId 或 engine")
        try:
            _, script_model = await self._load_script(script_id)
            return self._success(
                self._native_state(
                    script_id=script_id,
                    engine=engine,
                    script_model=script_model,
                )
            )
        except (KeyError, ValueError, LookupError) as exc:
            return self._error(422, str(exc))

    async def _open_native_config(
        self,
        request: PluginHttpRequest,
    ) -> PluginHttpResponse:
        payload = self._payload(request)
        script_id = str(payload.get("scriptId") or "").strip()
        engine = str(payload.get("engine") or "").strip().upper()
        if not script_id or not engine:
            return self._error(400, "缺少 scriptId 或 engine")

        key = (script_id, engine)
        tracked = self._configurators.get(key)
        if tracked is not None and tracked.session.running:
            return self._error(409, f"{engine} 原生配置器已经在运行")
        if tracked is not None and tracked.watcher is not None:
            await tracked.watcher

        locks: list[asyncio.Lock] = []
        try:
            _, script_model = await self._load_script(script_id)
            group, native_control = self._native_provider(engine)
            snapshot = native_control.inspect(script_model)
            if not snapshot.configurator_ready:
                return self._error(422, snapshot.configurator_reason)
            locks = await acquire_external_path_locks(
                group.controller.lock_paths(script_model),
                wait=False,
            )
            session = await native_control.open_configurator(
                script_config=script_model,
                log=self.ctx.logger.info,
            )
            try:
                self.registry.track_session(engine, session)
            except Exception as setup_error:
                try:
                    await session.close()
                except Exception as cleanup_error:
                    raise ExceptionGroup(
                        f"HSR {engine} 配置器会话注册与清理均失败",
                        [setup_error, cleanup_error],
                    ) from setup_error
                raise
            tracked = _TrackedConfigurator(session=session, locks=locks)
            self._configurators[key] = tracked
            tracked.watcher = asyncio.create_task(
                self._watch_configurator(key, tracked),
                name=f"hsr-configurator-{script_id}-{engine}",
            )
            data = snapshot.asdict()
            data.update(
                {
                    "running": bool(session.running),
                    "pid": session.pid,
                }
            )
            return self._success(data)
        except HSRExternalPathBusyError as exc:
            release_external_path_locks(locks)
            return self._error(409, str(exc))
        except (KeyError, ValueError, LookupError, FileNotFoundError) as exc:
            release_external_path_locks(locks)
            return self._error(422, str(exc))
        except Exception as exc:  # noqa: BLE001
            release_external_path_locks(locks)
            self.ctx.logger.exception(f"打开 {engine} 原生配置器失败：{exc}")
            return self._error(500, f"打开 {engine} 原生配置器失败：{exc}")

    async def _import_direct_config(
        self,
        request: PluginHttpRequest,
    ) -> PluginHttpResponse:
        """Import one native config into an encrypted per-user direct snapshot."""

        payload = self._payload(request)
        script_id = str(payload.get("scriptId") or "").strip()
        user_id = str(payload.get("userId") or "").strip()
        engine = str(payload.get("engine") or "").strip().upper()
        if not script_id or not user_id or engine not in {"SRA", "M7A"}:
            return self._error(400, "缺少有效的 scriptId、userId 或 engine")
        try:
            store, script_model = await self._load_script(script_id)
            await store.load_user_model(user_id)
            group = self.registry.get_group(engine)
            native_control = group.native_control
            exporter = getattr(native_control, "export_config", None)
            if exporter is None:
                return self._error(409, f"{engine} 适配器不支持导入原生配置")
            result = exporter(script_model)
            if inspect.isawaitable(result):
                result = await result
            source, content = result
            source_text = str(source)
            content_text = str(content)
            if not content_text.strip():
                return self._error(422, f"{engine} 原生配置为空")
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            await store.update_user_data(
                user_id,
                {
                    "Direct": {
                        f"{engine}Config": content_text,
                        f"{engine}ImportedAt": now,
                        f"{engine}Source": source_text,
                    }
                },
            )
            return self._success(
                {
                    "engine": engine,
                    "source": source_text,
                    "imported_at": now,
                    "size": len(content_text.encode("utf-8")),
                }
            )
        except (KeyError, ValueError, LookupError, OSError) as exc:
            return self._error(422, str(exc))

    async def _native_config_status(
        self,
        request: PluginHttpRequest,
    ) -> PluginHttpResponse:
        return await self._native_configs(request)

    async def _stop_native_config(
        self,
        request: PluginHttpRequest,
    ) -> PluginHttpResponse:
        payload = self._payload(request)
        script_id = str(payload.get("scriptId") or "").strip()
        engine = str(payload.get("engine") or "").strip().upper()
        if not script_id or not engine:
            return self._error(400, "缺少 scriptId 或 engine")

        tracked = self._configurators.get((script_id, engine))
        if tracked is None:
            return self._success({"engine": engine, "running": False, "pid": None})
        try:
            await tracked.session.close()
            if tracked.watcher is not None:
                await tracked.watcher
            return self._success({"engine": engine, "running": False, "pid": None})
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.exception(f"停止 {engine} 原生配置器失败：{exc}")
            return self._error(500, f"停止 {engine} 原生配置器失败：{exc}")

    async def _watch_configurator(
        self,
        key: tuple[str, str],
        tracked: _TrackedConfigurator,
    ) -> None:
        try:
            return_code = await tracked.session.wait()
            self.ctx.logger.info(
                f"HSR {key[1]} 原生配置器已退出, returncode={return_code}"
            )
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.error(f"等待 HSR {key[1]} 原生配置器退出失败：{exc}")
        finally:
            try:
                self.registry.release_session(key[1], tracked.session)
            finally:
                if self._configurators.get(key) is tracked:
                    self._configurators.pop(key, None)
                    release_external_path_locks(tracked.locks)

    async def _close_configurators(self) -> tuple[str, ...]:
        errors: list[str] = []
        for key, tracked in list(self._configurators.items()):
            try:
                await tracked.session.close()
                if tracked.watcher is not None:
                    await tracked.watcher
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{key[1]}: {type(exc).__name__}: {exc}")
        return tuple(errors)

    async def _load_script(self, script_id: str) -> tuple[ScriptConfigStore, Any]:
        script_uid = uuid.UUID(script_id)
        storage = resolve_script_storage(
            Config,
            script_uid,
            expected_type_key="HSR",
        )
        if self.provider is None:
            raise LookupError("HSR provider 当前未注册")
        store = ScriptConfigStore(
            provider=self.provider,
            storage_script_config=storage,
        )
        return store, await store.load_script_model()

    def _on_registry_change(self) -> None:
        schedule_plugin_snapshot(reason="hsr.registry.changed")

    @staticmethod
    def _success(data: Any) -> PluginHttpResponse:
        return PluginHttpResponse(
            status_code=200,
            body={
                "code": 200,
                "status": "success",
                "message": "success",
                "data": data,
            },
        )

    @staticmethod
    def _error(status_code: int, message: str) -> PluginHttpResponse:
        return PluginHttpResponse(
            status_code=status_code,
            body={
                "code": status_code,
                "status": "error",
                "message": message,
                "data": None,
            },
        )
