# aki-agent v0.8.0 변경 사항 (2026-12-28)

하연님 요청 3가지를 한 버전으로 묶었습니다: ① Windows Skydive(PC 제어) 연결, ② 작업·업데이트 진행률 시각 표시, ③ 업데이트 시 앱이 스스로 종료하고 임시 업데이터가 자동 교체·재실행.

## 1) Windows Skydive 로컬 MCP PC 제어 (`aki_agent/skydive.py`)
- **엔드포인트 고정**: `http://127.0.0.1:8766/mcp`(로컬만 허용 — 외부 주소·다른 포트·https 설정은 거부).
- **토큰 보호**: `%LOCALAPPDATA%\GUI-Owl-MCP\hermes-token.txt`를 요청할 때마다 런타임에만 읽고, 로그·결과·에러 메시지·커밋 어디에도 토큰 값을 남기지 않습니다(에러 메시지에서도 `***`로 가림).
- **지원 도구 6종**: `AX`, `system_info`, `screenshot`, `mouse`, `keyboard`, `dom` (JSON-RPC 2.0 `initialize`/`tools/list`/`tools/call`, 프로토콜 `2025-06-18`).
- **조작 전 스크린샷 규칙**: `mouse`/`keyboard` 호출 전에 같은 모니터의 `screenshot` 프레임을 자동 확보(최신 프레임이 30초 이내면 재사용, 새 창(Win+R 실행 창 등) 뒤에는 다시 캡처). 좌표는 기본적으로 스크린샷 이미지 좌표로 보고 `scale_x`·`scale_y`를 곱해 반올림(원본 픽셀은 `native_coords=True`).
- **일시 오류 재시도**: JSON-RPC `-32000`(`Desktop busy or stopped`)·`-32001`이면 1초 대기 후 최대 3번 재시도, 계속 바쁘면 "스카이다이브가 바빠서 잠시 응답하지 않았어요" 안내.
- **서버 꺼짐 대응**: 연결 거부 시 크래시 없이 "스카이다이브가 켜져 있지 않아요. Skydive 앱을 실행하거나 설정에서 '로그인 시 자동 시작'을 켜 주세요." 반환.
- **이미지 처리**: 스크린샷 JPEG는 `outputs/skydive/skydive_m<모니터>_<시각>.jpg`로 저장하고, LLM·대화에는 **메타텍스트**(모니터·원본/이미지 해상도·좌표 배율·포커스·저장 경로)만 전달합니다. base64 이미지는 프롬프트에 넣지 않습니다.
- **아키 연결**: `brain.py`의 `chat()`이 PC 조작 의도를 먼저 감지해 `SkydiveBridge.handle_text()`로 넘깁니다(호출어 팝업 `wake_chat_text`·채팅 창·폰 리모컨 `/api/chat` 모두 같은 Brain 경로). `cli.py`에 `skydive` 하위 명령(`status`/`screenshot`/`apps`/`system-info`/`request`/`click`/`type`/`open`) 추가.
  - 말하면 알아듣는 예: "화면 보여줘"(스크린샷), "열려 있는 창 목록 보여줘", "PC 사양 알려줘", "메모장 열어줘", "유튜브 열어줘", "https://naver.com 열어줘", "PC에서 강아지 검색해줘", `"이 문장" 입력해줘`, "320, 200 클릭해줘".
- **권한**:
  - 읽기(`AX`/`system_info`/`screenshot`/`dom`)는 승인 없이 실행.
  - 조작(`mouse`/`keyboard`)은 하연님이 2026-12-28 "어차피 그거 시킬 때는 그럴 목적으로 시키는 거니까"라고 승인한 **직접 UI 조작 모드**(`skydive.approval_mode: "direct"`, 기본)로 동작합니다.
  - `"approval"`로 바꾸면 모든 조작이 `approval.py` 승인 큐(`skydive_control`)를 거치며, `run.bat approvals approve <ID> --execute`로 실행합니다.
  - direct 모드에서도 결제·송금·비밀번호·로그인·삭제·구매 같은 민감 키워드가 들어간 조작은 승인 큐로 보냅니다.
- 설정 예시(`config/agent.example.json`)에 `skydive` 섹션 추가.

## 2) 실제 측정 기반 진행률 표시 (`aki_agent/progress.py`)
- **지어내는 퍼센트 없음**: 퍼센트는 실제 바이트(다운로드 받은 바이트 ÷ HTTP `Content-Length`)에서만 계산합니다(`compute_percent`: 0 나눗셈·비정상 값 → 퍼센트 없음, 음수 0 클램프, 초과 100 클램프, 완료 전 100% 방지를 위해 내림). 바이트를 모르면 "단계 2/4" 같은 단계 표시만 하고 막대는 불확정(진행 중)으로 보여 줍니다.
- **표시 위치**:
  - 트레이 아이콘: 작업 중이면 주황 링이 둘러진 아이콘으로 바뀝니다.
  - 트레이 툴팁: `⏳ 작업 중 42% — 다운로드 (12초)` / `⏳ 작업 중 단계 2/4 — 모델·가중치 로딩 대기` (작업 중일 때만).
  - 미니 진행 카드(호출 팝업과 같은 다크 글래스 스타일): 제목·진행 막대·퍼센트·단계·경과 시간. 끝나면 성공/실패 문구를 3초 보여 주고 자동으로 숨김.
  - 호출 팝업 상태 영역: 팝업이 떠 있는 동안에도 진행 문구·막대가 보입니다.
- **3분 이상** 걸리면 "오래 걸리고 있어요..." 문구를 붙입니다.
- **실제 연결된 작업**: 업데이트 zip 다운로드(바이트), 업데이트 단계(다운로드→압축 검증·해제→업데이트 예약), GPT-SoVITS 서버 기동(프로세스 시작→모델·가중치 로딩 대기), GPT-SoVITS 음성 합성(음성 생성→재생 준비), Skydive PC 조작(화면 준비→조작 실행).
- **끄기 옵션**: 설정 → 자동 업데이트 탭의 `작업 진행률 표시` 체크박스(`progress.enabled`, 기본 켜짐).

## 3) 자동 업데이트 핸드오버 — 영구 런처 보존 (`updater.py` + `aki_bootstrap.py` + `tray_app.py`)
- 앱에서 업데이트를 적용하면:
  1. `.update_staging`에 다운로드·SHA-256 검증·압축 해제 후 `.update_pending.json` 예약(진행률 표시).
  2. `.update_staging`의 새 버전에 들어 있는 `dist\AkiAgentLauncher.exe`(새 플래그 지원)를 우선 소스로, 없으면 설치 폴더의 런처를 `%TEMP%\aki_updater_<pid>_<시각>\AkiAgentUpdater.exe`로 **복사**해 `--apply-pending-and-relaunch <app_dir> --wait-pid <pid>` 인자로 detached 실행(`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`). → 기존 설치 런처가 v0.7.3처럼 새 플래그를 모르거나 파일이 사라졌어도 v0.7.3 → v0.8.0 자동 업데이트가 동작합니다.
  3. 본 앱은 "앱을 종료하고 업데이트합니다. 자동으로 다시 켜집니다."를 띄우고 1.8초 뒤 정상 종료.
  4. 임시 업데이터가 본 앱 PID 종료를 최대 30초 대기 → `.update_staging`을 설치 폴더에 안전 교체(실패 시 백업 롤백, 파일 잠금 재시도) → `dist\AkiAgentLauncher.exe`는 **삭제·이동·교체하지 않고 그대로 둠** → `dist\AkiAgent.exe`를 새 버전으로 자동 재실행.
  5. 적용에 실패하면 원래 버전으로 롤백하고 `.update_last_error.json`을 남겨 다음 앱 시작 때 트레이 알림으로 알립니다. 손상된 예약본은 정리합니다.
- PID가 30초 안에 끝나지 않으면 덮어쓰지 않고 적용을 미루고(예약본 유지) 안내를 남깁니다.
- 임시 업데이터 사본을 못 만들거나 실행하지 못하면 앱은 종료하지 않고 안내합니다(예약본은 남아 다음 런처 실행 때 적용).
- 수동 실행 경로(`AkiAgentLauncher.exe`를 직접 켜면 pending 확인·적용)는 그대로 유지합니다. 런처 자기 교체(`--self-replace`)는 사본을 만들어 `os.replace`하는 방식으로 바꿔 교체 도중 런처 파일이 사라지는 순간이 없게 했습니다.
- 참고: v0.7.3에서 런처 파일이 사라진 정확한 원인(Windows Defender PyInstaller 오진 격리 가능성 등)은 이 빌드 환경에서 PC 이벤트 로그를 볼 수 없어 확정하지 못했습니다. 설치 폴더를 Defender 제외 폴더로 두는 것을 함께 권합니다.

## 테스트
- 기존 218개 + 신규 60개 = **278개 통과** (이 빌드 환경에서 Qt offscreen UI 테스트는 시스템 라이브러리 부재로 4건 건너뜀; Windows CI에서는 PySide6 설치 후 실행).
- 신규: `tests/test_v080_skydive.py`(mock MCP 서버 + 실제 127.0.0.1:8766 HTTP 왕복), `tests/test_v080_progress.py`, `tests/test_v080_update_handover.py`.

## 알려진 한계 (실기 확인 필요)
- 실제 Windows 데스크톱의 Skydive v0.2.3과의 라이브 UI 조작(실제 마우스·키보드·화면)은 이 리눅스 빌드 환경에서 확인할 수 없어 mock MCP 서버로만 검증했습니다. 첫 실기 확인: `skydive status` → `skydive screenshot` → "메모장 열어줘".
- Ollama 등 이미지 입력이 안 되는 로컬 LLM에는 스크린샷을 직접 이해시키지 않고 메타텍스트(경로·해상도·배율)만 전달합니다. 화면 내용 해석은 `AX`(접근성 텍스트)·`dom`(브라우저 확장) 중심으로 동작합니다.
- 자동 업데이트 핸드오버의 실제 Windows 프로세스 종료·잠금·재실행은 모의 PID/파일 잠금 없음 환경에서만 검증했습니다. 실기 1회 업데이트 확인이 필요합니다.
