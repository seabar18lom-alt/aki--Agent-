"""aki-agent v1.3.0 — 로컬 Ollama 설치 모델 목록 조회 · 12GB VRAM 경고 · 모델 전환 저장.

- 목록: `http://127.0.0.1:11434/api/tags` 우선, 실패하면 `ollama list` CLI로 폴백한다.
- 전환: `config/agent.json`의 `brain.ollama_model`만 원자적으로 교체 저장한다.
  다른 설정(음성 가중치·호출어·우체통 등)은 그대로 보존하고, 손상된 JSON은 덮어쓰지 않는다.
- 14b 이상 또는 파일 크기 8GB 초과 모델은 RTX 3060 12GB 실측 근거로 경고한다:
  `qwen2.5:14b-instruct-q4_K_M` 여유 VRAM 79 MiB · 약 31 tok/s,
  `qwen2.5:7b` 여유 VRAM 3,816 MiB · 약 61 tok/s.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from aki_agent.config import ConfigError

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_LIST_TIMEOUT_S = 1.5
VRAM_WARN_BYTES = 8 * 1024 ** 3  # 8GB 초과
VRAM_WARN_PARAM_B = 14.0

_creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,119}$")
_SIZE_TEXT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB|K|M|G|T)?$", re.IGNORECASE)
_PARAM_B_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*b(?![a-z0-9])", re.IGNORECASE)
_SIZE_UNITS = {"B": 1, "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4}


@dataclass(slots=True)
class OllamaModelInfo:
    """로컬 Ollama에 설치된 모델 한 개의 메타데이터."""

    name: str
    size_bytes: int = 0
    size_text: str = ""
    parameter_size: str = ""
    family: str = ""
    modified_at: str = ""
    source: str = "api"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "size_bytes": self.size_bytes,
            "size_text": self.size_text,
            "parameter_size": self.parameter_size,
            "family": self.family,
            "modified_at": self.modified_at,
            "source": self.source,
        }


def format_size_text(size_bytes: int | float) -> str:
    """바이트를 CLI(`ollama list`)와 같은 10진 단위 문자열로 바꾼다(예: 4.7 GB)."""
    try:
        value = float(size_bytes)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    for unit, factor in (("TB", 1000 ** 4), ("GB", 1000 ** 3), ("MB", 1000 ** 2), ("KB", 1000)):
        if value >= factor:
            return f"{value / factor:.1f} {unit}"
    return f"{int(value)} B"


def parse_size_text(text: str) -> int:
    """`4.7 GB` 같은 크기 문자열을 바이트로 바꾼다. 해석 불가면 0."""
    m = _SIZE_TEXT_RE.match(str(text or "").strip())
    if not m:
        return 0
    try:
        num = float(m.group(1))
    except ValueError:
        return 0
    unit = (m.group(2) or "B").upper()
    if unit in ("K", "M", "G", "T"):
        unit += "B"
    return int(num * _SIZE_UNITS.get(unit, 1))


def parse_ollama_list_output(text: str) -> list[OllamaModelInfo]:
    """`ollama list` 표 출력을 모델 목록으로 변환한다."""
    models: list[OllamaModelInfo] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        tokens = line.split()
        if tokens[0].upper() == "NAME":
            continue
        if len(tokens) < 2:
            continue
        name = tokens[0]
        size_text = ""
        modified_at = ""
        size_idx = -1
        for i in range(1, len(tokens)):
            tok = tokens[i]
            # "4.7 GB"처럼 숫자와 단위가 분리된 경우
            if (
                re.fullmatch(r"\d+(?:\.\d+)?", tok)
                and i + 1 < len(tokens)
                and re.fullmatch(r"(?:B|KB|MB|GB|TB)", tokens[i + 1], re.IGNORECASE)
            ):
                size_text = f"{tok} {tokens[i + 1]}"
                size_idx = i + 1
                break
            # "4.7GB"처럼 붙어 있는 경우
            if _SIZE_TEXT_RE.match(tok) and re.search(r"[A-Za-z]", tok):
                size_text = tok
                size_idx = i
                break
        if size_text:
            modified_at = " ".join(tokens[size_idx + 1 :])
        else:
            modified_at = " ".join(tokens[2:])
        models.append(
            OllamaModelInfo(
                name=name,
                size_bytes=parse_size_text(size_text),
                size_text=format_size_text(parse_size_text(size_text)) if size_text else "",
                modified_at=modified_at,
                source="cli",
            )
        )
    return models


def _run_ollama_list(timeout_s: float = DEFAULT_LIST_TIMEOUT_S) -> str:
    exe = shutil.which("ollama") or "ollama"
    proc = subprocess.run(
        [exe, "list"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        check=False,
        creationflags=_creationflags,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"ollama list exit {proc.returncode}").strip()
        raise RuntimeError(detail[:200] or f"ollama list exit {proc.returncode}")
    return proc.stdout


def _models_from_api_payload(data: Any) -> list[OllamaModelInfo] | None:
    if not isinstance(data, Mapping):
        return None
    raw_models = data.get("models")
    if not isinstance(raw_models, list):
        return None
    models: list[OllamaModelInfo] = []
    for item in raw_models:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or item.get("model") or "").strip()
        if not name:
            continue
        try:
            size_bytes = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size_bytes = 0
        details = item.get("details") if isinstance(item.get("details"), Mapping) else {}
        models.append(
            OllamaModelInfo(
                name=name,
                size_bytes=size_bytes,
                size_text=format_size_text(size_bytes),
                parameter_size=str(details.get("parameter_size", "") or ""),
                family=str(details.get("family", "") or ""),
                modified_at=str(item.get("modified_at", "") or ""),
                source="api",
            )
        )
    return models


def list_ollama_models(
    host: str = DEFAULT_OLLAMA_HOST,
    *,
    http_get: Callable[..., Any] | None = None,
    cli_runner: Callable[..., str] | None = None,
    timeout_s: float = DEFAULT_LIST_TIMEOUT_S,
) -> tuple[list[OllamaModelInfo], str]:
    """설치된 Ollama 모델 목록과 상태 메시지를 돌려준다(예외를 던지지 않는다).

    API(`/api/tags`)를 먼저 시도하고, 실패하면 `ollama list` CLI로 폴백한다.
    """
    base = str(host or DEFAULT_OLLAMA_HOST).strip().rstrip("/") or DEFAULT_OLLAMA_HOST
    api_error = ""
    try:
        getter = http_get
        if getter is None:
            import requests

            getter = requests.get
        resp = getter(f"{base}/api/tags", timeout=timeout_s)
        raiser = getattr(resp, "raise_for_status", None)
        if callable(raiser):
            raiser()
        else:
            code = getattr(resp, "status_code", 200)
            if isinstance(code, int) and code >= 400:
                raise RuntimeError(f"HTTP {code}")
        models = _models_from_api_payload(resp.json())
        if models is None:
            raise ValueError("응답에 models 목록이 없습니다")
        if not models:
            return [], "Ollama에 설치된 모델이 없습니다."
        return models, f"Ollama API에서 모델 {len(models)}개를 읽었어요."
    except Exception as exc:  # noqa: BLE001 - CLI 폴백으로 이어간다
        api_error = f"{type(exc).__name__}: {exc}"

    cli_error = ""
    try:
        runner = cli_runner or _run_ollama_list
        output = runner(timeout_s)
        cli_models = parse_ollama_list_output(output)
        if cli_models:
            return cli_models, f"`ollama list`에서 모델 {len(cli_models)}개를 읽었어요."
        cli_error = "출력이 비어 있습니다"
    except Exception as exc:  # noqa: BLE001
        cli_error = f"{type(exc).__name__}: {exc}"

    detail = api_error[:120]
    if cli_error:
        detail += f" / CLI: {cli_error[:120]}"
    return [], f"Ollama 모델 목록을 읽지 못했어요 ({detail})."


def _model_fields(model: Any) -> tuple[str, str, int, str]:
    """str / OllamaModelInfo / dict에서 (name, size_text, size_bytes, parameter_size)를 꺼낸다."""
    if isinstance(model, OllamaModelInfo):
        return model.name, model.size_text, int(model.size_bytes or 0), model.parameter_size
    if isinstance(model, Mapping):
        name = str(model.get("name", "") or "")
        size_bytes = int(model.get("size_bytes", 0) or 0)
        size_text = str(model.get("size_text", "") or "") or format_size_text(size_bytes)
        return name, size_text, size_bytes, str(model.get("parameter_size", "") or "")
    name = str(model or "")
    return name, "", 0, ""


def _max_param_b(name: str, parameter_size: str) -> float:
    values: list[float] = []
    for text in (name or "", parameter_size or ""):
        for m in _PARAM_B_RE.finditer(str(text)):
            try:
                values.append(float(m.group(1)))
            except ValueError:
                continue
    return max(values) if values else 0.0


def needs_vram_warning(model: Any) -> bool:
    """14b 이상 또는 8GB 초과 모델이면 12GB VRAM 주의가 필요하다고 본다."""
    name, _size_text, size_bytes, parameter_size = _model_fields(model)
    if _max_param_b(name, parameter_size) >= VRAM_WARN_PARAM_B:
        return True
    if size_bytes > VRAM_WARN_BYTES:
        return True
    return False


def vram_warning_ko(model: Any) -> str:
    """12GB VRAM(RTX 3060) 실측 근거가 담긴 한국어 경고 문구."""
    name, size_text, _size_bytes, _param = _model_fields(model)
    label = name or "이 모델"
    size_part = f"({size_text}) " if size_text else ""
    return (
        f"⚠ 12GB VRAM 주의: '{label}' {size_part}12GB VRAM(RTX 3060)에서는 여유가 거의 없을 수 있어요. "
        "실측 기준 qwen2.5:14b-instruct-q4_K_M은 여유 VRAM 79 MiB · 약 31 tok/s, "
        "qwen2.5:7b는 여유 3,816 MiB · 약 61 tok/s였어요. "
        "게임·GPT-SoVITS를 동시에 켜면 느려지거나 GPU에서 밀려날 수 있으니 주의하세요."
    )


def validate_model_name(model_name: str) -> str:
    name = str(model_name or "").strip()
    if not name:
        raise ValueError("Ollama 모델 이름이 비어 있습니다.")
    if not _MODEL_NAME_RE.match(name):
        raise ValueError(f"올바르지 않은 Ollama 모델 이름입니다: {model_name!r}")
    return name


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"JSON 파싱 실패 ({path}): {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"설정 파일을 읽지 못했습니다 ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"JSON 최상위 구조가 객체(dict)여야 합니다: {path}")
    return data


def save_ollama_model(
    base_dir: str | Path,
    model_name: str,
    *,
    config_path: str | Path | None = None,
) -> Path:
    """`config/agent.json`의 `brain.ollama_model`만 원자적으로 바꿔 저장한다.

    - 다른 모든 설정 필드(음성 가중치·호출어·우체통 등)는 그대로 보존한다.
    - 기존 JSON이 손상돼 있으면 ConfigError를 내고 원본을 덮어쓰지 않는다.
    """
    name = validate_model_name(model_name)
    root = Path(base_dir).resolve()
    target = Path(config_path).resolve() if config_path is not None else (root / "config" / "agent.json")
    example_path = root / "config" / "agent.example.json"

    if target.exists():
        data = _read_json_object(target)
    elif example_path.exists():
        data = _read_json_object(example_path)
    else:
        data = {}

    brain = data.get("brain")
    if brain is None:
        brain = {}
        data["brain"] = brain
    if not isinstance(brain, dict):
        raise ConfigError(f"설정의 brain 항목이 객체가 아닙니다: {target}")
    brain["ollama_model"] = name

    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(str(tmp_path), str(target))
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target
