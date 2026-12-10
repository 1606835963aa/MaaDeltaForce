// 通用云游戏外壳页面适配脚本（适用于 start.qq.com 等网页云游戏）
// 兼容 maaend-cloud.exe 外壳调用：
//   __maaShellExpect(x, y, dx, dy) 派发自动化输入前登记坐标与位移
//   __maaShellSetForeground(bool)  同步外壳窗口前后台状态
(() => {
    if (window.__maaCloudShellInjected) return;
    window.__maaCloudShellInjected = true;

    // 防止最小化时页面变为 hidden 导致云游戏心跳中断
    for (const [name, value] of [["hidden", false], ["visibilityState", "visible"]]) {
        try {
            Object.defineProperty(Document.prototype, name, {
                configurable: true,
                get: () => value,
            });
        } catch (_) {}
    }

    const kExpectTtlMs = 1000;
    const expected = [];
    let foreground = true;
    let lastAutomatedAt = -Infinity;
    let lastPhysicalPressAt = -Infinity;

    window.__maaShellExpect = (x, y, dx = 0, dy = 0) => {
        lastAutomatedAt = performance.now();
        if (x === undefined) return;
        expected.push({ x, y, dx, dy, time: lastAutomatedAt });
        if (expected.length > 64) expected.shift();
    };

    window.__maaShellSetForeground = (value) => {
        foreground = !!value;
    };

    function findExpected(event) {
        while (expected.length && event.timeStamp - expected[0].time > kExpectTtlMs) {
            expected.shift();
        }
        return expected.findLast(
            (item) => Math.abs(item.x - event.clientX) <= 1 && Math.abs(item.y - event.clientY) <= 1,
        );
    }

    const kHoverTypes = [
        "mousemove", "mouseover", "mouseout", "mouseenter", "mouseleave", "wheel", "mousewheel",
        "pointermove", "pointerrawupdate", "pointerover", "pointerout", "pointerenter", "pointerleave",
    ];
    const kMoveTypes = new Set(["mousemove", "pointermove", "pointerrawupdate"]);

    for (const type of [...kHoverTypes, "mousedown"]) {
        window.addEventListener(
            type,
            (event) => {
                if (!event.isTrusted) return;
                const entry = findExpected(event);
                if (type === "mousedown") {
                    if (!entry) lastPhysicalPressAt = performance.now();
                    return;
                }

                // 窗口在后台时屏蔽未登记的物理滑过/滚轮事件，避免干扰自动化
                if (!entry) {
                    if (!foreground) {
                        event.stopImmediatePropagation();
                        if (event.cancelable) event.preventDefault();
                    }
                    return;
                }

                if (kMoveTypes.has(type) && (entry.dx || entry.dy)) {
                    entry.dispatchTimeStamp ??= event.timeStamp;
                    if (entry.dispatchTimeStamp === event.timeStamp) {
                        Object.defineProperties(event, {
                            movementX: { value: entry.dx },
                            movementY: { value: entry.dy },
                        });
                        return;
                    }
                }

                if (kMoveTypes.has(type) && !event.buttons) {
                    Object.defineProperties(event, {
                        movementX: { value: 0 },
                        movementY: { value: 0 },
                    });
                }
            },
            { capture: true, passive: false },
        );
    }

    // 仅在用户主动物理点击后放行指针锁定，避免自动化点击触发锁鼠
    const requestPointerLock = Element.prototype.requestPointerLock;
    if (typeof requestPointerLock === "function") {
        Element.prototype.requestPointerLock = function (...args) {
            if (lastAutomatedAt >= lastPhysicalPressAt) {
                return Promise.reject(
                    new DOMException("Pointer lock is not available after automated input.", "NotAllowedError"),
                );
            }
            return requestPointerLock.apply(this, args);
        };
    }

    // maaend-cloud.exe 会拦截新窗口/新标签页，导致 start.qq.com 提示“打开页面被浏览器拦截”。
    // 将 window.open 与 target="_blank" 链接统一重定向到当前窗口打开。
    const navigateSameTab = (url) => {
        if (!url || typeof url !== "string") return;
        const trimmed = url.trim();
        if (!trimmed || trimmed === "about:blank") return;
        window.location.assign(trimmed);
    };

    window.open = function (url) {
        if (url && String(url).trim() && String(url).trim() !== "about:blank") {
            navigateSameTab(String(url));
        }
        const locationProxy = {
            get href() {
                return window.location.href;
            },
            set href(val) {
                navigateSameTab(String(val));
            },
            assign(val) {
                navigateSameTab(String(val));
            },
            replace(val) {
                navigateSameTab(String(val));
            },
        };
        return {
            closed: false,
            opener: window,
            focus() {},
            blur() {},
            close() {},
            get location() {
                return locationProxy;
            },
            set location(val) {
                navigateSameTab(String(val));
            },
        };
    };

    document.addEventListener(
        "click",
        (event) => {
            const anchor = event.target && event.target.closest ? event.target.closest("a[href]") : null;
            if (!anchor) return;
            const target = (anchor.getAttribute("target") || "").toLowerCase();
            if (target === "_blank" || target === "_new") {
                const href = anchor.href;
                if (href && !href.startsWith("javascript:")) {
                    event.preventDefault();
                    navigateSameTab(href);
                }
            }
        },
        true,
    );

    // 兜底自动关闭 START 云游戏退游后的结算推荐弹窗（「完成游戏 / 意犹未尽？再开一把 / 本次体验 XXmin」），
    // 防止在非关壳场景（如单次运行或手动退出后）遮罩拦截底层「启动游戏」点击。
    // 严格排除「确认退出」弹窗，避免干扰正常退游确认流程。
    const SUMMARY_MODAL_RE = /意犹未尽|本次体验|再开一把|完成游戏/;
    const CONFIRM_EXIT_RE = /确认退出/;
    let lastSummaryDismissAt = 0;

    function isVisibleElement(el) {
        if (!el || !(el instanceof Element)) return false;
        const style = window.getComputedStyle(el);
        if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity || "1") <= 0.05) {
            return false;
        }
        const rect = el.getBoundingClientRect();
        return rect.width >= 8 && rect.height >= 8;
    }

    function findSummaryModalContainer(root) {
        const viewportArea = Math.max(1, window.innerWidth * window.innerHeight);
        let modalEl = null;
        let smallestArea = Infinity;

        const consider = (el) => {
            if (!isVisibleElement(el)) return;
            const txt = (el.innerText || "").trim();
            if (!txt || txt.length > 800) return;
            if (CONFIRM_EXIT_RE.test(txt)) return;
            if (!SUMMARY_MODAL_RE.test(txt)) return;
            const r = el.getBoundingClientRect();
            const area = r.width * r.height;
            if (r.width >= 260 && r.height >= 220 && area > 40000 && area < viewportArea * 0.9 && area < smallestArea) {
                smallestArea = area;
                modalEl = el;
            }
        };

        const candidates = root.querySelectorAll(
            '[role="dialog"], [class*="modal"], [class*="Modal"], [class*="dialog"], [class*="Dialog"], [class*="popup"], [class*="Popup"]',
        );
        for (const el of candidates) consider(el);
        if (modalEl) return modalEl;

        // 兼容混淆类名弹窗：从包含结算文案的叶子元素向上寻找最小弹窗容器
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        let node = null;
        while ((node = walker.nextNode())) {
            const val = (node.nodeValue || "").trim();
            if (!val || !SUMMARY_MODAL_RE.test(val)) continue;
            let cur = node.parentElement;
            for (let depth = 0; depth < 8 && cur && cur !== root; depth++) {
                consider(cur);
                cur = cur.parentElement;
            }
        }
        return modalEl;
    }

    function dismissCloudExitSummaryModal() {
        const now = performance.now();
        if (now - lastSummaryDismissAt < 1200) return;
        const root = document.body;
        if (!root) return;

        const modalEl = findSummaryModalContainer(root);
        if (!modalEl) return;

        const closeSelectors = [
            '[class*="close"]',
            '[class*="Close"]',
            '[aria-label*="关闭"]',
            '[aria-label*="close" i]',
            '[title*="关闭"]',
            'button[class*="icon"]',
        ];
        for (const sel of closeSelectors) {
            const btns = modalEl.querySelectorAll(sel);
            for (const btn of btns) {
                if (!isVisibleElement(btn)) continue;
                const r = btn.getBoundingClientRect();
                if (r.width <= 80 && r.height <= 80) {
                    lastSummaryDismissAt = now;
                    btn.click();
                    return;
                }
            }
        }

        // 兜底：点击弹窗右上角关闭图标（例如纯 SVG / span / i 渲染的「×」）
        const mr = modalEl.getBoundingClientRect();
        let bestCorner = null;
        let bestScore = Infinity;
        for (const el of modalEl.querySelectorAll("button, a, span, div, i, svg")) {
            if (!isVisibleElement(el)) continue;
            const r = el.getBoundingClientRect();
            if (r.width > 64 || r.height > 64 || r.width < 10 || r.height < 10) continue;
            if (r.right < mr.right - 72 || r.top > mr.top + 72) continue;
            const score = (mr.right - r.right) + (r.top - mr.top) + r.width * 0.2;
            if (score < bestScore) {
                bestScore = score;
                bestCorner = el;
            }
        }
        if (bestCorner) {
            lastSummaryDismissAt = now;
            bestCorner.click();
        }
    }

    // 兜底自动关闭 START 云游戏异常断线/挂机踢出弹窗，并在主标签页 window.close() 无效变黑屏时主动跳回游戏入口页触发重连
    const START_GAME_ENTRY_URL = "https://start.qq.com/game/special-all/?ADTAG=10000000#/game/600185?pass=1";
    const DISCONNECT_MODAL_RE = /连接断开|游戏已退出|已断开连接|长时间未操作/;
    let lastDisconnectDismissAt = 0;
    let videoEndedSince = 0;
    let lastStreamRecoverAt = 0;

    function navigateBackToStartEntry() {
        const now = performance.now();
        if (now - lastStreamRecoverAt < 10000) return;
        lastStreamRecoverAt = now;
        videoEndedSince = 0;
        try {
            window.location.href = START_GAME_ENTRY_URL;
        } catch (_) {}
    }

    function dismissCloudDisconnectModal() {
        const now = performance.now();
        if (now - lastDisconnectDismissAt < 2000) return;
        const root = document.body;
        if (!root) return;
        const bodyTxt = (root.innerText || "").trim();
        if (!DISCONNECT_MODAL_RE.test(bodyTxt)) return;
        const buttons = root.querySelectorAll("button, a, div[role='button'], div[class*='btn'], div[class*='Btn'], span");
        for (const btn of buttons) {
            if (!isVisibleElement(btn)) continue;
            const txt = (btn.innerText || "").trim();
            if (txt !== "确定" && txt !== "重新连接" && txt !== "知道了" && txt !== "关闭窗口") continue;
            const r = btn.getBoundingClientRect();
            if (r.width >= 40 && r.width <= 420 && r.height >= 24 && r.height <= 90) {
                lastDisconnectDismissAt = now;
                btn.click();
                if (txt === "关闭窗口" || /长时间未操作/.test(bodyTxt)) {
                    // 主标签页中 window.close() 会被浏览器拦截并残留永久黑屏页，延迟跳回入口页让流程重新拉起
                    window.setTimeout(() => {
                        if (/webcg_common=1/i.test(window.location.href || "")) {
                            navigateBackToStartEntry();
                        }
                    }, 1500);
                }
                return;
            }
        }
    }

    function recoverEndedVideoStream() {
        const video = document.getElementById("start-media-video") || document.querySelector("video");
        const stream = video && video.srcObject;
        if (!stream || typeof stream.getVideoTracks !== "function") {
            videoEndedSince = 0;
            return;
        }
        const tracks = stream.getVideoTracks();
        if (!tracks || tracks.length === 0) {
            videoEndedSince = 0;
            return;
        }
        const allEnded = tracks.every((t) => t && t.readyState === "ended");
        if (!allEnded) {
            videoEndedSince = 0;
            return;
        }
        const bodyTxt = (document.body && document.body.innerText) || "";
        if (CONFIRM_EXIT_RE.test(bodyTxt)) {
            return;
        }
        const now = performance.now();
        if (!videoEndedSince) {
            videoEndedSince = now;
            return;
        }
        if (now - videoEndedSince >= 12000) {
            navigateBackToStartEntry();
        }
    }

    if (typeof window !== "undefined" && /start\.qq\.com/i.test(window.location.hostname || "")) {
        let timerId = null;
        const scheduleCheck = () => {
            if (timerId !== null) return;
            timerId = window.setTimeout(() => {
                timerId = null;
                try {
                    dismissCloudExitSummaryModal();
                    dismissCloudDisconnectModal();
                } catch (_) {}
            }, 350);
        };
        window.addEventListener("DOMContentLoaded", () => {
            try {
                const observer = new MutationObserver(scheduleCheck);
                observer.observe(document.documentElement || document.body, {
                    childList: true,
                    subtree: true,
                });
            } catch (_) {}
            scheduleCheck();
        });
        window.setInterval(() => {
            try {
                dismissCloudExitSummaryModal();
                dismissCloudDisconnectModal();
                recoverEndedVideoStream();
            } catch (_) {}
        }, 2500);
    }
})();
