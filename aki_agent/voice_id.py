"""aki-agent v1.4.0 — Voice ID(내 목소리 본인인증) 경량 로컬 화자 프로필.

오픈울트론의 '3문장 등록 → 화자 임베딩 → 코사인 유사도' UX만 참고했고 **원본 코드·모델은
전혀 가져오지 않았다.** `torch`·`onnxruntime`·`resemblyzer` 같은 무거운 의존성(수백 MB,
PyInstaller exe 폭증) 없이, 이미 설치된 `numpy`가 있으면 쓰고 없으면 표준 라이브러리만으로
동작하는 가벼운 스펙트럼 특징 벡터를 사용한다.

특징 벡터(경량 MFCC 유사):
- 32ms 프레임(16kHz에서 512샘플, 홉 16ms) + pre-emphasis + Hamming 창 + FFT.
- 포만트 구간(60~3500Hz) 20개 멜 대역 로그 에너지 → 프레임 평균 제거(입력 음량·채널
  이득 영향 완화) → DCT-II로 케프스트럼 계수 c1..c13 추출.
- 말소리 구간(프레임 에너지가 최대치의 일정 비율 이상)만 골라 계수별 평균·표준편차
  26차원 벡터로 만들고 L2 정규화.

한계(솔직히 안내):
- 신경망 화자 모델(WeSpeaker ResNet34 등)이 아니라 고전 스펙트럼 통계 특징이라
  녹음 환경·마이크·목 상태가 바뀌면 유사도가 흔들릴 수 있다. 같은 마이크·조용한 환경에서
  등록하고, 임계값(기본 0.70)은 설정 창에서 조정한다.
- 0.8초 미만의 짧은 발화는 판정 불가로 보고 통과시킨다(오탐 거부 방지).
- 프로필 파일에는 특징 벡터만 저장하며 원본 오디오·WAV는 저장하지 않는다.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

PROFILE_SCHEMA = "aki-agent-voice-id-profile"
PROFILE_VERSION = 1
FEATURE_VERSION = 1
DEFAULT_SAMPLE_RATE = 16000
DEFAULT_THRESHOLD = 0.70
MIN_THRESHOLD = 0.30
MAX_THRESHOLD = 0.98
DEFAULT_MIN_DURATION_SEC = 0.8
DEFAULT_PROFILE_PATH = "config/voice_profile.json"
DEFAULT_N_MELS = 20
DEFAULT_N_CEPS = 13
FMIN_HZ = 60.0
FMAX_HZ = 3500.0  # 포만트 구간(60~3500Hz) 중심 — 고역 잡음·기기 차이의 영향을 줄인다.

# 3문장 등록 안내 (설정 창 '음성 호출' 탭 · VOICE_ID_GUIDE_KO)
DEFAULT_ENROLL_SENTENCES: tuple[str, ...] = (
    "안녕 아키야, 나는 하연이야. 오늘도 잘 부탁해.",
    "아키야, 지금 몇 시야? 오늘 일정을 알려 줘.",
    "아키야, 내 목소리를 기억해 줘. 대답해 줘.",
)

VOICE_ID_GUIDE_KO = (
    "· 내 목소리 인증(Voice ID): 등록한 내 목소리로 '아키야'를 불렀을 때만 반응해요.\n"
    "· 등록은 조용한 곳에서, 평소 '아키야'라고 부르는 것과 같은 목소리·같은 마이크로 3문장을 읽어 주세요.\n"
    "· 경량 스펙트럼 특징(멜 에너지 + 케프스트럼 통계) 기반이라 신경망 화자 인식보다 정확도가 낮아요. "
    "환경이 바뀌면 유사도가 흔들릴 수 있으니 임계값(기본 0.70)을 조정하거나 다시 등록하세요.\n"
    "· 프로필에는 특징 벡터만 저장하고 원본 음성은 저장하지 않아요. 미등록 상태에서는 기존처럼 누구 목소리든 호출어에 반응합니다."
)

_THRESHOLD_LABEL_KO = "임계값(0.30~0.98, 높을수록 엄격)"


class VoiceIdError(RuntimeError):
    """Voice ID 오류 공통."""


class ProfileNotFoundError(VoiceIdError):
    """화자 프로필 파일이 없거나 읽을 수 없음."""


class InsufficientSpeechError(VoiceIdError):
    """말소리 구간이 없어 특징을 뽑을 수 없음."""


@dataclass(slots=True)
class VoiceIdConfig:
    """`config.voice_id` 설정. 기본은 꺼짐(`enabled=False`) — 미등록·미사용 시 기존 호출어 동작에 영향 0."""

    enabled: bool = False
    threshold: float = DEFAULT_THRESHOLD
    profile_path: str = DEFAULT_PROFILE_PATH
    min_duration_sec: float = DEFAULT_MIN_DURATION_SEC
    enroll_sentences: list[str] = field(default_factory=lambda: list(DEFAULT_ENROLL_SENTENCES))

    @classmethod
    def from_dict(cls, data: Any) -> "VoiceIdConfig":
        cfg = cls()
        if not isinstance(data, Mapping):
            return cfg
        enabled = data.get("enabled", cfg.enabled)
        if isinstance(enabled, str):
            cfg.enabled = enabled.strip().lower() in ("1", "true", "yes", "on", "y")
        elif isinstance(enabled, (bool, int, float)):
            cfg.enabled = bool(enabled)
        cfg.threshold = clamp_threshold(data.get("threshold", cfg.threshold))
        raw_path = str(data.get("profile_path", cfg.profile_path) or cfg.profile_path).strip()
        cfg.profile_path = raw_path or DEFAULT_PROFILE_PATH
        raw_min = data.get("min_duration_sec", cfg.min_duration_sec)
        try:
            min_val = float(raw_min)
            if math.isfinite(min_val) and min_val >= 0.0:
                cfg.min_duration_sec = min(10.0, max(0.0, min_val))
        except (TypeError, ValueError):
            pass
        raw_sents = data.get("enroll_sentences")
        if isinstance(raw_sents, (list, tuple)):
            cleaned = [str(s).strip() for s in raw_sents if str(s or "").strip()]
            if len(cleaned) >= 3:
                cfg.enroll_sentences = cleaned[:3]
        return cfg

    @classmethod
    def from_agent(cls, cfg: Any) -> "VoiceIdConfig":
        raw = getattr(cfg, "raw", None)
        if isinstance(raw, Mapping):
            return cls.from_dict(raw.get("voice_id"))
        if isinstance(cfg, Mapping):
            return cls.from_dict(cfg.get("voice_id"))
        return cls()

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "threshold": self.threshold,
            "profile_path": self.profile_path,
            "min_duration_sec": self.min_duration_sec,
            "enroll_sentences": list(self.enroll_sentences),
        }

    def resolve_profile_path(self, base_dir: str | Path) -> Path:
        p = Path(os.path.expanduser(str(self.profile_path or DEFAULT_PROFILE_PATH)))
        if p.is_absolute():
            return p
        return (Path(base_dir) / p).resolve()


def clamp_threshold(value: Any, default: float = DEFAULT_THRESHOLD) -> float:
    """임계값을 검증·클램프한다(0.30~0.98). 숫자가 아니거나 유한하지 않으면 기본값."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(num):
        return default
    return round(min(MAX_THRESHOLD, max(MIN_THRESHOLD, num)), 3)


def threshold_label(value: Any) -> str:
    return f"{_THRESHOLD_LABEL_KO}: {clamp_threshold(value):.2f}"


# ---------------------------------------------------------------------------
# 샘플 변환 · 유사도
# ---------------------------------------------------------------------------


def pcm16_to_float_samples(data: bytes | bytearray | memoryview | Sequence[int]) -> list[float]:
    """int16 PCM 바이트(또는 int16 샘플 시퀀스)를 -1.0~1.0 실수 샘플로 바꾼다."""
    if isinstance(data, (bytes, bytearray, memoryview)):
        raw = bytes(data)
        if len(raw) % 2:
            raw = raw[:-1]
        if not raw:
            return []
        import array

        arr = array.array("h")
        arr.frombytes(raw)
        if arr.itemsize != 2:  # pragma: no cover - 비정상 플랫폼 방어
            return []
        if os.sys.byteorder != "little":
            arr.byteswap()
        return [max(-1.0, min(1.0, s / 32768.0)) for s in arr]
    # 시퀀스는 int16 정수 샘플로 간주한다(리스너의 pcm16_bytes_to_samples 결과).
    out: list[float] = []
    for s in data:
        try:
            val = float(s)
        except (TypeError, ValueError):
            continue
        out.append(max(-1.0, min(1.0, val / 32768.0)))
    return out


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """두 벡터의 코사인 유사도(-1~1). 길이가 다르거나 0벡터면 0.0."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        try:
            fx = float(x)
            fy = float(y)
        except (TypeError, ValueError):
            return 0.0
        if not (math.isfinite(fx) and math.isfinite(fy)):
            return 0.0
        dot += fx * fy
        na += fx * fx
        nb += fy * fy
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / math.sqrt(na * nb)))


def _l2_normalize(vec: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(float(v) * float(v) for v in vec))
    if norm <= 1e-12:
        return [0.0 for _ in vec]
    return [round(float(v) / norm, 6) for v in vec]


# ---------------------------------------------------------------------------
# 특징 추출 (FFT → 멜 로그 에너지 → DCT 케프스트럼)
# ---------------------------------------------------------------------------


def _hz_to_mel(hz: float) -> float:
    return 2595.0 * math.log10(1.0 + hz / 700.0)


def _mel_to_hz(mel: float) -> float:
    return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)


def build_mel_filterbank(
    n_mels: int,
    n_bins: int,
    sample_rate: int,
    *,
    fmin: float = FMIN_HZ,
    fmax: float = FMAX_HZ,
) -> list[list[tuple[int, float]]]:
    """삼각형 멜 필터뱅크를 희소 형식 `[(bin, weight), ...]` 목록으로 만든다."""
    nyq = sample_rate / 2.0
    fmax_eff = min(float(fmax), nyq)
    fmin_eff = min(float(fmin), fmax_eff * 0.5)
    mel_min = _hz_to_mel(fmin_eff)
    mel_max = _hz_to_mel(fmax_eff)
    if n_mels <= 0 or n_bins <= 0 or mel_max <= mel_min:
        return []
    step = (mel_max - mel_min) / (n_mels + 1)
    centers = [_mel_to_hz(mel_min + step * (i + 1)) for i in range(n_mels)]
    edges = [mel_min] + [mel_min + step * (i + 1) for i in range(n_mels)] + [mel_max]
    hz_edges = [_mel_to_hz(e) for e in edges]
    bin_freqs = [i * nyq / (n_bins - 1) for i in range(n_bins)]
    filters: list[list[tuple[int, float]]] = []
    for m in range(n_mels):
        left, center, right = hz_edges[m], centers[m], hz_edges[m + 2]
        row: list[tuple[int, float]] = []
        for b, f in enumerate(bin_freqs):
            if f <= left or f >= right:
                continue
            if f <= center:
                w = (f - left) / max(1e-9, center - left)
            else:
                w = (right - f) / max(1e-9, right - center)
            if w > 0.0:
                row.append((b, w))
        if not row:
            nearest = min(range(n_bins), key=lambda b: abs(bin_freqs[b] - center))
            row.append((nearest, 1.0))
        filters.append(row)
    return filters


def _dct_matrix(n_mels: int, n_ceps: int) -> list[list[float]]:
    """DCT-II 행렬(c1..n_ceps, c0 제외) — 케프스트럼 계수 추출용."""
    mat: list[list[float]] = []
    for k in range(1, n_ceps + 1):
        scale = math.sqrt(2.0 / n_mels)
        mat.append([scale * math.cos(math.pi * k * (m + 0.5) / n_mels) for m in range(n_mels)])
    return mat


def _frame_setup(sample_rate: int):
    sr = int(sample_rate)
    frame_len = 1 << int(math.ceil(math.log2(max(256, int(sr * 0.032)))))
    hop = max(1, frame_len // 2)
    window = [0.54 - 0.46 * math.cos(2.0 * math.pi * i / max(1, frame_len - 1)) for i in range(frame_len)]
    return sr, frame_len, hop, window


def _preemphasized_frames(
    samples: Sequence[float], frame_len: int, hop: int, window: Sequence[float]
) -> list[list[float]]:
    n = len(samples)
    if n < frame_len:
        return []
    pre = [0.0] * n
    prev = 0.0
    for i in range(n):
        x = float(samples[i])
        pre[i] = x - 0.97 * prev
        prev = x
    frames: list[list[float]] = []
    for start in range(0, n - frame_len + 1, hop):
        frames.append([pre[start + i] * window[i] for i in range(frame_len)])
    return frames


def _select_voiced(frames: Sequence[Sequence[float]]) -> list[int]:
    """프레임 에너지가 최대치의 8% 이상인 말소리 구간 인덱스 목록."""
    if not frames:
        return []
    energies = [sum(x * x for x in fr) / len(fr) for fr in frames]
    max_e = max(energies)
    if max_e <= 1e-12:
        return []
    thr = max(1e-9, max_e * 0.08)
    voiced = [i for i, e in enumerate(energies) if e >= thr]
    # 아주 긴 녹음은 최대 400프레임으로 균등 샘플링해 계산량을 제한한다.
    if len(voiced) > 400:
        step = len(voiced) / 400.0
        voiced = [voiced[int(i * step)] for i in range(400)]
    return voiced


def _cepstra_stdlib(
    frames: Sequence[Sequence[float]],
    voiced: Sequence[int],
    frame_len: int,
    sample_rate: int,
    n_mels: int,
    n_ceps: int,
) -> list[list[float]]:
    n_bins = frame_len // 2 + 1
    filters = build_mel_filterbank(n_mels, n_bins, sample_rate)
    dct = _dct_matrix(n_mels, n_ceps)
    out: list[list[float]] = []
    for idx in voiced:
        fr = frames[idx]
        spec = _fft_radix2([complex(x, 0.0) for x in fr])
        power = [spec[b].real * spec[b].real + spec[b].imag * spec[b].imag for b in range(n_bins)]
        logmel: list[float] = []
        for row in filters:
            energy = 0.0
            for b, w in row:
                energy += power[b] * w
            logmel.append(math.log(max(energy, 1e-10)))
        mean_lm = sum(logmel) / len(logmel)
        centered = [v - mean_lm for v in logmel]
        ceps = [sum(centered[m] * row[m] for m in range(n_mels)) for row in dct]
        out.append(ceps)
    return out


def _fft_radix2(values: list[complex]) -> list[complex]:
    """순수 파이썬 반복형 radix-2 FFT (길이는 2의 거듭제곱)."""
    n = len(values)
    a = list(values)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            a[i], a[j] = a[j], a[i]
    length = 2
    while length <= n:
        ang = -2.0 * math.pi / length
        wlen = complex(math.cos(ang), math.sin(ang))
        half = length // 2
        for start in range(0, n, length):
            w = 1.0 + 0.0j
            for k in range(half):
                u = a[start + k]
                v = a[start + k + half] * w
                a[start + k] = u + v
                a[start + k + half] = u - v
                w *= wlen
        length <<= 1
    return a


def _cepstra_numpy(
    frames: Sequence[Sequence[float]],
    voiced: Sequence[int],
    frame_len: int,
    sample_rate: int,
    n_mels: int,
    n_ceps: int,
) -> list[list[float]]:
    import numpy as np  # lazy: numpy가 있을 때만 이 경로

    n_bins = frame_len // 2 + 1
    filters = build_mel_filterbank(n_mels, n_bins, sample_rate)
    fb = np.zeros((n_mels, n_bins), dtype=np.float64)
    for m, row in enumerate(filters):
        for b, w in row:
            fb[m, b] = w
    dct = np.asarray(_dct_matrix(n_mels, n_ceps), dtype=np.float64)
    arr = np.asarray([[float(x) for x in frames[i]] for i in voiced], dtype=np.float64)
    power = np.abs(np.fft.rfft(arr, axis=1)) ** 2
    logmel = np.log(np.maximum(power @ fb.T, 1e-10))
    logmel = logmel - logmel.mean(axis=1, keepdims=True)
    ceps = logmel @ dct.T
    return [[float(v) for v in row] for row in ceps]


def _numpy_available() -> bool:
    try:
        import numpy  # noqa: F401
    except Exception:  # pragma: no cover - 환경 의존
        return False
    return True


def extract_embedding(
    samples: Sequence[float],
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    *,
    backend: str = "auto",
    n_mels: int = DEFAULT_N_MELS,
    n_ceps: int = DEFAULT_N_CEPS,
) -> list[float]:
    """-1.0~1.0 실수 샘플에서 L2 정규화된 화자 특징 벡터(기본 26차원)를 뽑는다.

    말소리 구간이 없으면 `InsufficientSpeechError`.
    `backend`: "auto"(numpy 있으면 numpy, 없으면 stdlib) | "numpy" | "stdlib".
    """
    req = str(backend or "auto").strip().lower()
    if req == "auto":
        use_numpy = _numpy_available()
    elif req == "numpy":
        if not _numpy_available():
            raise VoiceIdError("numpy를 사용할 수 없습니다.")
        use_numpy = True
    elif req == "stdlib":
        use_numpy = False
    else:
        raise VoiceIdError(f"알 수 없는 backend: {backend}")
    if not samples:
        raise InsufficientSpeechError("음성 샘플이 비어 있습니다.")
    sr, frame_len, hop, window = _frame_setup(sample_rate)
    frames = _preemphasized_frames(samples, frame_len, hop, window)
    voiced = _select_voiced(frames)
    if not voiced:
        raise InsufficientSpeechError("말소리 구간을 찾지 못했습니다(너무 조용하거나 무음).")
    if use_numpy:
        ceps = _cepstra_numpy(frames, voiced, frame_len, sr, n_mels, n_ceps)
    else:
        ceps = _cepstra_stdlib(frames, voiced, frame_len, sr, n_mels, n_ceps)
    dim = n_ceps
    n_frames = len(ceps)
    means = [sum(row[k] for row in ceps) / n_frames for k in range(dim)]
    stds = [
        math.sqrt(max(0.0, sum((row[k] - means[k]) ** 2 for row in ceps) / n_frames)) for k in range(dim)
    ]
    return _l2_normalize(means + stds)


# ---------------------------------------------------------------------------
# 프로필
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SpeakerProfile:
    """3문장 등록으로 만든 화자 프로필(특징 벡터만 보관 — 원본 오디오 없음)."""

    embeddings: list[list[float]]
    centroid: list[float]
    sample_rate: int = DEFAULT_SAMPLE_RATE
    backend: str = "stdlib"
    n_mels: int = DEFAULT_N_MELS
    n_ceps: int = DEFAULT_N_CEPS
    created_at: str = ""
    updated_at: str = ""
    feature_version: int = FEATURE_VERSION

    @property
    def dim(self) -> int:
        return len(self.centroid)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PROFILE_SCHEMA,
            "version": PROFILE_VERSION,
            "feature_version": int(self.feature_version),
            "sample_rate": int(self.sample_rate),
            "backend": str(self.backend),
            "n_mels": int(self.n_mels),
            "n_ceps": int(self.n_ceps),
            "feature_dim": self.dim,
            "embeddings": [list(map(float, e)) for e in self.embeddings],
            "centroid": list(map(float, self.centroid)),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "SpeakerProfile":
        if not isinstance(data, Mapping) or data.get("schema") != PROFILE_SCHEMA:
            raise ProfileNotFoundError("Voice ID 프로필 형식이 아닙니다.")
        raw_embs = data.get("embeddings")
        raw_centroid = data.get("centroid")
        if not isinstance(raw_embs, list) or not raw_embs or not isinstance(raw_centroid, list) or not raw_centroid:
            raise ProfileNotFoundError("Voice ID 프로필에 특징 벡터가 없습니다.")
        embeddings: list[list[float]] = []
        for emb in raw_embs:
            if not isinstance(emb, list) or not emb:
                raise ProfileNotFoundError("Voice ID 프로필의 특징 벡터가 손상되었습니다.")
            try:
                embeddings.append([float(v) for v in emb])
            except (TypeError, ValueError) as exc:
                raise ProfileNotFoundError("Voice ID 프로필의 특징 벡터가 손상되었습니다.") from exc
        try:
            centroid = [float(v) for v in raw_centroid]
        except (TypeError, ValueError) as exc:
            raise ProfileNotFoundError("Voice ID 프로필의 중심 벡터가 손상되었습니다.") from exc
        if any(len(e) != len(centroid) for e in embeddings):
            raise ProfileNotFoundError("Voice ID 프로필 벡터 차원이 서로 다릅니다.")
        return cls(
            embeddings=embeddings,
            centroid=centroid,
            sample_rate=int(data.get("sample_rate", DEFAULT_SAMPLE_RATE) or DEFAULT_SAMPLE_RATE),
            backend=str(data.get("backend", "stdlib") or "stdlib"),
            n_mels=int(data.get("n_mels", DEFAULT_N_MELS) or DEFAULT_N_MELS),
            n_ceps=int(data.get("n_ceps", DEFAULT_N_CEPS) or DEFAULT_N_CEPS),
            created_at=str(data.get("created_at", "") or ""),
            updated_at=str(data.get("updated_at", "") or ""),
            feature_version=int(data.get("feature_version", FEATURE_VERSION) or FEATURE_VERSION),
        )

    def save(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(str(tmp_path), str(target))
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return target

    def similarity(self, embedding: Sequence[float]) -> float:
        """등록 문장 임베딩들·중심 벡터와의 코사인 유사도 중 최댓값."""
        best = cosine_similarity(embedding, self.centroid)
        for emb in self.embeddings:
            best = max(best, cosine_similarity(embedding, emb))
        return best

    def centroid_similarity(self, embedding: Sequence[float]) -> float:
        return cosine_similarity(embedding, self.centroid)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load_profile(path: str | Path) -> SpeakerProfile | None:
    """프로필 파일을 읽는다. 없으면 None, 손상됐으면 None(크래시 없음)."""
    p = Path(path)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        return SpeakerProfile.from_dict(data)
    except ProfileNotFoundError:
        return None


def delete_profile(path: str | Path) -> bool:
    """프로필 파일을 지운다. 지웠으면 True, 이미 없으면 False."""
    p = Path(path)
    try:
        if p.is_file():
            p.unlink()
            return True
    except OSError:
        return False
    return False


def profile_info(path: str | Path) -> dict[str, Any]:
    """설정 UI·HUD 표시용 프로필 요약(등록 여부·생성 시각·문장 수)."""
    prof = load_profile(path)
    if prof is None:
        return {"exists": False, "path": str(path), "sentences": 0, "created_at": "", "dim": 0}
    return {
        "exists": True,
        "path": str(path),
        "sentences": len(prof.embeddings),
        "created_at": prof.created_at,
        "updated_at": prof.updated_at,
        "dim": prof.dim,
        "backend": prof.backend,
    }


def register_profile(
    samples_list: Sequence[Sequence[float]],
    *,
    profile_path: str | Path,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    backend: str = "auto",
    n_mels: int = DEFAULT_N_MELS,
    n_ceps: int = DEFAULT_N_CEPS,
    existing: SpeakerProfile | None = None,
) -> tuple[SpeakerProfile, dict[str, Any]]:
    """3문장(또는 그 이상) 샘플에서 임베딩을 만들어 프로필 파일로 저장한다.

    반환: (프로필, 요약 dict: self-similarity 평균/최소, backend, 문장별 길이).
    모든 문장이 최소 1개 이상의 말소리 구간을 가져야 하며, 부족하면 InsufficientSpeechError.
    """
    if not samples_list or len([s for s in samples_list if s]) < 1:
        raise InsufficientSpeechError("등록할 음성 샘플이 없습니다.")
    req = str(backend or "auto").strip().lower()
    if req not in ("auto", "numpy", "stdlib"):
        raise VoiceIdError(f"알 수 없는 backend: {backend}")
    if req == "numpy" and not _numpy_available():
        raise VoiceIdError("numpy를 사용할 수 없습니다.")
    used_backend = "numpy" if (req in ("auto", "numpy") and _numpy_available()) else "stdlib"
    embeddings: list[list[float]] = []
    durations: list[float] = []
    for i, samples in enumerate(samples_list):
        if not samples:
            raise InsufficientSpeechError(f"{i + 1}번째 문장 녹음이 비어 있습니다.")
        emb = extract_embedding(samples, sample_rate, backend=used_backend, n_mels=n_mels, n_ceps=n_ceps)
        embeddings.append(emb)
        durations.append(round(len(samples) / float(sample_rate), 2))
    dim = len(embeddings[0])
    centroid = _l2_normalize([sum(e[k] for e in embeddings) / len(embeddings) for k in range(dim)])
    now = _utc_now_iso()
    created = (existing.created_at if existing is not None and existing.created_at else now)
    profile = SpeakerProfile(
        embeddings=embeddings,
        centroid=centroid,
        sample_rate=int(sample_rate),
        backend=used_backend,
        n_mels=n_mels,
        n_ceps=n_ceps,
        created_at=created,
        updated_at=now,
    )
    profile.save(profile_path)
    self_sims = [
        cosine_similarity(embeddings[i], centroid) for i in range(len(embeddings))
    ]
    summary = {
        "sentences": len(embeddings),
        "backend": used_backend,
        "dim": dim,
        "durations": durations,
        "self_similarity_avg": round(sum(self_sims) / len(self_sims), 4),
        "self_similarity_min": round(min(self_sims), 4),
        "profile_path": str(profile_path),
    }
    return profile, summary


# ---------------------------------------------------------------------------
# 검증
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class VoiceVerificationResult:
    accepted: bool
    reason: str  # matched | mismatch | too_short | no_speech | disabled | no_profile | error
    score: float | None = None
    threshold: float = DEFAULT_THRESHOLD
    duration_sec: float = 0.0
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "reason": self.reason,
            "score": self.score,
            "threshold": self.threshold,
            "duration_sec": self.duration_sec,
            "detail": self.detail,
        }


def verify_samples(
    samples: Sequence[float],
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    profile: SpeakerProfile | None,
    threshold: Any = DEFAULT_THRESHOLD,
    min_duration_sec: float = DEFAULT_MIN_DURATION_SEC,
    backend: str = "auto",
    n_mels: int = DEFAULT_N_MELS,
    n_ceps: int = DEFAULT_N_CEPS,
) -> VoiceVerificationResult:
    """실수 샘플 한 발화를 프로필과 비교해 본인 여부를 판정한다.

    - 프로필이 없으면 통과(no_profile — 미등록 시 기존 호출어 동작 유지).
    - 발화가 `min_duration_sec`보다 짧으면 판정 불가로 통과(too_short).
    - 말소리 구간이 없으면 통과(no_speech).
    - 그 외에는 코사인 유사도 >= 임계값이면 통과(matched), 아니면 거부(mismatch).
    """
    thr = clamp_threshold(threshold)
    if profile is None:
        return VoiceVerificationResult(
            accepted=True, reason="no_profile", threshold=thr, detail="Voice ID 프로필이 등록되어 있지 않아 통과했어요."
        )
    dur = len(samples) / float(sample_rate) if sample_rate else 0.0
    if dur < float(min_duration_sec):
        return VoiceVerificationResult(
            accepted=True,
            reason="too_short",
            threshold=thr,
            duration_sec=round(dur, 2),
            detail=f"발화가 {dur:.2f}초로 짧아 판정을 건너뛰고 통과했어요(기준 {float(min_duration_sec):.1f}초).",
        )
    try:
        emb = extract_embedding(samples, sample_rate, backend=backend, n_mels=n_mels, n_ceps=n_ceps)
    except InsufficientSpeechError as exc:
        return VoiceVerificationResult(
            accepted=True,
            reason="no_speech",
            threshold=thr,
            duration_sec=round(dur, 2),
            detail=f"말소리 구간이 없어 판정을 건너뛰고 통과했어요: {exc}",
        )
    except Exception as exc:  # noqa: BLE001 - 검증 오류는 차단보다 통과 쪽이 안전(미응답 방지)
        return VoiceVerificationResult(
            accepted=True,
            reason="error",
            threshold=thr,
            duration_sec=round(dur, 2),
            detail=f"Voice ID 검증 중 오류로 통과했어요: {exc}",
        )
    if len(emb) != profile.dim:
        return VoiceVerificationResult(
            accepted=True,
            reason="error",
            threshold=thr,
            duration_sec=round(dur, 2),
            detail="프로필 차원과 현재 특징 차원이 달라 판정을 건너뛰고 통과했어요(다시 등록 필요).",
        )
    score = profile.similarity(emb)
    accepted = score >= thr
    return VoiceVerificationResult(
        accepted=accepted,
        reason="matched" if accepted else "mismatch",
        score=round(score, 4),
        threshold=thr,
        duration_sec=round(dur, 2),
        detail=(
            f"내 목소리 일치(유사도 {score:.3f} ≥ 임계값 {thr:.2f})"
            if accepted
            else f"다른 목소리로 판단해 무시했어요(유사도 {score:.3f} < 임계값 {thr:.2f})"
        ),
    )


class VoiceIdVerifier:
    """호출어 리스너에 끼우는 검증기 — int16 샘플을 받아 판정 결과를 돌려준다."""

    def __init__(
        self,
        profile: SpeakerProfile | None,
        *,
        threshold: Any = DEFAULT_THRESHOLD,
        min_duration_sec: float = DEFAULT_MIN_DURATION_SEC,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        backend: str = "auto",
    ) -> None:
        self.profile = profile
        self.threshold = clamp_threshold(threshold)
        self.min_duration_sec = float(min_duration_sec)
        self.sample_rate = int(sample_rate)
        self.backend = backend

    def __call__(self, samples: Sequence[int] | Sequence[float], sample_rate: int | None = None) -> VoiceVerificationResult:
        sr = int(sample_rate or self.sample_rate)
        floats = pcm16_to_float_samples(samples)
        return verify_samples(
            floats,
            sample_rate=sr,
            profile=self.profile,
            threshold=self.threshold,
            min_duration_sec=self.min_duration_sec,
            backend=self.backend,
        )


def build_verifier_from_config(
    voice_cfg: Any,
    base_dir: str | Path,
    *,
    backend: str = "auto",
) -> tuple[VoiceIdVerifier | None, dict[str, Any]]:
    """`config.voice_id` 설정으로 검증기를 만든다.

    - 비활성이면 (None, 상태) — 기존 호출어 동작에 영향 없음.
    - 활성인데 프로필이 없으면 (검증기(None) → 통과, 상태).
    """
    cfg = voice_cfg if isinstance(voice_cfg, VoiceIdConfig) else VoiceIdConfig.from_dict(voice_cfg)
    if not cfg.enabled:
        return None, {"enabled": False, "profile_registered": False, "detail": "Voice ID 꺼짐"}
    prof_path = cfg.resolve_profile_path(base_dir)
    profile = load_profile(prof_path)
    verifier = VoiceIdVerifier(
        profile,
        threshold=cfg.threshold,
        min_duration_sec=cfg.min_duration_sec,
        backend=backend,
    )
    info = {
        "enabled": True,
        "profile_registered": profile is not None,
        "threshold": cfg.threshold,
        "profile_path": str(prof_path),
        "detail": (
            f"Voice ID ON (프로필 등록됨 · 임계값 {cfg.threshold:.2f})"
            if profile is not None
            else "Voice ID ON이지만 프로필이 아직 없어요 — 통과 모드(등록 필요)"
        ),
    }
    return verifier, info
