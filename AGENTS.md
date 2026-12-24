# ok-spa 开发约定（给 AI 编码代理）

本项目是《白银之城》的 ok-script 3.x 视觉自动化助手：Python 3.12、PySide6 桌面壳、AGPL-3.0-or-later。

## 开发期必须使用项目 MCP

从 2026-12-15 起，所有开发期探测、真机截图/OCR 观察、任务试跑与状态查询都走 ok-script 内置 MCP，不再用 CUA 去点运行中的 ok-spa，也不要直接另起 `init_ok` 探测脚本。

1. 项目配置 `src/config.py` 的 `mcp.enabled` 默认为 `True`，服务只绑定 `127.0.0.1`，端口记录在 `logs/mcp/connections/<pid>-<port>.json`，带一次性 bearer token；`logs/` 已 git 忽略。
2. 启动/重启 GUI 后（在普通用户上下文运行，保证 WGC 与 Pynput 可用），用本仓库封装客户端连接：

   ```powershell
   .\.venv\Scripts\python.exe tools\mcp_call.py servers
   .\.venv\Scripts\python.exe tools\mcp_call.py tools
   .\.venv\Scripts\python.exe tools\mcp_call.py skills develop
   .\.venv\Scripts\python.exe tools\mcp_call.py tasks
   .\.venv\Scripts\python.exe tools\mcp_call.py call screenshot
   '{"source": "(self.width, self.height)"}' | .\.venv\Scripts\python.exe tools\mcp_call.py call run_code -
   '{"task_ids": ["src.tasks.AutoEstateTask.AutoEstateTask"]}' | .\.venv\Scripts\python.exe tools\mcp_call.py call reload_tasks -
   .\.venv\Scripts\python.exe tools\mcp_call.py wait <run_id>
   ```

   `run_code` 的 `source` 是模块级代码，不要在顶层写 `return`；把要返回的值写成最后一个表达式。`task_ids` 用 `tasks` 输出里的完整 ID（`模块.类`），不是短类名。

   Windows PowerShell 5.1 把内联 JSON 传给原生 exe 时会吞掉双引号：带参数的工具调用请用管道传给 `-`（从 stdin 读 JSON），或把 JSON 写进 UTF-8 文件后用 `@args.json`；只有无参数工具（如 `screenshot`）可直接省略参数。

   完整工具说明见 `.venv/Lib/site-packages/ok/agent_resources/docs/mcp.md`，开工前先 `tools\mcp_call.py skills develop`。
3. 改了任务 Python 代码后调用 `reload_tasks`（传准确 task_ids），再 `run_code` 验证；新增任务注册或配置结构变更要重启 App 才会出现。
4. `run_code` 的 `self` 是全新的任务实例：注入模拟器/修改 `self.config` 只影响本次调用；`ocr()` 等异步方法要 `await`；需要看原始画面用 `screenshot`，需要完整日志用 `get_run_status` 返回的 `log_path` 读 `run.log`（`get_run_status` 本身返回 JSON 文本）。
5. `run_task` / `run_code` 执行期间一次性任务会停、触发任务会暂停，结束后恢复；一次只跑一个 run。`stop_task` 停 run，`exit_process` 才退整个 App（会关闭用户界面，尽量别用）。不要并发调用 MCP 与 CUA 操作同一个窗口。

无 MCP 时的保底验证（CI/无游戏环境）：用 `TaskTestCase` + `tests/images/` 里的真实截图测试任务逻辑，用 mock 替换输入/帧源；不要把向真实游戏发送键鼠的测试放进 unittest。本机普通用户权限启动快捷方式（桌面 `ok-spa.lnk`）才能用 WGC 抓屏和 Pynput/PyDirect 前台输入；DSH 的 `.venv` 子进程是 Low IL，不能用于真机取景/点击验证。

## 代码与配置

- **现成成熟项目优先**：如果需求已有成熟、活跃的现成项目、库或工具能满足，优先直接使用，不要自己手搓重复实现；引入前核对许可证兼容性（AGPL-3.0-or-later）、维护状态与项目框架约束，只有在现成方案确实不适用时才自行实现，并在说明中写明原因。
- **ok-script 框架优先（强制）**：新增或修改任务与功能前，先核对 ok-script 的公共能力（`BaseTask` / `TriggerTask` 生命周期与调度、`TaskExecutor`、任务配置、截图与帧源、OCR、模板匹配、键鼠输入、等待与轮询、停止与焦点处理、通知、日志、i18n、界面扩展点）以及仓库已有公共封装（如 `ForegroundSession`、`src/compat/ok_script`），能在框架内完成的不得在项目里重写。不得在任务或仓库内另起一套与框架并行的调度、轮询、状态机、输入、识别或配置机制，也不得用 monkeypatch、绕过公共接口或直接操作底层设备来规避框架检查。只有经核实公共能力确实无法满足需求时，才允许新增项目级适配：必须在 PR 中列出核实依据（具体框架版本、缺失的公共 API/扩展点或行为限制）与影响范围，优先收敛到 `src/compat/ok_script` 等既有兼容入口并配契约守卫与回归测试。评审时把无依据的重复实现、绕过框架和扩大私有接口依赖视为阻塞问题。
- 任务：`src/tasks/`，`ok`（`ok-script==3.0.31`，与 `requirements.txt` / `pyproject.toml` 固定版本一致）提供 `BaseTask` / `TriggerTask`；任务配置默认值放任务类 `default_config`，`config_description` 提供中文帮助；名称与配置文案走 gettext（`i18n/zh_CN`、`i18n/en_US` 的 `ok.po`，改完用 polib 重新生成 `ok.mo`，并跑 `.agents/skills/ok-script-i18n/scripts/task_i18n_helper.py check --i18n i18n`）。
- 注册：手动任务在 `src/config.py` 的 `onetime_tasks`，触发任务在 `trigger_tasks`；`trigger_branch` 用于触发任务列表内的折叠分支（当前「辅助战斗」含自动战斗、自动化解、自动闪避）。框架的 `group_name` 会生成顶层标签，不用于此分支。
- 视觉/坐标：优先用相对比例区域，按真实游戏截图校准。**开发、截图、标注与测试以 16:9 为主**（首选 2304×1296，兼容 1920×1080 与不低于 1280×720；禁止用 16:10 截图简单拉伸后冒充 16:9 样本）；16:10（2304×1440 等，不低于 1280×800）仅作历史兼容，旧的 16:10 模板在重新拍摄/标定前按未适配 16:9 处理。
- 输入：默认使用 `Pynput` → `PyDirect` 真实前台键鼠，任务 `on_run` 会按原流程把游戏窗口带到前台；自动战斗、化解、闪避依赖这条前台路径，不要改成全局后台输入。真机验证表明 `PostMessage` 只能发送部分键盘消息和部分普通点击，无法切换历练分类页签，且会让依赖真实前台输入的辅助战斗失效。历练分类页签点击在默认前台后端下由 `src/foreground_click.py` 经 ok-script 公共 `task.move`/`task.click`（即 `executor.interaction` 的前台点击）发送，并拒绝失焦、任务停止、用户占用输入与目标遮挡；遮挡判定依赖 `src/compat/ok_script/window_probe.py` 的只读探针（ok-script 3.0.31 无公共命中测试 API）。显式选择实验 `PostMessage` 后台后端时不会向历练界面发送点击，而是直接拒绝并提示改用默认前台键鼠或 ChildSession 子会话输入。游戏窗口仍需正常显示；取证或点击测试不得擅自干扰用户键鼠与已启用任务。
- 触发任务：`TriggerTask` 由框架按 `trigger_interval` 周期调用 `run()`，返回真值视为已触发；`_enabled` 由 UI 开关写入 `<config_folder>/<TaskId>.json`。OCR 提示词列表在 `default_config` 里，跨语言 UI 只需增删提示文本。
- 文档同步：改功能要同时更新 `README.md`、`README_en.md`、`docs/*.md` 与 `docs/en/*.md`、必要时 `docs/mkdocs.yml`；站点是双语 mkdocs-material，构建必须 `python -m mkdocs build --strict` 通过。

## 检查与提交

- **每次修改后提交**：每次修改本项目后都要做一次 `git commit`，提交信息简述本次改动；只暂存本次任务相关的文件，不要广泛 `git add -A`，提交前用 `git status` 确认没有混入运行产物或无关改动。
- **复杂任务拆解派发**：遇到复杂任务时，先自动拆解成可独立完成的子任务，再派发给子智能体执行；主智能体负责协调、整合结果、复核最终 diff 并运行相关测试。

迭代时只跑相关用例（通常几秒），不要每次改动都全量；提交 / 开 PR 前再跑一次全量门禁：

```powershell
# 迭代：按测试文件名片段、测试文件、源码模块或工作区改动筛选
.\.venv\Scripts\python.exe run_tests.py HotelEngine
.\.venv\Scripts\python.exe run_tests.py tests\TestHotel.py
.\.venv\Scripts\python.exe run_tests.py src\hotel\engine.py
.\.venv\Scripts\python.exe run_tests.py --changed
.\.venv\Scripts\python.exe run_tests.py --list Hotel   # 只列出会跑哪些文件

# 提交前门禁：全量测试 + i18n 校验 + 严格文档构建
.\.venv\Scripts\python.exe tools\check.py
```

`run_tests.py` 无参数仍是全量测试；带筛选参数时只跑选中的测试模块，选择器没匹配到任何测试会以退出码 2 报错，不会静默通过。源码路径按“测试文件是否 import 或直接提到这个模块”匹配，不做传递闭包；改公共基础模块（如 `src/compat/ok_script`、`src/config.py`、`src/click_timing.py`）或跨模块重构时直接跑全量。`tools/check.py` 依次跑全量测试、i18n 校验和 `mkdocs build --strict`。提交前检查 `git status`，不要提交 `.venv/`、`cache/`、`logs/`、`screenshots/`、`site/`、`configs/` 等运行产物。许可证 AGPL-3.0-or-later 已写入 `LICENSE`。远端 GitHub 访问受限时可使用 `gh api` 上传；不要伪造版本号或发布 tag。

## 发布与更新（基础功能现状）

- `pyappify.yml`：Windows 独立包配置，GitHub Releases 与 Mirror 酱更新源；`pyappify[standalone]` 已列入依赖。依赖里的 `pyappify` 是运行时组件，没有本地构建 CLI（`python -m pyappify` 不可用）；真实构建由 `.github/workflows/build.yml` 在推送 `v*` tag 时调用 `ok-oldking/pyappify-action@master` 完成。
- 自动更新依赖打包后的 `app.json`、`src/config.py` 的 `mirrorchyan_rid` 以及 GitHub Releases / Mirror 酱资产，源码运行不会自更新。
- Mirror 酱的 RID 为 `yiboTvT_ok-spa`。发布前在上游仓库配置 `secrets.MirrorChyanUploadToken`；工作流会上传推荐给用户的 HTTP setup（`win/x64`）和供应用内更新使用的全量 ZIP（`win`，架构留空）。详见 `docs/development.md`。
- 更新日志按标签保存在 `.github/release-notes/<tag>.md`，工作流在打标签后使用对应文件作为 GitHub Release 正文，文件缺失或为空会阻止构建。发版前必须先写目标标签的更新日志并保留文件开头的下载指引；不要在工作流里恢复硬编码的发布正文。
