"""aki-agent v1.5.0 — Pilot 1 선택적 UIA/OCR 보조 어댑터 (얇은 인터페이스).

- Pilot의 주 경로는 Skydive(`AX`/`mouse`/`keyboard`)이고, 이 모듈은 **선택적 보조**다.
  * `WindowsUiaAdapter`: Windows에서 `uiautomation` 패키지가 **이미 설치되어 있을 때만**
    활성 컨트롤의 이름·역할·비밀번호 여부(IsPassword)·사각형을 읽는 얇은 어댑터.
  * `WindowsOcrAdapter`: Windows 10/11 내장 OCR(`Windows.Media.Ocr`)을 PowerShell로 호출해
    화면 이미지의 글자 줄을 읽는 얇은 어댑터. `ocr_enabled=true`일 때만 시도한다.
- 미설치·Linux·호출 실패는 모두 **조용히 비활성 폴백**(`available() == False`, 빈 목록)이며,
  예외를 밖으로 던지지 않는다. `requirements.txt`에 무거운 패키지를 추가하지 않는다.
- 실제 Windows UIA/OCR 동작은 자동 테스트(Linux/오프스크린)로 검증할 수 없다.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Any, Protocol, Sequence


@dataclass(slots=True)
class OcrHit:
    """OCR로 읽은 글자 한 줄(좌표는 이미지 픽셀 기준, 모르면 0)."""

    text: str
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0


class OcrAdapter(Protocol):
    def available(self) -> bool:  # pragma: no cover - protocol
        ...

    def recognize(self, image_path: str) -> list[OcrHit]:  # pragma: no cover - protocol
        ...


class UiaAdapter(Protocol):
    def available(self) -> bool:  # pragma: no cover - protocol
        ...

    def list_elements(self, limit: int = 60) -> list[dict[str, Any]]:  # pragma: no cover - protocol
        ...


class NullOcrAdapter:
    """OCR 비활성 어댑터(Linux·미설치 기본값). 항상 빈 결과."""

    def available(self) -> bool:
        return False

    def recognize(self, image_path: str) -> list[OcrHit]:
        del image_path
        return []


class NullUiaAdapter:
    """UIA 비활성 어댑터(Linux·미설치 기본값). 항상 빈 결과."""

    def available(self) -> bool:
        return False

    def list_elements(self, limit: int = 60) -> list[dict[str, Any]]:
        del limit
        return []


# Windows OCR 결과는 `<줄 번호>\t<텍스트>` 형식으로 받는다.
_OCR_PS_SCRIPT = r"""
param([Parameter(Mandatory=$true)][string]$Path)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($op, [Type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
    $null = $task.Wait(10000)
    return $task.Result
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { exit 2 }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$i = 0
foreach ($line in $result.Lines) {
    Write-Output ("{0}`t{1}" -f $i, $line.Text)
    $i++
}
"""


class WindowsOcrAdapter:
    """Windows 내장 OCR(`Windows.Media.Ocr`) 얇은 어댑터.

    - `enabled=False`이면 항상 비활성.
    - Windows가 아니거나 PowerShell을 못 찾으면 `available()`가 False.
    - 호출은 `timeout_sec`로 제한하고, 출력 한 줄을 `OcrHit` 하나로 바꾼다(좌표는 0).
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        powershell: str | None = None,
        timeout_sec: float = 8.0,
    ) -> None:
        self.enabled = bool(enabled)
        self._powershell = powershell
        try:
            self.timeout_sec = max(1.0, min(30.0, float(timeout_sec)))
        except (TypeError, ValueError):
            self.timeout_sec = 8.0

    def _powershell_exe(self) -> str:
        if self._powershell:
            return self._powershell
        for name in ("powershell.exe", "powershell", "pwsh.exe", "pwsh"):
            found = shutil.which(name)
            if found:
                return found
        return ""

    def available(self) -> bool:
        if not self.enabled:
            return False
        if sys.platform != "win32":
            return False
        return bool(self._powershell_exe())

    def recognize(self, image_path: str) -> list[OcrHit]:
        if not self.available():
            return []
        path = str(image_path or "").strip()
        if not path or not os.path.isfile(path):
            return []
        exe = self._powershell_exe()
        if not exe:
            return []
        script_path = ""
        try:
            fd, script_path = tempfile.mkstemp(prefix="aki_pilot_ocr_", suffix=".ps1")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(_OCR_PS_SCRIPT)
            proc = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script_path, "-Path", path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_sec,
                check=False,
            )
            if getattr(proc, "returncode", 1) != 0:
                return []
            hits: list[OcrHit] = []
            for raw in str(proc.stdout or "").splitlines():
                text = raw.split("\t", 1)[1].strip() if "\t" in raw else raw.strip()
                if text:
                    hits.append(OcrHit(text=text))
            return hits
        except Exception:  # noqa: BLE001 - 보조 어댑터 실패가 Pilot을 막지 않는다
            return []
        finally:
            if script_path:
                try:
                    os.unlink(script_path)
                except OSError:
                    pass


class WindowsUiaAdapter:
    """선택적 `uiautomation` 패키지 기반 UIA 요소 읽기 어댑터.

    - Windows + `uiautomation`이 이미 설치된 경우에만 활성.
    - 활성 포커스 컨트롤 트리에서 깊이 4까지 엘리먼트를 읽어 dict 목록으로 돌려준다.
    - 모든 실패는 빈 목록으로 폴백한다.
    """

    def __init__(self, *, enabled: bool = True, max_depth: int = 4) -> None:
        self.enabled = bool(enabled)
        self.max_depth = max(1, min(8, int(max_depth or 4)))

    def available(self) -> bool:
        if not self.enabled or sys.platform != "win32":
            return False
        try:
            import uiautomation  # type: ignore  # noqa: F401
        except Exception:
            return False
        return True

    def list_elements(self, limit: int = 60) -> list[dict[str, Any]]:
        if not self.available():
            return []
        try:
            import uiautomation as auto  # type: ignore

            control = auto.GetFocusedControl()
            if control is None:
                control = auto.ControlFromCursor()
            if control is None:
                return []
            out: list[dict[str, Any]] = []

            def _walk(node: Any, depth: int) -> None:
                if node is None or depth > self.max_depth or len(out) >= limit:
                    return
                try:
                    name = str(getattr(node, "Name", "") or "")
                    ctype = str(getattr(node, "ControlTypeName", "") or getattr(node, "ControlType", "") or "")
                    rect = getattr(node, "BoundingRectangle", None)
                    bounds = None
                    if rect is not None:
                        try:
                            bounds = [int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top)]
                        except Exception:
                            bounds = None
                    is_password = bool(getattr(node, "IsPassword", False))
                    if name or ctype:
                        out.append(
                            {
                                "ref": f"u{len(out) + 1}",
                                "role": ctype,
                                "name": name,
                                "is_password": is_password,
                                "bounds": bounds,
                            }
                        )
                    for child in list(getattr(node, "GetChildren", lambda: [])() or []):
                        if len(out) >= limit:
                            break
                        _walk(child, depth + 1)
                except Exception:
                    return

            _walk(control, 0)
            return out
        except Exception:  # noqa: BLE001 - 보조 어댑터 실패는 빈 목록으로
            return []


def get_default_adapters(
    *,
    uia_enabled: bool = True,
    ocr_enabled: bool = False,
) -> tuple[UiaAdapter, OcrAdapter]:
    """현재 OS에 맞는 UIA/OCR 어댑터를 만든다(Linux·비활성은 Null 어댑터)."""
    if sys.platform == "win32":
        uia: UiaAdapter = WindowsUiaAdapter(enabled=uia_enabled)
        ocr: OcrAdapter = WindowsOcrAdapter(enabled=ocr_enabled)
    else:
        uia = NullUiaAdapter()
        ocr = NullOcrAdapter()
    return uia, ocr


def element_name_search(elements: Sequence[Any], query: str, *, limit: int = 10) -> list[Any]:
    """요소 목록에서 이름으로 검색한다(정확 일치 → 접두 일치 → 부분 일치 순, 중복 제거)."""
    q = str(query or "").strip().casefold()
    if not q:
        return []
    exact: list[Any] = []
    prefix: list[Any] = []
    contains: list[Any] = []
    seen: set[int] = set()
    for el in elements:
        name = str(getattr(el, "name", "") or "").strip().casefold()
        ref = str(getattr(el, "ref", "") or "").strip().casefold()
        if not name and not ref:
            continue
        bucket: list[Any] | None = None
        if name == q or ref == q:
            bucket = exact
        elif name.startswith(q):
            bucket = prefix
        elif q in name:
            bucket = contains
        if bucket is not None and id(el) not in seen:
            seen.add(id(el))
            bucket.append(el)
    return (exact + prefix + contains)[: max(1, int(limit))]
