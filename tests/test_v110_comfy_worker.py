"""aki-agent v1.2.0 테스트 — ComfyUI 로컬 API(127.0.0.1:8188) 템플릿 실행 워커 & 원격 우체통 comfy.generate.

검증 범위:
1. Mock ComfyUI 로컬 HTTP 서버로 종단 실행(템플릿 안전 치환, /prompt 제출, /history/{prompt_id} 다회 폴링,
   /view 이미지 다운로드 → outputs/comfyui 저장 및 remote_jobs_dir/results/ 자동 복사, results/*.json·.md 기록)
2. 플레이스홀더({{prompt}} 등) 및 명시 node_map 치환, 원본 템플릿 무변조 및 허용 외 노드 필드 보호
3. 폴링 타임아웃(comfy_timeout) 및 ComfyUI 서버 미기동/연결 거부(comfy_unavailable) 한국어 안내
4. 선택형 auto_start 복구 및 셸 실행기(cmd.exe/powershell.exe) 차단
5. 보안 차단: 허용 경로 밖 탈출(../, 절대 경로, 심볼릭 링크), 비-JSON 템플릿, 비-루프백 URL
6. v0.9.1 copy_screenshot_artifacts 동일 안전 한도(허용 이미지 확장자 한정, 용량 초과 차단)
7. 기존 config/agent.json(신규 comfyui 키 없음) 호환성 및 기존 액션 비회귀, v1.2.0 버전/예시/스펙/체인지로그 계약
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import aki_agent
from aki_agent.comfy_worker import (
    DEFAULT_COMFY_URL,
    ComfyConfigError,
    ComfyTemplateError,
    ComfyUIConfig,
    ComfyUIWorker,
    apply_workflow_params,
    resolve_template_path,
    validate_comfy_url,
)
from aki_agent.config import load_config
from aki_agent.job_watcher import ALLOWED_ACTIONS, JobWatcher

PKG_ROOT = Path(__file__).resolve().parent.parent

# 유효한 최소 PNG 헤더 + 데이터
SAMPLE_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _sample_comfy_workflow() -> dict[str, Any]:
    """전형적인 ComfyUI API 포맷 워크플로(Checkpoint + CLIP pos/neg + EmptyLatent + KSampler + SaveImage)."""
    return {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": 12345,
                "steps": 20,
                "cfg": 7.5,
                "sampler_name": "euler",
                "scheduler": "normal",
                "denoise": 1.0,
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["5", 0],
            },
        },
        "4": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": "anime_v1.safetensors"},
        },
        "5": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": 512, "height": 512, "batch_size": 1},
        },
        "6": {
            "class_type": "CLIPTextEncode",
            "_meta": {"title": "CLIP Text Encode (Positive)"},
            "inputs": {"text": "default positive", "clip": ["4", 1]},
        },
        "7": {
            "class_type": "CLIPTextEncode",
            "_meta": {"title": "CLIP Text Encode (Negative)"},
            "inputs": {"text": "default negative", "clip": ["4", 1]},
        },
        "9": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": "ComfyUI", "images": ["8", 0]},
        },
    }


def _unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _MockComfyServer:
    """로컬 127.0.0.1 임시 포트로 동작하는 Mock ComfyUI HTTP API 서버."""

    def __init__(
        self,
        *,
        mode: str = "normal",
        polls_before_done: int = 2,
        image_files: dict[str, bytes] | None = None,
        history_outputs: list[dict[str, str]] | None = None,
    ) -> None:
        self.mode = mode
        self.polls_before_done = polls_before_done
        self.image_files = dict(image_files or {"aki_gen_00001.png": SAMPLE_PNG_BYTES})
        self.history_outputs = list(
            history_outputs
            if history_outputs is not None
            else [{"filename": "aki_gen_00001.png", "subfolder": "", "type": "output"}]
        )
        self.submitted_prompts: list[dict[str, Any]] = []
        self.history_poll_counts: dict[str, int] = {}
        self.view_requests: list[dict[str, str]] = []
        self.prompt_counter = 0
        self._lock = threading.Lock()
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def __enter__(self) -> "_MockComfyServer":
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
                return  # 테스트 로그 노이즈 방지

            def _send_json(self, code: int, payload: Any) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception:
                    data = {}

                if parsed.path == "/prompt":
                    with parent._lock:
                        parent.prompt_counter += 1
                        pid = f"comfy-prompt-{parent.prompt_counter:03d}"
                        parent.submitted_prompts.append(data)
                    self._send_json(200, {"prompt_id": pid, "number": parent.prompt_counter, "node_errors": {}})
                    return
                self._send_json(404, {"error": "not found"})

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path == "/system_stats":
                    self._send_json(200, {"system": {"comfyui_version": "mock-1.0"}})
                    return

                if parsed.path.startswith("/history/"):
                    pid = parsed.path[len("/history/"):]
                    with parent._lock:
                        count = parent.history_poll_counts.get(pid, 0) + 1
                        parent.history_poll_counts[pid] = count
                    if parent.mode == "hang":
                        self._send_json(200, {})
                        return
                    if parent.mode == "error":
                        self._send_json(
                            200,
                            {
                                pid: {
                                    "status": {"completed": False, "status_str": "error", "messages": ["CUDA OOM"]},
                                    "outputs": {},
                                }
                            },
                        )
                        return
                    if count < parent.polls_before_done:
                        self._send_json(200, {})
                        return
                    self._send_json(
                        200,
                        {
                            pid: {
                                "status": {"completed": True, "status_str": "success"},
                                "outputs": {"9": {"images": parent.history_outputs}},
                            }
                        },
                    )
                    return

                if parsed.path == "/view":
                    qs = parse_qs(parsed.query)
                    fname = (qs.get("filename") or [""])[0]
                    sub = (qs.get("subfolder") or [""])[0]
                    ftype = (qs.get("type") or ["output"])[0]
                    with parent._lock:
                        parent.view_requests.append({"filename": fname, "subfolder": sub, "type": ftype})
                    blob = parent.image_files.get(fname)
                    if blob is None:
                        self._send_json(404, {"error": "file not found"})
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(blob)))
                    self.end_headers()
                    self.wfile.write(blob)
                    return

                self._send_json(404, {"error": "not found"})

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


class TestComfyWorkerV110(unittest.TestCase):
    def test_e2e_job_watcher_comfy_generate_with_mock_http_server(self) -> None:
        """Mock ComfyUI HTTP 서버로 템플릿 치환 → 제출/폴링 → 이미지 results/ 복사 → md/json 기록 검증."""
        self.assertIn("comfy.generate", ALLOWED_ACTIONS)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "app"
            jobs = Path(tmp) / "remote_jobs"
            wf_dir = base / "workflows"
            wf_dir.mkdir(parents=True)
            wf_path = wf_dir / "portrait.json"
            original_text = json.dumps(_sample_comfy_workflow(), ensure_ascii=False, indent=2)
            wf_path.write_text(original_text, encoding="utf-8")

            with _MockComfyServer(mode="normal", polls_before_done=2) as srv:
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(jobs)},
                    base_dir=base,
                    comfy_cfg={
                        "enabled": True,
                        "base_url": srv.base_url,
                        "poll_interval_sec": 0.05,
                        "timeout_sec": 10.0,
                    },
                )
                watcher.ensure_dirs()

                req_file = watcher.inbox_dir / "comfy_req_001.json"
                req_file.write_text(
                    json.dumps(
                        {
                            "action": "comfy.generate",
                            "request_id": "comfy-job-001",
                            "payload": {
                                "template": "workflows/portrait.json",
                                "prompt": "silver hair anime character, studio lighting",
                                "negative": "blurry, lowres, watermark",
                                "seed": -1,
                                "width": 1024,
                                "height": 1024,
                                "steps": 28,
                                "filename_prefix": "aki_portrait",
                            },
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )

                results = watcher.poll_once()
                self.assertEqual(len(results), 1)
                res = results[0]
                self.assertEqual(res.status, "done")
                self.assertEqual(res.action, "comfy.generate")

                # 1) Mock 서버 제출·폴링 확인
                self.assertEqual(len(srv.submitted_prompts), 1)
                submitted_wf = srv.submitted_prompts[0]["prompt"]
                self.assertEqual(submitted_wf["6"]["inputs"]["text"], "silver hair anime character, studio lighting")
                self.assertEqual(submitted_wf["7"]["inputs"]["text"], "blurry, lowres, watermark")
                self.assertIsInstance(submitted_wf["3"]["inputs"]["seed"], int)
                self.assertGreaterEqual(submitted_wf["3"]["inputs"]["seed"], 0)
                self.assertEqual(submitted_wf["3"]["inputs"]["steps"], 28)
                self.assertEqual(submitted_wf["5"]["inputs"]["width"], 1024)
                self.assertEqual(submitted_wf["5"]["inputs"]["height"], 1024)
                self.assertEqual(submitted_wf["9"]["inputs"]["filename_prefix"], "aki_portrait")
                # 허용 외 입력(cfg, ckpt_name 등)과 원본 템플릿 파일은 불변
                self.assertEqual(submitted_wf["3"]["inputs"]["cfg"], 7.5)
                self.assertEqual(submitted_wf["4"]["inputs"]["ckpt_name"], "anime_v1.safetensors")
                self.assertEqual(wf_path.read_text(encoding="utf-8"), original_text)

                pid = res.result["prompt_id"]
                self.assertEqual(pid, "comfy-prompt-001")
                self.assertGreaterEqual(srv.history_poll_counts.get(pid, 0), 2)

                # 2) 로컬 outputs/comfyui 저장 + remote_jobs_dir/results/ 자동 복사 및 SHA-256 일치 확인
                saved_images = res.result["saved_images"]
                self.assertEqual(len(saved_images), 1)
                local_img = Path(saved_images[0])
                self.assertTrue(local_img.is_file())
                self.assertEqual(local_img.read_bytes(), SAMPLE_PNG_BYTES)

                artifacts = res.result["artifacts"]
                self.assertEqual(len(artifacts), 1)
                art = artifacts[0]
                self.assertEqual(art["kind"], "image")
                self.assertEqual(art["sha256"], hashlib.sha256(SAMPLE_PNG_BYTES).hexdigest())
                copied_file = watcher.results_dir / art["name"]
                self.assertTrue(copied_file.is_file())
                self.assertEqual(copied_file.read_bytes(), SAMPLE_PNG_BYTES)

                # 3) results/*.json 및 results/*.md에 prompt_id, 소요시간, artifacts 링크 기록 확인
                result_json = Path(res.result["result_json"])
                result_md = Path(res.result["result_md"])
                self.assertTrue(result_json.is_file())
                self.assertTrue(result_md.is_file())

                doc = json.loads(result_json.read_text(encoding="utf-8"))
                self.assertEqual(doc["action"], "comfy.generate")
                self.assertEqual(doc["status"], "ok")
                self.assertEqual(doc["prompt_id"], pid)
                self.assertIsInstance(doc["elapsed_sec"], (int, float))
                self.assertEqual(doc["template"], "portrait.json")
                self.assertEqual(len(doc["artifacts"]), 1)

                md_text = result_md.read_text(encoding="utf-8")
                self.assertIn(pid, md_text)
                self.assertIn("소요 시간", md_text)
                self.assertIn(f"[{art['name']}]({art['path']})", md_text)

                # 4) done/ 기록 존재 확인
                self.assertTrue(any(watcher.done_dir.glob("*.json")))

    def test_placeholder_and_explicit_node_map_protection(self) -> None:
        """플레이스홀더({{prompt}})와 node_map 치환이 동작하되, 허용 외 필드(ckpt_name 등)는 치환되지 않는다."""
        wf = {
            "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "safe.safetensors"}},
            "10": {"class_type": "CustomTextNode", "inputs": {"text": "masterpiece, {{prompt}}"}},
            "11": {"class_type": "CustomNegNode", "inputs": {"text": "{{negative}}"}},
            "12": {"class_type": "SaveImage", "inputs": {"filename_prefix": "{{filename_prefix}}_v1"}},
        }
        patched, applied = apply_workflow_params(
            wf,
            {
                "prompt": "cyberpunk skyline",
                "negative": "ugly",
                "filename_prefix": "../../evil/prefix",
            },
            node_map={
                "ckpt_name": ["4", "ckpt_name"],  # 허용 목록 외 역할 -> 무시되어야 함
                "positive": ["4", "ckpt_name"],  # 허용 목록 외 필드명 -> 무시되어야 함
            },
        )
        self.assertEqual(patched["10"]["inputs"]["text"], "masterpiece, cyberpunk skyline")
        self.assertEqual(patched["11"]["inputs"]["text"], "ugly")
        # filename_prefix는 경로 구분자/상위 이동이 제거된 안전 접두사여야 함
        self.assertNotIn("..", patched["12"]["inputs"]["filename_prefix"])
        self.assertNotIn("/", patched["12"]["inputs"]["filename_prefix"])
        self.assertEqual(patched["4"]["inputs"]["ckpt_name"], "safe.safetensors")
        self.assertEqual(applied["positive"], "cyberpunk skyline")
        self.assertEqual(applied["negative"], "ugly")

    def test_poll_timeout_returns_korean_error_and_failed_result(self) -> None:
        """/history/{prompt_id}가 제한 시간 내 완료되지 않으면 comfy_timeout 오류와 한국어 안내를 기록한다."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "app"
            jobs = Path(tmp) / "remote_jobs"
            wf_dir = base / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "slow.json").write_text(json.dumps(_sample_comfy_workflow()), encoding="utf-8")

            with _MockComfyServer(mode="hang") as srv:
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(jobs)},
                    base_dir=base,
                    comfy_cfg={
                        "enabled": True,
                        "base_url": srv.base_url,
                        "poll_interval_sec": 0.05,
                        "timeout_sec": 0.25,
                    },
                )
                res = watcher.execute_job_dict(
                    {
                        "action": "comfy.generate",
                        "request_id": "comfy-timeout-001",
                        "payload": {"template": "workflows/slow.json", "prompt": "test timeout"},
                    }
                )
                self.assertEqual(res.status, "failed")
                self.assertEqual(res.error_code, "comfy_timeout")
                self.assertIn("타임아웃", res.error)
                self.assertTrue(Path(res.result["result_md"]).is_file())
                md = Path(res.result["result_md"]).read_text(encoding="utf-8")
                self.assertIn("타임아웃", md)
                self.assertTrue(any(watcher.failed_dir.glob("*.json")))

    def test_server_down_returns_korean_guidance(self) -> None:
        """ComfyUI 서버 미기동/연결 거부 시 명확한 한국어 안내(comfy_unavailable)를 반환한다."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "app"
            jobs = Path(tmp) / "remote_jobs"
            wf_dir = base / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "basic.json").write_text(json.dumps(_sample_comfy_workflow()), encoding="utf-8")

            dead_port = _unused_loopback_port()
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs)},
                base_dir=base,
                comfy_cfg={
                    "enabled": True,
                    "base_url": f"http://127.0.0.1:{dead_port}",
                    "request_timeout_sec": 2.0,
                    "auto_start": False,
                },
            )
            res = watcher.execute_job_dict(
                {
                    "action": "comfy.generate",
                    "request_id": "comfy-down-001",
                    "payload": {"template": "workflows/basic.json", "prompt": "cat"},
                }
            )
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "comfy_unavailable")
            self.assertIn("ComfyUI", res.error)
            self.assertIn("실행", res.error)
            self.assertTrue(Path(res.result["result_json"]).is_file())
            self.assertTrue(Path(res.result["result_md"]).is_file())

    def test_optional_auto_start_recovery_and_shell_block(self) -> None:
        """auto_start=True 선택형 자동 실행 복구 및 셸 실행기(cmd.exe/powershell.exe) 차단을 검증한다."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "app"
            wf_dir = base / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "basic.json").write_text(json.dumps(_sample_comfy_workflow()), encoding="utf-8")

            started = {"alive": False, "launched": []}

            class _Resp:
                def __init__(self, code: int, body: Any = None, content: bytes = b"") -> None:
                    self.status_code = code
                    self._body = body
                    self.content = content

                def json(self) -> Any:
                    return self._body

            def fake_get(url: str, timeout: float = 5.0, **kw: Any) -> _Resp:
                if url.endswith("/system_stats"):
                    if not started["alive"]:
                        raise ConnectionError("refused")
                    return _Resp(200, {"ok": True})
                if "/history/" in url:
                    return _Resp(
                        200,
                        {
                            "auto-1": {
                                "status": {"completed": True, "status_str": "success"},
                                "outputs": {"9": {"images": [{"filename": "ok.png", "subfolder": "", "type": "output"}]}},
                            }
                        },
                    )
                if "/view?" in url:
                    return _Resp(200, content=SAMPLE_PNG_BYTES)
                return _Resp(404, {})

            def fake_post(url: str, json: Any = None, timeout: float = 5.0, **kw: Any) -> _Resp:  # noqa: A002
                if not started["alive"]:
                    raise ConnectionError("refused")
                return _Resp(200, {"prompt_id": "auto-1"})

            def fake_launch(argv: list[str]) -> None:
                started["launched"].append(argv)
                started["alive"] = True

            worker = ComfyUIWorker(
                {
                    "enabled": True,
                    "base_url": DEFAULT_COMFY_URL,
                    "auto_start": True,
                    "launch_cmd": ["python.exe", "main.py"],
                    "poll_interval_sec": 0.05,
                },
                base_dir=base,
                http_get=fake_get,
                http_post=fake_post,
                sleep_fn=lambda _s: None,
                launcher=fake_launch,
            )
            out = worker.generate({"template": "workflows/basic.json", "prompt": "sunrise"}, request_id="auto-req")
            self.assertEqual(out["status"], "ok")
            self.assertEqual(started["launched"], [["python.exe", "main.py"]])

            # 셸 실행기는 차단되어야 함
            started["alive"] = False
            bad_worker = ComfyUIWorker(
                {
                    "enabled": True,
                    "base_url": DEFAULT_COMFY_URL,
                    "auto_start": True,
                    "launch_cmd": ["powershell.exe", "-Command", "Start-Process comfy"],
                },
                base_dir=base,
                http_get=fake_get,
                http_post=fake_post,
                sleep_fn=lambda _s: None,
                launcher=fake_launch,
            )
            bad_out = bad_worker.generate({"template": "workflows/basic.json", "prompt": "sunrise"}, request_id="bad-auto")
            self.assertEqual(bad_out["status"], "failed")
            self.assertEqual(bad_out["error_code"], "comfy_launch_blocked")

    def test_template_path_escape_and_non_loopback_blocked(self) -> None:
        """허용 경로 밖 탈출(../, 절대 경로, 심볼릭 링크), 비-JSON, 비-루프백 URL을 서버 호출 전 차단한다."""
        # 1) 비-루프백 URL 거부
        with self.assertRaises(ComfyConfigError) as ctx:
            validate_comfy_url("http://example.com:8188")
        self.assertEqual(ctx.exception.error_code, "comfy_untrusted_url")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "app"
            jobs = Path(tmp) / "remote_jobs"
            wf_dir = base / "workflows"
            wf_dir.mkdir(parents=True)
            outside = Path(tmp) / "outside_secret.json"
            outside.write_text(json.dumps(_sample_comfy_workflow()), encoding="utf-8")
            (wf_dir / "not_json.txt").write_text("hello", encoding="utf-8")

            # 2) 상대 경로 탈출(../)
            with self.assertRaises(ComfyTemplateError) as ctx_rel:
                resolve_template_path("../outside_secret.json", base_dir=base)
            self.assertEqual(ctx_rel.exception.error_code, "template_path_forbidden")

            # 3) 절대 경로 외부 지정
            with self.assertRaises(ComfyTemplateError) as ctx_abs:
                resolve_template_path(str(outside), base_dir=base)
            self.assertEqual(ctx_abs.exception.error_code, "template_path_forbidden")

            # 4) 비-JSON 확장자 차단
            with self.assertRaises(ComfyTemplateError) as ctx_ext:
                resolve_template_path("workflows/not_json.txt", base_dir=base)
            self.assertEqual(ctx_ext.exception.error_code, "template_invalid_extension")

            # 5) 심볼릭 링크 외부 탈출 차단 (OS가 symlink 생성을 허용할 때)
            symlink_path = wf_dir / "escape_link.json"
            symlink_created = False
            try:
                os.symlink(str(outside), str(symlink_path))
                symlink_created = True
            except OSError:
                symlink_created = False
            if symlink_created:
                with self.assertRaises(ComfyTemplateError) as ctx_sym:
                    resolve_template_path("workflows/escape_link.json", base_dir=base)
                self.assertEqual(ctx_sym.exception.error_code, "template_path_forbidden")

            # 6) JobWatcher 경유 시 서버에 단 1건의 HTTP 요청도 가지 않음
            with _MockComfyServer(mode="normal") as srv:
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(jobs)},
                    base_dir=base,
                    comfy_cfg={"enabled": True, "base_url": srv.base_url},
                )
                res = watcher.execute_job_dict(
                    {
                        "action": "comfy.generate",
                        "request_id": "comfy-escape-001",
                        "payload": {"template": "../outside_secret.json", "prompt": "hack"},
                    }
                )
                self.assertEqual(res.status, "failed")
                self.assertEqual(res.error_code, "template_path_forbidden")
                self.assertEqual(len(srv.submitted_prompts), 0)

    def test_artifact_safety_limits_extension_and_size(self) -> None:
        """허용 외 확장자(.exe) 및 최대 크기 초과 이미지는 차단하고 정상 이미지만 results/에 복사한다."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "app"
            jobs = Path(tmp) / "remote_jobs"
            wf_dir = base / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "safe.json").write_text(json.dumps(_sample_comfy_workflow()), encoding="utf-8")

            huge_png = SAMPLE_PNG_BYTES + (b"\x00" * 2048)
            with _MockComfyServer(
                mode="normal",
                polls_before_done=1,
                image_files={
                    "malware.exe": b"MZ...",
                    "too_big.png": huge_png,
                    "ok_small.png": SAMPLE_PNG_BYTES,
                },
                history_outputs=[
                    {"filename": "malware.exe", "subfolder": "", "type": "output"},
                    {"filename": "too_big.png", "subfolder": "", "type": "output"},
                    {"filename": "ok_small.png", "subfolder": "", "type": "output"},
                ],
            ) as srv:
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(jobs)},
                    base_dir=base,
                    comfy_cfg={
                        "enabled": True,
                        "base_url": srv.base_url,
                        "poll_interval_sec": 0.05,
                        "max_artifact_bytes": 512,
                    },
                )
                res = watcher.execute_job_dict(
                    {
                        "action": "comfy.generate",
                        "request_id": "comfy-limits-001",
                        "payload": {"template": "workflows/safe.json", "prompt": "safe image"},
                    }
                )
                self.assertEqual(res.status, "done")
                self.assertEqual(len(res.result["artifacts"]), 1)
                self.assertIn("ok_small", res.result["artifacts"][0]["name"])
                warnings = res.result["artifact_warnings"]
                self.assertGreaterEqual(len(warnings), 2)
                self.assertTrue(any("확장자" in w for w in warnings))
                self.assertTrue(any("너무 커서" in w for w in warnings))

    def test_legacy_config_compatibility_and_no_regression(self) -> None:
        """기존 config/agent.json(신규 comfyui 키 없음) 100% 호환 및 기존 액션 비회귀 확인."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "agent.json"
            cfg_path.write_text(
                json.dumps({"agent_name": "aki-agent", "version": "0.9.1"}, ensure_ascii=False),
                encoding="utf-8",
            )
            cfg = load_config(cfg_path)
            self.assertEqual(cfg.comfyui, {})

            default_comfy = ComfyUIConfig.from_dict(cfg.comfyui)
            self.assertEqual(default_comfy.base_url, "http://127.0.0.1:8188")
            self.assertEqual(default_comfy.timeout_sec, 300.0)
            self.assertFalse(default_comfy.auto_start)

            # 기존 system.status 액션 비회귀
            watcher = JobWatcher({"enabled": True, "remote_jobs_dir": str(Path(tmp) / "jobs")}, base_dir=Path(tmp))
            res = watcher.execute_job_dict({"action": "system.status", "request_id": "legacy-status-1", "payload": {}})
            self.assertEqual(res.status, "done")
            self.assertEqual(res.result["version"], "1.15.2")

    def test_v110_version_example_spec_changelog_contract(self) -> None:
        """__version__, config/agent.example.json, AkiAgent.spec, CHANGELOG_v1.3.0.md 계약을 검증한다."""
        self.assertEqual(aki_agent.__version__, "1.15.2")
        example = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["version"], "1.15.2")
        self.assertIn("comfyui", example)
        self.assertEqual(example["comfyui"]["base_url"], "http://127.0.0.1:8188")
        self.assertEqual(example["comfyui"]["timeout_sec"], 300)
        self.assertFalse(example["comfyui"]["auto_start"])

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn("aki_agent.comfy_worker", spec_text)
        self.assertTrue((PKG_ROOT / "CHANGELOG_v1.3.0.md").is_file())


if __name__ == "__main__":
    unittest.main()
