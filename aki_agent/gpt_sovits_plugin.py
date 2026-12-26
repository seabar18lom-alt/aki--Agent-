"""GPT-SoVITS v5 로컬 TTS API 연동 플러그인 (aki-agent v0.3).

사용법 요약:
1. PC에서 GPT-SoVITS v5를 실행하고 API 서버(`api_v2.py`, 기본 http://127.0.0.1:9880)를 켭니다.
   (또는 `go-webui.bat` 실행 후 별도로 API 서버를 띄웁니다.)
2. `config/agent.json`의 `voice.provider`를 `"gpt_sovits"`로 두고
   `voice.gpt_sovits.ref_audio_path`를 `assets/aki_ref_10s.wav`로 지정합니다.
3. 서버가 꺼져 있거나 타임아웃/오류가 나면 예외로 죽지 않고 `edge_tts`로 자동 폴백합니다.
   (폴백 사실은 로그와 SynthesisResult.detail에 명확히 표시됩니다.)
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

import requests

from aki_agent.voice import EdgeTTSAdapter, SynthesisResult, TTSAdapter

logger = logging.getLogger("aki_agent.voice")

DEFAULT_API_URL = "http://127.0.0.1:9880"
DEFAULT_TTS_PATH = "/tts"
DEFAULT_REF_AUDIO = "assets/aki_ref_10s.wav"


class GPTSoVITSError(RuntimeError):
    """GPT-SoVITS 호출 또는 응답 처리 오류."""


class GPTSoVITSUnavailableError(GPTSoVITSError):
    """GPT-SoVITS 서버가 꺼져 있거나 타임아웃/연결 실패."""


class GPTSoVITSAdapter(TTSAdapter):
    """로컬 GPT-SoVITS v5 `/tts` API 호출 어댑터 (실패 시 edge_tts 자동 폴백 옵션)."""

    name = "gpt_sovits"

    def __init__(
        self,
        api_url: str = DEFAULT_API_URL,
        tts_path: str = DEFAULT_TTS_PATH,
        ref_audio_path: str = DEFAULT_REF_AUDIO,
        prompt_text: str = "",
        text_lang: str = "ko",
        prompt_lang: str = "ko",
        text_split_method: str = "cut1",
        speed_factor: float = 1.0,
        media_type: str = "wav",
        timeout_sec: float = 120.0,
        connect_timeout_sec: float = 2.0,
        fallback_to_edge_tts: bool = True,
        edge_tts_fallback: TTSAdapter | None = None,
        edge_tts_options: dict[str, Any] | None = None,
        base_dir: str | Path | None = None,
        extra_params: dict[str, Any] | None = None,
        http_post: Callable[..., Any] | None = None,
        **options: Any,
    ) -> None:
        self.api_url = str(api_url).rstrip("/")
        self.tts_path = "/" + str(tts_path).lstrip("/")
        self.ref_audio_path = self._resolve_ref_path(ref_audio_path, base_dir)
        self.prompt_text = str(prompt_text or "")
        self.text_lang = str(text_lang or "ko")
        self.prompt_lang = str(prompt_lang or "ko")
        self.text_split_method = str(text_split_method or "cut1")
        self.speed_factor = float(speed_factor)
        self.media_type = str(media_type or "wav")
        self.timeout_sec = float(timeout_sec)
        self.connect_timeout_sec = float(connect_timeout_sec)
        self.fallback_to_edge_tts = bool(fallback_to_edge_tts)
        self.edge_tts_options = dict(edge_tts_options or {})
        self.fallback_adapter = edge_tts_fallback
        self.extra_params = dict(extra_params) if extra_params is not None else {"temperature": 1}
        self.options = options
        self._http_post = http_post or requests.post

    @staticmethod
    def _resolve_ref_path(raw: str | Path, base_dir: str | Path | None) -> Path:
        """상대 경로는 base_dir → 현재 작업 폴더 → 패키지 루트 순서로 찾는다."""
        p = Path(str(raw)).expanduser()
        if p.is_absolute():
            return p
        candidates: list[Path] = []
        if base_dir is not None:
            candidates.append(Path(base_dir) / p)
        candidates.append(Path.cwd() / p)
        candidates.append(Path(__file__).resolve().parent.parent / p)
        for cand in candidates:
            if cand.exists():
                return cand.resolve()
        # 아직 없는 경우: 첫 후보(설정 기준 경로)를 돌려주고 synthesize에서 오류 처리
        return candidates[0].resolve() if candidates else p.resolve()

    def _endpoint(self) -> str:
        return f"{self.api_url}{self.tts_path}"

    def _build_payload(self, text: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "text": text,
            "text_lang": self.text_lang,
            "ref_audio_path": str(self.ref_audio_path),
            "prompt_text": self.prompt_text,
            "prompt_lang": self.prompt_lang,
            "text_split_method": self.text_split_method,
            "batch_size": 1,
            "media_type": self.media_type,
            "streaming_mode": False,
            "speed_factor": self.speed_factor,
        }
        for key, val in self.extra_params.items():
            if val is not None:
                payload[str(key)] = val
        return payload

    def _edge_fallback(self) -> TTSAdapter | None:
        if self.fallback_adapter is not None:
            return self.fallback_adapter
        if not self.fallback_to_edge_tts:
            return None
        self.fallback_adapter = EdgeTTSAdapter(**self.edge_tts_options)
        return self.fallback_adapter

    def _delegate_edge(self, text: str, output_path: Path, exc: Exception) -> SynthesisResult:
        fb = self._edge_fallback()
        if fb is None:
            raise exc
        logger.warning(
            "[보이스 폴백] GPT-SoVITS 호출 실패(%s) → %s로 자동 폴백합니다.",
            exc,
            getattr(fb, "name", "edge_tts"),
        )
        result = fb.synthesize(text, output_path)
        result.used_fallback = True
        result.detail = (
            f"GPT-SoVITS 자동 폴백({type(exc).__name__}: {exc}) → {result.adapter_name}. "
            f"{result.detail}"
        ).strip()
        return result

    def synthesize(self, text: str, output_path: Path) -> SynthesisResult:
        text = str(text or "").strip()
        if not text:
            raise GPTSoVITSError("TTS로 읽을 텍스트가 비어 있습니다.")
        output_path = Path(output_path)

        if not self.ref_audio_path.exists():
            exc = GPTSoVITSError(
                f"GPT-SoVITS 레퍼런스 오디오를 찾을 수 없습니다: {self.ref_audio_path} "
                "(config/agent.json의 voice.gpt_sovits.ref_audio_path를 확인하세요.)"
            )
            return self._delegate_edge(text, output_path, exc)

        try:
            resp = self._http_post(
                self._endpoint(),
                json=self._build_payload(text),
                timeout=(self.connect_timeout_sec, self.timeout_sec),
            )
            resp.raise_for_status()
            content = resp.content
            content_type = ""
            headers = getattr(resp, "headers", None)
            if headers:
                content_type = str(headers.get("Content-Type", headers.get("content-type", ""))).lower()
            if not content:
                raise GPTSoVITSError("GPT-SoVITS 응답 본문이 비어 있습니다.")
            if "json" in content_type or content.lstrip()[:1] in (b"{", b"["):
                detail = ""
                try:
                    detail = str(resp.json())[:300]
                except Exception:
                    detail = content[:200].decode("utf-8", errors="replace")
                # 일부 버전은 오류를 200 + JSON으로 돌려준다.
                raise GPTSoVITSError(f"GPT-SoVITS가 오디오 대신 JSON을 반환했습니다: {detail}")
            if self.media_type == "wav" and not content.startswith(b"RIFF") and "audio" not in content_type:
                # 오디오로 보이지 않으면 오류로 간주해 폴백한다.
                snippet = content[:120].decode("utf-8", errors="replace")
                raise GPTSoVITSError(f"GPT-SoVITS 응답이 WAV 오디오 형식이 아닙니다: {snippet}")
        except Exception as exc:
            if isinstance(exc, requests.exceptions.Timeout) or isinstance(exc, TimeoutError):
                exc = GPTSoVITSUnavailableError(f"GPT-SoVITS 응답 타임아웃({self.timeout_sec:.0f}s): {exc}")
            elif isinstance(exc, (requests.exceptions.ConnectionError, ConnectionError, OSError)):
                exc = GPTSoVITSUnavailableError(
                    f"GPT-SoVITS 서버에 연결할 수 없습니다({self._endpoint()}): {exc}"
                )
            elif not isinstance(exc, GPTSoVITSError):
                exc = GPTSoVITSError(f"GPT-SoVITS 호출 실패: {exc}")
            logger.warning("[보이스] GPT-SoVITS 합성 실패: %s", exc)
            return self._delegate_edge(text, output_path, exc)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = output_path.with_suffix(output_path.suffix + ".part")
        tmp.write_bytes(content)
        tmp.replace(output_path)
        return SynthesisResult(
            text=text,
            output_path=output_path,
            adapter_name=self.name,
            used_fallback=False,
            detail=(
                f"url={self._endpoint()} ref={self.ref_audio_path.name} "
                f"lang={self.text_lang} prompt_lang={self.prompt_lang}"
            ),
        )
