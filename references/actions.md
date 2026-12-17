# 电脑动作和快捷键

CLI 的 actions 命令从标准输入读取动作对象数组，例如 [{"action":"click","x":100,"y":200},{"action":"screenshot"}]。每批 1 至 32 条，按顺序执行。调用前校验整批；某一步执行失败时停止后续动作，返回已完成结果、失败位置和错误。操作可以被停止信号中断。动作对象只允许下列参数，不要添加其他字段：

复杂批次（含 Windows 路径、引号或中文）用 Python 生成 `_batch.json`，由 `json.dumps` 处理转义。`ensure_ascii=True` 也能兼容 Windows PowerShell 5.1 的管道编码。示例在 Skill 根目录运行：

```powershell
python -c "import json; from pathlib import Path; Path('_batch.json').write_text(json.dumps([{'action':'command','shell':'powershell','command':'Get-Location','cwd':r'C:\Users\Public'}], ensure_ascii=True), encoding='utf-8')"
python .\scripts\computer_use.py start
Get-Content -Raw -Encoding UTF8 -LiteralPath .\_batch.json | python .\scripts\computer_use.py actions
python .\scripts\computer_use.py finish
```

输入按 UTF-8 读取，允许 BOM，输出为 UTF-8 JSON。调用方应先解析 JSON 再显示字段值。`finish`、`stop`、`status` 和 `start` 均为独立 CLI 子命令。

也可传入 {"actions":[{"action":"click","imageId":"截图返回的标识","x":100,"y":200,"imageSize":[960,540]}],"captureAfter":true}；末尾自动追加当前窗口截图（计入 32 条上限），完成时一次返回结果、完成消息和图片路径。若末尾已包含截图，不重复截图。失败或停止时不追加截图。截图的 left、top、width、height 是屏幕物理范围，imageWidth、imageHeight 是返回图片的尺寸；全屏图片最长边最多 1280 像素，区域和窗口截图保留原尺寸。带 imageId 的鼠标坐标相对于返回图片，省略 imageSize 时按 imageWidth、imageHeight 自动换算；若宿主进一步缩放图片且你用显示像素定位，再传显示宽高 imageSize。拖动起点和终点都使用同一张图片的坐标；仅最近一张截图可用。imageId 只能避免使用更早的截图，无法自动发现画面变化，界面变化后仍需重新截图。缩小后看不清文字或目标时，应截取相应屏幕区域或窗口查看原尺寸，不得猜测。
1. 鼠标移动：{"action":"move","x":整数,"y":整数}。默认平滑移动独立的 AI 指针，系统鼠标位置不受影响。使用系统鼠标时可触发依赖真实悬停的交互。
   对右键“新建”等悬停展开的子菜单，按[悬停子菜单](#悬停子菜单)移动真实鼠标、等待展开并确认新位置。
2. 鼠标点击：{"action":"click","x":整数,"y":整数,"button":"left|right|middle","count":1或2}。默认左键单击，移动 AI 指针后，使用 UIA 激活、切换或选中坐标处的前台控件。右键、中键、双击需要系统鼠标。控件无法通过 UIA 操作时返回失败。

   **点击坐标语义由 `imageId` 决定。**

   | 参数 | `x`、`y` 的坐标系 |
   | --- | --- |
   | 传入 `imageId` | **截图内相对坐标**，截图左上角为 `(0,0)`。执行器会应用截图缩放比例和屏幕偏移。直接填写图内读到的位置。 |
   | 省略 `imageId` | **虚拟桌面的全局物理像素坐标**。多屏环境可能有负坐标。 |

   例如截图左上角在桌面 `(600,250)`，返回图与原始区域等大，目标在图内 `(120,40)`。传 `imageId` 时填 `x:120,y:40`，省略 `imageId` 时填 `x:720,y:290`。宿主缩放图片后若按显示像素读坐标，附上实际显示宽高 `imageSize`。普通系统鼠标点击使用已查看截图的 `imageId`。信任点击规则见下文。
3. 鼠标拖动：{"action":"drag","x":起点X,"y":起点Y,"endX":终点X,"endY":终点Y,"button":"left|right|middle"}。button 可省略，默认 left。先移动到起点，按住按键并平滑移动到终点后释放。
4. 滚动：{"action":"scroll","x":整数,"y":整数,"amount":非零整数}。先移动到指定位置；amount 正数向上、负数向下，范围 -10000 至 10000。Windows 滚轮 delta 的 120 约为一格，常用绝对值 120、360、720，分别约为 1、3、6 格；例如 -360 为向下约 3 格。实际滚动距离取决于系统设置和应用，不要用 3 表示 3 格。
5. 键盘：{"action":"key","keys":["CTRL","A"],"state":"press|down|up"}。keys 为 1 至 8 个不重复按键，state 可省略，默认 press；press 按顺序按下并逆序释放，down 按住，up 只能释放本任务已按下的键。支持 A-Z、0-9、F1-F24、BACKSPACE、TAB、ENTER、SHIFT、CTRL、ALT、ESC、SPACE、PAGEUP、PAGEDOWN、END、HOME、LEFT、UP、RIGHT、DOWN、INSERT、DELETE、WIN；不支持的键不要使用。每批结束会自动释放仍按住的键，需按住 Shift 跨多个动作时应放在同一批。
   直接输入文本用 `{"action":"key","text":"C:\\Users\\Public\\测试.txt"}`。目标输入框先取得焦点。此方式用 Windows Unicode 键盘事件发送字符，适合粘贴被拦截的文件名或搜索框。`text` 支持 1 至 10000 个字符的单行文本，不能与 `keys` 或 `state` 同时传入。多行内容需要整体替换且控件支持 `set_value` 时，可用 UIA 一次写入。Word 等正文编辑器可以在确认焦点后用 `clipboard_write` 写入全文，再用 `Ctrl+V` 粘贴并确认结果。粘贴受阻时，可逐行用 `key.text` 和 `ENTER` 输入。
6. 等待：{"action":"wait","milliseconds":整数}，范围 0 至 30000 毫秒。
7. 截图：输出 JPEG（质量 85），全屏截图会缩小，窗口和区域截图保持尺寸；小字可能有压缩失真。{"action":"screenshot","scope":"window"} 优先截当前前台窗口；桌面或无普通前台窗口时截鼠标所在屏幕。结果的 scope 表示实际范围。{"action":"screenshot"} 截取全部屏幕，返回 monitors 列表（id 从 1 开始、主屏为 1）；{"action":"screenshot","monitor":2} 截取第 2 块屏幕；{"action":"screenshot","monitor":2,"region":[x,y,width,height]} 截取第 2 块屏幕内的区域，x、y 相对该屏幕左上角。省略 monitor 时 region 使用虚拟桌面全局坐标。无 imageId 的鼠标动作使用全局物理坐标；有 imageId 时由执行器换算。区域必须在对应范围内，裁剪区域最多 4000 万像素。窗口截图可能不含窗口外的弹出菜单，必要时改截目标屏幕。显示器布局变化后重新截图获取编号。
   `scope:"window"` 使用 `GetForegroundWindow` 取得的窗口矩形裁剪桌面画面。独立前台文件对话框使用自身矩形。结果的 `window.title` 和 `window.rect` 标明取景对象，顶层 `left`、`top`、`width`、`height` 是实际裁剪范围。截取期间前台窗口或矩形变化时会报错。若自绘弹层仍由主窗口持有前台焦点，或所需内容超出窗口矩形，先截目标显示器确认范围，再用 `region` 截取对话框局部。
   AI 指针位于截取范围内时，截图以红色空心圆标记它的位置。`pointer` 是圆心在返回图片中的坐标。灰度截图中标记随图片转为灰度。
   可选 `"grayscale":true` 输出灰度 JPEG，省略或设为 false 时保持彩色；启动时可用 `start --grayscale`，批次自动截图可用 `"captureAfter":true,"captureAfterGrayscale":true`。结果中 `grayscale` 表示实际模式。灰度可能减小体积，但会丢失颜色信息；当颜色有意义时应使用彩色。与 `grid:true` 同时使用时参考线为灰色，位置和尺寸不变。
   可选 `"grid":true` 添加紫红色参考线：以截图图片左上角为 (0,0)，从左到右第 1、2、3 条竖线分别是 x=100、200、300，从上到下横线分别是 y=100、200、300；编码前线宽 1 个返回图片像素，JPEG 有损压缩可能使线边缘出现失真。先按网格数出目标所在百像素区间，再估计该格内偏移；例如竖线 200 后约一半、横线 100 后约一半是图片坐标 (250,150)。点击时传该图的 imageId 与 x、y，不要加上屏幕偏移，也不要再传 imageSize。即使宿主进一步缩放显示，线仍代表返回图片的 100 像素；若使用显示像素而非按网格推算的返回图片坐标，则应传 imageSize 让执行器缩放换算。`start --grid` 可以给启动截图加参考线；批次使用 `"captureAfter":true,"captureAfterGrid":true` 可给自动截图加参考线。省略参数则无参考线。线只画在返回的截图上，不改变桌面和坐标。
8. 剪贴板：`{"action":"clipboard_write","text":"内容"}` 写入最多 100000 个字符，不能含 NUL。确认焦点后用 `Ctrl+V` 粘贴。粘贴被输入法拦截时，按下方流程处理。
9. 命令：`{"action":"command","shell":"powershell","command":"命令","cwd":"工作目录","timeoutMs":60000}`。`shell` 可选 `cmd` 或 `powershell`，省略时为 `cmd`。涉及中文路径和复杂引号时推荐直接选 `powershell`，在 `command` 中写原始 PowerShell 脚本，例如 `Get-Content -LiteralPath 'C:\Users\Public\测试.txt'`，由 JSON 序列化处理反斜杠。`cwd` 和 `timeoutMs` 可省略，默认为当前目录和 60000 毫秒，超时范围 1 至 3600000 毫秒。返回退出码、标准输出和错误输出，各最多保留约 32 KB。PowerShell 命令通道按 UTF-8 传输，旧命令输出可按系统代码页解码。

   `command` 适合运行能结束的命令，它的子进程受任务清理控制。`cmd` 的 `start` 可能超时，长期运行的 GUI 用宿主 PowerShell 单独执行 `Start-Process -FilePath '完整路径'`，再回到 Skill 观察窗口。先解析 CLI 的 JSON 取出 `stdout`。如果 `stdout` 本身是 `ConvertTo-Json` 生成的 JSON，再解析这层，`\u0027` 会还原成 `'`。生成批次时把原始命令放进动作对象，由 JSON 序列化统一处理转义。

Windows 常用快捷键：通过 {"action":"key","keys":[...]} 发送，按键名按以下顺序填写；默认 press。快捷键实际作用取决于当前窗口及焦点。
- ["WIN","D"]：显示桌面或恢复之前的窗口；这是切换操作。
- ["WIN","E"]：打开文件资源管理器；["WIN","R"]：打开运行窗口。
- ["ALT","TAB"]：切换窗口；["ALT","F4"]：关闭当前窗口；["CTRL","SHIFT","ESC"]：打开任务管理器。
- ["CTRL","C"]、["CTRL","X"]、["CTRL","V"]：复制、剪切、粘贴；["CTRL","A"]：全选。
- ["CTRL","Z"]：撤销；["CTRL","Y"]：重做；["CTRL","S"]：保存；["CTRL","SHIFT","S"]：在支持的应用中另存为。
- ["CTRL","F"]：查找；["CTRL","N"]：新建；["CTRL","O"]：打开；["CTRL","P"]：打印。
- ["CTRL","T"]、["CTRL","W"]、["CTRL","TAB"]：在支持的应用中打开、关闭或切换标签页。
- ["F2"]：重命名选中项；["DELETE"]：删除选中项；["ENTER"]：确认或打开；["ESC"]：取消或关闭当前弹出界面。
- ["HOME"]、["END"]：移动到行首或行尾；["CTRL","HOME"]、["CTRL","END"]：移动到内容开头或末尾；["SHIFT","LEFT"]、["SHIFT","RIGHT"]：按方向扩展选区；["CTRL","SHIFT","LEFT"]、["CTRL","SHIFT","RIGHT"]：按词扩展选区。

坐标均为虚拟桌面的实际像素，支持多屏负坐标，必须落在实际桌面范围内。需选中文本时可使用拖动或键盘快捷键。启动默认读取当前窗口的无障碍树。使用 `start --grid` 或 `start --grayscale` 时直接返回主屏幕截图。

## 无障碍树

- `{"action":"inspect"}` 读取前台 Windows 窗口的 UI Automation 树。`{"action":"browser_open","url":"https://example.com"}` 在独立的 Chrome 会话打开页面并返回网页无障碍树，可指定 `"browser":"msedge"` 使用 Edge。`{"action":"browser_inspect"}` 用 CDP 重新读取该会话中最近打开的标签页顶层文档。独立会话使用临时浏览器环境，退出 Skill 时关闭。
- 三种读取动作都支持 `maxNodes`，默认 160，范围 1 至 500。返回 `source`、`available`、`truncated` 和 `nodes`。节点用 `elementId` 和 `parentId` 表示层级，并提供 `role`、`name`、`enabled`、`focused` 和 `operations`。`truncated:true` 时可提高 `maxNodes`，再根据实际覆盖情况选择是否截图。
- `{"action":"ui_action","elementId":"返回的控件 ID","operation":"invoke"}` 执行控件提供的操作，例如激活、聚焦、选中、切换、展开或滚动到可见位置。`set_value` 需要 `text`，允许空字符串。浏览器的原生下拉框用 `set_value` 按选项值选择。应用缺少对应操作时，确认目标后使用截图和输入动作。
- 控件 ID 随观察更新或操作失效。执行时会重新核对目标，旧标识或界面变化会返回失败。`ui_action` 返回成功表示控件动作已执行，业务结果可用 `wait_for`、`inspect` 或 `browser_inspect` 确认。若动作报错且可能已产生效果，先重新观察，再决定是否重试。

### 独立 AI 指针

- Windows 桌面上，红圈和 `AI` 标签随独立指针移动。执行 UIA 动作时，指针标在当前可见目标控件的中心。提示层不接收鼠标点击。受控浏览器通过 CDP 在网页上高亮目标控件。
- `move`、`click`、`drag`、`scroll` 可选 `"sharedMouse":true`，用于明确要求使用系统鼠标的场景。坐标拖动、滚轮及真实悬停依赖该模式。默认模式通过 UIA 或 CDP 执行对应的控件动作，坐标手势无法执行时直接报错。

### 自绘窗口和坐标降级

- 企业微信等自绘或 Qt 应用可能只提供一个 `Window` 和几个无名称的 `Pane`。`inspect` 返回 `available:false`，或观察到目标区域只有这类占位节点时，先截目标所在显示器。用户授权使用系统鼠标后，用最新截图的 `imageId`、图内坐标和 `sharedMouse:true` 操作。
- 默认坐标点击限于前台窗口内的 UIA 控件。出现 `The point is outside the current foreground window` 时，先核对当前前台窗口和目标的可见性。普通 `sharedMouse:true` 会实点坐标处可接收输入的顶层窗口。首次操作或布局未知时，先查看截图，再在下一次调用点击。截图后焦点、弹窗、窗口位置或遮挡变化时重新确认。
- 首次点进自绘输入框、刚切换窗口或存在遮挡时，先单独点击，再用 UIA 的 `focused` 或截图中可见的光标和控件状态确认焦点。确认后再粘贴、键入或发送。

### 多屏坐标

1. 从截图返回的 `monitors` 找到目标屏幕，执行 `{"action":"screenshot","monitor":3}`。查看截图后，在后续动作上传该图的 `imageId` 和图内相对坐标。
2. 例如第三屏物理原点是 `(1920,0)`、物理尺寸是 `1920×1080`，返回图是 `1280×720`。同一个点带 `imageId` 时传 `(400,300)`，省略 `imageId` 时传全局物理坐标 `(2520,450)`。具体数值以本次截图几何为准。
3. 已验证的桌面布局可以在 `trust:true` 批次里用逐动作 `assertBefore` 和全局物理坐标点击。省略 `imageId` 时，桌面按目标点所在屏幕内部取景，普通窗口仍按窗口区域取景。若范围校验拒绝，核对报错中的实际矩形和坐标系。

### 悬停子菜单

1. 用当前截图的 `imageId` 和 `sharedMouse:true` 把鼠标移到父项，等待子菜单展开。无障碍树能读到子项时用 `wait_for`。自绘菜单可短暂等待后重新截图确认，等待时间按实际界面调整。
2. 依据新观察定位子项。需要真实鼠标时，先沿父项与子菜单相接处横向进入，再在子菜单内纵向移动到目标。按菜单实际展开方向走。
3. 已验证布局可批量执行「移动 → 等待 → 截图 → 用 `@last` 点击」。布局未知时，先返回展开后的截图，再按新图定位。真实鼠标移动可能改变界面，旧的批内截图引用随之失效。

### 目标窗口被遮挡

1. 激活失败时，截取目标所在显示器，确认哪一个窗口覆盖目标。多屏时用全屏截图的 `monitors` 确认显示器编号，再截对应 `monitor`。
2. 用 `inspect` 确认前台窗口正是已识别的遮挡窗口，找到它的「最小化」按钮，通过 `ui_action` 的 `invoke` 操作。若树不提供此按钮，用户授权使用系统鼠标时，可在最新截图中定位并点击遮挡窗口可见的最小化按钮。
3. 再用 `inspect` 或新截图核对目标已露出且是预期窗口。若仍有遮挡，逐个确认并处置。确认输入焦点后再输入内容。

### 输入法拦截粘贴

1. 确认文件选择对话框仍在前台，文件名输入框已聚焦。控件支持 UIA `set_value` 时优先用它。粘贴后内容未变化时，可改用 `key` 的 `text` 输入单行文本。
2. 微软拼音已弹出候选时，先按一次 `Esc` 取消候选，再确认对话框和输入焦点仍在。只有确认当前处于中文模式且设置支持 `Shift` 切换时，才按一次 `Shift` 并确认已显示英文模式。没有候选时跳过 `Esc`，已是英文时跳过 `Shift`。
3. 焦点确认后再试 `Ctrl+V`。`Ctrl+V` 和 `Shift+Insert` 都可能被中文模式拦截。换输入方式前检查是否已填入部分内容，确认完整文件名后再按 `Enter`。

### 定向查询与批内等待

- `browser_open` 和 `browser_inspect` 可传 `selector`，直接通过 CDP 查询。`name` 和 `role` 至少填一项，按完整值匹配。可用 `within` 指定必须唯一的范围，例如 `{"role":"button","name":"保存","within":{"role":"region","name":"账户设置"}}`。定向结果保留匹配节点之间的父子关系，未返回的父节点用 `parentId: null` 表示。
- 已知目标时，`ui_action` 可传 `source` 和 `selector`。`source` 为 `browser_ax` 或 `uia`，该用法不传 `elementId`。Windows 条件可用 `name`、`role`（如 `Button`、`Edit`、`Text`）、`automationId`，也可加 `window` 限定前台窗口标题。操作执行时按当前状态重新定位，目标必须唯一且启用。
- `wait_for` 使用同样的 `source` 和 `selector`。`state` 默认为 `present`，也可用 `enabled`。`timeoutMs` 默认为 5000，可设为 100 至 30000。默认等待唯一匹配，发现多个匹配即报错。验证列表或对话时可传 `expectedCount` 等待精确数量，含 `0`。返回 `matchedCount`。Windows 等待时前台切换会中止。
- 等候新窗口时用 `{"action":"wait_for","field":"foreground.title","equals":"另存为","timeoutMs":5000}`。窗口切换满足标题条件后立即继续。文字和框架状态优先用 `wait_for` 或小范围 `inspect` 核对。
- `wait_for` 成功后，下一次截图（包括 `region`）最早在条件命中 275 毫秒后重新抓取桌面，中间步骤耗时会计入。慢速界面优先等到可操作控件出现，也可用 `screenshot.settleMs` 增加截图前的等待，范围 0 至 2000 毫秒。批末差分也遵守最近一次等待的稳定时间。
- 某步失败时，CLI 保留已完成步骤的 `results`、失败的 `nextIndex` 和 `error`，并返回退出码 1。失败步骤和后续动作不会自动重试。

```json
[
  {"action":"ui_action","source":"browser_ax","selector":{"role":"textbox","name":"昵称"},"operation":"set_value","text":"Hello"},
  {"action":"wait_for","source":"browser_ax","selector":{"role":"button","name":"保存"},"state":"enabled"},
  {"action":"ui_action","source":"browser_ax","selector":{"role":"button","name":"保存"},"operation":"invoke"},
  {"action":"wait_for","source":"browser_ax","selector":{"role":"StaticText","name":"保存成功"}}
]
```

## 结构化批次

数组简写仍可使用。推荐用对象同时提交操作和验证条件。

- `watch` 每批前后各读一次，仅返回变化。`asserts` 的 `phase` 为 `before` 或 `after`，默认 `after`。均最多 16 项。`key` 是回传名称，`field` 缺省时使用 `key`。可读字段有 `foreground.title`（别名 `window.title`）、`focus.role`、`focus.name`、`focus.automationId`、`control.text`。`control.text` 需要精确 `selector`，可选 `source` 为 `uia` 或 `browser_ax`，默认 `uia`。只读取唯一匹配的非密码控件，文本最多 240 字符。未取得值时返回 `null`，字符串断言会失败。
- 每批都返回 `env.foreground` 和 `env.focus`。`rect` 使用虚拟桌面物理坐标 `{left,top,width,height}`。无法取到焦点时为 `null`，可通过 `uiaError` 或 `browserError` 了解原因。
- `effect` 可给 `click`、`drag`、`scroll`、`key`、`ui_action`、`browser_open` 或 `command` 标注 `opens_window` 或 `irreversible`。执行器能识别 `browser_open`、常见打开快捷键、`Ctrl+S` 和直接调用名称为发送/删除/保存（含英文同名）的 UIA/CDP 按钮。坐标、标记不完整的控件和通用按键的业务用途由调用方标注。
- 不可逆动作必须有目标上下文断言。动作内 `assertBefore` 必须是数组，只有一项时也写成 `"assertBefore":[{"key":"foreground.title","equals":"预期窗口标题"}]`。也可使用批前 `asserts`，执行器会在动作之前再次校验。选择真正区分此次目标的标题、焦点名称或控件文本。断言失败后返回 `assert_failed`，保留之前已完成的步骤。批后断言失败时 `nextIndex` 等于动作总数，表明动作已执行，后置条件未通过。
- 普通系统鼠标点击使用已查看的最新截图。已验证的流程可使用下方信任点击规则。执行器使用批内首个视觉动作前的画面作为基线，和批后画面比对。若动作切换了前台窗口但没有基线，返回新窗口附近的小图。若同批的两个关键状态可能相互覆盖，按视觉确认点拆批。
- `diffShot` 可传 `{ "region": [x,y,width,height], "onKeys": true }`。`region` 用全局物理坐标。`onKeys` 为可选，启用后对普通键盘操作也检查像素差。默认 `Enter` 会检查像素差。设置 `trust:true` 后，普通动作只看返回和断言，仍保留必须的视觉确认。差分最多返回 2 块 JPEG，过滤窄小变化，并使用不含 AI 红圈的原始画面。必须确认的动作无明显差分时返回一张局部图。`diffShot.required:true` 表示调用方须查看图再确认效果，采集失败时状态为 `visual_unconfirmed`。
- `perAction` 按尝试顺序记录 `index`、`action`、`ok`、`elapsedMs` 及失败时的 `error`。`failed`、`assert_failed` 或 `visual_unconfirmed` 会尽量附 `diagnostic`，含目标点或焦点附近最多 3 个节点和局部截图。普通成功批次的 `diffShot` 和 `diagnostic` 均为 `null`。显式 `screenshot` / `captureAfter` 仍可获取常规截图。`results[*].result` 保留各动作原有结构。

### 派发与重试

- `perAction[*].dispatchStatus` 记录派发情况。`not_sent` 表示没有向目标发出动作，纯观察步骤也使用该值。`possibly_sent` 表示动作可能已发出或只发出了部分输入，例如组合键中途失败、辅助进程在请求交付后断开。`sent` 表示执行器已成功派发，应用实际效果仍以验收条件或观察结果为准。
- 顶层 `dispatchStatus` 汇总整个批次，优先级为 `possibly_sent`、`sent`、`not_sent`。即使失败步骤未派发，前面也可能已成功派发。批后断言或视觉确认失败时，结合 `results` 和 `perAction` 判断已执行的步骤。`nextIndex` 只标记中断位置。
- 失败批次和失败步骤的 `retry` 是续跑建议。`reobserve` 表示先读目标状态，再决定要执行哪些步骤。`retry` 表示未派发，处理报错原因后可重新提交相应步骤。`never` 表示已停止或拒绝，结束当前执行。CLI 提交请求后若丢失响应，返回 `code:"BATCH_RESPONSE_LOST"`。执行器异常退出时返回 `code:"BATCH_EXECUTOR_FAILED"`。这两种情况下的位置未知，返回 `dispatchStatus:"possibly_sent"` 和 `retry:"reobserve"`。
- 同一会话一次执行一个批次。已有批次在执行时，新请求返回 `status:"busy"`、`code:"BATCH_BUSY"`、`dispatchStatus:"not_sent"`、`retry:"retry"` 和退出码 1。它不会排队、消耗步骤额度或停止首批。等首批返回后按最新状态决定是否重提。

### 批内截图引用与信任点击

- 传 `"imageId":"@last"` 引用本批最近一次可用截图，或传 `"imageId":"@shot:2"` 指定动作索引 `2` 的截图。索引从 `0` 开始，数的是整个 `actions` 数组。仅能引用当前动作之前的截图。新截图替代旧截图，可能改动界面的动作会使批内引用作废。若之后还要点坐标，先在同批安排下一张截图。两种引用都使用图内相对坐标，适用于 `move`、`click`、`drag`、`scroll`。
- `sharedMouse:true` 的 `click` 使用批内截图引用、使用省略图片的 `imageId`、省略 `imageId` 或传 `allowPopup:true` 时，必须同时传批次的 `trust:true` 和该动作的 `assertBefore`。至少断言一项有意义的目标上下文，如具体窗口标题、焦点名称或会话控件文本。省略 `imageId` 时填全局物理坐标，按[多屏坐标](#多屏坐标)取景。前台窗口、窗口矩形、坐标命中的窗口或实际鼠标位置不符时，点击会中止。不可逆操作还须按业务场景核实实际目标，例如核实收件人后再发送。
- 信任点击可命中已核实前台窗口所拥有的同进程弹层，包括多级子弹层。若应用创建了独立的同进程弹出窗口或工具窗口，可在 `click` 上传 `allowPopup:true`。其他进程的弹层仍会被拒绝。弹层超出前台窗口矩形时，用含弹层的 `region` 或显示器截图作为坐标来源。
- `trust:true` 下，仅供后续动作引用的截图默认返回 `imageId`、几何信息和 `imageOmitted:true`，省略 `imagePath` 和图片内容。只要它仍是最近一次截图，且窗口和布局仍符合预期，下一批可以传实际 `imageId` 继续使用。若要查看截图，可传 `returnImage:true`。成功批次查看 `asserts` 和批末 `diffShot`，失败查看 `diagnostic`。布局未知、目标坐标无法确认，或前置断言失败时，应先观察再决定如何继续。

已验证布局的示例。图内 `(180,360)` 对应示例窗口的文件名框，实际使用时应从已验证布局取得坐标。

```json
{
  "trust":true,
  "actions":[
    {"action":"wait_for","field":"foreground.title","equals":"选择文件"},
    {"action":"screenshot","scope":"window"},
    {"action":"click","sharedMouse":true,"imageId":"@shot:1","x":180,"y":360,
     "assertBefore":[{"key":"foreground.title","equals":"选择文件"}]},
    {"action":"key","text":"C:\\Users\\Public\\测试.txt"}
  ],
  "asserts":[{"key":"foreground.title","equals":"选择文件"}]
}
```

### 参数错误格式

动作 Schema 的未知字段和缺失字段会指出动作索引、类型和参数名。索引从 `0` 开始。例如在 `inspect` 上传了旧参数 `source`，会返回 `actions[0] (inspect)：不支持参数 source。Windows 无障碍树直接用 inspect，可传 maxNodes，网页用 browser_inspect`。

### 请求示例

```json
{
  "trust": true,
  "actions": [
    {"action":"key","keys":["CTRL","S"],"effect":"opens_window"},
    {"action":"wait_for","field":"foreground.title","equals":"另存为","timeoutMs":5000}
  ],
  "watch": [{"key":"window.title"}],
  "asserts": [
    {"key":"foreground.title","phase":"before","equals":"测试.txt - Notepad"},
    {"key":"foreground.title","equals":"另存为"}
  ],
  "diffShot": {"region":[0,0,1280,900]}
}
```

### 完整返回示例

```json
{
  "status": "completed",
  "message": "操作批次已完成",
  "results": [
    {"index":0,"result":{"ok":true}},
    {"index":1,"result":{"ok":true,"source":"window","title":"另存为"}}
  ],
  "nextIndex": 2,
  "dispatchStatus": "sent",
  "env": {
    "foreground": {
      "title":"另存为",
      "rect":{"left":360,"top":220,"width":780,"height":530}
    },
    "focus":{"role":"Edit","name":"文件名","automationId":"1001"}
  },
  "watch": [{"key":"window.title","before":"测试.txt - Notepad","after":"另存为"}],
  "asserts": [
    {"key":"foreground.title","phase":"before","expected":"测试.txt - Notepad","actual":"测试.txt - Notepad","ok":true},
    {"key":"foreground.title","phase":"before","index":0,"expected":"测试.txt - Notepad","actual":"测试.txt - Notepad","ok":true},
    {"key":"foreground.title","phase":"after","expected":"另存为","actual":"另存为","ok":true}
  ],
  "perAction": [
    {"index":0,"action":"key","ok":true,"elapsedMs":143.5,"dispatchStatus":"sent"},
    {"index":1,"action":"wait_for","ok":true,"elapsedMs":75.4,"dispatchStatus":"not_sent"}
  ],
  "diffShot": {
    "required":true,"actionIndices":[0],"status":"changed",
    "regions":[{"left":360,"top":220,"width":780,"height":530,"imageWidth":780,"imageHeight":530,
                "mimeType":"image/jpeg","imagePath":"C:/Temp/llm-computer-use/capture-example.jpg"}]
  },
  "diagnostic": null
}
```

失败批次中的可选字段示例。图片路径在会话存续期间有效。差分图和诊断图用于验证，要按坐标点击应取得新的常规截图和 `imageId`。

```json
{
  "status":"assert_failed",
  "error":"动作前置断言未通过",
  "nextIndex":1,
  "dispatchStatus":"not_sent",
  "retry":"reobserve",
  "perAction":[
    {"index":0,"action":"wait_for","ok":true,"elapsedMs":2.8,"dispatchStatus":"not_sent"},
    {"index":1,"action":"ui_action","ok":false,"elapsedMs":6.4,"dispatchStatus":"not_sent",
     "retry":"reobserve","error":"动作前置断言未通过"}
  ],
  "asserts":[{"key":"会话","phase":"before","index":1,"expected":"空谷","actual":"其他会话","ok":false}],
  "diffShot":null,
  "diagnostic":{
    "inspect":{"source":"uia","nodes":[{"role":"Text","name":"其他会话","automationId":"","focused":false}]},
    "screenshot":{"left":400,"top":180,"width":640,"height":420,"imageWidth":640,"imageHeight":420,
                  "mimeType":"image/jpeg","imagePath":"C:/Temp/llm-computer-use/capture-diagnostic.jpg"},
    "errors":[]
  }
}
```
