"""Provider selection and admission checks for the V3 technical preview."""
import ctypes
from ctypes import wintypes
from dataclasses import replace
import os
from urllib.parse import urlsplit

from app.ai.gemini_client import DEFAULT_MODEL, GeminiClient, GeminiConfig
from app.ai.ollama_client import AIError, OllamaClient, OllamaConfig
from app.ai.router import RoutingConfig, parse_rule_routed


_QWEN_MODEL = "qwen3:4b-instruct"
_MIB = 1024 * 1024


class _WindowsMemory(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.DWORD), ("load", wintypes.DWORD),
        ("total_phys", ctypes.c_uint64), ("avail_phys", ctypes.c_uint64),
        ("total_commit", ctypes.c_uint64), ("avail_commit", ctypes.c_uint64),
        ("total_virtual", ctypes.c_uint64), ("avail_virtual", ctypes.c_uint64),
        ("avail_extended_virtual", ctypes.c_uint64),
    ]


def available_memory_mib():
    """Report Windows physical and process-available commit headroom."""
    if os.name != "nt":
        raise OSError("Windows memory probe unavailable")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    probe = kernel.GlobalMemoryStatusEx
    probe.argtypes = (ctypes.POINTER(_WindowsMemory),)
    probe.restype = wintypes.BOOL
    info = _WindowsMemory(length=ctypes.sizeof(_WindowsMemory))
    if not probe(ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info.avail_phys // _MIB, info.avail_commit // _MIB


class _MemoryCheckedQwen(OllamaClient):
    def chat(self, messages, schema, *, num_predict=None):
        try:
            threshold = int(os.getenv("V3_QWEN_MIN_AVAILABLE_MIB", "6144"))
            if threshold < 4096:
                raise ValueError("unsafe Qwen memory threshold")
        except ValueError:
            raise AIError("qwen_memory_config_invalid", "Qwen 記憶體門檻設定有誤，至少須設為 4096 MiB。", 503) from None

        try:
            physical, commit = available_memory_mib()
        except OSError:
            raise AIError("qwen_memory_unverified", "目前無法確認主機記憶體，請稍後再試。", 503) from None
        if min(physical, commit) < threshold:
            raise AIError("qwen_memory_low",
                          f"目前可用實體記憶體 {physical} MiB，可用認可容量 {commit} MiB，兩項皆須至少 {threshold} MiB 才能載入 Qwen。",
                          503)
        return super().chat(messages, schema, num_predict=num_predict)


def _local_client():
    config = OllamaConfig.from_env()
    if urlsplit(config.base_url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise AIError("qwen_not_local", "Qwen 備援需使用這台主機的本機 Ollama。", 503)
    return _MemoryCheckedQwen(replace(config, model=_QWEN_MODEL, keep_alive="0", num_ctx=4096,
                                      timeout=min(config.timeout, 60)))


def parse_preview_rule(payload, provider):
    """Keep the existing deterministic/ASK paths and choose a client only for model work."""
    name = DEFAULT_MODEL if provider == "gemini" else _QWEN_MODEL
    routing = RoutingConfig(mode="off", small_enabled=False, large_model=name)

    def client_factory(*_):
        if provider == "gemini":
            return GeminiClient(GeminiConfig.from_env())
        return _local_client()

    return parse_rule_routed(payload, OllamaConfig(), routing_config=routing, client_factory=client_factory)
