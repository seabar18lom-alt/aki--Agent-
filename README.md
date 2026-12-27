# aki-agent v0.7.1

Windows 11 Pro PC에서 **콘솔 창 없이 시스템 트레이에 상주하며 '아키야' 호출어로 미니 팝업을 띄우고 연속 음성 대화, GPT-SoVITS 서버 자동 관리, `.pth`/`.ckpt` 무중단 가중치 교체, 한국어 폴백 원인 표시, 자동 업데이트**를 지원하는 아키 개인용 작업 에이전트입니다.

## v0.7.1 핵심 추가
- **마이크 입력 장치 선택**: 설정 창 **음성 호출** 탭의 드롭다운에서 `시스템 기본 사용` 또는 실제 마이크 장치를 고르고 `config/agent.json`의 `wake_word.input_device`에 저장합니다. 지정 장치가 사라지면 `[WARN]` 안내 뒤 시스템 기본 장치로 폴백합니다.
- **루프백 장치 경고**: `Playback Mix`·`Stereo Mix`·`What U Hear`·`Loopback` 같은 PC 소리 되돌림 장치를 선택하면 설정 탭·툴팁·트레이 툴팁에 경고를 표시합니다(자동 변경은 하지 않음).
- **호출어 진단**: 환경 점검에 `오디오 입력: 마이크 N개 → 사용 중: <장치명>`을 표시하고, 설정 창 **음성 호출** 탭에 실시간 입력 레벨 막대와 최근 들린 문장(마지막 3건)을 보여 줍니다.
- 자세한 변경 사항은 `CHANGELOG_v0.7.1.md`를 참고하세요.

## v0.7.0 핵심 추가
- **"아키야" 호출어**: 백그라운드에서 마이크로 호출어를 듣다가 감지하면 우측 하단 미니 팝업을 띄우고 응답 멘트를 말한 뒤 연속 질문을 받습니다(`wake_word` 설정, VAD 무음 필터, TTS 재생 중 리스너 자동 pause/resume으로 에코 방지).
- 자세한 변경 사항은 `CHANGELOG_v0.7.0.md`를 참고하세요.

## 실행 방법 3줄 요약
1. 기존 `aki-agent` 폴더에 덮어쓰기 압축을 풉니다(`config/agent.json`·`memory/`·`outputs/`는 유지됨). 처음이라면 `install.bat`을 실행합니다.
2. (선택) Windows `.exe`가 필요하면 `build_exe.bat`을 실행합니다(로그: `outputs\logs\build_exe.log`).
3. **`run.bat`**(또는 `dist\AkiAgent.exe`) 하나만 실행하면 콘솔 창 없이 트레이에 올라옵니다.

## v0.4.2 핵심 완료 사항
- **자동 업데이트 end-to-end 연결**: 트레이 시작 시 자동 확인 + 트레이 메뉴 **`업데이트 확인`**(수동 확인) → `QMessageBox` 확인(또는 `auto_apply: true` 자동 적용) → 스트리밍 다운로드 → **SHA-256 검증** → `.backup_prev` 백업 및 인플레이스 적용(Windows `.exe`는 `updater.bat`으로 종료·교체·재실행).
- **설정 창 업데이터 UI 추가**: JSON을 직접 열지 않고도 트레이 **설정** 창에서 `updater.enabled`, `manifest_url`, `auto_apply`를 설정할 수 있습니다. (기본값: GitHub Releases API `releases/latest` 자동 확인, `auto_apply: false` — 적용 전 Yes/No 확인)
- **GitHub Releases 자동 빌드**: `v*` 태그를 푸시하면 GitHub Actions(`.github/workflows/release-windows.yml`)가 Windows에서 단위 테스트 → `dist/AkiAgent.exe` 빌드 → `aki-agent-<버전>.zip`(+`.sha256`) 패키징 → Release에 첨부까지 자동으로 진행합니다.
- **확정 레퍼런스 음성 `assets/18_ref_cut.wav` 실제 포함**: `458,478 bytes`, 모노 `24kHz` `16-bit PCM`, `9.550초` 실파일이 기본값으로 포함되어 있습니다.
- **트레이 `설정` 찾아보기 5종**: `GPT-SoVITS 폴더`, `tts_infer.yaml`, `SoVITS (.pth)`, `GPT (.ckpt)`, `레퍼런스 음성 (.wav/.mp3)` 선택 및 재시작 없는 가중치 교체 지원.
- **폴백 원인 한국어 표시**: `edge_tts`로 폴백될 때 원인을 한국어로 요약해 트레이 툴팁·알림·대화 창에 표시합니다.

## 주요 문서
- `CHANGELOG_v0.7.1.md`, `CHANGELOG_v0.7.0.md`, `CHANGELOG_v0.4.2.md`, `CHANGELOG_v0.4.1.md`, `CHANGELOG_v0.4.md`, `UPGRADE_v0.3.md`
- GPT-SoVITS 한국어 패치 안내(`korean.py` · `start_api_v2.bat`): `docs/GPT_SOVITS_KOREAN_PATCH.md`
- 확정 레퍼런스 및 v3 가중치 안내: `assets/aki_ref_10s_README.md`

## 기존 안전 원칙 유지
- `video_worker.py`의 `--dim`은 반드시 `int` 타입(0~90 정수 퍼센트) 유지.
- YouTube `private` 기본값, 아동용 아님, 채널 ID `UC0ddYeG_lC9uwZ_mRhClB-g` 가드, 승인 게이트, `.gitignore` 비밀 보호 유지.
- `install.bat` · `run.bat` · `build_exe.bat` 순수 ASCII + CRLF + 끝 `pause` 유지.
