# 开发与发布

本页面向希望运行源码、修改任务、调整模板或发布版本的贡献者。只想使用 ok-spa 请从[快速开始](getting-started.md)开始。

项目使用 Python 3.12、ok-script 3（`ok-script==3.0.31`）和 PySide6 桌面界面，以 AGPL-3.0-or-later 许可开源。

## 项目结构

| 路径 | 内容 |
| --- | --- |
| `src/config.py` | 应用默认设置、任务注册和触发分支 |
| `src/tasks/` | 一次性任务与常驻触发任务 |
| `src/` | 视觉识别、输入、地产流程、模板分组、更新和诊断等模块 |
| `src/run_coordinator.py` | 运行、焦点暂停与显式停止的协调入口 |
| `src/foreground_session.py` | 咖啡工坊、红藤卡牌与希尔伯特旅馆共用的前台会话生命周期 |
| `src/hotel/` | 希尔伯特旅馆流程的画面识别、战斗驱动、会话适配与引擎 |
| `src/camera_control.py` | 历练与希尔伯特旅馆共用的相对鼠标转向辅助 |
| `src/frame_geometry.py` | 截图画面的客户区裁切、16:9 校验与参考分辨率换算 |
| `src/compat/ok_script/` | ok-script / pyappify 兼容适配器的统一安装入口 |
| `assets/` | 战斗、咖啡工坊、红藤卡牌、活动导航和通用模板资源 |
| `tests/` | 离线单元测试、任务测试及 `images/`、`fixtures/` 样本 |
| `tools/` | 检查脚本和 MCP 调试客户端 |
| `i18n/` | `zh_CN` 与 `en_US` 的 gettext 文案 |
| `docs/` | 中英文文档源文件，由 MkDocs 构建 |
| `.github/workflows/` | 测试、打包、发布和可选上传流程 |

## 架构边界

- 框架优先（强制）：任务与功能优先使用 ok-script 的公共能力（任务生命周期与调度、`TaskExecutor`、任务配置、截图与帧源、OCR、模板匹配、键鼠输入、等待与轮询、停止与焦点处理、通知、i18n 与界面扩展点）及仓库已有公共封装（如 `ForegroundSession`、`src/compat/ok_script`）。不得在仓库内另起一套与框架并行的调度、轮询、输入、识别或配置机制；确需新增框架适配时，先核实公共能力是否足够，在 PR 说明具体版本与缺失接口或行为限制的证据，并把适配收敛到 `src/compat/ok_script` 等既有兼容入口、配契约守卫和回归测试。完整评审要求见仓库根目录的 `CONTRIBUTING.md`。
- 运行协调：`RunCoordinator` 统一持有项目发起的焦点暂停与显式停止决策，`FocusPauseController` 只保留 Qt 定时器适配，停止热键和启动控制器通过同一协调器协作。ok-script 执行器仍是实际暂停、恢复动作的执行者；手动暂停、MCP 独占等外部状态保持权威，焦点恢复不会覆盖它们。`src/compat/ok_script/executor_contract.py` 在接入暂停感知计时（包装 `executor.sleep` / `next_frame`）或执行显式停止（暂停 → 禁用并 `unpause()` 已启用的一次性任务 → 再暂停）前，按 ok-script 3.0.31 校验 `TaskExecutor` / `StartController` / `BaseTask` 所需成员；版本不符或成员缺失时记录清晰错误并安全降级（不安装时钟包装，焦点暂停与显式停止变为空操作），不会半安装或拖垮任务主流程，契约守卫见 `tests/TestRunCoordinator.py::TestExecutorContract`。
- 前台会话：咖啡工坊、红藤卡牌和希尔伯特旅馆的会话共用 `ForegroundSession` 的停止/暂停/焦点检查、抓帧、输入、计时和截图生命周期；玩法适配器只提供退出异常、帧归一化和各自的输入细节。截图画面的客户区裁切、16:9 校验和参考分辨率缩放集中在 `src/frame_geometry.py`。
- 框架兼容：ok-script / pyappify 的私有接口适配统一从 `src/compat/ok_script/__init__.py` 安装。`install(app, rid=..., mode=...)` 负责启动阶段：构造 `OK(config)` 前先无参调用一次，安装配置守卫、采集健康计数与 WGC 探针；拿到 app 后再按 `full` / `minimal` 模式安装其余补丁。启动控制器适配（快速启动、焦点、分辨率检查）不在 `install(app)` 中安装：ok-script 3.0.31 的 `OK(config)` 对象此时还没有 `start_controller`，它属于 `ok.start()` 懒创建的 `App`，因此由 `Globals.__init__` 在 `App` 构造时经`install_start_controller()` 调用 facade 安装。主窗口建好后由 `install_window(window)` 安装窗口级 UI 适配（管理员模式提示、运行开关通知），`RunCoordinator` 拿到执行器与 `ActiveClock` 后显式调用 `attach_executor_clock(executor, clock=...)` 接入暂停感知计时。`main.py` 使用 `full` 模式，`main_debug.py`、`web_main.py` 和 `web_main_debug.py` 使用 `minimal` 模式。主窗口显示后，`Globals.on_show_main_window` 通过 `install_run_controls(owner)` 挂载连接监控、自动启动、焦点暂停的 Qt 定时器和全局停止热键（`Ctrl+Alt+F8`）：ok-script 3.0.31 没有额外的系统级停止热键、可订阅的运行监控事件或运行状态变化信号，因此这些轮询定时器、`RegisterHotKey` 注册与原生事件过滤、以及对 `RunBar` 热键信号的接管集中适配在 `src/compat/ok_script/run_controls_adapter.py`，执行器/运行栏与协调器、通知器之间的关联放在 `src/compat/ok_script/run_registry.py`，不再向框架对象写入 `_run_coordinator`、`_focus_pause_controller`、`_run_toggle_notifier` 等私有属性。安装前先按已安装版本和成员契约检查 `TaskExecutor`、`StartController`、`DeviceManager` 与 `RunBar`，不匹配时记录错误并整组跳过（不注册热键、不启动定时器）；运行开关热键通知的动作由执行器的 `exclusive_owner`/`paused` 与启动控制器的 `starting` 推导，而不是读取 `RunBar._state`。契约守卫与回归测试见 `tests/TestRunControlsAdapter.py`，停止策略与通知回归见 `tests/TestRunCoordinator.py`、`tests/TestRunStateNotify.py`。上游 issue 状态：ok-script 3.0.31 没有这些公共接口，对应需求以本地草稿记录在 `reports/issue_drafts/upstream/u7-run-control-events-and-hotkey.md`（尚未提交，见 `reports/issue_drafts/README.md`）。移除条件：ok-script 提供额外的系统级停止热键、可注入的运行监控事件或运行状态变化信号后，删除对应适配并改用公共 API。所有 installer 登记在 `INSTALLER_REGISTRY`，`tests/TestCompatibilityFacade.py` 据此生成白名单并扫描整个 `src/`，发现 facade 之外直接修改 `ok.*` / `pyappify.*` 或导入 installer 即失败；升级 ok-script 前先检查该入口和守卫测试。
- MCP 任务守卫：`src/mcp_task_guard.py` 在 ok-script 3.0.31 上改写 `TaskExecutor.acquire_exclusive` / `release_exclusive` / `_prepare_task_for_run` 的语义：存在 enabled/running 一次性任务时以 `ExecutorBusyException` 拒绝 MCP 独占（不调用 `task.disable()`），MCP 独占期间暂停触发任务并在释放时清理战斗输入持有，MCP 作业跳过 `interaction.on_run()` 聚焦；对非 MCP 所有者仍委托框架原实现。适配依据：3.0.31 的公共 `acquire_exclusive(owner)` 会直接停用已启用的一次性任务且没有「拒绝」选项，也没有公开的任务队列裁剪、当前作业取消、唤醒执行器或「观察者不切前台」标记接口。安装前 `mcp_task_guard_contract_issues()` 校验版本与 `acquire_exclusive` / `release_exclusive` / `_prepare_task_for_run` / `_wake_executor` / `__init__` 中的 `_exclusive_owner`、`_job_queue`、`current_job`、`lock` 以及 `ExecutorJob.__init__` 的 `future`、`_cancel_requested` 和 `communicate.executor_exclusive`；不匹配时记录错误、返回 `False` 且不安装任何补丁，运行期实例缺少这些字段时记录错误并抛出带字段名的 `RuntimeError` 而不是 `AttributeError`。影响范围仅限 `src/mcp_task_guard.py` 及经 facade 注册的安装点（`INSTALLER_REGISTRY` 的 `install_mcp_task_guard`，只由 `install(app, mode="full")` 调用且幂等），不改变 MCP 协议或面向用户的行为；契约守卫与行为回归见 `tests/TestMcpTaskGuard.py`。上游 issue 状态：ok-script 3.0.31 没有该选项或公开 API，需求以本地草稿 `reports/issue_drafts/upstream/u8-mcp-exclusive-keep-onetime.md` 记录（尚未提交，见 `reports/issue_drafts/README.md`）。移除条件：上游提供「MCP 独占时保留一次性任务 / 拒绝获取」选项、公开作业队列取消与观察者作业标记后，删除该模块的 monkeypatch 并改用公共 API。
- 子会话解释器：源码版经 `tools/run_ok_spa.pyw` 用基础 Python 启动时，`sys.executable` 本身不带项目依赖。`src/child_session_python.py` 让 ok-script 改用项目 `.venv` 的 `pythonw.exe` 拉起子会话代理（自动启动、SYSTEM 计划任务与 UAC 助手都走这一处），子会话里的游戏启动助手也复用同一解析；真实虚拟环境与打包版沿用 ok-script 原有选择。
- 子会话输入护栏：`src/child_session_safety.py` 在启用子会话兼容补丁时安装到子会话代理与宿主交互层。代理通过生成可复现的 `cache/child_session_agent.py` 包装入口加载它，并在 `Agent.handle` 执行每个非释放输入命令前做一次只读探针（窗口、会话、前台、用户按键占用）；拒绝时返回明确错误而不调用原输入处理，宿主 `_call` 遇到这种拒绝会抛出 `ChildSessionInputRefused` 结束当前动作。释放命令与只读命令始终放行，探针不跨调用保存“锁定”状态。它还包装 `agent_server.run`：开启提权、当前进程未提权且代理不是以 `--elevated` 启动时（登录时的 Startup 回退快捷方式），只向 `logs/child_session_agent.log` 写一条说明并返回 0，不再调用上游 `_relaunch_elevated` 在子会话里弹出 Python UAC；由宿主经提权令牌或 SYSTEM 任务带 `--elevated` 启动的代理、已提权进程以及关闭提权选项时仍走上游路径。契约把 `run` 的签名和所需的 `AgentLog`、`protocol`、`win_api` 纳入 `CHILD_SESSION_AGENT_REQUIREMENTS`/`CHILD_SESSION_AGENT_SIGNATURES`，回归见 `tests/TestChildSessionSafety.py::TestAgentElevationFallback`。该补丁同样经过 `ui_patch_guard` 的契约检查，测试见 `tests/TestChildSessionSafety.py`；它是尽力而为的护栏，不是安全边界。
- 子会话代理 DPI：生成的 `cache/child_session_agent.py` 在加载 ok-script 之前调用 `SetProcessDpiAwareness(2)`（失败回退 `SetProcessDPIAware()`），与宿主主程序的进程 DPI 感知保持一致。代理进程未声明 DPI 感知时，缩放桌面上的 `GetClientRect` 返回虚拟化尺寸（如 1920×1080 → 1536×864、1280×720 → 1024×576），会把物理像素的 WGC 帧裁成错误的分辨率并触发分辨率检查失败；回归见 `tests/TestChildSessionSafety.py::TestGeneratedWrapper`。
- 子会话窗口状态：`src/child_session_capture.py` 的 `install_child_session_window()` 在每次 `ChildSessionWindow` 构造时启动守护刷新线程（每 0.5 s 调一次 `info(refresh=True)`）并发布窗口状态快照；Qt 主线程的 `info()` 只读快照，不取 `AgentClient` 锁也不发 RPC，快照超过 5 s 未更新时返回空字典（视为窗口未知，自动暂停）。原因：ok-script 3.0.31 的 `ChildSessionWindow.info()` 在调用线程同步发 `window_info` RPC（1 s TTL）；用户关闭/退出子会话后，残留的代理文件仍指向已失效端口，连接的 `socket.create_connection(timeout=3)` 会阻塞，而且后台代理监控线程还会持有共享的 `AgentClient` 锁，导致每 100 ms 一次的焦点暂停探针反复卡住主线程。显式 `info(refresh=True)` 与后台线程仍走原同步路径。契约见 `CHILD_SESSION_WINDOW_REQUIREMENTS`/`CHILD_SESSION_WINDOW_SIGNATURES`，回归见 `tests/TestChildSessionCapture.py`。移除条件：上游提供非阻塞或可订阅的窗口状态接口。
- 界面补丁自检：任务/设置界面、模板分组工具栏、更新来源/镜像/日志界面、运行栏启动阶段、默认外观与原生 Acrylic、截图隐私遮挡、错误截图保留都由 `src/ui_polish.py`、`src/template_groups_ui.py`、`src/update_source_ui.py`、`src/update_mirror.py`、`src/update_changelog_ui.py`、`src/run_bar_phase.py`、`src/window_material.py`、`src/screenshot_privacy.py`、`src/error_screenshots.py` 在运行时 monkeypatch。每个安装入口都会先经过 `src/ui_patch_guard.py`：只有已安装的 ok-script 版本等于 `SUPPORTED_OK_SCRIPT_VERSION`（`3.0.31`），该功能依赖的上游类、方法和常量全部存在，且带签名契约的被包装函数仍接受要转发的按位置参数时才替换；版本不符、接口缺失或签名不匹配会记录日志并跳过整组补丁，界面回退到 ok-script 原版，不会留下半套补丁。逐模块的补丁清单（上游成员、原因、守卫、上游 issue 状态、移除条件）见[UI 补丁清单与契约守卫](#ui-patch-inventory)。升级 ok-script 时先更新 `requirements.txt` / `pyproject.toml` 的固定版本，再核对 `ui_patch_guard.py` 中的版本与契约，并运行 `tests/TestUiPatchGuard.py`。
- 流程拆分：`TrainingFlow` 对外的流程方法保持不变，内部将历练导航和战斗循环拆成可单独测试的步骤，回归用例覆盖原有分支和输入释放顺序。
- 键位：内置自动化发送的键盘按键统一从 `src/keybindings.key_for(action)` 解析，动作、默认值、白名单和冲突校验都在 `src/keybindings.py`，保存在 `configs/keybindings.json`；「按键设置」页由 `src/keybindings_page.py` 提供。鼠标按键、输入文本以及自动闪避/自动战斗各自的任务设置不走这张表。新增内置按键动作时把它加入 `ACTIONS`，不要在任务里再写字面键名。
- 历练队列：`src/training_queue.py` 的 `QueuePolicy` 冻结倍率、预留、战斗超时与跳过策略，`estimate_queue()` 生成的分项计划只假设前项按计划完成（每场按 30/60 精力估）；运行器把策略与计划快照写入报告，每个条目仍由普通 `TrainingRunner` 执行。不可直达跳过只在尚未入场、未开战、没有未核对领奖时生效，由 `TrainingFlow.dismiss_indirect_to_world()` 只发送返回键并确认世界主界面；其余情况保持停止。
- 希尔伯特旅馆：`src/hotel/vision.py` 只从当前画面读取界面文字、进度与战斗/结算页并给出动作，不发出输入；`src/hotel/adapter.py` 把 `ForegroundSession` 的画面统一为 1920×1080 并在停止时松开按住的键与鼠标左键；`src/hotel/combat.py` 复用 `src/battle_vision.py` 的共享 HUD 模板和 `src/combat_input.py` 的互斥锁，等待简化战斗界面、锁一次目标、按住左键并在化解/闪避提示时短暂松开鼠标或按 Shift；`src/hotel/engine.py` 用有界状态机完成从大世界 HUD 按 F2 打开待办事项、选择希尔伯特旅馆页签、等待每周积分摘要后点击旅馆卡片、在入口按 F 进入，再切换关卡、选择关卡/难度/推荐队伍（关卡来自大厅入口，难度可为跟随当前/最低/最高/最高低一档/固定 I–V；四槽全空时按推荐队伍设置应用推荐项或手动停止，其余情况不修改原阵容）、寻门、前进、开战、战后选卡（按数字键 2 选中间一张，不点击卡面）、按「最终住宿激励」设置领取双倍、单倍或放弃、关闭奖励弹窗、结算页只点「退出」并确认回到大厅，其余页面立即停止并截图。转向复用 `src/camera_control.py`，不再单独实现一套鼠标转动。仅支持简体中文 16:9；目前有离线测试与录屏标注，尚未完成可交互的真机端到端验证。
- 红藤卡牌：`CardGameRunner` 保留会话、OCR 与战役流程，并把状态持久化、商店交易、回合出牌分别委托给 `src/cardgame/store.py`、`shop.py`、`pilot.py`；原有 runner 方法名继续作为兼容入口，便于测试和渐进迁移。经典策略、推演与商店估值位于 `strategy.py`、`rollout.py`、`advise.py`、`market.py`、`planner.py`；v1.0.21 的可选 E_s 出牌与知者商店估值分别位于 `es_play.py`、`es_value.py`。`src/cardgame/decision.py` 是默认策略路由的唯一入口：选择出牌在经典与 E_s 之间二选一；只有显式开启 E_s 且商店轮次为完整的 `1/14` 到 `13/14` 时才采用 E_s 商店估值，`14/14` 及以后或读数不明确均走经典。任务传入显式开关并默认关闭 E_s；新安装默认开启红藤领奖、上限 99，任务配置版本迁移让旧配置保留原领奖开关与上限并只提示一次。`Allow Selling Knowers` 还需通过弹窗名称、说明、退款及知者数量核对才能确认一次出售。E_s、库拉蒂同花与单角色即停均只有离线逻辑测试，尚无真机端到端校准。
- 日常任务：`src/daily_plan.py` 统一保存步骤/执行组元数据及中英文标题、说明，`src/training_options.py` 统一保存历练默认值、选项和范围；面板只负责渲染。自定义内联双语文案的语言选择集中在 `src/ui_text.py`。日常页每秒的定时刷新和任务事件刷新只写入实际变化的控件状态；历练设置重载时，只有分类对应的副本列表变化才清空并重建下拉框，避免空闲刷新导致闪烁或打断正在操作的下拉菜单。
- 诊断日志：`src/diagnostic_log.py` 复用单个轮转文件 handler，并在目标变更、重置和进程退出时关闭；写入失败仍不影响任务执行。

### 依赖分层与模块边界 {#dependency-layering}

`src/` 的模块依赖按「叶子模块（只用标准库、第三方库或 ok-script，不导入 `src.*`）→ 领域识别、输入与流程 → 运行协调 → `src/compat/ok_script` 兼容组合根 → 任务与界面入口」的方向收敛。`tests/TestDependencyLayering.py` 用 `ast` 只读扫描整个 `src/` 并锁住两条规则：模块顶层 import 必须无环；函数内延迟 import 若成环，只能经过组合根 `src.compat.ok_script`（去掉该节点后全图无环）。守卫失败时列出参与环的模块集合，不导入任何 `src` 模块，也不依赖游戏或界面。拆分时如遇到下层模块只为几个常量或纯函数反向导入上层，应把这些共用定义下沉为叶子模块，并在原位置保留重导出（re-export），不要新增反向 import 或绕过守卫。

当前由这条规则支撑的叶子模块：

- `src/click_timing.py`：悬停、按住与点击后的等待时长；`src/foreground_click.py` 与 `src/daily_rewards.py` 共用，前台点击不再为三个常量导入日常奖励面板。
- `src/config_options.py`：游戏启动、自动开始、窗口分辨率与截图隐私的配置项定义；`src/config.py`、`src/quick_launch.py`、`src/auto_start.py`、`src/screenshot_privacy.py` 只引用它，配置项定义不再和整个应用配置绑定。
- `src/cardgame/shared.py`：红藤卡牌的按钮坐标、轮询/等待常量与纯 OCR 判断（`hand_size`、`confident`、`check_action`、`displayed_price` 等）；`src/cardgame/pilot.py`、`src/cardgame/shop.py` 直接依赖它，`src/cardgame/runner.py` 继续重导出原有名称，旧调用方与测试不受影响。
- `src/child_session_log.py`：子会话启动器与兼容适配器共用的懒创建日志器；`src/compat/ok_script/child_start.py` 不再为一个日志函数导入会反向安装适配器的 `src/child_session_launch.py`。
- `src/error_artifacts.py`：错误截图目录名等产物常量，由 `src/error_screenshots.py`、`src/log_export.py` 与 `src/task_failure_diagnostics.py` 共用，截图插件与诊断层不再互相导入。
- `src/ui_dialogs.py`：模态确认对话框的唯一入口；`src/daily_tasks_page.py`、`src/pending_review_ui.py` 不再为一次确认导入整个窗口补丁层 `src/ui_polish.py`，`ui_polish` 保留同名重导出。

输入释放与窗口探针也不再绕经门面：`src/held_inputs.py`、`src/coffee/adapter.py`、`src/combat_input.py` 直接从 `src/compat/ok_script/forced_release.py` 导入 `force_release_input`，`src/compat/ok_script/cursor_sync.py` 直接从 `src/compat/ok_script/window_probe.py` 导入命中测试；门面 `src/compat/ok_script/__init__.py` 仍对外的兼容导出不变。

抽离后，包含函数内导入的全图只在兼容门面包围的 6 个模块（`src.compat.ok_script` 与其运行控制适配及 `src.focus_pause`、`src.run_controls`、`src.run_coordinator`、`src.run_state_notify`）中成环；去掉门面节点、以及只看模块顶层 import 时均无环。

## 本地运行

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt --no-deps
.\.venv\Scripts\python.exe main_debug.py
```

`.venv/`、`logs/`、`configs/`、`screenshots/`、`cache/`、`site/` 和构建产物是本机运行产物，不应提交到版本库。

## 任务与设置

- 手动执行的一次性任务继承 `BaseTask`，按玩法放在 `src/tasks/`，并注册到 `src/config.py` 的 `onetime_tasks`。周期检查的常驻任务继承 `TriggerTask`，注册到 `trigger_tasks`；辅助战斗使用独立的 `trigger_branch`。
- 任务设置的默认值写在任务类的 `default_config` 中，配置项说明写在 `config_description` 中。任务名称、提示和选项文案通过 gettext 提供。
- 新增任务、修改任务注册或配置结构后，需要重启应用才能在界面中看到。只修改任务 Python 逻辑时，可以在开发过程中重新加载对应模块。
- 用户文档只描述可观察的行为和用户可调整的设置。模板名称、特征点坐标、测试辅助函数名和某次排查的具体过程应留在源码注释或开发记录中；如果技术细节会影响使用，请改写成用户能观察到的现象和操作方法。

## 模板与画面资源 {#templates-and-visual-assets}

`assets/battle/` 保存简化战斗、化解和闪避相关模板，`assets/coffee/`、`assets/cardgame/` 保存对应玩法资源，`assets/navigation/templates/` 保存咖啡工坊与红藤卡牌的 1920×1080 活动导航裁图，`assets/hotel/` 保存希尔伯特旅馆门牌图标模板（`door_battle.png`、`door_elite.png`），`assets/templates/` 保存登录、跳过剧情和线索等通用模板。

- 开发、截图、标定和测试以真实 **16:9** 画面为主，首选 2304×1296 采集，同时兼容 1920×1080 等常见分辨率和最低 1280×720 的客户端区域。不要把 16:10 截图拉伸后当作 16:9 样本。
- 16:10 模板仅作历史兼容。旧的 16:10 模板在重新拍摄并标定前，按尚未适配 16:9 处理。
- 模板页的分组用于整理同一界面的不同外观样本或不同用途的截图，例如同一线索图标的多个变体。分组保存在 `ok_templates/template_groups.json`，不会修改原始模板图片或 COCO 标注，也不代表任意新截图都能被识别。`TemplateGroupBook` 维护按不区分大小写的文件名建立的反向索引，查询图片所属分组为常数时间；增删、改名、移动和清理时同步维护该索引。
- 修改识别规则后，应分别验证正面样本、外观变体、遮挡、失焦和不匹配画面，确认不会在普通界面上误触发。
- 固定截图模板统一走 `src/template_vision.py`：先按原模板、原阈值做普通彩色匹配，命中即原样返回；仅有未命中时才用灰度高通轮廓响应参与兜底，并只在 0.9～1.1 的轻微缩放范围内搜索。原始单尺度相关（最佳分数与原始多峰）由 ok-script 3.0.31 的公共 `FeatureSet.find_feature` 计算，入口收敛在 `src/compat/ok_script/template_match.py`：适配器在构造前核对版本、`FeatureSet.__init__`/`find_feature` 签名默认值与实例属性，不符时抛出契约错误，`src/template_vision.py` 只记录一次错误并回退到本地 OpenCV 原始相关，不再调用未核实的公共 API。尺度金字塔与灰度高通（DoG）响应的逐像素 `min` 合成需要每个尺度的完整响应图，而 3.0.31 的公共 API 只返回阈值化后的 `Box`（`target_height` 只在帧高 ≥1.5×目标高度时做一次 `INTER_AREA` 下采样，`use_gray_scale`/`canny`/`frame_processor` 也不暴露高通响应图），因此该回退保留在 `src/template_vision.py`；公共与回退的适用场景、阈值/尺度/光照差异、样本来源与实测数据见 `reports/template-match-comparison.md`，复现脚本为 `tools/benchmark_template_match.py`。待上游公开原始响应图或覆盖回退场景的尺度/光照选项后，删除适配模块及 raw 委托调用。特征模板查询由 `RobustFeatureMixin` 接入，自定义预处理、掩码、内联模板和非默认匹配方法仍走 ok-script 原流程。咖啡工坊的定位复用上述灰度兜底（`match`、`locate_mark`、`locate_arrow` 均经 `best_template_match`）。卡牌点数先按原二值字形做原始模板相关匹配，低分时沿用原有的二值差分稳健评分；仍低于接受阈值时，才对原始灰度字形做一次有限的亮度和轻微缩放兜底，只有高分且明显领先第二候选才采信。该兜底不修改模板，也不放宽最终置信度，偏暗、发灰或低对比的手牌仍须通过原有的 `rank_conf` / `suit_conf` 校验。卡牌花色先按原高饱和颜色投票识别；低饱和图案未达阈值时，才在固定花色区域内检查颜色差掩码的领先幅度及放宽色相后的占比，证据不足仍返回不确定。`src/battle_vision.py` 已有自己的稳健匹配，不改用此流程。新增模板或识别入口时应复用这些适配器，并补充原路径命中、缩放/亮度退化命中与负例测试。

### Windows 抓屏兼容性 {#screen-capture-compatibility}

ok-spa 启动时会于 ok-script 初始化前检查抓屏能力。在 Windows 10 2004（build 19041）及更新系统上，如果系统提供 ok-script 需要的 WinRT `GraphicsCaptureItem` 接口，会允许 ok-script 将 WGC（Windows Graphics Capture）视为可用；更旧的系统或接口不可用、激活失败时，沿用 ok-script 原有的可用性判断与抓屏回退，不会修改已安装的 ok-script 文件。实际选中 WGC、BitBlt 还是其他后端仍由 ok-script 决定，能否稳定抓帧也取决于显卡驱动、游戏窗口模式和运行会话；如遇问题时请记录 Windows 版本、窗口模式与日志中的抓屏后端信息。

**黑帧回退** 在 `src/capture_fallback.py`：ok-script 3.0.31 的 `ok/device/capture_methods/update.py` 只在某个后端拿不到第一帧（`WGC_FIRST_FRAME_TIMEOUT`）时换下一个，返回黑帧算成功，因此「能抓帧但整屏黑」不会自动换后端（上游 issue #46：Win11 2560×1440 下待办事项界面 WGC 全黑）。该适配器包装 `ok.device.capture_methods.base.BaseCaptureMethod.get_frame`（幂等 marker，登记在 `INSTALLER_REGISTRY` 的 `install_capture_fallback`，由 `_install_foundations()` 在 `OK(config)` 之前安装；设备管理器晚于安装器创建，所以 `get_frame` 首次调用时才解析 `og.device_manager`，解析失败不缓存结果，下一帧重试），逐帧用 `blank_frame()` 判断近黑（`max<=24` 且 `mean<6`，四通道帧先丢掉 alpha，避免 BGRA 全黑帧的 alpha=255 把画面判成亮），同一后端连续 `BLANK_RUN=3` 帧近黑且持续至少 `BLANK_MIN_SECONDS=1` 秒才动作（时间下限避免轮询快于抓屏刷新时把同一帧缓存黑画面重复计数，也为淡入淡出留出缓冲）：按 `DeviceManager.windows_capture_config['capture_method']` 的顺序取下一个未尝试后端（读不到时退回 `available_capture_methods({'device': 'windows'})`；字符串单值、类对象与列表都接受），经公共 `DeviceManager.set_capture()` 切换（与子会话切换同一入口；调用前释放内部锁，由 `_switching` 门挡住并发观察者，避免异步重启抓屏线程时与 `observe()` 互相等待），最多 `MAX_SWITCHES=2` 次，之后写错误日志不再尝试；切换是否生效以回读 `config['capture']` 为准，被拒、异常或已耗尽都记为 exhausted 并停手，永不抛出，抓屏本身不受影响。后端身份要把 `get_name()` 的显示名（`Windows Graphics Capture`、`BitBlt_True`、`ForegroundBitBlt`、`Direct3D Desktop Duplication` 等）映射回配置里的 id（`WGC`、`BitBlt_RenderFull`、`BitBlt`、`DXGI` 等，见 `CAPTURE_IDENTITIES`），否则永远匹配不上配置列表；`set_capture` 异步重启，旧后端还会再喂几帧，适配器只认新后端身份的帧（`awaiting` 门），避免刚切过去就被旧帧计数而提前耗尽。子会话（`device_manager.in_child_session`）与不在配置列表里的后端（如 ChildSession）不参与切换；`observe()` 只看帧，`reset()` 供测试或新运行清零。刻意用「连续多帧」而不是单帧，避免剧情淡入淡出/加载过场误切换。切换与手动在连接设置里改抓屏方式等价，会把选择持久化到设备配置（`configs/devices.json`），不会事后恢复原值。实现细节见模块 docstring，测试见 `tests/TestCaptureFallback.py`（黑帧判定、合法灰帧、连续帧阈值、逐级切换、上限、拒绝/异常不抛、子会话跳过、安装幂等、解析器重试、管理器重建重绑、旧后端帧忽略、显示名映射、配置读取回退、黑帧持续时间窗、切换时不持锁、注册表一致，以及钉住 ok-script 3.0.31 源码契约的 `TestOkScriptCaptureContract`）。移除条件：ok-script 自己把持续黑帧视为后端失效并回退时删除该适配器。

## 检查与测试

```powershell
.\.venv\Scripts\python.exe run_tests.py
.\.venv\Scripts\python.exe .agents\skills\ok-script-i18n\scripts\task_i18n_helper.py check --i18n i18n
.\.venv\Scripts\python.exe -m mkdocs build --strict
```

迭代开发时不必每次跑全量：`run_tests.py` 带筛选参数只运行相关测试模块，例如 `run_tests.py HotelEngine`（测试文件名片段）、`run_tests.py tests/TestHotel.py`、`run_tests.py src/hotel/engine.py`（测试文件 import 或直接提到该模块的用例）或 `run_tests.py --changed`（按 git 改动映射）；加 `--list` 只打印会运行哪些文件。选择器没有匹配到任何测试时以退出码 2 报错。源码匹配不做传递闭包，改公共基础模块或跨模块重构时仍应跑全量；提交或开 PR 前运行上面的三项或 `tools/check.py`，CI 也始终跑全量。

`tools/check.py` 会一起执行上述检查。GitHub Actions 的 `Tests` 工作流在相关路径的 push/PR 上执行同样的三项检查（带并发取消与 25 分钟超时），`Build` 工作流在打包前也会运行 i18n 与严格文档检查；发布校验 `tools/verify_release.py` 在 Windows 上还会读取全量包内原生启动器 `pyappify-launcher.exe` 的 UAC 清单，要求 `requireAdministrator` 且 `uiAccess=false`，只读解析资源、不执行 EXE。测试必须可以离线运行：

- 使用 `TaskTestCase` 和 `tests/images/` 中的真实截图，用 mock 或假实现替代输入、帧源、OCR 和等待。
- 不要在单元测试中向真实游戏发送键鼠输入，也不要依赖正在运行的游戏。
- 涉及领取、资源消耗和恢复的逻辑，至少覆盖成功、超时、读数不一致、任务暂停或窗口无效、重复运行，以及默认后台交互不要求前台但仍尊重实际前台用户操作等情况。
- 视觉和输入判断应验证画面条件、冷却、释放按键和恢复执行，不要把帧率或固定耗时写进测试假设。
- 领取类任务共用的输入安全机制是 `src/input_guard.py`：每次输入前以只读方式检查任务是否已停止、游戏窗口是否有效、执行器是否暂停；当游戏实际位于前台时，还会检查用户是否正按着修饰键或鼠标键。任何一项无法确认都拒绝发送输入。领取结果由各任务按画面回执确认，未确认时只停止当前步骤，不写入跨运行的记录，也不会自动重试或阻止下一次运行；新增领取入口应复用输入安全检查，而不是各自实现重试。
- 自动战斗、自动化解与一键历练的锁定/响应点击统一走 `src/combat_input.py` 的 `send_lock_click(..., stopped=...)`：后台（PostMessage）与子会话（ChildSession）沿用原来的坐标无关路径；前台（Pynput/PyDirect）不再自行构造 Pynput 控制器，而是先由 `src/input_guard.py` 复核任务未停止/未禁用、`interaction.clickable()`（框架的焦点判断，含 `keep_on_top`）以及用户未按着键鼠，再调用 ok-script 公共 `interaction.click(x=-1, y=-1, key=..., down_time=...)` 在当前光标处发送真实中键或右键（PyDirect 的中键由框架 `click` 内部的 mouse 库发送；其 `mouse_down`/`mouse_up` 只支持左右键，不用于锁定）。被拒绝时返回 `False` 并写日志：自动战斗仍会按住左键（不中断连击）并记录 `target_lock` 的 `refused` 诊断；发送异常时记录日志、尽力释放该按键并返回 `False`，不向战斗循环抛出。调用方必须传入 `stopped`（`src.task_control.task_stopped` 统合 `exit_is_set()` 与 `enabled is False`）。`tests/TestInputGuard.py` 覆盖前台中键/右键走框架 click、停止/失焦/用户占用拒绝、异常日志与按键释放；`tests/TestMain.py` 覆盖锁定被拒仍继续左键连击。
- 输入后端分类统一在 `src/compat/ok_script/interactions.py`：用 `isinstance` 对照 ok-script 3.0.31 从 `ok.device.interaction_methods` 导出的 `PynputInteraction`/`PyDirectInteraction`/`PostMessageInteraction`，以及 `ok.device.interaction_methods.child_session.ChildSessionInteraction`（与框架 `DeviceManager` 相同的导入路径），不再按 `(cls.__module__, cls.__name__)` 字符串匹配；`src.input_guard.is_background_interaction`/`is_child_session_interaction` 与 `src.combat_input.supports_stationary_click` 都委托给它。`tests/TestInputGuard.py` 的 `TestInteractionBackendContract` 钉住 ok-script 3.0.31 的这四个导出；升级后导出改名或移动会先在该契约测试失败，运行时导入失败则按“不是该后端”拒绝（fail closed）。`CombatInputCoordinator` 仍保留在 `src/combat_input.py`：ok-script 3.0.31 的 `TaskExecutor.acquire_exclusive`/`submit(owner=...)` 是单次任务的执行器独占与作业调度，不提供 trigger 任务之间对「AutoBattle 持续按住左键」的所有权租约，也没有提示响应时临时挂起/恢复另一任务按键的公开钩子；移除条件：当 ok-script 提供公开的持续输入租约/挂起钩子，或自动战斗与化解/闪避合并为同一输入所有者时，删除该协调器并改用框架能力。
- 光标同步后台点击在 `src/compat/ok_script/cursor_sync.py`：`CursorSyncBackground(PostMessageInteraction)` 继承框架 3.0.31 的 `PostMessageInteraction`，所以 `interactions.is_background_interaction` 自动把它归为后台后端，失焦暂停、`ForegroundGuard` 与 `send_lock_click` 的后台分支无需改动即可生效。`click(x=-1, y=-1, ...)` 先用 `update_mouse_pos` 换算客户区/屏幕坐标，再在 `_cursor_lock` 内用 `win32api.SetCursorPos` 把光标移到目标，等待 `SETTLE_SECONDS=0.03` 后复核光标仍在目标且用户未操作键鼠（`GetAsyncKeyState`），才发送 `WM_MOUSEMOVE` 与按下/抬起消息；结束后只有光标仍在目标且用户空闲才恢复原位置。`mouse_down` 在坐标为 -1 时落在画面中心（不能用上一个 `bg_mouse_pos`，否则自动战斗的连击会打到旧按钮上）；按住期间记入 `_held_mouse_keys`，全部抬起前不撤销临时补发的 `WM_ACTIVATEAPP` 激活态；`on_destroy` 释放残留按键。自动历练的历练点击走 `src/foreground_click.py` 的同一后端：`_prepare` 识别 `is_cursor_sync_interaction` 后跳过前台与遮挡检查，`_click_background` 在悬停与点击前后调用 `refuse_if_unsafe`（任务停止、用户占用键鼠、窗口隐藏或最小化），并在 `interaction.last_click_succeeded is False` 时抛 `ForegroundClickError` 停止任务；`tests/TestAutoTraining.py` 的 `_FakeCursorSyncInteraction` 与 3 个用例覆盖无前台成功、停止/占用/最小化拒绝、点击被放弃报错。移除条件：ok-script 的 `PostMessageInteraction` 自己提供光标同步与按住状态管理，或真机确认游戏无需移动光标即可接受后台点击（若真机验证自动历练在后台不稳定，回退 `_prepare` 的 `background` 分支即可恢复仅前台点击）。`tests/TestCursorSyncBackground.py` 覆盖消息序列、光标恢复、用户占用或移动光标时放弃点击、按下期间异常仍抬起并恢复、配置注册与后台分类。按住状态还记录按下时的目标与输入路由：切前后台使路由失效后，下一次查询返回 `current=False`，自动战斗和自动历练据此先抬起旧路由上的键，确认抬起成功后才在新路由重按；抬起未确认时保留所有权并阻止叠按。`tests/TestMain.py`、`tests/TestTrainingCombat.py` 覆盖同帧重压、真实 `mouse_event` 抬起失败保留所有权、包装方法吞掉后端返回时仍按后端账本判定，以及未确认按下不接管本地 `holding`。前台回落：当 `GetForegroundWindow` 就是游戏时，`click`/`mouse_down`/`mouse_up`/`scroll` 不再投递按键消息，而是 `SetCursorPos` 到目标点，复核光标就位、用户空闲、`window_probe.point_hits_window` 未被遮挡且游戏仍在前台后，用 `win32api.mouse_event` 发真实按键或滚轮，结束后同样归还光标。原因是实测游戏窗口在前台时投递的 `WM_LBUTTONDOWN`/`WM_LBUTTONUP` 不会被客户端当成点击（自动历练“进入历练”按钮停在原页面），需要用 `send()` 发送真实输入。导航例外在 `src/compat/ok_script/navigation.py`：`uses_foreground_navigation(task)` 仅对 `CursorSyncBackground` 为真；`camera_control.turn_view` 在该后端下先 `ensure_navigation_foreground`（调用框架 `HwndWindow.bring_to_front()` 并复核 `is_foreground()`，失败抛错），再用 `win32api.mouse_event(MOUSEEVENTF_MOVE, dx, 0, ...)` 发送真实相对位移，借用前若光标不在游戏内或位移越界则先移到 `turn_anchor_x` 锚点，结束后仅当光标仍在落点才恢复原位；`hotel/adapter.py` 的 `key_down`/`key_up` 与 `training_flow._approach_walk` 改为通过 `navigation.press_navigation_key`/`hold_navigation_key`/`release_navigation_key` 用 pynput 真实键盘发送移动键，且抬起不依赖当前焦点。核实依据：ok-script 3.0.31 的 `PynputInteraction`/`PyDirectInteraction` 每个键鼠方法都要求 `clickable()`（`is_foreground()`），失焦时 `send_key_up` 会拒绝，所以按键前切回前台并用 pynput 直接发送、抬起无条件释放；`BaseInteraction` 没有“临时切前台+按住期间保持焦点”的组合入口。移除条件：框架提供后台导航输入或带焦点恢复的组合按键 API。`tests/TestNavigationForeground.py` 覆盖转视角切前台/光标恢复/切回失败、按住与释放、旅馆 `key_down/key_up` 以及历练 `_approach_walk` 的后台与前台分支。激活状态：`try_activate`、`activate`、`deactivate` 被重写为不发送 `WM_ACTIVATE(WA_ACTIVE/WA_INACTIVE)`，也不记录 `_activated_hwnds`；只由 `_app_state_enter`/`_app_state_exit` 在后台点击与长按前后同步发送 `WM_ACTIVATEAPP(TRUE/FALSE)`（`SendMessageTimeout`，`SMTO_ABORTIFHUNG | SMTO_BLOCK`，`ACTIVATION_MESSAGE_TIMEOUT_MS=1000`，lParam 为当前前台窗口线程 id；游戏真在前台时不发）。`release_spoofed_activation()` 在 `ensure_navigation_foreground` 调 `bring_to_front()` 前只补发 `WM_ACTIVATEAPP(FALSE)`；`on_visible` 遇到真实前后台切换时清除 `_spoofed_app_state`。原因：ok-script 的 `PostMessageInteraction.try_activate` 会投递 `WM_ACTIVATE(WA_ACTIVE)`，实测这会让引擎 Slate 误以为窗口已经激活（并清掉“激活时重新捕获鼠标”的标记），之后真正切回前台（尤其加载界面期间手动切回）时不再捕获鼠标，表现为光标常显、镜头不跟随，要 Alt+Tab 出去再回来才恢复；之前补发 `WM_ACTIVATE(WA_INACTIVE)` 仍无法恢复。`tests/TestCursorSyncBackground.py` 的 `TestCursorSyncAppStateSpoof` 与 `tests/TestNavigationForeground.py` 的 `TestActivationReleaseBeforeForeground` 覆盖只发 `WM_ACTIVATEAPP`、同步送达、绝不发 `WM_ACTIVATE`、真实前后台切换清除伪造状态以及切回前台前只补发 FALSE。后台长按的首次 `WM_LBUTTONDOWN` 没有送达回执，易被客户端忽略；`refresh_mouse_hold` 仅在后续新鲜战斗 HUD 仍确认需要按住时，把初次投递保存的原客户区 `lParam` 再投一次，每至少 `BACKGROUND_HOLD_REFRESH_INTERVAL=0.35` 秒一次、同一路由最多 `BACKGROUND_HOLD_REFRESH_LIMIT=3` 次；真实长按、路由/目标不符、用户占用输入、窗口不可投递或已用完次数都拒绝补投，不改变所有权。`AutoBattleTask._on_hud_present_locked` 只在已有长按且本轮不是重新按下的确认分支调用 `refresh_mouse_hold`，HUD 宽限期间不补投。`TestCursorSyncHold` 与 `TestOkSpaTasks` 覆盖同目标补投、节流与上限、真实长按/路由失效/用户占用拒绝以及仅后续 HUD 帧刷新。
- 失焦暂停、任务停止、MCP 接管与异常清理时的强制松键统一走 `src/compat/ok_script/forced_release.py` 的 `force_release_input(interaction, kind, name)`（由 `src/compat/ok_script/__init__.py` 导出）：ok-script 3.0.31 的 `PynputInteraction`/`PyDirectInteraction` 的 `send_key_up`/`mouse_up` 都以 `clickable()` 为前提，游戏失焦后公开释放接口直接返回，物理按键仍保持按下；框架没有“只释放、不检查焦点”的公共 API（上游需求见 `reports/issue_drafts/upstream/u1-forced-release-held-inputs.md`，提交后补 issue 链接）。适配器只发送 release：Pynput 经 `interaction._key_controller` 解析后调用 `controller.release`；PyDirect 调用与框架 `send_key_up`/`mouse_up` 相同的 `pydirectinput.keyUp`/`mouseUp` 与 `user32.mouse_event(MOUSEEVENTF_XUP)`；ChildSession 调 `interaction.mouse_up`/`send_key_up` 让子会话内的 agent 释放。它不发送任何按下、不移动指针、不改变焦点，只接受真实框架类的 `isinstance`，缺少后端原语时返回 `False`（fail closed）。`src/held_inputs.py` 只负责记录仍持有的控件并调用该适配器，不再访问 `_key_controller` 或导入 `pydirect`；`src/coffee/adapter.py` 的暂停释放与 `src/combat_input.py` 的失败点击恢复也经它释放。`tests/TestFocusPause.py` 的 `TestForcedReleaseContract` 钉住 `ok-script==3.0.31` 与上述私有成员，升级后先让该契约测试失败再改适配。移除条件：ok-script 提供忽略焦点门的 release-only 公共 API（例如 `interaction.release_all()`/`force_release()`）后，删除该适配器并改用公共 API。
- 历练分类页签点击在 `src/foreground_click.py`：默认前台后端（`is_foreground_interaction`）下不再用 Win32 鼠标事件或私有 `quick_launch._activate_window`，而是先检查任务未停止、用户未占用输入、窗口可见且未最小化，必要时调用 ok-script 公共 `HwndWindow.bring_to_front()` 并确认 `is_foreground()`，再用公共 `task.move(raw_x, raw_y)` 悬停 `CLICK_HOVER_SECONDS`、复核后 `task.click(raw_x, raw_y, down_time=CLICK_HOLD_SECONDS, after_sleep=CLICK_AFTER_SLEEP)`，由框架 `executor.interaction.click`（Pynput/PyDirect）完成真实点击与坐标换算；悬停期间失焦、任务停止、用户按键或目标被遮挡都会拒绝发送。`src/compat/ok_script/window_probe.py` 只读封装 ok-script 3.0.31 缺失的命中测试与实时可见性判断（`WindowFromPoint`/`GetAncestor`/`IsIconic`），由 `foreground_click.py` 与 `launcher_click.py` 使用，异常时 fail closed；`tests/TestInputGuard.py` 的 `TestWindowProbeContract` 钉住版本与窗口 API，移除条件：框架提供公共遮挡检测或在 `interaction.click` 内自行拒绝遮挡目标。纯 `PostMessage` 后台后端仍不向历练页签发裸点击（`_prepare` 直接抛 `ForegroundClickError` 提示改用默认前台键鼠或 ChildSession 子会话）；实验性 `CursorSyncBackground` 走 `_click_background` 的后台分支（见上一条）；ChildSession 子会话与无 executor 的测试替身仍走 `session.click`。`tests/TestAutoTraining.py` 覆盖 Pynput/PyDirect 经 `task.move`/`task.click` 的事件顺序、带标题栏抓屏坐标映射、失焦/停止/用户占用/遮挡拒绝及源码守卫。
- 官方启动器按钮点击经 `src/compat/ok_script/launcher_click.py` 的 `click_launcher_point(hwnd, x, y)` 发送，不再在 `quick_launch._mouse_click_button` 里直接调用 `win32api.SetCursorPos`/`mouse_event`：启动器阶段还没有 executor/task，ok-script 3.0.31 没有脱离 executor 的公共屏幕点击函数，因此适配器用屏幕坐标 capture 与启动器前台窗口替身构造 ok-script 公共的 `PynputInteraction`（`ok.device.interaction_methods.pynput`），由框架的 `click(x, y, down_time=0.05)` 完成移动、按下、释放。发送前依次复核：窗口可见且未最小化、`GetForegroundWindow` 属于该启动器、按钮中心经 `window_probe.point_hits_window` 未被其他窗口遮挡、`interaction.clickable()` 仍为前台；任一失败抛 `LauncherClickError`（`quick_launch` 包装为 `QuickLaunchError` 并显示），绝不点击其他窗口。仅 `src/quick_launch.py` 使用；`tests/TestInputGuard.py` 的 `TestLauncherClickContract` 钉住 `ok-script==3.0.31` 的 `PynputInteraction.__init__(capture, hwnd_window)`/`click(x, y, down_time=...)` 契约，移除条件：ok-script 提供接收窗口句柄与屏幕点的独立前台点击助手（或启动器成为框架设备）。启动控制器包装所依赖的 `_wait_until_started_window_stable`/`_wait_until_device_ready`/`resize_to_requested_size` 与可选的 `_cancelled`/`_active_task`/`starting` 由 `tests/TestCompatibilityFacade.py` 的 `TestStartControllerContract` 钉住；3.0.31 缺少启动后等待方法时 `start_device` 不再抛 `AttributeError`，而是记录错误并通过 `starting_emulator` 提示不兼容；`resolution.check_resolution` 在缺少 `try_capture_a_frame` 时跳过检查返回 `None`。
- `tests/TestSyntheticWindow.py` 在离屏 Qt 画布上用代码绘制合成界面，再交给真实识别器读取，用于验证「界面渲染 → 抓图 → 识别」链路而不依赖游戏窗口；合成样本只补充真实截图，不能替代真机验证。`tests/TestInputGuard.py` 覆盖用户按键占用、失焦、任务已停止等拒绝路径，以及前台锁定点击经框架 `interaction.click` 发送与失败释放。
- 截图隐私逻辑在 `src/screenshot_privacy.py`：默认开启的 `Mask Private Info in Screenshots` 开关只控制一个固定区域——按 16:9 实机截图标定的左下角 UID 框，用黑色纯色填充，不再提供其他区域选项。只有 `src/frame_geometry.py` 的 16:9 容差校验通过、四边没有连续暗带（按短边 0.2% 且至少 2 像素判断）的客户区才按比例遮挡；ok-script 已知的带标题栏抓屏（`CAPTURE_WITH_TITLE_BAR`）先裁出 1920×1080 客户区再做同样校验和遮挡。其他帧（非 16:9、留边/黑边、整帧全黑、非法通道或形状）整张输出同尺寸不透明占位图（PIL 非 RGB/RGBA 模式输出 RGB 占位；ndarray 保留形状与 dtype，uint8 填充 24，RGBA 的 alpha 置 255），绝不带原画面像素。它包装 `Screenshot.to_pil_image` 与 `NotificationManager._send` 并实时读取全局设置，不修改识别用的原始帧，也不处理模板采集；模板采集需要原始像素，遮挡会破坏模板资产，所以只能在设置说明中提醒用户不要分享未打码模板。不要把遮罩放到识别链路的帧源里，也不要把日志或报告称为已脱敏。`tools/diagnose_screenshot.py` 的独立遮罩参数也是另一条路径，预设只保留 `uid`，自定义相对坐标矩形仅供离线诊断使用。`tests/TestScreenshotPrivacy.py` 覆盖 UID 位置与纯黑填充、旧区域配置被忽略、显式关闭、原图不变、通知遮挡，以及四边暗带、非 16:9/全黑/非法帧占位、已知标题栏抓屏偏移遮挡与占位；`tests/TestWgcCompat.py` 覆盖构建号门槛、接口探测与安装。模板/截图相关测试不依赖真实游戏窗口。
- 错误截图与日志导出由 `src/error_screenshots.py` 和 `src/log_export.py` 接管 ok-script 的扩展点：`TaskExecutor.error_screenshot_name` 只记录任务类名与异常类名，`Screenshot.add_task` 对 `screenshots/error/` 改为在回调内同步调用 `generate_screen_shot`（保留隐私遮挡与标注框），并把相对路径写入 `ok-script.log`、诊断日志和事件日志；`Screenshot._cleanup_folders` 在老化或清空其他截图时保留 `error/`，只把它裁剪到最新 40 张。`install_log_export()`（由 `src/compat/ok_script` 的 `_install_error_capture` 调用）替换 `ok.util.log_export.build_log_archive`：错误截图最先写入且不受 24 小时限制（最多 8 张、不超过 20 MB 预算的一半，最新一张始终保留），`logs/` 下的 PNG 等二进制文件不再按文本日志处理而只在剩余空间里加入，随后是文本日志与其他近期截图。`logs/` 只把 `.log/.txt/.jsonl/.json/.csv/.err/.out`（含轮转副本）当作文本日志，其余脚本、笔记、归档与开发草稿直接忽略；缓存/依赖目录、嵌套的 `logs`/`screenshots` 以及根目录带 `export_info.txt` 的已解压旧导出会被跳过；`logs/` 下只额外收录 PNG 等图片截图，zip/7z/mp4 不再加入。替换前 `log_export_contract_issues()` 核对 ok-script 固定版本 `3.0.31`、镜像常量（`DEFAULT_MAX_BYTES`、`DEFAULT_MAX_AGE_SECONDS`、`COMPRESS_LEVEL`、`MAX_LOG_READ_BYTES`、`MANIFEST_RESERVE`、`STORED_SUFFIXES`、`MANIFEST_NAME`）以及 `build_log_archive` 的参数名、顺序、种类与默认值；任一不符时 `install_log_export()` 记录 `contract mismatch` 日志并返回 `False`，保留上游实现不动，重复调用幂等。上游修复（草稿 U5）发布后删除 `src/log_export.py` 的安装器、`INSTALLER_REGISTRY` 的 `install_log_export` 条目与 `_install_error_capture` 中的调用即可；`tests/TestErrorScreenshots.py`、`tests/TestLogExport.py`（含 `TestLogExportContract` 契约守卫）与 `tests/TestDiagnosticsExport.py` 离线覆盖这些规则；不要改回依赖异步队列保存错误截图，也不要让普通截图清理清空 `error/`，更不要把 `logs/` 下的开发脚本打进导出包。
- 统一失败诊断层在 `src/task_failure_diagnostics.py`：`TaskDiagnosticsMixin` 包装任务的 `run()`，未捕获异常时调用 `capture_task_failure`；日常奖励、可选扩展、一键历练及独立自动历练等以 `failed`/`partial`/`blocked` 结束时，在离开页面前调用 `capture_failure`。`TaskDiagnosticsMixin.click` 和模板命中会记录最近的点击点、命中框（最多 8 个），`capture_task_failure` 将最后可用帧规范为 1280×720，绘制任务名/错误横幅和编号标记，再按默认 UID 遮罩保存 PNG 与同名 JSON 到 `screenshots/error/`；不保存未遮罩原图。手动停止和取消不截图；缺少画面或写入失败只记录 `failure_screenshot_error` 事件，不替换原始错误。`error_screenshots.py` 的旧路径作为兜底，发现同一任务已有近期统一截图时跳过重复保存；清理按 PNG+JSON 成组保留最新 40 组，`log_export.py` 按组最多打包 8 组且不超过导出预算一半。`reports/daily/diagnostics/` 的无框图继续保留作对照。`tests/TestTaskFailureDiagnostics.py`、`tests/TestDailyRewards.py`、`tests/TestAutoTraining.py` 等离线覆盖；不要把原始帧写入磁盘，也不要让诊断失败中断任务。
- 基础可靠性由三个独立小模块组成，由 `src/compat/ok_script` 的 `_install_foundations()` 在所有入口构造 `Config` 之前安装（`main_debug.py`、`web_main.py` 的兼容入口也会先调用一次 `install_ok_compat()`）：`src/config_guard.py` 接管 `ok.util.file.read_json_file`/`write_json_file` 并同步重定向已加载 `ok.*` 模块里的别名，写入走同目录临时文件 + `os.replace`，解析失败先备份为 `.corrupt-<时间>.json` 再返回 `None`；`src/capture_health.py` 只在 `BaseCaptureMethod.get_frame` 外层做被动计数（按后端、耗时、空帧、异常、后端切换、相邻成功帧指纹），不重试、不改超时、不丢帧；`src/diagnostics_export.py` 生成环境、采集健康与脱敏配置三份 JSON，由 `src/log_export.py` 在写 `export_info.txt` 之前加入压缩包并从预算中预留。`src/task_diagnostics.py` 的 `run_error` 额外记录 `failure_site`（跳过自身包装帧后的最内层项目帧）。`tests/TestConfigGuard.py`、`tests/TestCaptureHealth.py`、`tests/TestDiagnosticsExport.py` 离线覆盖；以后扩展采集或导出能力时沿用这种“只观察不改变执行行为、导出内容先算预算、脱敏不保证完整”的边界，不要引入后台输入或自动重试任务。
- 辅助战斗的帧判定：`src/tasks/fresh_frame.py` 的 `FreshFrameMixin` 让自动战斗、自动化解、自动闪避在每次读取 `frame`（包括 dodge/resolve 提示动作后的 `resume_attack_after_prompt` 恢复判定）时调用 `self.executor.next_frame(time_out=1.0)` 取新帧，而不是复用 TriggerTask 执行器当轮缓存的 `executor.frame`；同一个旧帧不会被连续决策当成两次画面确认。单次取帧等待最多 1 秒，取帧失败返回 `None`，沿用原有的不输入/松开按键路径。测试通过 `PropertyMock` 或实例属性覆盖 `frame` 时仍按原方式生效；`tests/TestMain.py` 覆盖每次读取请求新帧，以及提示动作后改用新抓取画面恢复判定的行为。不要把 `next_frame` 放回缓存属性或让恢复判定直接读 `self.executor.frame`。ok-script 3.0.31 没有“触发任务每次决策重新取帧”的可选能力：`TaskExecutor.execute()` 只在周期前进或没有缓存帧时调用 `next_frame(time_out=4)`，同一周期的后续触发任务和任务内第二次判定都会复用旧帧，因此保留该适配；上游需求见 `reports/issue_drafts/upstream/u4-fresh-frame-for-trigger.md`（草稿，尚未提交到 GitHub）。`src/compat/ok_script/trigger_contract.py` 的 `fresh_frame_contract_issues()` 固定版本 `3.0.31`，核对 `TaskExecutor.next_frame`/`execute` 的签名、取帧调用、缓存赋值、`cycled or self._frame is None` 条件，以及 `BaseTask.frame` 仍返回 `self.executor.frame`、`TaskExecutor.frame` 仍是属性；`fresh_frame_supported()` 在首次调用时检查并缓存结果，不匹配时记录 `fresh-frame adapter contract mismatch` 错误日志并回退到缓存的 `executor.frame`。`tests/TestTriggerContract.py` 覆盖契约通过、版本/签名/调用/条件漂移、缓存与回退；升级 ok-script 后先让该契约测试失败再改适配。移除条件：ok-script 提供按触发任务或每次判定强制重新取帧的公开选项/钩子后，删除 `FreshFrameMixin.frame` 与 `fresh_frame_supported()`，直接使用框架能力。
- 触发任务开关不抢焦点：ok-script 3.0.31 的 `BaseTask.enable()` 总是调用 `executor.interaction.on_run()`（`ok/task/task.py:1237-1254`），`TriggerTask.enable()` 没有选项或钩子跳过它，打开后台触发开关会抢走用户当前窗口的焦点。`GameTriggerTask.enable()` 因此只调用 `src/compat/ok_script/trigger_contract.py` 的 `enable_trigger_task(task)`：它复现 3.0.31 的成功路径（`_enabled=True`、`info_clear()`、`ensure_capture()`、`executor.enqueue_onetime_task(task)`、`logger.info`、`communicate.task.emit(task)`、`config['_enabled']=True`），仅省略 `interaction.on_run()`。替换前 `trigger_enable_contract_issues()` 固定版本 `3.0.31` 并核对 `BaseTask.enable`、`TriggerTask.enable`/`disable`/`on_create`、`BaseTask.info_clear`/`ensure_capture`、`TaskExecutor.enqueue_onetime_task` 的签名与上述调用/赋值；不匹配时记录 `trigger-enable adapter contract mismatch` 错误日志并回退到原版 `TriggerTask.enable`（开关仍有效，但可能聚焦游戏窗口）。上游需求见 `reports/issue_drafts/upstream/u3-enable-trigger-without-focus.md`（草稿，尚未提交到 GitHub）。用户可见的开关、配置持久化与 `task_enabled` 诊断事件不变；`tests/TestGameFocus.py` 与 `tests/TestTriggerContract.py` 覆盖不聚焦启用、重复启用不重复入队、禁用行为、契约漂移检测与回退。移除条件：ok-script 提供不聚焦游戏窗口的启用选项/钩子后，`GameTriggerTask.enable` 改调公共 `TriggerTask.enable` 并删除 `enable_trigger_task`。

### 酒店简化战斗驱动与触发任务策略边界 {#hotel-combat-boundary}

`src/hotel/combat.py` 的 `HotelCombat` 是希尔伯特旅馆一次性任务在单间战斗阶段使用的简化战斗驱动。任务卡要求在本卡内评估「抽出公共战斗 helper 供触发任务与酒店共用」或「记录无法复用的核实依据、影响范围、上游 issue 状态与移除条件」；本次选择后者：保留现有实现，不改动酒店业务流程、战斗策略或触发任务行为，只补上依据、守卫测试与移除条件。

核实依据（ok-script 3.0.31）：

- 框架调度不允许一次性任务复用触发任务：`TaskExecutor.next_task()`（`ok/task/TaskExecutor.py:760-784`）先返回队列中或已启用的一次性任务，之后才轮询触发任务；`TaskExecutor.execute()` 在 `:858` 同步调用一次性任务的 `task.run()`，返回前不会回到 `next_task()`。因此酒店一次性任务的 `run()` 执行期间 Auto Battle/Auto Dodge/Auto Resolve 根本不会被调用，酒店不能直接「运行」这三个触发任务。
- 触发任务与酒店的宿主、生命周期和计时不同：`AutoBattleTask`（`FreshFrameMixin, ForegroundGuard, GameTriggerTask`）依赖 `executor.next_frame` 帧源、`executor.interaction` 前台输入、`self.enabled`、可配置的阈值/按钮/冷却（`Lock Threshold`、`Combat HUD Threshold`、`Lock Session Gap (s)`、`HUD Loss Grace (s)`、`Auto Lock`、`Lock Button`）、`task_diagnostics` 事件和独立宽限定时器；`AutoDodgeTask`、`AutoResolveTask` 是各自以 25 Hz 轮询的独立触发任务，有可配置的冷却/阈值/区域。`find_combat_hud` 的图例锚点除完整图例外还接受无化解提示时的紧凑三行布局：顶部两行下移 50 个画布像素、化解行消失，但末行「闪避」仍在原位置；仅用该末行与独立状态条锚点配对，避免提示结束后误松左键。`HotelSession` 走 `ForegroundSession` 的可注入时钟/会话与有界循环（0.08 s 轮询、12 s 起手超时、240 s 战斗上限、0.35 s HUD 宽限、5 s 结算结果超时），二者的生命周期与计时语义不同。
- 策略差异（在不改策略的前提下无法抽出单一策略）：

| 策略点 | 触发任务（Auto Battle / Auto Dodge / Auto Resolve） | 酒店 `HotelCombat` | 共用的部分 |
| --- | --- | --- | --- |
| 视觉识别 | `src/battle_vision.py` 的 `find_combat_hud`/`find_locked_marker`/`find_resolve_prompt`/`find_dodge_prompt`，阈值、区域、按钮可由配置覆盖 | 同一组函数与默认阈值/区域；`src/hotel/vision.py` 另判断胜利/失败/中止页 | 共享 `src/battle_vision.py` 与模板，无重复视觉实现 |
| 锁定目标 | `_try_lock_target` 按 `Auto Lock`/`Lock Button`/`Lock Threshold` 配置，在所有触发任务共用的 `send_lock_click` 上发送，同一次锁定会话 5 s 内不重复 | 第一次看到 HUD 且画面无锁定标记时 `session.lock_target()` 调同一个 `send_lock_click("middle", ...)`，每场只锁一次 | 共享 `src/combat_input.py::send_lock_click`（含前台守卫、PyDirect/Pynput 处理、失败释放） |
| 按住左键 | `_hold_attack` 经触发任务 `mouse_down(key="left")`；独立宽限定时器在 HUD 持续缺失时松键；`host_left_button_down`/`drain_interrupt_presses` 检测用户手动打断并重按 | `_left_down` 标志 + `session.mouse_down("left")`，HUD 缺失超过 0.35 s 松键，`run()` 的 `finally` 始终松键；不探测宿主指针 | 各自的状态机；酒店不重复触发任务的探测/诊断逻辑 |
| 化解/闪避 | 两个独立触发任务各以 25 Hz 轮询，默认冷却 0.8 s，可配阈值/区域；经 `combat_input.prompt_response()` 挂起 Auto Battle 的按住并在动作后恢复 | `_prompt` 在循环内按「化解优先于闪避」、各自 0.8 s 冷却判断；先 `_release_left()`，再 `session.right_click()` 或 `session.press("shift")`，下一帧看到 HUD 再按住 | 共享 `src/combat_input.py::CombatInputCoordinator` 互斥：酒店整场用 `exclusive_input(self.task)` 独占并挂起已按住的触发攻击；`AutoBattleTask.run()` 用 `can_drive(self)` 礼让 |
| 结束条件 | 只负责按住/响应提示，不判定胜负 | 通过 `src/hotel/vision.py` 读取胜利/失败/中止页并返回 `CombatOutcome`，超时或 HUD 消失即停止并松键 | 无 |

结论与影响范围：两套策略只共享视觉识别、锁定点击原语和 `combat_input` 互斥；酒店循环没有被任何触发任务调用，也没有调用触发任务。抽出公共 helper 必须同时改写 `AutoBattleTask` 的会话/定时器/诊断与酒店的有界循环和结果判定（或改变触发任务的配置语义），会改动战斗策略本身，超出本卡边界。因此保留 `HotelCombat` 作为唯一的第二份实现；不得再新增第三份锁定/化解/闪避策略。一键历练的 `src/training_combat.py` 是独立的技能/提示策略，不在本卡范围。影响范围仅限希尔伯特旅馆一次性任务的战斗阶段；触发任务行为、默认配置、i18n 均不变。

上游 issue 状态：`reports/issue_drafts/upstream/u6-reuse-trigger-during-onetime.md`（草稿，尚未提交到 GitHub；U1–U9 均为本地草稿）。

移除条件：当 ok-script 提供一次性任务复用触发任务的公开机制（U6 的方案 1 或 2）或公共战斗辅助基类后，酒店战斗改由框架调度复用 Auto Battle/Auto Dodge/Auto Resolve（或该公共基类），删除 `src/hotel/combat.py` 的自建循环、其专属测试与本节的保留说明。若上游不提供，则在未来单独开卡评估公共 helper 抽取，且需保持上表所列的策略参数与计时语义不变。

回归守卫：`tests/TestHotel.py` 的 `TestHotelCombat` 继续钉住锁定一次、按住/松开、化解/闪避顺序与超时释放；`TestHotelCombatInputOwnership` 钉住酒店整场持有 `combat_input.exclusive_input`（期间触发任务 `can_drive` 为假、已按住攻击被挂起一次，无论胜利、失败还是异常都归还所有权，另一 owner 已独占时拒绝驱动且不发送输入），以及 `HotelSession.lock_target()` 仍走共享的 `send_lock_click`。

### 历练队列与流程状态机的调度边界 {#training-queue-boundary}

任务卡要求确认 `src/training_queue.py` 的队列编排与 `src/training_flow.py` 的游戏内选关/领奖状态机是否与 ok-script 的 `TaskExecutor` 一次性任务队列、`TriggerTask`、暂停/恢复语义重复。结论：**不重复调度**。两者都是 ok-script 一次性任务 `run()` 内部的业务编排与页面识别流程，全部保留，不另开整改任务卡；本次只补结论、核实依据与回归守卫说明，不改动训练识别阈值、用户可见行为、默认配置或 i18n。

核实依据（ok-script 3.0.31）：

- 宿主是一次性任务：独立入口 `AutoTrainingTask` 与 Daily Tasks 页的 training 步骤（`AutoDailyTask`）都继承 `BaseTask`，在 `run()` 内同步调用 `_run_training()`（`src/tasks/AutoDailyTask.py:337-398`），后者按配置构造 `TrainingQueueRunner` 或 `TrainingRunner` 并调用 `run()`（`src/training_queue.py:390`、`src/training.py:332`）。`training_queue.py` 只导入 `src.task_control` 的取消/禁用判断与 `TrainingRunner`；`training_flow.py` 只经 `task.executor.interaction` 读取输入后端。两者都不创建线程或定时器，不调用 `enqueue_onetime_task`/`acquire_exclusive`/`submit`，不读写 `onetime_task_queue`。
- 框架一次性任务队列是「整任务级」的：`TaskExecutor.enqueue_onetime_task(task)`（`ok/task/TaskExecutor.py:722-731`）只接受已注册在 `onetime_tasks` 的 `BaseTask` 实例，`onetime_task_queue` 按对象去重；`next_task()`（`:760-784`）按「队列 → 已启用一次性任务 → 触发任务」取任务，`execute()`（`:814-870`）同步执行 `task.run()`，返回后 `task.disable()` 并发出 `task_done`。它没有「同一任务内多个（分类、副本、场次）子条目」、共享倍率/预留/超时策略、共享待核对领取台账，或「前一条目未按计划完成即停止并汇总报告」的概念。训练队列的每个条目都由同一个 `TrainingQueueRunner` 的 `QueuePolicy` 约束，经 `TrainingRunner(mode="fixed", limit_runs=rounds, dungeon=...)` 执行并汇总到一份 `TrainingQueueReport`；改用 `enqueue_onetime_task` 需要为每个条目动态创建并注册任务实例、拆散共享预算与持久化台账、改写配置与报告语义，属于把业务规则硬塞进任务级队列，不是复用。
- `TriggerTask` 不适用：`TriggerTask` 由 `should_trigger()` 按 `trigger_interval` 周期调用 `run()`（`ok/task/task.py:1198-1206`、`:1441-1468`），用于常驻、无状态或可丢弃的周期检查（辅助战斗、化解、闪避），没有固定条目列表、顺序批处理、结束条件与报告。训练队列是用户显式启动的一次性批处理，跑完即随任务结束。
- 暂停/恢复与停止由框架负责：训练侧没有自己的暂停/恢复调度，只调用 `task.sleep`、`wait_while_paused(task)`（`src/runtime_clock.py:104-120`，计时由 facade 的暂停感知时钟冻结）和输入守卫（`task_is_disabled`、`exit_is_set`、`is_task_cancel`）。实际暂停/恢复由 `TaskExecutor.pause()/start()`（`ok/task/TaskExecutor.py:513-545`）与 `BaseTask.pause()/unpause()` 决定：暂停时 `execute()` 不再 `next_task()`，恢复后继续当前 `run()` 的循环或下一条队列条目。`TrainingFlow.wait()`（`src/training_flow.py:754-771`）只是等待游戏界面进入期望页并连续两帧一致（每轮 `.08s` `task.sleep`），属于视觉确认而非任务调度轮询；`BaseTask.wait_until`/`TaskExecutor.wait_condition` 面向单帧或 OCR 条件，无法表达「页面识别 + 目标未变化才发送输入」的业务确认，因此保留在流程内。
- `TrainingFlow` 的状态机只处理单次历练内「列表 → 分类/副本 → 难度 → 进入 → 战斗 → 奖励倍率 → 回执 → 退出/返回」的页面识别与动作分发（`recognize`、`navigation_scene`、`send`、`goto_list`、`enter_and_reach_claim` 等），由 runner 同步调用，每次动作前用新帧确认并受输入守卫约束；它不持有队列、不管理任务生命周期。

| 职责 | 实现位置 | ok-script 公共能力与语义 | 判定 |
| --- | --- | --- | --- |
| 多副本条目顺序编排（最多 8 条、每条 1–8 场） | `TrainingQueueRunner.run()`（`src/training_queue.py:390`） | `TaskExecutor.onetime_task_queue` 是 `BaseTask` 实例级队列，`next_task()`/`execute()` 逐个同步执行并在结束后 `disable()`；没有任务内子条目概念 | 业务逻辑保留 |
| 共享倍率/预留/超时/跳过策略与预估 | `QueuePolicy`、`estimate_queue()`、`TrainingBudget` | 框架没有精力/战斗预算与预估模型 | 业务逻辑保留 |
| 待核对领取台账、回执确认 | `TrainingRunner._claim_once`/`_settle_receipt`、`PendingChargeLedger` | 框架不提供领取持久化与回执校验 | 业务逻辑保留 |
| 首项未按计划完成即停、不可直达跳过、队列汇总报告 | `TrainingQueueRunner.run()`/`_entry_failure()` | 任务级队列没有队列级停止策略与汇总报告 | 业务逻辑保留 |
| 游戏内页面识别与动作状态机 | `src/training_flow.py::TrainingFlow` | 框架提供抓帧、模板/OCR 与输入原语；具体页面流转是业务逻辑 | 业务逻辑保留（输入经 `executor.interaction`/`task.*`，计时经暂停感知时钟） |
| 任务生命周期、启动/暂停/恢复/停止 | `BaseTask`、`TaskExecutor`（框架） | `pause()`/`start()`、`next_task()`、`execute()`、`task.disable()` | 框架负责，项目未重复实现 |
| 周期触发 | `TriggerTask`（框架） | `trigger_interval` 轮询 `run()` | 不适用（训练是一次性任务） |
| 战斗输入互斥与独占 | `src/combat_input.py`、`TaskExecutor.acquire_exclusive` | 任务 03/04/05/16 已记录边界 | 业务逻辑保留（非调度） |

结论与影响范围：训练队列与流程状态机不重复 ok-script 的调度语义，无需收敛到 `TaskExecutor`/`TriggerTask`，也不另开整改任务卡。影响范围仅限本文档与 `src/training_queue.py`、`src/training_flow.py` 的 docstring 指针；训练识别阈值、用户可见行为、默认配置与 i18n 均不变。回归守卫：`tests/TestTrainingQueue.py`、`tests/TestTrainingQueueDialog.py`、`tests/TestAutoTraining.py` 继续覆盖队列编排、行编辑器与单副本/队列行为；若未来 ok-script 提供「同一任务内可配置子任务列表并共享预算/台账」的公共扩展点，再重新评估是否迁移。上游 issue 状态：属于项目业务逻辑，不需要新开上游 issue（无草稿）。

### 子会话私有补丁契约 {#child-session-patch-contracts}

ok-script 3.0.31 没有公开的子会话扩展点，`src/child_session_python.py`、`src/child_session_launch_guard.py`、`src/child_session_safety.py`、`src/child_session_capture.py`、`src/child_session_methods.py` 与 `src/child_session_launch.py` 因此包装了私有成员。它们全部经过 `src/ui_patch_guard.py`：`check_ui_patch`/`guard_ui_patch` 除固定版本 `3.0.31` 与所需属性外，还校验被包装函数仍接受要转发的按位置参数（改名、删除或新增必填参数都算不匹配）；任一安装器发现版本、缺属性或签名不符时记录日志并返回 `False`（`install_child_session_game_launch` 返回 `None` 且不启动监听），不替换任何上游成员。`tests/TestChildSessionContracts.py` 钉住下表和拒绝行为，升级 ok-script 时先让该契约测试失败再改适配。上游需求见 `reports/issue_drafts/upstream/u9-child-session-extension-points.md`（提交后补 issue 链接）。

| 被替换的上游成员（ok-script 3.0.31） | 适配器 | 缺失的公共能力 | 影响范围 | 移除条件 |
| --- | --- | --- | --- | --- |
| `ok.child_session.host._pythonw`、`agent_script`、`autostart_arguments`、`install_autostart`、`shortcut_path` | `src/child_session_python.py`、`src/child_session_safety.py` | 没有注册子会话解释器或代理入口的公共扩展点，代理只能按固定脚本启动 | 仅子会话代理的启动命令及重启/提权入口；源码版改用项目 `.venv` 的 `pythonw.exe` | 框架提供可配置的代理入口或解释器解析钩子 |
| `ok.child_session.launcher.launch_agent_in_session` | `src/child_session_launch_guard.py` | 启动代理前不等待交互式用户 shell，自动登录后常因 shell 未就绪而失败 | 仅子会话代理启动 | 框架在 `launch_agent_in_session` 内等待 shell 就绪 |
| `ok.child_session.agent_server.Agent.handle`、`Agent.restart`、`_relaunch_elevated`、`run` | `src/child_session_safety.py`（经生成的 `cache/child_session_agent.py` 包装入口加载） | `Agent.handle` 没有输入前拦截钩子，也没有“拒绝即终止任务”的公共错误语义；`run` 没有可拦截“登录快捷方式非提权启动”的钩子，开启提权时会在子会话里用 UAC 重新拉起自己 | 仅子会话内的输入命令（探针拒绝时抛 `ChildSessionInputRefused`）与登录回退实例的提权入口（写日志后退出，由宿主直接启动管理员代理） | 框架提供输入前 guard 钩子与专用拒绝异常，并让回退启动不再触发子会话 UAC |
| `ok.child_session.client.AgentClient.frame`、`close`、`request`、`_connect`、`agent_info`；`ChildSessionCaptureMethod.__init__`、`do_get_frame`、`close`；`ChildSessionWindow.__init__`、`info`、`stop` | `src/child_session_capture.py` | 没有可注入帧源的公开扩展点，无法把子会话帧与本地 WGC 帧统一到同一帧管线；`ChildSessionWindow.info()` 在调用线程同步发 RPC，没有非阻塞或缓存式窗口状态接口 | 仅子会话帧采集与窗口状态读取（主线程读后台刷新快照，显式刷新与后台线程仍走原同步路径） | 框架提供可替换帧源或 `ChildSessionCaptureMethod` 的公共钩子，以及非阻塞或可订阅的窗口状态接口 |
| `ok.ui.qt.child_session.child_session_tab.ChildSessionTab.__init__`、`_apply_status`、`enable_child_sessions`、`_on_login_complete`、`stop_session`；`ok.device.DeviceManager.close` | `src/child_session_methods.py` | 没有预览控件、状态同步、输入后端切换与关闭顺序的公开扩展点 | 仅子会话页签与设备关闭路径 | 框架为子会话页签或设备切换提供公共信号/扩展点 |
| `ok.core.start_controller.StartController._start_child_session` | `src/child_session_launch.py` | 子会话内启动游戏时没有“等待代理就绪再走官方启动器”的公共扩展点 | 仅子会话内 `start_device` 的启动路径 | 框架提供启动前钩子或官方启动器集成 |
| `ok.device.interaction_methods.child_session.ChildSessionInteraction._call` | `src/child_session_safety.py` | `_call` 吞掉所有代理错误，任务会把被拒绝的输入当成已发送 | 仅子会话输入调用的错误上抛 | 框架 `_call` 传播拒绝类错误 |

### UI 补丁清单与契约守卫 {#ui-patch-inventory}

下表逐项列出 ok-spa 在 ok-script 3.0.31 上替换或包装的 UI 成员（模块 → 被替换的上游成员 → 原因 → 守卫 → 上游 issue 状态 → 移除条件）。所有受守卫的安装器都先经 `src/ui_patch_guard.py` 的 `check_ui_patch`/`guard_ui_patch` 核对固定版本 `3.0.31` 与所需属性，标注了签名契约的还会核对被包装函数仍接受要转发的按位置参数（改名、删除或新增必填参数都算不匹配）；任一不符时记录 `Skipped <feature> ...` 错误日志并整组跳过、返回 `False`/`None`，不替换任何上游成员，界面回退到 ok-script 原版。`tests/TestUiPatchGuard.py` 的 `CONTRACT_CASES` 必须覆盖 `ui_patch_guard.py` 中每一个 `*_REQUIREMENTS`/`*_SIGNATURES` 常量（新增契约集未纳入会失败），并有一个独立子进程在版本不符与签名不符时验证所有安装器不修改上游成员；`tests/TestChildSessionContracts.py` 钉住上一节的子会话契约。上游 issue 状态：`reports/issue_drafts/upstream/` 的 U1–U9 均为本地草稿、尚未提交（见 `reports/issue_drafts/README.md`）；下表的 UI 补丁除特别注明外没有对应的上游 issue，也没有单独起草。

| 模块 | 被替换的上游成员（ok-script 3.0.31） | 原因 | 守卫 | 上游 issue 状态 | 移除条件 |
| --- | --- | --- | --- | --- | --- |
| `src/ui_polish.py` | `ok.ui.qt.tasks.tasks_page` 的 `TaskIconTile`/`TaskRow`/`TaskDetail`/`TasksPage`/`ROW_HEIGHT`/`TRIGGER_LIST_MAX_HEIGHT`；`config_section`/`settings_page`/`GlobalConfigTab` 的 `ConfigSection`、`SettingsPage`、`LineEditEditor` | 原版始终显示 Reset 且不确认；内置任务图标需要主题色块；设置项提示与布局微调 | 版本 + `UI_POLISH_REQUIREMENTS`（无签名契约）；`install_ui_polish()` 拒绝时返回 `None` | 项目侧 UI 偏好，不需要上游改动（无草稿） | 上游提供重置确认、图标主题等扩展点，或项目不再保留这些替换 |
| `src/template_groups_ui.py` | `ok.ui.qt.tasks.TemplateTab`（`__init__`、`init_ui`、`_on_load_finished`、`apply_filter`、`_update_selection_buttons`、`delete_image`、`_add_image_to_coco`） | 原版模板页没有项目需要的分组工具栏与筛选 | 版本 + `TEMPLATE_GROUPS_REQUIREMENTS` + `TEMPLATE_GROUPS_SIGNATURES`；`install_template_groups()` 拒绝时返回 `None` | 项目侧功能扩展，不需要上游改动（无草稿） | 上游模板页提供分组/工具栏扩展点或内置分组 |
| `src/update_source_ui.py` | `ok.ui.qt.about.AboutTab`（`__init__`、`should_choose_source`）；`MirrorChyanCard`（`__init__`、`_show_source_hint`、`selected_source`、`should_choose_source`）与 `MIRRORCHYAN` | 更新源自动选择（保存的 MirrorChyan CD-KEY 优先，否则 GitHub），并把校验/查询控件并入应用更新区而不是单独来源区 | 版本 + `UPDATE_SOURCE_UI_REQUIREMENTS`（无签名契约）；拒绝时返回 `False` | 项目侧更新策略，不需要上游改动（无草稿） | 上游内置同样的自动更新源选择与控件布局 |
| `src/update_mirror.py`（`install_update_mirror_ui`） | `ok.ui.qt.about.UpdateCard.__init__` | 在应用更新卡中加入自定义 GitHub 镜像地址输入框 | 版本 + `UPDATE_MIRROR_UI_REQUIREMENTS`（无签名契约）；拒绝时返回 `False` | 项目侧更新策略，不需要上游改动（无草稿） | 上游更新卡支持自定义镜像配置或提供扩展点 |
| `src/update_changelog_ui.py` | `ok.ui.qt.about.UpdateCard.ChangeLogView`（`__init__`、`setPlainText`、`toPlainText`）、`AboutTab.ChangeLogView` | 原版把整段更新日志放进一个纯文本标签，Markdown 标记丢失层级；项目改为主题化分条视图，同时保留原文本作为控件值 | 版本 + `UPDATE_CHANGELOG_UI_REQUIREMENTS`（无签名契约）；拒绝时返回 `False` | 项目侧外观增强，不需要上游改动（无草稿） | 上游更新日志视图支持 Markdown 分条渲染 |
| `src/run_bar_phase.py` | `ok.ui.qt.shell.run_bar.RunBar.refresh` | 子会话启动助手在另一进程运行，其启动阶段不会经 `starting_emulator` 到达运行栏；包装后把状态文件中的阶段附加到“正在启动”文字 | 版本 + `RUN_BAR_PHASE_REQUIREMENTS` + `RUN_BAR_PHASE_SIGNATURES`；拒绝时返回 `None` | 可归因于上游缺少跨进程启动阶段接口，已并入 U7 草稿（`reports/issue_drafts/upstream/u7-run-control-events-and-hotkey.md`，本地草稿、尚未提交）的需求 4 | 运行栏接受外部启动阶段文字，或子会话启动助手能发出框架的启动阶段事件 |
| `src/window_material.py`（`install_default_appearance`） | `ok.ui.qt.common.config` 的 `DEFAULT_BACKDROP`/`cfg.theme_mode`/`cfg.backdrop`（并核对 `BACKDROPS`/`UiConfig`/`cfg._read`/`cfg.theme_changed`） | ok-spa 的默认外观（主题与 Acrylic 材质）由项目决定 | 版本 + `APPEARANCE_DEFAULTS_REQUIREMENTS`（无签名契约）；拒绝时返回 `False` | 项目侧默认外观，不需要上游改动（无草稿） | 上游配置提供项目可声明的默认外观扩展点，或项目不再覆盖默认值 |
| `src/window_material.py`（`install_native_acrylic`） | `ok.ui.qt.kit.window.KitWindow._draws_mica`、`ContentLayer.paintEvent`（并核对 `ok.ui.qt.kit.theme` 的 `Backdrop.ACRYLIC`/`theme.backdrop`） | ok-script 3.0.31 在 Acrylic 选项下仍用 Mica 壁纸采样重绘内容区，遮住原生 Acrylic；项目关闭该重绘并让页面层透明，整窗共享原生 Acrylic | 版本 + `WINDOW_MATERIAL_REQUIREMENTS` + `WINDOW_MATERIAL_SIGNATURES`；拒绝时返回 `False` | 上游有意设计（`window.py:312-313` 的 `_draws_mica` 仅在 Acrylic 下返回真，并在 `paintEvent` 中自绘 Mica），属项目侧外观选择，不需要上游改动（无草稿） | 上游提供材质显示选项，或项目不再需要整窗原生 Acrylic |
| `src/screenshot_privacy.py` | `ok.core.screenshot.Screenshot.to_pil_image`、`ok.notification.manager.NotificationManager._send` | 截图与通知图片默认按配置遮挡 UID 等隐私区域 | 版本 + `SCREENSHOT_PRIVACY_REQUIREMENTS` + `SCREENSHOT_PRIVACY_SIGNATURES`；拒绝时返回 `False` | 项目侧隐私默认值，不需要上游改动（无草稿） | 上游提供截图/通知脱敏钩子或默认隐私遮罩 |
| `src/error_screenshots.py` | `Screenshot.add_task`、`Screenshot._cleanup_folders`、`ok.task.TaskExecutor` 模块级 `error_screenshot_name` | 错误截图在回调内同步保存并记录任务/异常上下文，清理其他截图时保留 `error/`；属于项目诊断体验 | 版本 + `ERROR_SCREENSHOTS_REQUIREMENTS` + `ERROR_SCREENSHOTS_SIGNATURES`；拒绝时返回 `False` | 项目侧诊断体验，不需要上游改动（U5 只覆盖日志导出预算，不含错误截图保留） | 上游默认保留错误截图与任务上下文，且 U5 的导出预算修复已发布 |
| `src/app_ui_i18n.py`、`src/task_ui_i18n.py` | 不替换上游成员：仅通过 `QApplication.installTranslator` 安装自建 `QTranslator`，翻译 ok-script 内置设置页/外壳与任务详情文案 | ok-script 自带界面英文文案不在项目 PO 文件内，简体中文 UI 需要补充翻译 | 无需 `ui_patch_guard`：纯增量安装，不修改任何上游类或方法；无 `QApplication` 时返回 `None`，界面保持原版字符串 | 可上游贡献的翻译，不需要上游代码改动（无草稿） | 上游内置这些简体中文文案，或项目不再需要补充翻译 |

说明：`src/update_mirror.py` 的 `install_update_mirror()` 改写 pyappify 的更新路由（非 UI 成员），不在本清单的 `ui_patch_guard` 范围内（它和 `install_update_versions()`、`install_dev_update_source()` 的 pyappify 契约守卫见下方「更新器契约守卫（pyappify 1.0.30）」一节）；子会话六个适配器见上一节；运行控制、执行器时钟、MCP 守卫、日志导出与模板匹配适配见上文对应条目及其契约测试。UI 守卫只核对版本、属性与签名，不改变用户可见布局。

### 离线截图诊断 {#offline-screenshot-diagnosis}

需要确认某张截图为什么被识别为不可用、或想在不启动游戏的情况下检查界面状态时，可以使用离线诊断工具：

```powershell
.\.venv\Scripts\python.exe tools\diagnose_screenshot.py screenshot.png
.\.venv\Scripts\python.exe tools\diagnose_screenshot.py shot.png --mask uid --mask 0.0,0.0,0.2,0.1 --out reports/screenshot-diagnosis
```

工具只读取本地图片，不抓屏、不发送输入、不运行 OCR，也不修改原图。它在输出目录（默认 `reports/screenshot-diagnosis/<文件名>/`，已被 git 忽略）生成遮挡后的预览图和 JSON 报告；退出码 `0` 表示画面可用，`2` 表示不可用或输入无法读取，报告仍会写出。默认将 `uid` 区域涂黑，预设只有 `uid`；离线诊断可重复使用 `--mask` 追加相对坐标矩形，只有确认图片不含隐私信息时才使用 `--no-mask`。不要把包含 UID、聊天或昵称的原始截图直接贴到公开 Issue。

### 离线游戏数据知识库 {#game-data-kb}

`tools/game_kb` 把《白银之城》官方资源包里的配置表、富文本与 Lua 脚本整理成本地只读的 SQLite 知识库，供离线核对与排查使用；它不参与任务运行，也不会修改游戏。数据默认放在 `D:\ok-spa-gamedata`（可用环境变量 `OK_SPA_GAMEDATA` 覆盖），不在版本库内。

```powershell
# 从版本资源包构建索引（版本目录已存在时加 --force 重建）
.\.venv\Scripts\python.exe -m tools.game_kb build --zip <版本资源包.zip>
# 导出红藤卡牌官方数据：完整文案写入版本目录，数值事实写入仓库
.\.venv\Scripts\python.exe -m tools.game_kb export-cardgame
```

`build` 解析资源包并写入版本目录下的 `kb.sqlite`；CLI 还提供 `tables`、`table`、`text`、`search`、`script`、`widgets`、`assets` 等只读查询子命令，参数见 `-m tools.game_kb --help`。

`export-cardgame` 产出两份文件：

- 版本目录下的 `cardgame_knowledge.json`：把小丑、塔罗、拉格、牌型、牌面印记、角色、规则常量与初始牌组的官方数值和富文本拼成可展示知识，保留原文模板并标注无法渲染的占位符，不进入版本库。
- 仓库内的 `src/cardgame/official_facts.json`：只含数值与名称的官方事实，供 `tests/TestGameKB.py` 校验 `market.WEIGHTS`、`market.LAGER`、`ref_desc.json` 的名称与成长数值。

官方文案中有 9 处参数无法直接渲染（例如印记「契机」的概率参数带等号、塔罗「溢流」缺使用次数）；导出会把它们列入 `text_issues` 并保留原文，不猜值。这些数据仅作离线参考，任务识别与决策仍以画面和 `src/cardgame` 的策略代码为准。

#### 全量对话知识库（knowledge） {#conversation-knowledge}

`knowledge build` 在 `kb.sqlite` 与解包目录 `raw/` 的基础上，为对话检索整理出完整语料，写到版本目录下的 `knowledge/`（同样不进入版本库）：`chunks.jsonl`（每行一个分块：id、category、subcategory、title、source、content、meta）、`index.sqlite`（SQLite FTS5 索引，只读查询）、`docs/`（分类 Markdown 文档）、`disasm/`（每个脚本模块的完整反汇编文本），以及 `manifest.json` 与 `README.md`。构建过程只读原始包、`raw/` 和 `kb.sqlite`，不复制图片与脚本二进制进知识库。

```powershell
# 生成/重建全量知识库（默认读 <版本目录>/kb.sqlite 与 raw/，写 <版本目录>/knowledge/）
.\.venv\Scripts\python.exe -m tools.game_kb knowledge build
# 中文按二元组、英文按单词与驼峰切分查 FTS5；默认 OR，--all 为 AND
.\.venv\Scripts\python.exe -m tools.game_kb knowledge search "守财奴" --limit 5
.\.venv\Scripts\python.exe -m tools.game_kb knowledge search "可用次数" --category script
.\.venv\Scripts\python.exe -m tools.game_kb knowledge search "重啸" --category text --json
# 单字或 FTS 无命中时自动回退子串匹配；--substring 可强制子串
.\.venv\Scripts\python.exe -m tools.game_kb knowledge search "奴"
.\.venv\Scripts\python.exe -m tools.game_kb knowledge get text/c_zh/1211403002
.\.venv\Scripts\python.exe -m tools.game_kb knowledge outline
.\.venv\Scripts\python.exe -m tools.game_kb knowledge stats
```

分块类别：

- `cardgame`：上一节的卡牌知识，每个小丑/塔罗/拉格/牌型/印记/角色/牌组/常量/规则/镀闪/文本问题各一块，17 张配置表各一块总览，7 张非核心表逐行成块。
- `text`：四张中文文本表逐行成块（ID 形如 `text/c_zh/<ID>`），正文是去标签后的文本。
- `text-conflict`：同一文本 ID 在不同拆分源里的异文逐变体成块，附来源文件。
- `script`：每个脚本模块一块概览，加上规范版本的每个原型摘要（参数、局部变量、upvalue、常量）；完整指令在 `disasm/`。
- `ui`：UMG 界面蓝图的控件树、绑定属性与嵌套子界面。
- `protocol`：`cs_balatro.proto` 的总览与逐条 message 定义。
- `assets`：PNG 图片清单（逻辑名、尺寸、体积、包内相对路径）。
- `overview`：资源包总览与检索说明。

`knowledge search` 的 `--category` 过滤类别，`--topic` 过滤子类别（如 `c_zh`、`小丑`、`配置表:p_balatropveleveltable`），`--json` 输出含完整正文的 JSON 列表；`knowledge get <分块 id>` 取单块原文，`outline` / `stats` 查看分类统计与 manifest。脚本没有实现完整 Lua 反编译器：知识库给出行号、原型结构、常量与字节码反汇编作为证据，源码级语义需结合反汇编推断，不做臆测；界面蓝图不含本地化文案，文案通过文本 ID 在文本表中查；同一文本 ID 的异文不做取舍。`knowledge/` 里的游戏文案与界面文本属于游戏本体，原始素材与构建产物都不要提交到仓库。

## 使用 MCP 调试

源码运行默认启用内置 MCP 服务，发布包默认关闭。它只监听 `127.0.0.1`，每次启动的端口和一次性 bearer token 会写入 `logs/mcp/connections/<pid>-<port>.json`，端口可在主配置中修改。MCP 能读取画面、执行代码和发送输入，请勿把 token 或连接文件交给不可信的人。

仓库提供了封装客户端：

```powershell
.\.venv\Scripts\python.exe tools\mcp_call.py servers
.\.venv\Scripts\python.exe tools\mcp_call.py tools
.\.venv\Scripts\python.exe tools\mcp_call.py tasks
.\.venv\Scripts\python.exe tools\mcp_call.py call screenshot
'{"source": "(self.width, self.height)"}' | .\.venv\Scripts\python.exe tools\mcp_call.py call run_code -
'{"task_ids": ["src.tasks.AutoEstateTask.AutoEstateTask"]}' | .\.venv\Scripts\python.exe tools\mcp_call.py call reload_tasks -
.\.venv\Scripts\python.exe tools\mcp_call.py wait <run_id>
```

使用要点：

- Windows PowerShell 5.1 可能吞掉内联 JSON 的双引号。带参数的工具调用请从标准输入传入 JSON，或写入 UTF-8 文件后使用 `@args.json`；`screenshot` 等无参数调用可以省略参数。
- `run_code` 的 `source` 是模块级代码，不能在顶层写 `return`，最后一个表达式就是返回值。`self` 是新的任务实例，修改 `self.config` 只影响本次调用；`ocr()` 等异步方法需要 `await`。
- `reload_tasks` 接收 `tasks` 输出的完整 ID（`模块.类`），不是短类名。新增任务注册或配置结构变化仍需重启应用。
- 有一次性任务已启用、排队或正在运行时，新的 MCP `run_task`、`run_code` 或 `reload_tasks` 会返回执行器忙碌，不会停止该一次性任务，也不会切换游戏窗口；请先在界面里关闭该任务开关。触发任务不会阻止 MCP 接入：MCP 占用执行器期间，框架会暂停正在运行的触发任务，并释放自动战斗按住等持续输入、阻止触发任务重新按下，释放后按原开关恢复，不会关闭触发任务；准备和运行 MCP 探测时也不会启动、恢复或拉前游戏窗口。一次只能运行一个 run。`stop_task` 结束当前 MCP 运行；`exit_process` 会退出整个应用并关闭界面，请谨慎使用。
- 查看原始画面使用 `screenshot`，查看完整日志请读取 `get_run_status` 返回的 `log_path` 指向的 `run.log`。MCP 运行期间不要用桌面自动化同时操作同一个窗口。
- 真机 WGC 抓屏和默认的 Pynput/PyDirect 前台输入需要在普通用户的交互桌面会话中运行，运行时游戏需处于前台。纯 `PostMessage` 输入也有同样要求，且不能用于历练分类页签或自动战斗；实验性的 `CursorSyncBackground` 可在游戏不位于前台时尝试辅助战斗与自动历练，但尚未在真机确认游戏接受全部后台输入；其中转视角和走路的导航步骤会先把游戏切回真实前台并占用键鼠，无法切回时任务报错停止；游戏已经在前台时，鼠标点击/按住/滚轮会自动改走真实鼠标回落。ChildSession 子会话方式需要先在 Windows 中启用子会话并以 Windows 账号登录，由子会话代理截屏和发送键鼠；没有可用的子会话或游戏时只能用离线替身后端测试，不能当作真机验证。受限沙箱、低权限子进程或无桌面的 CI 不能用于真机键鼠验证。
- 调试和验证优先使用内置 MCP，不要另外编写直接启动 `init_ok` 的探测脚本。

## 多语言与文档

修改任务名称、设置说明或用户可见文案时，同步更新 `i18n/zh_CN/LC_MESSAGES/ok.po` 和 `i18n/en_US/LC_MESSAGES/ok.po`，再重新生成对应的 `ok.mo`。可以使用以下命令检查遗漏：

```powershell
.\.venv\Scripts\python.exe .agents\skills\ok-script-i18n\scripts\task_i18n_helper.py check --i18n i18n
```

任务类、日志和保存的报告以英文作为稳定的规范文本；配置键、选项值和内部状态也不要为了界面显示而改写。简体中文界面由 `src/task_ui_i18n.py` 在显示层翻译：启动入口安装只处理任务 `app` 上下文的 Qt 翻译器，任务通过 `LocalizedTaskMixin` 仅在界面边界翻译校验结果，目录未收录的动态通知由该模块的规则处理。英文界面保持原文。新增任务须继续继承带该混入的基类；新增可见文案时同时更新两份 gettext 目录，并为需要拼接数值或异常类型的动态通知补充 `tests/TestTaskUiI18n.py` 中的用例。

文档变更需要同步更新 `README.md`、`README_en.md`、`docs/*.md` 和 `docs/en/*.md`；调整导航时检查 `docs/mkdocs.yml`。写完后运行严格构建，确保没有失效链接、缺失锚点或只更新一种语言：

```powershell
.\.venv\Scripts\python.exe -m mkdocs build --strict
```

## 打包、更新与发布

- `pyappify.yml` 定义 Windows 独立包、随包 Python、图标以及 GitHub Releases 与 Mirror 酱更新源。`pyappify` 是运行时组件，本地没有独立打包 CLI，不支持 `python -m pyappify`。
- 发布版版本号在运行时解析：`use_git_url: true` 会克隆标签对应的仓库，工作流对工作区 `src/config.py` 的改写不会进入安装包。`src/config.py` 保留 `version = "dev"` 作为源码标记；打包运行时通过 `pyappify.is_package_install()`（HTTP/ZIP 包）或 `pyappify.updates.uses_launcher()`（Git setup 启动器）识别发布版，并读取 `pyappify.app_version` 作为版本号。发布版因此不会启用仅限源码的开发 MCP，也不会套用源码任务栏身份；源码运行仍保持 `dev`。
- 自更新安装包必须使用 Git 源构建：`pyappify.yml` 的每个 profile 都要配置与 `update.sources` 一致的公开 HTTPS `git_url`（本仓库为 `https://github.com/yiboTvT/ok-spa.git`），`.github/workflows/build.yml` 的打包步骤要保持 `use_git_url: true`。不要省略 `git_url` 或设置 `use_git_url: false`：Action 会改为打包本地单提交快照，删除快照仓库的 `origin` 并清空 `app.json` 的 `git_url`，生成的安装程序只能看到打包时的版本，启动器和软件内更新都会失效。`package_update: true` 为全量压缩包和新的 HTTP setup 提供基于 `pyappify-package.json` 的包更新路径，但不能修复从旧 setup 安装的离线 Git 快照。已发布的旧安装器不会自动获得构建配置修复，需手动安装一次修复后的安装包。
- 版本号约定：正式版标签用 `vX.Y`（也兼容三段 `vX.Y.Z`），例如 `v0.15`；对应测试版领跑在该正式版之前，不换基础版本号，直接追加 `betaN`，例如 `v0.15beta1`、`v0.15beta2`，序号只增不重置。排序为 `v0.14 < v0.15beta1 < v0.15beta2 < v0.15 < v0.16beta1 < v0.16`。下一次正式版按最后一段递增（`v0.15` → `v0.16`）。工作流会把 `betaN` 标签自动标记为 GitHub Pre-release，默认自动更新只接收正式版；客户端启动时会修正 PyAppify 对测试版的比较与排序，使测试版排在同号正式版之前。已安装 `v0.15` 时不会把旧测试版 `v0.15beta1` 推荐为更新；已安装 `v0.15beta1` 时会收到正式版 `v0.15` 或下一版本线的测试版更新。旧式 `v0.1.4-beta.1` 只作历史记录保留。
- 推送 `v*` 标签后，`.github/workflows/build.yml` 会运行测试，并固定使用 `ok-oldking/pyappify-action@b5cdc88a19d855e43e60810f1d93e1638f991323`（`version: v2.0.1`）打包。打包步骤设置 `build_setup: true`、`package_update: true`、`use_git_url: true`，生成原版 Git setup、带 `-http-update` 的 HTTP setup、全量 ZIP 和更新元数据。HTTP setup 将依赖与更新元数据记录在 `pyappify-package.json` 中，通过 HTTP 获取依赖和更新，不要求本机安装 Git/pip；两种 setup 使用不同的入口和卸载项，必须安装到独立目录。源码运行不会自动更新。
- 打包后、生成增量补丁前，工作流运行 `python test_http_setup.py pyappify_dist`。脚本确认原版 Git setup 含 Git 仓库与 pip，并检查 HTTP setup 不含 Git 仓库、入口文件与更新源完整、包清单与全量 ZIP 一致、文件哈希匹配；在管理员权限下还会启动安装后的探测入口，核对版本、profile、包更新模式与更新源。若在非管理员环境运行，脚本仍检查包内容，但跳过实际启动探测。
- 打包完成后，工作流会运行 `tools/build_incremental_updates.py`：读取本次全量包内的文件清单，通过 GitHub API 找到最近 10 个可用的旧版本发布，并用范围请求只读取旧全量包内的清单，为每个旧版本生成 `*-patch-<新版本>-from-<旧版本>.zip`。补丁包只包含新增和修改的文件及 `changes.json`；如果补丁不会比全量包小，则不为该版本写入补丁。生成的补丁和校验信息会写入更新索引的 `deltas`，并随 Release 一起发布。
- 发布步骤之前，工作流会运行 `tools/verify_release.py --dist pyappify_dist --index pyappify_dist/ok-spa-win32-Global-update.json --expect-version "<标签>"` 校验真正要上传的产物：更新索引与嵌入清单的版本一致、全量包和每个补丁的大小与 SHA-256 与索引相符、压缩包可读且清单列出的文件内容一致、没有混入 `configs/`、`logs/`、`reports/`、`screenshots/`、`cache/`、`site/` 等本机产物，并且每个补丁确实比全量包小。校验失败会让工作流在该步骤停止，不会发布。也可以用同一命令在本地检查 `pyappify_dist/` 中的构建结果。
- 现有 PyAppify 更新器会优先选择 `deltas` 中 `from` 与已安装版本清单一致的补丁包，下载后校验 SHA-256 和基础文件，再替换变更文件；校验失败或没有匹配补丁时自动回退到按需读取或全量下载。旧版本没有补丁条目也能正常更新，因此客户端无需另写一套更新器。自定义 GitHub 镜像站同样作用于补丁下载。
- 发布前应确认真实版本变更和可下载的 Release 资产，不要伪造版本号或随意创建标签。
- 从 GitHub 下载较慢时，用户可在**关于 → App update**的**自定义GitHub镜像站(可选)**中配置；检查版本列表仍会访问 `api.github.com`。对应设置保存在 `configs/update_mirror.json`，也可用环境变量 `OK_SPA_UPDATE_MIRROR` 指定。`src/update_mirror.py` 将更新源路由改为自动选择：有 Mirror 酱 CDK 时优先 Mirror 酱，失败后回退 GitHub；没有 CDK 时只走 GitHub，经自定义镜像站（若已配置）或直连。`src/update_source_ui.py` 将 CDK 输入、保存和购买按钮合入应用更新卡片，不再显示独立更新源栏或手动选择器；无 CDK 时不显示 Mirror 酱所需的提示，也不查询或尝试 Mirror 酱。
- 源码运行由 `src/dev_update_source.py` 接入同一套自动更新源检查体验：仅在 `pyappify.is_package_install()` 为假时，把发布包的自动路由、Mirror 酱 CDK 校验／保存和版本列表查询适配到源码模式。CDK 保存在 `configs/dev_update_source.json`，也可用 `PYAPPIFY_MIRRORCHYAN_CDK` 提供；旧的 `PYAPPIFY_UPDATE_SOURCE` 与已保存的手动选择不再生效。Mirror 酱版本查询使用与 `pyappify.yml` 一致的 `rid: yiboTvT_ok-spa` 和 `os: win`，不携带 CDK，不占用每日下载次数；查询通道随“检查测试版本”选择：不勾选只查询 stable，勾选时同时查询 stable 与 beta 通道并合并列表；查询失败时与发布包一样回退到 GitHub 列表。该适配只绕过 UI 的源码门禁，不伪装成已安装包，也不替换 `update_to_version`，所以源码升级仍由原有 Git 更新流程执行，不会下载或应用发布包。CDN 的未鉴权发布说明可能只是占位提示；不要提交包含 CDK 的本地配置。
- 每个发布标签的更新日志放在 `.github/release-notes/<标签>.md`，构建工作流在打包前检查该文件存在且非空，并由 Release 步骤将该文件作为正文上传；缺少当前标签的文件会直接失败，不再复用上一版的内嵌文案。每条更新公告都必须保留下载指引、交流群和带来源标记的 Mirror 酱入口。发布前需在上游仓库配置 Actions Secret `MirrorChyanUploadToken`。Release 附件上传完成后，构建工作流会触发上传，将推荐给用户的 HTTP setup（`win/x64`）和全量 ZIP（`win`，架构留空）同步到 Mirror 酱的 `yiboTvT_ok-spa`。应用内更新使用 ZIP，补丁和更新索引保留在 GitHub。发布说明由 `MirrorChyan/release-note-action` 从 Release 正文同步；修改 Release 正文会触发 `release` 的 `edited` 事件，也可用 `gh workflow run mirrorchyan_release_note.yml --ref main -f tag=<标签>` 手动同步，而应用通过未携带 CDK 的版本接口读取说明时可能得到占位内容。
- GitHub 推送受限时，可使用 `gh api` 或等价的认证方式。不要为此改写提交历史或泄露凭据。

### 更新器契约守卫（pyappify 1.0.30）

`src/update_mirror.py::install_update_mirror()`、`src/update_versions.py::install_update_versions()` 与 `src/dev_update_source.py::install_dev_update_source()` 在替换 pyappify 成员前，会通过 `src/pyappify_contract.py` 核对已安装 `pyappify` 版本恰为 `1.0.30`，并核对被替换成员、所消费辅助函数与 ok-script 更新界面的存在性和签名。版本不符、成员缺失或签名漂移时记录 `... contract mismatch` 错误并整组跳过：安装函数返回 `False`，不写入任何上游成员，也不把适配器标记为已安装，界面与更新行为回退到上游原版。`install_update_source_ui()`、`install_update_mirror_ui()`、`install_update_changelog_ui()` 只改 ok-script 界面，归[UI 补丁清单与契约守卫](#ui-patch-inventory)管理。`tests/TestPyappifyContracts.py` 覆盖真实安装契约、版本/成员/签名漂移判定、失败关闭与经 facade 的幂等安装。

| 适配器与被替换成员 | 为什么必须替换（pyappify 1.0.30 核实依据） | 影响范围 | 上游 issue 状态 | 移除条件 |
| --- | --- | --- | --- | --- |
| `src/update_mirror.py::install_update_mirror()`：`package_update._open`、`package_range.RemoteFile._open`、`package_update._ordered_sources`（并读取 `package_update._cdk` 与 `SOURCE_*` 常量） | 1.0.30 没有镜像或路由扩展点：`package_update._open` 直接调用 `urllib.request.urlopen`，`RemoteFile._open` 优先复用缓存的重定向签名 CDN 地址，两者都不经过可配置的 URL 重写；`_ordered_sources(app_dir, sources)` 只按 `PYAPPIFY_UPDATE_SOURCE` 或 `update-settings.json` 的 `source` 手动选择排序，不读取 CDK，而 `_sources` 会把保存了 `mirrorchyan_rid` 的源追加进候选，无 CDK 时仍会查询并尝试 MirrorChyan（实测无手动选择时返回 `['github','mirrorchyan','http']`）。ok-spa 需要“有 CDK 时 MirrorChyan 优先、失败回退 GitHub；无 CDK 时只走 GitHub（可经自定义镜像）”。 | 仅应用内更新的版本索引与包下载路由（全量、增量补丁与分段读取）；不改变下载后的 SHA-256、基础文件校验和补丁回退逻辑，不改变安装与发布流程。 | 未提交；自动选源与自定义 GitHub 镜像属于 ok-spa 产品策略，pyappify 1.0.30 无公共路由扩展点，本仓库未接入 pyappify 的上游 issue 跟踪。 | pyappify 提供公共的更新源排序与 HTTP 请求/镜像扩展点后，删除对应替换。 |
| `src/update_versions.py::install_update_versions()`：`versions.is_greater_version`、`versions.sort_version_tags`，并同步 `pyappify` 与 `package_update` 中的同名绑定（读取 `versions.version_tag_key`、`package_update._relation`、`_entries`）；另包装 `package_update.get_version_list`、`_mirrorchyan_versions`、`_mirrorchyan_query`、`_package_plan` 以接入 Mirror 酱 beta 通道 | 1.0.30 的比较与排序只理解旧式带分隔符的 `vX.Y.Z-beta.N` 测试版标签；ok-spa 的 `v0.15beta1` 是追加式标签。实测原版 `is_greater_version('v0.15beta1','v0.15')` 与反向均为 `False`；`sort_version_tags(['v0.15','v0.15beta2','v0.15beta10','v0.15beta1','v0.16','notes'])` 返回 `['v0.16','v0.15','v0.15beta10','v0.15beta2','v0.15beta1']`，稳定版排在测试版前；`version_tag_key('v0.15beta1')=(0,15,0,0,2,1,'')` 被当成旧式 beta，与 `v0.15` 的 `(0,15,0,0,5,-1,'')` 关系相反。客户端需把 `v0.15beta1` 识别为同号正式版 `v0.15` 之前的测试版，排序为 `v0.14 < v0.15beta1 < v0.15beta2 < v0.15 < v0.16beta1 < v0.16`；更新卡片只把 `relation` 为 `newer` 的标签视为可用更新，因此已装正式版时旧 beta 只可手动降级，不会提示更新，已装测试版时同号正式版和下一版本线的新测试版才是更新。另外 1.0.30 的 `get_version_list(release_only=False)` 在 MirrorChyan 路线仍只固定查询 stable 通道，列表检测不到 beta，下载测试版目标也不会切换到 beta 通道；ok-spa 按 `release_only` 在查询 stable 时合并 beta 通道的版本列表，并让测试版目标走 beta 下载通道。 | 更新卡片的版本关系判定、版本列表与更新说明排序，以及 Mirror 酱路线下测试版的列表检测与下载通道；不生成或改写标签，不改变发布流程，GitHub 路线是否展示测试版仍由未改动的 `is_release_version` 与 Pre-release 标记控制。包装只在进程内生效，Git-setup 启动器在进程外查询版本，不受影响。 | 未提交；追加式 beta 版本号是 ok-spa 既有发布约定，上游没有对应格式，且 MirrorChyan 通道需要 beta 列表支持，本仓库未接入 pyappify 的上游 issue 跟踪，先在本表记录。 | pyappify 原生支持 `vX.YbetaN` 的比较与排序、并按测试版选项查询 MirrorChyan beta 通道后删除。 |
| `src/dev_update_source.py::install_dev_update_source(rid)`：`pyappify.get_update_sources`、`set_update_source`、`set_mirrorchyan_cdk`、`set_mirrorchyan_rid`、`check_mirrorchyan_cdk`、`get_version_list`；`ok.ui.qt.about.MirrorChyan.setup_mirrorchyan` 与 `AboutTab.setup_mirrorchyan`（消费 `package_update._mirrorchyan_query`、`_note_lines`、`_entries`、`_process._raise_if_exit_requested` 与 `MIRRORCHYAN_*` 常量） | 1.0.30 的更新源读写绑定到安装包目录与 `update-settings.json` 的手动 `source`，`get_version_list` 依赖打包清单；`check_mirrorchyan_cdk(rid=...)` 构造的查询不含 `os`，MirrorChyan 对缺少 `os` 的探测返回 8001，而且读取的是打包版本而非当前源码版本；`ok.ui.qt.about.MirrorChyan` 在源码模式下由 `is_pyappify_disabled()` 隐藏。ok-spa 源码运行需要同一套自动更新源检查体验，同时不伪装成已安装包、不替换 `update_to_version`，因此仅在 `pyappify.is_package_install()` 为假时替换这些入口：使用与 `pyappify.yml` 一致的 `rid: yiboTvT_ok-spa`、`os: win` 与不带 CDK 的版本查询，CDK 独立保存在 `configs/dev_update_source.json`；版本查询不勾选“检查测试版本”时只查 stable，勾选时合并 stable 与 beta 通道。 | 仅源码 checkout 的更新源检查与 CDK 校验/保存界面；发布版（`is_package_install()` 为真）不安装；不改变 Git 更新流程，不下载或应用发布包。 | 未提交；绕过 UI 源码门禁是 ok-spa 开发体验需求，发布包行为不受影响，pyappify 未提供源码模式更新源扩展点，本仓库未接入其上游 issue 跟踪，以本表记录。 | pyappify 或 ok-script 提供官方源码模式的更新源检查扩展点后删除。 |

## PR 的 AI 初审

`.github/workflows/pr_agent_first_pass.yml` 用 [The-PR-Agent/pr-agent](https://github.com/The-PR-Agent/pr-agent)（钉在 v0.51.0 的提交）在每次向 PR 推送新提交时跑一遍浅层初审。它只维护一条汇总评论：不投 approve / request-changes，不刷行内评论，也不改 PR 分支。工作流用 `pull_request_target` 读取仓库 Secret，但没有 checkout，PR-Agent 只通过 GitHub API 读 diff，不会执行 PR 里的代码。草稿和机器人推送会跳过，同一 PR 的新推送会取消上一轮还没跑完的初审。


公开仓库上 GitHub 默认会拦截 `pull_request_target`：仓库需要在 Settings → Actions → Policies 配置一条生效中的 Actions policy，只对 `.github/workflows/pr_agent_first_pass.yml` 和 `.github/workflows/issue_closing_reminder.yml` 允许 `pull_request_target` 事件（本仓库已配置）；缺少这条策略时运行会在启动前以 `startup_failure` 失败，不会创建 job，也不会留下评论。Fork 后自建仓库或重命名这两个工作流时同样需要更新这条策略。
工作流按 OpenAI 兼容协议调用蚂蚁数科 MaaS 端点（`https://maas-api.antdigital.com/v1`）上的 `deepseek-v4.1-flash-1214` 模型；需要在仓库 Settings → Secrets and variables → Actions 配置 `ANT_MAAS_API_KEY`，未配置时工作流只给一条警告并跳过，不会失败。正式结论仍由维护者（或定时深审任务）给出；深审前先读这条初审评论，避免重复它已指出的问题。换模型、换端点或改初审提示词时改工作流里的 `CONFIG__MODEL`、`OPENAI__API_BASE`、`PR_REVIEWER__EXTRA_INSTRUCTIONS` 等环境变量；端点、密钥等主机配置以及环境变量优先级都高于 PR 分支里的 `.pr_agent.toml`，不要靠提交配置文件来调。初审评论整体使用简体中文：工作流设置 `CONFIG__RESPONSE_LANGUAGE=zh-CN`，模型输出与 PR-Agent 固定文案（标签、状态行、已解决条目等）都走中文，标题由 `PR_REVIEWER__REVIEW_HEADING` 指定；改回英文只需把前者改回 `en-US`。无论模型怎么回，初审都只给建议，正式结论仍由维护者给出。单次模型请求超时由 `CONFIG__AI_TIMEOUT` 设为 300 秒（PR-Agent 默认 120 秒），避免 diff 较大的 PR 生成不完；工作流没有配置回退模型，超时后仍会失败。

## Issue 关联与自动关闭

PR 完整解决某个 issue 时，请在 PR 描述里写 `Closes #N`；`Fixes #N`、`Resolves #N` 及对应的过去式也受支持，多个 issue 需为每个各写一次完整关键词（如 `Closes #12, closes #13`）。GitHub 只在 PR **合并进默认分支**时解析描述里的关闭关键词并自动关闭对应 issue；只写 `Part of #N`、`Related #N` 或正文提到 `#N` 都不会关闭。`Part of #N` 只用于确实只完成部分工作的 PR，完整交付时不要使用。

`.github/workflows/issue_closing_reminder.yml` 会在 PR 描述（`opened` / `reopened` / `edited` / `ready_for_review`）引用了本仓库仍打开的 issue、却没有用关闭关键词覆盖它时，在该 PR 上维护一条中文提醒评论（同一 PR 只保留一条）；把描述改成 `Closes #N` 后提醒会自动更新或删除。它只处理目标分支为默认分支且非草稿的 PR，以 `pull_request_target` 触发并显式 checkout 默认分支，只执行默认分支上的 `tools/issue_link_reminder.py`，不读取或执行 PR 分支的代码；公开仓库需要把该工作流加入上述 Actions policy 的允许路径。

## 冷启动热更新恢复

点击官方启动器「开始游戏」后，冷启动恢复会短暂观察热更新提示。策略集中在 `src/hot_update.py::recover_hot_update`：单飞、拒绝歧义或无法确认的目标、最多两次前台确认点击、旧进程未退出绝不接受重启、最多一次有界补拉起。`src/startup_recovery.py` 负责短宽限内的轮询并通过回调注入启动器操作，避免与 `src/quick_launch.py` 形成循环导入；启动器点击与游戏窗口确认复用 `src/compat/ok_script/screen_click.py` 和 `launcher_click.py` 的前台校验，不提供后台输入回退。`src/game_process_lease.py` 用 PID、创建时间和可执行文件记录本进程实际点击并成功就绪的游戏；未知存活状态不得当作旧进程已退出。`src/compat/ok_script/startup_ocr.py` 在 executor 尚未 `start()`（仍处于暂停）的启动前阶段直接通过其公开的 capture method 取一帧，并用默认 OCR 引擎识别；不得调用启动前会等待暂停解除的 `next_frame`，采集或解析失败时按未确认处理。离线单测使用模拟进程、窗口、时钟与输入，不代表真机或打包宿主验证。

## 实验性物理鼠标屏蔽

`src/compat/ok_script/mouse_suppression.py` 是默认开启、可在设置中关闭的项目级适配。核实基线为 `ok-script==3.0.31`：其 `PynputInteraction`/前景会话只负责通过公共 `executor.interaction` 发送输入和提交前检查，没有提供「在一次已签发票的点击发送期间暂时屏蔽真实物理鼠标事件」的公共接口或扩展点；`ReleaseCancellation` 也无法让框架的前景安全检测阻止人工鼠标事件抢占同一窗口。因此本适配只在 `foreground_click.py` 的历练受控点击路径接入：仍由公共 `task.click` 完成点击，开关通过 `BaseTask.get_global_config` 读取 `src/config_options.py` 的 `ConfigOption`，强制释放复用 `forced_release` 钩子；不 monkeypatch ok-script 的输入或调度，也不改动独立后台/ChildSession 分支。若上游提供等价的公共手势隔离 API，应删除该适配并迁移到框架入口。

该模块的可验证约束：默认开启，读取失败/非布尔 `True` 按关闭处理（安全方向）；环境变量 `OK_SPA_MOUSE_SUPPRESSION` 只可应急关闭；仅在拿到一次点击票据后尝试安装 `WH_MOUSE_LL`，活动预算上限 `MAX_GUARD_SECONDS=0.2`，唤醒/卸载确认各有界超时。驱动器只观察或吞放事件，不注入、不合成；带 `LLMHF_INJECTED`/`LLMHF_LOWER_IL_INJECTED` 的鼠标事件、键盘和非鼠标消息放行，活动期间新吞下的按钮成对跟踪，保护前已按下或无记录的抬起永不吞。热路径/等待出错 fail-open，但点击前若已取消必须抛 `MouseSuppressionCancelled` 且不再发送；钩子不可用/未就绪则记录保护不可用并按原安全检查走普通点击。点击交付后保护到期或被取消不重试，卸载确认前不执行点击后等待；卸载或停止失败标记 `failed`/`unhook_confirmed=False`，不能显示为已成功释放。活动中的取消事件同时用于 `forced_release` 等待，避免释放按住的键鼠与吞事件重叠；这些路径都有离线测试。

**验证边界**：`tests/TestMouseSuppression.py` 用假钩子驱动和假任务/票据覆盖状态、事件、回退、取消防护与 `foreground_click` 接入；旧回归和全量仍须运行。它们不向真实 Windows 安装低级钩子，不注入真实实体键鼠，也不验证游戏接收点击，因而**不能证明** `WH_MOUSE_LL` 在真实杀毒/权限环境、实际鼠标硬件或游戏前台焦点下的行为；需在普通用户交互桌面手动开启该设置并以真实鼠标验证，当前不能声称已真机验证。

## 提交前检查

确认 `git status` 只包含预期的源码、测试、文案和文档修改，不提交运行产物或个人配置。运行 `tools/check.py` 或上面的三项独立检查，并确认中文和英文用户文档内容一致。许可证全文见 [`LICENSE`](https://github.com/yiboTvT/ok-spa/blob/main/LICENSE)，第三方来源和原始许可见 [`third_party/`](https://github.com/yiboTvT/ok-spa/tree/main/third_party)。
