#!/bin/sh
set -e

DATA_DIR="${DFM_DATA_DIR:-/data}"
mkdir -p "$DATA_DIR/config" "$DATA_DIR/chrome-profile" "$DATA_DIR/debug"

# 1. 持久化 user_config.yaml（容器升级后保留队列、省时长与 Webhook 设置）
if [ ! -f "$DATA_DIR/user_config.yaml" ]; then
    cp /app/user_config.default.yaml "$DATA_DIR/user_config.yaml"
fi
rm -f /app/user_config.yaml
ln -s "$DATA_DIR/user_config.yaml" /app/user_config.yaml

# 2. 持久化 config/ 目录（保留 bench_state.json / profit_exclude.json 等，同时补齐镜像内默认文件）
if [ -d /app/config.default ]; then
    for f in /app/config.default/*; do
        [ -e "$f" ] || continue
        base="$(basename "$f")"
        if [ ! -e "$DATA_DIR/config/$base" ]; then
            cp -r "$f" "$DATA_DIR/config/$base"
        fi
    done
fi
rm -rf /app/config
ln -s "$DATA_DIR/config" /app/config

# 3. 持久化 debug/ 日志目录
rm -rf /app/debug
ln -s "$DATA_DIR/debug" /app/debug

exec python3 -u -m server.web_app
