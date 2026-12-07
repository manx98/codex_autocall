#!/usr/bin/env python3

import fcntl
import json
import os
import queue
import re
import shlex
import subprocess
import time
import threading
from datetime import datetime
from pathlib import Path

# 每天允许执行的本地时间范围，左闭右开，支持跨午夜。
RUN_WINDOWS = "05:00-23:00"
POLL_SECONDS = 60
RPC_TIMEOUT = 30
RESET_DELAY = 5
RESET_GRACE = 120
MERGE_SECONDS = 60
QUOTA_WINDOWS = {300: "5h", 10080: "weekly"}
STATE_PATH = Path(__file__).resolve().with_name(".autocall-state.json")

PROXY = "http://127.0.0.1:10809"


def load_local_env():
    """启动时加载脚本同目录下的 .env；不覆盖进程已有的环境变量。"""
    env_path = Path(__file__).resolve().with_name(".env")
    if not env_path.is_file():
        return

    loaded = 0
    for line_no, line in enumerate(env_path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue

        match = re.fullmatch(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", line)
        if not match:
            raise ValueError(f"{env_path}:{line_no}: 无效的环境变量配置")

        name, value = match.groups()
        if value.startswith(("'", '"')):
            try:
                parts = shlex.split(value, comments=True)
            except ValueError as exc:
                raise ValueError(f"{env_path}:{line_no}: 引号不匹配") from exc
            if len(parts) != 1:
                raise ValueError(f"{env_path}:{line_no}: 无效的变量值")
            value = parts[0]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()

        if name not in os.environ:
            os.environ[name] = value
            loaded += 1

    print(f"Loaded {loaded} environment variables from {env_path}")


def run_codex():
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] Running Codex...")

    cmd = [
        "codex",
        "exec",
        "--model",
        "gpt-6-luna",
        "--config",
        'model_reasoning_effort="low"',
        "--ephemeral",
        "--skip-git-repo-check",
        "Hi",
    ]

    try:
        result = subprocess.run(
            cmd,
            env=codex_env(),
            timeout=180,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

        print(result.stdout)
        print(
            f"[{datetime.now():%Y-%m-%d %H:%M:%S}] "
            f"Codex finished, exit code={result.returncode}"
        )

        return result.returncode == 0

    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"Failed to run Codex: {e}")
        return False


def codex_env():
    # 复制当前环境，并仅给 codex 子进程增加代理
    env = os.environ.copy()
    env.update({
        "HTTP_PROXY": PROXY,
        "HTTPS_PROXY": PROXY,
        "http_proxy": PROXY,
        "https_proxy": PROXY,

        # 防止访问本机地址时也经过代理
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    })

    return env


def parse_windows(value):
    def minute(text, allow_end=False):
        if allow_end and text == "24:00":
            return 1440
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", text):
            raise ValueError(f"无效的时间: {text!r}")
        h, m = map(int, text.split(":"))
        return h * 60 + m

    windows = []
    for item in value.split(","):
        parts = item.strip().split("-")
        if len(parts) != 2:
            raise ValueError("RUN_WINDOWS 格式应为 HH:MM-HH:MM[,HH:MM-HH:MM]")
        start = minute(parts[0].strip())
        end = minute(parts[1].strip(), allow_end=True)
        if start == end:
            raise ValueError("时间段起止不能相同；全天请使用 00:00-24:00")
        windows.append((start, end))
    return windows


def in_windows(timestamp, windows):
    local = datetime.fromtimestamp(timestamp)
    minute = local.hour * 60 + local.minute
    return any(
        start <= minute < end if start < end else minute >= start or minute < end
        for start, end in windows
    )


def query_rate_limits():
    """使用本地 Codex 登录态，通过 app-server JSON-RPC 只读查询配额。"""
    proc = subprocess.Popen(
        ["codex", "app-server"], env=codex_env(),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8",
    )
    messages = queue.Queue()

    def reader():
        try:
            for line in proc.stdout:
                messages.put(line)
        finally:
            messages.put(None)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    deadline = time.monotonic() + RPC_TIMEOUT

    def send(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def receive(request_id):
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("配额查询超时")
            try:
                line = messages.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError("配额查询超时") from exc
            if line is None:
                raise RuntimeError("Codex app-server 提前退出")
            message = json.loads(line)
            if message.get("id") != request_id:
                continue
            if "error" in message:
                raise RuntimeError(f"Codex RPC 错误: {message['error'].get('code')}")
            return message["result"]

    try:
        send({"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "codex-autocall", "version": "1.0"}
        }})
        receive(1)
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read"})
        return receive(2)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        thread.join(timeout=1)
        proc.stdin.close()
        proc.stdout.close()


def get_reset_times(result, limit_id="codex"):
    """按窗口长度识别目标配额桶的 5 小时及每周刷新时间。"""
    buckets = result.get("rateLimitsByLimitId") or {}
    if limit_id in buckets:
        snapshot = buckets[limit_id]
    else:
        snapshot = result.get("rateLimits") or {}
        if buckets or snapshot.get("limitId") not in (None, limit_id):
            raise ValueError(f"未找到配额桶 {limit_id}")
        if limit_id != "codex" and snapshot.get("limitId") != limit_id:
            raise ValueError(f"未找到配额桶 {limit_id}")
    resets = {}
    for name in ("primary", "secondary"):
        window = snapshot.get(name) or {}
        duration = window.get("windowDurationMins")
        reset = window.get("resetsAt")
        if duration in QUOTA_WINDOWS and type(reset) is int and reset > 0:
            resets[duration] = reset
    return resets


def eligible(reset, now, windows, last_attempt):
    return (
        reset is not None and reset > last_attempt
        and reset + RESET_DELAY <= now <= reset + RESET_GRACE
        and in_windows(reset, windows) and in_windows(now, windows)
    )


def next_group(resets, now, windows, attempts):
    """选择最近的合法刷新点；相差不超过 60 秒时等待较晚者。"""
    candidates = sorted(
        (reset, duration) for duration, reset in resets.items()
        if reset > attempts.get(duration, 0)
        and now <= reset + RESET_GRACE
        and in_windows(reset, windows)
        and in_windows(reset + RESET_DELAY, windows)
        and (now < reset + RESET_DELAY or in_windows(now, windows))
    )
    if not candidates:
        return {}
    first = candidates[0][0]
    return {
        duration: reset for reset, duration in candidates
        if reset - first <= MERGE_SECONDS
    }


def load_last_attempts(path):
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if "last_attempts" in data:
        raw = data["last_attempts"]
        if not isinstance(raw, dict) or any(str(k) not in ("300", "10080") for k in raw):
            raise ValueError("无效的执行状态文件")
        attempts = {int(k): v for k, v in raw.items()}
    else:
        # 兼容旧版本：原状态只记录 5 小时配额。
        attempts = {300: data["last_attempt"]}
    if any(type(v) is not int or v < 0 for v in attempts.values()):
        raise ValueError("无效的执行状态文件")
    return attempts


def save_attempts(path, attempts):
    # 合并执行时一次原子写入两种配额的状态，避免重启后重复消耗。
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as f:
        json.dump({"last_attempts": attempts}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def fmt(timestamp):
    return datetime.fromtimestamp(timestamp).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def main():
    load_local_env()
    if "RUN_TIMES" in os.environ and "RUN_WINDOWS" not in os.environ:
        raise ValueError("RUN_TIMES 已停用，请改用 RUN_WINDOWS=HH:MM-HH:MM")
    configured = os.environ.get("RUN_WINDOWS", RUN_WINDOWS)
    windows = parse_windows(configured)
    poll = int(os.environ.get("POLL_SECONDS", POLL_SECONDS))
    if not 10 <= poll <= 300:
        raise ValueError("POLL_SECONDS 必须在 10~300 秒之间")
    limit_id = os.environ.get("RATE_LIMIT_ID", "codex")
    if not limit_id.strip():
        raise ValueError("RATE_LIMIT_ID 不能为空")
    print(f"Allowed windows: {configured}; bucket: {limit_id}; poll: {poll}s")

    # 与 systemd 或手动启动互斥，防止多个进程同时触发。
    with STATE_PATH.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("另一个 codex_autocall 进程已在运行")
        schedule(windows, poll, limit_id)


def schedule(windows, poll, limit_id):
    attempts = load_last_attempts(STATE_PATH)
    pending = {}
    next_poll = 0
    last_report = None
    while True:
        now = time.time()
        group = next_group(pending, now, windows, attempts)
        target = max(group.values()) + RESET_DELAY if group else None
        if group and all(eligible(reset, now, windows, attempts.get(duration, 0))
                         for duration, reset in group.items()):
            attempts.update(group)
            save_attempts(STATE_PATH, attempts)
            print("Quota reset reached: " + ", ".join(
                f"{QUOTA_WINDOWS[duration]}={fmt(reset)}"
                for duration, reset in sorted(group.items())
            ) + (" (merged)" if len(group) > 1 else ""))
            for duration in group:
                pending.pop(duration, None)
            if not run_codex():
                print("Codex 调用失败；为避免重复消耗，同一刷新点不再重试")
            # 执行后立即刷新计划，剩余待执行点也重新确认。
            pending = {}
            next_poll = time.monotonic()
            continue

        # 合并组从最早刷新点前开始停止查询，避免前一个刷新点已过后
        # 接口返回新时间或空值，导致合并计划被提前拆散。
        near_reset = (
            group and now < target
            and min(group.values()) + RESET_DELAY - now <= RPC_TIMEOUT + 5
        )
        if not near_reset and time.monotonic() >= next_poll:
            try:
                pending = get_reset_times(query_rate_limits(), limit_id)
                if pending != last_report:
                    for duration, label in QUOTA_WINDOWS.items():
                        reset = pending.get(duration)
                        if reset is None:
                            print(f"Quota reset [{label}]: unavailable")
                        else:
                            allowed = in_windows(reset, windows) and in_windows(reset + RESET_DELAY, windows)
                            print(f"Quota reset [{label}]: {fmt(reset)}; "
                                  f"{'within window' if allowed else 'outside window, skip'}")
                    last_report = pending.copy()
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                pending = {}
                last_report = None
                print(f"配额查询失败，不执行 Codex: {exc}")
            next_poll = time.monotonic() + poll
            continue

        wait = max(0.1, next_poll - time.monotonic())
        if target is not None and target > now:
            wait = min(wait if not near_reset else RPC_TIMEOUT, target - now)
        time.sleep(min(wait, 10))


if __name__ == "__main__":
    main()
