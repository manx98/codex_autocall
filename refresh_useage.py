#!/usr/bin/env python3

import os
import re
import shlex
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

# 未设置 RUN_TIMES 环境变量时，每天执行 Codex 的默认本地时间（24 小时制）。
RUN_TIMES = ["05:00", "10:05", "15:10", "20:15"]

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
        "gpt-5.6-luna",
        "--config",
        'model_reasoning_effort="low"',
        "--ephemeral",
        "--skip-git-repo-check",
        "Hi",
    ]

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

    try:
        result = subprocess.run(
            cmd,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

        print(result.stdout)
        print(
            f"[{datetime.now():%Y-%m-%d %H:%M:%S}] "
            f"Codex finished, exit code={result.returncode}"
        )

    except Exception as e:
        print(f"Failed to run Codex: {e}")


def parse_run_times(values):
    """校验时间配置，并按时间顺序去重。"""
    times = set()
    for value in values:
        if not isinstance(value, str) or not re.fullmatch(
            r"([01]?\d|2[0-3]):([0-5]\d)", value
        ):
            raise ValueError(f"无效的执行时间 {value!r}，请使用 HH:MM 格式，例如 05:00")
        hour, minute = map(int, value.split(":"))
        times.add((hour, minute))

    if not times:
        raise ValueError("RUN_TIMES 至少需要配置一个执行时间")

    return sorted(times)


def get_configured_run_times():
    """优先使用 RUN_TIMES 环境变量，未配置时使用代码内的默认时间。"""
    configured = os.environ.get("RUN_TIMES")
    if configured is None:
        return parse_run_times(RUN_TIMES)
    return parse_run_times([value.strip() for value in configured.split(",")])


def get_next_run(now, run_times):
    """找到严格晚于当前时刻的下一个执行时间。"""
    for day_offset in (0, 1):
        day = now + timedelta(days=day_offset)
        for hour, minute in run_times:
            next_run = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if next_run > now:
                return next_run

    raise RuntimeError("未找到下一个执行时间")


def main():
    load_local_env()
    run_times = get_configured_run_times()
    print("Daily schedule: " + ", ".join(f"{h:02d}:{m:02d}" for h, m in run_times))

    while True:
        next_run = get_next_run(datetime.now(), run_times)
        print(f"Next run: {next_run:%Y-%m-%d %H:%M:%S}")

        # 分段等待，以便系统时间被手动修改时及时重新检查。
        while True:
            wait_seconds = (next_run - datetime.now()).total_seconds()
            if wait_seconds <= 0:
                break
            time.sleep(min(wait_seconds, 30))

        run_codex()


if __name__ == "__main__":
    main()
