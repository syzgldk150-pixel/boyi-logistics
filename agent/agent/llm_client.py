"""Global LLM client with an immutable per-request configuration snapshot."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from agent.llm_settings import (
    LLMSettingsError,
    LLMSettingsRepository,
    RuntimeLLMConfig,
    check_deepseek_balance,
    create_model_client,
    environment_runtime_config,
)
from shared.async_work import drain_future
from shared.redaction import redact_text


logger = logging.getLogger("agent")


class ModelBalanceError(RuntimeError):
    """Payment was refused for the active model. Do not retry the chat."""

    message = "模型服务余额不足，AI 调用已暂停。DeepSeek 充值后会自动复查，也可在智能模型中点“刷新状态”。"

    def __init__(self, *, attempted: bool) -> None:
        self.attempted = attempted
        super().__init__(self.message)


class LLMClient:
    """Use exactly one selected provider/model; never switch on failure."""

    def __init__(self) -> None:
        self._repository: LLMSettingsRepository | None = None
        environment = environment_runtime_config()
        self._descriptor: dict[str, Any] | None = None if environment is None else {
            "provider": environment.provider,
            "model_id": environment.model_id,
            "source": "environment",
            "config_version_id": None,
            "credential_available": True,
        }
        self._database_activation_exists = False
        self._lock = asyncio.Lock()
        self._balance_lock = asyncio.Lock()
        self._payment_failures = 0
        self._last_call: float | None = None
        self._last_error: str = ""

    async def bind_repository(self, repository: LLMSettingsRepository) -> None:
        self._repository = repository
        await self.reload_config()

    async def reload_config(self) -> dict[str, Any]:
        """Atomically replace the config used by future requests.

        The environment-managed configuration is an upgrade-only compatibility
        path while no database version is active.  An invalid active database
        version fails explicitly and never falls back to the environment.
        """

        async with self._lock:
            descriptor = None
            activated = False
            if self._repository is not None:
                descriptor, activated = await asyncio.to_thread(
                    self._repository.runtime_descriptor
                )
            if descriptor is None and not activated:
                environment = environment_runtime_config()
                if environment is not None:
                    descriptor = {
                        "provider": environment.provider,
                        "model_id": environment.model_id,
                        "source": "environment",
                        "config_version_id": None,
                    }
            self._descriptor = descriptor
            self._database_activation_exists = activated
            self._last_error = (
                "active provider credential is unavailable"
                if descriptor and descriptor.get("credential_available") is False
                else ""
            )
        return self.public_status()

    def config_snapshot(self) -> RuntimeLLMConfig:
        if self._repository is not None and self._database_activation_exists:
            config = self._repository.active_config()
        else:
            config = environment_runtime_config()
        if config is None:
            raise RuntimeError("no LLM configuration is active")
        return config

    async def refresh_balance(self, *, actor: str, automatic: bool = False) -> dict[str, Any]:
        """Check only the live DeepSeek account. A failed check never unlocks a paused model."""
        async with self._balance_lock:
            descriptor = self._descriptor
            if not descriptor or descriptor["provider"] != "deepseek":
                return {"checked": False}
            if automatic and not descriptor.get("balance_blocked"):
                return {"checked": False}
            failures = self._payment_failures
            try:
                config = await asyncio.to_thread(self.config_snapshot)
            except Exception:
                raise LLMSettingsError("无法读取当前模型配置，请检查密钥和数据库连接。") from None
            if (config.provider != descriptor["provider"] or config.model_id != descriptor["model_id"]
                    or config.config_version_id != descriptor.get("config_version_id")):
                raise LLMSettingsError("模型配置已变更，请重新刷新状态。")
            result = await check_deepseek_balance(config)
            async with self._lock:
                if descriptor is not self._descriptor or failures != self._payment_failures:
                    raise LLMSettingsError("查询期间模型状态已改变，请重新刷新。")
                blocked = not result["available"]
                changed = blocked != bool(descriptor.get("balance_blocked"))
                if changed:
                    await self._save_balance_change(descriptor, blocked=blocked, actor=actor)
                descriptor["balance_blocked"] = blocked
                return {"checked": True, "changed": changed, "config_version_id": config.config_version_id, **result}

    async def _save_balance_change(self, descriptor: dict[str, Any], *, blocked: bool, actor: str) -> None:
        if descriptor.get("config_version_id") is None:
            return
        try:
            write = asyncio.to_thread(self._repository.record_balance_change, descriptor, blocked=blocked, actor=actor)
            await drain_future(asyncio.create_task(write), preserve_result=True)
        except LLMSettingsError:
            raise
        except Exception:
            raise LLMSettingsError("余额状态未能保存，请稍后重新刷新。") from None

    async def recover_balance(self) -> None:
        """Periodic checks are limited to paused DeepSeek configurations."""
        if not self._descriptor or not self._descriptor.get("balance_blocked"):
            return
        try:
            await self.refresh_balance(actor="system", automatic=True)
        except LLMSettingsError as exc:
            logger.warning("模型余额复查失败：%s", redact_text(str(exc)))

    async def chat(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        provider: str | None = None,
        *,
        expected_model: str | None = None,
        expected_config_version_id: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> dict:
        descriptor = self._descriptor
        if descriptor and descriptor.get("balance_blocked"):
            raise ModelBalanceError(attempted=False)
        # Decrypt/read the key only for this request.  The long-lived client
        # stores only the non-secret descriptor.
        config = await asyncio.to_thread(self.config_snapshot)
        if provider and str(provider).strip().lower() != config.provider:
            raise RuntimeError(
                f"requested provider {provider!r} is not the globally active provider"
            )
        if expected_model is not None and str(expected_model) != config.model_id:
            raise RuntimeError("the active model changed before this request started")
        if expected_config_version_id is not None and expected_config_version_id != config.config_version_id:
            raise RuntimeError("the active configuration version changed before this request started")
        # Another request may have exhausted the balance while we were reading the configuration.
        if descriptor and descriptor.get("balance_blocked"):
            raise ModelBalanceError(attempted=False)
        try:
            result = await self._call(config, messages, tools, response_format=response_format)
        except Exception as exc:
            if getattr(exc, "status_code", None) == 402 or getattr(exc, "code", None) == "insufficient_balance":
                # Never let a late reply disable a newly activated configuration.
                async with self._lock:
                    if (descriptor is not None and descriptor is self._descriptor
                            and descriptor["provider"] == config.provider and descriptor["model_id"] == config.model_id
                            and descriptor.get("config_version_id") == config.config_version_id):
                        self._payment_failures += 1
                        if not descriptor.get("balance_blocked"):
                            descriptor["balance_blocked"] = True
                            try:
                                await self._save_balance_change(descriptor, blocked=True, actor="system")
                            except LLMSettingsError:
                                logger.warning("模型已暂停，本次余额不足状态未能写入配置审计。")
                raise ModelBalanceError(attempted=True) from None
            self._last_error = redact_text(str(exc) or type(exc).__name__)[:200]
            logger.warning(
                "LLM request failed provider=%s model=%s error=%s",
                config.provider,
                config.model_id,
                self._last_error,
            )
            raise
        self._last_call = time.time()
        self._last_error = ""
        return result

    async def _call(
        self,
        config: RuntimeLLMConfig,
        messages: list[dict],
        tools: Optional[list[dict]],
        *,
        response_format: dict[str, Any] | None,
    ) -> dict:
        client = await create_model_client(config)
        kwargs: dict[str, Any] = {
            "model": config.model_id,
            "messages": messages,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if response_format:
            kwargs["response_format"] = response_format
        try:
            response = await client.chat.completions.create(**kwargs)
        finally:
            await client.close()
        if not response.choices:
            raise RuntimeError("active model returned no choices")
        message = response.choices[0].message
        result: dict[str, Any] = {
            "role": "assistant",
            "content": message.content or "",
            "provider": config.provider,
            "model": config.model_id,
            "config_source": config.source,
            "config_version_id": config.config_version_id,
        }
        if message.tool_calls:
            result["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.function.name,
                        "arguments": call.function.arguments,
                    },
                }
                for call in message.tool_calls
            ]
        return result

    def public_status(self) -> dict[str, Any]:
        config = self._descriptor
        blocked = bool(config and config.get("balance_blocked"))
        return {
            "configured": config is not None,
            "provider": config.get("provider") if config else None,
            "model": config.get("model_id") if config else None,
            "source": config.get("source") if config else None,
            "config_version_id": config.get("config_version_id") if config else None,
            "last_call_at": self._last_call,
            "health": "error" if blocked or self._last_error else ("ready" if config else "not_configured"),
            "balance_blocked": blocked,
            "last_error": ModelBalanceError.message if blocked else self._last_error,
        }

    def status(self, provider: str) -> str:
        status = self.public_status()
        if not status["configured"] or status["provider"] != provider:
            return "not_active"
        if status["health"] == "error":
            return f"error | {status['last_error']}"
        return "ready"

    async def close(self) -> None:
        # Clients are request-scoped so API keys only remain in memory for the
        # duration of a request.  There is no long-lived network client to close.
        return None
