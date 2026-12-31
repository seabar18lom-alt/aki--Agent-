"""aki-agent v1.20.0 — 디코 대리 모드 오디오 라우팅 점검(디스코드 클라이언트는 절대 건드리지 않는다).

하연님 요청(2027-01-01)
- "디코에서 마이크랑 이런 걸 일일이 바꿔야 되거든. 그 디코 안에 설정에서." → "그거를 좀 원터치로 하면 좋을 것 같은데."
- "디스코드 최신작(설정 파일 변조·재시작)을 하는 방식은 절대 안 되고 다른 방법 찾아봐."

원칙 (하드 경계)
- 디스코드 설치 폴더·설정 파일(`%APPDATA%\\discord\\settings.json` 등)·계정·토큰은 **읽지도 쓰지도 않는다.**
  클라이언트 개조·설정 파일 변조는 ToS 위험과 업데이트 충돌이 있고, 하연님이 금지했다.
- 그래서 이 모듈은 ① 지금 PC의 오디오 장치를 읽어 ② 디스코드에서 **한 번만** 고르면 되는 구성을 안내하고
  ③ 완료 여부를 점검한다. 디스코드에서 바꿀 일 자체를 없애는 것이 목표다.

두 가지 구성
- **VoiceMeeter(가상 믹서) — 권장**: 실제 마이크와 아키 목소리(CABLE Input)를 믹서 한 줄로 섞어
  'Voicemeeter Output' 하나를 디스코드 입력으로 한 번만 고정한다. 이후 대리 모드 on/off 때 아무것도 바꾸지 않는다.
- **VB-Cable 단독**: 디스코드 입력을 'CABLE Output'으로 고정하면 아키 말소리만 나가고 하연님 육성은 나가지 않는다.
  혼자 말할 일이 없을 때만 쓸 수 있는 구성이다.
"""

from __future__ import annotations

from typing import Any, Mapping

from aki_agent.discord_proxy import is_loopback_listen_device, is_vb_cable_device_name, is_vb_cable_speak_device

#: VoiceMeeter 계열(가상 믹서) 장치 이름 패턴.
_VOICEMEETER_PATTERNS: tuple[str, ...] = (
    "voicemeeter",
    "vb-audio voicemeeter",
    "voicemeeter vaio",
    "voicemeeter aux",
    "voicemeeter out",
    "voice meeter",
)

ROUTE_VOICEMEETER = "voicemeeter"
ROUTE_VB_CABLE = "vb_cable"
ROUTE_MISSING = "missing"

ROUTE_LABELS_KO: dict[str, str] = {
    ROUTE_VOICEMEETER: "VoiceMeeter 믹서(스위칭 없음) — 권장",
    ROUTE_VB_CABLE: "VB-Cable 단독(아키 목소리만 송출)",
    ROUTE_MISSING: "가상 오디오 장치 없음",
}


def is_voicemeeter_device(name: Any) -> bool:
    """VoiceMeeter(가상 믹서) 계열 장치 이름인지(대소문자·공백 무시)."""
    compact = "".join(str(name or "").lower().split())
    if not compact:
        return False
    return any("".join(p.split()) in compact for p in _VOICEMEETER_PATTERNS)


def _names(entries: Any) -> list[str]:
    out: list[str] = []
    for entry in entries or []:
        name = str((entry or {}).get("name") if isinstance(entry, Mapping) else entry or "").strip()
        if name:
            out.append(name)
    return out


def detect_routing(devices: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """지금 장치 목록(`list_discord_audio_devices()` 결과)으로 라우팅 구성을 판정한다(순수 함수).

    반환
    - `route`: `voicemeeter` | `vb_cable` | `missing`
    - `switch_needed`: 디스코드에서 장치를 바꿔야 하는 횟수(0이면 한 번만 고정하면 끝)
    - `discord_input_hint` / `discord_output_hint`: 디스코드 음성 설정에서 고를 장치 이름(한 번만)
    - `aki_speak_device` / `aki_listen_device`: 아키(aki-agent) 쪽이 쓸 장치
    - `steps`: 그대로 따라 하면 되는 안내 문장
    - `warnings`: 주의 사항
    """
    devs = devices if isinstance(devices, Mapping) else {}
    inputs = _names(devs.get("inputs"))
    outputs = _names(devs.get("outputs"))
    voicemeeter_in = [n for n in inputs if is_voicemeeter_device(n)]
    voicemeeter_out = [n for n in outputs if is_voicemeeter_device(n)]
    cable_output_in = [n for n in inputs if is_vb_cable_device_name(n) and "cableinput" not in "".join(n.lower().split())]
    cable_input_out = [n for n in outputs if is_vb_cable_speak_device(n)]
    loopbacks = [n for n in inputs if is_loopback_listen_device(n)]
    real_mics = [
        n
        for n in inputs
        if not is_vb_cable_device_name(n) and not is_voicemeeter_device(n) and not is_loopback_listen_device(n)
    ]
    warnings: list[str] = []
    if voicemeeter_in or voicemeeter_out:
        route = ROUTE_VOICEMEETER
        discord_input = voicemeeter_in[0] if voicemeeter_in else "VoiceMeeter Output"
        aki_speak = cable_input_out[0] if cable_input_out else "CABLE Input"
        steps = [
            "VoiceMeeter를 켜 두면 디스코드 쪽은 다시 바꿀 필요가 없어요(대리 모드 on/off 포함).",
            f"① VoiceMeeter에서 하드웨어 입력 1번 스트립에 실제 마이크({real_mics[0] if real_mics else '마이크'})를 고르세요.",
            f"② 하드웨어 입력 2번(또는 가상 입력)에 '{aki_speak}'를 고르세요 — 아키 목소리가 여기로 들어옵니다.",
            f"③ VoiceMeeter A1(출력)은 지금 쓰는 스피커/헤드폰으로 두세요(아키가 디코 소리를 듣는 경로).",
            f"④ 디스코드 음성 설정의 입력 장치를 '{discord_input}'(으)로 **한 번만** 고르세요.",
            f"⑤ aki-agent HUD의 디코 대리 모드 '송출'도 '{aki_speak}'(으)로 두면 됩니다(자동 탐지됨).",
        ]
        if loopbacks:
            warnings.append(
                f"아키가 디코 소리를 들으려면 '듣기'를 지금처럼 루프백({loopbacks[0]})으로 두세요. "
                "VoiceMeeter의 B1 버스를 루프백으로 쓰는 구성도 됩니다."
            )
        else:
            warnings.append(
                "루프백(스테레오 믹스) 장치가 안 보여요. 그게 없으면 아키가 친구 말소리를 듣지 못합니다 — "
                "사운드 카드 드라이버의 '스테레오 믹스'를 켜거나 VoiceMeeter의 B1 버스를 이용하세요."
            )
    elif cable_input_out and cable_output_in:
        route = ROUTE_VB_CABLE
        discord_input = cable_output_in[0]
        aki_speak = cable_input_out[0]
        steps = [
            "지금은 VB-Cable 단독 구성이에요 — 아키 말소리는 나가지만 하연님 육성은 디코로 안 나갑니다.",
            f"① 디스코드 음성 설정 입력을 '{discord_input}'(으)로 **한 번만** 고정하세요(대리 모드 on/off 때 바꿀 필요 없음).",
            f"② aki-agent HUD의 디코 대리 모드 '송출'을 '{aki_speak}'(으)로 두세요(자동 탐지됨).",
            "③ 하연님 육성도 같이 나가게 하려면 VoiceMeeter를 설치해 두 소리를 한 줄로 섞는 구성(권장)으로 바꾸세요.",
        ]
        warnings.append("이 구성에서는 하연님이 직접 말해도 친구들에게 들리지 않습니다.")
    else:
        route = ROUTE_MISSING
        discord_input = ""
        aki_speak = ""
        steps = [
            "가상 오디오 장치가 없어서 대리 모드가 '장치 미설치'로 멈춥니다.",
            "① VB-CABLE(https://vb-audio.com/Cable/) 또는 VoiceMeeter를 설치하고 Windows를 한 번 재시작하세요.",
            "② 설치 뒤 이 점검을 다시 누르면 디스코드에서 고를 장치 이름을 정확히 알려 드립니다.",
        ]
    return {
        "route": route,
        "route_label": ROUTE_LABELS_KO.get(route, route),
        "switch_needed": 0 if route == ROUTE_VOICEMEETER else (1 if route == ROUTE_VB_CABLE else 1),
        "discord_input_hint": discord_input,
        "discord_output_hint": "",
        "aki_speak_device": aki_speak,
        "aki_listen_device": loopbacks[0] if loopbacks else "",
        "real_mics": real_mics,
        "loopbacks": loopbacks,
        "voicemeeter_devices": voicemeeter_in + voicemeeter_out,
        "vb_cable_devices": cable_input_out + cable_output_in,
        "steps": steps,
        "warnings": warnings,
        "policy": "디스코드 클라이언트·설정 파일·계정은 읽지도 쓰지도 않습니다(장치 고정은 디스코드에서 한 번만).",
    }


def format_routing_report_ko(report: Mapping[str, Any] | None) -> str:
    """점검 결과를 HUD/대화창에 그대로 보여 줄 한국어 여러 줄 문단으로 만든다."""
    data = report if isinstance(report, Mapping) else {}
    route_label = str(data.get("route_label") or ROUTE_LABELS_KO[ROUTE_MISSING])
    lines = [f"🎧 라우팅 점검: {route_label}"]
    if data.get("switch_needed") == 0:
        lines.append("· 디스코드에서 장치를 바꿀 일: 없음(한 번만 고정하면 끝)")
    else:
        lines.append("· 디스코드에서 장치를 바꿀 일: 최초 1회만")
    steps = data.get("steps") or []
    if steps:
        lines.append("")
        lines.extend(str(s) for s in steps)
    warnings = data.get("warnings") or []
    if warnings:
        lines.append("")
        lines.extend(f"⚠ {w}" for w in warnings)
    policy = str(data.get("policy") or "").strip()
    if policy:
        lines.append("")
        lines.append(policy)
    return "\n".join(lines)


__all__ = [
    "ROUTE_LABELS_KO",
    "ROUTE_MISSING",
    "ROUTE_VB_CABLE",
    "ROUTE_VOICEMEETER",
    "detect_routing",
    "format_routing_report_ko",
    "is_voicemeeter_device",
]
