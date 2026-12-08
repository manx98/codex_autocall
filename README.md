# codex_autocall

读取 Codex 5 小时及每周配额的实际刷新时间，在每日允许的时间范围内按配额到期或刷新时间持续变化触发 Codex CLI 命令的轻量级 Python 脚本。可以直接运行，也可以安装为当前用户的 systemd 服务。

## 环境要求

- Linux、Python 3.9 或更新版本。
- 已安装并配置好 `codex` 命令，且运行服务的用户可以调用它。
- 使用 systemd 用户服务的安装方式时，需要系统支持 `systemctl --user`。

无需安装额外 Python 第三方依赖。脚本当前执行的 Codex 命令和代理地址分别定义在 `refresh_useage.py` 的 `run_codex()` 和 `PROXY` 中。默认使用 `gpt-6-luna` 模型及其最低推理档位 `low`，提示词为 `Hi`，代理地址为 `http://127.0.0.1:10809`，请确认该地址对当前机器可用。

## 配置允许执行的时间段

程序启动时读取脚本同目录的 `.env`，进程环境变量优先，其次是 `.env`，最后是默认值。

```dotenv
# 每日允许触发的时间段，机器本地时区
RUN_WINDOWS=05:00-23:00
# 配额查询间隔，单位秒，范围 10~300
POLL_SECONDS=60
# Codex 配额桶，默认 codex
RATE_LIMIT_ID=codex
```

- 支持多个时间段，以英文逗号分隔，如 `05:00-08:00,12:00-23:00`。
- 支持跨午夜，如 `22:00-06:00`；全天使用 `00:00-24:00`。
- 每段包含开始时间，不包含结束时间。默认每天 05:00 至 23:00。
- 原 `RUN_TIMES` 固定时间点配置已停用；若此前有配置，请改为 `RUN_WINDOWS`。只配置旧变量会报错，避免意外执行。
- `.env` 和运行状态文件已被 Git 忽略。无需手动读取或配置 Codex 登录凭证。

## 调度方式

1. 使用本机已登录的 `codex app-server`，通过 JSON-RPC `account/rateLimits/read` 读取目标配额桶的 300 分钟（5 小时）和 10080 分钟（每周）窗口 `resetsAt`（Unix 秒时间戳）。默认每 60 秒查询一次。
2. 两种配额分别维护最近三次连续有效检查的时间戳。如果三次时间两两不同（A → B → C），立即触发一次 Codex 调用，无需等待刷新点到期；A → B → A 或 A → A → B 不触发。查询失败、时间缺失、冷却、退避或不在允许执行时间段内时清空相应历史；三次检查不要求时间戳单调递增。
3. 保留原到期触发：仅当刷新时间及实际执行时间都在允许时间段内，才在刷新后约 5 秒执行；超过刷新时间 120 秒不补执行。两种合法刷新点相差不超过 60 秒时，合并到较晚刷新点后约 5 秒执行一次。即将到点时避免开启可能跨过刷新边界的查询。
4. 两种触发方式及两种配额共享全局冷却和退避。Codex CLI 退出码为 0 视为触发成功，从调用完成起 5 小时内禁止再次调用；期间继续只读查询，但不累计变化次数。冷却结束后重新累计三次有效检查（正常到期触发仍可执行）。
5. 调用失败或超时后，按 60、120、240、480、960、1920、3600 秒指数退避，最大间隔 1 小时；退避结束后在允许执行时间段内且有有效配额查询结果时重试，不要求再次满足三次变化或原刷新点仍处于有效期。成功后清空失败次数并开始新的 5 小时冷却。查询失败不会发起 Codex 调用；查询超时为 30 秒，Codex 调用超时为 180 秒。
6. `.autocall-state.json` 原子保存各配额已尝试的刷新点、最近成功时间、连续失败次数和最早重试时间；重启不会清除冷却或退避。兼容旧版状态文件（旧状态不含成功时间，因此不能追溯旧调用的冷却期）。连续检查历史只在内存中保留，重启后重新累计。锁文件避免同时启动多个实例。调用前先记录待确认的尝试，若进程在调用期间异常退出，按失败状态延迟重试。

查询本身不提交模型推理请求；实际执行的 Codex 命令正常占用账号配额，不会增加配额或提前解除服务端限制。需使用支持上述 app-server 接口的 Codex CLI。

## 直接运行

```bash
cd /path/to/codex_autocall
python3 refresh_useage.py
```

程序打印允许时间段、实际配额刷新时间和是否符合触发条件。所有时间使用运行机器的本地时区，Codex 调用串行执行。

## 安装当前用户的 systemd 服务

在项目目录下以**目标普通用户**执行（不要用 `sudo` 运行安装脚本）：

```bash
./install_user_service.sh
```

安装脚本会创建 `~/.config/systemd/user/codex-autocall.service`，并设置在用户登录时自动启动。安装前可以通过 `./install_user_service.sh --dry-run` 预览配置。

如果需要在**用户未登录时也运行**，可以使用：

```bash
./install_user_service.sh --enable-linger
```

此选项可能需要管理员授权；必要时由管理员执行 `sudo loginctl enable-linger "$(whoami)"`。不启用 linger 时，用户退出全部会话后，用户服务可能被停止。

常用命令：

```bash
systemctl --user status codex-autocall
systemctl --user restart codex-autocall
systemctl --user stop codex-autocall
systemctl --user disable --now codex-autocall
journalctl --user -u codex-autocall -f
```

修改 `.env` 或 `refresh_useage.py` 中的调度配置后，需要**重启进程/服务**才能生效：

```bash
systemctl --user restart codex-autocall
```

服务使用项目目录中的脚本，不会复制 Python 文件；移动项目目录后应重新运行安装脚本。

## 测试

`python3 -m unittest -v` 运行离线测试，不会实际调用模型。
