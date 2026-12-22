"""Capture the isolated demo window during desktop smoke tests only."""
import os
from pathlib import Path
import struct
import sys
import zlib


def _png(width, height, bgra):
    """Encode a top-down Windows 32-bit DIB. GDI does not initialize alpha."""
    def chunk(kind, payload):
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload)))

    stride = width * 3 + 1
    rows = bytearray(stride * height)
    for y in range(height):
        offset = y * width * 4
        data = bgra[offset:offset + width * 4]
        start, end = y * stride + 1, (y + 1) * stride
        rows[start:end:3] = data[2::4]
        rows[start + 1:end:3] = data[1::4]
        rows[start + 2:end:3] = data[::4]
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows, 5)) + chunk(b"IEND", b""))


def _has_content(width, height, data):
    # A window manager can return success with only the frame painted. Sample
    # the interior green channel, ignoring both the title and undefined alpha.
    crop = width * 4 * (height // 10)
    samples = data[crop + 1:len(data) - crop:4 * 31]
    return len(set(samples)) > 5 and max(samples) - min(samples) > 40


def _windows(root):
    import ctypes as ct
    from ctypes import wintypes as w

    user, gdi = ct.WinDLL("user32"), ct.WinDLL("gdi32")

    def api(dll, name, result, *args):
        func = getattr(dll, name)
        func.restype, func.argtypes = result, args
        return func

    # Tk's winfo_id identifies the client. GA_ROOT retrieves its decorated
    # wrapper. Never substitute a screen DC or an unrelated foreground window.
    ancestor = api(user, "GetAncestor", w.HWND, w.HWND, w.UINT)
    owner = api(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, ct.POINTER(w.DWORD))
    rect = api(user, "GetWindowRect", w.BOOL, w.HWND, ct.POINTER(w.RECT))
    render = api(user, "PrintWindow", w.BOOL, w.HWND, w.HDC, w.UINT)
    create_dc = api(gdi, "CreateCompatibleDC", w.HDC, w.HDC)
    delete_dc = api(gdi, "DeleteDC", w.BOOL, w.HDC)
    create_dib = api(gdi, "CreateDIBSection", w.HBITMAP, w.HDC, ct.c_void_p,
                     w.UINT, ct.POINTER(ct.c_void_p), w.HANDLE, w.DWORD)
    select = api(gdi, "SelectObject", w.HGDIOBJ, w.HDC, w.HGDIOBJ)
    delete = api(gdi, "DeleteObject", w.BOOL, w.HGDIOBJ)
    flush = api(gdi, "GdiFlush", w.BOOL)

    client = root.winfo_id()
    for hwnd in dict.fromkeys((ancestor(client, 2), client)):
        pid, bounds = w.DWORD(), w.RECT()
        if not hwnd or not owner(hwnd, ct.byref(pid)) or pid.value != os.getpid():
            continue
        if not rect(hwnd, ct.byref(bounds)):
            continue
        width, height = bounds.right - bounds.left, bounds.bottom - bounds.top
        if width < 200 or height < 150 or width * height > 16_777_216:
            continue
        header = ct.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, width, -height,
                                                     1, 32, 0, 0, 0, 0, 0, 0))
        dc = create_dc(None)
        if not dc:
            continue
        bitmap = previous = None
        try:
            bits = ct.c_void_p()
            bitmap = create_dib(dc, header, 0, ct.byref(bits), None, 0)
            if not bitmap or not bits.value:
                continue
            previous = select(dc, bitmap)
            if not previous:
                continue
            size = width * height * 4
            for flags in (2, 0):  # PW_RENDERFULLCONTENT, then normal WM_PRINT
                ct.memset(bits, 0, size)
                painted = render(hwnd, dc, flags)
                flush()
                if painted:
                    pixels = ct.string_at(bits, size)
                    if _has_content(width, height, pixels):
                        return _png(width, height, pixels)
        finally:
            if previous:
                select(dc, previous)
            if bitmap:
                delete(bitmap)
            delete_dc(dc)
    return None


def capture(root, path: Path) -> bool:
    """Write a nonblank PNG of this Tk window, or return False if unavailable."""
    try:
        path = Path(path)
        root.update_idletasks()
        root.update()
        if not root.winfo_viewable():
            return False
        if sys.platform == "win32":
            png = _windows(root)
        elif sys.platform.startswith("linux") and os.environ.get("DISPLAY"):
            # Isolated X11 demo display. Explicit xdisplay prevents external
            # screenshot utilities being invoked if XCB is unavailable.
            from PIL import ImageGrab
            x, y = root.winfo_rootx(), root.winfo_rooty()
            w, h = root.winfo_width(), root.winfo_height()
            if x < 0 or y < 0 or x + w > root.winfo_screenwidth() or y + h > root.winfo_screenheight():
                return False
            with ImageGrab.grab(bbox=(x, y, x + w, y + h), xdisplay=os.environ["DISPLAY"]) as image:
                pixels = image.convert("RGBA").tobytes("raw", "BGRA")
                png = _png(w, h, pixels) if _has_content(w, h, pixels) else None
        else:
            return False
        if not png:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png)
        return True
    except Exception:
        # Preview availability is independent of installer and controller tests.
        return False
