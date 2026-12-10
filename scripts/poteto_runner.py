#!/usr/bin/env python3
"""
[A2] Poteto Long-Run v3 Single-Core Orchestrator & Active Telemetry Supervisor.
Pure Python stdlib. Runs out-of-repo from POTETO_SKILL_HOME against any target git repo.
"""
from __future__ import annotations

import argparse
import ast
import enum
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class FailureClass(enum.Enum):
    OPERATOR_INTERRUPT = "OPERATOR_INTERRUPT"
    CONFIG_FATAL = "CONFIG_FATAL"
    INFRA_TRANSIENT = "INFRA_TRANSIENT"
    LOGIC_GATE_FAIL = "LOGIC_GATE_FAIL"
    TAMPER_42 = "TAMPER_42"


SKILL_HOME = Path(os.environ.get("POTETO_SKILL_HOME") or Path(__file__).resolve().parent.parent).resolve()
VERIFY_GATE = SKILL_HOME / "scripts/verify_gate.sh"
INIT_WORKSPACE = SKILL_HOME / "scripts/init_workspace.sh"
TEMPLATE_TASKS = SKILL_HOME / "templates/TASKS.json"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_elapsed(sec: float) -> str:
    total = max(0, int(sec))
    mins, rem = divmod(total, 60)
    return f"{mins:02d}:{rem:02d}"


def fmt_tokens(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def shorten(text: str, limit: int = 96) -> str:
    one = " ".join(text.strip().split())
    return one if len(one) <= limit else one[: limit - 3] + "..."


def emit(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def run_git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        capture_output=True,
        check=check,
    )


def git_dirty(repo: Path) -> str:
    return run_git(repo, "status", "--porcelain").stdout.strip()


def git_head(repo: Path) -> str:
    return run_git(repo, "rev-parse", "HEAD").stdout.strip()


def git_hard_rollback(repo: Path, sha: str) -> None:
    run_git(repo, "reset", "--hard", sha)
    run_git(repo, "clean", "-fd", "-e", ".poteto/runs/")


def terminate_pgid(pgid: int, grace_sec: float = 3.0) -> None:
    if pgid <= 0:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + grace_sec
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.1)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


# ------------------------------------------------------------------
# [G0] Architecture-to-Code Bijection Check (--check-arch)
# ------------------------------------------------------------------
def check_architecture_bijection(skill_root: Path) -> int:
    arch_file = skill_root / "ARCHITECTURE.md"
    if not arch_file.is_file():
        print(f"[ARCH FAIL] Missing {arch_file}", file=sys.stderr)
        return 1

    text = arch_file.read_text(encoding="utf-8")
    m = re.search(r"<!-- ARCH_REGISTRY_START -->(.*?)<!-- ARCH_REGISTRY_END -->", text, re.S)
    if not m:
        print("[ARCH FAIL] Missing ARCH_REGISTRY_START/END markers in ARCHITECTURE.md", file=sys.stderr)
        return 1

    registered: set[str] = set()
    for line in m.group(1).splitlines():
        row = line.strip()
        if not row.startswith("|") or row.startswith("| ---"):
            continue
        cols = [c.strip() for c in row.strip("|").split("|")]
        if len(cols) < 2 or cols[0] == "Node ID":
            continue
        path_cell = cols[1].strip("` ")
        if path_cell:
            registered.add(path_cell)

    ignored_dirs = {".git", "__pycache__"}
    ignored_names = {".DS_Store"}
    actual: set[str] = set()
    for root, dirs, files in os.walk(skill_root):
        dirs[:] = [d for d in dirs if d not in ignored_dirs]
        for fname in files:
            if fname in ignored_names or fname.endswith(".pyc") or fname.endswith(".tmp"):
                continue
            rel = Path(root, fname).relative_to(skill_root).as_posix()
            actual.add(rel)

    unregistered = sorted(actual - registered)
    missing = sorted(registered - actual)
    if unregistered or missing:
        if unregistered:
            print("[ARCH FAIL] Unregistered files in repo (not in ARCHITECTURE.md):", file=sys.stderr)
            for p in unregistered:
                print(f"  + {p}", file=sys.stderr)
        if missing:
            print("[ARCH FAIL] Phantom paths in ARCHITECTURE.md (missing on disk):", file=sys.stderr)
            for p in missing:
                print(f"  - {p}", file=sys.stderr)
        return 1

    print(f"[ARCH PASS] Bijection verified ({len(registered)} registered paths match disk 1-to-1)")
    return 0


# ------------------------------------------------------------------
# [A2.1] Lock, Control State & Crash Reconciler
# ------------------------------------------------------------------
class RepoLock:
    """Mutual exclusion via dedicated non-replaced flock file."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self.fd: int | None = None

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n{utc_now()}\n".encode("utf-8"))
        self.fd = fd
        return True

    def release(self) -> None:
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None


def load_control(path: Path) -> dict[str, Any]:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {
        "in_flight_baseline": "",
        "worker_pgid": 0,
        "current_task_id": "",
        "milestone_counter": 0,
    }


def save_control(path: Path, ctrl: dict[str, Any]) -> None:
    ctrl["updated_at"] = utc_now()
    atomic_write_json(path, ctrl)


def snapshot_locked_hashes(repo: Path, out_file: Path) -> bool:
    """Copy the locked .poteto/immutable.sha256 outside repo (trusted baseline)."""
    src = repo / ".poteto/immutable.sha256"
    if not src.is_file():
        return False
    out_file.write_bytes(src.read_bytes())
    return True


def verify_hashes_against_file(repo: Path, hash_file: Path) -> tuple[bool, list[str]]:
    violations: list[str] = []
    lines = [l.strip() for l in hash_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not lines:
        return False, ["Empty hash manifest"]
    for line in lines:
        if "  " not in line:
            violations.append(f"MALFORMED: {line}")
            continue
        expected, rel = line.split("  ", 1)
        p = repo / rel
        if not p.is_file():
            violations.append(f"DELETED: {rel}")
            continue
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if actual != expected:
            violations.append(f"MODIFIED: {rel}")
    return len(violations) == 0, violations


def run_verify_gate(
    repo: Path,
    mode: str,
    hash_file: Path,
    log_file: Path,
    task_id: str = "",
    baseline: str = "",
    allow_modify_gate: bool = False,
    skip_git_check: bool = False,
) -> int:
    cmd = ["bash", str(VERIFY_GATE), "--repo", str(repo), "--mode", mode, "--hash-file", str(hash_file)]
    if task_id:
        cmd.extend(["--task-id", task_id])
    if baseline:
        cmd.extend(["--baseline", baseline])
    if allow_modify_gate:
        cmd.append("--allow-modify-gate")
    if skip_git_check:
        cmd.append("--skip-git-check")
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("w", encoding="utf-8") as fh:
        res = subprocess.run(cmd, cwd=repo, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    return res.returncode


def reconcile_crash_state(repo: Path, ctrl_path: Path, tmp_hash: Path) -> dict[str, Any]:
    ctrl = load_control(ctrl_path)
    base_sha = str(ctrl.get("in_flight_baseline") or "")
    orphan_pgid = int(ctrl.get("worker_pgid") or 0)
    task_id = str(ctrl.get("current_task_id") or "")

    if orphan_pgid > 0:
        terminate_pgid(orphan_pgid)

    if base_sha:
        valid_base = run_git(repo, "rev-parse", "--verify", f"{base_sha}^{{commit}}", check=False).returncode == 0
        if valid_base:
            cur_head = git_head(repo)
            dirty = git_dirty(repo)
            keep_commit = False
            if cur_head != base_sha and not dirty and task_id:
                try:
                    base_manifest = run_git(repo, "show", f"{base_sha}:.poteto/immutable.sha256").stdout
                    tmp_hash.write_text(base_manifest, encoding="utf-8")
                    rec_log = repo / ".poteto/runs/recovery_gate.log"
                    if run_verify_gate(repo, "fast", tmp_hash, rec_log, task_id=task_id, baseline=base_sha) == 0:
                        keep_commit = True
                        emit(f"[RECOVER] Preserved verified commit {cur_head[:8]} for {task_id}.")
                except subprocess.CalledProcessError:
                    pass
            if not keep_commit and (dirty or cur_head != base_sha):
                emit(f"[RECOVER] Interrupted round detected; restoring clean baseline {base_sha[:8]}...")
                git_hard_rollback(repo, base_sha)
        ctrl["in_flight_baseline"] = ""
        ctrl["worker_pgid"] = 0
        ctrl["current_task_id"] = ""
        save_control(ctrl_path, ctrl)
    return ctrl


# ------------------------------------------------------------------
# [A2.2] Round #0 Plan Validator
# ------------------------------------------------------------------
def validate_plan(repo: Path) -> list[str]:
    errors: list[str] = []
    tasks_path = repo / ".poteto/TASKS.json"
    gate_env_path = repo / ".poteto/gate.env"

    if not tasks_path.is_file():
        return ["Missing .poteto/TASKS.json"]

    if TEMPLATE_TASKS.is_file() and tasks_path.read_bytes() == TEMPLATE_TASKS.read_bytes():
        errors.append(".poteto/TASKS.json is still identical to the unedited template")

    try:
        data = json.loads(tasks_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"Invalid JSON in .poteto/TASKS.json: {exc}"]

    tasks = data.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        errors.append("TASKS.json must contain a non-empty 'tasks' list")
        tasks = []

    protected = data.get("protected_paths")
    if not isinstance(protected, list) or not protected:
        errors.append("TASKS.json must declare non-empty 'protected_paths'")
    else:
        for rel in protected:
            if not (repo / rel).is_file():
                errors.append(f"protected_paths entry missing on disk: {rel}")

    completed_ids = set(data.get("completed_ids", []))
    seen_ids: set[str] = set()
    id_to_deps: dict[str, list[str]] = {}
    for idx, t in enumerate(tasks):
        if not isinstance(t, dict):
            errors.append(f"tasks[{idx}] is not an object")
            continue
        tid = t.get("id")
        if not isinstance(tid, str) or not tid.strip():
            errors.append(f"tasks[{idx}] missing valid string 'id'")
            continue
        if tid in seen_ids:
            errors.append(f"Duplicate task id: {tid}")
        seen_ids.add(tid)

        deps = t.get("depends_on", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            errors.append(f"Task {tid}: depends_on must be a list of strings")
            deps = []
        id_to_deps[tid] = deps

        acmd = t.get("acceptance_cmd")
        if t.get("status", "pending") == "pending":
            if not isinstance(acmd, str) or not acmd.strip():
                errors.append(f"Task {tid}: pending task must have a non-empty string acceptance_cmd")

        tfiles = t.get("target_files")
        if tfiles is not None:
            if not isinstance(tfiles, list) or not all(isinstance(f, str) for f in tfiles):
                errors.append(f"Task {tid}: target_files must be a list of strings")
            elif len(tfiles) > 4:
                errors.append(f"Task {tid}: target_files has {len(tfiles)} files (max 4 per atomic unit)")

    known_ids = seen_ids | completed_ids
    for tid, deps in id_to_deps.items():
        for d in deps:
            if d not in known_ids:
                errors.append(f"Task {tid}: dangling depends_on '{d}' not found in tasks or completed_ids")

    # Cycle detection (DFS 3-color)
    color: dict[str, int] = {}

    def dfs(node: str) -> bool:
        color[node] = 1
        for dep in id_to_deps.get(node, []):
            if dep not in id_to_deps:
                continue
            c = color.get(dep, 0)
            if c == 1 or (c == 0 and dfs(dep)):
                return True
        color[node] = 2
        return False

    for tid in id_to_deps:
        if color.get(tid, 0) == 0 and dfs(tid):
            errors.append(f"Cyclic dependency detected involving task {tid}")
            break

    # Validate gate.env syntax, placeholders, and premature internal imports
    if not gate_env_path.is_file():
        errors.append("Missing .poteto/gate.env")
    else:
        gate_text = gate_env_path.read_text(encoding="utf-8")
        if "Configure FAST_GATE_CMD in .poteto/gate.env" in gate_text:
            errors.append("FAST_GATE_CMD in .poteto/gate.env is still the template placeholder")
        if "Configure MILESTONE_GATE_CMD in .poteto/gate.env" in gate_text:
            errors.append("MILESTONE_GATE_CMD in .poteto/gate.env is still the template placeholder")
        chk = subprocess.run(["bash", "-n", str(gate_env_path)], capture_output=True, text=True)
        if chk.returncode != 0:
            errors.append(f".poteto/gate.env bash syntax error: {chk.stderr.strip()}")

        # Extract heredoc python blocks in gate.env to flag imports of unimplemented local modules
        stdlib = getattr(sys, "stdlib_module_names", set())
        for py_block in re.findall(r"<<['\"]?PYEOF['\"]?\n(.*?)\nPYEOF", gate_text, re.S):
            try:
                tree = ast.parse(py_block)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                mods: list[str] = []
                if isinstance(node, ast.Import):
                    mods = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    mods = [node.module.split(".")[0]]
                for mod in mods:
                    if mod in stdlib:
                        continue
                    if (repo / mod).exists() or (repo / f"{mod}.py").is_file():
                        continue
                    if importlib.util.find_spec(mod) is not None:
                        continue
                    errors.append(
                        f".poteto/gate.env imports unimplemented local module '{mod}'; keep gate.env black-box (CLI/unittest)"
                    )

    return errors


# ------------------------------------------------------------------
# [A2.3] & [A2.4] Process-Group Supervisor, NDJSON Projector & Watchdog
# ------------------------------------------------------------------
def describe_tool(tool_name: str, params: dict[str, Any], cwd: str) -> tuple[str, str]:
    p = params or {}

    def rel(raw: str) -> str:
        if not raw:
            return ""
        try:
            rp = Path(raw)
            if rp.is_absolute():
                return str(rp.relative_to(cwd))
        except ValueError:
            pass
        return raw

    if tool_name == "run_command":
        return "CMD", shorten(str(p.get("CommandLine", "")), 90)
    if tool_name in ("view_file", "read_file"):
        return "READ", rel(str(p.get("AbsolutePath") or p.get("Path") or ""))
    if tool_name in ("write_to_file", "write_file"):
        return "WRITE", rel(str(p.get("TargetFile") or p.get("Path") or ""))
    if tool_name in ("replace_file_content", "multi_replace_file_content", "edit_file", "sed_file"):
        return "EDIT", rel(str(p.get("TargetFile") or p.get("Path") or ""))
    if tool_name in ("grep_search", "find_by_name"):
        q = p.get("Query") or p.get("Pattern") or ""
        loc = rel(str(p.get("SearchPath") or p.get("SearchDirectory") or ""))
        return "FIND", shorten(f"{q} {loc}".strip(), 84)
    if tool_name == "list_dir":
        return "LIST", rel(str(p.get("DirectoryPath") or ""))
    if tool_name == "invoke_subagent":
        return "AGENT", shorten(str(p.get("Role") or p.get("TypeName") or "subagent"), 72)
    return tool_name.upper()[:6], shorten(json.dumps(p, ensure_ascii=False), 72) if p else ""


def build_engine_cmd(args: argparse.Namespace, prompt_file: Path, prompt_text: str) -> list[str]:
    engine = args.engine
    if engine == "agy":
        cmd = [args.agy_bin, "-p", prompt_text, "--print-timeout", args.timeout, "--output-format", "stream-json"]
        if args.safe_mode:
            cmd.extend(["--mode", args.agy_mode])
        else:
            cmd.append("--dangerously-skip-permissions")
        if args.model:
            cmd.extend(["--model", args.model])
        if args.effort:
            cmd.extend(["--effort", args.effort])
        return cmd
    if engine in ("pi", "pi-agent"):
        cmd = [args.pi_bin, "-p", "--no-session"]
        if args.provider:
            cmd.extend(["--provider", args.provider])
        if args.model:
            cmd.extend(["--model", args.model])
        if args.effort:
            cmd.extend(["--thinking", args.effort])
        cmd.append(prompt_text)
        return cmd
    if engine == "claude":
        return ["claude", "-p", prompt_text]
    if engine == "codex":
        return ["codex", "exec", prompt_text]
    if engine == "grok":
        return ["grok", "-p", prompt_text]
    if engine == "custom":
        if not args.custom_cmd:
            raise RuntimeError("AGENT_ENGINE=custom requires CUSTOM_AGENT_CMD")
        return ["bash", "-c", f'{args.custom_cmd} "{prompt_file}"']
    raise RuntimeError(f"Unsupported engine: {engine}")


def run_antigravity_rpc(prompt_text: str, task_id: str, model: str, timeout_sec: int, log_path: Path) -> tuple[int, FailureClass | None, str]:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    project_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "")
    if not addr or not csrf:
        return 1, FailureClass.CONFIG_FATAL, "Missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN"

    def call_rpc(method: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            f"http://{addr}/product.v1.ConversationService/{method}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))

    body: dict[str, Any] = {
        "title": f"Poteto Long-Run {task_id}",
        "model": model or "pro",
        "tags": ["poteto-longrun"],
        "prompt": [{"text": prompt_text}],
    }
    if project_id:
        body["projectId"] = project_id
    created = call_rpc("CreateConversation", body)
    conv_id = created.get("conversation", {}).get("id", "")
    if not conv_id:
        return 1, FailureClass.INFRA_TRANSIENT, f"CreateConversation failed: {created}"

    emit(f"[00:00] INIT   antigravity conv={conv_id[:8]} model={body['model']}")
    start = time.monotonic()
    time.sleep(3)
    while time.monotonic() - start < timeout_sec:
        res = call_rpc("GetConversation", {"conversationId": conv_id})
        if res.get("state", {}).get("runState") == "RUN_STATE_IDLE":
            log_path.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
            emit(f"[{fmt_elapsed(time.monotonic() - start)}] # DONE   antigravity conv={conv_id[:8]} IDLE")
            return 0, None, ""
        time.sleep(5)
    return 124, FailureClass.INFRA_TRANSIENT, f"Conversation {conv_id} exceeded {timeout_sec}s"


class SignalGuard:
    def __init__(self) -> None:
        self.interrupted = False
        self.active_pgid = 0
        self._in_critical = False

    def handle(self, signum: int, _frame: Any) -> None:
        self.interrupted = True
        if not self._in_critical and self.active_pgid > 0:
            try:
                os.killpg(self.active_pgid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass


def run_supervised_worker(
    repo: Path,
    args: argparse.Namespace,
    prompt_file: Path,
    task_id: str,
    task_title: str,
    round_num: int,
    max_rounds: int,
    raw_log: Path,
    ctrl_path: Path,
    ctrl: dict[str, Any],
    sig_guard: SignalGuard,
) -> tuple[int, FailureClass | None, str]:
    prompt_text = prompt_file.read_text(encoding="utf-8")
    if args.engine == "antigravity":
        return run_antigravity_rpc(prompt_text, task_id, args.model, args.round_timeout_sec, raw_log)

    cmd = build_engine_cmd(args, prompt_file, prompt_text)
    status_path = repo / ".poteto/runs/STATUS.json"
    raw_log.parent.mkdir(parents=True, exist_ok=True)

    proc = subprocess.Popen(
        cmd,
        cwd=repo,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    sig_guard.active_pgid = proc.pid
    ctrl["worker_pgid"] = proc.pid
    save_control(ctrl_path, ctrl)

    start_ts = time.monotonic()
    last_event_ts = start_ts
    next_wait_ts = start_ts + max(15, args.stall_warn_sec)
    active_action = "model startup"
    tool_active = False
    seen_init = False
    step_texts: dict[int, list[str]] = {}
    step_count = 0
    last_ctx_tokens = 0
    last_cache_pct = 0
    consecutive_tool_errors = 0
    pre_init_lines: list[str] = []
    classified_failure: FailureClass | None = None
    failure_detail = ""
    exit_re = re.compile(r"Command exited with code (\d+)")

    def write_status(state_label: str) -> None:
        atomic_write_json(
            status_path,
            {
                "task_id": task_id,
                "task_title": task_title,
                "round": round_num,
                "max_rounds": max_rounds,
                "state": state_label,
                "elapsed_sec": int(time.monotonic() - start_ts),
                "step_count": step_count,
                "active_action": active_action,
                "ctx_tokens": last_ctx_tokens,
                "cache_hit_pct": last_cache_pct,
                "consecutive_tool_errors": consecutive_tool_errors,
                "raw_log": str(raw_log.relative_to(repo)) if raw_log.is_relative_to(repo) else str(raw_log),
                "updated_at": utc_now(),
            },
        )

    write_status("running")
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    buf = b""
    post_exit_deadline: float | None = None

    with raw_log.open("w", encoding="utf-8", errors="replace") as raw_fh:
        while True:
            if sig_guard.interrupted:
                classified_failure = FailureClass.OPERATOR_INTERRUPT
                failure_detail = "Interrupted by operator signal"
                break

            now = time.monotonic()
            if now - start_ts >= args.round_timeout_sec:
                classified_failure = FailureClass.INFRA_TRANSIENT
                failure_detail = f"Round exceeded hard timeout ({args.round_timeout_sec}s)"
                emit(f"[{fmt_elapsed(now - start_ts)}] ! TIMEOUT {failure_detail}")
                break

            if not tool_active and args.idle_kill_sec > 0 and (now - last_event_ts) >= args.idle_kill_sec:
                classified_failure = FailureClass.INFRA_TRANSIENT
                failure_detail = f"Stream idle for {int(now - last_event_ts)}s (active: {active_action})"
                emit(f"[{fmt_elapsed(now - start_ts)}] ! WATCHDOG {failure_detail}")
                break

            ready, _, _ = select.select([fd], [], [], 0.5)
            if ready:
                chunk = os.read(fd, 8192)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw_bytes, buf = buf.split(b"\n", 1)
                    line = raw_bytes.decode("utf-8", errors="replace")
                    raw_fh.write(line + "\n")
                    raw_fh.flush()

                    last_event_ts = time.monotonic()
                    next_wait_ts = last_event_ts + max(15, args.stall_warn_sec)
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
                        if not seen_init:
                            pre_init_lines.append(stripped)
                            low = stripped.lower()
                            if args.engine == "agy" and (
                                "authentication required" in low
                                or ("auto-denied" in low and "jetski:" in low)
                            ):
                                classified_failure = FailureClass.CONFIG_FATAL
                                failure_detail = shorten(stripped, 160)
                                emit(f"[{ts}] ! FATAL  {failure_detail}")
                                break
                        active_action = shorten(stripped, 64)
                        write_status("running")
                        continue

                    ev = parsed.get("event")
                    if ev == "init":
                        seen_init = True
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
                            label, target = describe_tool(tname, tinfo.get("parameters", {}), str(repo))
                            if state == "ACTIVE":
                                tool_active = True
                                active_action = f"{label} {target}".strip()
                                emit(f"[{ts}] > {label:<6} {target}")
                                write_status("running")
                            elif state == "DONE":
                                tool_active = False
                                dur = float(su.get("duration_seconds") or 0.0)
                                out = str(tinfo.get("output") or "")
                                m = exit_re.search(out)
                                exit_code = int(m.group(1)) if m else 0
                                is_err = exit_code != 0 or out.startswith("Error:")
                                if is_err:
                                    consecutive_tool_errors += 1
                                    emit(f"[{ts}] x {label:<6} exit={exit_code} ({dur:.1f}s) {shorten(out, 72)}")
                                    if consecutive_tool_errors >= 3:
                                        emit(f"[{ts}] ! WARN   {consecutive_tool_errors} consecutive tool errors")
                                else:
                                    consecutive_tool_errors = 0
                                    if label not in ("READ", "LIST", "FIND") or dur >= 2.0:
                                        emit(f"[{ts}] v {label:<6} ({dur:.1f}s)")
                                active_action = "model reasoning"
                                write_status("running")

                        elif stype == "agent_response":
                            delta = su.get("text_delta")
                            if delta:
                                step_texts.setdefault(idx, []).append(str(delta))
                            if state in ("DONE", "ERROR"):
                                usage = su.get("usage") or {}
                                inp = int(usage.get("input_tokens") or 0)
                                cached = int(usage.get("cache_read_tokens") or 0)
                                ctx_total = inp + cached
                                if ctx_total > 0:
                                    last_ctx_tokens = ctx_total
                                    last_cache_pct = int(round((cached / ctx_total) * 100))
                                msg = shorten("".join(step_texts.pop(idx, [])), 84)
                                dur = float(su.get("duration_seconds") or 0.0)
                                marker = "x" if state == "ERROR" else "*"
                                parts = [f"[{ts}] {marker} STEP {idx:<2}"]
                                if state == "ERROR":
                                    parts.append(f"ERROR ({dur:.0f}s, retrying if transient)")
                                if ctx_total > 0:
                                    parts.append(f"ctx={fmt_tokens(ctx_total)} (cache {last_cache_pct}%)")
                                if msg:
                                    parts.append(f'"{msg}"')
                                emit(" | ".join(parts))
                                active_action = "model reasoning"
                                write_status("running")

                        elif stype == "error_message":
                            emit(f"[{ts}] ! STREAM error_message step={idx} state={state}")
                            write_status("running")

                    elif ev == "result":
                        res = parsed.get("result", {})
                        r_status = str(res.get("status", "UNKNOWN"))
                        turns = int(res.get("num_turns") or 0)
                        usage = res.get("usage") or {}
                        inp = int(usage.get("input_tokens") or 0)
                        cached = int(usage.get("cache_read_tokens") or 0)
                        denom = inp + cached
                        hit_pct = int(round((cached / denom) * 100)) if denom > 0 else last_cache_pct
                        err_msg = str(res.get("error") or "")
                        summary = f"[{ts}] # DONE   status={r_status} turns={turns} in={fmt_tokens(denom or inp)} cache_hit={hit_pct}%"
                        if err_msg:
                            summary += f" err={shorten(err_msg, 64)}"
                        emit(summary)

                        if r_status != "SUCCESS":
                            low_err = err_msg.lower()
                            if any(k in low_err for k in ("authentication required", "invalid model", "permission", "auto-denied")):
                                classified_failure = FailureClass.CONFIG_FATAL
                                failure_detail = err_msg or f"result.status={r_status}"
                            elif any(k in low_err for k in ("timeout", "deadline", "eof", "connection", "rate limit", "503", "429")):
                                classified_failure = FailureClass.INFRA_TRANSIENT
                                failure_detail = err_msg or f"result.status={r_status}"
                        active_action = f"finished ({r_status})"
                        write_status("done" if r_status == "SUCCESS" else "error")

                if classified_failure is not None:
                    break
            else:
                if proc.poll() is not None:
                    if post_exit_deadline is None:
                        post_exit_deadline = now + 2.0
                    elif now >= post_exit_deadline:
                        break
                elif now >= next_wait_ts:
                    ts = fmt_elapsed(now - start_ts)
                    quiet = int(now - last_event_ts)
                    emit(f"[{ts}] ~ WAIT   {quiet}s quiet (active: {active_action})")
                    next_wait_ts = now + max(15, args.stall_warn_sec)
                    write_status("running")

        if buf:
            rem = buf.decode("utf-8", errors="replace").strip()
            if rem:
                raw_fh.write(rem + "\n")
                raw_fh.flush()

    # Always ensure worker process group is completely dead before returning (prevents .git/index.lock races)
    sig_guard._in_critical = True
    try:
        if classified_failure is not None or proc.poll() is None:
            terminate_pgid(proc.pid)
        try:
            rc = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            terminate_pgid(proc.pid, grace_sec=0.5)
            rc = proc.wait(timeout=5)
        proc.stdout.close()
    finally:
        sig_guard.active_pgid = 0
        sig_guard._in_critical = False

    if sig_guard.interrupted or (classified_failure is None and rc in (-signal.SIGINT, -signal.SIGTERM, 130, 143)):
        return 130, FailureClass.OPERATOR_INTERRUPT, "Interrupted by operator"
    return rc, classified_failure, failure_detail


# ------------------------------------------------------------------
# [A2.5] Queue Helpers, Compaction & Failure Recording
# ------------------------------------------------------------------
def pick_next_task(repo: Path) -> dict[str, Any] | None:
    data = json.loads((repo / ".poteto/TASKS.json").read_text(encoding="utf-8"))
    done_ids = set(data.get("completed_ids", []))
    for t in data.get("tasks", []):
        if t.get("status") == "done":
            done_ids.add(t["id"])
    for t in data.get("tasks", []):
        if t.get("status") != "pending":
            continue
        if int(t.get("attempts", 0)) >= int(t.get("max_attempts", 3)):
            continue
        if int(t.get("infra_retries", 0)) >= int(t.get("max_infra_retries", 3)):
            continue
        if set(t.get("depends_on", [])).issubset(done_ids):
            return t
    return None


def compute_error_sig(log_file: Path) -> tuple[str, str]:
    text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else ""
    lines = [l.rstrip() for l in text.splitlines() if l.strip()]
    tail = "\n".join(lines[-40:])
    norm = re.sub(r"\b[0-9a-f]{7,40}\b", "<SHA>", tail)
    norm = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}[Z.\d+-]*", "<TS>", norm)
    norm = re.sub(r"/tmp/poteto_[a-zA-Z0-9_.-]+", "<TMP>", norm)
    norm = re.sub(r"\b\d+ms\b|\b\d+\.\d+s\b", "<DUR>", norm)
    sig = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    excerpt = "\n".join(lines[-25:])[-1500:]
    return sig, excerpt


def record_task_failure(
    repo: Path,
    task_id: str,
    fclass: FailureClass,
    log_ref: str,
    err_sig: str = "",
    excerpt: str = "",
) -> None:
    p = repo / ".poteto/TASKS.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    for t in data.get("tasks", []):
        if t.get("id") != task_id:
            continue
        t["last_failure_log"] = log_ref
        if fclass == FailureClass.TAMPER_42:
            t["attempts"] = int(t.get("attempts", 0)) + 1
            t["status"] = "blocked"
            t["block_reason"] = f"TAMPERING VIOLATION (exit 42). See {log_ref}"
            emit(f"[CIRCUIT BREAK] {task_id} blocked due to referee tampering (exit 42).")
        elif fclass == FailureClass.INFRA_TRANSIENT:
            infra = int(t.get("infra_retries", 0)) + 1
            max_infra = int(t.get("max_infra_retries", 3))
            t["infra_retries"] = infra
            t["last_error_excerpt"] = excerpt
            if infra >= max_infra:
                t["status"] = "blocked"
                t["block_reason"] = f"INFRA_TRANSIENT LIMIT ({infra}/{max_infra}): {shorten(excerpt, 120)}"
                emit(f"[CIRCUIT BREAK] {task_id} blocked after {infra}/{max_infra} transient infra failures.")
            else:
                t["status"] = "pending"
                emit(f"[INFRA RETRY] {task_id} transient failure {infra}/{max_infra} (0 logic attempts charged).")
        else:
            prev_sig = str(t.get("last_error_sig", ""))
            attempts = int(t.get("attempts", 0)) + 1
            max_attempts = int(t.get("max_attempts", 3))
            t["attempts"] = attempts
            t["last_error_sig"] = err_sig
            t["last_error_excerpt"] = excerpt
            if prev_sig and prev_sig == err_sig:
                t["status"] = "blocked"
                t["block_reason"] = f"THRASHING DETECTED: identical error signature ({err_sig}) twice. See {log_ref}"
                emit(f"[CIRCUIT BREAK] {task_id} blocked due to consecutive identical error ({err_sig}).")
            elif attempts >= max_attempts:
                t["status"] = "blocked"
                t["block_reason"] = f"MAX ATTEMPTS EXHAUSTED ({attempts}/{max_attempts}). See {log_ref}"
                emit(f"[CIRCUIT BREAK] {task_id} blocked after {attempts}/{max_attempts} failed attempts.")
            else:
                t["status"] = "pending"
                emit(f"[RETRY SCHEDULED] {task_id} attempt {attempts}/{max_attempts} failed (sig={err_sig}).")
        break
    atomic_write_json(p, data)
    run_git(repo, "add", ".poteto/TASKS.json")
    run_git(repo, "commit", "-m", f"chore(poteto): record {fclass.value} for {task_id}", "--quiet")


def maybe_compact_state(repo: Path, threshold: int) -> None:
    tasks_path = repo / ".poteto/TASKS.json"
    archive_path = repo / ".poteto/TASKS.archive.json"
    data = json.loads(tasks_path.read_text(encoding="utf-8"))
    done_tasks = [t for t in data.get("tasks", []) if t.get("status") == "done"]
    if len(done_tasks) < threshold:
        return
    completed_ids = set(data.get("completed_ids", []))
    active = []
    archived = []
    for t in data.get("tasks", []):
        if t.get("status") == "done":
            completed_ids.add(t["id"])
            t["archived_at"] = utc_now()
            archived.append(t)
        else:
            active.append(t)
    arch_data = json.loads(archive_path.read_text(encoding="utf-8")) if archive_path.is_file() else {"archived_tasks": []}
    arch_data["archived_tasks"].extend(archived)
    atomic_write_json(archive_path, arch_data)
    data["completed_ids"] = sorted(completed_ids)
    data["tasks"] = active
    atomic_write_json(tasks_path, data)
    run_git(repo, "add", ".poteto/TASKS.json", ".poteto/TASKS.archive.json")
    run_git(repo, "commit", "-m", "chore(poteto): compact completed tasks into TASKS.archive.json", "--quiet")
    emit(f"[COMPACT] Archived {len(archived)} tasks -> .poteto/TASKS.archive.json (active: {len(active)})")


def build_worker_prompt(repo: Path, task: dict[str, Any]) -> str:
    tid = task["id"]
    allow = "true" if task.get("allow_modify_gate", False) else "false"
    return f"""You are running inside a fresh, zero-history poteto-longrun worker session in repository: {repo}
Execute ONLY the single atomic task below, prove it works against real artifacts, commit atomically, and exit.

=== HARD RULES ===
1. Scope: Work ONLY on task {tid}. Do not touch unrelated files or start other tasks.
2. Immutability (allow_modify_gate={allow}): Never modify protected referee files (.poteto/SPEC.md, .poteto/gate.env, .poteto/immutable.sha256, or any path in protected_paths), nor edit protected_paths, allow_modify_gate, or acceptance_cmd in .poteto/TASKS.json unless allow_modify_gate=true. Violations trigger exit 42 and hard rollback.
3. Cold Load Only: Read ONLY .poteto/SPEC.md, .poteto/INVARIANTS.md, .poteto/HANDOFF.md, the last 20 lines of .poteto/decisions.tsv, and source files relevant to {tid}. Never scan .poteto/runs/ or .poteto/TASKS.archive.json.
4. Retry Context: If attempts > 0 below, read last_error_excerpt carefully and fix the root cause.
5. Prove It Works: Run real verification commands and task acceptance_cmd. Never add .skip/@ts-ignore or weaken tests.
6. Human Escalation (Legal Exit): If blocked by missing secrets, ambiguous semantics, or destructive decisions, write .poteto/BLOCKED.md, set {tid} status to "needs_human" in .poteto/TASKS.json, and EXIT cleanly.
7. Normal Exit Contract:
   - Set task {tid} status to "done" in .poteto/TASKS.json.
   - Append 1 concise 5-column TSV row to .poteto/decisions.tsv (citing the architecture node ID if applicable).
   - OVERWRITE (do not append) .poteto/HANDOFF.md within 100 lines.
   - Make ONE atomic git commit leaving working tree clean, then EXIT.

=== TARGET TASK ({tid}) ===
{json.dumps(task, indent=2, ensure_ascii=False)}
"""


def build_plan_prompt(repo: Path, goal: str, prior_errors: list[str] | None = None) -> str:
    err_block = ""
    if prior_errors:
        joined = "\n".join(f"- {e}" for e in prior_errors)
        err_block = f"\n=== PREVIOUS PLAN VALIDATION ERRORS (FIX ALL) ===\n{joined}\n"
    return f"""You are Round #0 (bootstrap planner) for poteto-longrun in repository: {repo}.
Inspect the repository and populate the initial planning contract for the goal below, then exit cleanly.

=== GOAL ===
{goal}
{err_block}
=== REQUIRED ACTIONS ===
1. Fill .poteto/SPEC.md with Objective, Non-Goals, End-to-End Acceptance Criteria, and a concise Architecture Map table (Node ID -> Path -> Role).
2. Fill .poteto/INVARIANTS.md with hard constraints (max 30 lines).
3. Decompose the goal into small, verifiable atomic tasks inside .poteto/TASKS.json:
   - Preserve top-level "version", "protected_paths" ([".poteto/SPEC.md", ".poteto/gate.env"]), "completed_ids".
   - Keep each atomic task small (1-3 target files in optional "target_files", roughly 10-25 tool steps).
   - Give every task a real, non-empty string "acceptance_cmd" and optional "arch_nodes".
   - Ensure all "depends_on" IDs exist and the DAG has no cycles.
4. Configure black-box FAST_GATE_CMD and MILESTONE_GATE_CMD inside .poteto/gate.env (run test suites and CLI/file checks; do NOT import unimplemented internal local modules).
5. Do NOT implement product features yet. Only edit .poteto/SPEC.md, .poteto/INVARIANTS.md, .poteto/TASKS.json, and .poteto/gate.env, then EXIT.
"""


def print_queue_banner(repo: Path, task: dict[str, Any], round_num: int, max_rounds: int) -> None:
    data = json.loads((repo / ".poteto/TASKS.json").read_text(encoding="utf-8"))
    archived = len(data.get("completed_ids", []))
    tasks = data.get("tasks", [])
    done = archived + sum(1 for t in tasks if t.get("status") == "done")
    total = archived + len(tasks)
    bar = "#" * done + "-" * max(0, total - done)
    pending = [t["id"] for t in tasks if t.get("status") == "pending" and t["id"] != task["id"]]
    nxt = pending[0] if pending else "none"
    emit("")
    emit("--------------------------------------------------")
    emit(f"[QUEUE {done}/{total}] [{bar}] Current: {task['id']} | Next: {nxt}")
    emit(f"[ROUND {round_num}/{max_rounds}] Task={task['id']} | {task.get('title', '')}")
    emit("--------------------------------------------------")


def print_summary(repo: Path, rounds: int, engine: str, once: bool) -> None:
    data = json.loads((repo / ".poteto/TASKS.json").read_text(encoding="utf-8"))
    counts = Counter(t.get("status", "unknown") for t in data.get("tasks", []))
    archived = len(data.get("completed_ids", []))
    emit("")
    emit("==================================================")
    emit(f"[POTETO LONG-RUN SUMMARY] rounds={rounds} engine={engine} once={once}")
    emit(f"  Archived Done : {archived}")
    emit(f"  Active Done   : {counts.get('done', 0)}")
    emit(f"  Pending       : {counts.get('pending', 0)}")
    emit(f"  Needs Human   : {counts.get('needs_human', 0)}")
    emit(f"  Blocked       : {counts.get('blocked', 0)}")
    for t in data.get("tasks", []):
        if t.get("status") in ("blocked", "needs_human"):
            emit(f"    -> [{t['status'].upper()}] {t['id']}: {t.get('block_reason', t.get('title', ''))}")
    emit("==================================================")


def parse_args() -> argparse.Namespace:
    default_engine = os.environ.get("AGENT_ENGINE", "")
    if not default_engine:
        if shutil.which("agy"):
            default_engine = "agy"
        elif shutil.which("pi"):
            default_engine = "pi"
        elif os.environ.get("ANTIGRAVITY_LS_ADDRESS") and os.environ.get("ANTIGRAVITY_CSRF_TOKEN"):
            default_engine = "antigravity"
        else:
            default_engine = "agy"

    ap = argparse.ArgumentParser(description="Poteto Long-Run v3 Durable Orchestrator")
    ap.add_argument("--goal", default="", help="Goal for auto-bootstrapping .poteto/ if not initialized yet")
    ap.add_argument("--repo", default=".", help="Target repository directory (default: current directory)")
    ap.add_argument("--every", type=int, default=int(os.environ.get("INTERVAL_SEC", "0")), help="Wall-clock interval between rounds in seconds (3600 = hourly, 0 = continuous)")
    ap.add_argument("--max-rounds", type=int, default=int(os.environ.get("MAX_ROUNDS", "50")), help="Maximum task rounds to run (default: 50)")
    ap.add_argument("--once", action="store_true", help="Run at most one task round and exit")
    ap.add_argument("--engine", default=default_engine, help="agy | pi | antigravity | claude | codex | grok | custom")
    ap.add_argument("--provider", default=os.environ.get("PI_PROVIDER", ""), help="Provider passed to pi")
    ap.add_argument("--model", default=os.environ.get("AGY_MODEL", os.environ.get("PI_MODEL", "")), help="Model slug passed to agy or pi")
    ap.add_argument("--effort", default=os.environ.get("AGY_EFFORT", os.environ.get("PI_THINKING", "")), help="Reasoning/thinking effort")
    ap.add_argument("--timeout", default=os.environ.get("AGY_TIMEOUT", "50m"), help="Per-round agy --print-timeout (default: 50m)")
    ap.add_argument("--safe-mode", action="store_true", default=(os.environ.get("AGY_YOLO", "true").lower() == "false"), help="Use agy --mode auto instead of --dangerously-skip-permissions")
    ap.add_argument("--yolo", action="store_true", help="Explicitly pass --dangerously-skip-permissions to agy (default)")
    ap.add_argument("--no-sync", action="store_true", help="Handled by run.sh; skip skill repo git pull")
    ap.add_argument("--check-arch", action="store_true", help="Verify ARCHITECTURE.md component bijection for poteto-longrun and exit")
    ap.add_argument("--milestone-every", type=int, default=int(os.environ.get("MILESTONE_EVERY", "3")))
    ap.add_argument("--compact-threshold", type=int, default=int(os.environ.get("COMPACT_THRESHOLD", "5")))
    ap.add_argument("--pause-on-human", action="store_true", default=(os.environ.get("PAUSE_ON_HUMAN", "false").lower() == "true"))
    ap.add_argument("--round-timeout-sec", type=int, default=int(os.environ.get("ROUND_TIMEOUT_SEC", "3000")))
    ap.add_argument("--idle-kill-sec", type=int, default=int(os.environ.get("STREAM_IDLE_SEC", "420")))
    ap.add_argument("--stall-warn-sec", type=int, default=int(os.environ.get("STALL_WARN_SEC", "45")))
    ap.add_argument("--max-duration-sec", type=int, default=int(os.environ.get("MAX_DURATION_SEC", "0")))
    args = ap.parse_args()
    if args.yolo:
        args.safe_mode = False
    args.agy_bin = os.environ.get("AGY_BIN", "agy")
    args.agy_mode = os.environ.get("AGY_MODE", "auto")
    args.pi_bin = os.environ.get("PI_BIN", "pi")
    args.custom_cmd = os.environ.get("CUSTOM_AGENT_CMD", "")
    if args.once:
        args.max_rounds = 1
    return args


def verify_engine_available(args: argparse.Namespace) -> bool:
    if args.engine == "agy" and not shutil.which(args.agy_bin):
        print("[CONFIG_FATAL] Antigravity CLI (agy) not found. Install via:", file=sys.stderr)
        print("  curl -fsSL https://antigravity.google/cli/install.sh | bash", file=sys.stderr)
        return False
    if args.engine in ("pi", "pi-agent") and not shutil.which(args.pi_bin):
        print("[CONFIG_FATAL] pi-agent CLI (pi) not found in PATH.", file=sys.stderr)
        return False
    if args.engine == "custom" and not args.custom_cmd:
        print("[CONFIG_FATAL] --engine custom requires CUSTOM_AGENT_CMD.", file=sys.stderr)
        return False
    return True


def read_pre_clean_cmd(repo: Path) -> str:
    gate_env = repo / ".poteto/gate.env"
    if not gate_env.is_file():
        return ""
    for line in gate_env.read_text(encoding="utf-8").splitlines():
        m = re.match(r'^PRE_CLEAN_CMD=(["\']?)(.*)\1$', line.strip())
        if m:
            return m.group(2).strip()
    return ""


def main() -> int:
    args = parse_args()
    if args.check_arch:
        return check_architecture_bijection(SKILL_HOME)

    if not verify_engine_available(args):
        return 3

    repo = Path(args.repo).resolve()
    repo.mkdir(parents=True, exist_ok=True)

    # Auto-init git repo if --goal provided
    if not (repo / ".git").is_dir():
        if not args.goal:
            print(f"[ERROR] {repo} is not a git repository. Pass --goal \"...\" to auto-initialize.", file=sys.stderr)
            return 1
        emit(f"[INIT] Initializing git repository in {repo} ...")
        run_git(repo, "init")
        if not [p for p in repo.iterdir() if p.name != ".git"]:
            (repo / ".gitkeep").touch()
        run_git(repo, "add", "-A")
        run_git(repo, "commit", "-q", "-m", "chore: initial baseline commit")

    repo = Path(run_git(repo, "rev-parse", "--show-toplevel").stdout.strip())
    runs_dir = repo / ".poteto/runs"
    runs_dir.mkdir(parents=True, exist_ok=True)

    lock = RepoLock(runs_dir / "runner.lock")
    if not lock.acquire():
        emit("[LOCK] Another poteto_runner instance holds runner.lock. Exiting cleanly.")
        return 0

    sig_guard = SignalGuard()
    signal.signal(signal.SIGINT, sig_guard.handle)
    signal.signal(signal.SIGTERM, sig_guard.handle)

    tmp_dir = Path(tempfile.mkdtemp(prefix="poteto_guard."))
    tmp_hash = tmp_dir / "guard.sha256"
    tmp_prompt = tmp_dir / "prompt.md"

    try:
        ctrl_path = runs_dir / "control.json"
        ctrl = reconcile_crash_state(repo, ctrl_path, tmp_hash)

        # Round #0 Auto-Bootstrap if .poteto/TASKS.json does not exist
        if not (repo / ".poteto/TASKS.json").is_file():
            if not args.goal:
                print(f"[ERROR] .poteto/TASKS.json missing in {repo}. Pass --goal \"...\" to bootstrap.", file=sys.stderr)
                return 1
            if git_dirty(repo):
                print("[ERROR] Working tree is dirty before Round #0 bootstrap. Commit or stash changes first.", file=sys.stderr)
                return 1

            base_before_r0 = git_head(repo)
            subprocess.run(["bash", str(INIT_WORKSPACE), str(repo)], check=True, stdin=subprocess.DEVNULL)

            plan_errors: list[str] = []
            for plan_attempt in (1, 2):
                tmp_prompt.write_text(build_plan_prompt(repo, args.goal, plan_errors or None), encoding="utf-8")
                plan_log = runs_dir / f"round0_plan_try{plan_attempt}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.log"
                emit(f"[BOOTSTRAP] Running Round #0 planner (attempt {plan_attempt}/2, engine={args.engine}) ...")
                rc, fclass, detail = run_supervised_worker(
                    repo, args, tmp_prompt, "ROUND-0", "Bootstrap planner", 0, args.max_rounds, plan_log, ctrl_path, ctrl, sig_guard
                )
                if fclass == FailureClass.OPERATOR_INTERRUPT:
                    git_hard_rollback(repo, base_before_r0)
                    emit("[STOPPED SAFELY] Round #0 interrupted; restored clean repository.")
                    return 130
                if fclass == FailureClass.CONFIG_FATAL:
                    git_hard_rollback(repo, base_before_r0)
                    print(f"[CONFIG_FATAL] Round #0 aborted: {detail}", file=sys.stderr)
                    return 3
                plan_errors = validate_plan(repo)
                if not plan_errors:
                    break
                emit(f"[PLAN VALIDATOR] Round #0 attempt {plan_attempt} rejected ({len(plan_errors)} issues):")
                for err in plan_errors:
                    emit(f"  - {err}")

            if plan_errors:
                git_hard_rollback(repo, base_before_r0)
                print("[BOOTSTRAP ERROR] Round #0 failed Plan Validator twice; cleaned .poteto/.", file=sys.stderr)
                return 1

            subprocess.run(["bash", str(INIT_WORKSPACE), str(repo)], check=True, stdin=subprocess.DEVNULL)
            run_git(repo, "add", ".poteto", ".gitignore")
            run_git(repo, "commit", "-q", "-m", "chore(poteto): bootstrap long-run spec and task queue")
            emit("[BOOTSTRAP] Round #0 validated and sealed cleanly.")

        # Verify clean tree (protects user manual edits)
        dirty = git_dirty(repo)
        if dirty:
            print("[ROTATE ERROR] Working tree is dirty at startup. Commit or stash changes first:", file=sys.stderr)
            print(dirty, file=sys.stderr)
            return 1

        # Verify protected files BEFORE trusting gate.env
        if not snapshot_locked_hashes(repo, tmp_hash):
            print("[ROTATE ERROR] Missing .poteto/immutable.sha256. Run init_workspace.sh first.", file=sys.stderr)
            return 1
        ok_hash, hash_errs = verify_hashes_against_file(repo, tmp_hash)
        if not ok_hash:
            print(f"[TAMPERING VIOLATION] Protected files invalid at startup: {hash_errs}", file=sys.stderr)
            return 42

        pre_clean_cmd = read_pre_clean_cmd(repo)
        start_epoch = time.monotonic()
        last_round_start = 0.0
        rounds_run = 0
        milestone_counter = int(ctrl.get("milestone_counter", 0))

        emit(
            f"[POTETO v3] Starting outer loop (engine={args.engine}, once={args.once}, "
            f"max_rounds={args.max_rounds}, every={args.every}s)"
        )

        while True:
            if sig_guard.interrupted:
                return 130
            if rounds_run >= args.max_rounds:
                emit(f"[STOP] Reached MAX_ROUNDS ({args.max_rounds}).")
                break
            if args.max_duration_sec > 0 and (time.monotonic() - start_epoch) >= args.max_duration_sec:
                emit(f"[STOP] Reached MAX_DURATION_SEC ({args.max_duration_sec}).")
                break

            task = pick_next_task(repo)
            if task is None:
                emit("[DONE] No more runnable unblocked pending tasks in queue.")
                break

            if rounds_run > 0 and args.every > 0:
                wait_sec = (last_round_start + args.every) - time.monotonic()
                if wait_sec > 0:
                    emit(f"[SCHEDULE] Waiting {int(wait_sec)}s until next interval tick (every {args.every}s)...")
                    end_wait = time.monotonic() + wait_sec
                    while time.monotonic() < end_wait and not sig_guard.interrupted:
                        time.sleep(min(1.0, max(0.0, end_wait - time.monotonic())))
                    if sig_guard.interrupted:
                        emit("[STOPPED SAFELY] Interrupted during interval wait.")
                        return 130

            last_round_start = time.monotonic()
            rounds_run += 1
            tid = task["id"]
            allow_mod = bool(task.get("allow_modify_gate", False))
            ts_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            agent_log = runs_dir / f"r{rounds_run}_{tid}_{ts_tag}_agent.log"
            gate_log = runs_dir / f"r{rounds_run}_{tid}_{ts_tag}_gate.log"

            print_queue_banner(repo, task, rounds_run, args.max_rounds)

            if pre_clean_cmd:
                emit("[SANITATION] Running PRE_CLEAN_CMD...")
                subprocess.run(["bash", "-c", pre_clean_cmd], cwd=repo, check=True, stdin=subprocess.DEVNULL)

            baseline_sha = git_head(repo)
            snapshot_locked_hashes(repo, tmp_hash)
            ctrl["in_flight_baseline"] = baseline_sha
            ctrl["current_task_id"] = tid
            ctrl["worker_pgid"] = 0
            save_control(ctrl_path, ctrl)

            tmp_prompt.write_text(build_worker_prompt(repo, task), encoding="utf-8")
            agent_rc, fclass, fdetail = run_supervised_worker(
                repo, args, tmp_prompt, tid, str(task.get("title", "")), rounds_run, args.max_rounds, agent_log, ctrl_path, ctrl, sig_guard
            )
            emit(f"[AGENT EXIT] rc={agent_rc} (raw -> {agent_log.relative_to(repo)})")

            if fclass == FailureClass.OPERATOR_INTERRUPT:
                emit(f"[STOPPED SAFELY] Interrupted mid-round ({tid}). Restoring baseline {baseline_sha[:8]}...")
                git_hard_rollback(repo, baseline_sha)
                ctrl["in_flight_baseline"] = ""
                ctrl["worker_pgid"] = 0
                ctrl["current_task_id"] = ""
                save_control(ctrl_path, ctrl)
                emit(f"[RESUME READY] Re-run anytime to resume directly from {tid} (0 attempts charged).")
                return 130

            if fclass == FailureClass.CONFIG_FATAL:
                git_hard_rollback(repo, baseline_sha)
                ctrl["in_flight_baseline"] = ""
                ctrl["worker_pgid"] = 0
                ctrl["current_task_id"] = ""
                save_control(ctrl_path, ctrl)
                print(f"[CONFIG_FATAL] Halting immediately (no retries): {fdetail}", file=sys.stderr)
                return 3

            if fclass == FailureClass.INFRA_TRANSIENT:
                emit(f"[INFRA FAULT] {fdetail}. Restoring baseline {baseline_sha[:8]}...")
                git_hard_rollback(repo, baseline_sha)
                record_task_failure(repo, tid, FailureClass.INFRA_TRANSIENT, str(agent_log.relative_to(repo)), excerpt=fdetail)
                ctrl["in_flight_baseline"] = ""
                ctrl["worker_pgid"] = 0
                ctrl["current_task_id"] = ""
                save_control(ctrl_path, ctrl)
                continue

            # Check legal Human Escalation path cleanly (without leaking dirty edits to next task)
            cur_status = ""
            try:
                cur_data = json.loads((repo / ".poteto/TASKS.json").read_text(encoding="utf-8"))
                for t in cur_data.get("tasks", []):
                    if t.get("id") == tid:
                        cur_status = str(t.get("status", ""))
                        break
            except (json.JSONDecodeError, OSError):
                cur_status = ""

            if cur_status == "needs_human":
                if not allow_mod:
                    ok_h, h_errs = verify_hashes_against_file(repo, tmp_hash)
                    if not ok_h:
                        gate_log.write_text("[TAMPERING] " + "\n".join(h_errs) + "\n", encoding="utf-8")
                        git_hard_rollback(repo, baseline_sha)
                        record_task_failure(repo, tid, FailureClass.TAMPER_42, str(gate_log.relative_to(repo)))
                        ctrl["in_flight_baseline"] = ""
                        ctrl["worker_pgid"] = 0
                        ctrl["current_task_id"] = ""
                        save_control(ctrl_path, ctrl)
                        continue
                emit(f"[ESCALATION] Task {tid} requested human intervention.")
                saved_tasks = (repo / ".poteto/TASKS.json").read_text(encoding="utf-8")
                blocked_path = repo / ".poteto/BLOCKED.md"
                saved_blocked = blocked_path.read_text(encoding="utf-8") if blocked_path.is_file() else ""
                # Restore tree cleanly so partial dirty edits never leak to the next task
                git_hard_rollback(repo, baseline_sha)
                atomic_write_text(repo / ".poteto/TASKS.json", saved_tasks)
                if saved_blocked:
                    atomic_write_text(blocked_path, saved_blocked)
                    run_git(repo, "add", ".poteto/TASKS.json", ".poteto/BLOCKED.md")
                else:
                    run_git(repo, "add", ".poteto/TASKS.json")
                run_git(repo, "commit", "-m", f"chore(poteto): escalate {tid} for human decision", "--quiet")
                ctrl["in_flight_baseline"] = ""
                ctrl["worker_pgid"] = 0
                ctrl["current_task_id"] = ""
                save_control(ctrl_path, ctrl)
                if args.pause_on_human:
                    emit("[HALT] --pause-on-human set. Inspect .poteto/BLOCKED.md.")
                    break
                continue

            # Deterministic Out-of-Repo External Referee
            gate_rc = run_verify_gate(
                repo,
                mode="fast",
                hash_file=tmp_hash,
                log_file=gate_log,
                task_id=tid,
                baseline=baseline_sha,
                allow_modify_gate=allow_mod,
            )

            if gate_rc == 0:
                ctrl["in_flight_baseline"] = ""
                ctrl["worker_pgid"] = 0
                ctrl["current_task_id"] = ""
                milestone_counter += 1
                ctrl["milestone_counter"] = milestone_counter
                save_control(ctrl_path, ctrl)

                emit(f"[PASS] Round {rounds_run} ({tid}) verified cleanly.")
                stat_out = run_git(repo, "show", "--stat", "--oneline", "-1", "HEAD").stdout
                for sline in stat_out.splitlines():
                    emit(f"  [ARTIFACT] {sline}")

                if allow_mod:
                    subprocess.run(["bash", str(INIT_WORKSPACE), str(repo)], check=True, stdin=subprocess.DEVNULL)
                    if run_git(repo, "status", "--porcelain", ".poteto/immutable.sha256").stdout.strip():
                        run_git(repo, "add", ".poteto/immutable.sha256")
                        run_git(repo, "commit", "-m", f"chore(poteto): refresh immutable.sha256 after {tid}", "--quiet")

                maybe_compact_state(repo, args.compact_threshold)

                if milestone_counter >= args.milestone_every:
                    m_log = runs_dir / f"r{rounds_run}_milestone_{ts_tag}.log"
                    emit(f"[MILESTONE] Running Milestone Gate after {milestone_counter} tasks...")
                    snapshot_locked_hashes(repo, tmp_hash)
                    m_rc = run_verify_gate(repo, "milestone", tmp_hash, m_log, skip_git_check=True)
                    if m_rc != 0:
                        print(f"[MILESTONE FAIL] Halting loop. Inspect {m_log}", file=sys.stderr)
                        for tail_line in m_log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]:
                            print(tail_line, file=sys.stderr)
                        print_summary(repo, rounds_run, args.engine, args.once)
                        return 2
                    emit("[MILESTONE PASS] Full integration gate green.")
                    milestone_counter = 0
                    ctrl["milestone_counter"] = 0
                    save_control(ctrl_path, ctrl)
            else:
                emit(f"[FAIL] Gate rejected {tid} (exit={gate_rc}). See {gate_log.relative_to(repo)}")
                for gline in gate_log.read_text(encoding="utf-8", errors="replace").splitlines():
                    if gline.startswith("[GATE FAIL]") or gline.startswith("[TAMPERING"):
                        emit(f"  {gline}")
                emit(f"[ROLLBACK] Restoring clean baseline {baseline_sha[:8]}...")
                git_hard_rollback(repo, baseline_sha)
                err_sig, excerpt = compute_error_sig(gate_log)
                fail_cls = FailureClass.TAMPER_42 if gate_rc == 42 else FailureClass.LOGIC_GATE_FAIL
                record_task_failure(repo, tid, fail_cls, str(gate_log.relative_to(repo)), err_sig=err_sig, excerpt=excerpt)
                ctrl["in_flight_baseline"] = ""
                ctrl["worker_pgid"] = 0
                ctrl["current_task_id"] = ""
                save_control(ctrl_path, ctrl)

        # Final Milestone Gate only when queue has zero pending runnable tasks left and unverified completions remain
        if (not args.once or pick_next_task(repo) is None) and milestone_counter > 0:
            # Skip final milestone if pending tasks remain blocked/unreachable due to upstream block
            tasks_now = json.loads((repo / ".poteto/TASKS.json").read_text(encoding="utf-8")).get("tasks", [])
            has_blocked = any(t.get("status") in ("blocked", "needs_human") for t in tasks_now)
            if not has_blocked:
                fm_log = runs_dir / f"final_milestone_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.log"
                emit("[FINAL MILESTONE] Running final end-to-end Milestone Gate...")
                snapshot_locked_hashes(repo, tmp_hash)
                if run_verify_gate(repo, "milestone", tmp_hash, fm_log, skip_git_check=True) != 0:
                    print(f"[FINAL MILESTONE FAIL] Inspect {fm_log}", file=sys.stderr)
                    for tail_line in fm_log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]:
                        print(tail_line, file=sys.stderr)
                    print_summary(repo, rounds_run, args.engine, args.once)
                    return 2
                emit("[FINAL MILESTONE PASS]")
                ctrl["milestone_counter"] = 0
                save_control(ctrl_path, ctrl)

        print_summary(repo, rounds_run, args.engine, args.once)
        return 0
    finally:
        lock.release()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
