"""Windows desktop input primitives for computer-use batches.

No agent or network endpoint is registered here. Callers must enforce task
authorization and arrange a visible indicator before using this driver.
"""
import base64
import codecs
import ctypes
import io
import json
import locale
import math
import os
import struct
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from PIL import Image, ImageDraw

from computer_use_batch import BatchStopped, IRREVERSIBLE_LABELS
from computer_use_browser import BrowserProcess
from computer_use_observation import frame, local_image
from computer_use_uia import UiaWorker, windows_powershell
from screenshot_capture import capture_desktop, crop_image
from winjob import JobAssignmentError, ProcessJob


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT)]


class INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("data",)
    _fields_ = [("type", wintypes.DWORD), ("data", INPUT_UNION)]


KEYS = {"BACKSPACE": 0x08, "TAB": 0x09, "ENTER": 0x0D, "SHIFT": 0x10,
        "CTRL": 0x11, "ALT": 0x12, "ESC": 0x1B, "SPACE": 0x20,
        "PAGEUP": 0x21, "PAGEDOWN": 0x22, "END": 0x23, "HOME": 0x24,
        "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28,
        "INSERT": 0x2D, "DELETE": 0x2E, "WIN": 0x5B}
KEYS.update({chr(c): c for c in range(ord("A"), ord("Z") + 1)})
KEYS.update({str(n): ord(str(n)) for n in range(10)})
KEYS.update({f"F{n}": 0x6F + n for n in range(1, 25)})
MOUSE_FLAGS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


def decode_command_output(data):
    truncated = len(data) > 32_768
    raw = bytes(data[:32_768])
    encodings = ["utf-8-sig", locale.getencoding(), "gbk"]
    if sys.platform == "win32":
        codepage = ctypes.windll.kernel32.GetConsoleOutputCP()
        if codepage:
            encodings.insert(1, f"cp{codepage}")
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings.insert(0, "utf-16")
    for encoding in dict.fromkeys(encodings):
        try:
            value = codecs.getincrementaldecoder(encoding)(errors="strict").decode(raw, final=not truncated)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    else:
        value = raw.decode("utf-8", errors="replace")
    return value + ("\n…输出已截断" if truncated else "")


class WindowsDesktopDriver:
    def __init__(self, move_duration=0.1):
        if sys.platform != "win32":
            raise OSError("电脑操作目前仅支持 Windows")
        if not 0.05 <= move_duration <= 5:
            raise ValueError("鼠标移动时间无效")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        self.user32.SendInput.restype = wintypes.UINT
        self.user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]
        self.user32.GetGUIThreadInfo.restype = wintypes.BOOL
        self.user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        self.user32.GetAsyncKeyState.restype = ctypes.c_short
        self.user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.user32.GetWindowRect.restype = wintypes.BOOL
        self.user32.GetForegroundWindow.restype = wintypes.HWND
        self.user32.WindowFromPoint.argtypes = [POINT]
        self.user32.WindowFromPoint.restype = wintypes.HWND
        self.user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user32.GetAncestor.restype = wintypes.HWND
        self.user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user32.GetWindow.restype = wintypes.HWND
        self.user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        self.user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user32.GetWindowLongW.restype = wintypes.LONG
        self.user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user32.GetWindowTextW.restype = ctypes.c_int
        self.user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        self.user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        self.move_duration = move_duration
        self.pressed_keys = []
        self.pressed_buttons = []
        self._job = None
        self._job_lock = threading.Lock()
        self.last_image = None
        self.last_image_window = None
        self.last_image_rect = None
        self.ui_elements = {}
        self.uia = UiaWorker()
        self.browser = BrowserProcess()
        self.browser_elements = {}
        self.pointer = None
        self.pointer_callback = None

    def interrupt(self):
        with self._job_lock:
            if self._job is not None:
                self._job.terminate(0)
        self.uia.interrupt()
        self.browser.interrupt()

    def close(self):
        self.uia.close()
        self.browser.close()

    def _send(self, event):
        if self.user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT)) != 1:
            raise OSError("无法发送输入；目标窗口可能受 Windows 权限限制")
        self._mark_dispatch()

    def _mouse(self, flags, data=0):
        event = INPUT(type=0)
        event.mi = MOUSEINPUT(0, 0, data & 0xffffffff, flags, 0, 0)
        self._send(event)

    def _key(self, key, down):
        event = INPUT(type=1)
        event.ki = KEYBDINPUT(key, 0, 0 if down else KEYEVENTF_KEYUP, 0, 0)
        self._send(event)

    @staticmethod
    def _check(stop):
        if stop.is_set():
            raise BatchStopped()

    def _bounds(self, x, y):
        left, top = self.user32.GetSystemMetrics(76), self.user32.GetSystemMetrics(77)
        width, height = self.user32.GetSystemMetrics(78), self.user32.GetSystemMetrics(79)
        if width <= 0 or height <= 0 or not (left <= x < left + width and top <= y < top + height):
            raise ValueError("坐标超出桌面范围")

    def _image_coordinates(self, action):
        if "imageId" not in action:
            return action
        image = self.last_image
        if not image or action["imageId"] != image["imageId"]:
            raise ValueError("截图已过期或不存在，请重新截图")
        width, height = action.get("imageSize", [image.get("imageWidth", image["width"]), image.get("imageHeight", image["height"])])
        result = dict(action)
        for xkey, ykey in (("x", "y"), ("endX", "endY")):
            if xkey not in result:
                continue
            x, y = result[xkey], result[ykey]
            if not 0 <= x < width or not 0 <= y < height:
                raise ValueError(f"坐标超出截图范围（{width}×{height}）。传入 imageId 时须使用截图左上角为原点的相对坐标")
            result[xkey] = image["left"] + x * image["width"] // width
            result[ykey] = image["top"] + y * image["height"] // height
        return result

    def image_requires_assertion(self, image_id):
        return bool(self.last_image and image_id == self.last_image["imageId"] and self.last_image.get("imageOmitted"))

    def _window_pid(self, hwnd):
        pid = wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def _matches_click_window(self, point, window, allow_popup):
        target = self.user32.WindowFromPoint(POINT(*point))
        root = self.user32.GetAncestor(target, 2) if target else None  # GA_ROOT
        if root == window:
            return True
        if not root:
            return False
        pid = self._window_pid(window)
        if not pid or self._window_pid(root) != pid or self._window_pid(target) != pid:
            return False
        owner = root
        for _ in range(32):
            owner = self.user32.GetWindow(owner, 4)  # GW_OWNER
            if owner == window:
                return True
            if not owner:
                break
        return allow_popup and bool(
            self.user32.GetWindowLongW(root, -16) & 0x80000000  # GWL_STYLE / WS_POPUP
            or self.user32.GetWindowLongW(root, -20) & 0x80  # GWL_EXSTYLE / WS_EX_TOOLWINDOW
        )

    def _verify_shot(self, point=None, expected_window=None, *, allow_popup=False):
        window, foreground = self._foreground()
        if self.last_image is None or self.last_image_window is None or window != self.last_image_window:
            raise ValueError("前台窗口与截图不一致，请重新截图")
        if foreground["rect"] != self.last_image_rect:
            raise ValueError("前台窗口的尺寸或位置与截图不一致，请重新截图")
        if point is not None:
            if expected_window != window:
                raise ValueError("断言核实后的前台窗口变化，未执行点击")
            left, top, width, height = (self.last_image[key] for key in ("left", "top", "width", "height"))
            if not (left <= point[0] < left + width and top <= point[1] < top + height):
                raise ValueError(
                    f"目标坐标超出已确认的截图范围，未执行点击。全局物理坐标 {point}，"
                    f"截图范围 left={left}, top={top}, width={width}, height={height}。"
                    "省略 imageId 时传全局物理坐标，使用 imageId 时传截图内相对坐标。"
                )
            if not self._matches_click_window(point, window, allow_popup):
                raise ValueError("目标坐标未命中已核实的前台窗口，未执行点击")

    def _active_region(self, info, hwnd, rect, target_point=None):
        user = self.user32
        name = ctypes.create_unicode_buffer(256)
        if hwnd:
            user.GetClassNameW(hwnd, name, len(name))
        desktop = name.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd")
        if hwnd and rect and not desktop:
            left = max(rect["left"], info["left"])
            top = max(rect["top"], info["top"])
            right = min(rect["left"] + rect["width"], info["left"] + info["width"])
            bottom = min(rect["top"] + rect["height"], info["top"] + info["height"])
            if right > left and bottom > top:
                return left, top, right-left, bottom-top, "window"
        if desktop and target_point is not None:
            x, y = target_point
        else:
            point = POINT()
            if not user.GetCursorPos(ctypes.byref(point)):
                raise OSError("无法获取当前屏幕")
            x, y = point.x, point.y
        monitor = next((m for m in info["monitors"]
                        if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]), None)
        if monitor is None:
            monitor = next(m for m in info["monitors"] if m["primary"])
        return *(monitor[k] for k in ("left", "top", "width", "height")), "monitor"

    def _show_pointer(self, position):
        self.pointer = position
        if self.pointer_callback is not None:
            self.pointer_callback(position)

    def _move(self, x, y, stop, *, shared=False):
        self._bounds(x, y)
        start_x, start_y = self.pointer or (x, y)
        if shared:
            point = POINT()
            if not self.user32.GetCursorPos(ctypes.byref(point)):
                raise OSError("无法读取鼠标位置")
            start_x, start_y = point.x, point.y
        if (start_x, start_y) == (x, y):
            self._check(stop)
            self._show_pointer((x, y))
            return
        count = max(1, math.ceil(self.move_duration / .01))
        start = time.monotonic()
        for index in range(1, count + 1):
            self._check(stop)
            fraction = index / count
            smooth = fraction * fraction * (3 - 2 * fraction)
            position = (round(start_x + (x - start_x) * smooth), round(start_y + (y - start_y) * smooth))
            if shared:
                if not self.user32.SetCursorPos(*position):
                    raise OSError("无法移动鼠标")
                self._mark_dispatch()
            self._show_pointer(position)
            if stop.wait(max(0, start + self.move_duration * fraction - time.monotonic())):
                raise BatchStopped()

    def _button(self, button, down):
        self._mouse(MOUSE_FLAGS[button][0 if down else 1])
        if down:
            self.pressed_buttons.append(button)
        elif button in self.pressed_buttons:
            self.pressed_buttons.remove(button)

    def _keys(self, keys, state, stop):
        codes = []
        for key in keys:
            code = KEYS.get(key.upper())
            if code is None:
                raise ValueError(f"不支持的按键：{key}")
            codes.append(code)
        if len(set(codes)) != len(codes):
            raise ValueError("按键不能重复")
        if state in ("press", "down"):
            for code in codes:
                self._check(stop)
                if code in self.pressed_keys:
                    raise ValueError("按键已按下")
                self._key(code, True)
                self.pressed_keys.append(code)
                if len(codes) > 1 and stop.wait(.03):
                    raise BatchStopped()
        if state in ("press", "up"):
            for code in reversed(codes):
                self._check(stop)
                if code not in self.pressed_keys:
                    raise ValueError("按键未由任务按下")
                self._key(code, False)
                self.pressed_keys.remove(code)
                if len(codes) > 1 and stop.wait(.03):
                    raise BatchStopped()

    def _focused_window(self):
        info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
        if not self.user32.GetGUIThreadInfo(0, ctypes.byref(info)) or not info.hwndFocus:
            raise OSError("没有可输入的前台焦点，请先定位目标输入框")
        return info.hwndActive, info.hwndFocus

    def _type_unicode(self, text, stop):
        focus = self._focused_window()
        modifiers = (KEYS["CTRL"], KEYS["ALT"], KEYS["SHIFT"], KEYS["WIN"], 0x5C)
        for offset in range(0, len(text), 32):
            self._check(stop)
            if any(self.user32.GetAsyncKeyState(key) & 0x8000 for key in modifiers):
                raise OSError("请先释放修饰键，再确认输入框内容")
            if self._focused_window() != focus:
                raise OSError("输入焦点已变化，请重新确认输入框内容")
            units = list(struct.iter_unpack("<H", text[offset:offset + 32].encode("utf-16-le")))
            events = (INPUT * (2 * len(units)))()
            for index, (unit,) in enumerate(units):
                events[2 * index].type = events[2 * index + 1].type = 1
                events[2 * index].ki = KEYBDINPUT(0, unit, KEYEVENTF_UNICODE, 0, 0)
                events[2 * index + 1].ki = KEYBDINPUT(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
            sent = self.user32.SendInput(len(events), events, ctypes.sizeof(INPUT))
            if sent:
                self._mark_dispatch()
            if sent != len(events):
                if sent % 2:
                    self._send(events[sent])
                raise OSError("Unicode 文本未完整发送，请先确认输入框内容")

    def _clipboard_write(self, value):
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HANDLE
        kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
        kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
        self.user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        self.user32.SetClipboardData.restype = wintypes.HANDLE
        raw = (value + "\0").encode("utf-16-le")
        handle = kernel32.GlobalAlloc(0x0002, len(raw))
        if not handle:
            raise OSError("无法分配剪贴板内存")
        opened = False
        try:
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                raise OSError("无法写入剪贴板内存")
            ctypes.memmove(pointer, raw, len(raw))
            kernel32.GlobalUnlock(handle)
            if not self.user32.OpenClipboard(None):
                raise OSError("剪贴板被占用")
            opened = True
            if not self.user32.EmptyClipboard():
                raise OSError("无法写入剪贴板")
            self._mark_dispatch()
            if not self.user32.SetClipboardData(13, handle):
                raise OSError("无法写入剪贴板")
            handle = None  # Ownership transfers to Windows on success.
        finally:
            if opened:
                self.user32.CloseClipboard()
            if handle:
                kernel32.GlobalFree(handle)

    def _command(self, action, stop):
        timeout = action.get("timeoutMs", 60_000) / 1000
        deadline = time.monotonic() + timeout
        payload = None
        if action.get("shell", "cmd") == "powershell":
            bootstrap = (
                "$OutputEncoding = [Console]::InputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
                "$ErrorActionPreference = 'Stop'\n"
                "$ProgressPreference = 'SilentlyContinue'\n"
                "try {\n"
                "  & ([ScriptBlock]::Create([Console]::In.ReadToEnd()))\n"
                "  if (!$?) { exit 1 }\n"
                "} catch { [Console]::Error.WriteLine($_.ToString()); exit 1 }\n"
            )
            encoded = base64.b64encode(bootstrap.encode("utf-16-le")).decode("ascii")
            argv = [windows_powershell(), "-NoProfile", "-NonInteractive", "-OutputFormat", "Text", "-EncodedCommand", encoded]
            payload = action["command"].encode("utf-8")
        else:
            argv = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", action["command"]]
        with self._job_lock:
            self._check(stop)
            self._mark_dispatch()
            self._job = ProcessJob(argv, cwd=action.get("cwd") or None, env=os.environ.copy(),
                                   stdin=subprocess.PIPE if payload is not None else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            job = self._job
        output = [bytearray(), bytearray()]
        def collect(stream, target):
            while chunk := stream.read(8192):
                target.extend(chunk[:max(0, 32_769 - len(target))])
        threads = [threading.Thread(target=collect, args=(stream, output[index]), daemon=True)
                   for index, stream in enumerate((job.proc.stdout, job.proc.stderr))]
        if payload is not None:
            def write_payload():
                try:
                    with job.proc.stdin as stream:
                        stream.write(payload)
                except OSError:
                    pass

            threads.append(threading.Thread(target=write_payload, daemon=True))
        for thread in threads:
            thread.start()
        try:
            while job.proc.poll() is None:
                if stop.wait(.05):
                    if not job.terminate(5):
                        raise OSError("未能确认命令进程已停止")
                    raise BatchStopped()
                if time.monotonic() >= deadline:
                    if not job.terminate(5):
                        raise OSError("命令超时且未能确认进程已停止")
                    raise TimeoutError("命令执行超时")
            # Close the job before joining readers: descendants may inherit the pipes.
            with self._job_lock:
                self._job = None
                job.close()
            for thread in threads:
                thread.join(5)
                if thread.is_alive():
                    raise OSError("无法结束命令输出读取")
            self._check(stop)
            return {"exitCode": job.proc.returncode, "stdout": decode_command_output(output[0]), "stderr": decode_command_output(output[1])}
        finally:
            with self._job_lock:
                self._job = None
                job.close()
            for thread in threads:
                thread.join(1)
            for thread, stream in zip(threads, (job.proc.stdout, job.proc.stderr, job.proc.stdin)):
                if not thread.is_alive() and stream:
                    stream.close()

    def _mark_dispatch(self, started=True):
        self.dispatch_status = "possibly_sent" if started else "not_sent"

    def execute(self, action, stop):
        self._mark_dispatch(False)
        if "_checkedWindow" in action and self.foreground_handle() != action["_checkedWindow"]:
            raise OSError("前置验证后前台窗口变化，未执行动作")
        previous = self.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        try:
            result = self._execute(action, stop)
            if self.dispatch_status == "possibly_sent":
                self.dispatch_status = "sent"
            return result
        finally:
            if previous:
                self.user32.SetThreadDpiAwarenessContext(previous)

    def _uia_request(self, request, stop):
        on_dispatch = self._mark_dispatch if request["action"] in ("ui_action", "point_click") else None
        return self.uia.request(request, stop, self._show_pointer, on_dispatch)

    def foreground_handle(self):
        return self.user32.GetForegroundWindow()

    def _foreground(self):
        hwnd = self.foreground_handle()
        if not hwnd:
            return None, {"title": None, "rect": None}
        title = ctypes.create_unicode_buffer(513)
        self.user32.GetWindowTextW(hwnd, title, len(title))
        rect = wintypes.RECT()
        bounds = None
        old_dpi = self.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        try:
            if self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                bounds = {"left": rect.left, "top": rect.top, "width": rect.right - rect.left, "height": rect.bottom - rect.top}
        finally:
            if old_dpi:
                self.user32.SetThreadDpiAwarenessContext(old_dpi)
        return hwnd, {"title": title.value, "rect": bounds}

    def context(self, fields, stop):
        hwnd, foreground = self._foreground()
        env = {"foreground": foreground, "focus": None}
        values = [None] * len(fields)
        queries = {"uia": {}, "browser_ax": {}}
        for index, spec in enumerate(fields):
            if spec["field"] == "control.text":
                selector = spec["selector"]
                key = json.dumps(selector, sort_keys=True)
                queries[spec["source"]].setdefault(key, (selector, []))[1].append(index)
        uia_queries = list(queries["uia"].values())
        if hwnd and not stop.is_set():
            try:
                result = self._uia_request({"action": "context", "windowHandle": hwnd,
                                            "selectors": [selector for selector, _ in uia_queries], "timeoutMs": 1000}, stop)
                env["focus"] = result["focus"]
                for (_, indices), value in zip(uia_queries, result["values"]):
                    for index in indices:
                        values[index] = value
            except (OSError, JobAssignmentError, ValueError, BatchStopped) as error:
                env["uiaError"] = str(error) or "观察已中止"
        for selector, indices in queries["browser_ax"].values():
            if stop.is_set():
                break
            try:
                value = self.browser.request({"action": "read_control", "selector": selector}, stop)["value"]
                for index in indices:
                    values[index] = value
            except (OSError, JobAssignmentError, ValueError, BatchStopped) as error:
                env["browserError"] = str(error) or "观察已中止"
        for index, spec in enumerate(fields):
            field = spec["field"]
            if field in ("foreground.title", "window.title"):
                values[index] = foreground["title"]
            elif field.startswith("focus.") and env["focus"] is not None:
                values[index] = env["focus"][field.removeprefix("focus.")]
        self.observed_window = hwnd
        if self.foreground_handle() != hwnd:
            self.observed_window = None
            env.update(foreground=self._foreground()[1], focus=None, uiaError="观察时前台窗口变化")
            values = [None if spec.get("source") != "browser_ax" else value for spec, value in zip(fields, values)]
        return env, values

    def irreversible(self, action):
        if action.get("effect") == "irreversible":
            return True
        if action["action"] == "key" and action.get("state", "press") == "press":
            return {value.upper() for value in action.get("keys", [])} == {"CTRL", "S"}
        if action["action"] != "ui_action" or action["operation"] != "invoke":
            return False
        name = action.get("selector", {}).get("name")
        element_id = action.get("elementId", "")
        if name is None:
            name = self.browser_elements.get(element_id) or self.ui_elements.get(element_id, {}).get("name", "")
        return name.strip().casefold() in IRREVERSIBLE_LABELS

    def visual_point(self, env):
        rect = env["foreground"]["rect"]
        if rect:
            if self.pointer is not None:
                x, y = self.pointer
                if rect["left"] <= x < rect["left"] + rect["width"] and rect["top"] <= y < rect["top"] + rect["height"]:
                    return self.pointer
            return rect["left"] + rect["width"] // 2, rect["top"] + rect["height"] // 2
        return self.pointer

    def diagnose(self, env, stop, region=None, action=None):
        result = {"inspect": None, "screenshot": None, "errors": []}
        target = self.pointer
        if action and "x" in action:
            try:
                coordinate = self._image_coordinates(action)
                self._bounds(coordinate["x"], coordinate["y"])
                target = coordinate["x"], coordinate["y"]
            except ValueError:
                pass
        try:
            request = {"action": "nearby", "timeoutMs": 1000}
            if target is not None:
                request.update(x=target[0], y=target[1])
            result["inspect"] = self._uia_request(request, stop)
        except Exception as error:
            result["errors"].append(str(error))
        if not stop.is_set():
            try:
                result["screenshot"] = local_image(frame(region), target or self.visual_point(env))
            except (OSError, ValueError) as error:
                result["errors"].append(str(error))
                if region is not None:
                    try:
                        result["screenshot"] = local_image(frame(), target or self.visual_point(env))
                    except (OSError, ValueError) as fallback_error:
                        result["errors"].append(str(fallback_error))
        return result

    def _inspect_ui(self, action, stop):
        self.ui_elements.clear()
        try:
            result = self._uia_request({"action": "inspect", "maxNodes": action.get("maxNodes", 160)}, stop)
        except (OSError, JobAssignmentError, ValueError) as error:
            return {"source": "uia", "available": False, "error": str(error)[:500]}
        prefix = uuid.uuid4().hex
        nodes = []
        for index, node in enumerate(result["nodes"]):
            element_id = f"{prefix}:{index}"
            parent = node.pop("parent")
            target = {key: node.pop(key) for key in ("path", "runtime")}
            self.ui_elements[element_id] = {**target, "window": result["window"], "name": node["name"],
                                            "role": node["role"], "automationId": node["automationId"]}
            nodes.append({**node, "elementId": element_id, "parentId": nodes[parent]["elementId"] if parent >= 0 else None})
        available = any(
            (node["parentId"] is not None and node["name"].strip())
            or any(operation not in ("focus", "scroll_into_view") for operation in node["operations"])
            for node in nodes
        )
        return {"source": "uia", "available": available, "nodes": nodes, "truncated": result["truncated"],
                **({} if available else {"error": "UIA 只返回窗口容器或空节点，请改用截图"})}

    def _execute(self, action, stop):
        self._check(stop)
        kind = action["action"]
        if kind == "inspect":
            return self._inspect_ui(action, stop)
        if kind == "wait_for" and "field" in action:
            deadline = time.monotonic() + action.get("timeoutMs", 5000) / 1000
            while True:
                self._check(stop)
                title = self._foreground()[1]["title"]
                if title == action["equals"]:
                    return {"ok": True, "source": "window", "title": title}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"等待前台窗口标题超时，当前标题：{title}")
                stop.wait(min(.075, remaining))
        if kind in ("browser_open", "browser_inspect"):
            self.ui_elements.clear()
            self.browser_elements.clear()
            if kind == "browser_open":
                self._show_pointer(None)
            on_dispatch = self._mark_dispatch if kind == "browser_open" else None
            result = self.browser.request(action, stop, on_dispatch)
            self.browser_elements.update({node["elementId"]: node["name"] for node in result["nodes"] if node["operations"]})
            return result
        if kind == "wait_for" or (kind == "ui_action" and "selector" in action):
            if kind == "ui_action":
                self.ui_elements.clear()
                self.browser_elements.clear()
            if action["source"] == "browser_ax":
                if kind == "ui_action":
                    self._show_pointer(None)
                on_dispatch = self._mark_dispatch if kind == "ui_action" else None
                return self.browser.request(action, stop, on_dispatch)
            return self._uia_request({"state": "present", "timeoutMs": 5000, **action}, stop)
        if kind == "ui_action":
            if action["elementId"].startswith("web:"):
                if action["elementId"] not in self.browser_elements:
                    raise ValueError("网页控件已过期，请重新 browser_inspect")
                self.browser_elements.clear()
                self.ui_elements.clear()
                self._show_pointer(None)
                return self.browser.request(action, stop, self._mark_dispatch)
            target = self.ui_elements.get(action["elementId"])
            if target is None:
                raise ValueError("无障碍控件已过期或不存在，请重新 inspect")
            self.ui_elements.clear()
            self.browser_elements.clear()
            return self._uia_request({**action, **target}, stop)
        if kind not in ("screenshot", "wait"):
            self.ui_elements.clear()
            self.browser_elements.clear()
        if kind in ("move", "click", "drag", "scroll"):
            guarded_click = action.get("_guardedClick", False)
            if guarded_click and "imageId" not in action:
                self._execute({"action": "screenshot", "scope": "window", "_referenceOnly": True,
                               "_targetPoint": (action["x"], action["y"])}, stop)
            action = self._image_coordinates(action)
            x, y = action["x"], action["y"]
            if guarded_click:
                self._verify_shot((x, y), action["_checkedWindow"], allow_popup=action.get("allowPopup", False))
            elif action.get("_linkedShot"):
                self._verify_shot()
            if not action.get("sharedMouse", False):
                if kind == "move":
                    self._move(x, y, stop)
                    return {"ok": True, "pointer": [x, y]}
                if kind == "click" and action.get("button", "left") == "left" and action.get("count", 1) == 1:
                    self._move(x, y, stop)
                    return self._uia_request({"action": "point_click", "x": x, "y": y,
                                              "_checkedWindow": action.get("_checkedWindow")}, stop)
                raise ValueError("这个坐标手势需要系统鼠标，请优先使用控件动作")
            if kind == "click" and self.last_image_window != self.foreground_handle():
                raise ValueError("前台窗口与确认截图不一致，请重新截图")
            self._move(x, y, stop, shared=True)
        if kind == "click":
            button = action.get("button", "left")
            for click_index in range(action.get("count", 1)):
                self._check(stop)
                if guarded_click:
                    self._verify_shot((x, y), action["_checkedWindow"], allow_popup=action.get("allowPopup", False))
                    cursor = POINT()
                    if not self.user32.GetCursorPos(ctypes.byref(cursor)) or (cursor.x, cursor.y) != (x, y):
                        raise ValueError("点击前系统鼠标已离开目标坐标，未执行点击")
                elif click_index == 0 and self.last_image_window != self.foreground_handle():
                    raise ValueError("点击前前台窗口变化，请重新截图")
                self._button(button, True)
                self._button(button, False)
        elif kind == "drag":
            button = action.get("button", "left")
            self._button(button, True)
            self._move(action["endX"], action["endY"], stop, shared=True)
            self._button(button, False)
        elif kind == "scroll":
            self._mouse(0x0800, action["amount"])
        elif kind == "key":
            if "text" in action:
                self._type_unicode(action["text"], stop)
            else:
                self._keys(action["keys"], action.get("state", "press"), stop)
        elif kind == "wait":
            if stop.wait(action["milliseconds"] / 1000):
                raise BatchStopped()
        elif kind == "screenshot":
            window_scope = action.get("scope") == "window"
            captured_window, window = self._foreground()
            image, info = capture_desktop(include_data=False)
            current_window, current = self._foreground()
            stable_window = current_window == captured_window and current["rect"] == window["rect"]
            if window_scope:
                if not stable_window:
                    raise ValueError("截图期间前台窗口或其位置发生变化，请重试，或查看目标屏幕后用 region 截图")
                x, y, width, height, actual_scope = self._active_region(
                    info, captured_window, window["rect"], action.get("_targetPoint")
                )
                image = crop_image(image, [x-info["left"], y-info["top"], x-info["left"]+width, y-info["top"]+height])
                info.update(left=x, top=y, width=width, height=height, scope=actual_scope)
                if actual_scope == "window":
                    info["window"] = window
            monitor = None
            if "monitor" in action:
                monitor = next((m for m in info["monitors"] if m["id"] == action["monitor"]), None)
                if monitor is None:
                    raise ValueError("显示器编号不存在")
            if "region" in action:
                x, y, width, height = action["region"]
                if monitor:
                    if x < 0 or y < 0 or x + width > monitor["width"] or y + height > monitor["height"]:
                        raise ValueError("截图区域超出显示器范围")
                    x += monitor["left"]
                    y += monitor["top"]
                box = [x - info["left"], y - info["top"], x - info["left"] + width, y - info["top"] + height]
                image = crop_image(image, box)
                info.update(left=x, top=y, width=width, height=height)
            elif monitor:
                x, y, width, height = (monitor[k] for k in ("left", "top", "width", "height"))
                image = crop_image(image, [x-info["left"], y-info["top"], x-info["left"]+width, y-info["top"]+height])
                info.update(left=x, top=y, width=width, height=height)
            if "region" not in action and (action.get("scope") != "window" or info.get("scope") == "monitor"):
                image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            info["imageWidth"], info["imageHeight"] = image.size
            info["imageId"] = uuid.uuid4().hex
            geometry = {key: info[key] for key in ("imageId", "left", "top", "width", "height", "imageWidth", "imageHeight")}
            if action.get("_referenceOnly", False):
                self.last_image = {**geometry, "imageOmitted": True}
                self.last_image_window = captured_window if stable_window else None
                self.last_image_rect = window["rect"] if stable_window else None
                return {**info, "imageOmitted": True}
            if action.get("grid", False):
                draw = ImageDraw.Draw(image)
                for x in range(100, image.width, 100):
                    draw.line((x, 0, x, image.height - 1), fill=(255, 0, 255), width=1)
                for y in range(100, image.height, 100):
                    draw.line((0, y, image.width - 1, y), fill=(255, 0, 255), width=1)
                info["grid"] = {"spacing": 100, "origin": [0, 0], "width": 1, "color": "#ff00ff"}
            if (self.pointer is not None and info["left"] <= self.pointer[0] < info["left"] + info["width"]
                    and info["top"] <= self.pointer[1] < info["top"] + info["height"]):
                x = (self.pointer[0] - info["left"]) * image.width // info["width"]
                y = (self.pointer[1] - info["top"]) * image.height // info["height"]
                info["pointer"] = [x, y]
                draw = ImageDraw.Draw(image)
                draw.ellipse((x - 11, y - 11, x + 11, y + 11), outline="#161616", width=4)
                draw.ellipse((x - 10, y - 10, x + 10, y + 10), outline="#ff3030", width=2)
            grayscale = action.get("grayscale", False)
            if grayscale and "grid" in info:
                info["grid"]["color"] = "#696969"
            output = io.BytesIO()
            image.convert("L" if grayscale else "RGB").save(output, format="JPEG", quality=85, subsampling=0)
            info.pop("image", None)
            self.last_image = geometry
            self.last_image_window = captured_window if stable_window else None
            self.last_image_rect = window["rect"] if stable_window else None
            return {**info, "mimeType": "image/jpeg", "grayscale": grayscale, "jpeg": output.getvalue()}
        elif kind == "clipboard_write":
            self._clipboard_write(action["text"])
        elif kind == "command":
            return self._command(action, stop)
        return {"ok": True}

    def release_all(self):
        errors = []
        for button in list(reversed(self.pressed_buttons)):
            try:
                self._button(button, False)
            except OSError as error:
                errors.append(str(error))
        for code in list(reversed(self.pressed_keys)):
            try:
                self._key(code, False)
                self.pressed_keys.remove(code)
            except OSError as error:
                errors.append(str(error))
        if errors:
            raise OSError("无法释放部分输入：" + "; ".join(errors))
