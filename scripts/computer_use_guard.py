"""Windows desktop indicator and physical double-Escape emergency signal.

Run as a separate child process so the UI and keyboard hook can be cleaned up
independently. The parent must stop the task if this process exits unexpectedly.
"""
import argparse
import ctypes
import os
import queue
import sys
import threading
import time
from ctypes import wintypes
from screenshot_capture import list_monitors


class DoubleEscape:
    def __init__(self, interval=1.0):
        self.interval = interval
        self.down = False
        self.last = None

    def key(self, is_down, injected, now):
        if injected:
            return False
        if not is_down:
            self.down = False
            return False
        if self.down:
            return False
        self.down = True
        if self.last is not None and 0 <= now - self.last <= self.interval:
            self.last = None
            return True
        self.last = now
        return False


def keep_overlay_visible(user, handles, bounds):
    """Restore windows minimized by Show Desktop and keep them above other windows."""
    left, top, width, height = bounds
    for hwnd in handles:
        if not user.IsWindow(hwnd):
            raise RuntimeError("屏幕提示窗口意外关闭")
        if user.IsIconic(hwnd) or not user.IsWindowVisible(hwnd):
            user.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        if not user.SetWindowPos(hwnd, wintypes.HWND(-1), left, top, width, height, 0x0010 | 0x0200):
            raise RuntimeError("无法保持屏幕提示窗口置顶")


def overlay_bounds(monitor):
    """Avoid full-screen windows that cover or suppress the Windows taskbar."""
    work = monitor['work']
    bounds = tuple(work[key] for key in ('left', 'top', 'width', 'height'))
    if bounds[2] <= 0 or bounds[3] <= 0:
        raise RuntimeError("无法获取显示器工作区域")
    return bounds


def main():
    if sys.platform != "win32":
        raise RuntimeError("电脑操作提示仅支持 Windows")
    import tkinter as tk
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--overlay-name", default="LLM-Computer-Use")
    parser.add_argument("--no-pointer", action="store_true")
    options, _ = parser.parse_known_args()

    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel.GetModuleHandleW.restype = wintypes.HMODULE
    user.GetParent.argtypes = [wintypes.HWND]
    user.GetParent.restype = wintypes.HWND
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.SetForegroundWindow.argtypes = [wintypes.HWND]
    user.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user.SetWindowDisplayAffinity.restype = wintypes.BOOL
    user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user.SetWindowPos.restype = wintypes.BOOL
    user.IsWindow.argtypes = [wintypes.HWND]
    user.IsWindow.restype = wintypes.BOOL
    user.IsIconic.argtypes = [wintypes.HWND]
    user.IsIconic.restype = wintypes.BOOL
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.IsWindowVisible.restype = wintypes.BOOL
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))

    previous_window = user.GetForegroundWindow()
    root = tk.Tk()
    root.withdraw()

    def overlay_handle(window):
        hwnd = user.GetParent(window.winfo_id())
        if not hwnd:
            raise RuntimeError("无法创建屏幕提示窗口")
        exstyle = user.GetWindowLongPtrW(hwnd, -20)
        user.SetWindowLongPtrW(hwnd, -20, exstyle | 0x00080000 | 0x20 | 0x08000000 | 0x80)
        if not user.SetWindowDisplayAffinity(hwnd, 0x11):
            raise RuntimeError("屏幕提示无法从截图中排除")
        return hwnd

    overlays = []
    for monitor in list_monitors():
        left, top, width, height = overlay_bounds(monitor)
        shade = tk.Toplevel(root)
        indicator = tk.Toplevel(root)
        for window in (shade, indicator):
            window.withdraw()
            window.overrideredirect(True)
            window.attributes("-topmost", True)
            window.geometry(f"{width}x{height}+0+0")
        shade.attributes("-alpha", .10)
        shade.configure(bg="#755cf2")
        indicator.attributes("-transparentcolor", "#010203")
        indicator.attributes("-alpha", .92)
        indicator.configure(bg="#010203")
        canvas = tk.Canvas(indicator, bg="#010203", highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        canvas.create_rectangle(3, 3, width - 4, height - 4, outline="#917cff", width=6)
        label = tk.Label(indicator, text=f"●  {options.overlay_name} 正在操作  ·  连按两次 Esc 停止", bg="#5743c5", fg="white", font=("Microsoft YaHei UI", 12, "bold"), padx=18, pady=7)
        canvas.create_window(width // 2, 20, anchor="n", window=label)
        root.update_idletasks()
        handles = [overlay_handle(window) for window in (shade, indicator)]
        overlays.append(((shade, indicator), handles, (left, top, width, height)))

    pointer = pointer_handle = None
    if not options.no_pointer:
        pointer = tk.Toplevel(root)
        pointer.withdraw()
        pointer.overrideredirect(True)
        pointer.title("LLM-Computer-Use AI Pointer")
        pointer.geometry("52x28+30000+30000")
        pointer.attributes("-topmost", True)
        pointer.attributes("-transparentcolor", "#010203")
        pointer_canvas = tk.Canvas(pointer, bg="#010203", highlightthickness=0, bd=0)
        pointer_canvas.pack(fill="both", expand=True)
        pointer_canvas.create_oval(3, 3, 25, 25, outline="#151515", width=5)
        pointer_canvas.create_oval(3, 3, 25, 25, outline="#ff3030", width=2)
        pointer_canvas.create_rectangle(28, 5, 50, 23, fill="#bd1c24", outline="#292929")
        pointer_canvas.create_text(39, 14, text="AI", fill="white", font=("Segoe UI", 9, "bold"))
        root.update_idletasks()
        pointer_handle = overlay_handle(pointer)
    pointer_events = queue.SimpleQueue()
    pointer_position = None

    def place_pointer():
        if pointer_handle is None:
            return
        if pointer_position is None:
            if user.IsWindowVisible(pointer_handle):
                user.ShowWindow(pointer_handle, 0)
            return
        x, y = pointer_position
        if not user.SetWindowPos(pointer_handle, wintypes.HWND(-1), x - 14, y - 14, 52, 28, 0x0010 | 0x0040 | 0x0200):
            raise RuntimeError("无法显示 AI 指针")

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                    ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

    callback_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user.SetWindowsHookExW.argtypes = [ctypes.c_int, callback_type, wintypes.HMODULE, wintypes.DWORD]
    user.SetWindowsHookExW.restype = wintypes.HANDLE
    user.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user.CallNextHookEx.restype = ctypes.c_ssize_t
    user.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
    detector = DoubleEscape()

    @callback_type
    def on_key(code, message, data):
        if code >= 0 and message in (0x100, 0x101, 0x104, 0x105):
            item = ctypes.cast(data, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if item.vkCode == 0x1b and detector.key(message in (0x100, 0x104), bool(item.flags & 0x10), time.monotonic()):
                try:
                    print("STOP", flush=True)
                except OSError:
                    pass
        return user.CallNextHookEx(None, code, message, data)

    hook = user.SetWindowsHookExW(13, on_key, kernel.GetModuleHandleW(None), 0)
    if not hook:
        raise RuntimeError("无法注册 Esc 紧急停止")
    closed = threading.Event()

    def watch_parent():
        try:
            for line in sys.stdin.buffer:
                if line.strip() == b"hide":
                    pointer_events.put(None)
                else:
                    x, y = line.split()
                    pointer_events.put((int(x), int(y)))
        finally:
            closed.set()

    threading.Thread(target=watch_parent, daemon=True).start()

    def poll_pointer():
        nonlocal pointer_position
        updated = False
        while not pointer_events.empty():
            pointer_position = pointer_events.get_nowait()
            updated = True
        if updated:
            try:
                place_pointer()
            except RuntimeError as error:
                print(str(error), file=sys.stderr, flush=True)
                root.destroy()
                return
        root.after(16, poll_pointer)

    def poll_parent():
        if closed.is_set():
            root.destroy()
        else:
            try:
                for _, handles, bounds in overlays:
                    keep_overlay_visible(user, handles, bounds)
                place_pointer()
            except RuntimeError as error:
                print(str(error), file=sys.stderr, flush=True)
                root.destroy()
                return
            root.after(250, poll_parent)
    try:
        for windows, _, _ in overlays:
            for window in windows:
                window.deiconify()
        if pointer is not None:
            pointer.deiconify()
        root.update()
        if pointer_handle is not None:
            user.ShowWindow(pointer_handle, 0)
        for _, handles, bounds in overlays:
            keep_overlay_visible(user, handles, bounds)
        foreground_pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(user.GetForegroundWindow(), ctypes.byref(foreground_pid))
        if foreground_pid.value == os.getpid() and previous_window and user.IsWindow(previous_window):
            user.SetForegroundWindow(previous_window)
        print("READY", flush=True)
        root.after(16, poll_pointer)
        root.after(100, poll_parent)
        root.mainloop()
    finally:
        user.UnhookWindowsHookEx(hook)
        try:
            root.destroy()
        except tk.TclError:
            pass


if __name__ == "__main__":
    main()
