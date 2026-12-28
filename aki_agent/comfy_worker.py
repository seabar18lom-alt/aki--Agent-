"""aki-agent v1.1.0 ComfyUI 로컬 API(127.0.0.1:8188) 워크플로 템플릿 실행 워커.

무엇
- 로컬 ComfyUI HTTP API(`http://127.0.0.1:8188`)에 워크플로 템플릿 JSON을 제출(`/prompt`)하고
  완료될 때까지 `/history/{prompt_id}`를 폴링해 생성된 이미지를 로컬 출력 폴더(`outputs/comfyui`)에 저장한다.
- 지정된 안전 파라미터 7종(`positive`/`prompt`, `negative`, `seed`, `width`, `height`, `steps`, `filename_prefix`)만
  깊은 복사본에 치환하며, 원본 템플릿 파일은 수정하지 않는다.
- 생성된 이미지는 v0.9.1의 `copy_screenshot_artifacts()`와 동일한 안전 한도(25 MB, 허용 이미지 확장자
  `.jpg/.jpeg/.png/.webp`, 허용 폴더 안, 심볼릭 링크 탈출 차단)로 `remote_jobs_dir/results/`에 자동 복사한다.

보안 원칙
- ComfyUI 엔드포인트는 기본적으로 로컬 루프백(`127.0.0.1`, `localhost`, `::1`)만 허용한다.
- 워크플로 템플릿 파일은 설정된 `allowed_template_dirs`(기본 `workspace`, `inputs`, `templates`, `workflows`)
  안의 `.json` 파일만 허용하며, `..` 경로 탈출 및 심볼릭 링크 외부 탈출을 차단한다.
- `filename_prefix`는 경로 구분자/상위 이동(`..`)을 제거해 안전한 파일 접두사로만 사용한다.
- `auto_start=True`는 선택형이며 `shell=False`로만 실행하고 기본값은 `False`이다.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import random
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode, urlparse

import requests

from aki_agent.remote_task import (
    DEFAULT_MAX_ARTIFACT_BYTES,
    SCREENSHOT_EXTENSIONS,
    copy_screenshot_artifacts,
    redact_sensitive_text,
)

logger = logging.getLogger("aki_agent.comfy_worker")

DEFAULT_COMFY_URL = "http://127.0.0.1:8188"
DEFAULT_COMFY_OUTPUT_DIR = "outputs/comfyui"
DEFAULT_ALLOWED_TEMPLATE_DIRS: tuple[str, ...] = ("workspace", "inputs", "templates", "workflows")
DEFAULT_TIMEOUT_SEC = 300.0
DEFAULT_POLL_INTERVAL_SEC = 1.0
DEFAULT_REQUEST_TIMEOUT_SEC = 15.0
DEFAULT_STARTUP_TIMEOUT_SEC = 60.0
MAX_TEMPLATE_BYTES = 5 * 1024 * 1024  # 5 MB

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
CREATE_NO_WINDOW = 0x08000000

_BLOCKED_LAUNCH_EXES: frozenset[str] = frozenset(
    {
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "bash",
        "bash.exe",
        "sh",
        "zsh",
        "wscript",
        "wscript.exe",
        "cscript",
        "cscript.exe",
        "mshta",
        "mshta.exe",
    }
)

_ALLOWED_NODE_MAP_KEYS: frozenset[str] = frozenset(
    {"positive", "negative", "seed", "width", "height", "steps", "filename_prefix"}
)
_ALLOWED_NODE_INPUT_FIELDS: dict[str, frozenset[str]] = {
    "positive": frozenset({"text", "prompt", "text_g", "text_l", "clip_l", "t5xxl", "string"}),
    "negative": frozenset({"text", "prompt", "text_g", "text_l", "clip_l", "t5xxl", "string"}),
    "seed": frozenset({"seed", "noise_seed"}),
    "width": frozenset({"width"}),
    "height": frozenset({"height"}),
    "steps": frozenset({"steps"}),
    "filename_prefix": frozenset({"filename_prefix"}),
}

_SAMPLER_CLASS_HINTS: tuple[str, ...] = ("ksampler", "sampler", "randomnoise", "basicscheduler")
_TEXT_ENCODER_CLASS_HINTS: tuple[str, ...] = ("cliptextencode", "textencode")
_LATENT_SIZE_CLASSES: frozenset[str] = frozenset(
    {
        "emptylatentimage",
        "emptysd3latentimage",
        "emptyflux2latentimage",
        "emptyhunyuanlatentvideo",
        "emptychromalatentimage",
        "latentupscale",
        "sdxlemptylatentsize",
    }
)
_SAVE_IMAGE_CLASSES: frozenset[str] = frozenset(
    {"saveimage", "saveanimatedwebp", "saveanimatedpng", "vhs_videocombine"}
)


class ComfyError(RuntimeError):
    """ComfyUI 워커 오류의 공통 상위 예외."""

    def __init__(self, message: str, *, error_code: str = "comfy_error") -> None:
        super().__init__(message)
        self.error_code = error_code


class ComfyConfigError(ComfyError):
    """ComfyUI 설정(URL·경로 등) 오류."""

    def __init__(self, message: str, *, error_code: str = "comfy_config_error") -> None:
        super().__init__(message, error_code=error_code)


class ComfyTemplateError(ComfyError):
    """워크플로 템플릿 경로 탈출·누락·JSON 파싱 오류."""

    def __init__(self, message: str, *, error_code: str = "comfy_template_error") -> None:
        super().__init__(message, error_code=error_code)


class ComfyUnavailableError(ComfyError):
    """ComfyUI 서버 미기동 또는 연결 실패."""

    def __init__(self, message: str, *, error_code: str = "comfy_unavailable") -> None:
        super().__init__(message, error_code=error_code)


class ComfyTimeoutError(ComfyError):
    """ComfyUI 작업 폴링 타임아웃."""

    def __init__(self, message: str, *, error_code: str = "comfy_timeout") -> None:
        super().__init__(message, error_code=error_code)


class ComfyExecutionError(ComfyError):
    """ComfyUI 워크플로 제출 또는 실행 오류."""

    def __init__(self, message: str, *, error_code: str = "comfy_execution_error") -> None:
        super().__init__(message, error_code=error_code)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_within(child: Path, parent: Path) -> bool:
    try:
        rel = os.path.relpath(str(child), str(parent))
    except ValueError:
        return False
    if rel == ".":
        return True
    return not rel.startswith(".." + os.sep) and rel != ".." and not os.path.isabs(rel)


def _safe_filename_token(text: str, default: str = "aki_comfy", max_len: int = 80) -> str:
    cleaned = str(text or "").replace("\\", "/").split("/")[-1]
    token = re.sub(r"[^A-Za-z0-9._-]+", "_", cleaned).strip("._-")
    return token[:max_len] or default


def validate_comfy_url(url: str) -> str:
    """로컬 루프백(127.0.0.1/localhost/::1) ComfyUI 주소만 허용한다."""
    raw = str(url or "").strip().rstrip("/")
    if not raw:
        return DEFAULT_COMFY_URL
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in _LOOPBACK_HOSTS:
        raise ComfyConfigError(
            f"ComfyUI는 로컬 루프백 주소(예: {DEFAULT_COMFY_URL})만 사용할 수 있어요(거부됨: {raw}).",
            error_code="comfy_untrusted_url",
        )
    return raw


@dataclass(slots=True)
class ComfyUIConfig:
    enabled: bool = True
    base_url: str = DEFAULT_COMFY_URL
    output_dir: str = DEFAULT_COMFY_OUTPUT_DIR
    allowed_template_dirs: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOWED_TEMPLATE_DIRS))
    default_template: str = ""
    timeout_sec: float = DEFAULT_TIMEOUT_SEC
    poll_interval_sec: float = DEFAULT_POLL_INTERVAL_SEC
    request_timeout_sec: float = DEFAULT_REQUEST_TIMEOUT_SEC
    auto_start: bool = False
    launch_cmd: list[str] = field(default_factory=list)
    startup_timeout_sec: float = DEFAULT_STARTUP_TIMEOUT_SEC
    max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES
    client_id: str = "aki-agent"
    node_map: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.base_url = validate_comfy_url(self.base_url)
        if not str(self.output_dir or "").strip():
            self.output_dir = DEFAULT_COMFY_OUTPUT_DIR
        if not isinstance(self.allowed_template_dirs, list) or not self.allowed_template_dirs:
            self.allowed_template_dirs = list(DEFAULT_ALLOWED_TEMPLATE_DIRS)
        else:
            self.allowed_template_dirs = [str(d).strip() for d in self.allowed_template_dirs if str(d).strip()]
            if not self.allowed_template_dirs:
                self.allowed_template_dirs = list(DEFAULT_ALLOWED_TEMPLATE_DIRS)
        try:
            self.timeout_sec = max(1.0, min(3600.0, float(self.timeout_sec)))
        except (TypeError, ValueError):
            self.timeout_sec = DEFAULT_TIMEOUT_SEC
        try:
            self.poll_interval_sec = max(0.05, min(30.0, float(self.poll_interval_sec)))
        except (TypeError, ValueError):
            self.poll_interval_sec = DEFAULT_POLL_INTERVAL_SEC
        try:
            self.request_timeout_sec = max(1.0, min(120.0, float(self.request_timeout_sec)))
        except (TypeError, ValueError):
            self.request_timeout_sec = DEFAULT_REQUEST_TIMEOUT_SEC
        try:
            self.startup_timeout_sec = max(1.0, min(300.0, float(self.startup_timeout_sec)))
        except (TypeError, ValueError):
            self.startup_timeout_sec = DEFAULT_STARTUP_TIMEOUT_SEC
        try:
            self.max_artifact_bytes = max(1, int(self.max_artifact_bytes))
        except (TypeError, ValueError):
            self.max_artifact_bytes = DEFAULT_MAX_ARTIFACT_BYTES
        self.client_id = str(self.client_id or "aki-agent").strip() or "aki-agent"
        if not isinstance(self.node_map, dict):
            self.node_map = {}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ComfyUIConfig":
        if not isinstance(data, dict):
            return cls()
        raw_dirs = data.get("allowed_template_dirs")
        if isinstance(raw_dirs, str):
            dirs = [raw_dirs]
        elif isinstance(raw_dirs, list):
            dirs = [str(x).strip() for x in raw_dirs if str(x).strip()]
        else:
            dirs = list(DEFAULT_ALLOWED_TEMPLATE_DIRS)
        raw_launch = data.get("launch_cmd")
        if isinstance(raw_launch, str) and raw_launch.strip():
            launch_cmd = [raw_launch.strip()]
        elif isinstance(raw_launch, list):
            launch_cmd = [str(x).strip() for x in raw_launch if str(x).strip()]
        else:
            launch_cmd = []
        return cls(
            enabled=bool(data.get("enabled", True)),
            base_url=str(data.get("base_url") or DEFAULT_COMFY_URL),
            output_dir=str(data.get("output_dir") or DEFAULT_COMFY_OUTPUT_DIR),
            allowed_template_dirs=dirs or list(DEFAULT_ALLOWED_TEMPLATE_DIRS),
            default_template=str(data.get("default_template") or "").strip(),
            timeout_sec=float(data.get("timeout_sec", DEFAULT_TIMEOUT_SEC) if data.get("timeout_sec") is not None else DEFAULT_TIMEOUT_SEC),
            poll_interval_sec=float(
                data.get("poll_interval_sec", DEFAULT_POLL_INTERVAL_SEC)
                if data.get("poll_interval_sec") is not None
                else DEFAULT_POLL_INTERVAL_SEC
            ),
            request_timeout_sec=float(
                data.get("request_timeout_sec", DEFAULT_REQUEST_TIMEOUT_SEC)
                if data.get("request_timeout_sec") is not None
                else DEFAULT_REQUEST_TIMEOUT_SEC
            ),
            auto_start=bool(data.get("auto_start", False)),
            launch_cmd=launch_cmd,
            startup_timeout_sec=float(
                data.get("startup_timeout_sec", DEFAULT_STARTUP_TIMEOUT_SEC)
                if data.get("startup_timeout_sec") is not None
                else DEFAULT_STARTUP_TIMEOUT_SEC
            ),
            max_artifact_bytes=int(data.get("max_artifact_bytes", DEFAULT_MAX_ARTIFACT_BYTES) or DEFAULT_MAX_ARTIFACT_BYTES),
            client_id=str(data.get("client_id") or "aki-agent"),
            node_map=dict(data.get("node_map") or {}) if isinstance(data.get("node_map"), dict) else {},
        )


# ---------------------------------------------------------------------------
# 템플릿 경로 검증 · 로드 · 안전 치환
# ---------------------------------------------------------------------------

def resolve_allowed_template_roots(
    allowed_dirs: list[str] | tuple[str, ...],
    base_dir: str | Path,
) -> list[Path]:
    root = Path(base_dir).resolve()
    out: list[Path] = []
    for raw in allowed_dirs or DEFAULT_ALLOWED_TEMPLATE_DIRS:
        s = str(raw or "").strip()
        if not s:
            continue
        p = Path(os.path.expanduser(s))
        resolved = p.resolve() if p.is_absolute() else (root / p).resolve()
        if resolved not in out:
            out.append(resolved)
    return out


def resolve_template_path(
    raw_template: str | Path,
    *,
    base_dir: str | Path,
    allowed_dirs: list[str] | tuple[str, ...] = DEFAULT_ALLOWED_TEMPLATE_DIRS,
) -> Path:
    """워크플로 템플릿 경로가 허용된 폴더 안의 .json 파일인지 검증한다(심볼릭 링크·.. 탈출 차단)."""
    raw = str(raw_template or "").strip()
    if not raw:
        raise ComfyTemplateError(
            "워크플로 템플릿 경로(template)가 비어 있어요.",
            error_code="template_missing",
        )
    root = Path(base_dir).resolve()
    roots = resolve_allowed_template_roots(allowed_dirs, root)
    cand = Path(os.path.expanduser(raw))
    if not cand.is_absolute():
        # 1) base_dir 기준, 2) 각 허용 폴더 기준 후보 중 실제 존재하는 경로 우선 탐색
        options = [root / cand] + [r / cand for r in roots]
        cand = next((opt for opt in options if opt.exists() or opt.is_symlink()), options[0])

    try:
        resolved = cand.resolve()
    except OSError as exc:
        raise ComfyTemplateError(
            f"워크플로 템플릿 경로를 확인할 수 없어요: {raw}",
            error_code="template_path_forbidden",
        ) from exc

    if not any(_is_within(resolved, allowed_root) for allowed_root in roots):
        raise ComfyTemplateError(
            f"허용된 템플릿 폴더 밖의 경로는 사용할 수 없어요: {Path(raw).name or raw}",
            error_code="template_path_forbidden",
        )
    if resolved.suffix.lower() != ".json":
        raise ComfyTemplateError(
            f"워크플로 템플릿은 .json 파일만 사용할 수 있어요: {resolved.name}",
            error_code="template_invalid_extension",
        )
    if not resolved.is_file():
        raise ComfyTemplateError(
            f"워크플로 템플릿 파일을 찾을 수 없어요: {resolved.name}",
            error_code="template_not_found",
        )
    try:
        size = resolved.stat().st_size
    except OSError as exc:
        raise ComfyTemplateError(
            f"워크플로 템플릿 파일 정보를 읽지 못했어요: {exc}",
            error_code="template_read_failed",
        ) from exc
    if size <= 0 or size > MAX_TEMPLATE_BYTES:
        raise ComfyTemplateError(
            f"워크플로 템플릿 크기가 허용 범위(1B~{MAX_TEMPLATE_BYTES // (1024 * 1024)}MB)를 벗어났어요.",
            error_code="template_size_invalid",
        )
    return resolved


def load_workflow_template(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """ComfyUI API 워크플로 JSON을 읽고 (nodes_dict, embedded_node_map)을 반환한다."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise ComfyTemplateError(
            f"워크플로 JSON 파싱에 실패했어요({path.name}): {exc}",
            error_code="template_invalid_json",
        ) from exc
    if not isinstance(data, dict) or not data:
        raise ComfyTemplateError(
            f"워크플로 JSON 최상위 구조가 비어 있거나 객체가 아닙니다: {path.name}",
            error_code="template_invalid_schema",
        )

    embedded_map: dict[str, Any] = {}
    if isinstance(data.get("_aki_map"), dict):
        embedded_map = dict(data["_aki_map"])

    if isinstance(data.get("prompt"), dict) and all(
        isinstance(v, dict) and "class_type" in v for v in data["prompt"].values()
    ):
        nodes = copy.deepcopy(data["prompt"])
    else:
        nodes = {
            str(k): copy.deepcopy(v)
            for k, v in data.items()
            if not str(k).startswith("_") and isinstance(v, dict) and "class_type" in v
        }

    if not nodes:
        raise ComfyTemplateError(
            f"ComfyUI API 형식 노드(class_type 포함)를 찾지 못했어요: {path.name}",
            error_code="template_invalid_schema",
        )
    return nodes, embedded_map


def _parse_int_clamped(value: Any, *, name: str, min_val: int, max_val: int) -> int:
    try:
        val = int(value)
    except (TypeError, ValueError) as exc:
        raise ComfyTemplateError(f"파라미터 '{name}'는 정수여야 해요: {value}", error_code="invalid_params") from exc
    return max(min_val, min(max_val, val))


def _resolve_linked_node_id(link_val: Any) -> str:
    if isinstance(link_val, list) and link_val and isinstance(link_val[0], (str, int)):
        return str(link_val[0])
    return ""


def _set_node_input_if_present(
    nodes: dict[str, Any],
    node_id: str,
    field_candidates: tuple[str, ...],
    value: Any,
) -> bool:
    node = nodes.get(str(node_id))
    if not isinstance(node, dict):
        return False
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        return False
    for fname in field_candidates:
        if fname in inputs:
            inputs[fname] = value
            return True
    return False


def _apply_explicit_binding(
    nodes: dict[str, Any],
    role: str,
    binding: Any,
    value: Any,
) -> bool:
    if role not in _ALLOWED_NODE_MAP_KEYS:
        return False
    allowed_fields = _ALLOWED_NODE_INPUT_FIELDS[role]
    node_id = ""
    field_name = ""
    if isinstance(binding, (list, tuple)) and len(binding) >= 2:
        node_id = str(binding[0])
        field_name = str(binding[1])
    elif isinstance(binding, dict):
        node_id = str(binding.get("node_id") or binding.get("node") or "")
        field_name = str(binding.get("field") or binding.get("input") or "")
    elif isinstance(binding, (str, int)):
        node_id = str(binding)
    if not node_id or node_id not in nodes:
        return False
    node = nodes[node_id]
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        return False
    if field_name:
        if field_name not in allowed_fields:
            return False
        inputs[field_name] = value
        return True
    for cand in allowed_fields:
        if cand in inputs:
            inputs[cand] = value
            return True
    return False


def apply_workflow_params(
    workflow: dict[str, Any],
    params: dict[str, Any] | None = None,
    *,
    node_map: dict[str, Any] | None = None,
    seed_generator: Callable[[], int] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """ComfyUI 워크플로 복사본에 허용된 7개 입력만 안전하게 치환한다.

    허용 입력: positive(prompt), negative(negative_prompt), seed, width, height, steps, filename_prefix.
    반환: (patched_workflow, applied_params)
    """
    patched = copy.deepcopy(workflow)
    p = dict(params or {})
    nmap = dict(node_map or {})
    applied: dict[str, Any] = {}

    # 1) 입력 정규화
    positive: str | None = None
    for k in ("positive", "prompt"):
        if k in p and p[k] is not None:
            positive = str(p[k])
            break

    negative: str | None = None
    for k in ("negative", "negative_prompt"):
        if k in p and p[k] is not None:
            negative = str(p[k])
            break

    seed: int | None = None
    if "seed" in p and p["seed"] is not None and str(p["seed"]).strip() != "":
        try:
            raw_seed = int(p["seed"])
        except (TypeError, ValueError) as exc:
            raise ComfyTemplateError(f"seed는 정수여야 해요: {p['seed']}", error_code="invalid_params") from exc
        if raw_seed < 0:
            gen = seed_generator or (lambda: random.randint(0, 2**53 - 1))
            seed = int(gen())
        else:
            seed = raw_seed

    width: int | None = None
    if "width" in p and p["width"] is not None and str(p["width"]).strip() != "":
        width = _parse_int_clamped(p["width"], name="width", min_val=64, max_val=4096)

    height: int | None = None
    if "height" in p and p["height"] is not None and str(p["height"]).strip() != "":
        height = _parse_int_clamped(p["height"], name="height", min_val=64, max_val=4096)

    steps: int | None = None
    if "steps" in p and p["steps"] is not None and str(p["steps"]).strip() != "":
        steps = _parse_int_clamped(p["steps"], name="steps", min_val=1, max_val=150)

    filename_prefix: str | None = None
    if "filename_prefix" in p and p["filename_prefix"] is not None and str(p["filename_prefix"]).strip() != "":
        filename_prefix = _safe_filename_token(str(p["filename_prefix"]), default="aki_comfy")

    # 2) 플레이스홀더 치환 ({{prompt}}, {{positive}}, {{negative}}, {{filename_prefix}})
    placeholder_hits: set[str] = set()
    for node in patched.values():
        if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
            continue
        inputs = node["inputs"]
        for k, v in list(inputs.items()):
            if not isinstance(v, str):
                continue
            new_v = v
            if positive is not None and ("{{positive}}" in new_v or "{{prompt}}" in new_v):
                new_v = new_v.replace("{{positive}}", positive).replace("{{prompt}}", positive)
                placeholder_hits.add("positive")
            if negative is not None and ("{{negative}}" in new_v or "{{negative_prompt}}" in new_v):
                new_v = new_v.replace("{{negative}}", negative).replace("{{negative_prompt}}", negative)
                placeholder_hits.add("negative")
            if filename_prefix is not None and "{{filename_prefix}}" in new_v:
                new_v = new_v.replace("{{filename_prefix}}", filename_prefix)
                placeholder_hits.add("filename_prefix")
            if new_v != v:
                inputs[k] = new_v

    # 3) 샘플러 연결 및 메타 제목 기반 자동 노드 탐지
    sampler_ids: list[str] = []
    pos_node_id = ""
    neg_node_id = ""
    text_encoder_ids: list[str] = []
    latent_size_ids: list[str] = []
    save_image_ids: list[str] = []

    for nid, node in patched.items():
        if not isinstance(node, dict):
            continue
        ctype = str(node.get("class_type") or "").strip().lower()
        inputs = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
        meta_title = str((node.get("_meta") or {}).get("title") or "").strip().lower() if isinstance(node.get("_meta"), dict) else ""

        if any(h in ctype for h in _SAMPLER_CLASS_HINTS):
            sampler_ids.append(nid)
            if not pos_node_id and "positive" in inputs:
                pos_node_id = _resolve_linked_node_id(inputs.get("positive"))
            if not neg_node_id and "negative" in inputs:
                neg_node_id = _resolve_linked_node_id(inputs.get("negative"))

        if any(h in ctype for h in _TEXT_ENCODER_CLASS_HINTS):
            text_encoder_ids.append(nid)
            if not pos_node_id and any(tok in meta_title for tok in ("positive", "긍정", "pos")):
                pos_node_id = nid
            if not neg_node_id and any(tok in meta_title for tok in ("negative", "부정", "neg")):
                neg_node_id = nid

        if ctype in _LATENT_SIZE_CLASSES or (
            "latent" in ctype and "width" in inputs and "height" in inputs
        ):
            latent_size_ids.append(nid)

        if ctype in _SAVE_IMAGE_CLASSES or "filename_prefix" in inputs:
            save_image_ids.append(nid)

    if not pos_node_id and text_encoder_ids:
        pos_node_id = text_encoder_ids[0]
    if not neg_node_id and len(text_encoder_ids) >= 2:
        for cand_id in text_encoder_ids:
            if cand_id != pos_node_id:
                neg_node_id = cand_id
                break

    # 4) 역할별 치환 적용 (명시 node_map 우선 -> 자동 탐지)
    text_fields = ("text", "prompt", "text_g", "text_l", "clip_l", "t5xxl", "string")

    if positive is not None:
        updated = "positive" in placeholder_hits
        if "positive" in nmap:
            updated = _apply_explicit_binding(patched, "positive", nmap["positive"], positive) or updated
        elif not updated and pos_node_id:
            updated = _set_node_input_if_present(patched, pos_node_id, text_fields, positive)
        if updated:
            applied["positive"] = positive

    if negative is not None:
        updated = "negative" in placeholder_hits
        if "negative" in nmap:
            updated = _apply_explicit_binding(patched, "negative", nmap["negative"], negative) or updated
        elif not updated and neg_node_id:
            updated = _set_node_input_if_present(patched, neg_node_id, text_fields, negative)
        if updated:
            applied["negative"] = negative

    if seed is not None:
        updated = False
        if "seed" in nmap:
            updated = _apply_explicit_binding(patched, "seed", nmap["seed"], seed)
        else:
            for sid in sampler_ids:
                if _set_node_input_if_present(patched, sid, ("seed", "noise_seed"), seed):
                    updated = True
        if updated:
            applied["seed"] = seed

    if steps is not None:
        updated = False
        if "steps" in nmap:
            updated = _apply_explicit_binding(patched, "steps", nmap["steps"], steps)
        else:
            for sid in sampler_ids:
                if _set_node_input_if_present(patched, sid, ("steps",), steps):
                    updated = True
        if updated:
            applied["steps"] = steps

    if width is not None:
        updated = False
        if "width" in nmap:
            updated = _apply_explicit_binding(patched, "width", nmap["width"], width)
        else:
            for lid in latent_size_ids:
                if _set_node_input_if_present(patched, lid, ("width",), width):
                    updated = True
        if updated:
            applied["width"] = width

    if height is not None:
        updated = False
        if "height" in nmap:
            updated = _apply_explicit_binding(patched, "height", nmap["height"], height)
        else:
            for lid in latent_size_ids:
                if _set_node_input_if_present(patched, lid, ("height",), height):
                    updated = True
        if updated:
            applied["height"] = height

    if filename_prefix is not None:
        updated = "filename_prefix" in placeholder_hits
        if "filename_prefix" in nmap:
            updated = _apply_explicit_binding(patched, "filename_prefix", nmap["filename_prefix"], filename_prefix) or updated
        elif not updated:
            for svid in save_image_ids:
                if _set_node_input_if_present(patched, svid, ("filename_prefix",), filename_prefix):
                    updated = True
        if updated:
            applied["filename_prefix"] = filename_prefix

    return patched, applied


# ---------------------------------------------------------------------------
# ComfyUI 로컬 API 워커
# ---------------------------------------------------------------------------

class ComfyUIWorker:
    """ComfyUI 로컬 HTTP API(127.0.0.1:8188) 템플릿 제출·폴링·이미지 저장·results 복사 워커."""

    def __init__(
        self,
        config: ComfyUIConfig | dict[str, Any] | None = None,
        *,
        base_dir: str | Path | None = None,
        http_get: Callable[..., Any] | None = None,
        http_post: Callable[..., Any] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
        seed_generator: Callable[[], int] | None = None,
        launcher: Callable[[list[str]], Any] | None = None,
        progress: Any | None = None,
    ) -> None:
        if isinstance(config, ComfyUIConfig):
            self.cfg = config
        else:
            self.cfg = ComfyUIConfig.from_dict(config)
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        self._http_get = http_get or requests.get
        self._http_post = http_post or requests.post
        self._sleep = sleep_fn or time.sleep
        self._clock = clock or time.monotonic
        self._seed_generator = seed_generator
        self._launcher = launcher or self._default_launch
        self.progress = progress

    def output_dir(self) -> Path:
        raw = Path(os.path.expanduser(self.cfg.output_dir))
        out = raw.resolve() if raw.is_absolute() else (self.base_dir / raw).resolve()
        out.mkdir(parents=True, exist_ok=True)
        return out

    @staticmethod
    def _default_launch(argv: list[str]) -> Any:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        return subprocess.Popen(argv, shell=False, **kwargs)

    def _progress_stage(self, stage: int, msg: str) -> None:
        if self.progress is None:
            return
        try:
            if hasattr(self.progress, "set_stage"):
                self.progress.set_stage(stage, str(msg)[:80])
        except Exception:
            pass

    def is_server_alive(self) -> bool:
        try:
            resp = self._http_get(
                f"{self.cfg.base_url}/system_stats",
                timeout=min(5.0, self.cfg.request_timeout_sec),
            )
            return int(getattr(resp, "status_code", 0) or 0) == 200
        except Exception:
            return False

    def _maybe_auto_start(self) -> bool:
        if not self.cfg.auto_start or not self.cfg.launch_cmd:
            return False
        exe_name = Path(self.cfg.launch_cmd[0]).name.lower()
        if exe_name in _BLOCKED_LAUNCH_EXES:
            raise ComfyConfigError(
                f"ComfyUI auto_start에 셸 실행기({exe_name})는 사용할 수 없어요.",
                error_code="comfy_launch_blocked",
            )
        logger.info("[ComfyUI] 서버 미기동 → auto_start 실행: %s", exe_name)
        try:
            self._launcher(list(self.cfg.launch_cmd))
        except Exception as exc:
            raise ComfyUnavailableError(
                f"ComfyUI 자동 실행에 실패했어요({exc}). ComfyUI를 직접 실행한 뒤 다시 시도해 주세요."
            ) from exc
        deadline = self._clock() + float(self.cfg.startup_timeout_sec)
        while self._clock() < deadline:
            if self.is_server_alive():
                return True
            self._sleep(min(1.0, self.cfg.poll_interval_sec))
        return self.is_server_alive()

    def _unavailable_message(self) -> str:
        return (
            f"ComfyUI 로컬 서버({self.cfg.base_url})가 실행 중이지 않거나 연결할 수 없어요. "
            "ComfyUI를 먼저 실행한 뒤 다시 요청해 주세요."
        )

    def submit_prompt(self, workflow: dict[str, Any]) -> str:
        url = f"{self.cfg.base_url}/prompt"
        body = {"prompt": workflow, "client_id": self.cfg.client_id}
        try:
            resp = self._http_post(url, json=body, timeout=self.cfg.request_timeout_sec)
        except (requests.exceptions.ConnectionError, ConnectionError, OSError) as exc:
            if self._maybe_auto_start():
                try:
                    resp = self._http_post(url, json=body, timeout=self.cfg.request_timeout_sec)
                except Exception as retry_exc:
                    raise ComfyUnavailableError(self._unavailable_message()) from retry_exc
            else:
                raise ComfyUnavailableError(self._unavailable_message()) from exc
        except (requests.exceptions.Timeout, TimeoutError) as exc:
            raise ComfyTimeoutError(
                f"ComfyUI /prompt 요청 시간이 초과되었어요({self.cfg.request_timeout_sec:g}초)."
            ) from exc
        except Exception as exc:
            raise ComfyExecutionError(f"ComfyUI /prompt 호출 실패: {exc}") from exc

        status = int(getattr(resp, "status_code", 200) or 200)
        try:
            data = resp.json()
        except Exception:
            data = {}
        if status >= 400:
            detail = ""
            if isinstance(data, dict):
                err_obj = data.get("error")
                if isinstance(err_obj, dict):
                    detail = str(err_obj.get("message") or err_obj.get("details") or "")
                elif err_obj:
                    detail = str(err_obj)
            raise ComfyExecutionError(
                f"ComfyUI가 워크플로 제출을 거부했어요(HTTP {status}){': ' + detail if detail else ''}."
            )
        if not isinstance(data, dict):
            raise ComfyExecutionError("ComfyUI /prompt 응답 형식이 올바르지 않아요.")
        if data.get("node_errors"):
            raise ComfyExecutionError(f"ComfyUI 워크플로 노드 오류: {str(data.get('node_errors'))[:300]}")
        prompt_id = str(data.get("prompt_id") or "").strip()
        if not prompt_id:
            raise ComfyExecutionError("ComfyUI /prompt 응답에 prompt_id가 없습니다.")
        return prompt_id

    @staticmethod
    def _extract_history_outputs(history_entry: dict[str, Any]) -> list[dict[str, str]]:
        images: list[dict[str, str]] = []
        outputs = history_entry.get("outputs")
        if not isinstance(outputs, dict):
            return images
        for _node_id, node_out in outputs.items():
            if not isinstance(node_out, dict):
                continue
            for bucket in ("images", "gifs"):
                items = node_out.get(bucket)
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    fname = str(item.get("filename") or "").strip()
                    if not fname:
                        continue
                    images.append(
                        {
                            "filename": fname,
                            "subfolder": str(item.get("subfolder") or "").strip(),
                            "type": str(item.get("type") or "output").strip() or "output",
                        }
                    )
        return images

    def poll_history(self, prompt_id: str, *, timeout_sec: float | None = None) -> dict[str, Any]:
        limit = float(self.cfg.timeout_sec if timeout_sec is None else timeout_sec)
        limit = max(0.1, min(3600.0, limit))
        deadline = self._clock() + limit
        url = f"{self.cfg.base_url}/history/{prompt_id}"

        while True:
            try:
                resp = self._http_get(url, timeout=self.cfg.request_timeout_sec)
            except (requests.exceptions.ConnectionError, ConnectionError, OSError) as exc:
                raise ComfyUnavailableError(self._unavailable_message()) from exc
            except (requests.exceptions.Timeout, TimeoutError) as exc:
                if self._clock() >= deadline:
                    raise ComfyTimeoutError(
                        f"ComfyUI 작업({prompt_id})이 제한 시간({limit:g}초) 내에 완료되지 않아 타임아웃되었어요."
                    ) from exc
                self._sleep(self.cfg.poll_interval_sec)
                continue

            status_code = int(getattr(resp, "status_code", 200) or 200)
            if status_code >= 400 and status_code != 404:
                raise ComfyExecutionError(f"ComfyUI /history 조회 실패(HTTP {status_code}).")
            if status_code == 200:
                try:
                    data = resp.json()
                except Exception:
                    data = {}
                entry: dict[str, Any] | None = None
                if isinstance(data, dict):
                    if isinstance(data.get(prompt_id), dict):
                        entry = data[prompt_id]
                    elif "outputs" in data or "status" in data:
                        entry = data
                if isinstance(entry, dict):
                    st = entry.get("status") if isinstance(entry.get("status"), dict) else {}
                    status_str = str(st.get("status_str") or "").strip().lower()
                    if status_str == "error":
                        msgs = st.get("messages")
                        raise ComfyExecutionError(
                            f"ComfyUI 워크플로 실행 중 오류가 발생했어요({prompt_id}): {str(msgs)[:300]}"
                        )
                    outputs = entry.get("outputs")
                    if bool(st.get("completed", False)) or (isinstance(outputs, dict) and bool(outputs)):
                        return entry

            if self._clock() >= deadline:
                raise ComfyTimeoutError(
                    f"ComfyUI 작업({prompt_id})이 제한 시간({limit:g}초) 내에 완료되지 않아 타임아웃되었어요."
                )
            self._sleep(self.cfg.poll_interval_sec)

    def download_output_images(
        self,
        image_specs: list[dict[str, str]],
        *,
        request_id: str = "",
    ) -> tuple[list[str], list[str]]:
        """ComfyUI `/view`에서 생성된 이미지를 내려받아 로컬 output_dir에 안전 저장한다."""
        out_root = self.output_dir()
        saved_paths: list[str] = []
        warnings: list[str] = []
        req_token = _safe_filename_token(request_id, default="comfy", max_len=40)

        for spec in image_specs:
            raw_fname = str(spec.get("filename") or "").strip()
            clean_name = Path(raw_fname).name
            ext = Path(clean_name).suffix.lower()
            if ext not in SCREENSHOT_EXTENSIONS:
                warnings.append(f"허용되지 않는 이미지 확장자여서 저장하지 않았어요: {clean_name or raw_fname}")
                continue
            qs = urlencode(
                {
                    "filename": raw_fname,
                    "subfolder": str(spec.get("subfolder") or ""),
                    "type": str(spec.get("type") or "output"),
                }
            )
            url = f"{self.cfg.base_url}/view?{qs}"
            try:
                resp = self._http_get(url, timeout=self.cfg.request_timeout_sec, stream=True)
                status = int(getattr(resp, "status_code", 200) or 200)
                if status >= 400:
                    warnings.append(f"ComfyUI 이미지 다운로드 실패(HTTP {status}): {clean_name}")
                    continue
                content = getattr(resp, "content", None)
                if isinstance(content, (bytes, bytearray)) and not hasattr(resp, "iter_content"):
                    data = bytes(content)
                elif hasattr(resp, "iter_content"):
                    chunks: list[bytes] = []
                    total = 0
                    too_big = False
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > self.cfg.max_artifact_bytes:
                            too_big = True
                            break
                        chunks.append(chunk)
                    if too_big:
                        limit_mb = self.cfg.max_artifact_bytes / (1024 * 1024)
                        warnings.append(f"생성 이미지가 너무 커서({limit_mb:g} MB 초과) 저장하지 않았어요: {clean_name}")
                        continue
                    data = b"".join(chunks)
                else:
                    data = bytes(content or b"")
            except Exception as exc:
                warnings.append(f"ComfyUI 이미지 다운로드 중 오류({clean_name}): {exc}")
                continue

            if not data:
                warnings.append(f"빈 이미지 응답이라 저장하지 않았어요: {clean_name}")
                continue
            if len(data) > self.cfg.max_artifact_bytes:
                limit_mb = self.cfg.max_artifact_bytes / (1024 * 1024)
                warnings.append(f"생성 이미지가 너무 커서({limit_mb:g} MB 초과) 저장하지 않았어요: {clean_name}")
                continue

            safe_base = _safe_filename_token(Path(clean_name).stem, default="image", max_len=80)
            dest = out_root / f"{req_token}_{safe_base}{ext}"
            counter = 2
            while dest.exists():
                dest = out_root / f"{req_token}_{safe_base}_{counter}{ext}"
                counter += 1
            dest.write_bytes(data)
            saved_paths.append(str(dest))

        return saved_paths, warnings

    def generate(
        self,
        payload: dict[str, Any],
        *,
        request_id: str = "",
        results_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """ComfyUI 템플릿을 치환·제출·폴링·저장하고 results/로 자동 복사한다."""
        started_at = _utc_now()
        t0 = self._clock()
        data = dict(payload or {})
        title = str(data.get("title") or "ComfyUI 이미지 생성").strip()[:120]
        raw_template = str(data.get("template") or self.cfg.default_template or "").strip()

        base: dict[str, Any] = {
            "request_id": request_id,
            "action": "comfy.generate",
            "status": "failed",
            "title": title,
            "started_at": started_at,
            "finished_at": _utc_now(),
            "elapsed_sec": 0.0,
            "brain": "comfyui",
            "provider": "comfyui",
            "model": Path(raw_template).name if raw_template else "",
            "used_fallback": False,
            "escalated": False,
            "routing_reason": "comfy.generate",
            "prompt_id": "",
            "template": Path(raw_template).name if raw_template else "",
            "applied_params": {},
            "saved_images": [],
            "tool_calls": [],
            "needs_approval": False,
            "approval_action_id": "",
            "response": "",
            "stdout": "",
            "error_code": "",
            "error": "",
            "artifacts": [],
            "artifact_warnings": [],
        }

        def _fail(code: str, msg: str) -> dict[str, Any]:
            clean = redact_sensitive_text(msg)
            base["status"] = "failed"
            base["error_code"] = code
            base["error"] = clean
            base["response"] = clean
            base["stdout"] = clean
            base["elapsed_sec"] = round(max(0.0, self._clock() - t0), 3)
            base["finished_at"] = _utc_now()
            return base

        if not self.cfg.enabled:
            return _fail("comfy_disabled", "ComfyUI 연동이 설정(comfyui.enabled=false)에서 비활성화되어 있어요.")

        try:
            self._progress_stage(2, "ComfyUI 템플릿 검증·치환 중")
            template_path = resolve_template_path(
                raw_template,
                base_dir=self.base_dir,
                allowed_dirs=self.cfg.allowed_template_dirs,
            )
            base["template"] = template_path.name
            base["model"] = template_path.name
            workflow, embedded_map = load_workflow_template(template_path)

            merged_node_map = dict(embedded_map)
            merged_node_map.update(self.cfg.node_map)
            if isinstance(data.get("node_map"), dict):
                merged_node_map.update(data["node_map"])

            patched_workflow, applied_params = apply_workflow_params(
                workflow,
                data,
                node_map=merged_node_map,
                seed_generator=self._seed_generator,
            )
            base["applied_params"] = applied_params

            self._progress_stage(2, "ComfyUI /prompt 제출 중")
            prompt_id = self.submit_prompt(patched_workflow)
            base["prompt_id"] = prompt_id

            timeout_override: float | None = None
            if data.get("timeout_sec") not in (None, ""):
                try:
                    timeout_override = float(data["timeout_sec"])
                except (TypeError, ValueError):
                    timeout_override = None

            self._progress_stage(2, f"ComfyUI 생성 대기 중 ({prompt_id[:12]})")
            history_entry = self.poll_history(prompt_id, timeout_sec=timeout_override)

            self._progress_stage(2, "ComfyUI 생성 이미지 저장 중")
            image_specs = self._extract_history_outputs(history_entry)
            saved_paths, dl_warnings = self.download_output_images(image_specs, request_id=request_id)
            base["saved_images"] = list(saved_paths)
            if dl_warnings:
                base["artifact_warnings"].extend(dl_warnings)

            artifacts: list[dict[str, Any]] = []
            if results_dir is not None and saved_paths:
                copied, copy_warnings = copy_screenshot_artifacts(
                    saved_paths,
                    screenshot_dir=self.output_dir(),
                    results_dir=results_dir,
                    request_id=request_id or "comfy",
                    base_dir=self.base_dir,
                    max_bytes=self.cfg.max_artifact_bytes,
                )
                for art in copied:
                    art["kind"] = "image"
                artifacts = copied
                base["artifacts"] = artifacts
                if copy_warnings:
                    base["artifact_warnings"].extend(copy_warnings)
                base["_artifacts_copied"] = True

            elapsed = round(max(0.0, self._clock() - t0), 3)
            base["elapsed_sec"] = elapsed
            base["finished_at"] = _utc_now()
            base["tool_calls"] = [
                {
                    "tool": "comfyui",
                    "action": "generate",
                    "ok": True,
                    "needs_approval": False,
                    "prompt_id": prompt_id,
                    "saved_images": list(saved_paths),
                    "summary": f"template={template_path.name}, images={len(saved_paths)}, elapsed={elapsed:.2f}s",
                }
            ]
            msg = (
                f"ComfyUI 이미지 생성을 완료했어요 (prompt_id: {prompt_id}, 소요: {elapsed:.2f}초, "
                f"생성 파일: {len(saved_paths)}개)."
            )
            base["status"] = "ok"
            base["response"] = msg
            base["stdout"] = msg
            base["error_code"] = ""
            base["error"] = ""
            return base
        except ComfyError as exc:
            return _fail(exc.error_code, str(exc))
        except Exception as exc:
            return _fail("comfy_unexpected_error", f"ComfyUI 실행 중 예기치 않은 오류가 발생했어요: {exc}")
