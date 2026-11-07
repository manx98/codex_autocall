# codex_autocall

按每天指定的本地时间自动执行一次 Codex CLI 命令的轻量级 Python 脚本。可以直接运行，也可以安装为当前用户的 systemd 服务。

## 环境要求

- Linux、Python 3.9 或更新版本。
- 已安装并配置好 `codex` 命令，且运行服务的用户可以调用它。
- 使用 systemd 用户服务的安装方式时，需要系统支持 `systemctl --user`。

无需安装额外 Python 第三方依赖。脚本当前执行的 Codex 命令和代理地址分别定义在 `refresh_useage.py` 的 `run_codex()` 和 `PROXY` 中。默认使用 `gpt-6.1-sol` 模型及其最低推理档位 `low`，提示词为 `Hi`，代理地址为 `http://127.0.0.1:10809`，请确认该地址对当前机器可用。

## 配置执行时间

程序启动时读取与 `refresh_useage.py` 同一目录的 `.env` 文件（如果存在）。可以在 `.env` 中指定一天中的多个时间点：

```dotenv
RUN_TIMES=05:00,11:00,16:30
```

多个时间使用英文逗号分隔，使用 24 小时制 `HH:MM`；也接受 `5:00`，允许逗号前后有空格。时间会自动排序、去重。

**如果没有设置 `RUN_TIMES` 环境变量**，默认采用脚本内配置：

```python
RUN_TIMES = ["05:00", "10:05", "15:10", "20:15"]
```

优先级：已经存在于进程环境中的 `RUN_TIMES` > `.env` 中的 `RUN_TIMES` > 脚本默认值。`.env` 不存在时不影响启动；如果显式设置了空值或无效时间（例如 `25:00`），程序会报错，而不会悄悄采用默认值。

`.env` 也可以包含其他环境变量，例如：

```dotenv
# .env（请不要提交真实凭证）
RUN_TIMES="05:00,11:00,16:30"
OPENAI_API_KEY=your-key-here
```

`.env` 和 `.env.*` 默认受 `.gitignore` 忽略，不会通过常规 `git add .` 提交。

## 直接运行

```bash
cd /path/to/codex_autocall
python3 refresh_useage.py
```

程序会打印当前生效的执行时间以及下一次运行时间，并在到点后执行 Codex。所有时间均使用运行机器的本地时区；启动时不会补执行已经错过的时间点。Codex 调用是串行的，执行时间很长时可能跳过期间错过的时间点。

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

修改 `.env` 或 `refresh_useage.py` 中的执行时间后，需要**重启进程/服务**才能生效：

```bash
systemctl --user restart codex-autocall
```

服务使用项目目录中的脚本，不会复制 Python 文件；移动项目目录后应重新运行安装脚本。
