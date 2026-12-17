"""Batch validation and cancellation for the computer-use executor.

This module deliberately does not expose a desktop control endpoint. A caller must
provide both an executor and an authorization callback before it can run a batch.
"""
import threading
import time
from urllib.parse import urlsplit

from computer_use_observation import diff_shot, frame, local_image

MAX_ACTIONS = 32
MAX_WAIT_MS = 30_000
MAX_TEXT = 100_000
MAX_KEY_TEXT = 10_000
BUTTONS = {"left", "right", "middle"}
KEY_STATES = {"press", "down", "up"}
UI_OPERATIONS = {"invoke", "set_value", "select", "toggle", "expand", "collapse", "focus", "scroll_into_view"}
CONTEXT_FIELDS = {"foreground.title", "window.title", "focus.role", "focus.name", "focus.automationId", "control.text"}
IRREVERSIBLE_LABELS = {"发送", "删除", "保存", "send", "delete", "save"}
TARGET_FIELDS = {"foreground.title", "window.title", "focus.name", "control.text"}
WAIT_FRAME_SECONDS = .275


class BatchStopped(Exception):
    pass


def _integer(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} 无效")


def _selector(value, source, allow_scope=True):
    allowed = {"name", "role", "automationId", "window"} if source == "uia" else {"name", "role"}
    if allow_scope and source == "browser_ax":
        allowed.add("within")
    if not isinstance(value, dict) or not value.keys() <= allowed or not value.keys() & {"name", "role", "automationId"}:
        raise ValueError("控件选择条件无效")
    result = {}
    for key, field in value.items():
        if key == "within":
            result[key] = _selector(field, source, allow_scope=False)
        elif not isinstance(field, str) or not 1 <= len(field) <= 512 or "\0" in field:
            raise ValueError("控件选择条件必须是非空文本")
        else:
            result[key] = field
    return result


def _conditions(items, *, parameter, assertions, allow_phase=False):
    if not isinstance(items, list):
        raise ValueError(f"{parameter} 必须是数组")
    if len(items) > 16:
        raise ValueError(f"{parameter} 最多接受 16 项")
    result, seen = [], set()
    for item in items:
        allowed = {"key", "field", "source", "selector"}
        if assertions:
            allowed.add("equals")
        if allow_phase:
            allowed.add("phase")
        if not isinstance(item, dict) or item.keys() - allowed:
            raise ValueError("结构化观察条件无效")
        key = item.get("key")
        field = item.get("field", key)
        phase = item.get("phase", "after" if allow_phase else "before")
        if not isinstance(key, str) or not 1 <= len(key) <= 120:
            raise ValueError("观察条件 key 无效或重复")
        if not isinstance(field, str) or field not in CONTEXT_FIELDS or phase not in ("before", "after"):
            raise ValueError("观察字段或断言阶段无效")
        if (phase, key) in seen:
            raise ValueError("观察条件 key 无效或重复")
        seen.add((phase, key))
        spec = {"key": key, "field": field}
        if field == "control.text":
            source = item.get("source", "uia")
            if source not in ("uia", "browser_ax"):
                raise ValueError("控件观察来源无效")
            spec.update(source=source, selector=_selector(item.get("selector"), source))
        elif "selector" in item or "source" in item:
            raise ValueError("只有 control.text 支持 selector 和 source")
        if assertions:
            value = item.get("equals")
            if not isinstance(value, str) or len(value) > 512 or "\0" in value:
                raise ValueError("断言 equals 必须是文本")
            spec["equals"] = value
            if allow_phase:
                spec["phase"] = phase
        result.append(spec)
    return result


def batch_options(options):
    watch = _conditions(options.get("watch", []), parameter="watch", assertions=False)
    asserts = _conditions(options.get("asserts", []), parameter="asserts", assertions=True, allow_phase=True)
    diff = options.get("diffShot", {})
    trust = options.get("trust", False)
    if type(trust) is not bool or not isinstance(diff, dict) or diff.keys() - {"region", "onKeys"}:
        raise ValueError("trust 或 diffShot 参数无效")
    diff = dict(diff)
    if type(diff.get("onKeys", False)) is not bool:
        raise ValueError("diffShot.onKeys 参数无效")
    if "region" in diff:
        region = diff["region"]
        if not isinstance(region, list) or len(region) != 4:
            raise ValueError("diffShot 区域无效")
        for index, value in enumerate(region):
            _integer(value, "diffShot 区域", -100_000 if index < 2 else 1, 100_000)
        diff["region"] = list(region)
    return {"watch": watch, "asserts": asserts, "diffShot": diff, "trust": trust}


def shot_reference(image_id, latest, index):
    if not image_id or not image_id.startswith("@"):
        return None
    if image_id != "@last":
        prefix, _, number = image_id.partition(":")
        if (prefix != "@shot" or not number.isascii() or not number.isdecimal()
                or str(int(number)) != number or int(number) >= index):
            raise ValueError(f"actions[{index}].imageId 无效，请用 @last 或 @shot:<之前的截图动作索引>（从 0 开始）")
        if int(number) != latest:
            raise ValueError(f"actions[{index}].imageId 必须引用本批最近、尚未被界面动作作废的截图")
    if latest is None:
        raise ValueError(f"actions[{index}].imageId 没有可引用的本批截图，请先执行 screenshot")
    return latest


def preserves_shot(action):
    return action["action"] in ("inspect", "browser_inspect", "clipboard_write") or (
        action["action"] == "move" and not action.get("sharedMouse", False)
    )


def shot_links(actions):
    latest, links = None, {}
    for index, action in enumerate(actions):
        shot = shot_reference(action.get("imageId"), latest, index)
        if shot is not None:
            links[index] = shot
        if action["action"] == "screenshot":
            latest = index
        elif not preserves_shot(action):
            latest = None
    return links


def validate_batch(actions):
    """Validate every action before any side effects, returning a defensive copy."""
    if not isinstance(actions, list) or not 1 <= len(actions) <= MAX_ACTIONS:
        raise ValueError("操作数量无效")
    validated = []
    schemas = {
        "click": ({"action", "x", "y"}, {"button", "count", "imageId", "imageSize", "sharedMouse", "allowPopup"}),
        "move": ({"action", "x", "y"}, {"imageId", "imageSize", "sharedMouse"}),
        "drag": ({"action", "x", "y", "endX", "endY"}, {"button", "imageId", "imageSize", "sharedMouse"}),
        "scroll": ({"action", "x", "y", "amount"}, {"imageId", "imageSize", "sharedMouse"}),
        "key": ({"action"}, {"keys", "state", "text"}),
        "wait": ({"action", "milliseconds"}, set()),
        "inspect": ({"action"}, {"maxNodes"}),
        "browser_open": ({"action", "url"}, {"browser", "maxNodes", "selector"}),
        "browser_inspect": ({"action"}, {"maxNodes", "selector"}),
        "ui_action": ({"action", "operation"}, {"elementId", "selector", "source", "text"}),
        "wait_for": ({"action"}, {"selector", "source", "state", "timeoutMs", "expectedCount", "field", "equals"}),
        "screenshot": ({"action"}, {"region", "monitor", "scope", "grid", "grayscale", "returnImage", "settleMs"}),
        "clipboard_write": ({"action", "text"}, set()),
        "command": ({"action", "command"}, {"cwd", "timeoutMs", "shell"}),
    }
    for index, item in enumerate(actions):
        if isinstance(item, dict) and item.get("action") in ("start", "status", "stop", "finish"):
            raise ValueError(f"{item['action']} 是独立 CLI 子命令，请在 actions 批次外运行")
        if not isinstance(item, dict) or not isinstance(item.get("action"), str) or item["action"] not in schemas:
            raise ValueError("操作类型无效")
        required, optional = schemas[item["action"]]
        meta = {"effect", "assertBefore"} if item["action"] in ("ui_action", "key", "click", "drag", "scroll", "browser_open", "command") else set()
        unknown = item.keys() - required - optional - meta
        missing = required - item.keys()
        if unknown or missing:
            detail = [f"不支持参数 {', '.join(sorted(unknown))}"] if unknown else []
            if missing:
                detail.append(f"缺少参数 {', '.join(sorted(missing))}")
            if item["action"] == "inspect" and "source" in unknown:
                detail.append("Windows 无障碍树直接用 inspect，可传 maxNodes，网页用 browser_inspect")
            raise ValueError(f"actions[{index}] ({item['action']})：" + "。".join(detail))
        action = dict(item)
        if "effect" in action and action["effect"] not in ("opens_window", "irreversible"):
            raise ValueError("动作 effect 无效")
        if "assertBefore" in action:
            action["assertBefore"] = _conditions(action["assertBefore"], parameter="assertBefore", assertions=True)
        if "sharedMouse" in action and type(action["sharedMouse"]) is not bool:
            raise ValueError("系统鼠标参数无效")
        if "allowPopup" in action and (type(action["allowPopup"]) is not bool or
                                       (action["allowPopup"] and not action.get("sharedMouse"))):
            raise ValueError("allowPopup 必须为布尔值，启用时需要 click 和 sharedMouse:true")
        for key in ("x", "y", "endX", "endY"):
            if key in action:
                _integer(action[key], key, -100_000, 100_000)
        if "imageId" in action and (not isinstance(action["imageId"], str) or not 1 <= len(action["imageId"]) <= 64):
            raise ValueError("截图标识无效")
        if "imageSize" in action:
            size = action["imageSize"]
            if "imageId" not in action or not isinstance(size, list) or len(size) != 2:
                raise ValueError("截图显示尺寸无效")
            for value in size:
                _integer(value, "截图显示尺寸", 1, 100_000)
            action["imageSize"] = list(size)
        if "scope" in action and (action["scope"] != "window" or "region" in action or "monitor" in action):
            raise ValueError("截图范围无效")
        if "grid" in action and type(action["grid"]) is not bool:
            raise ValueError("截图参考线参数无效")
        if "grayscale" in action and type(action["grayscale"]) is not bool:
            raise ValueError("灰度截图参数无效")
        if "returnImage" in action and type(action["returnImage"]) is not bool:
            raise ValueError(f"actions[{index}].returnImage 必须为布尔值")
        if "settleMs" in action:
            _integer(action["settleMs"], f"actions[{index}].settleMs（0 至 2000 毫秒）", 0, 2000)
        if "button" in action and (not isinstance(action["button"], str) or action["button"] not in BUTTONS):
            raise ValueError("鼠标按键无效")
        if "count" in action:
            _integer(action["count"], "点击次数", 1, 2)
        if action["action"] == "scroll":
            _integer(action["amount"], "滚动量", -10_000, 10_000)
            if not action["amount"]:
                raise ValueError("滚动量无效")
        if action["action"] == "key":
            if "text" in action:
                value = action["text"]
                if "keys" in action or "state" in action:
                    raise ValueError("Unicode 文本输入不能与 keys 或 state 一起使用")
                if not isinstance(value, str) or not 1 <= len(value) <= MAX_KEY_TEXT or any(
                        ord(char) < 32 or 127 <= ord(char) <= 159 or 0xD800 <= ord(char) <= 0xDFFF
                        or char in ("\u2028", "\u2029") for char in value):
                    raise ValueError("Unicode 文本必须是 1 至 10000 字符的单行文本，且不能含控制字符")
            else:
                keys = action.get("keys")
                if not isinstance(keys, list) or not 1 <= len(keys) <= 8 or any(not isinstance(k, str) or not k or len(k) > 32 for k in keys):
                    raise ValueError("键盘按键无效")
                if not isinstance(action.get("state", "press"), str) or action.get("state", "press") not in KEY_STATES:
                    raise ValueError("键盘状态无效")
                action["keys"] = list(keys)
        if action["action"] == "wait":
            _integer(action["milliseconds"], "等待时间", 0, MAX_WAIT_MS)
        if "maxNodes" in action:
            _integer(action["maxNodes"], "无障碍树节点上限", 1, 500)
        if "source" in action and action["source"] not in ("uia", "browser_ax"):
            raise ValueError("控件来源无效")
        if "selector" in action:
            if action["action"] == "ui_action" and ("source" not in action or "elementId" in action):
                raise ValueError("按条件操作需要指定来源，且不能同时传控件 ID")
            action["selector"] = _selector(action["selector"], action.get("source", "browser_ax"))
        if action["action"] == "wait_for":
            if "field" in action:
                if (action["field"] not in ("window.title", "foreground.title") or
                        not isinstance(action.get("equals"), str) or not 1 <= len(action["equals"]) <= 512 or
                        action.keys() & {"source", "selector", "state", "expectedCount"}):
                    raise ValueError("窗口标题等待参数无效")
            elif not {"selector", "source"} <= action.keys() or "equals" in action:
                raise ValueError("控件等待需要 selector 和 source")
            if action.get("state", "present") not in ("present", "enabled"):
                raise ValueError("等待的控件状态无效")
            _integer(action.get("timeoutMs", 5000), "控件等待时限", 100, MAX_WAIT_MS)
            if "expectedCount" in action:
                _integer(action["expectedCount"], "预期控件数量", 0, 500)
        if action["action"] == "browser_open":
            url = action["url"]
            if not isinstance(url, str) or not 1 <= len(url) <= 4096 or any(ord(char) <= 32 for char in url):
                raise ValueError("网页地址无效")
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
                raise ValueError("网页地址必须是 HTTP 或 HTTPS 且不含登录凭据")
            if action.get("browser", "chrome") not in ("chrome", "msedge"):
                raise ValueError("浏览器必须是 chrome 或 msedge")
        if action["action"] == "ui_action":
            operation = action["operation"]
            if "selector" not in action:
                element_id = action.get("elementId")
                if "source" in action or not isinstance(element_id, str) or not 1 <= len(element_id) <= 64:
                    raise ValueError("无障碍控件标识无效")
            if not isinstance(operation, str) or operation not in UI_OPERATIONS:
                raise ValueError("无障碍操作无效")
            text = action.get("text")
            if operation == "set_value":
                if not isinstance(text, str) or len(text) > MAX_TEXT or "\0" in text:
                    raise ValueError("无障碍控件文本无效")
            elif "text" in action:
                raise ValueError("只有 set_value 可以传入文本")
        if "region" in action:
            region = action["region"]
            if not isinstance(region, list) or len(region) != 4:
                raise ValueError("截图区域无效")
            for value in region:
                _integer(value, "截图区域", -100_000, 100_000)
            if region[2] <= 0 or region[3] <= 0:
                raise ValueError("截图区域无效")
            action["region"] = list(region)
        if "monitor" in action:
            _integer(action["monitor"], "显示器编号", 1, 256)
        if action["action"] == "clipboard_write" and (not isinstance(action["text"], str) or len(action["text"]) > MAX_TEXT or "\0" in action["text"]):
            raise ValueError("剪贴板内容无效")
        if action["action"] == "command":
            if not isinstance(action["command"], str) or not action["command"].strip() or len(action["command"]) > 10_000:
                raise ValueError("命令无效")
            if action.get("shell", "cmd") not in ("cmd", "powershell"):
                raise ValueError("命令 shell 必须是 cmd 或 powershell")
            if "cwd" in action and (not isinstance(action["cwd"], str) or not action["cwd"].strip() or len(action["cwd"]) > 4096):
                raise ValueError("工作目录无效")
            if "timeoutMs" in action:
                _integer(action["timeoutMs"], "命令超时", 1, 3_600_000)
        validated.append(action)
    shot_links(validated)
    return validated


class BatchRunner:
    """Run one validated batch; the driver must honor the shared stop event."""

    def __init__(self, driver, authorize):
        if not callable(authorize):
            raise ValueError("必须提供操作授权检查")
        self.driver = driver
        self.authorize = authorize
        self.stopped = threading.Event()
        self._lock = threading.Lock()

    def stop(self):
        self.stopped.set()
        self.driver.interrupt()

    @staticmethod
    def _checks(specs, values, phase, index=None):
        checks = []
        for spec, actual in zip(specs, values):
            check = {"key": spec["key"], "phase": phase, "expected": spec["equals"],
                     "actual": actual, "ok": actual == spec["equals"]}
            if index is not None:
                check["index"] = index
            checks.append(check)
        return checks

    def run(self, actions, options=None):
        actions = validate_batch(actions)
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("操作批次正在执行")
        try:
            return self._run(actions, options)
        finally:
            self._lock.release()

    def _settle_frame(self, ready_at):
        remaining = ready_at - time.monotonic()
        if remaining > 0 and self.stopped.wait(remaining):
            raise BatchStopped()
        if self.stopped.is_set():
            raise BatchStopped()

    def _run(self, actions, options):
        rich = options is not None
        options = options or {"watch": [], "asserts": [], "diffShot": {}, "trust": False}
        watch = options["watch"]
        before_checks = [spec for spec in options["asserts"] if spec["phase"] == "before"]
        after_checks = [spec for spec in options["asserts"] if spec["phase"] == "after"]
        config = options["diffShot"]
        region = config.get("region")
        links = shot_links(actions)
        linked_shots = set(links.values())
        image_ids = {}
        ready_at = 0
        results, records, checks, before = [], [], [], []
        visual_indices = []
        baseline, capture_error = None, None
        required_visual = False
        new_foreground = False
        current = self.driver.foreground_handle() if rich else None
        status, next_index, error = "completed", len(actions), None
        try:
            if rich and (watch or before_checks) and not self.stopped.is_set():
                _, before = self.driver.context(watch + before_checks, self.stopped)
                checks.extend(self._checks(before_checks, before[len(watch):], "before"))
                if any(not item["ok"] for item in checks):
                    status, next_index, error = "assert_failed", 0, "批前断言未通过"
            for index, action in enumerate(actions):
                if status != "completed":
                    break
                if self.stopped.is_set():
                    status, next_index = "stopped", index
                    break
                begun = time.perf_counter()
                executing = False
                try:
                    if not self.authorize(action, self.stopped):
                        status = "stopped" if self.stopped.is_set() else "denied"
                        next_index = index
                        break
                    if self.stopped.is_set():
                        raise BatchStopped()
                    kind = action["action"]
                    linked = index in links
                    irreversible = rich and self.driver.irreversible(action)
                    shared_click = kind == "click" and action.get("sharedMouse", False)
                    guarded_click = shared_click and (linked or "imageId" not in action or action.get("allowPopup", False)
                                                      or self.driver.image_requires_assertion(action.get("imageId")))
                    key = kind == "key"
                    keys = {value.upper() for value in action.get("keys", [])}
                    opens_window = key and action.get("state", "press") == "press" and keys in (
                        {"CTRL", "O"}, {"CTRL", "SHIFT", "S"}, {"WIN", "R"}, {"WIN", "E"}
                    )
                    required = rich and (irreversible or shared_click or action["action"] == "browser_open"
                                         or opens_window or action.get("effect") == "opens_window")
                    optional = rich and key and not options["trust"] and (
                        config.get("onKeys") or "ENTER" in keys
                    )
                    spec = action.get("assertBefore") or (before_checks if irreversible else [])
                    if guarded_click and not options["trust"]:
                        raise ValueError("批内截图、省略图片或 imageId 的点击，以及 allowPopup，均需要 trust:true")
                    if guarded_click and not any(item["field"] in TARGET_FIELDS and item["equals"].strip()
                                                  for item in action.get("assertBefore", [])):
                        status, next_index, error = "assert_failed", index, "信任点击需要本动作的目标上下文断言 assertBefore"
                        break
                    if irreversible and not any(item["field"] in TARGET_FIELDS and item["equals"].strip() for item in spec):
                        status, next_index, error = "assert_failed", index, "不可逆操作需要目标上下文断言 assertBefore 或批前 asserts"
                        break
                    if required or optional:
                        if baseline is None:
                            try:
                                self._settle_frame(ready_at)
                                baseline = frame(region)
                            except (OSError, ValueError) as exc:
                                capture_error = str(exc)
                                if required:
                                    raise OSError("无法取得必须的视觉确认基线：" + capture_error) from exc
                        visual_indices.append(index)
                        required_visual |= required
                    if spec:
                        _, actual = self.driver.context(spec, self.stopped)
                        report = self._checks(spec, actual, "before", index)
                        checks.extend(report)
                        if any(not item["ok"] for item in report):
                            status, next_index, error = "assert_failed", index, "动作前置断言未通过"
                            break
                    foreground = self.driver.foreground_handle() if rich else None
                    checked_action = dict(action)
                    if spec and self.driver.observed_window is not None:
                        checked_action["_checkedWindow"] = self.driver.observed_window
                    if guarded_click:
                        if checked_action.get("_checkedWindow") is None:
                            raise ValueError("信任点击需要已核实的前台窗口")
                        self._settle_frame(ready_at)
                        checked_action["_guardedClick"] = True
                    if linked:
                        checked_action["imageId"] = image_ids[links[index]]
                        checked_action["_linkedShot"] = True
                    if kind == "screenshot":
                        self._settle_frame(max(ready_at, time.monotonic() + action.get("settleMs", 0) / 1000))
                        return_image = action.get("returnImage", not (options["trust"] and index in linked_shots))
                        checked_action["_referenceOnly"] = not return_image
                    executing = True
                    value = self.driver.execute(checked_action, self.stopped)
                    if kind == "wait_for":
                        ready_at = time.monotonic() + WAIT_FRAME_SECONDS
                    if kind == "screenshot":
                        image_ids[index] = value["imageId"]
                    results.append({"index": index, "result": value})
                    if rich:
                        current = self.driver.foreground_handle()
                        if current and current != foreground:
                            new_foreground = required_visual = True
                            if index not in visual_indices:
                                visual_indices.append(index)
                except BatchStopped:
                    status, next_index = "stopped", index
                    break
                except Exception as exc:
                    status, next_index, error = "failed", index, str(exc)
                    break
                finally:
                    dispatch = getattr(self.driver, "dispatch_status", "possibly_sent") if executing else "not_sent"
                    row = {"index": index, "action": action["action"], "ok": status == "completed",
                           "elapsedMs": round((time.perf_counter() - begun) * 1000, 1),
                           "dispatchStatus": dispatch}
                    if status != "completed":
                        row["error"] = error or status
                        row["retry"] = ("never" if status in ("stopped", "denied")
                                        else "reobserve" if dispatch != "not_sent" or status == "assert_failed"
                                        else "retry")
                    records.append(row)
        finally:
            self.driver.release_all()
        if self.stopped.is_set() and status == "completed":
            status = "stopped"

        result = {"status": status, "results": results, "nextIndex": next_index, "perAction": records}
        if rich:
            env, after = self.driver.context(watch + after_checks, self.stopped)
            if status == "completed" and results and self.driver.observed_window and self.driver.observed_window != current:
                new_foreground = required_visual = True
                if results[-1]["index"] not in visual_indices:
                    visual_indices.append(results[-1]["index"])
            if status == "completed":
                checks.extend(self._checks(after_checks, after[len(watch):], "after"))
                if any(not item["ok"] for item in checks):
                    status, error = "assert_failed", "批后断言未通过"
            result.update(env=env, asserts=checks, watch=[
                {"key": spec["key"], "before": old, "after": new}
                for spec, old, new in zip(watch, before, after) if old != new
            ], diffShot=None, diagnostic=None)
            if status == "completed" and visual_indices:
                visual = {"required": required_visual, "actionIndices": visual_indices, "status": "unavailable", "regions": []}
                try:
                    if baseline is None and not new_foreground:
                        raise OSError(capture_error or "视觉基线不可用")
                    self._settle_frame(ready_at)
                    current = frame(region)
                    point = self.driver.visual_point(env)
                    if baseline is None:
                        visual.update(status="foreground_changed", regions=[local_image(current, point)])
                    else:
                        visual.update(diff_shot(baseline, current, point))
                        if required_visual and not visual["regions"]:
                            visual["regions"] = [local_image(current, point)]
                except BatchStopped:
                    status = "stopped"
                except (OSError, ValueError) as exc:
                    visual["error"] = str(exc)
                    if required_visual:
                        status, error = "visual_unconfirmed", "动作已执行，视觉确认图不可用"
                result["diffShot"] = visual
            if status in ("failed", "assert_failed", "visual_unconfirmed") and not self.stopped.is_set():
                failed_action = actions[next_index] if next_index < len(actions) and records else None
                if failed_action is not None and links.get(next_index) in image_ids:
                    failed_action = {**failed_action, "imageId": image_ids[links[next_index]]}
                result["diagnostic"] = self.driver.diagnose(env, self.stopped, region, failed_action)
        result["status"] = status
        dispatches = {row["dispatchStatus"] for row in records}
        dispatch = next(value for value in ("possibly_sent", "sent", "not_sent")
                        if value in dispatches or value == "not_sent")
        result["dispatchStatus"] = dispatch
        if status != "completed":
            result["retry"] = ("never" if status in ("stopped", "denied")
                               else "reobserve" if dispatch != "not_sent" or status == "assert_failed"
                               else "retry")
        if error:
            result["error"] = error
        return result
