from __future__ import annotations

import ctypes
import io
import struct
import sys
from ctypes import wintypes
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QGuiApplication

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from gui.theme import build_app_icon


ICON_OUT_PATH = PROJECT_ROOT / "resource" / "icon" / "deltaforce_maa.ico"
SHELL_EXE_PATH = PROJECT_ROOT / "cloud-shell" / "maaend-cloud.exe"

RT_ICON = 3
RT_GROUP_ICON = 14
LANG_EN_US = 1033


def _render_icon_rgba(size: int) -> Image.Image:
    icon = build_app_icon(size)
    pixmap = icon.pixmap(size, size)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buf, "PNG")
    raw_png = bytes(buf.data())
    return Image.open(io.BytesIO(raw_png)).convert("RGBA")


def _encode_ico_bmp_dib(img: Image.Image) -> bytes:
    """将 RGBA 图像编码为 Win32 32-bit BGRA ICO DIB（兼容 LoadIconW / Explorer / 任务栏）。"""
    w, h = img.size
    rgba = img.tobytes("raw", "RGBA")

    # BITMAPINFOHEADER (40 bytes): biHeight = 2 * h (XOR + AND mask)
    header = struct.pack(
        "<IIIHHIIIIII",
        40,          # biSize
        w,           # biWidth
        h * 2,       # biHeight (XOR + AND)
        1,           # biPlanes
        32,          # biBitCount
        0,           # biCompression = BI_RGB
        w * h * 4,   # biSizeImage
        0,
        0,
        0,
        0,
    )

    # Bottom-up BGRA pixels
    xor_rows = bytearray()
    stride = w * 4
    for y in range(h - 1, -1, -1):
        row = rgba[y * stride : (y + 1) * stride]
        for x in range(0, stride, 4):
            r, g, b, a = row[x], row[x + 1], row[x + 2], row[x + 3]
            xor_rows.extend((b, g, r, a))

    # Bottom-up 1-bit AND mask padded to 4-byte boundary per row
    and_stride = ((w + 31) // 32) * 4
    and_rows = bytearray()
    for y in range(h - 1, -1, -1):
        row_bytes = bytearray(and_stride)
        for x in range(w):
            alpha = rgba[(y * w + x) * 4 + 3]
            if alpha == 0:
                row_bytes[x // 8] |= 0x80 >> (x % 8)
        and_rows.extend(row_bytes)

    return header + bytes(xor_rows) + bytes(and_rows)


def generate_multi_res_ico(ico_path: Path) -> list[tuple[int, bytes]]:
    """生成多分辨率 Windows .ico（16..128 为 32-bit DIB，256 为 PNG）并写入磁盘。"""
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    _ = app

    sizes = [16, 24, 32, 48, 64, 128, 256]
    frames: list[tuple[int, bytes]] = []
    for sz in sizes:
        img = _render_icon_rgba(sz)
        if sz >= 256:
            png_buf = io.BytesIO()
            img.save(png_buf, format="PNG")
            frames.append((sz, png_buf.getvalue()))
        else:
            frames.append((sz, _encode_ico_bmp_dib(img)))

    # 拼装标准 .ico 文件
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = bytearray()
    blobs = bytearray()
    for sz, blob in frames:
        dim = 0 if sz >= 256 else sz
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset))
        blobs.extend(blob)
        offset += len(blob)

    ico_path.parent.mkdir(parents=True, exist_ok=True)
    ico_path.write_bytes(header + bytes(entries) + bytes(blobs))
    return frames


def _enum_existing_icon_ids(exe_path: Path) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
    kernel32.LoadLibraryExW.restype = wintypes.HMODULE
    kernel32.FreeLibrary.argtypes = [wintypes.HMODULE]
    kernel32.FreeLibrary.restype = wintypes.BOOL

    ENUMRESNAMEPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p, wintypes.LPARAM)
    ENUMRESLANGPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p, wintypes.WORD, wintypes.LPARAM)
    kernel32.EnumResourceNamesW.argtypes = [wintypes.HMODULE, ctypes.c_void_p, ENUMRESNAMEPROC, wintypes.LPARAM]
    kernel32.EnumResourceLanguagesW.argtypes = [wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p, ENUMRESLANGPROC, wintypes.LPARAM]

    hmod = kernel32.LoadLibraryExW(str(exe_path), None, 0x00000002)
    if not hmod:
        raise OSError(f"无法读取 {exe_path} 资源 (err={ctypes.get_last_error()})")

    def collect(res_type: int) -> list[tuple[int, int]]:
        items: list[tuple[int, int]] = []

        def cb_name(h, rt, name, lp):
            if name and name < 0x10000:
                def cb_lang(h2, rt2, n2, lang, lp2):
                    items.append((int(name), int(lang)))
                    return True
                kernel32.EnumResourceLanguagesW(hmod, rt, name, ENUMRESLANGPROC(cb_lang), 0)
            return True

        kernel32.EnumResourceNamesW(hmod, ctypes.c_void_p(res_type), ENUMRESNAMEPROC(cb_name), 0)
        return items

    try:
        return collect(RT_GROUP_ICON), collect(RT_ICON)
    finally:
        kernel32.FreeLibrary(hmod)


def patch_exe_icon(exe_path: Path, frames: list[tuple[int, bytes]]) -> None:
    """使用 Win32 UpdateResourceW 替换 exe 内嵌 RT_GROUP_ICON / RT_ICON 资源。"""
    old_groups, old_icons = _enum_existing_icon_ids(exe_path)
    target_group_id = old_groups[0][0] if old_groups else 1
    target_lang = old_groups[0][1] if old_groups else LANG_EN_US

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.BeginUpdateResourceW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
    kernel32.BeginUpdateResourceW.restype = wintypes.HANDLE
    kernel32.UpdateResourceW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.WORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.UpdateResourceW.restype = wintypes.BOOL
    kernel32.EndUpdateResourceW.argtypes = [wintypes.HANDLE, wintypes.BOOL]
    kernel32.EndUpdateResourceW.restype = wintypes.BOOL

    h_upd = kernel32.BeginUpdateResourceW(str(exe_path), False)
    if not h_upd:
        raise OSError(f"BeginUpdateResourceW 失败 (err={ctypes.get_last_error()})，请先关闭云游戏外壳窗口")

    try:
        # 1. 删除旧 RT_ICON 与旧 RT_GROUP_ICON
        for icon_id, lang in old_icons:
            kernel32.UpdateResourceW(h_upd, ctypes.c_void_p(RT_ICON), ctypes.c_void_p(icon_id), lang, None, 0)
        for grp_id, lang in old_groups:
            kernel32.UpdateResourceW(h_upd, ctypes.c_void_p(RT_GROUP_ICON), ctypes.c_void_p(grp_id), lang, None, 0)

        # 2. 写入新 RT_ICON (ID 1..N)
        grp_header = bytearray(struct.pack("<HHH", 0, 1, len(frames)))
        for idx, (sz, blob) in enumerate(frames, start=1):
            buf = ctypes.create_string_buffer(blob, len(blob))
            ok = kernel32.UpdateResourceW(
                h_upd,
                ctypes.c_void_p(RT_ICON),
                ctypes.c_void_p(idx),
                target_lang,
                buf,
                len(blob),
            )
            if not ok:
                raise OSError(f"写入 RT_ICON #{idx} 失败 (err={ctypes.get_last_error()})")
            dim = 0 if sz >= 256 else sz
            grp_header.extend(struct.pack("<BBBBHHIH", dim, dim, 0, 0, 1, 32, len(blob), idx))

        # 3. 写入新 RT_GROUP_ICON
        grp_bytes = bytes(grp_header)
        grp_buf = ctypes.create_string_buffer(grp_bytes, len(grp_bytes))
        ok = kernel32.UpdateResourceW(
            h_upd,
            ctypes.c_void_p(RT_GROUP_ICON),
            ctypes.c_void_p(target_group_id),
            target_lang,
            grp_buf,
            len(grp_bytes),
        )
        if not ok:
            raise OSError(f"写入 RT_GROUP_ICON #{target_group_id} 失败 (err={ctypes.get_last_error()})")

        if not kernel32.EndUpdateResourceW(h_upd, False):
            raise OSError(f"EndUpdateResourceW 提交失败 (err={ctypes.get_last_error()})，请确认 exe 未被占用")
    except Exception:
        kernel32.EndUpdateResourceW(h_upd, True)
        raise

    # 通知 Windows 资源管理器刷新图标缓存
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHChangeNotify.argtypes = [wintypes.LONG, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p]
    shell32.SHChangeNotify(0x08000000, 0x0000, None, None)


def main() -> int:
    frames = generate_multi_res_ico(ICON_OUT_PATH)
    print(f"[Icon] 已生成多分辨率图标 ({len(frames)} 档尺寸): {ICON_OUT_PATH}")
    patch_exe_icon(SHELL_EXE_PATH, frames)
    print(f"[Icon] 已成功替换云游戏外壳图标: {SHELL_EXE_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
