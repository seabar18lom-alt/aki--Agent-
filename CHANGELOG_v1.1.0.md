# aki-agent v1.1.0 변경 사항 (2026-12-28)

로컬 ComfyUI API(`http://127.0.0.1:8188`)를 원격 우체통(`comfy.generate`)으로 안전하게 실행할 수 있는 템플릿 워커를 추가했습니다.
기존 `config/agent.json`은 필수 신규 키 없이 100% 그대로 호환되며, 단발 fast path·멀티스텝 에이전트 루프·원격 업데이트(`agent.update`) 기능은 회귀 없이 유지됩니다.

## 1) ComfyUI 로컬 API 템플릿 실행 워커 (`aki_agent/comfy_worker.py`)
- **로컬 루프백 전용 API 클라이언트 (`ComfyUIWorker`)**
  - 기본 주소는 `http://127.0.0.1:8188`이며, `config/agent.json`의 선택형 `comfyui` 섹션으로 변경할 수 있습니다(보안상 `127.0.0.1` / `localhost` / `::1`만 허용).
  - 워크플로 템플릿 JSON은 `allowed_template_dirs`(기본 `workspace`, `inputs`, `templates`, `workflows`) 안의 `.json` 파일만 허용하며, `..` 상위 경로 탈출·절대 경로 외부 지정·심볼릭 링크 탈출을 차단합니다.
- **허용 입력 7종 안전 치환 (`apply_workflow_params`)**
  - 원본 템플릿 파일을 수정하지 않고 깊은 복사본에 `positive`(`prompt`), `negative`(`negative_prompt`), `seed`(`< 0`이면 랜덤 시드 생성), `width`, `height`, `steps`, `filename_prefix`만 치환합니다.
  - 명시적 `node_map` / `_aki_map`, `{{prompt}}`·`{{positive}}`·`{{negative}}`·`{{filename_prefix}}` 플레이스홀더, 그리고 `KSampler`·`CLIPTextEncode`·`EmptyLatentImage`·`SaveImage` 자동 노드 탐지를 모두 지원합니다.
- **제출 · 폴링 · 오류 안내 · 선택형 자동 실행**
  - `/prompt` 제출 후 `/history/{prompt_id}`를 완료까지 폴링합니다(기본 타임아웃 300초, 설정 또는 payload `timeout_sec`로 조정 가능).
  - ComfyUI 서버 미기동·연결 실패 시 명확한 한국어 안내(`comfy_unavailable`)를 반환하며, 선택형 `auto_start: true` + `launch_cmd`(셸 실행기 제외, `shell=False`)를 지정한 경우 자동 실행 후 재시도할 수 있습니다.
- **로컬 출력 저장 & `results/` 자동 복사**
  - `/view`로 내려받은 이미지를 로컬 `outputs/comfyui`에 저장한 뒤, v0.9.1의 `copy_screenshot_artifacts()`와 동일한 안전 한도(최대 25 MB, `.jpg/.jpeg/.png/.webp` 한정, 출력 폴더 내부·심볼릭 링크 탈출 차단)로 `remote_jobs_dir/results/`에 자동 복사하고 SHA-256을 기록합니다.

## 2) 원격 우체통 연동 (`aki_agent/job_watcher.py`, `aki_agent/remote_task.py`)
- `ALLOWED_ACTIONS`에 `"comfy.generate"` 화이트리스트를 추가했습니다.
  - 요청 예시: `{"action": "comfy.generate", "request_id": "...", "payload": {"template": "workflows/portrait.json", "prompt": "...", "negative": "...", "seed": -1, "width": 1024, "height": 1024, "steps": 24}}`
- `results/*.json` 및 `results/*.md`에 `prompt_id`, 소요시간(`elapsed_sec`), 템플릿 파일명, 적용 파라미터(`applied_params`), 그리고 복사된 이미지의 `artifacts` 마크다운 링크(`[파일명](파일명)`)를 기록합니다.
- `aki_agent/config.py`, `aki_agent/tray_app.py`, `aki_agent/cli.py`, `AkiAgent.spec`에 선택형 `comfyui` 설정 전달 및 PyInstaller 번들(`aki_agent.comfy_worker`)을 연동했습니다.

## 3) 설정 호환성 · 테스트
- `aki_agent/__init__.py` `__version__ = "1.1.0"`, `config/agent.example.json` `version: "1.1.0"` 및 선택형 `comfyui` 섹션 추가.
- 신규 테스트 `tests/test_v110_comfy_worker.py` 추가:
  - Mock ComfyUI 로컬 HTTP 서버를 이용한 템플릿 치환·`/prompt` 제출·`/history/{prompt_id}` 다회 폴링·`/view` 이미지 저장 및 `results/` 자동 복사·`results/*.json`/`.md`(`prompt_id`, 소요시간, `artifacts` 링크) 종단 검증
  - 폴링 타임아웃(`comfy_timeout`), 서버 미기동/연결 거부(`comfy_unavailable`) 한국어 안내, 선택형 `auto_start` 복구 검증
  - 허용 경로 밖 탈출(`../`, 절대경로, 심볼릭 링크), 비-JSON 템플릿, 비-루프백 URL, 비-이미지 출력 확장자 및 용량 초과 안전 차단 검증
  - 기존 `config/agent.json`(신규 `comfyui` 키 없음) 호환성 및 단발/멀티스텝/`agent.update` 비회귀 확인
- 기존 358개 테스트 포함 전원 통과 확인.
