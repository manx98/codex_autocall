#!/usr/bin/env bash
set -euo pipefail

# 把本目录的 refresh_useage.py 安装为当前用户的 systemd 服务。
# 默认随用户登录启动；使用 --enable-linger 可允许在未登录时运行。
SERVICE_NAME="codex-autocall.service"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
APP_SCRIPT="${SCRIPT_DIR}/refresh_useage.py"
UNIT_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
UNIT_FILE="${UNIT_DIR}/${SERVICE_NAME}"
ENABLE_LINGER=false
DRY_RUN=false

usage() {
    cat <<'EOF'
用法: ./install_user_service.sh [--enable-linger] [--dry-run]

  --enable-linger  允许未登录时启动用户服务（可能需要管理员授权）
  --dry-run        仅打印将要安装的 systemd unit，不修改服务
  -h, --help       显示帮助
EOF
}

for arg in "$@"; do
    case "$arg" in
        --enable-linger) ENABLE_LINGER=true ;;
        --dry-run) DRY_RUN=true ;;
        -h|--help) usage; exit 0 ;;
        *) printf '未知参数: %s\n' "$arg" >&2; usage >&2; exit 2 ;;
    esac
done

if [[ "${EUID}" -eq 0 ]]; then
    echo '请以要安装服务的普通用户运行本脚本，不要使用 sudo。' >&2
    exit 1
fi

if [[ ! -f "$APP_SCRIPT" ]]; then
    echo "找不到主程序: $APP_SCRIPT" >&2
    exit 1
fi

PYTHON_BIN="$(command -v python3 || true)"
CODEX_BIN="$(command -v codex || true)"
if [[ -z "$PYTHON_BIN" || -z "$CODEX_BIN" ]]; then
    echo '未找到 python3 或 codex，请先确保它们在当前用户的 PATH 中。' >&2
    exit 1
fi

# 用户 systemd 服务不会读取交互式 shell 的配置文件，因此明确传入当前可用 PATH。
# 同时确保 codex 所在目录在 PATH 内（例如 ~/.local/bin）。
SERVICE_PATH="$(dirname -- "$CODEX_BIN"):${PATH}"

# 转义 systemd unit 中的特殊字符。
escape_unit_value() {
    local value="$1"
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    value="${value//%/%%}"
    printf '%s' "$value"
}

write_unit() {
    cat <<EOF
[Unit]
Description=Scheduled Codex calls for current user

[Service]
Type=simple
WorkingDirectory=$(escape_unit_value "$SCRIPT_DIR")
ExecStart="$(escape_unit_value "$PYTHON_BIN")" -u "$(escape_unit_value "$APP_SCRIPT")"
Environment="PATH=$(escape_unit_value "$SERVICE_PATH")"
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
}

if "$DRY_RUN"; then
    echo "将安装到: $UNIT_FILE"
    write_unit
    exit 0
fi

if ! command -v systemctl >/dev/null 2>&1; then
    echo '当前系统没有 systemctl，无法安装 systemd 用户服务。' >&2
    exit 1
fi
if ! systemctl --user show-environment >/dev/null 2>&1; then
    echo '无法连接当前用户的 systemd 管理器，请在该用户的登录会话中运行。' >&2
    exit 1
fi

mkdir -p -- "$UNIT_DIR"
TMP_FILE="$(mktemp "${UNIT_DIR}/.${SERVICE_NAME}.XXXXXX")"
trap 'rm -f -- "$TMP_FILE"' EXIT
write_unit > "$TMP_FILE"
chmod 644 "$TMP_FILE"
mv -f -- "$TMP_FILE" "$UNIT_FILE"

systemctl --user daemon-reload
systemctl --user enable "$SERVICE_NAME"
systemctl --user restart "$SERVICE_NAME"

echo "用户服务已安装并启动: $UNIT_FILE"
echo "查看状态: systemctl --user status $SERVICE_NAME"
echo "查看日志: journalctl --user -u $SERVICE_NAME -f"
echo "停止服务: systemctl --user stop $SERVICE_NAME"
echo "重启服务: systemctl --user restart $SERVICE_NAME"

if "$ENABLE_LINGER"; then
    if loginctl enable-linger "$(id -un)"; then
        echo '已开启 linger：注销登录后用户服务仍可继续运行，开机后可自动启动。'
    else
        echo "无法开启 linger，可使用管理员权限执行: sudo loginctl enable-linger $(id -un)" >&2
    fi
else
    echo '提示：默认用户服务在登录后启动。若需要开机后未登录也能运行，请重新执行本脚本并添加 --enable-linger。'
fi
