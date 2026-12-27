# aki-agent v0.7.3

Windows 11 Pro PC에서 **콘솔 창 없이 시스템 트레이에 상주하며 '아키야' 호출어로 미니 팝업을 띄우고 연속 음성 대화, GPT-SoVITS 서버 자동 기동, 현재 시각 기반 한국어 대화, 실행 전 업데이트 우선 적용(부트스트랩 런처), 자동 업데이트**를 지원하는 아키 개인용 작업 에이전트입니다.

## v0.7.3 핵심 변경 (버그픽스)
- **가중치 빈 경로 거짓 경고 수정**: 설정 창 보이스 탭이 `.pth`/`.ckpt` 경로가 실제로 채워져 있는데도 "학습 가중치 경로가 비어 있어 서버 기본 가중치로 말합니다" 경고를 띄우던 문제를 고쳤습니다. 이제 대화상자의 실제 입력값으로 진단하고, 파일이 없을 때만 "파일이 없습니다" 경고를 냅니다.
- **temperature 칸 빈칸 수정**: config의 `extra_params.temperature`가 `null`/`""`이면 설정 창에 기본값 `1`로 보이고 저장 시에도 `1`로 정리합니다. `0.6` 같은 기존 값은 유지합니다.
- **호출 팝업 정리**: `'아키야'` 호출 시 고정 인사(ack) 문구가 말풍선에 떠 데모 화면처럼 보이던 것을 없애고 실제 응답만 말풍선에 표시합니다(인사 음성은 유지). 하단 **'🎙️ 말하기' 버튼을 제거**해 버튼은 `대화창 열기`·`📌 핀 고정` 두 개만 남았습니다.
- 자세한 변경 사항은 `CHANGELOG_v0.7.3.md`를 참고하세요.

## v0.7.2 핵심 변경
- **실행 전 업데이트 우선 구조 `AkiAgentLauncher.exe`**: 앱을 켜기 전에 런처가 먼저 최신 GitHub 릴리즈를 확인 → SHA-256 검증 다운로드 → 안전 추출 → **AkiAgent.exe가 떠 있지 않은 상태에서** 파일 교체(사용자 데이터 보존, 실패 시 `.backup_prev` 백업 롤백) → 새 버전 실행. 실행 중 파일을 덮어쓰다 나던 `python311.dll LoadLibrary` 오류를 없앱니다. 앱 안 `업데이트 확인`은 실행 중 교체 대신 "스테이징 예약 → 다음 실행 때 런처가 적용"으로 동작합니다.
- **호출 팝업 개선**: 겹침·잘림 수정(QScrollArea + 동적 높이 + 최대 높이 제한), 반투명 카드(`rgba(12, 18, 32, 186)`), 텍스트 입력줄·사용자 말풍선 제거(아키가 하는 말만 표시), 아키 아이콘 주위 **원형 파동 링**(`_RadialPulse`, 레벨·상태 반응).
- **현재 시각 주입·한국어 고정**: 매 요청 시스템 프롬프트에 현재 날짜·요일·시각·시간대(KST/로컬)를 넣어 "지금 몇 시지" 같은 질문에 정확히 답하고, 항상 한국어로만 답하게 고정했습니다.
- **GPT-SoVITS 서버 자동 기동**: `install_dir`이 비어 있어도 일반적인 위치에서 GPT-SoVITS 폴더를 자동 탐지해 `auto_start`로 서버를 켜고, 첫 음성 호출 때도 지연 기동합니다. 기본 목소리(`edge_tts`)로 폴백되면 팝업·트레이에 **한 번** 눈에 띄게 안내하고, 설정 창에 서버 상태·경고·`폴더 자동 찾기`·`서버 실행` 버튼을 추가했습니다.
- 자세한 변경 사항은 `CHANGELOG_v0.7.2.md`를 참고하세요.

## v0.7.1 핵심 추가
- **마이크 입력 장치 선택**: 설정 창 **음성 호출** 탭의 드롭다운에서 `시스템 기본 사용` 또는 실제 마이크 장치를 고르고 `config/agent.json`의 `wake_word.input_device`에 저장합니다. 지정 장치가 사라지면 `[WARN]` 안내 뒤 시스템 기본 장치로 폴백합니다.
- **루프백 장치 경고**: `Playback Mix`·`Stereo Mix`·`What U Hear`·`Loopback` 같은 PC 소리 되돌림 장치를 선택하면 설정 탭·툴팁·트레이 툴팁에 경고를 표시합니다(자동 변경은 하지 않음).
- **호출어 진단**: 환경 점검에 `오디오 입력: 마이크 N개 → 사용 중: <장치명>`을 표시하고, 설정 창 **음성 호출** 탭에 실시간 입력 레벨 막대와 최근 들린 문장(마지막 3건)을 보여 줍니다.
- 자세한 변경 사항은 `CHANGELOG_v0.7.1.md`를 참고하세요.

## v0.7.0 핵심 추가
- **"아키야" 호출어**: 백그라운드에서 마이크로 호출어를 듣다가 감지하면 우측 하단 미니 팝업을 띄우고 응답 멘트를 말한 뒤 연속 질문을 받습니다(`wake_word` 설정, VAD 무음 필터, TTS 재생 중 리스너 자동 pause/resume으로 에코 방지).
- 자세한 변경 사항은 `CHANGELOG_v0.7.0.md`를 참고하세요.

## 실행 방법 3줄 요약
1. `aki-agent-0.7.3.zip`을 기존 `aki-agent` 폴더에 덮어쓰기로 풉니다(`config/agent.json`·`memory/`·`outputs/`는 유지됨). 처음이라면 `install.bat`을 실행합니다. 압축 안 `dist\`에는 `AkiAgent.exe`와 `AkiAgentLauncher.exe` 두 파일이 있습니다.
2. **바로가기를 `dist\AkiAgentLauncher.exe`로 바꿉니다**(기존 `AkiAgent.exe` 바로가기를 지우고 새로 만들거나, `AkiAgentLauncher.exe`를 직접 실행). 이제 켤 때마다 앱이 뜨기 전에 런처가 업데이트를 먼저 확인·적용합니다.
3. **`AkiAgentLauncher.exe`** 하나만 실행하면 콘솔 창 없이 트레이에 올라옵니다. (소스에서 직접 실행할 때만 `run.bat` 사용)

## v0.4.2 핵심 완료 사항
- **자동 업데이트 end-to-end 연결**: 트레이 시작 시 자동 확인 + 트레이 메뉴 **`업데이트 확인`**(수동 확인) → `QMessageBox` 확인(또는 `auto_apply: true` 자동 적용) → 스트리밍 다운로드 → **SHA-256 검증** → `.backup_prev` 백업 및 인플레이스 적용(Windows `.exe`는 `updater.bat`으로 종료·교체·재실행).
- **설정 창 업데이터 UI 추가**: JSON을 직접 열지 않고도 트레이 **설정** 창에서 `updater.enabled`, `manifest_url`, `auto_apply`를 설정할 수 있습니다. (기본값: GitHub Releases API `releases/latest` 자동 확인, `auto_apply: false` — 적용 전 Yes/No 확인)
- **GitHub Releases 자동 빌드**: `v*` 태그를 푸시하면 GitHub Actions(`.github/workflows/release-windows.yml`)가 Windows에서 단위 테스트 → `dist/AkiAgent.exe` 빌드 → `aki-agent-<버전>.zip`(+`.sha256`) 패키징 → Release에 첨부까지 자동으로 진행합니다.
- **확정 레퍼런스 음성 `assets/18_ref_cut.wav` 실제 포함**: `458,478 bytes`, 모노 `24kHz` `16-bit PCM`, `9.550초` 실파일이 기본값으로 포함되어 있습니다.
- **트레이 `설정` 찾아보기 5종**: `GPT-SoVITS 폴더`, `tts_infer.yaml`, `SoVITS (.pth)`, `GPT (.ckpt)`, `레퍼런스 음성 (.wav/.mp3)` 선택 및 재시작 없는 가중치 교체 지원.
- **폴백 원인 한국어 표시**: `edge_tts`로 폴백될 때 원인을 한국어로 요약해 트레이 툴팁·알림·대화 창에 표시합니다.

## 주요 문서
- `CHANGELOG_v0.7.3.md`, `CHANGELOG_v0.7.2.md`, `CHANGELOG_v0.7.1.md`, `CHANGELOG_v0.7.0.md`, `CHANGELOG_v0.4.2.md`, `CHANGELOG_v0.4.1.md`, `CHANGELOG_v0.4.md`, `UPGRADE_v0.3.md`
- GPT-SoVITS 한국어 패치 안내(`korean.py` · `start_api_v2.bat`): `docs/GPT_SOVITS_KOREAN_PATCH.md`
- 확정 레퍼런스 및 v3 가중치 안내: `assets/aki_ref_10s_README.md`

## 기존 안전 원칙 유지
- `video_worker.py`의 `--dim`은 반드시 `int` 타입(0~90 정수 퍼센트) 유지.
- YouTube `private` 기본값, 아동용 아님, 채널 ID `UC0ddYeG_lC9uwZ_mRhClB-g` 가드, 승인 게이트, `.gitignore` 비밀 보호 유지.
- `install.bat` · `run.bat` · `build_exe.bat` 순수 ASCII + CRLF + 끝 `pause` 유지.
