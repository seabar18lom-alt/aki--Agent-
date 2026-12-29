"""aki-agent v1.3.0 — 읽기 전용 시스템 상태 수집(CPU/RAM/GPU/VRAM).

- LLM 호출 없이 즉답 라우터(`instant_router.py`)가 빠르게 답할 수 있도록 가볍게 수집한다.
- `psutil`이 있으면 사용하고, 없으면 Windows(ctypes `GlobalMemoryStatusEx`) /
  Linux(`/proc/meminfo`·loadavg) 표준 라이브러리로 폴백한다.
- GPU는 `nvidia-smi`가 있으면 CSV로 읽고, 없거나 실패·시간 초과·해석 불가일 때도
  예외 없이 `gpus=[]`, `gpu_error=사유`만 남긴다.
- 모든 함수는 읽기 전용이며 시스템 상태를 바꾸지 않는다.

v1.3.0 실측 근거(RTX 3060 12GB): `qwen2.5:7b` 적재 시 여유 VRAM 3,816 MiB(약 61 tok/s),
`qwen2.5:14b-instruct-q4_K_M` 적재 시 여유 VRAM 79 MiB(약 31 tok/s).
"""

from __future__ import annotations

import csv
import ctypes
import io
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

NVIDIA_SMI_QUERY = "name,memory.total,memory.used,memory.free"
DEFAULT_NVIDIA_TIMEOUT_S = 2.0
DEFAULT_STATS_TTL_S = 2.0

_AUTO = object()

_creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run_nvidia_smi(timeout_s: float = DEFAULT_NVIDIA_TIMEOUT_S) -> str:
    """nvidia-smi를 읽기 전용으로 실행해 `name, total, used, free` CSV를 돌려준다."""
    exe = shutil.which("nvidia-smi") or "nvidia-smi"
    proc = subprocess.run(
        [exe, f"--query-gpu={NVIDIA_SMI_QUERY}", "--format=csv,noheader,nounits"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        check=False,
        creationflags=_creationflags,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"nvidia-smi exit {proc.returncode}").strip()
        raise RuntimeError(detail[:200] or f"nvidia-smi exit {proc.returncode}")
    return proc.stdout


def parse_nvidia_smi_csv(output: str) -> list[dict[str, Any]]:
    """nvidia-smi CSV(단위 MiB)를 GPU dict 목록으로 변환한다. 잘못된 줄은 건너뛴다."""
    gpus: list[dict[str, Any]] = []
    for row in csv.reader(io.StringIO(output or "")):
        if not row:
            continue
        cells = [c.strip() for c in row]
        if len(cells) < 4:
            continue
        name = cells[0]
        if not name:
            continue
        try:
            total = float(cells[1])
            used = float(cells[2])
            free = float(cells[3])
        except ValueError:
            continue
        gpus.append(
            {
                "name": name,
                "vram_total_mb": round(total, 1),
                "vram_used_mb": round(used, 1),
                "vram_free_mb": round(free, 1),
            }
        )
    return gpus


def _describe_gpu_error(exc: BaseException) -> str:
    if isinstance(exc, FileNotFoundError):
        return "nvidia-smi를 찾을 수 없습니다"
    if isinstance(exc, subprocess.TimeoutExpired):
        return "nvidia-smi 응답 시간 초과"
    text = str(exc or "").strip()
    return text[:160] if text else type(exc).__name__


def parse_meminfo(text: str) -> tuple[float, float]:
    """Linux `/proc/meminfo` 텍스트에서 (전체 바이트, 사용 바이트)를 계산한다."""
    values: dict[str, float] = {}
    for line in (text or "").splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if not parts:
            continue
        try:
            kb = float(parts[0])
        except ValueError:
            continue
        values[key.strip()] = kb * 1024.0
    total = values.get("MemTotal", 0.0)
    if total <= 0:
        return 0.0, 0.0
    avail = values.get("MemAvailable")
    if avail is None:
        avail = values.get("MemFree", 0.0) + values.get("Buffers", 0.0) + values.get("Cached", 0.0)
    used = max(0.0, total - avail)
    return total, used


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _read_ram_fallback(meminfo_path: Path | None = None) -> dict[str, Any]:
    """psutil 없이 Windows ctypes 또는 Linux /proc/meminfo로 RAM을 읽는다. 실패 시 빈 dict."""
    try:
        if sys.platform == "win32" and meminfo_path is None:
            status = _MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
                total = float(status.ullTotalPhys)
                used = max(0.0, total - float(status.ullAvailPhys))
                return _ram_fields(total, used, source="ctypes")
            return {}
        path = Path(meminfo_path) if meminfo_path is not None else Path("/proc/meminfo")
        if path.is_file():
            total, used = parse_meminfo(path.read_text(encoding="utf-8", errors="replace"))
            if total > 0:
                return _ram_fields(total, used, source="proc_meminfo")
    except Exception:
        return {}
    return {}


def _ram_fields(total_bytes: float, used_bytes: float, *, source: str) -> dict[str, Any]:
    if total_bytes <= 0:
        return {}
    used = max(0.0, min(used_bytes, total_bytes))
    return {
        "ram_total_gb": round(total_bytes / (1024 ** 3), 1),
        "ram_used_gb": round(used / (1024 ** 3), 1),
        "ram_percent": round(used / total_bytes * 100.0, 1),
        "ram_source": source,
    }


def _read_psutil_ram(psutil_mod: Any) -> dict[str, Any]:
    vm = psutil_mod.virtual_memory()
    total = float(getattr(vm, "total", 0) or 0)
    if total <= 0:
        return {}
    used_attr = getattr(vm, "used", None)
    if used_attr is None:
        used = total - float(getattr(vm, "available", 0) or 0)
    else:
        used = float(used_attr)
    percent = getattr(vm, "percent", None)
    fields = _ram_fields(total, used, source="psutil")
    if fields and isinstance(percent, (int, float)):
        fields["ram_percent"] = round(float(percent), 1)
    return fields


def _read_psutil_cpu(psutil_mod: Any) -> float | None:
    try:
        val = psutil_mod.cpu_percent(interval=None)
        if isinstance(val, (int, float)):
            return round(max(0.0, min(100.0, float(val))), 1)
    except Exception:
        pass
    return None


def _read_cpu_fallback() -> tuple[float | None, str]:
    """psutil 없이 표준 라이브러리로 CPU 사용률을 추정한다(Linux loadavg)."""
    try:
        if hasattr(os, "getloadavg"):
            load1 = float(os.getloadavg()[0])
            count = max(1, int(os.cpu_count() or 1))
            return round(min(100.0, max(0.0, load1 / count * 100.0)), 1), "loadavg"
    except (OSError, AttributeError, ValueError):
        pass
    return None, "unavailable"


def collect_system_stats(
    *,
    psutil_mod: Any = _AUTO,
    nvidia_smi_runner: Callable[[float], str] | None = None,
    timeout_s: float = DEFAULT_NVIDIA_TIMEOUT_S,
    include_cpu: bool = True,
    include_ram: bool = True,
    include_gpu: bool = True,
    meminfo_path: Path | None = None,
) -> dict[str, Any]:
    """CPU/RAM/GPU 상태를 읽기 전용으로 수집한다. 어떤 실패도 예외로 던지지 않는다.

    - `psutil_mod`: 기본(`_AUTO`)은 psutil import 시도, `None`을 넘기면 psutil 없이 폴백 경로를 강제한다.
    - `nvidia_smi_runner`: 테스트 주입용 `(timeout_s) -> CSV text`.
    """
    if psutil_mod is _AUTO:
        try:
            import psutil as psutil_mod  # type: ignore[no-redef]
        except Exception:
            psutil_mod = None

    stats: dict[str, Any] = {
        "platform": sys.platform,
        "psutil_available": psutil_mod is not None,
        "cpu_percent": None,
        "cpu_source": "unavailable",
        "ram_total_gb": None,
        "ram_used_gb": None,
        "ram_percent": None,
        "ram_source": "unavailable",
        "gpus": [],
        "gpu": None,
        "gpu_error": "",
    }

    if include_cpu:
        cpu_val: float | None = None
        if psutil_mod is not None:
            cpu_val = _read_psutil_cpu(psutil_mod)
            if cpu_val is not None:
                stats["cpu_source"] = "psutil"
        if cpu_val is None:
            cpu_val, cpu_src = _read_cpu_fallback()
            stats["cpu_source"] = cpu_src
        stats["cpu_percent"] = cpu_val

    if include_ram:
        ram: dict[str, Any] = {}
        if psutil_mod is not None:
            try:
                ram = _read_psutil_ram(psutil_mod)
            except Exception:
                ram = {}
        if not ram:
            ram = _read_ram_fallback(meminfo_path)
        for key in ("ram_total_gb", "ram_used_gb", "ram_percent", "ram_source"):
            if key in ram:
                stats[key] = ram[key]

    if include_gpu:
        runner = nvidia_smi_runner or _run_nvidia_smi
        try:
            output = runner(timeout_s)
            gpus = parse_nvidia_smi_csv(output)
        except Exception as exc:  # noqa: BLE001 - GPU 없음은 정상 상황
            gpus = []
            stats["gpu_error"] = _describe_gpu_error(exc)
        else:
            if not gpus:
                stats["gpu_error"] = "nvidia-smi 출력을 해석하지 못했습니다"
        stats["gpus"] = gpus
        stats["gpu"] = gpus[0] if gpus else None

    return stats


def format_stats_ko(
    stats: Mapping[str, Any] | None,
    *,
    want_cpu: bool = True,
    want_ram: bool = True,
    want_gpu: bool = True,
) -> str:
    """수집한 상태를 짧은 한국어 문장으로 만든다(즉답·음성 공용)."""
    data = stats if isinstance(stats, Mapping) else {}
    parts: list[str] = []
    single = sum(1 for flag in (want_cpu, want_ram, want_gpu) if flag) == 1

    if want_cpu:
        cpu = data.get("cpu_percent")
        if isinstance(cpu, (int, float)):
            cpu_text = f"{float(cpu):.0f}%"
            parts.append(f"CPU 사용량은 {cpu_text}예요." if single else f"CPU {cpu_text}")
        else:
            parts.append("CPU 사용량은 지금 읽을 수 없어요." if single else "CPU 정보 없음")

    if want_ram:
        pct = data.get("ram_percent")
        used = data.get("ram_used_gb")
        total = data.get("ram_total_gb")
        if isinstance(pct, (int, float)) and isinstance(used, (int, float)) and isinstance(total, (int, float)):
            ram_text = f"{float(used):.1f}GB / {float(total):.1f}GB ({float(pct):.0f}%)"
            parts.append(f"RAM은 {ram_text} 사용 중이에요." if single else f"RAM {ram_text}")
        else:
            parts.append("RAM 정보를 읽을 수 없어요." if single else "RAM 정보 없음")

    if want_gpu:
        gpu = data.get("gpu")
        if isinstance(gpu, Mapping):
            total_mb = float(gpu.get("vram_total_mb", 0) or 0)
            used_mb = float(gpu.get("vram_used_mb", 0) or 0)
            free_mb = float(gpu.get("vram_free_mb", 0) or 0)
            name = str(gpu.get("name", "GPU") or "GPU")
            gpu_line = (
                f"{name} · VRAM {used_mb / 1024:.1f}GB / {total_mb / 1024:.1f}GB 사용"
                f" (여유 {free_mb / 1024:.1f}GB)"
            )
            parts.append(f"GPU는 {gpu_line}이에요." if single else f"GPU {gpu_line}")
        else:
            err = str(data.get("gpu_error") or "nvidia-smi를 찾을 수 없거나 응답하지 않아요")
            parts.append(f"GPU 정보를 읽을 수 없어요 — {err}." if single else f"GPU 정보 없음({err})")

    if not parts:
        return "읽을 시스템 상태가 없어요."
    if single:
        return "지금 " + parts[0]
    return "지금 PC 상태는 " + ", ".join(parts) + "예요."


class SystemStatsProvider:
    """TTL 캐시가 있는 읽기 전용 시스템 상태 공급자(즉답 라우터용)."""

    def __init__(
        self,
        *,
        ttl_s: float = DEFAULT_STATS_TTL_S,
        clock: Callable[[], float] | None = None,
        collector: Callable[..., dict[str, Any]] | None = None,
        nvidia_smi_runner: Callable[[float], str] | None = None,
        psutil_mod: Any = _AUTO,
        timeout_s: float = DEFAULT_NVIDIA_TIMEOUT_S,
        meminfo_path: Path | None = None,
    ) -> None:
        self.ttl_s = max(0.0, float(ttl_s))
        self._clock = clock or time.monotonic
        self._collector = collector
        self._collect_kwargs: dict[str, Any] = {}
        if collector is None:
            self._collect_kwargs = {
                "psutil_mod": psutil_mod,
                "nvidia_smi_runner": nvidia_smi_runner,
                "timeout_s": timeout_s,
                "meminfo_path": meminfo_path,
            }
        self._cache: dict[tuple[bool, bool, bool], tuple[float, dict[str, Any]]] = {}

    def _collect(self, include_cpu: bool, include_ram: bool, include_gpu: bool) -> dict[str, Any]:
        if self._collector is not None:
            try:
                return self._collector(
                    include_cpu=include_cpu, include_ram=include_ram, include_gpu=include_gpu
                )
            except TypeError:
                return self._collector()
        return collect_system_stats(
            include_cpu=include_cpu,
            include_ram=include_ram,
            include_gpu=include_gpu,
            **self._collect_kwargs,
        )

    def get(
        self,
        *,
        include_cpu: bool = True,
        include_ram: bool = True,
        include_gpu: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        key = (bool(include_cpu), bool(include_ram), bool(include_gpu))
        now = self._clock()
        cached = self._cache.get(key)
        if not force and cached is not None and (now - cached[0]) < self.ttl_s:
            return cached[1]
        # 더 넓은 범위의 캐시가 있으면 재사용한다(예: 전체 캐시가 CPU만 요청도 커버).
        if not force:
            for (c_cpu, c_ram, c_gpu), (ts, data) in self._cache.items():
                if (now - ts) >= self.ttl_s:
                    continue
                if (not include_cpu or c_cpu) and (not include_ram or c_ram) and (not include_gpu or c_gpu):
                    return data
        fresh = self._collect(bool(include_cpu), bool(include_ram), bool(include_gpu))
        if not isinstance(fresh, dict):
            fresh = {}
        self._cache[key] = (now, fresh)
        return fresh
