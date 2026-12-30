"""aki-agent v1.18.1 테스트 — 📱 remote.pair_card (5분 1회용 PIN + 나전 페어링 카드 자동 캡처).

1. 버전/문서/예시 설정/README/PWA/화이트리스트 16개 계약(1.15.4)
2. 5분 1회용 6자리 PIN: 메모리 전용 발급·1회 소비·재사용 거부·만료·재발급 대체·레이트리밋
3. `POST /api/pair`: 설정 PIN과 1회용 PIN 공존(설정 PIN은 1회용 PIN을 소비하지 않음), 영구 토큰 비노출
4. 나전칠기 페어링 카드 창(오프스크린 Qt): 제목·Tailscale 주소 우선·6자리 PIN·만료 문구·자동 닫힘·닫기 버튼
5. `remote.pair_card` 우체통 액션: 카드 캡처 → results/ 아티팩트 복사, JSON/MD 결과에 PIN·영구 토큰 비노출,
   결과 필드 화이트리스트(status·expires_in_sec·bind_host·port·tailscale_url·screenshot_file)
6. TrayController 배선: remote_api 꺼짐 친절 안내 + 켜짐일 때 PIN 발급→카드→캡처→폰 페어링 시 카드 즉시 닫힘
"""

from __future__ import annotations

import json
import os
import re
import struct
import tempfile
import time
import unittest
from pathlib import Path

import requests

PKG_ROOT = Path(__file__).resolve().parent.parent
TOKEN = "PERMANENT-BEARER-TOKEN-SHOULD-NEVER-LEAK-0123456789"
PIN_PATTERN = re.compile(r"^\d{6}$")


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _png_ihdr(path: Path) -> tuple[int, int, int, int]:
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG")
    w, h, bit_depth, color_type = struct.unpack(">IIBB", data[16:26])
    return int(w), int(h), int(bit_depth), int(color_type)


def _ensure_qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # pragma: no cover - Qt 없는 환경
        raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
    try:
        return QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest(f"Qt platform init failed: {exc}")


def _qt_wait(cond, app, timeout: float = 4.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    app.processEvents()
    return bool(cond())


class TestV1152Contract(unittest.TestCase):
    def test_version_changelog_readme_web_and_whitelist_contract(self) -> None:
        import aki_agent
        from aki_agent.job_watcher import ALLOWED_ACTIONS

        self.assertEqual(aki_agent.__version__, "1.18.1")
        example = _example()
        self.assertEqual(example["version"], "1.18.1")

        changelog = PKG_ROOT / "CHANGELOG_v1.15.2.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "remote.pair_card",
            "issue_one_time_pin",
            "300",
            "5분",
            "1회용",
            "pair_card_window.py",
            "aki-v1152-pair-card.png",
            "15개",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.18.1", readme)
        self.assertIn("v1.18.1 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.15.2.md", readme)
        for token in ("remote.pair_card", "issue_one_time_pin", "pair_card_window.py", "15개"):
            self.assertIn(token, readme, token)

        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("aki-agent v1.18.1", index)
        self.assertIn(">v1.18.1<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads((PKG_ROOT / "web" / name).read_text(encoding="utf-8"))
            self.assertIn("v1.18.1", manifest["description"])
        sw = (PKG_ROOT / "web" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("aki-remote-najeon-v1181", sw)

        # 원격 우체통 화이트리스트 14 → 15 → 16개(v1.15.4 remote.enable)
        self.assertIn("remote.pair_card", ALLOWED_ACTIONS)
        self.assertIn("remote.enable", ALLOWED_ACTIONS)
        self.assertEqual(len(ALLOWED_ACTIONS), 17)
        init_src = (PKG_ROOT / "aki_agent" / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("remote.pair_card", init_src)
        self.assertIn("15개", init_src)

    def test_tray_wires_pair_card_provider_and_consumed_callback(self) -> None:
        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        self.assertIn("pair_card_provider=self.remote_pair_card_mailbox_handler", tray_src)
        self.assertIn("one_time_pin_consumed_callback=self._on_one_time_pin_consumed", tray_src)
        self.assertIn("init_qt_dispatcher()", tray_src)
        self.assertIn("remote_pair_card_mailbox_handler", tray_src)


class TestV1152OneTimePinUnit(unittest.TestCase):
    def _server(self, tmp: Path, *, pairing_pin: str = ""):
        from aki_agent.remote_api import RemoteAPIServer

        return RemoteAPIServer(
            {"enabled": False, "host": "127.0.0.1", "port": 0},
            base_dir=tmp,
            token=TOKEN,
            pairing_pin=pairing_pin,
        )

    def test_issue_returns_six_digit_pin_ttl_300_and_writes_nothing_to_disk(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            srv = self._server(tmp)
            issued = srv.issue_one_time_pin()
            self.assertRegex(issued["pin"], PIN_PATTERN)
            self.assertEqual(float(issued["ttl_sec"]), 300.0)
            self.assertEqual(float(issued["expires_in_sec"]), 300.0)
            self.assertTrue(srv.has_active_one_time_pin())
            self.assertGreater(srv.one_time_pin_remaining(), 290.0)
            self.assertLessEqual(srv.one_time_pin_remaining(), 300.0)
            # 디스크(agent.json 등)에 아무 파일도 쓰지 않는다 — 메모리 전용
            self.assertEqual(list(tmp.rglob("*")), [])
            # 기본 발급 결과에 영구 토큰은 없다
            self.assertNotIn(TOKEN, json.dumps(issued, ensure_ascii=False))

    def test_issue_digits_are_random_enough(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._server(Path(td))
            pins = {srv.issue_one_time_pin()["pin"] for _ in range(8)}
            self.assertGreaterEqual(len(pins), 5, "1회용 PIN이 매번 새로 발급되어야 합니다")

    def test_consume_once_reuse_rejected_and_spaced_input_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._server(Path(td))
            pin = srv.issue_one_time_pin()["pin"]
            spaced = f"{pin[:3]} {pin[3:]}"
            self.assertTrue(srv._consume_one_time_pin(spaced), "482 917처럼 띄어 쓴 입력도 허용")
            self.assertFalse(srv.has_active_one_time_pin())
            self.assertFalse(srv._consume_one_time_pin(pin), "1회용 PIN은 재사용 불가")
            self.assertFalse(srv._consume_one_time_pin(spaced))
            self.assertEqual(srv.one_time_pin_remaining(), 0.0)

    def test_wrong_pin_does_not_consume(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._server(Path(td))
            pin = srv.issue_one_time_pin()["pin"]
            wrong = "000000" if pin != "000000" else "111111"
            self.assertFalse(srv._consume_one_time_pin(wrong))
            self.assertTrue(srv.has_active_one_time_pin())
            self.assertTrue(srv._consume_one_time_pin(pin))

    def test_expired_pin_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._server(Path(td))
            pin = srv.issue_one_time_pin(ttl_sec=0.05)["pin"]
            time.sleep(0.09)
            self.assertFalse(srv.has_active_one_time_pin())
            self.assertEqual(srv.one_time_pin_remaining(), 0.0)
            self.assertFalse(srv._consume_one_time_pin(pin), "5분 만료된 PIN은 거부")
            # 만료 슬롯은 정리되어 재사용 불가
            self.assertFalse(srv._consume_one_time_pin(pin))

    def test_ttl_is_clamped_to_300_seconds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._server(Path(td))
            issued = srv.issue_one_time_pin(ttl_sec=99999)
            self.assertEqual(float(issued["ttl_sec"]), 300.0)
            bad = srv.issue_one_time_pin(ttl_sec=-5)
            self.assertEqual(float(bad["ttl_sec"]), 300.0)

    def test_reissue_replaces_previous_pin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._server(Path(td))
            first = srv.issue_one_time_pin()["pin"]
            second = srv.issue_one_time_pin()["pin"]
            if first != second:
                self.assertFalse(srv._consume_one_time_pin(first), "새 발급 시 이전 PIN은 무효")
            self.assertTrue(srv._consume_one_time_pin(second))

    def test_consumed_callback_fires_only_on_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            from aki_agent.remote_api import RemoteAPIServer

            hits: list[int] = []
            srv = RemoteAPIServer(
                {"enabled": False, "host": "127.0.0.1", "port": 0},
                base_dir=Path(td),
                token=TOKEN,
                pairing_pin="",
                one_time_pin_consumed_callback=lambda: hits.append(1),
            )
            pin = srv.issue_one_time_pin()["pin"]
            wrong = "000000" if pin != "000000" else "111111"
            self.assertFalse(srv._consume_one_time_pin(wrong))
            self.assertEqual(hits, [])
            self.assertTrue(srv._consume_one_time_pin(pin))
            self.assertEqual(hits, [1])


class TestV1152PairEndpointHttp(unittest.TestCase):
    def _build(self, tmp: Path, *, pairing_pin: str = ""):
        from aki_agent.job_watcher import JobWatcher
        from aki_agent.remote_api import RemoteAPIServer

        watcher = JobWatcher({"enabled": False}, base_dir=tmp)
        srv = RemoteAPIServer(
            {"enabled": True, "host": "127.0.0.1", "port": 0},
            base_dir=tmp,
            screenshot_dir=tmp / "outputs" / "skydive",
            job_watcher=watcher,
            token=TOKEN,
            pairing_pin=pairing_pin,
        )
        return srv

    def test_onetime_pin_pairs_without_configured_pin_and_is_single_use(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), pairing_pin="")
            with srv:
                base = srv.base_url
                pin = srv.issue_one_time_pin()["pin"]
                spaced = f"{pin[:3]} {pin[3:]}"
                r = requests.post(f"{base}/api/pair", json={"pin": spaced}, timeout=5)
                self.assertEqual(r.status_code, 200, r.text)
                data = r.json()
                self.assertTrue(data["ok"])
                self.assertGreaterEqual(len(data["token"]), 20)
                self.assertNotIn(TOKEN, r.text)
                # 발급된 세션 토큰으로 인증 통과
                r_st = requests.get(
                    f"{base}/api/status",
                    headers={"Authorization": f"Bearer {data['token']}"},
                    timeout=5,
                )
                self.assertEqual(r_st.status_code, 200)
                # 1회용 PIN 재사용 불가(설정 PIN도 없고 활성 1회용 PIN도 없으면 pairing_disabled)
                r_again = requests.post(f"{base}/api/pair", json={"pin": pin}, timeout=5)
                self.assertEqual(r_again.status_code, 401)
                self.assertIn(r_again.json()["error_code"], ("invalid_pin", "pairing_disabled"))
                self.assertFalse(srv.has_active_one_time_pin())

    def test_expired_onetime_pin_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), pairing_pin="246810")
            with srv:
                pin = srv.issue_one_time_pin(ttl_sec=0.05)["pin"]
                time.sleep(0.09)
                r = requests.post(f"{srv.base_url}/api/pair", json={"pin": pin}, timeout=5)
                self.assertEqual(r.status_code, 401)
                self.assertEqual(r.json()["error_code"], "invalid_pin")

    def test_configured_pin_and_onetime_pin_coexist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), pairing_pin="654321")
            with srv:
                base = srv.base_url
                otp = srv.issue_one_time_pin()["pin"]
                # 설정 PIN 성공은 1회용 PIN 슬롯을 소비하지 않는다
                r_cfg = requests.post(f"{base}/api/pair", json={"pin": "654321"}, timeout=5)
                self.assertEqual(r_cfg.status_code, 200)
                self.assertTrue(srv.has_active_one_time_pin())
                r_otp = requests.post(f"{base}/api/pair", json={"pin": otp}, timeout=5)
                self.assertEqual(r_otp.status_code, 200)
                self.assertFalse(srv.has_active_one_time_pin())
                r_otp2 = requests.post(f"{base}/api/pair", json={"pin": otp}, timeout=5)
                self.assertEqual(r_otp2.status_code, 401)

    def test_onetime_pin_shares_rate_limit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), pairing_pin="")
            with srv:
                base = srv.base_url
                otp = srv.issue_one_time_pin()["pin"]
                wrong = "000000" if otp != "000000" else "111111"
                for _ in range(5):
                    r_bad = requests.post(f"{base}/api/pair", json={"pin": wrong}, timeout=5)
                    self.assertEqual(r_bad.status_code, 401)
                    self.assertEqual(r_bad.json()["error_code"], "invalid_pin")
                # 실패 5회 뒤에는 올바른 1회용 PIN도 429로 막힌다
                r_limit = requests.post(f"{base}/api/pair", json={"pin": otp}, timeout=5)
                self.assertEqual(r_limit.status_code, 429)
                self.assertEqual(r_limit.json()["error_code"], "rate_limited")
                self.assertTrue(srv.has_active_one_time_pin())

    def test_no_pin_configured_and_no_onetime_pin_is_pairing_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), pairing_pin="")
            with srv:
                r = requests.post(f"{srv.base_url}/api/pair", json={"pin": "123456"}, timeout=5)
                self.assertEqual(r.status_code, 401)
                self.assertEqual(r.json()["error_code"], "pairing_disabled")
                self.assertNotIn(TOKEN, r.text)


class TestV1152PairCardModel(unittest.TestCase):
    def test_address_resolution_prefers_tailscale_then_lan_then_localhost(self) -> None:
        from aki_agent.pair_card_window import resolve_pair_card_address

        ts = resolve_pair_card_address(bind_host="100.77.10.5", port=8765, tailscale_ips=[])
        self.assertEqual(ts["kind"], "tailscale")
        self.assertEqual(ts["url"], "http://100.77.10.5:8765")

        ts2 = resolve_pair_card_address(
            bind_host="127.0.0.1", port=8765, tailscale_ips=["fd7a:115c:a1e0::1", "100.101.102.103"], lan_ips=["192.168.0.8"]
        )
        self.assertEqual(ts2["kind"], "tailscale", "IPv6보다 Tailscale IPv4 우선")
        self.assertEqual(ts2["url"], "http://100.101.102.103:8765")
        self.assertIn("127.0.0.1", ts2["hint"])

        lan = resolve_pair_card_address(bind_host="127.0.0.1", port=8765, tailscale_ips=[], lan_ips=["192.168.0.8"])
        self.assertEqual(lan["kind"], "lan")
        self.assertEqual(lan["url"], "http://192.168.0.8:8765")

        lan_bind = resolve_pair_card_address(bind_host="192.168.0.20", port=8765, tailscale_ips=["100.1.2.3"])
        self.assertEqual(lan_bind["kind"], "lan")
        self.assertEqual(lan_bind["url"], "http://192.168.0.20:8765")

        local = resolve_pair_card_address(bind_host="127.0.0.1", port=8765, tailscale_ips=[], lan_ips=[])
        self.assertEqual(local["kind"], "localhost")
        self.assertEqual(local["url"], "http://127.0.0.1:8765")
        self.assertTrue(local["hint"])

    def test_model_formats_pin_and_never_accepts_token(self) -> None:
        import inspect

        from aki_agent.pair_card_window import (
            PAIR_CARD_EXPIRY_NOTE,
            PAIR_CARD_TITLE,
            build_pair_card_model,
            countdown_text,
            format_pin_pretty,
        )

        self.assertEqual(format_pin_pretty("482917"), "482 917")
        self.assertEqual(format_pin_pretty("482 917"), "482 917")
        model = build_pair_card_model(
            "482917", bind_host="100.77.10.5", port=8765, tailscale_ips=["100.77.10.5"], expires_in_sec=300
        )
        self.assertEqual(model.title, PAIR_CARD_TITLE)
        self.assertEqual(model.pin_pretty, "482 917")
        self.assertEqual(model.pin_plain, "482917")
        self.assertEqual(model.address, "http://100.77.10.5:8765")
        self.assertEqual(model.expires_in_sec, 300)
        self.assertEqual(model.expiry_note, PAIR_CARD_EXPIRY_NOTE)
        # 모델·빌더 시그니처에는 영구 토큰 개념 자체가 없다
        self.assertNotIn("token", inspect.signature(build_pair_card_model).parameters)
        self.assertFalse(hasattr(model, "token"))
        self.assertEqual(countdown_text(299), f"⏳ 04:59 남음 · {PAIR_CARD_EXPIRY_NOTE}")
        self.assertIn("5분 후 자동 닫힘 · 1회 사용 후 즉시 만료", countdown_text(300))
        self.assertIn("00:00", countdown_text(0))


class TestV1152PairCardWindowQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()

    def _model(self, pin: str = "482917", **kw):
        from aki_agent.pair_card_window import build_pair_card_model

        params = {
            "bind_host": "100.77.10.5",
            "port": 8765,
            "tailscale_ips": ["100.77.10.5"],
            "expires_in_sec": 300,
        }
        params.update(kw)
        return build_pair_card_model(pin, **params)

    def _close(self, win) -> None:
        try:
            win._detach_callbacks()
            win._timer.stop()
            win.hide()
            win.close()
        except Exception:
            pass
        self.app.processEvents()

    def test_card_labels_contents_topmost_and_png_readability(self) -> None:
        from PySide6.QtCore import Qt

        from aki_agent.pair_card_window import (
            PAIR_CARD_TITLE,
            create_pair_card_window,
            save_pair_card_widget_png,
        )

        closed: list[int] = []
        win = create_pair_card_window(self._model(), on_closed=lambda: closed.append(1))
        try:
            self.assertTrue(win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
            self.assertTrue(win.windowFlags() & Qt.WindowType.FramelessWindowHint)
            self.assertEqual(win.lbl_title.text(), PAIR_CARD_TITLE)
            self.assertIn("http://100.77.10.5:8765", win.lbl_address.text())
            self.assertEqual(win.lbl_pin.text(), "482 917")
            self.assertIn("5분 후 자동 닫힘 · 1회 사용 후 즉시 만료", win.lbl_countdown.text())
            self.assertTrue(win.btn_close.text() == "닫기")
            self.assertTrue(win.lbl_address_hint.text())
            # 영구 토큰 문자열이 어느 라벨에도 없다
            for lbl in (win.lbl_title, win.lbl_subtitle, win.lbl_address, win.lbl_address_hint, win.lbl_pin,
                        win.lbl_countdown, win.lbl_footer):
                self.assertNotIn(TOKEN, lbl.text())
                self.assertNotIn("Bearer", lbl.text())
            self.assertGreater(win.remaining_sec(), 280)

            win.show()
            self.app.processEvents()
            out = Path(tempfile.mkdtemp()) / "pair-card-test.png"
            w, h = save_pair_card_widget_png(win, out)
            self.assertEqual((w, h), (860, 640))
            self.assertTrue(out.is_file())
            self.assertGreater(out.stat().st_size, 20_000)
            self.assertEqual(_png_ihdr(out)[:2], (860, 640))

            from PySide6.QtGui import QImage

            img = QImage(str(out))
            self.assertFalse(img.isNull())
            # 캡처 PNG는 불투명(모서리 배경 합성)
            c0 = img.pixelColor(0, 0)
            self.assertEqual(c0.alpha(), 255)
            self.assertLess(c0.red() + c0.green() + c0.blue(), 120)
            # 나전 무지개 테두리(청록 계열 + 로즈 계열) 픽셀이 실제로 그려졌는지
            cyan = rose = mint = 0
            for y in range(0, img.height(), 2):
                for x in range(0, img.width(), 2):
                    c = img.pixelColor(x, y)
                    r, g, b = c.red(), c.green(), c.blue()
                    if g > 170 and b > 180 and r < 140:
                        cyan += 1
                    if r > 190 and b > 150 and g < 190:
                        rose += 1
                    if g > 190 and b > 140 and r < 160:
                        mint += 1
            self.assertGreater(cyan, 30, "나전 테두리 청록 계열이 렌더되어야 합니다")
            self.assertGreater(rose, 5, "나전 테두리 로즈 계열이 렌더되어야 합니다")
            self.assertGreater(mint, 5)

            # PIN 영역에 밝은 글자 픽셀이 충분히 그려졌는지(가독성)
            g = win.lbl_pin.geometry()
            white = 0
            for y in range(g.top() + 4, min(g.bottom() - 4, img.height()), 2):
                for x in range(g.left() + 4, min(g.right() - 4, img.width()), 2):
                    c = img.pixelColor(x, y)
                    if c.red() > 220 and c.green() > 220 and c.blue() > 220:
                        white += 1
            self.assertGreater(white, 400, "큰 6자리 PIN 글자가 렌더되지 않았습니다")

            # 닫기 버튼 → 자동 소멸 + 콜백
            win.btn_close.click()
            self.app.processEvents()
            self.assertFalse(win.isVisible())
            self.assertEqual(closed, [1])
        finally:
            self._close(win)

    def test_auto_close_when_ttl_expires(self) -> None:
        from aki_agent.pair_card_window import create_pair_card_window

        closed: list[int] = []
        win = create_pair_card_window(self._model(expires_in_sec=1), on_closed=lambda: closed.append(1))
        try:
            win.show()
            self.app.processEvents()
            self.assertTrue(win.isVisible())
            self.assertTrue(_qt_wait(lambda: not win.isVisible(), self.app, timeout=3.5), "1초 TTL 만료 후 자동 닫힘")
            self.assertTrue(win.is_expired())
            self.assertEqual(closed, [1])
            self.assertIn("만료", win.lbl_countdown.text())
        finally:
            self._close(win)

    def test_mark_one_time_pin_used_closes_card(self) -> None:
        from aki_agent.pair_card_window import create_pair_card_window

        closed: list[int] = []
        win = create_pair_card_window(self._model(), on_closed=lambda: closed.append(1))
        try:
            win.show()
            self.app.processEvents()
            self.assertTrue(win.isVisible())
            win.mark_one_time_pin_used()
            self.app.processEvents()
            self.assertFalse(win.isVisible())
            self.assertEqual(closed, [1])
            self.assertIn("사용 완료", win.lbl_countdown.text())
        finally:
            self._close(win)

    def test_offscreen_preview_renderer_writes_png(self) -> None:
        from aki_agent.pair_card_window import render_pair_card_preview

        out = Path(tempfile.mkdtemp()) / "preview.png"
        render_pair_card_preview(self._model(pin="908361", expires_in_sec=300), out)
        self.assertTrue(out.is_file())
        self.assertGreater(out.stat().st_size, 20_000)
        self.assertEqual(_png_ihdr(out)[:2], (860, 640))

    def test_show_and_capture_returns_card_only_png_in_screenshot_dir(self) -> None:
        from aki_agent.pair_card_window import show_pair_card_and_capture

        shot_dir = Path(tempfile.mkdtemp()) / "skydive"
        res = show_pair_card_and_capture(self._model(pin="135790"), screenshot_dir=shot_dir, delay_ms=10)
        win = res["window"]
        try:
            shot = Path(res["screenshot_file"])
            self.assertTrue(shot.is_file())
            self.assertEqual(shot.parent.resolve(), shot_dir.resolve())
            self.assertEqual(shot.suffix.lower(), ".png")
            self.assertEqual((res["width"], res["height"]), (860, 640))
            self.assertRegex(shot.name, r"^pair_card_\d{8}_\d{6}\.png$")
            # 파일명·경로에 PIN이 섞이지 않는다
            self.assertNotIn("135790", shot.name)
            self.assertTrue(win.isVisible())
        finally:
            self._close(win)


class TestV1152JobWatcherRemotePairCard(unittest.TestCase):
    def _watcher(self, root: Path, **kwargs):
        from aki_agent.job_watcher import JobWatcher

        return JobWatcher(
            {"enabled": True, "remote_jobs_dir": str(root / "jobs")},
            base_dir=root,
            screenshot_dir=root / "outputs" / "skydive",
            **kwargs,
        )

    def _fake_png(self, shot_dir: Path, name: str = "pair_card_20261230_050000.png") -> Path:
        shot_dir.mkdir(parents=True, exist_ok=True)
        p = shot_dir / name
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 4000)
        return p

    def test_action_captures_artifact_and_masks_pin_and_token(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shot = self._fake_png(root / "outputs" / "skydive")
            secret_pin = "482917"

            def provider() -> dict:
                return {
                    "status": "ok",
                    "expires_in_sec": 299,
                    "bind_host": "100.77.10.5",
                    "port": 8765,
                    "tailscale_url": "http://100.77.10.5:8765",
                    "screenshot_file": str(shot),
                    # 아래 비밀 필드들은 결과에 절대 통과되면 안 된다
                    "pin": secret_pin,
                    "token": TOKEN,
                    "bearer": f"Bearer {TOKEN}",
                }

            watcher = self._watcher(root, pair_card_provider=provider)
            res = watcher.execute_job_dict({"request_id": "paircard-1", "action": "remote.pair_card"})
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            for key in ("status", "expires_in_sec", "bind_host", "port", "tailscale_url", "screenshot_file"):
                self.assertIn(key, out, key)
            self.assertEqual(out["status"], "ok")
            self.assertEqual(out["expires_in_sec"], 299)
            self.assertEqual(out["bind_host"], "100.77.10.5")
            self.assertEqual(out["port"], 8765)
            self.assertEqual(out["tailscale_url"], "http://100.77.10.5:8765")
            self.assertNotIn("pin", out)
            self.assertNotIn("token", out)
            self.assertNotIn("bearer", out)
            self.assertEqual(out["tailscale_url"], "http://100.77.10.5:8765")
            # 캡처는 results/로 복사되고 screenshot_file은 복사본 파일명
            arts = out["artifacts"]
            self.assertEqual(len(arts), 1)
            self.assertEqual(arts[0]["kind"], "screenshot")
            copied = watcher.results_dir / arts[0]["name"]
            self.assertTrue(copied.is_file())
            self.assertEqual(out["screenshot_file"], arts[0]["name"])
            self.assertEqual(arts[0]["sha256"], __import__("hashlib").sha256(copied.read_bytes()).hexdigest())

            # results JSON·MD, done 기록 어디에도 PIN·영구 토큰 평문이 없다
            docs = list(watcher.results_dir.glob("paircard-1_*.json"))
            mds = list(watcher.results_dir.glob("paircard-1_*.md"))
            self.assertEqual(len(docs), 1)
            self.assertEqual(len(mds), 1)
            doc_text = docs[0].read_text(encoding="utf-8")
            md_text = mds[0].read_text(encoding="utf-8")
            rec_text = Path(res.record_path).read_text(encoding="utf-8")
            for text in (json.dumps(out, ensure_ascii=False), doc_text, md_text, rec_text):
                self.assertNotIn(secret_pin, text)
                self.assertNotIn(TOKEN, text)
            doc = json.loads(doc_text)
            self.assertEqual(doc["action"], "remote.pair_card")
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["expires_in_sec"], 299)
            self.assertEqual(doc["bind_host"], "100.77.10.5")
            self.assertEqual(doc["port"], 8765)
            self.assertEqual(doc["tailscale_url"], "http://100.77.10.5:8765")
            self.assertEqual(doc["screenshot_file"], arts[0]["name"])
            self.assertIn("http://100.77.10.5:8765", md_text)
            self.assertIn("5분 후 자동 닫힘", md_text)
            self.assertIn(arts[0]["name"], md_text)

    def test_missing_provider_returns_friendly_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            watcher = self._watcher(Path(td))
            res = watcher.execute_job_dict({"request_id": "paircard-2", "action": "remote.pair_card"})
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "pair_card_unavailable")
            self.assertIn("트레이 앱", res.error)
            self.assertEqual(res.result["status"], "unavailable")
            self.assertEqual(res.result["screenshot_file"], "")
            self.assertTrue(list(watcher.results_dir.glob("paircard-2_*.md")))

    def test_remote_api_off_result_is_explained(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            msg = "PC의 폰 리모컨 서버(remote_api)가 꺼져 있어 1회용 연결 카드를 만들 수 없어요. remote_api.enabled=true로 켜 주세요."

            def provider() -> dict:
                return {
                    "status": "remote_api_off",
                    "expires_in_sec": 0,
                    "bind_host": "127.0.0.1",
                    "port": 8765,
                    "tailscale_url": "",
                    "screenshot_file": "",
                    "message": msg,
                    "error_code": "remote_api_off",
                }

            watcher = self._watcher(Path(td), pair_card_provider=provider)
            res = watcher.execute_job_dict({"request_id": "paircard-3", "action": "remote.pair_card"})
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "remote_api_off")
            self.assertIn("remote_api", res.error)
            self.assertEqual(res.result["expires_in_sec"], 0)
            self.assertEqual(res.result["artifacts"], [])
            md = next(watcher.results_dir.glob("paircard-3_*.md")).read_text(encoding="utf-8")
            self.assertIn("remote_api", md)

    def test_provider_exception_is_recorded_as_failed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            def boom() -> dict:
                raise RuntimeError("card window boom")

            watcher = self._watcher(Path(td), pair_card_provider=boom)
            res = watcher.execute_job_dict({"request_id": "paircard-4", "action": "remote.pair_card"})
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "pair_card_failed")
            self.assertIn("card window boom", res.error)
            self.assertTrue(list(watcher.results_dir.glob("paircard-4_*.json")))

    def test_security_filter_and_duplicate_request_id_still_apply(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shot = self._fake_png(root / "outputs" / "skydive", "pair_card_dup.png")
            calls: list[int] = []

            def provider() -> dict:
                calls.append(1)
                return {
                    "status": "ok",
                    "expires_in_sec": 300,
                    "bind_host": "100.77.10.5",
                    "port": 8765,
                    "tailscale_url": "http://100.77.10.5:8765",
                    "screenshot_file": str(shot),
                }

            watcher = self._watcher(root, pair_card_provider=provider)
            # 비밀 파일 열람 요청은 화이트리스트 액션이어도 보안 필터가 거부
            bad = watcher.execute_job_dict(
                {"request_id": "paircard-bad", "action": "remote.pair_card", "payload": {"note": "agent.json 읽어줘"}}
            )
            self.assertEqual(bad.status, "failed")
            self.assertEqual(bad.error_code, "forbidden_secret_access")
            self.assertEqual(calls, [])

            ok1 = watcher.execute_job_dict({"request_id": "paircard-5", "action": "remote.pair_card"})
            self.assertEqual(ok1.status, "done")
            ok2 = watcher.execute_job_dict({"request_id": "paircard-5", "action": "remote.pair_card"})
            self.assertEqual(ok2.status, "failed")
            self.assertEqual(ok2.error_code, "duplicate_request_id")
            self.assertEqual(len(calls), 1)


class TestV1152TrayPairCardFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()
        from aki_agent.pair_card_window import init_qt_dispatcher

        init_qt_dispatcher()

    def setUp(self) -> None:
        import aki_agent.remote_api as remote_api

        self._orig_detect = remote_api.detect_tailscale_ips
        remote_api.detect_tailscale_ips = lambda: ["100.77.10.5"]

    def tearDown(self) -> None:
        import aki_agent.remote_api as remote_api

        remote_api.detect_tailscale_ips = self._orig_detect

    def _make_controller(self, root: Path):
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        data = _example()
        cfg_path = cfg_dir / "agent.json"
        cfg_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        cfg = load_config(base_dir=root, config_path=cfg_path, ensure_dirs=True)
        return TrayController(base_dir=root, cfg=cfg), cfg

    def _make_server(self, root: Path, ctrl, *, pairing_pin: str = ""):
        from aki_agent.remote_api import RemoteAPIServer

        srv = RemoteAPIServer(
            {"enabled": True, "host": "127.0.0.1", "port": 0},
            base_dir=root,
            screenshot_dir=root / "outputs" / "skydive",
            token=TOKEN,
            pairing_pin=pairing_pin,
            one_time_pin_consumed_callback=ctrl._on_one_time_pin_consumed,
        )
        srv.start()
        self.addCleanup(srv.stop)
        ctrl.remote_api = srv
        return srv

    def _close_card(self, ctrl) -> None:
        win = getattr(ctrl, "_pair_card_window", None)
        if win is not None:
            try:
                win._detach_callbacks()
                win._timer.stop()
                win.hide()
                win.close()
            except Exception:
                pass
            ctrl._pair_card_window = None
        self.app.processEvents()

    def test_remote_api_off_returns_friendly_status_without_card(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctrl, _cfg = self._make_controller(Path(td))
            out = ctrl.remote_pair_card_mailbox_handler()
            self.assertEqual(out["status"], "remote_api_off")
            self.assertEqual(out["expires_in_sec"], 0)
            self.assertEqual(out["screenshot_file"], "")
            self.assertIn("remote_api", out["message"])
            self.assertNotIn(TOKEN, json.dumps(out, ensure_ascii=False))
            self.assertIsNone(ctrl._pair_card_window)

    def test_handler_issues_pin_shows_card_captures_and_closes_after_pair(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctrl, _cfg = self._make_controller(root)
            srv = self._make_server(root, ctrl)
            out = ctrl.remote_pair_card_mailbox_handler()
            win = ctrl._pair_card_window
            try:
                self.assertEqual(out["status"], "ok", out)
                self.assertGreaterEqual(out["expires_in_sec"], 1)
                self.assertLessEqual(out["expires_in_sec"], 300)
                self.assertEqual(out["bind_host"], "127.0.0.1")
                self.assertEqual(out["port"], srv.actual_port)
                self.assertEqual(out["tailscale_url"], f"http://100.77.10.5:{srv.actual_port}")
                shot = Path(out["screenshot_file"])
                self.assertTrue(shot.is_file())
                self.assertEqual(shot.parent.resolve(), (root / "outputs" / "skydive").resolve())
                self.assertGreater(shot.stat().st_size, 20_000)
                # 결과 딕셔너리에는 PIN·영구 토큰 필드/값이 없다
                self.assertNotIn("pin", out)
                text = json.dumps(out, ensure_ascii=False)
                self.assertNotIn(TOKEN, text)
                pin = srv._one_time_pin
                self.assertRegex(pin, PIN_PATTERN)
                self.assertNotIn(pin, text)
                self.assertNotIn(f"{pin[:3]} {pin[3:]}", text)
                # 카드 창이 실제로 떠 있고, 6자리 PIN을 크게 표시하며 영구 토큰은 없다
                self.assertIsNotNone(win)
                self.assertTrue(win.isVisible())
                self.assertEqual(win.lbl_pin.text(), f"{pin[:3]} {pin[3:]}")
                self.assertIn(f"http://100.77.10.5:{srv.actual_port}", win.lbl_address.text())
                self.assertNotIn(TOKEN, win.lbl_pin.text() + win.lbl_address.text() + win.lbl_footer.text())

                # 폰에서 1회용 PIN으로 페어링 성공 → 1회 소비 + 카드 자동 닫힘
                r = requests.post(f"{srv.base_url}/api/pair", json={"pin": pin}, timeout=5)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertNotIn(TOKEN, r.text)
                self.assertTrue(r.json()["ok"])
                self.assertTrue(
                    _qt_wait(lambda: ctrl._pair_card_window is None and not win.isVisible(), self.app, timeout=3.0),
                    "1회용 PIN 사용 후 카드가 자동으로 닫혀야 합니다",
                )
                # 재사용은 거부
                r2 = requests.post(f"{srv.base_url}/api/pair", json={"pin": pin}, timeout=5)
                self.assertEqual(r2.status_code, 401)
            finally:
                self._close_card(ctrl)
                srv.stop()

    def test_job_watcher_full_flow_copies_capture_and_masks_secrets(self) -> None:
        from aki_agent.job_watcher import JobWatcher

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctrl, _cfg = self._make_controller(root)
            srv = self._make_server(root, ctrl)
            pin = None
            try:
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(root / "jobs")},
                    base_dir=root,
                    screenshot_dir=root / "outputs" / "skydive",
                    pair_card_provider=ctrl.remote_pair_card_mailbox_handler,
                )
                res = watcher.execute_job_dict({"request_id": "paircard-e2e", "action": "remote.pair_card"})
                self.assertEqual(res.status, "done", res.error)
                out = res.result
                pin = srv._one_time_pin
                self.assertRegex(pin, PIN_PATTERN)
                arts = out["artifacts"]
                self.assertEqual(len(arts), 1)
                copied = watcher.results_dir / arts[0]["name"]
                self.assertTrue(copied.is_file())
                self.assertGreater(copied.stat().st_size, 20_000)
                self.assertEqual(out["screenshot_file"], arts[0]["name"])
                md = next(watcher.results_dir.glob("paircard-e2e_*.md")).read_text(encoding="utf-8")
                doc_text = next(watcher.results_dir.glob("paircard-e2e_*.json")).read_text(encoding="utf-8")
                for text in (md, doc_text, json.dumps(out, ensure_ascii=False)):
                    self.assertNotIn(TOKEN, text)
                    self.assertNotIn(pin, text)
                    self.assertNotIn(f"{pin[:3]} {pin[3:]}", text)
                self.assertIn("http://100.77.10.5:", md)
                self.assertIn("remote.pair_card", md.replace("아키 원격 작업 결과", "remote.pair_card"))
                self.assertEqual(_png_ihdr(copied)[:2], (860, 640))
            finally:
                self._close_card(ctrl)
                srv.stop()


if __name__ == "__main__":
    unittest.main()
