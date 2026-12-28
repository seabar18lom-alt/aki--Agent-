"""aki-agent v1.1.0 — ComfyUI 로컬 API(127.0.0.1:8188) 템플릿 실행 워커 및 원격 우체통 comfy.generate 연동.

v1.1.0:
1) `aki_agent/comfy_worker.py` 신규 추가:
   - 로컬 ComfyUI HTTP API(`http://127.0.0.1:8188`, `config/agent.json` 선택형 `comfyui` 섹션으로 변경 가능)에
     워크플로 템플릿 JSON을 로드해 지정된 안전 입력 7종(`positive`/`prompt`, `negative`, `seed`, `width`,
     `height`, `steps`, `filename_prefix`)만 깊은 복사본에 치환한다.
   - `/prompt` 제출 후 `/history/{prompt_id}` 폴링 완료 대기(기본 300초, 서버 미기동 시 한국어 안내 및
     선택형 `auto_start`), 생성 이미지를 로컬 `outputs/comfyui`에 저장하고 v0.9.1 `copy_screenshot_artifacts`
     동일 안전 한도(25MB, 허용 이미지 확장자 한정, 심볼릭 링크 탈출 차단)로 `remote_jobs_dir/results/`에 자동 복사한다.
2) 원격 우체통(`aki_agent/job_watcher.py`, `aki_agent/remote_task.py`):
   - `ALLOWED_ACTIONS`에 `"comfy.generate"` 화이트리스트 추가.
   - `results/*.json`·`results/*.md`에 `prompt_id`, 소요시간(`elapsed_sec`), 적용 파라미터, `artifacts` 링크를 기록한다.
   - 기존 `config/agent.json` 100% 보존 및 단발/멀티스텝/`agent.update` 기능 회귀 없음.
"""

__version__ = "1.1.0"
