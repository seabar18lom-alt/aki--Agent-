# aki-agent v1.19.1 변경 내역

2026-12-31 · 하연님 요청("아키 목소리만 소리 크기를 바꿔야 되니까") — **아키 목소리 전용 음량 설정 `voice.output_volume`**

> PC 전체 볼륨(Windows 볼륨)을 건드리지 않고, 아키가 말할 때 합성된 음성 파일의 진폭에만 gain을 적용해
> 아키 목소리만 낮추거나 키울 수 있습니다. 기본값 1.0은 기존과 100% 같으며, 새 무거운 의존성은 없습니다.

## 1. 새 설정 — `config/agent.json` 의 `voice.output_volume`

```json
"voice": {
  "output_volume": 0.6
}
```

- 값 범위: **0.0 ~ 1.5 실수** (기본값 **1.0** = 기존과 같은 크기 · `0.0` = 무음 · `1.5` = 최대 1.5배).
- 값을 바꾼 뒤 아키 앱(`AkiAgent.exe`)을 **재시작**하면 적용됩니다. `config/agent.json`은 자동 업데이트가 보존합니다.
- `config/agent.example.json`의 voice 섹션에 `output_volume: 1.0`과 `output_volume_note`(설명)를 추가했습니다.

## 2. 구현 (`aki_agent/voice.py`)

- **`resolve_output_volume(voice_cfg)`** — `voice.output_volume`을 안전하게 해석합니다.
  - 없는 값 → 기본 1.0.
  - 범위 밖 숫자(0 미만·1.5 초과) → **0.0 / 1.5로 클램프**.
  - 문자열·null·bool·NaN/Inf 같은 **잘못된 값 → 기본값 1.0으로 재생**(죽지 않음).
- **`apply_output_volume(audio_path, gain)`** — 합성된 오디오 파일에 gain을 적용하고 `(재생할 경로, 적용 여부)`를 돌려줍니다.
  - **gain == 1.0이면 파일을 전혀 건드리지 않습니다**(기본 동작·테스트 불변).
  - **WAV(PCM)**: 8/16/24/32-bit signed/unsigned 샘플에 gain을 곱하고, 표현 범위를 넘으면 **음수가 뒤집히지 않게 포화(클램프)**합니다.
    같은 폴더의 임시 파일에 쓴 뒤 `os.replace`로 원자적으로 교체하며, 채널 수·샘플레이트·샘플 폭은 그대로 유지합니다.
    `0.0`이면 같은 길이의 무음이 됩니다.
  - **비-WAV(예: ffmpeg가 없어 edge_tts가 MP3로 남긴 파일)**: ffmpeg가 있으면 `volume=` 필터로 다시 쓰고,
    없으면 파일은 그대로 둔 채 `적용 안 됨`을 돌려줍니다. 이때 VoiceEngine이 Windows MediaPlayer의 `Volume`(0~1)로 감쇠를 대체합니다
    (이 경우에만 1.0 초과 부스트는 불가).
  - 어떤 실패(깨진 파일·ffmpeg 오류 등)에도 예외를 올리지 않고 원본 크기로 재생합니다.
- **`VoiceEngine.speak` 적용 지점** — 어댑터 합성 결과(GPT-SoVITS 1차, **edge_tts 폴백**, 오프라인 알림음)를 받은 직후·재생 직전에
  **한 번만** 적용하므로 두 TTS 경로 모두 같은 gain을 받습니다. `play=False`로 저장만 하는 원격/디코 대리 모드 결과 파일에도 반영됩니다.
- **`_build_play_command(..., volume=None)` · `AudioPlaybackController.play(..., volume=None)`** — 기본값 `None`이면 기존 명령과 동일합니다.
  비-WAV를 Windows `MediaPlayer`로 재생할 때만 `$p.Volume = 0.xxx;`를 덧붙입니다(WAV `SoundPlayer`는 음량 속성이 없어 파일 gain으로 처리).
  비-Windows의 ffplay 경로는 `-volume <0~100>`을 붙입니다.

## 3. 검증

- 신규 `tests/test_v1191_voice_volume.py`
  - 버전/예시 설정/README/PWA/체인지로그 계약(1.19.1).
  - `resolve_output_volume`: 미설정·0·0.5·1·1.5·1.51·2·99·음수 → 클램프, 문자열·null·bool·NaN/Inf → 1.0.
  - `apply_output_volume`: 1.0 무변경(바이트 동일) · 0.5 감쇠 · 1.5 포화 클램프(뒤집힘 없음) · 0.0 무음(길이 유지) ·
    스테레오·8/24-bit · 깨진 WAV/없는 파일/잘못된 gain 안전 · ffmpeg 있음/없음/실패.
  - `VoiceEngine.speak`: GPT-SoVITS 경로와 edge_tts 폴백 경로 모두 0.5배 · 오프라인 알림음 · 기본/잘못된 값 무변경 ·
    재생 시점에 이미 gain 반영 · ffmpeg 없는 MP3는 재생기 volume 전달 · `volume` 인자가 없는 구형 재생기도 동작.
  - 설정 병합: 사용자 `agent.json`에 값이 없으면 1.0, 직접 넣은 값은 보존.
- 기존 테스트·문서·웹 버전 계약을 1.19.1로 갱신.

## 한계(솔직히)

- 실제 Windows 스피커에서의 체감 크기는 로컬 단위 테스트(WAV PCM 값 검증)로만 검증했습니다.
  Windows 실기기에서 `output_volume`을 바꿔 들어 보는 1회 확인이 필요합니다.
- `1.0` 초과(부스트)는 디지털 gain이라 이미 큰 소리는 포화되어 찌그러질 수 있습니다(자동 리미터 없음).
- ffmpeg 없이 MP3로 재생되는 예외 경로에서는 1.0 미만 감쇠만 적용됩니다.
