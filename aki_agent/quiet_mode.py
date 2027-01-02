"""aki-agent v1.21.0 — 🌙 밤 조용 모드(quiet mode): 모니터 끄기/켜기 + 시스템 출력 음소거.

집 PC(Windows)에서 폰 리모컨 `PC 데크`(GET/POST `/api/quiet`)와 원격 우체통·원격 API 액션
(`quiet.status`·`quiet.set`)으로 모니터를 끄고 시스템 출력을 조용하게 만든다.
`work/pc-quiet-mode/pc_quiet.py`에서 실기기로 검증된 동작을 그대로 옮겼다.

안전 원칙
---------
- **종료는 `system.shutdown`만 쓴다** — 이 모듈은 종료·재부팅·절전·Tapo/SmartThings를 절대 건드리지 않는다.
- 모니터 끄기/켜기는 `SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2/-1)` 한 번뿐이고,
  응답 없는 창에 붙잡히지 않도록 데몬 스레드에서 **4초까지만** 기다리고 결과를 기록한다.
  화면이 실제로 꺼졌는지는 원격으로 확인할 수 없다(Windows에 공개 API가 없다) —
  "끄기 브로드캐스트를 보냈고 호출이 정상 반환됨"까지가 결과이며, 화면이 꺼지는 것 자체가 결과다.
- 음소거는 반드시 **읽기(mute_before) → 설정 → 다시 읽기(mute_after)**로 검증한다(`verified`).
  1순위 pycaw(있으면), 없거나 실패하면 ctypes COM 직호출(`IAudioEndpointVolume`).
  **읽지도 못하면 토글(`VK_VOLUME_MUTE`) 같은 대체 수단은 쓰지 않는다** — 상태를 모르는 토글은
  되레 소리를 켤 수 있으므로. 둘 다 실패하면 `errors`에 이유를 남기고 `ok:false`.
- 표준 라이브러리만 쓴다(Qt·외부 패키지 없음, pycaw는 선택적). 테스트는 함수 주입으로 네트워크·장치 없이 검증한다.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

KST = timezone(timedelta(hours=9))

WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
HWND_BROADCAST = 0xFFFF
MONITOR_OFF = 2
MONITOR_ON = -1
MONITOR_LOWPOWER = 1
#: 모니터 브로드캐스트를 기다리는 최대 시간(초) — 응답 없는 창이 있어도 여기서 끊고 기록한다.
MONITOR_WAIT_SEC = 4.0

VOLUME_MIN = 0.0
VOLUME_MAX = 1.0

CLSID_MMDEVICE_ENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_IMMDEVICE_ENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"
IID_IAUDIO_ENDPOINT_VOLUME = "5CDF2C82-841E-4546-9722-0CF74078229A"

QUIET_SET_KEYS: frozenset[str] = frozenset({"monitor", "mute", "volume"})

#: 폰 리모컨·우체통 결과에 늘 함께 붙는 정직한 한계 문구
QUIET_LIMIT_NOTE = "화면 꺼짐/켜짐은 PC 화면 상태를 원격으로 읽을 수 없어 마지막 요청 결과만 표시합니다."


def now_kst() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


class QuietValueError(ValueError):
    """잘못된 조용 모드 요청 값(폰 API 400 · 우체통 invalid_quiet_payload)."""


class QuietActionError(RuntimeError):
    """조용 모드 실행 실패 — error_code와 HTTP status_code를 함께 나른다."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        status_code: int = 500,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = str(error_code)
        self.message = str(message)
        self.status_code = int(status_code)
        self.detail: dict[str, Any] = dict(detail or {})

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "error_code": self.error_code, "error": self.message}
        for key, value in self.detail.items():
            out.setdefault(key, value)
        return out


# --------------------------------------------------------------------------- 값 검증
def normalize_monitor(value: Any) -> str:
    """`off`(끄기)·`on`(켜기)·`keep`(그대로). None은 keep으로 본다."""
    if value is None:
        return "keep"
    if isinstance(value, bool):
        raise QuietValueError("monitor는 'off'·'on'·'keep' 중 하나여야 합니다.")
    text = str(value).strip().lower()
    if text in ("off", "on", "keep"):
        return text
    raise QuietValueError("monitor는 'off'·'on'·'keep' 중 하나여야 합니다.")


def normalize_mute(value: Any) -> bool | None:
    """True(음소거)·False(해제)·None(그대로). 문자열 'keep'도 None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low == "keep":
            return None
        if low in ("1", "true", "on", "mute"):
            return True
        if low in ("0", "false", "off", "unmute"):
            return False
    raise QuietValueError("mute는 true·false 또는 'keep'이어야 합니다.")


def normalize_volume(value: Any) -> float | None:
    """마스터 볼륨 0.0~1.0(실수). None이면 바꾸지 않는다."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise QuietValueError("volume은 0.0~1.0 사이 숫자여야 합니다.")
    try:
        vol = float(value)
    except (TypeError, ValueError) as exc:
        raise QuietValueError("volume은 0.0~1.0 사이 숫자여야 합니다.") from exc
    if vol != vol or vol < VOLUME_MIN or vol > VOLUME_MAX:  # NaN·범위 밖 거부
        raise QuietValueError(f"volume은 {VOLUME_MIN}~{VOLUME_MAX} 사이 숫자여야 합니다.")
    return round(vol, 3)


def parse_quiet_set(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """`quiet.set`·`POST /api/quiet` 요청 본문을 검증해 정규화된 인자로 돌려준다.

    허용 키는 `monitor`·`mute`·`volume`뿐이다(임의 필드 주입 차단). 바꿀 동작이 하나도 없으면 거부한다.
    """
    body = payload if isinstance(payload, Mapping) else {}
    extra = sorted(str(k) for k in body.keys() if str(k) not in QUIET_SET_KEYS)
    if extra:
        raise QuietValueError(
            "조용 모드 요청에는 monitor·mute·volume만 허용됩니다(거부된 필드: " + ", ".join(extra) + ")."
        )
    monitor = normalize_monitor(body.get("monitor", "keep"))
    mute = normalize_mute(body.get("mute", "keep"))
    volume = normalize_volume(body.get("volume"))
    if monitor == "keep" and mute is None and volume is None:
        raise QuietValueError("바꿀 동작이 없습니다 — monitor(off/on)·mute(true/false)·volume 중 하나가 필요해요.")
    return {"monitor": monitor, "mute": mute, "volume": volume}


# --------------------------------------------------------------------------- 모니터
def _default_monitor_sender(lparam: int) -> int:
    """HWND_BROADCAST로 SC_MONITORPOWER를 보낸다(lParam 2=끄기, -1=켜기)."""
    from ctypes import wintypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = wintypes.LPARAM  # LRESULT = LONG_PTR
    return int(user32.SendMessageW(wintypes.HWND(HWND_BROADCAST), WM_SYSCOMMAND, SC_MONITORPOWER, lparam))


def monitor_power(
    lparam: int,
    *,
    sender: Callable[[int], Any] | None = None,
    timeout_sec: float = MONITOR_WAIT_SEC,
    platform_name: str | None = None,
) -> dict[str, Any]:
    """SC_MONITORPOWER 브로드캐스트. 반환값은 실제 처리 여부와 무관(브로드캐스트는 보통 0/1).

    응답 없는 창이 있으면 SendMessageW가 붙잡힐 수 있어 데몬 스레드에서 `timeout_sec`(기본 4초)까지만
    기다린다. 성공 판정은 `ok_sent`(보냄) · `completed`(제한 시간 안에 반환됨)를 따로 기록한다.
    """
    plat = str(platform_name or sys.platform)
    action = "off" if lparam == MONITOR_OFF else ("on" if lparam == MONITOR_ON else "lowpower")
    out: dict[str, Any] = {
        "action": action,
        "lparam": int(lparam),
        "ok_sent": False,
        "return_value": None,
        "completed": False,
        "elapsed_ms": None,
        "error": "",
    }
    if sender is None and not plat.startswith("win"):
        out["error"] = f"not windows: {plat}"
        return out
    send = sender or _default_monitor_sender
    wait = max(0.05, float(timeout_sec))
    box: dict[str, Any] = {}

    def _call() -> None:
        t0 = time.time()
        try:
            box["ret"] = int(send(int(lparam)))
        except Exception as exc:  # noqa: BLE001 - 실패 사유를 결과에 담는다
            box["err"] = f"{type(exc).__name__}: {exc}"
        box["ms"] = int(round((time.time() - t0) * 1000))

    th = threading.Thread(target=_call, daemon=True)
    th.start()
    th.join(wait)
    if th.is_alive():
        # 브로드캐스트는 이미 나갔을 수 있다 — 보냄은 True, 완료는 False로 정직하게 남긴다.
        out["completed"] = False
        out["error"] = (
            f"SendMessageW did not return within {wait:g}s (sent anyway; broadcast may still have taken effect)"
        )
        out["ok_sent"] = True
    else:
        out["completed"] = True
        out["return_value"] = box.get("ret")
        out["elapsed_ms"] = box.get("ms")
        out["ok_sent"] = "err" not in box
        out["error"] = box.get("err", "")
    return out


# --------------------------------------------------------------------------- 음소거 (pycaw)
def _mute_pycaw_get():
    from comtypes import CLSCTX_ALL  # type: ignore[import-not-found]
    from ctypes import POINTER, cast
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore[import-not-found]

    dev = AudioUtilities.GetSpeakers()
    # pycaw 구버전: IMMDevice.Activate(...) / 신버전: AudioDevice.EndpointVolume
    ep = getattr(dev, "EndpointVolume", None)
    if ep is None:
        iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        ep = cast(iface, POINTER(IAudioEndpointVolume))
    return ep


def _mute_with_pycaw(want_mute: bool | None, want_volume: float | None):
    ep = _mute_pycaw_get()
    before = bool(ep.GetMute())
    vol_before = round(float(ep.GetMasterVolumeLevelScalar()), 3)
    if want_mute is not None:
        ep.SetMute(1 if want_mute else 0, None)
    if want_volume is not None:
        ep.SetMasterVolumeLevelScalar(float(want_volume), None)
    after = bool(ep.GetMute())
    vol_after = round(float(ep.GetMasterVolumeLevelScalar()), 3)
    return {
        "method": "pycaw",
        "mute_before": before,
        "mute_after": after,
        "volume_before": vol_before,
        "volume_after": vol_after,
    }


# --------------------------------------------------------------------------- 음소거 (ctypes COM)
def _mute_with_ctypes_com(want_mute: bool | None, want_volume: float | None):
    from ctypes import POINTER, Structure, WINFUNCTYPE, byref, c_float, c_int, c_long, c_ubyte, c_void_p
    from ctypes import wintypes

    class GUID(Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", c_ubyte * 8),
        ]

        def __init__(self, text: str):
            u = uuid.UUID(text)
            self.Data1 = u.fields[0]
            self.Data2 = u.fields[1]
            self.Data3 = u.fields[2]
            for i, b in enumerate(u.bytes[8:]):
                self.Data4[i] = b

    def method(obj: c_void_p, index: int, restype, *argtypes):
        vtbl = c_void_p.from_address(obj.value).value
        addr = c_void_p.from_address(vtbl + index * ctypes.sizeof(c_void_p)).value
        return WINFUNCTYPE(restype, c_void_p, *argtypes)(addr)

    def check(hr: int, what: str) -> None:
        if hr < 0:
            raise OSError(f"{what} hr=0x{hr & 0xFFFFFFFF:08X}")

    ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
    ole32.CoInitializeEx.argtypes = [c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = c_long
    ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED (이미 초기화됐으면 실패해도 무시)
    ole32.CoCreateInstance.argtypes = [POINTER(GUID), c_void_p, wintypes.DWORD, POINTER(GUID), POINTER(c_void_p)]
    ole32.CoCreateInstance.restype = c_long

    enum = c_void_p()
    hr = ole32.CoCreateInstance(
        byref(GUID(CLSID_MMDEVICE_ENUMERATOR)), None, 0x17, byref(GUID(IID_IMMDEVICE_ENUMERATOR)), byref(enum)
    )
    check(hr, "CoCreateInstance(MMDeviceEnumerator)")
    dev = c_void_p()
    try:
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender=0, eConsole=0, &dev)  [vtable 4]
        check(method(enum, 4, c_long, c_int, c_int, POINTER(c_void_p))(enum, 0, 0, byref(dev)), "GetDefaultAudioEndpoint")
        epv = c_void_p()
        # IMMDevice::Activate(iid, CLSCTX_ALL=0x17, None, &iface)  [vtable 3]
        check(
            method(dev, 3, c_long, POINTER(GUID), wintypes.DWORD, c_void_p, POINTER(c_void_p))(
                dev, byref(GUID(IID_IAUDIO_ENDPOINT_VOLUME)), 0x17, None, byref(epv)
            ),
            "IMMDevice.Activate(IAudioEndpointVolume)",
        )
        try:
            # IAudioEndpointVolume: GetMute=15, SetMute=14, GetMasterVolumeLevelScalar=9, SetMasterVolumeLevelScalar=7
            get_mute = method(epv, 15, c_long, POINTER(c_int))
            set_mute = method(epv, 14, c_long, c_int, c_void_p)
            get_vol = method(epv, 9, c_long, POINTER(c_float))
            set_vol = method(epv, 7, c_long, c_float, c_void_p)

            b = c_int(0)
            check(get_mute(epv, byref(b)), "GetMute")
            before = bool(b.value)
            f = c_float(0.0)
            check(get_vol(epv, byref(f)), "GetMasterVolumeLevelScalar")
            vol_before = round(float(f.value), 3)
            if want_mute is not None:
                check(set_mute(epv, 1 if want_mute else 0, None), "SetMute")
            if want_volume is not None:
                check(set_vol(epv, c_float(float(want_volume)), None), "SetMasterVolumeLevelScalar")
            b2 = c_int(0)
            check(get_mute(epv, byref(b2)), "GetMute(after)")
            after = bool(b2.value)
            f2 = c_float(0.0)
            check(get_vol(epv, byref(f2)), "GetMasterVolumeLevelScalar(after)")
            vol_after = round(float(f2.value), 3)
        finally:
            try:
                method(epv, 2, wintypes.ULONG)(epv)  # Release
            except Exception:  # noqa: BLE001
                pass
    finally:
        for obj in (dev, enum):
            if obj.value:
                try:
                    method(obj, 2, wintypes.ULONG)(obj)
                except Exception:  # noqa: BLE001
                    pass
    return {
        "method": "ctypes-com",
        "mute_before": before,
        "mute_after": after,
        "volume_before": vol_before,
        "volume_after": vol_after,
    }


def _default_audio_attempts(errors: list[str]) -> list[tuple[str, Callable[[bool | None, float | None], dict[str, Any]]]]:
    attempts: list[tuple[str, Callable[[bool | None, float | None], dict[str, Any]]]] = []
    try:
        if _module_available("pycaw"):
            attempts.append(("pycaw", _mute_with_pycaw))
        else:
            errors.append("pycaw: not installed")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"pycaw probe: {type(exc).__name__}: {exc}")
    attempts.append(("ctypes-com", _mute_with_ctypes_com))
    return attempts


def _module_available(name: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001 - 깨진 설치는 없는 것으로 본다
        return False


def apply_audio(
    want_mute: bool | None,
    want_volume: float | None = None,
    *,
    attempts: list[tuple[str, Callable[[bool | None, float | None], dict[str, Any]]]] | None = None,
    platform_name: str | None = None,
) -> dict[str, Any]:
    """want_mute: True/False/None(유지). 읽고-설정-다시읽기. 실패하면 정직하게 실패를 담는다.

    - 읽지도 못하면 다른 대체(토글)로 넘어가지 않고 실패를 그대로 돌려준다.
    - `verified`는 요청한 값이 다시 읽은 값과 같을 때만 True(읽기만 요청(None)이면 읽기 성공 시 True).
    """
    res: dict[str, Any] = {
        "requested_mute": want_mute,
        "method": "",
        "mute_before": None,
        "mute_after": None,
        "volume_before": None,
        "volume_after": None,
        "verified": False,
        "errors": [],
    }
    if attempts is None:
        plat = str(platform_name or sys.platform)
        if not plat.startswith("win"):
            res["errors"].append("not windows: " + plat)
            return res
        attempts = _default_audio_attempts(res["errors"])
    for name, fn in attempts:
        try:
            out = fn(want_mute, want_volume)
            res.update(out)
            res["verified"] = (want_mute is None) or (out.get("mute_after") == bool(want_mute))
            return res
        except Exception as exc:  # noqa: BLE001 - 다음 후보(ctypes COM)로
            res["errors"].append(f"{name}: {type(exc).__name__}: {exc}")
    return res


# --------------------------------------------------------------------------- 컨트롤러
class QuietController:
    """조용 모드 실행기 — 테스트에서는 monitor_fn·audio_fn·platform_name을 주입해 PC 없이 검증한다."""

    def __init__(
        self,
        *,
        monitor_fn: Callable[[int], Mapping[str, Any]] | None = None,
        audio_fn: Callable[[bool | None, float | None], Mapping[str, Any]] | None = None,
        platform_name: str | None = None,
    ) -> None:
        self._monitor_fn = monitor_fn
        self._audio_fn = audio_fn
        self.platform_name = str(platform_name or sys.platform)
        self._last_monitor: dict[str, Any] | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ 상태
    def supported(self) -> bool:
        return bool(self._monitor_fn is not None or self.platform_name.startswith("win"))

    def _run_monitor(self, want_monitor: str) -> dict[str, Any]:
        lparam = MONITOR_OFF if want_monitor == "off" else MONITOR_ON
        if self._monitor_fn is not None:
            raw = self._monitor_fn(lparam)
            out = dict(raw or {})
        else:
            out = monitor_power(lparam, platform_name=self.platform_name)
        out.setdefault("action", want_monitor)
        out.setdefault("lparam", lparam)
        out.setdefault("ok_sent", False)
        out.setdefault("completed", False)
        out.setdefault("error", "")
        return out

    def _run_audio(self, want_mute: bool | None, want_volume: float | None) -> dict[str, Any]:
        if self._audio_fn is not None:
            out = dict(self._audio_fn(want_mute, want_volume) or {})
            out.setdefault("errors", [])
            out.setdefault("method", "injected")
            if "verified" not in out:
                out["verified"] = (want_mute is None) or (out.get("mute_after") == bool(want_mute))
            return out
        return apply_audio(want_mute, want_volume, platform_name=self.platform_name)

    def _last_monitor_copy(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._last_monitor) if self._last_monitor else None

    def _state_from_audio(self, audio: Mapping[str, Any], last_monitor: dict[str, Any] | None) -> dict[str, Any]:
        verified = bool(audio.get("verified"))
        muted = audio.get("mute_after") if verified and isinstance(audio.get("mute_after"), bool) else None
        raw_vol = audio.get("volume_after") if verified else None
        volume = round(float(raw_vol), 3) if isinstance(raw_vol, (int, float)) and not isinstance(raw_vol, bool) else None
        quiet_on = bool(muted is True and last_monitor and last_monitor.get("action") == "off")
        if muted is True:
            label = "음소거됨"
        elif muted is False:
            label = "소리 켜짐"
        else:
            label = "확인 불가"
        return {
            "verified": verified,
            "muted": muted,
            "volume": volume,
            "label": label,
            "quiet_on": quiet_on,
        }

    def status(self) -> dict[str, Any]:
        """현재 음소거 상태·볼륨 읽기(읽기 전용 — 아무것도 바꾸지 않는다)."""
        audio = self._run_audio(None, None) if self.supported() else {
            "verified": False,
            "mute_after": None,
            "volume_after": None,
            "method": "",
            "errors": [f"not windows: {self.platform_name}"],
        }
        last = self._last_monitor_copy()
        st = self._state_from_audio(audio, last)
        ok = bool(st["verified"])
        return {
            "ok": ok,
            "action": "quiet.status",
            "readonly": True,
            "supported": self.supported(),
            "platform": self.platform_name,
            "muted": st["muted"],
            "volume": st["volume"],
            "method": str(audio.get("method") or ""),
            "verified": st["verified"],
            "errors": list(audio.get("errors") or []),
            "label": st["label"],
            "quiet_on": st["quiet_on"],
            "last_monitor": last,
            "note": QUIET_LIMIT_NOTE,
            "timestamp": now_kst(),
        }

    # ------------------------------------------------------------------ 실행
    def set(
        self,
        *,
        monitor: Any = "keep",
        mute: Any = "keep",
        volume: Any = None,
    ) -> dict[str, Any]:
        """모니터 끄기/켜기·음소거 켜기/끄기·볼륨 설정. 실패하면 QuietActionError를 던진다."""
        want_monitor = normalize_monitor(monitor)
        want_mute = normalize_mute(mute)
        want_volume = normalize_volume(volume)
        if want_monitor == "keep" and want_mute is None and want_volume is None:
            raise QuietValueError("바꿀 동작이 없습니다 — monitor(off/on)·mute(true/false)·volume 중 하나가 필요해요.")
        if not self.supported():
            raise QuietActionError(
                "unsupported_platform",
                "밤 조용 모드는 Windows PC에서만 동작해요.",
                status_code=501,
            )

        mon: dict[str, Any] = {"action": "keep"}
        if want_monitor != "keep":
            mon = self._run_monitor(want_monitor)
            if bool(mon.get("ok_sent")):
                with self._lock:
                    self._last_monitor = {
                        "action": want_monitor,
                        "ok_sent": True,
                        "completed": bool(mon.get("completed")),
                        "at": now_kst(),
                    }

        audio_requested = (want_mute is not None) or (want_volume is not None)
        audio = self._run_audio(want_mute, want_volume) if audio_requested else self._run_audio(None, None)
        last = self._last_monitor_copy()
        st = self._state_from_audio(audio, last)

        failures: list[str] = []
        if want_monitor != "keep" and not bool(mon.get("ok_sent")):
            failures.append(f"모니터 {want_monitor}: {mon.get('error') or '호출 실패'}")
        if audio_requested and not st["verified"]:
            err_text = "; ".join(str(e) for e in (audio.get("errors") or [])) or "음소거 상태를 다시 읽어 확인하지 못했어요"
            failures.append(f"음소거 검증 실패: {err_text}")

        result: dict[str, Any] = {
            "ok": not failures,
            "action": "quiet.set",
            "supported": True,
            "platform": self.platform_name,
            "monitor": mon,
            "audio": audio,
            "muted": st["muted"],
            "volume": st["volume"],
            "verified": st["verified"],
            "label": st["label"],
            "quiet_on": st["quiet_on"],
            "last_monitor": last,
            "errors": list(audio.get("errors") or []),
            "note": QUIET_LIMIT_NOTE,
            "timestamp": now_kst(),
        }

        if failures:
            mon_done = want_monitor == "keep" or bool(mon.get("ok_sent"))
            prefix = "조용 모드 실행에 실패했어요"
            if want_monitor != "keep" and mon_done and audio_requested and not st["verified"]:
                prefix = f"모니터 {'끄기' if want_monitor == 'off' else '켜기'} 신호는 보냈지만 음소거를 확인하지 못했어요"
            result["message"] = prefix + " — " + " / ".join(failures)
            raise QuietActionError("quiet_failed", result["message"], status_code=500, detail=result)

        result["message"] = self._success_message(want_monitor, want_mute, want_volume, st)
        return result

    @staticmethod
    def _success_message(want_monitor: str, want_mute: bool | None, want_volume: float | None, st: Mapping[str, Any]) -> str:
        if want_monitor == "off" and want_mute is True:
            msg = "🌙 밤 조용 모드 켜짐 — 모니터를 끄고 시스템 소리를 음소거했어요."
        elif want_monitor == "on" and want_mute is False:
            msg = "☀️ 밤 조용 모드 꺼짐 — 모니터를 켜고 소리를 되돌렸어요."
        elif want_monitor == "off":
            msg = "🖥️ 모니터 끄기 신호를 보냈어요(화면이 꺼졌는지는 원격으로 확인할 수 없어요)."
        elif want_monitor == "on":
            msg = "🖥️ 모니터 켜기 신호를 보냈어요."
        elif want_mute is True:
            msg = "🔇 시스템 소리를 음소거했어요."
        elif want_mute is False:
            msg = "🔊 음소거를 풀었어요."
        else:
            msg = "조용 모드를 적용했어요."
        if want_volume is not None:
            msg += f" 볼륨을 {round(float(want_volume) * 100)}%로 맞췄어요."
        return msg
