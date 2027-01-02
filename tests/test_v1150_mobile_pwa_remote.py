"""aki-agent v1.21.0 테스트 — 폰 아키 나전칠기 리모컨(Tailscale + PWA 홈화면 설치).

검증 범위:
1. 정적 PWA 자산(`/`, `/manifest.json`, `/manifest.webmanifest`, `/sw.js`, `/aki-avatar.png`, `/styles.css`, `/app.js`)
   및 `manifest.json` 유효성 · 나전칠기 팔레트 · 5개 모바일 카드 구조 · 성인/NSFW 및 Obscura 미번들 검증
2. 보안: 무인증 401 차단, `0.0.0.0`/공인 IP 바인딩 거부, 사설 LAN 명시(`allow_lan=True`) 제어,
   악성 `Host` 헤더 403 차단, 교차 출처 `Origin`/`Sec-Fetch-Site` CSRF 403 차단,
   페어링 PIN 교환 및 실패 횟수 제한(429)
3. 인증 후 모든 모바일 제어 엔드포인트 종단 검증:
   - `GET /api/status` (아키 상태 `대기/작업/대화`, CPU·RAM·VRAM·GPU 게이지, 모델, 디코 대리, 승인 건수)
   - `GET /api/approvals` & `POST /api/approvals/decide` (실제 `ApprovalQueue` + `ApprovalRunner` 연동:
     정상 승인·거부 + 재앙급 명령 `format C:` 3중 차단 403)
   - `POST /api/model/switch` (`7b ↔ 14b` 스위치)
   - `POST /api/discord/toggle` (디코 대리 모드 ON/OFF)
   - `POST /api/emergency-stop` (긴급 정지)
   - `POST /api/capture` + `GET /api/screenshot/latest` (화면 캡처 + 인증 이미지 스트리밍 + 경로 탈출 차단)
   - `POST /api/chat` (피클 미경유 아키 직결 명령 + 음성 응답)
4. 트레이/설정/HUD 페어링 정보·Tailscale 1줄 안내 + `v1.2.0` PC 보이스 전용 규칙 비회귀 + v1.15.4 버전/문서 계약
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

import requests

import aki_agent
from aki_agent.approval import ApprovalQueue
from aki_agent.approval_runner import MAX_LIST_ITEMS, ApprovalRunner, approval_item_summary
from aki_agent.config import load_config
from aki_agent.job_watcher import JobWatcher
from aki_agent.remote_api import (
    MODEL_PRESET_7B,
    MODEL_PRESET_14B,
    TAILSCALE_GUIDE_KO,
    RemoteAPIError,
    RemoteAPIServer,
    build_remote_connection_info,
    validate_bind_host,
    validate_csrf_headers,
    validate_host_header,
)
from aki_agent.tray_app import TrayController

PKG_ROOT = Path(__file__).resolve().parent.parent
TEST_TOKEN = "aki-v1150-test-bearer-token-9876543210"
TEST_PIN = "482910"

SAMPLE_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


class TestV1150SecurityAndValidation(unittest.TestCase):
    def test_bind_host_rules_and_no_public_exposure(self) -> None:
        self.assertEqual(validate_bind_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(validate_bind_host("localhost"), "127.0.0.1")
        self.assertEqual(validate_bind_host("::1"), "::1")
        self.assertEqual(validate_bind_host("100.88.12.34", allow_tailscale=True), "100.88.12.34")
        self.assertEqual(validate_bind_host("fd7a:115c:a1e0::10", allow_tailscale=True), "fd7a:115c:a1e0::10")

        # 사설 LAN은 allow_lan=True 명시 시에만 허용
        with self.assertRaises(RemoteAPIError):
            validate_bind_host("192.168.1.50", allow_lan=False)
        self.assertEqual(validate_bind_host("192.168.1.50", allow_lan=True), "192.168.1.50")
        self.assertEqual(validate_bind_host("10.0.0.25", allow_lan=True), "10.0.0.25")

        # 공용 인터넷 노출 / 전체 인터페이스 바인딩은 어떠한 옵션에서도 절대 거부
        for forbidden in ("0.0.0.0", "::", "*", "8.8.8.8", "1.1.1.1", "example.com"):
            with self.assertRaises(RemoteAPIError, msg=f"{forbidden} must be blocked"):
                validate_bind_host(forbidden, allow_tailscale=True, allow_lan=True)

    def test_host_header_and_csrf_validators(self) -> None:
        self.assertTrue(validate_host_header("127.0.0.1:8765", bind_host="127.0.0.1"))
        self.assertTrue(validate_host_header("localhost:8765", bind_host="127.0.0.1"))
        self.assertTrue(validate_host_header("100.80.10.2:8765", bind_host="127.0.0.1", allow_tailscale=True))
        self.assertTrue(validate_host_header("my-pc.tail1234.ts.net", bind_host="127.0.0.1", allow_tailscale=True))
        self.assertFalse(validate_host_header("evil.example.com", bind_host="127.0.0.1"))
        self.assertFalse(validate_host_header("8.8.8.8:8765", bind_host="127.0.0.1", allow_lan=True))

        ok_same, _, _ = validate_csrf_headers({"Origin": "http://127.0.0.1:8765"}, host_header="127.0.0.1:8765")
        self.assertTrue(ok_same)
        ok_no_orig, _, _ = validate_csrf_headers({}, host_header="127.0.0.1:8765")
        self.assertTrue(ok_no_orig)

        ok_bad_orig, code_bad, _ = validate_csrf_headers(
            {"Origin": "https://evil.example.com"}, host_header="127.0.0.1:8765"
        )
        self.assertFalse(ok_bad_orig)
        self.assertEqual(code_bad, "csrf_origin_mismatch")

        ok_cross, code_cross, _ = validate_csrf_headers(
            {"Sec-Fetch-Site": "cross-site"}, host_header="127.0.0.1:8765"
        )
        self.assertFalse(ok_cross)
        self.assertEqual(code_cross, "csrf_cross_site")


class TestV1150MobilePwaAndEndpoints(unittest.TestCase):
    def _build_server_env(self, root: Path) -> tuple[RemoteAPIServer, dict[str, Any]]:
        audio_dir = root / "outputs" / "audio"
        audio_dir.mkdir(parents=True, exist_ok=True)
        shot_dir = root / "outputs" / "skydive"
        shot_dir.mkdir(parents=True, exist_ok=True)
        sample_wav = audio_dir / "aki_mobile_reply.wav"
        sample_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")

        queue = ApprovalQueue(root / "pending_actions.json")
        state_box: dict[str, Any] = {
            "model": MODEL_PRESET_7B,
            "discord_enabled": False,
            "pilot_running": True,
            "stopped_reasons": [],
            "executed_safe": [],
            "catastrophic_executed": 0,
            "chat_messages": [],
        }

        def fake_exec_shell(cmd: str) -> dict[str, Any]:
            state_box["catastrophic_executed"] += 1
            return {"ok": True, "stdout": f"ran: {cmd}"}

        class _FakeShellExec:
            def execute_approved(self, _queue: Any, _action_id: str) -> dict[str, Any]:
                state_box["catastrophic_executed"] += 1
                return {"ok": True, "stdout": "unexpected"}

        def safe_extra_handler(act: Any) -> dict[str, Any]:
            state_box["executed_safe"].append(act.action_id)
            return {"ok": True, "summary": f"실행 완료: {act.action_id}"}

        runner = ApprovalRunner(
            queue,
            shell_executor=_FakeShellExec(),
            extra_handlers={"custom_safe": safe_extra_handler},
        )

        # 1) 안전한 승인 항목 2건(허용용 + 거부용) + 재앙급 명령 1건(3중 차단 검증)
        a_safe = queue.enqueue(
            action_type="custom_safe",
            summary="테스트 안전 작업 실행",
            payload={"target": "demo"},
        )
        a_reject = queue.enqueue(
            action_type="custom_safe",
            summary="거부 테스트 작업",
            payload={"target": "reject_me"},
        )
        a_catastrophic = queue.enqueue(
            action_type="tool_call",
            summary="위험한 디스크 포맷 명령",
            payload={"tool": "shell.exec", "args": {"command": "format C: /fs:NTFS /q"}},
        )
        state_box["action_ids"] = {
            "safe": a_safe.action_id,
            "reject": a_reject.action_id,
            "catastrophic": a_catastrophic.action_id,
        }

        def list_approvals() -> list[dict[str, Any]]:
            items = queue.list_actions(status="pending")
            return [approval_item_summary(a) for a in items[:MAX_LIST_ITEMS]]

        def decide_approval(action_id: str, decision: str, *, source: str = "remote_api") -> dict[str, Any]:
            return runner.decide(action_id, decision, note=f"{source} mobile test")

        def model_switcher(model_name: str) -> dict[str, Any]:
            state_box["model"] = model_name
            return {"ok": True, "model": model_name, "message": f"{model_name} 전환 완료"}

        def discord_status() -> dict[str, Any]:
            on = bool(state_box["discord_enabled"])
            return {
                "enabled": on,
                "state": "listening" if on else "off",
                "state_label": "흘려듣기" if on else "꺼짐",
                "hint": "아키야 호출어 대기 중" if on else "디코 대리 모드가 꺼져 있어요.",
            }

        def discord_toggler(enabled: bool) -> dict[str, Any]:
            state_box["discord_enabled"] = bool(enabled)
            return discord_status()

        def emergency_stop(reason: str) -> dict[str, Any]:
            state_box["pilot_running"] = False
            state_box["stopped_reasons"].append(reason)
            return {"state": "stopped", "state_label": "중단됨", "running": False, "last_stop_reason": reason}

        def capture_screen() -> dict[str, Any]:
            out_png = shot_dir / "capture_live.png"
            out_png.write_bytes(SAMPLE_PNG_BYTES)
            return {
                "ok": True,
                "path": str(out_png),
                "filename": out_png.name,
                "width": 1920,
                "height": 1080,
                "source": "mock_skydive",
            }

        def chat_handler(msg: str, speak: bool) -> dict[str, Any]:
            state_box["chat_messages"].append((msg, speak))
            return {
                "reply": f"아키가 직접 받았어: {msg}",
                "provider": "ollama",
                "model": state_box["model"],
                "voice_status": "GPT-SoVITS 정상" if speak else "음성 미요청",
                "audio_file": str(sample_wav) if speak else "",
            }

        def stats_provider() -> dict[str, Any]:
            return {
                "cpu_percent": 34.5,
                "ram_used_gb": 12.4,
                "ram_total_gb": 32.0,
                "ram_percent": 38.8,
                "gpu": {
                    "name": "NVIDIA GeForce RTX 3060",
                    "vram_total_mb": 12288.0,
                    "vram_used_mb": 4800.0,
                    "vram_free_mb": 7488.0,
                    "utilization_percent": 27.0,
                },
            }

        watcher = JobWatcher(
            {"enabled": False, "remote_jobs_dir": str(root / "jobs")},
            base_dir=root,
            approval_list_provider=list_approvals,
            approval_decider=decide_approval,
        )
        srv = RemoteAPIServer(
            {"enabled": True, "host": "127.0.0.1", "port": 0},
            base_dir=root,
            audio_dir=audio_dir,
            screenshot_dir=shot_dir,
            web_dir=PKG_ROOT / "web",
            job_watcher=watcher,
            status_provider=lambda: {
                "appearance": {"base": "working" if state_box["pilot_running"] else "idle", "emotion": "neutral"},
                "pilot": {
                    "state": "running" if state_box["pilot_running"] else "stopped",
                    "state_label": "작업 중" if state_box["pilot_running"] else "중단됨",
                    "running": state_box["pilot_running"],
                },
            },
            stats_provider=stats_provider,
            chat_handler=chat_handler,
            approval_list_provider=list_approvals,
            approval_decider=decide_approval,
            model_provider=lambda: state_box["model"],
            model_switcher=model_switcher,
            discord_status_provider=discord_status,
            discord_toggler=discord_toggler,
            emergency_stop_handler=emergency_stop,
            capture_handler=capture_screen,
            token=TEST_TOKEN,
            pairing_pin=TEST_PIN,
        )
        return srv, state_box

    def test_static_pwa_assets_manifest_and_najeon_theme(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv, _box = self._build_server_env(Path(tmp))
            with srv:
                base = srv.base_url
                for path, ctype_expect in (
                    ("/", "text/html"),
                    ("/index.html", "text/html"),
                    ("/styles.css", "text/css"),
                    ("/app.js", "application/javascript"),
                    ("/sw.js", "application/javascript"),
                    ("/manifest.json", "application/manifest+json"),
                    ("/manifest.webmanifest", "application/manifest+json"),
                    ("/aki-avatar.png", "image/png"),
                    ("/icon.svg", "image/svg+xml"),
                ):
                    r = requests.get(f"{base}{path}", timeout=5)
                    self.assertEqual(r.status_code, 200, path)
                    self.assertIn(ctype_expect, r.headers.get("Content-Type", ""), path)
                    self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
                    self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")

                # manifest.json 스키마 및 아키 초상 아이콘 검증
                manifest = requests.get(f"{base}/manifest.json", timeout=5).json()
                self.assertEqual(manifest["display"], "standalone")
                self.assertEqual(manifest["start_url"], "/")
                self.assertIn("PC 리모컨", manifest["name"])
                icon_srcs = [ic.get("src") for ic in manifest.get("icons", [])]
                self.assertIn("/aki-avatar.png", icon_srcs)

                # 아키 공식 초상 PNG 바이트 유효성
                avatar_bytes = requests.get(f"{base}/aki-avatar.png", timeout=5).content
                self.assertTrue(avatar_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
                self.assertGreater(len(avatar_bytes), 1000)

                # sw.js 오프라인 정적 셸 & /api/ 미캐시 확인
                sw_text = requests.get(f"{base}/sw.js", timeout=5).text
                self.assertIn("/aki-avatar.png", sw_text)
                self.assertIn("/manifest.json", sw_text)
                self.assertIn("/api/", sw_text)

                # 나전칠기 팔레트·코너 브래킷·5개 카드 구조 확인 (성인/NSFW 금지)
                html = requests.get(f"{base}/", timeout=5).text
                css = requests.get(f"{base}/styles.css", timeout=5).text
                for color in ("#5CE1E6", "#B692F6", "#7EE7C8", "#F4A8C7"):
                    self.assertIn(color, css)
                for card_id in ("cardStatus", "cardApprovals", "cardQuickToggles", "cardCapture", "cardCommand"):
                    self.assertIn(f'id="{card_id}"', html)
                for banned in ("nsfw", "adult_mode", "성인 모드", "성인 터치"):
                    self.assertNotIn(banned, html.lower())
                    self.assertNotIn(banned, css.lower())

    def test_unauthenticated_401_csrf_and_pin_pairing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv, _box = self._build_server_env(Path(tmp))
            with srv:
                base = srv.base_url
                # 모든 /api/* 무인증 접근 401 차단
                endpoints = (
                    ("GET", "/api/status"),
                    ("GET", "/api/approvals"),
                    ("GET", "/api/screenshot/latest"),
                    ("POST", "/api/approvals/decide"),
                    ("POST", "/api/model/switch"),
                    ("POST", "/api/discord/toggle"),
                    ("POST", "/api/emergency-stop"),
                    ("POST", "/api/capture"),
                    ("POST", "/api/chat"),
                )
                for method, ep in endpoints:
                    r = requests.request(method, f"{base}{ep}", json={}, timeout=5)
                    self.assertEqual(r.status_code, 401, f"unauthenticated {method} {ep}")

                # 악성 Host 헤더 403 차단 (DNS 리바인딩 방어)
                r_bad_host = requests.get(
                    f"{base}/api/status",
                    headers={"Host": "evil.example.com", "Authorization": f"Bearer {TEST_TOKEN}"},
                    timeout=5,
                )
                self.assertEqual(r_bad_host.status_code, 403)
                self.assertEqual(r_bad_host.json()["error_code"], "invalid_host")

                # 교차 출처 Origin & Sec-Fetch-Site CSRF 403 차단
                r_csrf_orig = requests.post(
                    f"{base}/api/discord/toggle",
                    headers={
                        "Authorization": f"Bearer {TEST_TOKEN}",
                        "Origin": "https://evil.example.com",
                    },
                    json={"enabled": True},
                    timeout=5,
                )
                self.assertEqual(r_csrf_orig.status_code, 403)
                self.assertEqual(r_csrf_orig.json()["error_code"], "csrf_origin_mismatch")

                r_csrf_sfs = requests.post(
                    f"{base}/api/discord/toggle",
                    headers={
                        "Authorization": f"Bearer {TEST_TOKEN}",
                        "Sec-Fetch-Site": "cross-site",
                    },
                    json={"enabled": True},
                    timeout=5,
                )
                self.assertEqual(r_csrf_sfs.status_code, 403)
                self.assertEqual(r_csrf_sfs.json()["error_code"], "csrf_cross_site")

                # 페어링 PIN 성공 -> 세션 Bearer 토큰으로 인증 통과
                r_pair_ok = requests.post(f"{base}/api/pair", json={"pin": TEST_PIN}, timeout=5)
                self.assertEqual(r_pair_ok.status_code, 200)
                session_tok = r_pair_ok.json()["token"]
                self.assertTrue(len(session_tok) >= 20)
                r_stat_sess = requests.get(
                    f"{base}/api/status",
                    headers={"Authorization": f"Bearer {session_tok}"},
                    timeout=5,
                )
                self.assertEqual(r_stat_sess.status_code, 200)

                # 잘못된 PIN 5회 실패 -> 6회째 429 rate_limited
                for _ in range(5):
                    r_bad = requests.post(f"{base}/api/pair", json={"pin": "000000"}, timeout=5)
                    self.assertEqual(r_bad.status_code, 401)
                r_limit = requests.post(f"{base}/api/pair", json={"pin": TEST_PIN}, timeout=5)
                self.assertEqual(r_limit.status_code, 429)
                self.assertEqual(r_limit.json()["error_code"], "rate_limited")

    def test_authenticated_all_5_mobile_card_endpoints_and_catastrophic_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv, box = self._build_server_env(Path(tmp))
            with srv:
                base = srv.base_url
                auth = {"Authorization": f"Bearer {TEST_TOKEN}", "Origin": base}

                # 1) 카드 1: /api/status (초상 상태 + CPU/RAM/VRAM/GPU 게이지)
                r_st = requests.get(f"{base}/api/status", headers=auth, timeout=5)
                self.assertEqual(r_st.status_code, 200)
                st = r_st.json()
                self.assertEqual(st["version"], "1.21.0")
                self.assertEqual(st["aki_state"]["base"], "working")
                self.assertEqual(st["aki_state"]["label"], "작업")
                self.assertAlmostEqual(st["stats"]["cpu_percent"], 34.5)
                self.assertAlmostEqual(st["stats"]["ram_percent"], 38.8)
                self.assertGreater(st["stats"]["vram_percent"], 35.0)
                self.assertAlmostEqual(st["stats"]["gpu_percent"], 27.0)
                self.assertEqual(st["approvals_count"], 3)

                # 2) 카드 2: 승인 목록 & 허용 / 거부 + 재앙급 명령 3중 차단
                r_app = requests.get(f"{base}/api/approvals", headers=auth, timeout=5)
                self.assertEqual(r_app.status_code, 200)
                self.assertEqual(r_app.json()["count"], 3)

                # 2a) 안전 작업 허용 -> 실행 1회
                r_ok = requests.post(
                    f"{base}/api/approvals/decide",
                    headers=auth,
                    json={"action_id": box["action_ids"]["safe"], "decision": "approve"},
                    timeout=5,
                )
                self.assertEqual(r_ok.status_code, 200)
                self.assertTrue(r_ok.json()["ok"])
                self.assertIn(box["action_ids"]["safe"], box["executed_safe"])

                # 2b) 거부 -> 실행 0회
                r_rej = requests.post(
                    f"{base}/api/approvals/decide",
                    headers=auth,
                    json={"action_id": box["action_ids"]["reject"], "decision": "reject"},
                    timeout=5,
                )
                self.assertEqual(r_rej.status_code, 200)
                self.assertNotIn(box["action_ids"]["reject"], box["executed_safe"])

                # 2c) 재앙급 명령(format C:)은 원격 허용을 눌러도 403 차단 & 실행 0건!
                r_cat = requests.post(
                    f"{base}/api/approvals/decide",
                    headers=auth,
                    json={"action_id": box["action_ids"]["catastrophic"], "decision": "approve"},
                    timeout=5,
                )
                self.assertEqual(r_cat.status_code, 403)
                self.assertTrue(r_cat.json()["blocked"])
                self.assertEqual(box["catastrophic_executed"], 0)

                # 3) 카드 3: 7b ↔ 14b 모델 스위치 · 디코 대리 모드 ON/OFF · 긴급 정지
                r_m14 = requests.post(f"{base}/api/model/switch", headers=auth, json={"target": "14b"}, timeout=5)
                self.assertEqual(r_m14.status_code, 200)
                self.assertEqual(r_m14.json()["tier"], "14b")
                self.assertEqual(r_m14.json()["model"], MODEL_PRESET_14B)

                r_m7 = requests.post(f"{base}/api/model/switch", headers=auth, json={"target": "7b"}, timeout=5)
                self.assertEqual(r_m7.status_code, 200)
                self.assertEqual(r_m7.json()["tier"], "7b")
                self.assertEqual(r_m7.json()["model"], MODEL_PRESET_7B)

                r_dp_on = requests.post(f"{base}/api/discord/toggle", headers=auth, json={"enabled": True}, timeout=5)
                self.assertEqual(r_dp_on.status_code, 200)
                self.assertTrue(r_dp_on.json()["discord_proxy"]["enabled"])

                r_dp_off = requests.post(f"{base}/api/discord/toggle", headers=auth, json={"enabled": False}, timeout=5)
                self.assertEqual(r_dp_off.status_code, 200)
                self.assertFalse(r_dp_off.json()["discord_proxy"]["enabled"])

                r_stop = requests.post(f"{base}/api/emergency-stop", headers=auth, json={}, timeout=5)
                self.assertEqual(r_stop.status_code, 200)
                self.assertTrue(r_stop.json()["stopped"])
                self.assertFalse(box["pilot_running"])

                # 4) 카드 4: 현재 화면 캡처 + 인증 스크린샷 수신 + 경로 탈출 차단
                r_cap = requests.post(f"{base}/api/capture", headers=auth, json={}, timeout=5)
                self.assertEqual(r_cap.status_code, 200)
                cap_data = r_cap.json()
                self.assertEqual(cap_data["width"], 1920)
                self.assertEqual(cap_data["height"], 1080)

                r_img = requests.get(f"{base}{cap_data['image_url']}", headers=auth, timeout=5)
                self.assertEqual(r_img.status_code, 200)
                self.assertEqual(r_img.content, SAMPLE_PNG_BYTES)

                r_img_noauth = requests.get(f"{base}/api/screenshot/latest", timeout=5)
                self.assertEqual(r_img_noauth.status_code, 401)

                r_img_trav = requests.get(f"{base}/api/screenshot/..%2Fsecret.png", headers=auth, timeout=5)
                self.assertEqual(r_img_trav.status_code, 404)

                # 5) 카드 5: 아키 직접 명령 (/api/chat — 피클 미경유)
                r_chat = requests.post(
                    f"{base}/api/chat",
                    headers=auth,
                    json={"message": "오늘 날씨 어때?", "speak": True},
                    timeout=5,
                )
                self.assertEqual(r_chat.status_code, 200)
                self.assertEqual(r_chat.json()["reply"], "아키가 직접 받았어: 오늘 날씨 어때?")
                self.assertEqual(r_chat.json()["audio_url"], "/api/audio/aki_mobile_reply.wav")
                self.assertEqual(box["chat_messages"], [("오늘 날씨 어때?", True)])


class TestV1150TrayHudVoiceOnlyAndContract(unittest.TestCase):
    def test_connection_info_clipboard_and_tailscale_guide(self) -> None:
        info = build_remote_connection_info(
            {"enabled": True, "host": "100.77.10.5", "port": 8765},
            token="my-secret-token-1234",
            running=True,
            tailscale_ips=["100.77.10.5"],
        )
        self.assertEqual(info["url"], "http://100.77.10.5:8765")
        self.assertTrue(info["token_present"])
        self.assertNotIn("my-secret-token-1234", info["token_masked"])
        self.assertEqual(info["tailscale_guide"], TAILSCALE_GUIDE_KO)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            data = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
            cfg_path = cfg_dir / "agent.json"
            cfg_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            cfg = load_config(base_dir=root, config_path=cfg_path, ensure_dirs=True)
            ctrl = TrayController(base_dir=root, cfg=cfg)
            ok, clip, notice = ctrl.remote_pairing_clipboard_text()
            self.assertTrue(ok)
            self.assertIn("http://127.0.0.1:8765", clip)
            self.assertIn("Tailscale", notice)

    def test_v120_desktop_voice_only_and_v1150_contract(self) -> None:
        # PC HUD는 여전히 텍스트 입력 위젯 0개 (v1.2.0 보이스 전용 규칙 불변)
        hud_src = (PKG_ROOT / "aki_agent" / "hud_window.py").read_text(encoding="utf-8")
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser"):
            self.assertNotIn(banned, hud_src)
        self.assertIn("btn_copy_remote", hud_src)
        self.assertIn("Tailscale", hud_src)

        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        self.assertIn("📱 폰 리모컨 주소·토큰 복사", tray_src)
        self.assertIn("TAILSCALE_GUIDE_KO", tray_src)

        # 버전 · 예시 설정 · README · CHANGELOG · 스펙 계약
        self.assertEqual(aki_agent.__version__, "1.21.0")
        example = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["version"], "1.21.0")
        self.assertEqual(example["remote_api"]["host"], "127.0.0.1")
        self.assertFalse(example["remote_api"]["allow_lan"])
        self.assertEqual(example["remote_api"]["pairing_pin_env"], "AKI_REMOTE_PIN")

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.21.0", readme)
        self.assertIn("나전칠기", readme)
        self.assertTrue((PKG_ROOT / "CHANGELOG_v1.15.0.md").is_file())

        # Obscura 바이너리 미번들 유지
        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertNotIn("obscura.exe", spec_text.lower())


if __name__ == "__main__":
    unittest.main()
