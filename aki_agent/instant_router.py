"""aki-agent v1.3.0 — LLM 호출 없이 즉답하는 즉시 라우터(InstantRouter).

0.1초 안에 처리 가능한 짧은 한국어/영어 질문을 정규식으로 감지해 아래를 바로 답한다.
- 현재 시각 / 오늘 날짜·요일
- CPU / RAM / GPU / VRAM 실시간 사용량(읽기 전용, `system_stats.py`)
- 지금 선택된 Ollama 모델명, 설치된 모델 목록(`ollama_models.py`)

매칭되지 않거나 내부 오류가 나면 `None`을 반환해 `Brain.chat`의 기존 LLM 흐름으로 폴백한다.
`Brain.__init__`은 `brain.instant_router` 설정이 있을 때만(예시 설정에 포함) 이 라우터를 켠다.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping

from aki_agent.ollama_models import (
    DEFAULT_OLLAMA_HOST,
    list_ollama_models,
    needs_vram_warning,
    vram_warning_ko,
)
from aki_agent.system_stats import (
    SystemStatsProvider,
    collect_battery_status,
    collect_disk_stats,
    collect_network_summary,
    collect_top_processes,
    format_battery_ko,
    format_disk_stats_ko,
    format_network_info_ko,
    format_stats_ko,
    format_top_processes_ko,
)

# v1.16.0: 64 → 96자(실기기 저장공간·네트워크 질문 같은 긴 한 문장도 즉답)
MAX_INSTANT_CHARS = 96
DEFAULT_MODEL_FALLBACK = "qwen2.5:7b"
_WEEKDAY_KO = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")

_TRAILING_PUNCT_RE = re.compile(r"[\s?!.~…ㅋㅎ]+$")
_MULTI_SPACE_RE = re.compile(r"\s+")

_TIME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:지금|현재)\s*(?:몇\s*시(?!간)|시각|시간(?:이|은|좀)?\s*(?:어때|어떄|알려|뭐|몇|되|이야|인지|돼))"
    ),
    re.compile(r"몇\s*시(?:야|지|냐|인가요|인지|예요|에요|죠|임|입니까)$"),
    re.compile(r"^(?:지금\s*)?시간\s*(?:좀\s*)?(?:알려줘|알려|뭐야|뭐지|몇\s*시)"),
    re.compile(
        r"(?:what\s+time\s+is\s+it|what(?:'s|\s+is)\s+the\s+time|current\s+time|time\s+now|tell\s+me\s+the\s+time)",
        re.IGNORECASE,
    ),
)

_DATE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:오늘|현재|지금)\s*(?:날짜|며칠|몇\s*월\s*(?:몇\s*일|며칠)|몇\s*일(?:이야|이지|이에요|인가요|이냐|인지)?|무슨\s*요일|요일)"
    ),
    re.compile(r"오늘\s*(?:이)?\s*(?:무슨\s*요일|몇\s*요일)"),
    re.compile(r"^(?:날짜|요일)\s*(?:뭐야|뭐지|뭐|알려줘|알려)$"),
    re.compile(r"^며칠(?:이야|이지|이에요|인가요|입니까)$"),
    # v1.16.0: '몇 월 며칠이야' 처럼 '오늘' 없이 묻는 날짜 표현
    re.compile(r"^(?:지금\s*)?몇\s*월\s*(?:몇\s*일|며칠)(?:이야|이지|이에요|인가요|입니까)?$"),
    re.compile(
        r"(?:today'?s?\s+date|what(?:'s|\s+is)\s+(?:the\s+|today'?s?\s+)?date|what\s+day\s+is\s+(?:it|today)|today'?s?\s+day|current\s+date|what\s+date\s+is\s+it)",
        re.IGNORECASE,
    ),
)

_INSTALLED_MODEL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:설치된|받아\s*둔)\s*(?:ollama\s*)?모델"),
    re.compile(r"(?:ollama\s*)?모델\s*(?:목록|리스트)"),
    re.compile(r"모델\s*(?:이)?\s*(?:뭐가?\s*있|무엇이?\s*있|전부|전체)"),
    re.compile(r"^(?:ollama)\s*(?:모델)?\s*(?:목록|리스트|list)$", re.IGNORECASE),
    re.compile(
        r"(?:installed|available)\s+(?:ollama\s+)?models?|(?:list|show)\s+(?:the\s+)?(?:ollama\s+)?models?",
        re.IGNORECASE,
    ),
)

_MODEL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:지금|현재|요즘)\s*(?:무슨|어떤|뭐|뭔|몇)\s*(?:ollama\s*)?모델"),
    re.compile(r"(?:무슨|어떤|뭐|뭔)\s*(?:ollama\s*)?모델\s*(?:을|를)?\s*(?:쓰|사용)"),
    re.compile(r"(?:쓰|사용)고\s*있는\s*(?:ollama\s*)?모델"),
    re.compile(r"(?:ollama\s*)?모델\s*(?:은|이|을|를)?\s*(?:뭐|무엇|뭘)\s*(?:쓰|사용)"),
    re.compile(r"(?:선택된|현재|지금)\s*(?:ollama\s*)?모델"),
    re.compile(r"ollama\s*모델\s*(?:이름|뭐|무엇|알려)"),
    re.compile(
        r"(?:what|which)\s+(?:ollama\s+)?model\s+(?:are\s+you\s+|is\s+|am\s+i\s+)?(?:currently\s+)?(?:using|used|selected|running|loaded)",
        re.IGNORECASE,
    ),
    re.compile(r"(?:current|selected)\s+(?:ollama\s+)?model", re.IGNORECASE),
)

_CPU_RE = re.compile(r"(?<![a-z0-9])cpu(?![a-z0-9])|씨피유|프로세서", re.IGNORECASE)
_RAM_RE = re.compile(r"(?<![a-z0-9])(?:ram|memory)(?![a-z0-9])|램|메모리", re.IGNORECASE)
_GPU_RE = re.compile(
    r"(?<![a-z0-9])(?:gpu|vram|nvidia)(?![a-z0-9])|지포스|그래픽\s*카드|브이램|비디오\s*램",
    re.IGNORECASE,
)
_SYSTEM_ALL_RE = re.compile(
    r"시스템\s*상태|컴퓨터\s*상태|pc\s*상태|리소스|"
    r"system\s+(?:status|stats|usage|resources?)|(?:pc|computer)\s+(?:status|stats|usage)|"
    r"how(?:'s|\s+is)\s+my\s+(?:pc|computer|system)",
    re.IGNORECASE,
)

_STATS_MARKERS = (
    "상태",
    "사용",
    "쓰",
    "써",
    "남",
    "여유",
    "얼마",
    "확인",
    "알려",
    "보여",
    "어때",
    "어떄",
    "점유",
    "부하",
    "현황",
    "리소스",
    "돌아",
    "running",
    "how much",
    "usage",
    "used",
    "status",
    "free",
    "available",
    "percent",
    "%",
    "load",
    "remaining",
    "left",
)

# v1.16.0: 저장공간·네트워크·프로세스·배터리 즉답 패턴
_DISK_RE = re.compile(
    r"저장\s*공간|저장\s*용량|저장소|디스크|드라이브|하드\s*디스크|하드디스크|(?<![a-z])ssd(?![a-z])|(?<![a-z])hdd(?![a-z])|[a-z]:\\",
    re.IGNORECASE,
)
_DISK_QUERY_MARKERS = (
    "알려",
    "보여",
    "확인",
    "어때",
    "얼마",
    "남",
    "총",
    "전체",
    "공간",
    "용량",
    "현황",
    "상태",
    "쓰",
    "크기",
    "부족",
    "free",
    "total",
    "space",
    "used",
)
_NET_RE = re.compile(
    r"아이피|(?<![a-z])ip(?![a-z])|ip\s*주소|네트워크\s*(?:주소|정보|상태|ip)|와이파이|wi-?fi|무선\s*랜|테일스케일|tailscale",
    re.IGNORECASE,
)
_NET_MARKERS = ("알려", "뭐", "무엇", "주소", "확인", "상태", "어때", "보여", "몇", "있어", "쓰", "연결", "멀이")
_PROC_RE = re.compile(
    r"실행\s*중인?\s*(?:프로세스|프로그램)|프로세스\s*(?:목록|알려|뭐|확인|보여|현황)|끌고\s*있는\s*(?:프로세스|프로그램)|top\s*프로세스|메모리\s*많이\s*쓰는",
    re.IGNORECASE,
)
_BATTERY_RE = re.compile(r"배터리|battery", re.IGNORECASE)
# v1.16.0: GPU/CPU/RAM의 '사용량%'가 아닌 속성 질문(온도·코어 수·모델명 등)은 즉답 보류 → 상세 조회 경로
_STATS_ATTR_RE = re.compile(
    r"온도|코어|클럭|모델\s*명|제조사|드라이버|세대|소켓|사양|속도|타입|이름|몇\s*코어|어떤\s*(?:gpu|cpu|ram)|무슨\s*(?:gpu|cpu|ram)",
    re.IGNORECASE,
)

_COMPLEX_KO = ("왜", "어떻게", "추천", "비교", "차이", "그리고", "그러면", "그럼 ", "또한", "설명해")
_COMPLEX_EN_RE = re.compile(
    r"\b(?:why|how\s+(?:do|to|can|does|should)|recommend|compare|explain|and\s+also)\b", re.IGNORECASE
)


@dataclass(slots=True)
class InstantAnswer:
    """즉답 결과(LLM 호출 없음)."""

    text: str
    intent: str
    elapsed_ms: float = 0.0


def _normalize(text: str) -> str:
    cleaned = str(text or "").strip()
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned)
    return _TRAILING_PUNCT_RE.sub("", cleaned).strip()


def _format_time_ko(now: datetime) -> str:
    ampm = "오전" if now.hour < 12 else "오후"
    hour12 = now.hour % 12 or 12
    if now.minute == 0:
        return f"{ampm} {hour12}시 정각"
    return f"{ampm} {hour12}시 {now.minute}분"


class InstantRouter:
    """짧은 질문을 LLM 없이 분류·즉답한다. 실패·비매칭은 None(→ LLM 폴백)."""

    def __init__(
        self,
        *,
        stats_provider: SystemStatsProvider | None = None,
        now_provider: Callable[[], datetime] | None = None,
        model_provider: Callable[[], str] | None = None,
        ollama_lister: Callable[[], tuple[list[Any], str]] | None = None,
        clock: Callable[[], float] | None = None,
        disk_collector: Callable[[], list[dict[str, Any]]] | None = None,
        network_collector: Callable[[], list[dict[str, Any]]] | None = None,
        process_collector: Callable[[], list[dict[str, Any]]] | None = None,
        battery_collector: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._stats = stats_provider or SystemStatsProvider()
        self._now = now_provider or (lambda: datetime.now().astimezone())
        self._model_provider = model_provider
        self._ollama_lister = ollama_lister
        self._clock = clock or time.perf_counter
        self._disk_collector = disk_collector or collect_disk_stats
        self._network_collector = network_collector or collect_network_summary
        self._process_collector = process_collector or (lambda: collect_top_processes(5))
        self._battery_collector = battery_collector or collect_battery_status

    def _elapsed_ms(self, started: float) -> float:
        try:
            return round((self._clock() - started) * 1000.0, 2)
        except Exception:
            return 0.0

    def _current_model(self) -> str:
        if self._model_provider is None:
            return DEFAULT_MODEL_FALLBACK
        name = str(self._model_provider() or "").strip()
        return name or DEFAULT_MODEL_FALLBACK

    def route(self, text: str) -> InstantAnswer | None:
        raw = str(text or "").strip()
        if not raw or len(raw) > MAX_INSTANT_CHARS:
            return None
        started = self._clock()
        norm = _normalize(raw)
        if not norm:
            return None
        if any(marker in norm for marker in _COMPLEX_KO) or _COMPLEX_EN_RE.search(norm):
            return None
        if norm.count("?") >= 2:
            return None

        try:
            answer = self._route_inner(norm)
        except Exception:
            # 즉답 경로의 어떤 문제도 대화를 막지 않는다 → 기존 LLM 흐름으로 폴백
            return None
        if answer is None:
            return None
        answer.elapsed_ms = self._elapsed_ms(started)
        return answer

    def _route_inner(self, norm: str) -> InstantAnswer | None:
        # 1) 시각/날짜
        want_time = any(p.search(norm) for p in _TIME_PATTERNS)
        want_date = any(p.search(norm) for p in _DATE_PATTERNS)
        if want_time or want_date:
            now = self._now()
            weekday = _WEEKDAY_KO[now.weekday()]
            time_text = _format_time_ko(now)
            if want_time and want_date:
                return InstantAnswer(
                    text=f"지금은 {now.year}년 {now.month}월 {now.day}일 {weekday} {time_text}이에요.",
                    intent="datetime",
                )
            if want_time:
                return InstantAnswer(text=f"지금은 {time_text}이에요.", intent="time")
            return InstantAnswer(
                text=f"오늘은 {now.year}년 {now.month}월 {now.day}일 {weekday}이에요.", intent="date"
            )

        # 2) 설치된 Ollama 모델 목록
        if any(p.search(norm) for p in _INSTALLED_MODEL_PATTERNS):
            if self._ollama_lister is None:
                return None
            models, _status = self._ollama_lister()
            items: list[str] = []
            for m in models or []:
                if isinstance(m, Mapping):
                    name = str(m.get("name", "") or "").strip()
                    size_text = str(m.get("size_text", "") or "").strip()
                else:
                    name = str(getattr(m, "name", m) or "").strip()
                    size_text = str(getattr(m, "size_text", "") or "").strip()
                if not name:
                    continue
                items.append(f"{name} ({size_text})" if size_text else name)
            if not items:
                return None
            current = self._current_model()
            text = f"Ollama에 설치된 모델은 {len(items)}개예요: " + ", ".join(items) + "."
            if current:
                text += f" 지금 쓰는 모델은 '{current}'이에요."
            return InstantAnswer(text=text, intent="installed_models")

        # 3) 현재 선택된 Ollama 모델
        if any(p.search(norm) for p in _MODEL_PATTERNS):
            name = self._current_model()
            text = f"지금 쓰고 있는 Ollama 모델은 '{name}'이에요."
            if needs_vram_warning(name):
                text += "\n" + vram_warning_ko(name)
            return InstantAnswer(text=text, intent="model")

        # 4) v1.16.0: 저장공간(디스크) 질문 — 승인(shell.exec) 없이 즉답
        low = norm.lower()
        if _DISK_RE.search(norm) and any(m in low for m in _DISK_QUERY_MARKERS):
            disks = self._disk_collector()
            return InstantAnswer(text=format_disk_stats_ko(disks), intent="disks")

        # 5) v1.16.0: 활성 IP/네트워크 질문
        if _NET_RE.search(norm) and any(m in low for m in _NET_MARKERS) and not _COMPLEX_EN_RE.search(norm):
            entries = self._network_collector()
            return InstantAnswer(text=format_network_info_ko(entries), intent="network")

        # 6) v1.16.0: 실행 중 프로세스 Top 5
        if _PROC_RE.search(norm):
            items = self._process_collector()
            return InstantAnswer(text=format_top_processes_ko(items), intent="processes")

        # 7) v1.16.0: 배터리(데스크톱 안내 포함)
        if _BATTERY_RE.search(norm) and any(m in low for m in ("알려", "상태", "얼마", "남", "있어", "어때", "확인", "%", "몇")):
            status = self._battery_collector()
            return InstantAnswer(text=format_battery_ko(status), intent="battery")

        # 8) 시스템 상태(CPU/RAM/GPU/VRAM 사용량) — 속성 질문(온도·코어 등)은 오라우팅 방지를 위해 보류
        targets = self._detect_stats_targets(norm)
        if targets is not None:
            if _STATS_ATTR_RE.search(norm):
                return None
            want_cpu, want_ram, want_gpu = targets
            stats = self._stats.get(include_cpu=want_cpu, include_ram=want_ram, include_gpu=want_gpu)
            text = format_stats_ko(stats, want_cpu=want_cpu, want_ram=want_ram, want_gpu=want_gpu)
            return InstantAnswer(text=text, intent="stats")

        return None

    @staticmethod
    def _detect_stats_targets(norm: str) -> tuple[bool, bool, bool] | None:
        low = norm.lower()
        if not any(marker in low for marker in _STATS_MARKERS):
            return None
        all_hit = bool(_SYSTEM_ALL_RE.search(norm))
        cpu = bool(_CPU_RE.search(norm))
        ram = bool(_RAM_RE.search(norm))
        gpu = bool(_GPU_RE.search(norm))
        if cpu or ram or gpu:
            return (cpu or all_hit, ram or all_hit, gpu or all_hit)
        if all_hit:
            return (True, True, True)
        return None


def build_instant_router_from_config(
    brain_cfg: Mapping[str, Any] | None,
    *,
    now_provider: Callable[[], datetime] | None = None,
    stats_provider: SystemStatsProvider | None = None,
    model_provider: Callable[[], str] | None = None,
    ollama_lister: Callable[[], tuple[list[Any], str]] | None = None,
    clock: Callable[[], float] | None = None,
) -> InstantRouter:
    """`brain` 설정 dict에서 InstantRouter를 만든다(설정 없으면 안전한 기본값)."""
    cfg: Mapping[str, Any] = brain_cfg if isinstance(brain_cfg, Mapping) else {}
    ir_cfg = cfg.get("instant_router") if isinstance(cfg.get("instant_router"), Mapping) else {}
    ttl_raw = ir_cfg.get("system_stats_cache_ttl_sec", 2.0) if isinstance(ir_cfg, Mapping) else 2.0
    try:
        ttl = float(ttl_raw)
    except (TypeError, ValueError):
        ttl = 2.0
    timeout_raw = ir_cfg.get("nvidia_smi_timeout_sec", 2.0) if isinstance(ir_cfg, Mapping) else 2.0
    try:
        gpu_timeout = max(0.2, float(timeout_raw))
    except (TypeError, ValueError):
        gpu_timeout = 2.0
    list_timeout_raw = ir_cfg.get("ollama_list_timeout_sec", 0.8) if isinstance(ir_cfg, Mapping) else 0.8
    try:
        list_timeout = max(0.2, float(list_timeout_raw))
    except (TypeError, ValueError):
        list_timeout = 0.8

    host = str(cfg.get("ollama_host", DEFAULT_OLLAMA_HOST) or DEFAULT_OLLAMA_HOST)

    if stats_provider is None:
        stats_provider = SystemStatsProvider(ttl_s=max(0.0, ttl), timeout_s=gpu_timeout)

    if ollama_lister is None:
        ollama_lister = lambda: list_ollama_models(host, timeout_s=list_timeout)

    if model_provider is None:

        def _live_model_name() -> str:
            return str(cfg.get("ollama_model", DEFAULT_MODEL_FALLBACK) or DEFAULT_MODEL_FALLBACK)

        model_provider = _live_model_name

    return InstantRouter(
        stats_provider=stats_provider,
        now_provider=now_provider,
        model_provider=model_provider,
        ollama_lister=ollama_lister,
        clock=clock,
    )
