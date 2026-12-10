#!/usr/bin/env python3
"""
Real-time semantic stream projector for poteto-longrun.

Reads NDJSON (`agy --output-format stream-json`) or plain text lines from stdin:
1. Mirrors every raw line verbatim to --raw-log (black-box archive).
2. Projects compact, human-readable progress lines to stdout with elapsed time,
   active tool calls, token/cache telemetry, and stall/loop warnings.
3. Atomically updates --status-file (STATUS.json) for external inspection.
"""
import argparse
import json
import os
import re
import select
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def fmt_elapsed(sec: float) -> str:
    total = max(0, int(sec))
    mins, rem = divmod(total, 60)
    return f"{mins:02d}:{rem:02d}"


def fmt_tokens(n: int) -> str:
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


def shorten(text: str, limit: int = 96) -> str:
    one_line = " ".join(text.strip().split())
    if len(one_line) <= limit:
        return one_line
    return one_line[: limit - 3] + "..."


def rel_path(path_str: str, cwd: str) -> str:
    if not path_str:
        return ""
    try:
        p = Path(path_str)
        if p.is_absolute():
            return str(p.relative_to(cwd))
    except ValueError:
        pass
    return path_str


def describe_tool(tool_name: str, params: dict, cwd: str) -> tuple[str, str]:
    p = params or {}
    if tool_name == "run_command":
        return "CMD", shorten(str(p.get("CommandLine", "")), 92)
    if tool_name in ("view_file", "read_file"):
        target = rel_path(str(p.get("AbsolutePath") or p.get("Path") or ""), cwd)
        return "READ", target
    if tool_name in ("write_to_file", "write_file"):
        target = rel_path(str(p.get("TargetFile") or p.get("Path") or ""), cwd)
        return "WRITE", target
    if tool_name in ("replace_file_content", "multi_replace_file_content", "edit_file", "sed_file"):
        target = rel_path(str(p.get("TargetFile") or p.get("Path") or ""), cwd)
        return "EDIT", target
    if tool_name in ("grep_search", "find_by_name"):
        q = p.get("Query") or p.get("Pattern") or ""
        loc = rel_path(str(p.get("SearchPath") or p.get("SearchDirectory") or ""), cwd)
        return "FIND", shorten(f"{q} {loc}".strip(), 84)
    if tool_name == "list_dir":
        return "LIST", rel_path(str(p.get("DirectoryPath") or ""), cwd)
    if tool_name == "invoke_subagent":
        role = p.get("Role") or p.get("TypeName") or "subagent"
        return "AGENT", shorten(str(role), 72)
    return tool_name.upper()[:6], shorten(json.dumps(p, ensure_ascii=False), 72) if p else ""


def atomic_write_status(status_path: Path | None, state: dict) -> None:
    if status_path is None:
        return
    try:
        status_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = status_path.with_name(f".{status_path.name}.tmp")
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, status_path)
    except OSError:
        pass


def emit(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task-id", default="ROUND")
    ap.add_argument("--task-title", default="")
    ap.add_argument("--round", type=int, default=0)
    ap.add_argument("--max-rounds", type=int, default=0)
    ap.add_argument("--raw-log", required=True)
    ap.add_argument("--status-file", default="")
    ap.add_argument("--stall-sec", type=int, default=45)
    args = ap.parse_args()

    cwd = os.getcwd()
    raw_log_path = Path(args.raw_log)
    raw_log_path.parent.mkdir(parents=True, exist_ok=True)
    status_path = Path(args.status_file) if args.status_file else None

    start_ts = time.monotonic()
    last_event_ts = start_ts
    next_stall_ts = start_ts + max(10, args.stall_sec)

    active_action = "model startup"
    step_texts: dict[int, list[str]] = {}
    tool_starts: dict[int, tuple[str, str]] = {}
    consecutive_errors = 0
    last_ctx_tokens = 0
    last_cache_pct = 0
    step_count = 0
    final_status = "RUNNING"

    def write_status(state_label: str) -> None:
        atomic_write_status(
            status_path,
            {
                "task_id": args.task_id,
                "task_title": args.task_title,
                "round": args.round,
                "max_rounds": args.max_rounds,
                "state": state_label,
                "elapsed_sec": int(time.monotonic() - start_ts),
                "step_count": step_count,
                "active_action": active_action,
                "ctx_tokens": last_ctx_tokens,
                "cache_hit_pct": last_cache_pct,
                "consecutive_tool_errors": consecutive_errors,
                "raw_log": args.raw_log,
                "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )

    write_status("running")

    exit_re = re.compile(r"Command exited with code (\d+)")
    stdin_fd = sys.stdin.fileno()
    buf = b""

    with raw_log_path.open("w", encoding="utf-8", errors="replace") as raw_fh:
        eof = False
        while not eof:
            ready, _, _ = select.select([stdin_fd], [], [], 1.0)
            now = time.monotonic()

            if ready:
                chunk = os.read(stdin_fd, 8192)
                if not chunk:
                    eof = True
                else:
                    buf += chunk
                    while b"\n" in buf:
                        raw_line_bytes, buf = buf.split(b"\n", 1)
                        line = raw_line_bytes.decode("utf-8", errors="replace")
                        raw_fh.write(line + "\n")
                        raw_fh.flush()

                        last_event_ts = time.monotonic()
                        next_stall_ts = last_event_ts + max(10, args.stall_sec)
                        ts = fmt_elapsed(last_event_ts - start_ts)
                        stripped = line.strip()
                        if not stripped:
                            continue

                        parsed = None
                        if stripped.startswith("{") and stripped.endswith("}"):
                            try:
                                parsed = json.loads(stripped)
                            except json.JSONDecodeError:
                                parsed = None

                        if not isinstance(parsed, dict) or "event" not in parsed:
                            emit(f"[{ts}] | {shorten(stripped, 110)}")
                            active_action = shorten(stripped, 64)
                            write_status("running")
                            continue

                        ev = parsed.get("event")
                        if ev == "init":
                            init_info = parsed.get("init", {})
                            conv = str(parsed.get("conversation_id", ""))[:8]
                            mode = init_info.get("permission_mode", "default")
                            model = init_info.get("model", "default")
                            active_action = "model reasoning"
                            emit(f"[{ts}] INIT   conv={conv} model={model} mode={mode}")
                            write_status("running")

                        elif ev == "step_update":
                            su = parsed.get("step_update", {})
                            idx = int(su.get("step_index", 0))
                            state = su.get("state", "")
                            stype = su.get("step_type", "")
                            step_count = max(step_count, idx)

                            if stype == "tool":
                                tname = su.get("tool_name") or su.get("tool_info", {}).get("name", "tool")
                                tinfo = su.get("tool_info", {})
                                label, target = describe_tool(tname, tinfo.get("parameters", {}), cwd)

                                if state == "ACTIVE":
                                    tool_starts[idx] = (label, target)
                                    active_action = f"{label} {target}".strip()
                                    emit(f"[{ts}] > {label:<6} {target}")
                                    write_status("running")
                                elif state == "DONE":
                                    dur = float(su.get("duration_seconds") or 0.0)
                                    out = str(tinfo.get("output") or "")
                                    m = exit_re.search(out)
                                    exit_code = int(m.group(1)) if m else 0
                                    is_err = exit_code != 0 or out.startswith("Error:") or "auto-denied" in out.lower()

                                    if is_err:
                                        consecutive_errors += 1
                                        emit(f"[{ts}] x {label:<6} exit={exit_code} ({dur:.1f}s) {shorten(out, 72)}")
                                        if consecutive_errors >= 3:
                                            emit(f"[{ts}] ! WARN   {consecutive_errors} consecutive tool errors ({label} {target})")
                                    else:
                                        consecutive_errors = 0
                                        if label not in ("READ", "LIST", "FIND") or dur >= 2.0:
                                            emit(f"[{ts}] v {label:<6} ({dur:.1f}s)")
                                    active_action = "model reasoning"
                                    write_status("running")

                            elif stype == "agent_response":
                                delta = su.get("text_delta")
                                if delta:
                                    step_texts.setdefault(idx, []).append(str(delta))
                                if state == "DONE":
                                    usage = su.get("usage") or {}
                                    inp = int(usage.get("input_tokens") or 0)
                                    cached = int(usage.get("cache_read_tokens") or 0)
                                    ctx_total = inp + cached
                                    if ctx_total > 0:
                                        last_ctx_tokens = ctx_total
                                        last_cache_pct = int(round((cached / ctx_total) * 100))
                                    msg = shorten("".join(step_texts.pop(idx, [])), 88)
                                    parts = [f"[{ts}] * STEP {idx:<2}"]
                                    if ctx_total > 0:
                                        parts.append(f"ctx={fmt_tokens(ctx_total)} (cache {last_cache_pct}%)")
                                    if msg:
                                        parts.append(f'"{msg}"')
                                    emit(" | ".join(parts))
                                    active_action = "model reasoning"
                                    write_status("running")

                        elif ev == "result":
                            res = parsed.get("result", {})
                            final_status = str(res.get("status", "UNKNOWN"))
                            turns = int(res.get("num_turns") or 0)
                            usage = res.get("usage") or {}
                            inp = int(usage.get("input_tokens") or 0)
                            cached = int(usage.get("cache_read_tokens") or 0)
                            denom = inp + cached
                            hit_pct = int(round((cached / denom) * 100)) if denom > 0 else last_cache_pct
                            err_msg = str(res.get("error") or "")
                            summary = (
                                f"[{ts}] # DONE   status={final_status} turns={turns} "
                                f"in={fmt_tokens(denom or inp)} cache_hit={hit_pct}%"
                            )
                            if err_msg:
                                summary += f" err={shorten(err_msg, 64)}"
                            emit(summary)
                            active_action = f"finished ({final_status})"
                            write_status("done" if final_status == "SUCCESS" else "error")

            elif now >= next_stall_ts:
                ts = fmt_elapsed(now - start_ts)
                quiet_sec = int(now - last_event_ts)
                emit(f"[{ts}] ~ WAIT   {quiet_sec}s quiet (active: {active_action})")
                next_stall_ts = now + max(10, args.stall_sec)
                write_status("running")

        if buf:
            rem_line = buf.decode("utf-8", errors="replace").strip()
            if rem_line:
                raw_fh.write(rem_line + "\n")
                raw_fh.flush()

    if final_status == "RUNNING":
        write_status("finished")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
