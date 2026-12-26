"""GPT-SoVITS API 서버(api_v2.py) 자동 생명주기 관리 모듈 (aki-agent v0.4).

동작 원칙:
- 시작 시 http://{host}:{port} 헬스체크를 먼저 수행해 이미 켜져 있으면 그대로 사용한다(owned=False).
- 꺼져 있고 config/agent.json의 `voice.gpt_sovits.server.auto_start=true`이며 경로가 존재하면
  Windows에서는 `CREATE_NO_WINDOW` 플래그로 콘솔 창 없이 백그라운드 기동한다.
- stdout/stderr는 로그 파일(`outputs/logs/gpt_sovits_server.log` 등)로 남긴다.
- 종료 시 **자기가 직접 띄운 프로세스(owned=True)만** 정리한다. 외부에서 켜 둔 서버는 건드리지 않는다.
- 기동 실패나 타임아웃 시 예외로 죽지 않고 False를 반환해 기존 edge_tts 자동 폴백을 유지한다.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests

logger = logging.getLogger("aki_agent.gpt_sovits_server")

CREATE_NO_WINDOW = 0x08000000


@dataclass(slots=True)
class ServerStatus:
    running: bool
    owned: bool
    url: str
    message: str
    pid: int | None = None
    log_file: str = ""


def _resolve_under(base_dir: Path | None, raw: str | Path) -> Path:
    p = Path(str(raw)).expanduser()
    if p.is_absolute():
        return p
    if base_dir is not None:
        return (Path(base_dir) / p).resolve()
    return p.resolve()


class GPTSoVITSServerManager:
    """GPT-SoVITS 로컬 API 서버 자동 기동/헬스체크/안전 종료 관리자."""

    def __init__(
        self,
        server_cfg: dict[str, Any] | None = None,
        base_dir: str | Path | None = None,
        http_get: Callable[..., Any] | None = None,
        popen: Callable[..., Any] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        cfg = dict(server_cfg or {})
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else None
        self.auto_start = bool(cfg.get("auto_start", True))
        self.install_dir_raw = str(cfg.get("install_dir", "") or "").strip()
        self.python_exe_raw = str(cfg.get("python_exe", "runtime/python.exe") or "runtime/python.exe").strip()
        self.yaml_raw = str(cfg.get("yaml", "GPT_SoVITS/configs/tts_infer.yaml") or "GPT_SoVITS/configs/tts_infer.yaml").strip()
        self.host = str(cfg.get("host", "127.0.0.1") or "127.0.0.1").strip()
        self.port = int(cfg.get("port", 9880) or 9880)
        self.startup_timeout_sec = float(cfg.get("startup_timeout_sec", 90.0))
        self.health_check_timeout_sec = float(cfg.get("health_check_timeout_sec", 2.0))
        self.stop_on_exit = bool(cfg.get("stop_on_exit", True))
        log_raw = str(cfg.get("log_file", "outputs/logs/gpt_sovits_server.log") or "outputs/logs/gpt_sovits_server.log")
        self.log_file = _resolve_under(self.base_dir, log_raw)

        self._http_get = http_get or requests.get
        self._popen = popen or subprocess.Popen
        self._sleep = sleep_fn or time.sleep
        self._clock = clock_fn or time.monotonic

        self._proc: Any | None = None
        self._owned: bool = False
        self._log_handle: Any | None = None

    def update_config(self, server_cfg: dict[str, Any] | None) -> None:
        """설정 창에서 변경된 서버 경로·옵션을 실행 중인 프로세스 소유권을 유지한 채 즉시 반영한다."""
        cfg = dict(server_cfg or {})
        self.auto_start = bool(cfg.get("auto_start", self.auto_start))
        self.install_dir_raw = str(cfg.get("install_dir", "") or "").strip()
        self.python_exe_raw = str(cfg.get("python_exe", "runtime/python.exe") or "runtime/python.exe").strip()
        self.yaml_raw = str(
            cfg.get("yaml", "GPT_SoVITS/configs/tts_infer.yaml") or "GPT_SoVITS/configs/tts_infer.yaml"
        ).strip()
        self.host = str(cfg.get("host", self.host) or self.host).strip()
        self.port = int(cfg.get("port", self.port) or self.port)
        self.startup_timeout_sec = float(cfg.get("startup_timeout_sec", self.startup_timeout_sec))
        self.health_check_timeout_sec = float(cfg.get("health_check_timeout_sec", self.health_check_timeout_sec))
        self.stop_on_exit = bool(cfg.get("stop_on_exit", self.stop_on_exit))

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def owned(self) -> bool:
        return self._owned

    @property
    def install_dir(self) -> Path | None:
        if not self.install_dir_raw:
            return None
        return Path(self.install_dir_raw).expanduser()

    def resolve_python_exe(self) -> Path | None:
        p = Path(self.python_exe_raw).expanduser()
        if p.is_absolute():
            return p
        if self.install_dir is not None:
            return (self.install_dir / p)
        return p

    def build_command(self) -> list[str]:
        py_exe = self.resolve_python_exe()
        if py_exe is None:
            raise ValueError("python_exe 경로가 비어 있습니다.")
        return [
            str(py_exe),
            "api_v2.py",
            "-a",
            self.host,
            "-p",
            str(self.port),
            "-c",
            self.yaml_raw,
        ]

    def is_healthy(self) -> bool:
        """서버가 HTTP 응답을 주는지 빠르게 확인한다(200/404/405 모두 생존으로 간주)."""
        for path in ("/docs", "/"):
            try:
                resp = self._http_get(
                    f"{self.base_url}{path}",
                    timeout=self.health_check_timeout_sec,
                )
                code = int(getattr(resp, "status_code", 0) or 0)
                if 200 <= code < 500:
                    return True
            except Exception:
                continue
        return False

    def ensure_running(self) -> ServerStatus:
        """이미 켜져 있으면 재사용(owned=False), 없으면 자동 기동 후 헬스체크 대기."""
        if self.is_healthy():
            return ServerStatus(
                running=True,
                owned=False,
                url=self.base_url,
                message="이미 실행 중인 GPT-SoVITS 서버를 그대로 사용합니다.",
                log_file=str(self.log_file),
            )

        if not self.auto_start:
            return ServerStatus(
                running=False,
                owned=False,
                url=self.base_url,
                message="서버 자동 시작(auto_start)이 꺼져 있습니다. edge_tts 폴백으로 동작합니다.",
                log_file=str(self.log_file),
            )

        install = self.install_dir
        if install is None or not install.exists():
            return ServerStatus(
                running=False,
                owned=False,
                url=self.base_url,
                message="GPT-SoVITS install_dir이 설정되지 않았거나 경로가 없습니다. edge_tts 폴백으로 동작합니다.",
                log_file=str(self.log_file),
            )

        api_script = install / "api_v2.py"
        py_exe = self.resolve_python_exe()
        if not api_script.exists():
            return ServerStatus(
                running=False,
                owned=False,
                url=self.base_url,
                message=f"api_v2.py를 찾을 수 없습니다: {api_script}. edge_tts 폴백으로 동작합니다.",
                log_file=str(self.log_file),
            )
        if py_exe is None or not py_exe.exists():
            return ServerStatus(
                running=False,
                owned=False,
                url=self.base_url,
                message=f"GPT-SoVITS Python 실행 파일을 찾을 수 없습니다: {py_exe}. edge_tts 폴백으로 동작합니다.",
                log_file=str(self.log_file),
            )

        cmd = self.build_command()
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        kwargs: dict[str, Any] = {
            "cwd": str(install),
            "stdin": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = CREATE_NO_WINDOW

        try:
            self._log_handle = self.log_file.open("a", encoding="utf-8", errors="replace")
            kwargs["stdout"] = self._log_handle
            kwargs["stderr"] = subprocess.STDOUT
            self._proc = self._popen(cmd, **kwargs)
            self._owned = True
            logger.info("[GPT-SoVITS] 백그라운드 서버 기동: %s (pid=%s)", " ".join(cmd), getattr(self._proc, "pid", None))
        except Exception as exc:
            self._close_log_handle()
            self._proc = None
            self._owned = False
            return ServerStatus(
                running=False,
                owned=False,
                url=self.base_url,
                message=f"GPT-SoVITS 서버 기동 실패({exc}). edge_tts 폴백으로 동작합니다.",
                log_file=str(self.log_file),
            )

        deadline = self._clock() + max(0.5, self.startup_timeout_sec)
        while self._clock() < deadline:
            poll_fn = getattr(self._proc, "poll", None)
            if callable(poll_fn) and poll_fn() is not None:
                code = poll_fn()
                self._owned = False
                self._proc = None
                self._close_log_handle()
                return ServerStatus(
                    running=False,
                    owned=False,
                    url=self.base_url,
                    message=f"GPT-SoVITS 서버가 기동 중 종료되었습니다(exit={code}). 로그를 확인하세요: {self.log_file}",
                    log_file=str(self.log_file),
                )
            if self.is_healthy():
                return ServerStatus(
                    running=True,
                    owned=True,
                    url=self.base_url,
                    message="GPT-SoVITS 서버를 자동 기동했습니다.",
                    pid=getattr(self._proc, "pid", None),
                    log_file=str(self.log_file),
                )
            self._sleep(0.5)

        self.stop()
        return ServerStatus(
            running=False,
            owned=False,
            url=self.base_url,
            message=f"GPT-SoVITS 서버 응답 대기 시간 초과({self.startup_timeout_sec:.0f}s). 로그: {self.log_file}",
            log_file=str(self.log_file),
        )

    def _close_log_handle(self) -> None:
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except Exception:
                pass
            self._log_handle = None

    def stop(self) -> bool:
        """이 매니저가 직접 기동한(owned=True) 서버 프로세스만 안전하게 종료한다."""
        if not self._owned or self._proc is None:
            return False
        proc = self._proc
        stopped = False
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    pass
            stopped = True
        except Exception as exc:
            logger.warning("[GPT-SoVITS] 서버 종료 중 오류: %s", exc)
        finally:
            self._proc = None
            self._owned = False
            self._close_log_handle()
        return stopped

    def __enter__(self) -> GPTSoVITSServerManager:
        self.ensure_running()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.stop_on_exit:
            self.stop()


def apply_weights(
    api_url: str,
    sovits_weights_path: str = "",
    gpt_weights_path: str = "",
    timeout_sec: float = 15.0,
    http_get: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """실행 중인 GPT-SoVITS API에 .pth / .ckpt 가중치를 재시작 없이 적용한다."""
    getter = http_get or requests.get
    base_url = str(api_url).rstrip("/")
    results: list[str] = []
    ok_all = True

    targets = [
        ("SoVITS(.pth)", "/set_sovits_weights", str(sovits_weights_path or "").strip()),
        ("GPT(.ckpt)", "/set_gpt_weights", str(gpt_weights_path or "").strip()),
    ]
    configured = [(label, ep, path) for label, ep, path in targets if path]
    if not configured:
        return True, "지정된 가중치 경로가 없어 기존 서버 기본 가중치를 유지합니다."

    for label, ep, wpath in configured:
        if not Path(wpath).expanduser().exists():
            ok_all = False
            results.append(f"{label} 파일 없음: {wpath}")
            continue
        try:
            resp = getter(
                f"{base_url}{ep}",
                params={"weights_path": str(Path(wpath).expanduser())},
                timeout=timeout_sec,
            )
            code = int(getattr(resp, "status_code", 0) or 0)
            if 200 <= code < 300:
                results.append(f"{label} 적용 완료({Path(wpath).name})")
            else:
                ok_all = False
                results.append(f"{label} 적용 실패(HTTP {code})")
        except Exception as exc:
            ok_all = False
            results.append(f"{label} 적용 실패({exc})")

    return ok_all, " / ".join(results)
