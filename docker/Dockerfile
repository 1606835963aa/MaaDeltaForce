ARG BASE_IMAGE=python:3.12-slim
FROM ${BASE_IMAGE}

ARG APT_MIRROR=""
ARG PIP_INDEX_URL=""

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    LANG=zh_CN.UTF-8 \
    DISPLAY=:99 \
    DFM_DATA_DIR=/data \
    DFM_WEB_HOST=0.0.0.0 \
    DFM_WEB_PORT=8080 \
    DFM_VNC_PORT=6080 \
    DFM_CDP_PORT=9229 \
    DFM_RENDER_MODE=cpu \
    DFM_CDP_SCREENSHOT_FORMAT=jpeg

RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
    fi && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
      chromium \
      xvfb \
      x11vnc \
      novnc \
      websockify \
      fonts-wqy-zenhei \
      dbus-x11 \
      ca-certificates \
      curl \
      procps \
      libgomp1 \
      libgl1 \
      libglib2.0-0 \
      libsm6 \
      libxext6 \
      libxrender1 && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements-linux.txt /app/requirements-linux.txt
RUN if [ -n "$PIP_INDEX_URL" ]; then \
      pip install --no-cache-dir -i "$PIP_INDEX_URL" -r /app/requirements-linux.txt; \
    else \
      pip install --no-cache-dir -r /app/requirements-linux.txt; \
    fi

# 仅复制无头运行与 Web 控制台必需文件（不包含 Windows GUI 与 exe 外壳）
ENV DFM_CDP_HOVER_DELAY_MS=180 \
    DFM_CDP_PRESS_HOLD_MS=80

COPY agent /app/agent
COPY resource /app/resource
COPY server /app/server
COPY config /app/config.default
COPY cloud-shell/start_inject.js /app/cloud-shell/start_inject.js
COPY cdp_controller.py /app/cdp_controller.py
COPY maa_runner.py /app/maa_runner.py
COPY fetch_crafting_profits.py /app/fetch_crafting_profits.py
COPY config.yaml /app/config.yaml
COPY user_config.yaml /app/user_config.default.yaml
COPY interface.json /app/interface.json
COPY docker/entrypoint.sh /app/docker/entrypoint.sh

RUN sed -i 's/\r$//' /app/docker/entrypoint.sh && chmod +x /app/docker/entrypoint.sh

VOLUME ["/data"]
EXPOSE 8080 6080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8080/healthz || exit 1

ENTRYPOINT ["/app/docker/entrypoint.sh"]
