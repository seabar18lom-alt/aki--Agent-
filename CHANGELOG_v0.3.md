# CHANGELOG — aki-agent v0.3.0 (2026-12-24)

v0.2.1 위에 목소리(GPT-SoVITS)·하이브리드 두뇌·아키 말투·안전 파일/명령 보조를 더한 기능 업데이트입니다.

## 새 파일
- `aki_agent/gpt_sovits_plugin.py` — GPT-SoVITS v5 `/tts` API 어댑터, 실패 시 edge_tts 자동 폴백
- `aki_agent/file_worker.py` — 허용 폴더 화이트리스트 파일 목록/읽기/검색/쓰기/삭제 승인
- `aki_agent/cmd_worker.py` — cwd 고정, 안전 목록 즉시 실행, 블랙리스트 차단, 승인 실행, 타임아웃/출력 제한
- `assets/aki_ref_10s.wav`, `assets/aki_ref_10s_README.md` — 아키 11.80초 레퍼런스 컷과 안내
- `workspace/README.txt`, `workspace/.gitkeep` — 기본 허용 폴더
- `tests/test_gpt_sovits_plugin.py`, `tests/test_hybrid.py`, `tests/test_file_worker.py`, `tests/test_cmd_worker.py`
- `UPGRADE_v0.3.md`

## 변경 파일
- `aki_agent/brain.py`
  - 기본 Ollama 모델 `qwen2.5:7b` 통일
  - `hybrid` 설정 기반 복합 요청 판정 후 외부 API 에스컬레이션(키·상한·실패 시 로컬 유지/폴백)
  - `contains_sensitive_data()` 민감 패턴 가드(API 키·토큰·비밀번호·주민번호/카드번호 등) → 외부 API 차단
  - `BrainReply`에 `escalated`, `routing_reason` 추가, `build_system_prompt()` 아키 대화체 개선
- `aki_agent/voice.py` — provider 해석(`gpt_sovits` 우선, 기존 `edge_tts` 설정 자동 전환), 2단계 폴백과 경고 로그
- `aki_agent/config.py` — `file_access`/`cmd_access` 속성, v0.2.1 설정 자동 이전(`migrations`), `allowed_roots`·`hybrid` 검증
- `aki_agent/approval.py` — `file_overwrite`, `file_delete`, `cmd_execute` 작업 유형 추가
- `aki_agent/cli.py` — `file`/`cmd` 서브커맨드, 메뉴 8·9번, 승인 실행 확장, 두뇌 경로 표시
- `check_env.py` — GPT-SoVITS 레퍼런스·API 서버, GEMINI_API_KEY 유무 점검 추가
- `config/agent.example.json` — Gemini OpenAI 호환 기본값, `hybrid`, `voice.gpt_sovits`, `file_access`, `cmd_access`
- `config/persona.aki.example.json` — `response_style_default`, `tone_guide_v0_3` 추가(확정 정체성 유지)
- `README.md`, `requirements.txt`, `install.bat`, `run.bat`(ASCII·CRLF 유지), `aki_agent/__init__.py` 버전 0.3.0
- `.gitignore` — `workspace/*` 제외(README·.gitkeep 유지)

## 테스트
- 기존 29개 + 신규 45개 = **74개 전부 통과**
