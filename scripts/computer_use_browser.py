"""Read Chromium accessibility nodes and act on their backing DOM elements."""
import json
import queue
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from computer_use_batch import BatchStopped
from winjob import ProcessJob


class BrowserProcess:
    def __init__(self):
        self.job = None
        self.busy = False
        self.lock = threading.Lock()

    def request(self, action, stop, on_dispatch=None):
        payload = json.dumps(action, ensure_ascii=True).encode("ascii") + b"\n"
        with self.lock:
            if stop.is_set():
                raise BatchStopped()
            if self.job is None:
                if action["action"] != "browser_open":
                    raise ValueError("请先使用 browser_open 启动浏览器会话")
                self.job = ProcessJob([sys.executable, "-B", str(Path(__file__).resolve())], cwd=None, env=None,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
            job = self.job
            self.busy = True

        response = queue.Queue()

        def exchange():
            try:
                job.proc.stdin.write(payload)
                job.proc.stdin.flush()
                response.put(job.proc.stdout.readline(2_000_000))
            except OSError:
                response.put(b"")

        reader = threading.Thread(target=exchange, daemon=True)
        if on_dispatch is not None:
            on_dispatch()
        reader.start()
        try:
            try:
                raw = response.get(timeout=max(25, action.get("timeoutMs", 0) / 1000 + 5))
                if stop.is_set():
                    raise BatchStopped()
                if not raw.endswith(b"\n"):
                    raise OSError("浏览器会话已断开，请重新 browser_open")
                result = json.loads(raw)
            except (queue.Empty, ValueError, OSError) as error:
                job.terminate()
                reader.join(5)
                if isinstance(error, queue.Empty):
                    raise TimeoutError("浏览器操作超时，会话已关闭") from None
                raise
            if result.get("error"):
                if on_dispatch is not None and result.get("dispatchStarted") is False:
                    on_dispatch(False)
                raise OSError(result["error"])
            return result
        finally:
            with self.lock:
                self.busy = False
            if job.proc.poll() is not None:
                self.close()

    def interrupt(self):
        with self.lock:
            if self.job is not None and self.busy:
                self.job.terminate(0)

    def close(self):
        with self.lock:
            job, self.job = self.job, None
        if job is None:
            return
        job.proc.stdin.close()
        try:
            job.proc.wait(3)
        except subprocess.TimeoutExpired:
            job.terminate()
        finally:
            job.close()
            job.proc.stdout.close()


WEB_OPERATIONS = {
    "button": ["invoke"], "link": ["invoke"], "menuitem": ["invoke"],
    "tab": ["select"], "radio": ["select"], "checkbox": ["toggle"],
    "switch": ["toggle"], "menuitemcheckbox": ["toggle"], "menuitemradio": ["select"],
    "textbox": ["set_value"], "searchbox": ["set_value"], "combobox": ["set_value"],
}

PERFORM = """function(operation, text) {
    if (!(this instanceof Element) || !this.isConnected || this.ownerDocument !== document ||
        this.matches(':disabled') || this.closest('[inert], [aria-disabled="true"]')) {
        return 'The element is unavailable or disabled. Inspect the page again.';
    }
    if (operation === 'focus') {
        this.focus();
        return this.matches(':focus') ? null : 'The element did not receive focus.';
    }
    if (operation === 'scroll_into_view') {
        this.scrollIntoView({block: 'nearest', inline: 'nearest'});
        return null;
    }
    if (!this.getClientRects().length || getComputedStyle(this).visibility !== 'visible') {
        return 'The element is hidden.';
    }
    if (operation !== 'set_value') {
        this.click();
        return null;
    }
    if (this.readOnly || this.getAttribute('aria-readonly') === 'true') return 'The element is read-only.';
    const editableInput = this instanceof HTMLInputElement &&
        ['text', 'search', 'email', 'password', 'tel', 'url', 'number'].includes(this.type);
    const formControl = editableInput || this instanceof HTMLTextAreaElement || this instanceof HTMLSelectElement;
    if (formControl) {
        if (this instanceof HTMLSelectElement && !Array.from(this.options).some(option => option.value === text && !option.matches(':disabled'))) {
            return 'No enabled option has this value.';
        }
        Object.getOwnPropertyDescriptor(Object.getPrototypeOf(this), 'value').set.call(this, text);
    } else if (this.isContentEditable) {
        this.textContent = text;
    } else {
        return 'This widget does not support setting its value through the DOM.';
    }
    this.dispatchEvent(new Event('input', {bubbles: true, composed: true}));
    this.dispatchEvent(new Event('change', {bubbles: true}));
    return null;
}"""


def ax_value(node, key, default=""):
    return node.get(key, {}).get("value", default)


class ChromiumAccessibility:
    def __init__(self, chromium):
        self.chromium = chromium
        self.browser = None
        self.context = None
        self.channel = None
        self.snapshot = {}
        self.snapshot_page = None
        self.overlay_client = None
        self.overlay_page = None

    def clear_overlay(self):
        from playwright.sync_api import Error

        if self.overlay_client is not None:
            try:
                self.overlay_client.detach()
            except Error:
                pass  # The tab can close while its last highlight is visible.
            self.overlay_client = None
            self.overlay_page = None

    def highlight(self, page, backend_id):
        from playwright.sync_api import Error

        try:
            if page != self.overlay_page:
                self.clear_overlay()
                self.overlay_client = page.context.new_cdp_session(page)
                self.overlay_client.send("DOM.enable", timeout=1000)
                self.overlay_client.send("Overlay.enable", timeout=1000)
                self.overlay_page = page
            self.overlay_client.send("Overlay.highlightNode", {
                "backendNodeId": backend_id,
                "highlightConfig": {"showInfo": False,
                                    "contentColor": {"r": 255, "g": 48, "b": 48, "a": .12},
                                    "contentOutlineColor": {"r": 255, "g": 48, "b": 48, "a": 1}},
            }, timeout=1000)
        except Error:
            self.clear_overlay()

    def run(self, action):
        kind = action["action"]
        if kind == "browser_open":
            channel = action.get("browser", self.channel or "chrome")
            if self.browser and self.browser.is_connected() and channel != self.channel:
                raise ValueError("本次会话已启动其他浏览器")
            self.dispatch_started = True
            if not self.browser or not self.browser.is_connected():
                self.browser = self.chromium.launch(channel=channel, headless=False, timeout=10_000)
                self.context = self.browser.new_context()
                self.channel = channel
            self.snapshot.clear()
            page = self.context.pages[-1] if self.context.pages else self.context.new_page()
            self.clear_overlay()
            page.goto(action["url"], wait_until="domcontentloaded", timeout=10_000)
        if self.context is None or not self.context.pages:
            raise ValueError("请先使用 browser_open 打开网页")
        page = self.context.pages[-1]
        client = self.context.new_cdp_session(page)
        try:
            selector = action.get("selector")
            if kind == "read_control":
                node = self.unique(self.query(client, selector))
                if node is None:
                    return {"value": None}
                backend = node.get("backendDOMNodeId")
                if not backend:
                    return {"value": ax_value(node, "name")[:240]}
                obj = client.send("DOM.resolveNode", {"backendNodeId": backend}, timeout=2000)["object"]
                result = client.send("Runtime.callFunctionOn", {
                    "objectId": obj["objectId"], "returnByValue": True,
                    "functionDeclaration": "function() { if (this.type === 'password') return null; "
                                           "return (typeof this.value === 'string' ? this.value : this.textContent)?.slice(0, 240); }",
                }, timeout=2000)
                if result.get("exceptionDetails"):
                    raise OSError("无法读取网页控件文本")
                return {"value": result["result"].get("value")}
            if kind == "wait_for":
                return self.wait_for(client, selector, action)
            if kind == "ui_action":
                if selector is not None:
                    self.snapshot.clear()
                    node = self.unique(self.query(client, selector))
                    if node is None:
                        raise ValueError("未找到网页控件")
                    return self.perform(client, page, action, self.target(node))
                return self.perform(client, page, action)
            return self.inspect(client, page, action.get("maxNodes", 160), selector)
        finally:
            client.detach()

    @staticmethod
    def unique(nodes):
        if len(nodes) > 1:
            raise ValueError("网页控件条件匹配多项，请缩小范围")
        return next(iter(nodes), None)

    def query(self, client, selector, timeout=5000):
        deadline = time.monotonic() + timeout / 1000

        def send(method, params):
            remaining = int((deadline - time.monotonic()) * 1000)
            if remaining <= 0:
                raise TimeoutError("网页控件查询超时")
            return client.send(method, params, timeout=remaining)

        root = send("DOM.getDocument", {"depth": 0})["root"]

        def query_at(root_params, match):
            params = dict(root_params)
            for key, cdp_key in (("name", "accessibleName"), ("role", "role")):
                if key in match:
                    params[cdp_key] = match[key]
            nodes = send("Accessibility.queryAXTree", params)["nodes"]
            return [node for node in nodes if not node.get("ignored") and all(
                ax_value(node, key) == match[key] for key in ("name", "role") if key in match)]

        root_params = {"nodeId": root["nodeId"]}
        if "within" in selector:
            scope = self.unique(query_at(root_params, selector["within"]))
            if scope is None:
                return []
            if not scope.get("backendDOMNodeId"):
                raise ValueError("网页范围没有对应的 DOM 节点")
            root_params = {"backendNodeId": scope["backendDOMNodeId"]}
        return query_at(root_params, selector)

    @staticmethod
    def properties(node):
        return {item["name"]: item["value"].get("value") for item in node.get("properties", [])}

    def target(self, node):
        role, name = ax_value(node, "role"), ax_value(node, "name")
        properties = self.properties(node)
        backend_id = node.get("backendDOMNodeId")
        operations = []
        if backend_id and not properties.get("disabled") and role not in ("RootWebArea", "StaticText", "InlineTextBox"):
            operations = ["scroll_into_view", *WEB_OPERATIONS.get(role, [])]
            if properties.get("focusable"):
                operations.append("focus")
        return backend_id, role, name, operations

    def wait_for(self, client, selector, action):
        deadline = time.monotonic() + action.get("timeoutMs", 5000) / 1000
        state = action.get("state", "present")
        while (remaining := deadline - time.monotonic()) > 0:
            nodes = self.query(client, selector, timeout=max(1, int(remaining * 1000)))
            if "expectedCount" not in action:
                self.unique(nodes)
            count = len(nodes) if state == "present" else sum(not self.properties(node).get("disabled") for node in nodes)
            if count == action.get("expectedCount", 1) and time.monotonic() < deadline:
                return {"ok": True, "source": "browser_ax", "state": state, "matchedCount": count}
            time.sleep(min(.1, max(0, deadline - time.monotonic())))
        raise TimeoutError("等待网页控件状态超时")

    def inspect(self, client, page, max_nodes, selector=None):
        self.snapshot.clear()
        self.snapshot_page = page
        raw_nodes = (self.query(client, selector) if selector is not None
                     else client.send("Accessibility.getFullAXTree", timeout=6_000)["nodes"])
        entries = {node["nodeId"]: node for node in raw_nodes}
        visible = [node for node in raw_nodes if not node.get("ignored")]
        nodes = visible[:max_nodes]
        prefix = f"web:{uuid.uuid4().hex}"
        ids = {node["nodeId"]: f"{prefix}:{index}" for index, node in enumerate(nodes)}
        result = []
        for node in nodes:
            node_id = ids[node["nodeId"]]
            parent = node.get("parentId")
            while parent is not None and parent not in ids:
                parent = entries.get(parent, {}).get("parentId")
            backend_id, role, name, operations = self.target(node)
            properties = self.properties(node)
            if operations:
                self.snapshot[node_id] = (backend_id, role, name, operations)
            result.append({"elementId": node_id, "parentId": ids.get(parent), "role": role, "name": name[:240],
                           "enabled": not properties.get("disabled"), "focused": bool(properties.get("focused")),
                           "operations": operations,
                           **{key: properties[key] for key in ("checked", "selected", "expanded") if key in properties}})
        return {"source": "browser_ax", "url": page.url, "available": bool(result), "nodes": result,
                "truncated": len(visible) > max_nodes}

    def perform(self, client, page, action, target=None):
        if target is None:
            target = self.snapshot.get(action["elementId"])
            self.snapshot.clear()
            if page != self.snapshot_page or target is None:
                raise ValueError("网页控件已过期，请重新 browser_inspect")
        backend_id, role, name, operations = target
        operation = action["operation"]
        if operation not in operations:
            raise ValueError("该网页控件不支持此操作")
        params = {"backendNodeId": backend_id}
        current = client.send("Accessibility.getPartialAXTree", {**params, "fetchRelatives": False}, timeout=4_000)["nodes"]
        if (not current or current[0].get("backendDOMNodeId") != backend_id or current[0].get("ignored")
                or ax_value(current[0], "role") != role or ax_value(current[0], "name") != name):
            raise ValueError("网页控件已变化，请重新 browser_inspect")
        self.highlight(page, backend_id)
        object_id = client.send("DOM.resolveNode", params, timeout=4_000)["object"]["objectId"]
        self.dispatch_started = True
        response = client.send("Runtime.callFunctionOn", {
            "objectId": object_id, "functionDeclaration": PERFORM, "userGesture": True,
            "arguments": [{"value": operation}, {"value": action.get("text", "")}], "returnByValue": True,
        }, timeout=5_000)
        if response.get("exceptionDetails"):
            raise OSError("浏览器控件操作失败，请重新读取网页状态")
        error = response["result"].get("value")
        if error:
            raise OSError(error)
        return {"ok": True, "source": "browser_ax", "operation": operation}


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(json.dumps({"error": "浏览器操作需要安装 Playwright，见 SKILL.md"}), flush=True)
        return
    with sync_playwright() as playwright:
        browser = ChromiumAccessibility(playwright.chromium)
        try:
            for line in sys.stdin:
                browser.dispatch_started = False
                try:
                    result = browser.run(json.loads(line))
                except Exception as error:
                    result = {"error": str(error)[:500], "dispatchStarted": browser.dispatch_started}
                print(json.dumps(result, ensure_ascii=False), flush=True)
        finally:
            if browser.browser:
                browser.browser.close()


if __name__ == "__main__":
    main()
