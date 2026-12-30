"""aki-agent v0.3.0 통합 대화형 CLI 및 서브커맨드 진입점."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from aki_agent.approval import ApprovalQueue
from aki_agent.automation import AutomationLoop, ProcessedSourceStore
from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
from aki_agent.cmd_worker import CmdBlockedError, CmdWorker
from aki_agent.config import AgentConfig, load_config, resolve_path, update_remote_jobs_config
from aki_agent.file_worker import FileWorker
from aki_agent.skydive import (
    SkydiveBridge,
    SkydiveClient,
    SkydiveConfig,
    SkydiveError,
    build_skydive_handler,
    execute_skydive_action,
)
from aki_agent.video_worker import RenderRequest, VideoWorker
from aki_agent.voice import VoiceEngine
from aki_agent.youtube_worker import UploadLedger, YouTubeSafetyError, YouTubeWorker


def build_components(cfg: AgentConfig):
    cfg.ensure_runtime_dirs()
    memory = LocalMemory(
        memory_dir=cfg.memory_dir,
        max_history=int(cfg.brain.get("max_history_messages", 20)),
        auto_summarize_after=int(cfg.brain.get("auto_summarize_after", 16)),
    )
    fb_limit = float(cfg.brain.get("fallback_api", {}).get("daily_cost_limit_usd", 0.5))
    cost_tracker = DailyCostTracker(cfg.api_usage_file, fb_limit)
    approvals = ApprovalQueue(cfg.pending_actions_file)
    # v0.8.0: 채팅에서 PC 조작(Skydive) 요청이 오면 LLM을 거치지 않고 skydive.py로 연결한다.
    skydive_handler = build_skydive_handler(cfg.raw, base_dir=cfg.base_dir, approvals=approvals)
    # v1.6.0: LLM tool-call 루프용 기본 도구(time.now·system.stats·ollama·list_directory)
    tool_registry = None
    try:
        from aki_agent.tool_loop import build_assistant_tool_registry

        tool_registry = build_assistant_tool_registry(
            cfg,
            base_dir=cfg.base_dir,
            vision_cost_check=cost_tracker.can_spend,
            vision_cost_record=cost_tracker.record,
        )
    except Exception:  # noqa: BLE001 - 도구 생성 실패가 CLI 대화를 막지 않는다
        tool_registry = None
    brain = Brain(
        cfg.brain,
        cfg.persona,
        memory,
        cost_tracker,
        skydive_handler=skydive_handler,
        tool_registry=tool_registry,
        approval_queue=approvals,
    )
    voice = VoiceEngine(cfg.voice, cfg.audio_output_dir, base_dir=cfg.base_dir)
    video = VideoWorker(cfg.video, cfg.video_repo_path)
    ledger = UploadLedger(cfg.ledger_file)
    youtube = YouTubeWorker(
        yt_cfg=cfg.youtube,
        ledger=ledger,
        approval_queue=approvals,
        client_secrets_file=cfg.client_secrets_file,
        token_file=cfg.token_file,
    )
    file_worker = FileWorker(cfg.file_access, cfg.base_dir, approval_queue=approvals)
    cmd_worker = CmdWorker(cfg.cmd_access, cfg.base_dir, file_worker, approval_queue=approvals)
    return brain, voice, video, approvals, ledger, youtube, file_worker, cmd_worker


def _resolve_opt(value: str | None) -> Path | None:
    if not value:
        return None
    return Path(value).expanduser().resolve()


def _format_route(reply) -> str:
    flags = []
    if getattr(reply, "escalated", False):
        flags.append("외부 API 에스컬레이션")
    if getattr(reply, "used_fallback", False):
        flags.append("폴백")
    flag_text = f", {', '.join(flags)}" if flags else ""
    reason = getattr(reply, "routing_reason", "")
    return f"[두뇌] {reply.provider}/{reply.model}{flag_text}" + (f" ({reason})" if reason else "")


def cmd_chat(args: argparse.Namespace, cfg: AgentConfig) -> int:
    brain, voice, *_ = build_components(cfg)
    speak_enabled = bool(args.speak)
    if args.message:
        reply = brain.chat(args.message)
        print(f"아키> {reply.text}")
        print(_format_route(reply))
        if speak_enabled:
            res = voice.speak(reply.text, play=True)
            print(
                f"[음성] {res.output_path} ({res.adapter_name}, fallback={res.used_fallback}, 재생={res.played})"
            )
            if res.detail:
                print(f"[상세] {res.detail}")
        return 0

    mode_label = "음성 출력 ON" if speak_enabled else "음성 출력 OFF"
    print(f"대화 모드를 시작합니다 ({mode_label}, 텍스트 입력 / STT 마이크 입력은 선택·스캐폴딩).")
    print("종료하려면 'exit' 또는 'quit'을 입력하세요.")
    while True:
        try:
            user_input = input("나> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if user_input.lower() in ("exit", "quit", "종료"):
            break
        if not user_input:
            continue
        try:
            reply = brain.chat(user_input)
            print(f"아키> {reply.text}")
            if reply.provider != "ollama" or reply.escalated:
                print(_format_route(reply))
            if speak_enabled:
                res = voice.speak(reply.text, play=True)
                print(f"[음성] {res.output_path} ({res.adapter_name}, 재생={res.played})")
                if res.detail:
                    print(f"[상세] {res.detail}")
        except Exception as exc:
            print(f"[오류] {exc}")
    return 0


def cmd_tts(args: argparse.Namespace, cfg: AgentConfig) -> int:
    _, voice, *_ = build_components(cfg)
    out = _resolve_opt(args.output)
    play_flag = True if args.play else None
    res = voice.speak(args.text, output_path=out, play=play_flag)
    print(f"[완료] 파일: {res.output_path}")
    print(f"[어댑터] {res.adapter_name} / fallback={res.used_fallback} / 재생={res.played}")
    if res.detail:
        print(f"[상세] {res.detail}")
    return 0


def cmd_video(args: argparse.Namespace, cfg: AgentConfig) -> int:
    _, _, video, *_ = build_components(cfg)
    req = RenderRequest(
        audio_path=Path(args.audio).expanduser().resolve(),
        output_path=Path(args.output).expanduser().resolve(),
        lyrics_path=_resolve_opt(args.lyrics),
        background_path=_resolve_opt(args.background),
        size=args.size or str(cfg.video.get("default_size", "가로 FHD · 1920×1080")),
        encoder=args.encoder or str(cfg.video.get("default_encoder", "auto")),
        title=args.title,
        artist=args.artist,
        template=args.template,
        color_theme=args.color_theme,
        dim=args.dim,
        accent=args.accent,
        lyrics_offset=args.lyrics_offset,
        preview_path=_resolve_opt(args.preview),
        preview_time=args.preview_time,
        dry_run=bool(args.dry_run),
        json_output=bool(args.dry_run),
    )
    if args.dry_run:
        parsed = video.dry_run_validate(req)
        print(json.dumps(parsed, ensure_ascii=False, indent=2))
        return 0
    if req.preview_path is not None:
        video.render(req, verify_probe=False)
        print(f"[대표 프레임 1장 미리보기 저장] {req.preview_path}")
        return 0
    probe = video.render(req, verify_probe=True)
    if probe:
        print(
            f"[렌더 완료] {probe.path} | {probe.width}x{probe.height} | "
            f"{probe.duration_sec:.1f}초 | {probe.video_codec}/{probe.audio_codec} | {probe.size_bytes:,} bytes"
        )
    return 0


def _execute_pending_action(item, approvals: ApprovalQueue, youtube: YouTubeWorker, file_worker: FileWorker, cmd_worker: CmdWorker):
    """승인된 작업 유형별 실행. 실행 결과 dict를 반환한다."""
    if item.action_type == "youtube_upload":
        return youtube.execute_approved_upload(item.action_id).execution_result
    if item.action_type == "youtube_reply_comment":
        return youtube.execute_approved_reply(item.action_id).execution_result
    if item.action_type == "file_overwrite":
        return approvals.execute_approved(item.action_id, file_worker.execute_approved_overwrite).execution_result
    if item.action_type == "file_delete":
        return approvals.execute_approved(item.action_id, file_worker.execute_approved_delete).execution_result
    if item.action_type == "cmd_execute":
        return approvals.execute_approved(item.action_id, cmd_worker.execute_approved).execution_result
    if item.action_type == "skydive_control":
        # v0.8.0: 승인된 PC 조작(mouse/keyboard)을 Skydive로 실행한다.
        return approvals.execute_approved(item.action_id, lambda a: execute_skydive_action(a, cfg)).execution_result
    raise RuntimeError(f"알 수 없는 작업 유형: {item.action_type}")


def cmd_approvals(args: argparse.Namespace, cfg: AgentConfig) -> int:
    _, _, _, approvals, _, youtube, file_worker, cmd_worker = build_components(cfg)
    sub = args.action
    if sub == "list":
        items = approvals.list_actions(status=args.status)
        if not items:
            print("승인 대기/기록 항목이 없습니다.")
            return 0
        for item in items:
            print(f"- [{item.status}] {item.action_id} | {item.action_type} | {item.summary}")
        return 0
    if sub == "approve":
        item = approvals.approve(args.id, note=args.note or "")
        print(f"[승인됨] {item.action_id}: {item.summary}")
        if args.execute:
            try:
                result = _execute_pending_action(item, approvals, youtube, file_worker, cmd_worker)
            except Exception as exc:
                print(f"[실행 오류] {exc}")
                return 1
            print(f"[실행 완료] {item.action_id} -> {json.dumps(result, ensure_ascii=False)}")
        return 0
    if sub == "reject":
        item = approvals.reject(args.id, note=args.note or "")
        print(f"[거부됨] {item.action_id}: {item.summary}")
        return 0
    if sub == "execute":
        item = approvals.get(args.id)
        try:
            result = _execute_pending_action(item, approvals, youtube, file_worker, cmd_worker)
        except Exception as exc:
            print(f"[실행 오류] {exc}")
            return 1
        print(f"[실행 완료] {item.action_id} -> {json.dumps(result, ensure_ascii=False)}")
        return 0
    return 1


def cmd_file(args: argparse.Namespace, cfg: AgentConfig) -> int:
    *_, file_worker, _cmd_worker = build_components(cfg)
    sub = args.file_action
    try:
        if sub == "list":
            entries = file_worker.list_dir(args.path or ".", include_hidden=bool(args.all))
            if not entries:
                print("(폴더가 비어 있습니다)")
                return 0
            for e in entries:
                kind = "DIR " if e["type"] == "dir" else "FILE"
                print(f"{kind} {e['size']:>10,}  {e['modified']}  {e['name']}")
            return 0
        if sub == "read":
            res = file_worker.read_text(args.path, max_bytes=args.max_bytes)
            print(f"[파일] {res.path} ({res.size_bytes:,} bytes, {res.encoding})")
            print("-" * 50)
            print(res.text)
            return 0
        if sub == "search":
            hits = file_worker.search_text(args.query, root=args.root, max_results=args.max_results)
            if not hits:
                print("검색 결과가 없습니다.")
                return 0
            for h in hits:
                print(f"{h.path}:{h.line_no}: {h.line}")
            return 0
        if sub == "write":
            content = args.text
            if content is None and args.from_file:
                content = file_worker.read_text(args.from_file).text
            if content is None:
                print("[오류] --text 또는 --from-file로 쓸 내용을 지정하세요.")
                return 1
            overwrite = True if args.overwrite else None
            res = file_worker.write_text(args.path, content, overwrite=overwrite)
            print(f"[{res.status}] {res.path} ({res.bytes_written:,} bytes) {res.message}")
            if res.action_id:
                print(f"[승인 대기] ID={res.action_id} → run.bat approvals approve {res.action_id} --execute")
            return 0
        if sub == "delete":
            res = file_worker.delete(args.path)
            print(f"[{res.status}] {res.path} {res.message}")
            if res.action_id:
                print(f"[승인 대기] ID={res.action_id} → run.bat approvals approve {res.action_id} --execute")
            return 0
    except Exception as exc:
        print(f"[파일 오류] {exc}")
        return 1
    return 1


def print_cmd_result(result) -> None:
    if result.status == "needs_approval":
        print(f"[승인 대기] ID={result.action_id} | {result.command} | 사유: {result.reason}")
        print(f"→ 실행하려면: run.bat approvals approve {result.action_id} --execute")
        return
    print(f"[명령 {result.status}] {result.command} (cwd={result.cwd}, exit={result.exit_code})")
    if result.stdout:
        print("--- stdout ---")
        print(result.stdout.rstrip())
    if result.stderr:
        print("--- stderr ---")
        print(result.stderr.rstrip())
    if result.reason:
        print(f"[상세] {result.reason}")


def cmd_cmd(args: argparse.Namespace, cfg: AgentConfig) -> int:
    *_, _file_worker, cmd_worker = build_components(cfg)
    try:
        result = cmd_worker.run(args.cmdline, cwd=args.cwd, timeout_sec=args.timeout)
    except CmdBlockedError as exc:
        print(f"[차단] {exc}")
        return 2
    except Exception as exc:
        print(f"[명령 오류] {exc}")
        return 1
    print_cmd_result(result)
    return 0


def cmd_youtube(args: argparse.Namespace, cfg: AgentConfig) -> int:
    _, _, _, _, ledger, youtube, *_ = build_components(cfg)
    sub = args.yt_action
    try:
        if sub == "queue-upload":
            tags = [t.strip() for t in (args.tags or "").split(",") if t.strip()]
            action = youtube.queue_upload(
                video_path=Path(args.file),
                title=args.title,
                description=args.description,
                tags=tags,
                privacy_status=args.privacy,
            )
            print(f"[승인 대기 등록] ID={action.action_id} | {action.summary}")
            print("실제 업로드하려면 approvals approve <ID> --execute 를 실행하세요.")
            return 0
        if sub == "comments":
            comments = youtube.fetch_comments(args.video_id, max_results=args.max_results)
            if not comments:
                print("조회된 댓글이 없습니다.")
                return 0
            for c in comments:
                print(f"- ({c.comment_id}) {c.author}: {c.text}")
            return 0
        if sub == "queue-reply":
            action = youtube.queue_comment_reply(args.comment_id, args.text)
            print(f"[승인 대기 등록] ID={action.action_id} | {action.summary}")
            return 0
        if sub == "ledger":
            rows = ledger.list_uploads()
            if not rows:
                print("업로드 원장이 비어 있습니다.")
                return 0
            for r in rows:
                print(f"- {r['uploaded_at']} | {r['video_id']} | {r['privacy_status']} | {r['title']}")
            return 0
    except YouTubeSafetyError as exc:
        print(f"[YouTube 오류] {exc}")
        return 1
    return 1


def cmd_automation(args: argparse.Namespace, cfg: AgentConfig) -> int:
    brain, voice, video, _, _, youtube, *_ = build_components(cfg)
    store = ProcessedSourceStore(cfg.processed_sources_file)
    loop = AutomationLoop(
        watch_dir=cfg.watch_dir,
        video_output_dir=cfg.video_output_dir,
        video_worker=video,
        youtube_worker=youtube,
        brain=brain,
        voice=voice,
        store=store,
        auto_cfg=cfg.automation,
    )
    if args.command == "run-once":
        report = loop.run_once(check_comments=not args.skip_comments)
        print(
            f"[1회 실행 완료] 렌더+승인대기 {len(report.rendered_and_queued)}건 / "
            f"댓글답글대기 {len(report.comment_replies_queued)}건 / 오류 {len(report.errors)}건"
        )
        for err in report.errors:
            print(f"- [오류] {err}")
        return 0 if not report.errors else 1
    if args.command == "watch":
        loop.watch(poll_interval_sec=args.interval)
        return 0
    return 1


def _build_remote_handlers(cfg: AgentConfig):
    from aki_agent.remote_task import RemoteTaskRunner

    brain, voice, *_ = build_components(cfg)
    raw_cfg = cfg.raw if isinstance(cfg.raw, dict) else {}
    sk_cfg = raw_cfg.get("skydive") if isinstance(raw_cfg.get("skydive"), dict) else {}
    loop_cfg = raw_cfg.get("agent_loop") if isinstance(raw_cfg.get("agent_loop"), dict) else None
    task_runner = RemoteTaskRunner(
        brain,
        max_prompt_chars=int((cfg.remote_jobs or {}).get("max_prompt_chars", 8000) or 8000),
        agent_loop_cfg=loop_cfg,
        base_dir=cfg.base_dir,
        screenshot_dir=sk_cfg.get("screenshot_dir"),
    )

    def _status_provider() -> dict:
        return {
            "agent_name": cfg.agent_name,
            "version": cfg.version,
            "voice_enabled": bool(cfg.voice.get("enabled", True)),
            "voice_provider": str(cfg.voice.get("provider", "gpt_sovits")),
        }

    def _say_handler(text: str, play: bool) -> dict:
        res = voice.speak(text, play=play)
        return {
            "adapter": res.adapter_name,
            "used_fallback": res.used_fallback,
            "played": res.played,
            "audio_file": str(res.output_path) if res.output_path else "",
            "detail": res.detail,
        }

    def _chat_handler(text: str, speak: bool) -> dict:
        reply = brain.chat(text)
        audio_file = ""
        voice_status = "음성 미요청"
        if speak and bool(cfg.voice.get("enabled", True)):
            res = voice.speak(reply.text, play=False)
            if res.output_path and Path(res.output_path).exists():
                audio_file = str(res.output_path)
            voice_status = f"{res.adapter_name} (fallback={res.used_fallback})"
        return {
            "reply": reply.text,
            "provider": reply.provider,
            "model": reply.model,
            "voice_status": voice_status,
            "audio_file": audio_file,
        }

    return _status_provider, _say_handler, _chat_handler, task_runner


def _safe_print(text: str) -> None:
    """Windows CI 등 콘솔 인코딩(cp1252 등)이 한글을 못 받아도 죽지 않게 출력한다."""
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        sys.stdout.write(str(text).encode(enc, errors="replace").decode(enc, errors="replace") + "\n")


def cmd_remote_jobs_config(args: argparse.Namespace, base_dir: Path | None = None) -> int:
    """v0.9.0: config/agent.json의 remote_jobs만 안전하게 켜고/경로 지정(다른 키 보존)."""
    root = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
    target = resolve_path(args.config, root) if getattr(args, "config", None) else (root / "config" / "agent.json")
    enabled = True if getattr(args, "enable", False) else (False if getattr(args, "disable", False) else None)
    changes = update_remote_jobs_config(
        root,
        config_path=target,
        enabled=enabled,
        remote_jobs_dir=getattr(args, "dir", None),
        poll_interval_sec=getattr(args, "interval", None),
    )
    _safe_print(f"[remote_jobs 설정 저장] {target}")
    if changes:
        for key, value in changes.items():
            _safe_print(f"- {key} = {value}")
    else:
        _safe_print("- 변경된 항목이 없습니다.")
    _safe_print("적용하려면 아키 트레이 앱을 종료 후 다시 실행해 주세요.")
    return 0


def cmd_watch_jobs(args: argparse.Namespace, cfg: AgentConfig) -> int:
    import time

    from aki_agent.job_watcher import JobWatcher

    jobs_cfg = dict(cfg.remote_jobs or {})
    if args.dir:
        jobs_cfg["remote_jobs_dir"] = args.dir
        jobs_cfg["enabled"] = True
    if args.interval is not None:
        jobs_cfg["poll_interval_sec"] = float(args.interval)

    status_provider, say_handler, _, task_runner = _build_remote_handlers(cfg)
    sk_cfg = cfg.raw.get("skydive") if isinstance(cfg.raw, dict) else {}
    watcher = JobWatcher(
        jobs_cfg,
        base_dir=cfg.base_dir,
        status_provider=status_provider,
        say_handler=say_handler,
        task_runner=task_runner,
        screenshot_dir=(sk_cfg or {}).get("screenshot_dir") if isinstance(sk_cfg, dict) else None,
        updater_cfg=dict(cfg.updater or {}),
        comfy_cfg=dict(cfg.comfyui or {}) if isinstance(getattr(cfg, "comfyui", None), dict) else None,
    )
    if watcher.jobs_dir is None:
        print("[안내] remote_jobs.remote_jobs_dir 경로가 비어 있습니다. 설정 파일 또는 --dir로 지정하세요.")
        return 1
    if args.once:
        results = watcher.poll_once()
        print(f"[원격 작업 1회 폴링 완료] 처리 {len(results)}건")
        for r in results:
            print(f"- [{r.status}] {r.request_id} | {r.action} | {r.error or 'ok'}")
        return 0
    watcher.enabled = True
    watcher.start()
    print(f"[원격 작업 워처 실행 중] {watcher.inbox_dir} (Ctrl+C로 종료)")
    try:
        while watcher.is_running:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[원격 작업 워처 종료 중...]")
    finally:
        watcher.stop()
    return 0


def cmd_remote_api(args: argparse.Namespace, cfg: AgentConfig) -> int:
    import time

    from aki_agent.approval import ApprovalQueue
    from aki_agent.approval_runner import MAX_LIST_ITEMS, ApprovalRunner, approval_item_summary
    from aki_agent.job_watcher import JobWatcher
    from aki_agent.ollama_models import save_ollama_model
    from aki_agent.remote_api import TAILSCALE_GUIDE_KO, RemoteAPIServer
    from aki_agent.system_stats import SystemStatsProvider

    api_cfg = dict(cfg.remote_api or {})
    api_cfg["enabled"] = True
    if args.host:
        api_cfg["host"] = args.host
    if args.port is not None:
        api_cfg["port"] = int(args.port)

    status_provider, say_handler, chat_handler, task_runner = _build_remote_handlers(cfg)
    import threading as _threading

    sk_cfg = cfg.raw.get("skydive") if isinstance(cfg.raw, dict) else {}
    shot_dir = (sk_cfg or {}).get("screenshot_dir") if isinstance(sk_cfg, dict) else None
    restart_event = _threading.Event()

    stats_prov = SystemStatsProvider()
    approval_queue = ApprovalQueue(cfg.pending_actions_file)
    # v1.15.4: 트레이 `_build_approval_runner`와 동일하게 승인된 shell.exec 등이 실제로 실행되도록 셸 실행기를 연결한다.
    from aki_agent.shell_tool import ShellExecutor

    _tools_cfg = cfg.raw.get("tools") if isinstance(cfg.raw, dict) and isinstance(cfg.raw.get("tools"), dict) else {}
    _shell_executor = None
    if bool(_tools_cfg.get("shell_enabled", True)):
        try:
            _shell_executor = ShellExecutor(_tools_cfg, base_dir=cfg.base_dir)
        except Exception:  # noqa: BLE001 - 실행기 생성 실패는 승인 처리를 막지 않는다
            _shell_executor = None
    approval_runner = ApprovalRunner(
        approval_queue,
        shell_executor=_shell_executor,
        config=cfg,
        base_dir=cfg.base_dir,
    )

    def _list_approvals() -> list[dict]:
        items = approval_queue.list_actions(status="pending")
        return [approval_item_summary(a) for a in items[:MAX_LIST_ITEMS]]

    def _decide_approval(action_id: str, decision: str, *, source: str = "remote_api") -> dict:
        return approval_runner.decide(action_id, decision, note=f"{source} 모바일 리모컨")

    def _switch_model(model_name: str) -> dict:
        try:
            save_ollama_model(cfg.base_dir, model_name)
            cfg.brain["ollama_model"] = model_name
            return {"ok": True, "model": model_name, "message": f"Ollama 모델을 {model_name}(으)로 전환했습니다."}
        except Exception as exc:
            return {"ok": False, "model": str(cfg.brain.get("ollama_model") or ""), "message": str(exc)}

    watcher = JobWatcher(
        cfg.remote_jobs,
        base_dir=cfg.base_dir,
        status_provider=status_provider,
        say_handler=say_handler,
        task_runner=task_runner,
        screenshot_dir=shot_dir,
        updater_cfg=dict(cfg.updater or {}),
        comfy_cfg=dict(cfg.comfyui or {}) if isinstance(getattr(cfg, "comfyui", None), dict) else None,
        restart_handler=lambda _msg: restart_event.set(),
        approval_list_provider=_list_approvals,
        approval_decider=_decide_approval,
    )
    resolved_shot = (
        (cfg.base_dir / shot_dir).resolve()
        if shot_dir and not Path(str(shot_dir)).is_absolute()
        else (Path(str(shot_dir)).resolve() if shot_dir else (cfg.base_dir / "outputs" / "skydive").resolve())
    )
    server = RemoteAPIServer(
        api_cfg,
        base_dir=cfg.base_dir,
        audio_dir=cfg.audio_output_dir,
        screenshot_dir=resolved_shot,
        job_watcher=watcher,
        status_provider=status_provider,
        stats_provider=stats_prov.get,
        chat_handler=chat_handler,
        approval_list_provider=_list_approvals,
        approval_decider=_decide_approval,
        model_provider=lambda: str(cfg.brain.get("ollama_model") or ""),
        model_switcher=_switch_model,
    )
    if not server.resolve_token() and not server.resolve_pairing_pin():
        print(f"[경고] 환경 변수 {server.token_env}가 비어 있어 모든 /api/* 요청이 401로 차단됩니다.")
    if watcher.enabled and watcher.jobs_dir is not None:
        watcher.start()
    url = server.start()
    print(f"[원격 나전칠기 PWA 리모컨 실행 중] {url} (Ctrl+C로 종료)")
    print(f"  {TAILSCALE_GUIDE_KO}")
    try:
        while server.is_running and not restart_event.is_set():
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[원격 PWA 리모컨 종료 중...]")
    finally:
        server.stop()
        watcher.stop()
    return 0


def _interactive_file(cfg: AgentConfig) -> None:
    print("파일 작업 형식: list [경로] | read <경로> | search <검색어> | write <경로> <내용> | delete <경로>")
    line = input("파일> ").strip()
    if not line:
        return
    parts = line.split(" ", 2)
    action = parts[0].lower()
    try:
        if action == "list":
            ns = argparse.Namespace(file_action="list", path=(parts[1] if len(parts) > 1 else "."), all=False)
        elif action == "read":
            ns = argparse.Namespace(file_action="read", path=parts[1], max_bytes=None)
        elif action == "search":
            ns = argparse.Namespace(file_action="search", query=parts[1], root=None, max_results=None)
        elif action == "write":
            if len(parts) < 3:
                print("형식: write <경로> <내용>")
                return
            ns = argparse.Namespace(file_action="write", path=parts[1], text=parts[2], from_file=None, overwrite=False)
        elif action == "delete":
            ns = argparse.Namespace(file_action="delete", path=parts[1])
        else:
            print("알 수 없는 파일 작업입니다.")
            return
        cmd_file(ns, cfg)
    except Exception as exc:
        print(f"[파일 오류] {exc}")


def _interactive_cmd(cfg: AgentConfig) -> None:
    command = input("명령 (안전 목록은 즉시, 나머지는 승인 대기)> ").strip()
    if not command:
        return
    ns = argparse.Namespace(cmdline=command, cwd=None, timeout=None)
    cmd_cmd(ns, cfg)


def interactive_menu(cfg: AgentConfig) -> int:
    from aki_agent import __version__

    while True:
        print(f"\n=== aki-agent v{__version__} (로컬 보이스·하이브리드·파일/명령 보조) ===")
        print("1. 대화하기 (로컬 Ollama 기본 + 복합 요청 시 외부 API, 음성 출력 선택 가능)")
        print("2. 음성 테스트 (GPT-SoVITS 우선 → 서버 꺼짐 시 edge-tts 자동 폴백)")
        print("3. 영상 렌더 (dry-run / 대표 프레임 1장 미리보기 / render)")
        print("4. 승인 대기 목록 확인")
        print("5. YouTube 업로드 원장 보기")
        print("6. 환경 점검 (check_env.py)")
        print("7. 자동화 1회 실행 (소스 폴더 -> 렌더 -> 승인 큐 -> 댓글 초안)")
        print("8. 로컬 파일 작업 (workspace 목록·읽기·검색·쓰기·삭제)")
        print("9. 명령 실행 (안전 목록 즉시 실행 / 그 외 승인 대기)")
        print("0. 종료")
        try:
            choice = input("선택> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0

        if choice == "0":
            return 0
        if choice == "1":
            ans = input("응답을 음성으로 재생할까요? (y/N)> ").strip().lower()
            ns = argparse.Namespace(message=None, speak=(ans == "y"))
            cmd_chat(ns, cfg)
        elif choice == "2":
            text = input("읽을 문장> ").strip() or "안녕하세요, 아키 음성 테스트입니다."
            ans = input("바로 재생할까요? (Y/n)> ").strip().lower()
            ns = argparse.Namespace(text=text, output=None, play=(ans != "n"))
            cmd_tts(ns, cfg)
        elif choice == "3":
            audio = input("오디오 경로> ").strip()
            output = input("출력 MP4 경로> ").strip()
            if not audio or not output:
                print("[안내] 오디오/출력 경로가 필요합니다.")
                continue
            mode = input("모드 (dry-run/preview/render) [dry-run]> ").strip().lower() or "dry-run"
            preview_path = None
            preview_time = None
            if mode == "preview":
                preview_path = input("대표 프레임 PNG 저장 경로 [outputs/video/preview.png]> ").strip() or "outputs/video/preview.png"
                t_raw = input("추출 시각(초) [선택, 엔터=기본]> ").strip()
                preview_time = float(t_raw) if t_raw else None
            title = input("곡 제목 [선택]> ").strip() or None
            artist = input("아티스트 [선택]> ").strip() or None
            ns = argparse.Namespace(
                audio=audio,
                output=output,
                lyrics=None,
                background=None,
                size=None,
                encoder="auto",
                title=title,
                artist=artist,
                template=None,
                color_theme=None,
                dim=None,
                accent=None,
                lyrics_offset=None,
                preview=preview_path,
                preview_time=preview_time,
                dry_run=(mode == "dry-run"),
            )
            try:
                cmd_video(ns, cfg)
            except Exception as exc:
                print(f"[오류] {exc}")
        elif choice == "4":
            ns = argparse.Namespace(action="list", status=None)
            cmd_approvals(ns, cfg)
        elif choice == "5":
            ns = argparse.Namespace(yt_action="ledger")
            cmd_youtube(ns, cfg)
        elif choice == "6":
            import subprocess

            subprocess.run([sys.executable, str(cfg.base_dir / "check_env.py")], check=False)
        elif choice == "7":
            ns = argparse.Namespace(command="run-once", skip_comments=False)
            cmd_automation(ns, cfg)
        elif choice == "8":
            _interactive_file(cfg)
        elif choice == "9":
            _interactive_cmd(cfg)
        else:
            print("올바른 번호를 선택해 주세요.")


def _skydive_bridge(cfg: AgentConfig) -> SkydiveBridge:
    sk_cfg = SkydiveConfig.from_dict(cfg.raw.get("skydive") or {})
    return SkydiveBridge(sk_cfg, base_dir=cfg.base_dir, approvals=ApprovalQueue(cfg.pending_actions_file))


def cmd_skydive(args: argparse.Namespace, cfg: AgentConfig) -> int:
    """v0.8.0: Windows Skydive 로컬 MCP(PC 제어) CLI 진입점."""
    action = args.sky_action
    try:
        bridge = _skydive_bridge(cfg)
        client: SkydiveClient = bridge.client
        if action == "status":
            info = bridge.status()
            print(
                f"Skydive PC 제어: {'켜짐' if info['enabled'] else '꺼짐'}"
                f" / 엔드포인트 {info['endpoint']} / 승인 모드 {info['approval_mode']}"
            )
            print(f"토큰 파일: {'있음' if info['token_file_exists'] else '없음'} (토큰 값은 출력하지 않음)")
            if info.get("connected"):
                print(f"연결됨 · 도구: {', '.join(info.get('tools') or [])}")
                return 0
            print(f"연결 안 됨: {info.get('error', '')}")
            return 1
        if action == "screenshot":
            frame = client.screenshot(monitor=getattr(args, "monitor", None))
            print(frame.summary())
            return 0
        if action == "apps":
            res = client.ax("apps")
            print(res.text() or "(목록 없음)")
            return 0 if not res.is_error else 1
        if action == "system-info":
            res = client.system_info()
            print(res.text() or "(내용 없음)")
            return 0 if not res.is_error else 1
        if action == "request":
            text = " ".join(args.text).strip()
            resp = bridge.handle_text(text)
            if resp is None:
                print("PC 조작 요청으로 인식되지 않았어요. 예: '화면 보여줘', '메모장 열어줘', '강아지 검색해줘'")
                return 1
            print(resp.text)
            return 0 if resp.ok else 1
        if action == "click":
            res = client.mouse(
                "click",
                x=args.x,
                y=args.y,
                native_coords=bool(getattr(args, "native", False)),
                button=str(getattr(args, "button", "left") or "left"),
            )
            print(res.text() or "(응답 없음)")
            return 0 if not res.is_error else 1
        if action == "type":
            res = client.keyboard("type", text=args.text)
            print(res.text() or "(응답 없음)")
            return 0 if not res.is_error else 1
        if action == "open":
            client.open_via_run(args.target)
            print(f"열기 요청 완료: {args.target}")
            return 0
    except SkydiveError as exc:
        print(f"[스카이다이브] {exc}")
        return 1
    return 1


def cmd_browser(args: argparse.Namespace, cfg: AgentConfig) -> int:
    """v1.12.0: 브라우저 백엔드 상태 확인(`browser status`)."""
    if getattr(args, "browser_action", "") != "status":
        return 1
    from aki_agent.browser_tools import build_browser_controller_from_config

    controller = build_browser_controller_from_config(cfg.raw, base_dir=cfg.base_dir)
    if controller is None:
        print(json.dumps({"ok": False, "status": "browser_disabled", "message": "tools.browser_enabled=false라 브라우저 도구가 꺼져 있어요."}, ensure_ascii=False, indent=2))
        return 1
    try:
        result = controller.handle_status()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    finally:
        controller.close()


def cmd_install_obscura(args: argparse.Namespace, cfg: AgentConfig) -> int:
    """v1.12.0: 사용자가 직접 실행할 때만 Obscura v0.3.0을 SHA-256 검증 후 수동 설치한다."""
    from aki_agent.obscura_installer import ObscuraInstallError, install_obscura

    dest = Path(args.dest).expanduser().resolve() if getattr(args, "dest", None) else (cfg.base_dir / "tools" / "obscura")
    try:
        result = install_obscura(dest)
    except ObscuraInstallError as exc:
        print(f"[오류] {exc}")
        return 1
    print(f"Obscura v{result['version']} 설치 완료: {result['path']}")
    print(f"SHA-256: {result['sha256']} · zip {result['bytes']:,} bytes · 파일 {len(result['files'])}개")
    print("`aki-agent browser status`로 탐지 상태를 확인할 수 있어요.")
    return 0


def cmd_factory(args: argparse.Namespace, cfg: AgentConfig | None = None) -> int:
    """v1.14.0: 🧩 Agent Factory — 5단계 에이전트 생성 마법사(또는 인자가 다 있으면 헤드리스 패키지 생성)."""
    from aki_agent.factory_builder import AgentBlueprint, build_agent_package
    from aki_agent.factory_window import default_factory_output_dir

    if cfg is None:
        cfg = load_config(config_path=getattr(args, "config", None), ensure_dirs=False)
    output_dir = Path(args.output).expanduser() if getattr(args, "output", None) else default_factory_output_dir(cfg.base_dir)

    # 이름·호출어가 없거나 --gui면 5단계 마법사 창을 연다.
    if bool(getattr(args, "gui", False)) or not str(getattr(args, "name", "") or "").strip():
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # noqa: BLE001
            print(f"[오류] GUI를 열려면 PySide6가 필요해요. --name과 --wake를 주면 CLI로 만들 수 있어요: {exc}")
            return 1
        from aki_agent.factory_window import create_factory_window

        app = QApplication.instance() or QApplication(sys.argv[:1])
        win = create_factory_window(base_dir=cfg.base_dir, output_dir=output_dir, template_dir=cfg.base_dir)
        win.show_and_raise()
        return int(app.exec())

    bp = AgentBlueprint(
        agent_name=str(getattr(args, "name", "") or ""),
        wake_phrase=str(getattr(args, "wake", "") or ""),
        persona_tone=str(getattr(args, "tone", "default") or "default"),
        persona_prompt=str(getattr(args, "persona", "") or ""),
        language="ko",
        avatar_image_path=str(getattr(args, "avatar", "") or ""),
        hud_theme=str(getattr(args, "theme", "najeon_dark") or "najeon_dark"),
        widget_anchor=str(getattr(args, "anchor", "top_center") or "top_center"),
        tts_mode=str(getattr(args, "tts", "edge_tts") or "edge_tts"),
        sovits_pth_path=str(getattr(args, "pth", "") or ""),
        gpt_ckpt_path=str(getattr(args, "ckpt", "") or ""),
        ref_wav_path=str(getattr(args, "wav", "") or ""),
        ollama_model=str(getattr(args, "model", "qwen2.5:7b") or "qwen2.5:7b"),
        browser_backend=str(getattr(args, "browser", "auto") or "auto"),
        discord_proxy_enabled=bool(getattr(args, "discord", False)),
        concise_mode=bool(getattr(args, "concise", False)),
        pilot_enabled=not bool(getattr(args, "no_pilot", False)),
        allow_remote_mailbox=bool(getattr(args, "remote_mailbox", False)),
    )
    result = build_agent_package(
        bp,
        output_dir,
        template_dir=cfg.base_dir,
        create_zip=not bool(getattr(args, "no_zip", False)),
    )
    if bool(getattr(args, "json", False)):
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(f"✅ '{result['agent_name']}' 패키지를 만들었어요: {result['package_dir']}")
    print(f"manifest.json SHA-256: {result['manifest_sha256']}")
    if result.get("zip_path"):
        print(f"zip: {result['zip_path']} ({result['zip_bytes']} bytes) · SHA-256 {result['zip_sha256']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    from aki_agent import __version__

    parser = argparse.ArgumentParser(prog="aki-agent", description=f"로컬 보이스·하이브리드 개인용 작업 에이전트 v{__version__}")
    parser.add_argument("--config", default=None, help="사용자 설정 JSON 경로")
    sub = parser.add_subparsers(dest="command")

    p_chat = sub.add_parser("chat", help="로컬 Ollama와 대화 (복합 요청은 외부 API 에스컬레이션 가능)")
    p_chat.add_argument("-m", "--message", default=None, help="단발 메시지")
    p_chat.add_argument("--speak", action="store_true", help="응답을 TTS WAV 저장 후 실제 재생")

    p_tts = sub.add_parser("tts", help="TTS 음성 테스트 및 WAV 저장")
    p_tts.add_argument("text", help="음성으로 변환할 텍스트")
    p_tts.add_argument("-o", "--output", default=None, help="출력 파일 경로")
    p_tts.add_argument("--play", action="store_true", help="로컬 재생 시도")

    p_file = sub.add_parser("file", help="안전한 로컬 파일 작업 (허용 폴더 화이트리스트)")
    file_sub = p_file.add_subparsers(dest="file_action", required=True)
    p_fl = file_sub.add_parser("list", help="폴더 목록")
    p_fl.add_argument("path", nargs="?", default=".")
    p_fl.add_argument("--all", action="store_true", help="숨김 파일 포함")
    p_fr = file_sub.add_parser("read", help="텍스트 파일 읽기 (기본 200KB 상한)")
    p_fr.add_argument("path")
    p_fr.add_argument("--max-bytes", type=int, default=None)
    p_fs = file_sub.add_parser("search", help="허용 폴더 내 텍스트 검색")
    p_fs.add_argument("query")
    p_fs.add_argument("--root", default=None)
    p_fs.add_argument("--max-results", type=int, default=None)
    p_fw = file_sub.add_parser("write", help="새 파일 쓰기 / 기존 파일 덮어쓰기(기본 승인 대기)")
    p_fw.add_argument("path")
    p_fw.add_argument("--text", default=None, help="쓸 내용")
    p_fw.add_argument("--from-file", default=None, help="허용 폴더 안 기존 텍스트 파일 내용으로 쓰기")
    p_fw.add_argument("--overwrite", action="store_true", help="기존 파일을 승인 없이 명시적으로 덮어쓰기")
    p_fd = file_sub.add_parser("delete", help="파일 삭제 승인 요청 (allow_delete=true일 때)")
    p_fd.add_argument("path")

    p_cmd = sub.add_parser("cmd", help="안전한 로컬 명령 실행 (안전 목록 즉시 / 그 외 승인 대기)")
    p_cmd.add_argument("cmdline", help="실행할 명령 문자열")
    p_cmd.add_argument("--cwd", default=None, help="작업 디렉터리 (허용 폴더 안만)")
    p_cmd.add_argument("--timeout", type=float, default=None, help="타임아웃 초 (기본 30)")

    p_vid = sub.add_parser("video", help="audio-video-program- CLI 렌더 래퍼")
    p_vid.add_argument("--audio", required=True)
    p_vid.add_argument("--output", required=True)
    p_vid.add_argument("--lyrics", default=None)
    p_vid.add_argument("--background", default=None)
    p_vid.add_argument("--size", default=None)
    p_vid.add_argument("--encoder", default="auto")
    p_vid.add_argument("--title", default=None)
    p_vid.add_argument("--artist", default=None)
    p_vid.add_argument("--template", default=None)
    p_vid.add_argument("--color-theme", default=None)
    p_vid.add_argument("--dim", type=int, default=None, metavar="0-90", help="배경 어둡기 퍼센트 (0~90 정수)")
    p_vid.add_argument("--accent", default=None)
    p_vid.add_argument("--lyrics-offset", type=float, default=None)
    p_vid.add_argument("--preview", default=None, help="대표 프레임 1장 미리보기 PNG 저장 경로")
    p_vid.add_argument("--preview-time", type=float, default=None, help="대표 프레임 추출 시각(초)")
    p_vid.add_argument("--dry-run", action="store_true")

    p_app = sub.add_parser("approvals", help="승인 대기 큐 관리")
    app_sub = p_app.add_subparsers(dest="action", required=True)
    p_app_list = app_sub.add_parser("list")
    p_app_list.add_argument("--status", default=None)
    p_app_ok = app_sub.add_parser("approve")
    p_app_ok.add_argument("id")
    p_app_ok.add_argument("--note", default="")
    p_app_ok.add_argument("--execute", action="store_true")
    p_app_no = app_sub.add_parser("reject")
    p_app_no.add_argument("id")
    p_app_no.add_argument("--note", default="")
    p_app_ex = app_sub.add_parser("execute")
    p_app_ex.add_argument("id")

    p_yt = sub.add_parser("youtube", help="YouTube 안전 연동 (승인 게이트 필수)")
    yt_sub = p_yt.add_subparsers(dest="yt_action", required=True)
    p_yt_up = yt_sub.add_parser("queue-upload")
    p_yt_up.add_argument("--file", required=True)
    p_yt_up.add_argument("--title", required=True)
    p_yt_up.add_argument("--description", default="")
    p_yt_up.add_argument("--tags", default="")
    p_yt_up.add_argument("--privacy", default="private")
    p_yt_cm = yt_sub.add_parser("comments")
    p_yt_cm.add_argument("--video-id", required=True)
    p_yt_cm.add_argument("--max-results", type=int, default=100)
    p_yt_rp = yt_sub.add_parser("queue-reply")
    p_yt_rp.add_argument("--comment-id", required=True)
    p_yt_rp.add_argument("--text", required=True)
    yt_sub.add_parser("ledger")

    p_once = sub.add_parser("run-once", help="자동화 루프 1회 실행")
    p_once.add_argument("--skip-comments", action="store_true")

    p_watch = sub.add_parser("watch", help="곡 소스 폴더/댓글 주기 감시")
    p_watch.add_argument("--interval", type=float, default=None)

    p_rjobs = sub.add_parser("watch-jobs", help="Google Drive 동기화 폴더 원격 작업(inbox/*.json, 담당: 아키 inbox/*.md) 감시")
    p_rjobs.add_argument("--dir", default=None, help="원격 작업 폴더 경로 (remote_jobs_dir 덮어쓰기)")
    p_rjobs.add_argument("--once", action="store_true", help="1회만 폴링 후 종료")
    p_rjobs.add_argument("--interval", type=float, default=None, help="폴링 주기(초)")

    p_rjcfg = sub.add_parser("remote-jobs", help="config/agent.json의 remote_jobs 설정만 켜기/경로 지정(다른 키 보존)")
    p_rjcfg.add_argument("--dir", default=None, help="Google Drive 우체통 경로(예: G:\\내 드라이브\\AI-공용-작업실\\04_원격-작업-요청)")
    p_rjcfg.add_argument("--enable", action="store_true", help="remote_jobs.enabled를 true로 설정")
    p_rjcfg.add_argument("--disable", action="store_true", help="remote_jobs.enabled를 false로 설정")
    p_rjcfg.add_argument("--interval", type=float, default=None, help="폴링 주기(초)")

    p_rapi = sub.add_parser("remote-api", help="폰용 경량 PWA 리모컨 HTTP 서버 실행 (127.0.0.1 / Tailscale IP 전용)")
    p_rapi.add_argument("--host", default=None, help="바인딩 호스트 (127.0.0.1 또는 Tailscale IP만 허용, 0.0.0.0 거부)")
    p_rapi.add_argument("--port", type=int, default=None, help="포트 번호 (기본 8765)")

    p_sky = sub.add_parser("skydive", help="Windows Skydive 로컬 MCP(127.0.0.1:8766)로 PC 화면 확인·조작")
    sky_sub = p_sky.add_subparsers(dest="sky_action", required=True)
    sky_sub.add_parser("status", help="연결·토큰 상태 확인(토큰 값은 출력 안 함)")
    p_sky_ss = sky_sub.add_parser("screenshot", help="모니터 스크린샷을 outputs/skydive에 저장하고 메타정보 출력")
    p_sky_ss.add_argument("--monitor", type=int, default=None)
    sky_sub.add_parser("apps", help="열려 있는 창·앱 목록(AX mode=apps)")
    sky_sub.add_parser("system-info", help="시스템 정보(모니터·커서·활성 창)")
    p_sky_req = sky_sub.add_parser("request", help="문장으로 PC 조작 요청 (예: '메모장 열어줘')")
    p_sky_req.add_argument("text", nargs="+")
    p_sky_click = sky_sub.add_parser("click", help="스크린샷 이미지 좌표로 클릭")
    p_sky_click.add_argument("x", type=float)
    p_sky_click.add_argument("y", type=float)
    p_sky_click.add_argument("--native", action="store_true", help="이미 좌표가 원본(네이티브) 픽셀일 때")
    p_sky_click.add_argument("--button", default="left")
    p_sky_type = sky_sub.add_parser("type", help="현재 포커스에 텍스트 입력")
    p_sky_type.add_argument("text")
    p_sky_open = sky_sub.add_parser("open", help="Win+R로 앱 이름·URL 열기")
    p_sky_open.add_argument("target")

    # v1.12.0: Obscura 초경량 브라우저 백엔드 상태 확인·수동 설치
    p_browser = sub.add_parser("browser", help="브라우저 백엔드 상태 확인(obscura/playwright/stdlib)")
    browser_sub = p_browser.add_subparsers(dest="browser_action", required=True)
    browser_sub.add_parser("status", help="현재 활성 백엔드·Obscura 경로·버전 탐지 여부를 JSON으로 확인")
    p_inst = sub.add_parser(
        "install-obscura",
        help="Obscura v0.3.0 공식 Windows zip+SHA256SUMS를 수동 다운로드·검증 후 tools/obscura에 설치(자동 실행 없음)",
    )
    p_inst.add_argument("--dest", default=None, help="설치 폴더(기본: 실행 폴더/tools/obscura)")

    # v1.14.0: Agent Factory — 5단계 에이전트 생성 마법사 / 헤드리스 패키지 생성
    p_factory = sub.add_parser(
        "factory",
        help="🧩 Agent Factory — 이름·호출어·성격·목소리·초상·테마로 내 에이전트 패키지 1개 만들기",
    )
    p_factory.add_argument("--gui", action="store_true", help="5단계 생성 마법사 창을 연다")
    p_factory.add_argument("--name", default="", help="에이전트 이름 (예: 루나)")
    p_factory.add_argument("--wake", default="", help="호출어 (예: 루나야)")
    p_factory.add_argument("--tone", default="default", choices=["default", "friendly", "night"], help="분위기 프리셋")
    p_factory.add_argument("--persona", default="", help="성격 한 줄 설명")
    p_factory.add_argument("--avatar", default="", help="초상 이미지 PNG/JPG 경로(선택)")
    p_factory.add_argument("--theme", default="najeon_dark", choices=["najeon_dark", "midnight_cyan", "warm_hanji"])
    p_factory.add_argument("--anchor", default="top_center", choices=["top_center", "bottom_right"])
    p_factory.add_argument("--tts", default="edge_tts", choices=["edge_tts", "gpt_sovits"])
    p_factory.add_argument("--pth", default="", help="GPT-SoVITS SoVITS 가중치(.pth)")
    p_factory.add_argument("--ckpt", default="", help="GPT-SoVITS GPT 가중치(.ckpt)")
    p_factory.add_argument("--wav", default="", help="GPT-SoVITS 참조 음성(.wav)")
    p_factory.add_argument("--model", default="qwen2.5:7b", choices=["qwen2.5:7b", "qwen2.5:14b-instruct-q4_K_M"])
    p_factory.add_argument("--browser", default="auto", choices=["auto", "obscura", "playwright", "stdlib"])
    p_factory.add_argument("--discord", action="store_true", help="디코 대리 모드 켜기(기본 OFF)")
    p_factory.add_argument("--concise", action="store_true", help="간결 답변 모드 켜기")
    p_factory.add_argument("--no-pilot", action="store_true", help="파일럿 끄기(기본 켜짐)")
    p_factory.add_argument("--remote-mailbox", action="store_true", help="원격 우체통 허용(기본 OFF)")
    p_factory.add_argument("--output", default=None, help="패키지를 만들 출력 폴더(기본: outputs/factory)")
    p_factory.add_argument("--no-zip", action="store_true", help="zip 압축은 만들지 않기")
    p_factory.add_argument("--json", action="store_true", help="결과를 JSON으로 출력")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "remote-jobs":
        try:
            return cmd_remote_jobs_config(args)
        except Exception as exc:
            print(f"[오류] {exc}")
            return 1
    if args.command == "factory":
        try:
            return cmd_factory(args)
        except Exception as exc:
            print(f"[오류] {exc}")
            return 1
    cfg = load_config(config_path=args.config, ensure_dirs=True)

    try:
        if args.command is None:
            return interactive_menu(cfg)
        if args.command == "chat":
            return cmd_chat(args, cfg)
        if args.command == "tts":
            return cmd_tts(args, cfg)
        if args.command == "file":
            return cmd_file(args, cfg)
        if args.command == "cmd":
            return cmd_cmd(args, cfg)
        if args.command == "video":
            return cmd_video(args, cfg)
        if args.command == "approvals":
            return cmd_approvals(args, cfg)
        if args.command == "youtube":
            return cmd_youtube(args, cfg)
        if args.command in ("run-once", "watch"):
            return cmd_automation(args, cfg)
        if args.command == "watch-jobs":
            return cmd_watch_jobs(args, cfg)
        if args.command == "remote-api":
            return cmd_remote_api(args, cfg)
        if args.command == "skydive":
            return cmd_skydive(args, cfg)
        if args.command == "browser":
            return cmd_browser(args, cfg)
        if args.command == "install-obscura":
            return cmd_install_obscura(args, cfg)
    except Exception as exc:
        print(f"[오류] {exc}")
        return 1
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
