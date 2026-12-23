<p align="center">
  <img src="icons/icon.png" width="148" height="148" alt="ok-spa 图标">
</p>
<h1 align="center">ok-spa</h1>

<p align="center">QQ 交流群 <a href="https://qm.qq.com/q/gkZUCKG3x6"><strong>230128311</strong></a></p>

<p align="center"><strong>《白银之城》Windows 桌面自动化助手</strong></p>

<p align="center">
  <a href="https://github.com/yiboTvT/ok-spa/releases/latest"><img src="https://img.shields.io/github/v/release/yiboTvT/ok-spa" alt="GitHub release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue" alt="License: AGPL-3.0-or-later"></a>
  <a href="https://yibotvt.github.io/docs/getting-started/"><img src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4?logo=windows&logoColor=white" alt="Windows 10 / 11"></a>
</p>

<p align="center"><a href="README_en.md">English</a> · <strong>简体中文</strong></p>
<p align="center">
  <a href="https://yibotvt.github.io/">官网</a> ·
  <a href="https://yibotvt.github.io/docs/getting-started/">快速开始</a> ·
  <a href="https://github.com/yiboTvT/ok-spa/releases/latest">下载最新版本</a>
</p>

ok-spa 将游戏中的重复操作整理成可以随时暂停和停止的任务。应用在本机运行，通过识别屏幕画面，用鼠标和键盘完成操作。完整的使用指南、任务说明和常见问题都在[官网](https://yibotvt.github.io/)。

**招募共同维护者：** ok-spa 的持续维护离不开社区参与。如果你愿意投入一些时间，欢迎加入我们，一起适配游戏更新、修复问题、改进界面与文档，或协助测试和回复使用问题。请通过 [GitHub Issues](https://github.com/yiboTvT/ok-spa/issues) 或 [QQ 开发群 1140933253](https://qm.qq.com/q/y2ywxNbINq) 联系我们，简单介绍你的经验与想参与的方向。

> **使用前请留意：** 自动化工具可能违反游戏用户协议并导致账号处罚。部分任务会领取奖励或消耗游戏内资源，请先检查任务设置。项目仍在持续开发，尚未完成所有任务的完整真机长期测试，建议从只读预览或默认关闭的功能开始。

## 下载与开始

1. 从 [Releases](https://github.com/yiboTvT/ok-spa/releases/latest) 下载最新版 Windows 发布包，按需选择：
    - **推荐安装版**（文件名带 `-http-update`）：通过 HTTP 获取运行依赖和后续更新，无需安装 Git 或配置 Python 环境。
    - **原有安装版**：使用 Git 源，依赖本机 Git 与 pip。
    - **便携包**（全量压缩包）：完整解压到有写入权限的目录后再启动。
2. 两种安装程序的入口和卸载项不同，请分别安装到独立目录，不要相互覆盖。各发布包均已按各自方式提供运行所需的 Python 与依赖。
3. 启动游戏并登录，再打开 ok-spa。应用不会自动启动游戏，也不会主动抢占前台。
4. 按照官网的[快速开始](https://yibotvt.github.io/docs/getting-started/)检查设置并运行第一个任务。

[已有 Mirror酱 CDK？前往 Mirror 酱 高速下载](https://mirrorchyan.com/zh/projects?rid=yiboTvT_ok-spa&source=ok-spa-release)

> **自动更新：** 独立发布包在「关于 → App update」中检查更新：保存了有效的 Mirror 酱 CDK 时优先走 Mirror 酱，失败后回退 GitHub；没有 CDK 时走 GitHub（可配置自定义 GitHub 镜像站，留空则直连）。源码运行不会应用发布包自更新。更新选项与注意事项见官网的[版本更新](https://yibotvt.github.io/docs/configuration/)。

## 功能概览

主要能力如下，完整行为、默认值与限制见官网的[任务一览](https://yibotvt.github.io/docs/tasks/)。

### 日常与资源

- **日常任务**：在独立页面按自选顺序执行九个可独立开关的步骤：城市地产普通收益，城中漫游、侦探行令和阶段计划的免费奖励，自动历练，以及默认关闭的开幕签到、邮件一键领取、十四日推演和同谋赠礼。页面默认只读；历练、开幕签到、邮件、十四日推演和同谋赠礼也默认关闭。要把历练排入日常，需开启该步骤、选好副本（或选择「跟随培养目标刷取」并选好材料分类）并关闭只读。单个步骤失败不会中止整次运行，后续独立步骤仍会继续；每一步的成功、失败或跳过会以紧凑标记保留在对应步骤行旁，运行结束后的消息也以「步骤结果」一行列出。将鼠标悬停在步骤标记或该行上即可查看失败、受阻或部分完成的原因。奖励、可选章节或自动历练失败并离开页面前，会尝试把当前画面缩放到 1280×720、遮住左下角 UID 后保存到 `reports/daily/diagnostics/`，并附同名 JSON 记录步骤、失败代码和错误；自动历练的 JSON 还会记录最后识别页和最近识别页序列；不保存原始未遮罩帧，手动停止不保存，写入失败不影响原始任务结果。
- **自动历练**：选择副本后自动前往并挑战最高已解锁难度，支持刷到体力不足、完成固定次数或按配置的领奖倍率运行。独立入口没有只读模式，会实际消耗体力并领取奖励；不会自动选择队伍、购买体力或提供周本流程。副本分类还提供「跟随培养目标刷取」：此时「具体副本」改为培养目标页的材料分类（通用材料、阅历材料、手法钻研材料），任务会在运行时读取培养目标总览页，刷取所选分类下全部消耗体力的副本（按页面顺序逐场轮流进行）并自动排除不消耗体力的任务；找不到分类、只有免费任务、有消耗体力任务不在支持列表或滚动后仍读不完时会跳过并说明原因，不发送入场点击。可设置预留 0–240 精力（默认 0）：大于 0 时每场领奖核对后退出结算页并重新读取历练列表的实际余额，只使用扣除预留值后的精力继续。每轮领奖点击前会先把计划落盘为待核扣费记录，回执不明、中断或记录文件损坏时停止后续历练并提示核对，可在任务设置中查看游戏内结果后逐条人工归档。也可开启历练队列，在相同的精力预算与预留下按顺序执行最多 8 条「分类 · 副本 · 场数」条目。编辑队列和日常任务页会显示每条目的计划场数与预计精力区间（按单场 30、双倍 60 计算，只假设前面条目都按计划完成，不是上限或保证）；开始运行时领奖倍率、预留精力、战斗超时与跳过策略会固定为整队快照并写入报告。队列中某个副本在列表里没有直达按钮、且尚未发出任何入场输入时，会只按「返回」键关闭详情页并确认回到世界主界面，然后跳过该条目继续后面的条目；一旦已经发出入场输入，或某项未按要求完成、出现待核扣费时，整队停止。
- **城市地产收益**：读取普通收益的预告、余额和冷却，默认只预览、不领取。
- 咖啡和卡牌分别设置 `Reward Claim Limit`，默认 0 次。卡牌还需开启 `Claim Rewards`。可在两项任务的设置中核对待核记录；日常页的漫游奖励、行令奖励、阶段礼奖励、开幕签到、邮件领取、十四日推演领取和伙伴赠礼每次领取前也会写入同一份待核记录（按类别互相隔离），存在未核记录时该步骤会被跳过并提示先核对归档。
- **任务方案**支持两组任务顺序和手动断点恢复，默认关闭。可设置重复轮数、循环/步骤间隔和执行日；每步可能消耗资源时先写待核账本，未完成的步骤不能跳过；支持方案的 JSON 导入导出（不含路径与密钥）。执行前请检查各任务的资源消耗设置。
- **日常补领**为实验性独立任务，默认关闭。小月卡与地产派遣需手动打开对应页面，活跃度补领从大世界启动。
- **咖啡工坊**：自动前往并完成饮品制作、小游戏、结算和领奖，支持日常、速刷、峰值模式；不会购买或补充体力。
- **红藤卡牌**支持自动前往、出牌、弃牌和商店交易。自动推关时，结算后会识别继续提示和下一关的挑战按钮。默认跳过奖励，不消耗 5 行程，也不会选择「红藤尽头」。可在任务设置中主动启用上游 v1.0.21 的 E_s 实验策略、库拉蒂同花规划、单角色通关即停，以及仅在 E_s 下生效的「允许出售知者」开关（出售前逐次核对弹窗、退款和数量）；这些高级选项默认全部关闭。
- **希尔伯特旅馆（实验性）**：自动完成一轮旅馆流程——从大世界或主菜单进入活动（大世界启动时会先按 `Esc` 打开主菜单）、按设置选择目标难度、登记入住、逐房间寻找战斗门并完成简化战斗与战后选卡，随后按「最终住宿激励」设置领取双倍（默认，消耗 120 精力）、单倍领取（消耗 60 精力）或放弃、关闭奖励弹窗并从结算页退出。只用数字键 2 选固定位置中间卡（不点击卡面），不购买物品或体力、不重试失败战斗；遇到不处理的页面或无法确认的界面时会停下并保存截图。仅支持简体中文界面和 16:9 画面；目前只有离线测试与录屏标注，尚未完成可交互的真机端到端验证，详见[希尔伯特旅馆](https://yibotvt.github.io/docs/hotel/)。
- **自动兑换兑换码**：手动启动后依次点击设置 > 账户，再点击兑换码行右侧的「前往」进入界面，依次输入并提交在线有效兑换码、四个内置兑换码和可自定义补充的兑换码。输入后先核对输入框文字，只有游戏明确提示兑换成功才记为成功；奖励通过游戏内邮件发放。需要简体中文界面与 16:9 前台窗口。

- **抽卡分析（侧栏页）**：独立的本地统计页，不启动任务、不操作游戏。点击「同步官方记录」后会读取本机《白银之城》国服客户端已登录账号的登录态，向官方国服服务读取五个已知卡池的破幕记录；也可导入本页导出的 JSON、NekoGame 或 silverpalace UIGF 风格记录。页面显示总抽数、五星数、平均出金、限定 UP 率、各池当前垫抽与五星明细；缺失历史显示为「≥n」下界或「记录异常」，不会当成 0 垫抽，也不估算概率。登录令牌仅同步期间驻留内存；记录按账号保存在 `reports/gacha/`，可导出或删除本机副本。详见[抽卡分析](https://yibotvt.github.io/docs/gacha/)。

> **实验性功能提示：** 自动历练与希尔伯特旅馆目前仅有离线测试，尚未完成真实游戏验证；希尔伯特旅馆已按录屏补齐开战、简化战斗、战后选卡和住宿激励结算退出，但交互仍需实机确认。OCR 签到与邮件一键领取默认关闭，也尚未完成当前客户端的实机校准；十四日推演步骤同样默认关闭，且尚未用真实 16:9 画面标定，随包识别器不会点击其领取按钮。

### 常驻辅助

- **辅助战斗**：包含自动战斗、自动化解和自动闪避，需先在游戏内开启简化战斗和进攻辅助。自动战斗默认中键锁定后按住左键连击，锁定方式可在任务设置中调整；连击被手动左键、右键或 `Shift` 打断后会自动重新按住左键；自动化解与自动闪避会自动响应提示。不会移动角色、寻路或释放主动技能。
- **自动登录**：在登录标题界面点击 `CLICK TO START`；启动游戏或手动任务时也会在任务开始前自动处理登录画面，不依赖这个触发任务是否启用。
- **自动推进剧情**：自动点击推进提示，无可点击提示时用空格继续；自动跳过剧情需另行开启，默认关闭。
- **自动收集线索**：自动点击当前可见的线索，寻找中暂无线索时短暂移动镜头继续搜索，全部收集后点击「结束观察」；点击前会核对按钮内确有「结束观察」文字，避免月卡等界面的金色按钮因外形相似被误判。16:9 下仅在右上角识别界面标题以减少后台扫描占用，未识别时由右下角寻找线索提示兜底。

## 运行说明

- 所有任务面向简体中文游戏界面和正常显示的 16:9 游戏画面。运行时请保持游戏在前台，不要同时操作游戏键鼠；常驻触发任务默认开启，不需要的功能可在任务页分别关闭。
- Windows 标题栏会显示 ok-spa 当前是否以管理员身份运行。以普通权限运行时，可点状态旁的「以管理员重启」并确认 Windows 的用户账户控制提示；取消授权不会关闭应用。
- 默认前台模式下，游戏失去焦点时 ok-spa 会自动暂停并释放按住的键鼠，回到游戏后继续；手动按 `F9`、界面暂停或停止（包括「日常任务」页的停止按钮）后，正在运行的任务会立即终止后续点击与重试，需手动恢复，恢复焦点也不会自动继续。日常任务被停止时不会发送成功通知。最小化或完全遮挡游戏可能导致画面停止刷新，不能代替停止或暂停。按 `F9` 启动、暂停、继续或取消启动时，系统通知会提示 ok-spa 当前是「已开启」还是「已关闭」；点击界面上的运行按钮不会发送这类通知。
- 侧栏「按键设置」页可修改内置自动化发送的键位：交互、打开历练、返回、前进、历练战斗中的闪避/终结技/技能，以及自动跳过剧情的推进键。保存后下一次按键就会使用新键位，无需重启；重复键位会被拒绝，`F9` 保留给 ok-script，自动闪避的 Dodge Key、自动战斗的 Lock Button 与兑换码输入仍由各自设置管理。
- 侧栏「运行统计」页只读本地记录 `reports/run_stats/runs.json`，不启动任务、不领奖也不消耗资源：每次一次性任务运行结束后追加一条摘要（任务、范围、起止时间、结果、已核销次数、已知的消耗与收益），按任务与范围汇总，并可「导出 CSV」。无法观察到的数值显示为「—」，不做估算；写入失败不会影响任务本身。详见[运行统计](https://yibotvt.github.io/docs/tasks/#run-stats)。
- 侧栏「多账号」页是默认关闭的实验功能：只借助游戏内已保存的登录列表切换账号，按手机号前 3 位与后 4 位识别条目，进大世界后核对脱敏 UID，确认无误才把该账号自己的任务方案、培养目标与材料库存载入当前配置。它不保存也不输入密码与验证码、不绕过登录流程，出现验证码或页面无法判断时立即停止且不发送输入（轮换挂在「自动登录」任务上，按帧推进；轮换期间不再用登录标题做前置判断，停止后该任务也不再点「CLICK TO START」，由你手动处理登录页；改动账号文件无需重启）；待核扣费记录未核对时会直接拒绝切换。多账号自动化可能涉及游戏用户协议与风控，启用前请自行确认，详见[多账号](https://yibotvt.github.io/docs/accounts/)。
- **ChildSession** 可让游戏在独立的 Windows 子会话中运行，键鼠只发送到该子会话。需要手动操作时可点「放大预览」。默认分辨率为 1080p，也可在下次启动时试用 720p。首次使用需以管理员身份启用并登录 Windows 账号，步骤见[设置与配置](https://yibotvt.github.io/docs/configuration/)中的「子会话后台运行」。内置自动化每次发送输入前，还会在子会话内核对游戏窗口可见且未最小化、属于当前会话并位于前台，以及没有被你正在按下的键鼠占用；不满足时拒绝这一次输入并停止后续动作，释放按键始终放行。这是尽力而为的保护，不替代保持游戏前台、不要同时操作游戏的约定；单任务启动期间仍可取消，识别到变化后的标题画面时最多重试登录一次。
- **实验性后台点击（CursorSyncBackground）**：按 Els00Qan/ok-sp 的方案移植，通过 `PostMessage` 发送鼠标消息并在点击期间临时移动光标、结束后恢复，可在游戏不位于前台时尝试自动战斗、自动化解、自动闪避和自动历练。菜单点击与战斗按键不切换真实前台窗口；但转视角和按住移动键走路等导航步骤（自动历练领奖寻路、旅馆探索）仿 Els 做了例外：会先把游戏切回真实前台，再用真实鼠标/键盘完成，期间占用你的鼠标键盘，切回失败会报错停止；如果游戏窗口本来就在前台（例如导航之后），鼠标点击、按住和滚轮会自动改用真实鼠标回落，而不是投递窗口消息。你操作鼠标时本次点击会被放弃；自动历练的分类页签、副本卡片、难度、战斗与领奖点击也走这个后端，点击前仍会检查任务未停止、用户没有占用键鼠、游戏窗口可见且未最小化，被放弃的点击会报错停止。该能力尚未在真机确认游戏接受所有后台输入，默认交互仍是 `Pynput`/`PyDirect`，如自动历练表现不稳定可切回默认前台键鼠，详见[设置与配置](https://yibotvt.github.io/docs/configuration/)中的说明。
- 多数领取类任务不会留下跨运行的领取记录，也不会因为上一次领取结果未确认而拒绝再次运行；如果报告提示[领取结果未确认](https://yibotvt.github.io/docs/estate/#claim-unconfirmed)，请先在游戏里核对余额和奖励，再决定是否重新运行。自动历练是例外：领奖点击前会先落盘待核扣费记录，回执不明或记录损坏时会停止后续历练，需在任务设置中逐条核对归档，详见[待核扣费记录](https://yibotvt.github.io/docs/daily/#pending-charges)。
- 侧栏「计划任务」页可用 Windows 任务计划程序在指定时间启动 ok-spa 并运行城市地产收益、日常任务、自动历练、红藤卡牌或咖啡工坊。定时运行会按任务设置真实领取或消耗资源；创建前请先在任务设置中完成配置，详见[计划任务](https://yibotvt.github.io/docs/configuration/#scheduled-runs)。
- 应用界面会跟随语言设置切换。使用简体中文界面时，任务名称、设置说明与选项、参数校验提示、任务结果和运行通知均显示中文；内部配置值、日志以及保存的报告仍保持英文。
- 保存的自动截图、点击截图、手动截图、MCP 截图，以及通知外发的图片默认将左下角 UID 用黑色纯色遮挡；游戏识别仍使用原始画面。可在设置中关闭，但模板采集不会打码，日志与报告也未脱敏，分享前请自行检查。

更详细的输入与抓屏兼容性、模板管理和隐私设置见官网的[设置与配置](https://yibotvt.github.io/docs/configuration/)。

## 官网与文档

[官网](https://yibotvt.github.io/)提供完整的中英文文档。常用入口：

- 任务与工具指南：[任务一览](https://yibotvt.github.io/docs/tasks/) · [日常任务与自动历练](https://yibotvt.github.io/docs/daily/) · [城市地产收益](https://yibotvt.github.io/docs/estate/) · [咖啡工坊](https://yibotvt.github.io/docs/coffee/) · [红藤卡牌](https://yibotvt.github.io/docs/cardgame/) · [希尔伯特旅馆](https://yibotvt.github.io/docs/hotel/) · [自动兑换兑换码](https://yibotvt.github.io/docs/redeem/) · [抽卡分析](https://yibotvt.github.io/docs/gacha/)
- [设置与配置](https://yibotvt.github.io/docs/configuration/)：游戏路径、画面与输入、模板管理、隐私遮罩、版本更新
- [常见问题](https://yibotvt.github.io/docs/faq/)：使用疑问、风险说明与反馈方式
- [开发与发布](https://yibotvt.github.io/docs/development/)：源码运行、测试、架构边界、模板适配、MCP 调试与发布流程

英文文档位于官网的 [English](https://yibotvt.github.io/en/) 页面，文档源文件在 [`docs/`](docs/)。

## 问题与反馈

遇到问题或有功能建议，可以通过 [GitHub Issues](https://github.com/yiboTvT/ok-spa/issues) 或 [QQ 交流群 230128311](https://qm.qq.com/q/gkZUCKG3x6) 反馈。提交问题时请说明 ok-spa 版本、Windows 版本、游戏分辨率、任务名称和复现步骤，并附上 `logs/` 目录中的相关日志，或在日志页直接导出日志压缩包：任务异常停止、部分完成或受阻时，会自动把当时的游戏画面保存到 `screenshots/error/`，图上带错误横幅和最近点击／模板命中框的编号标记，并附同名 JSON 说明；导出日志时这些诊断截图和说明会一并打包，同时附带运行环境、采集健康统计和脱敏后的配置副本（脱敏不保证完整，分享前请人工检查）。截图请遮挡 UID、角色名和个人路径。

参与代码、文档或测试贡献前，请先阅读[贡献指南](CONTRIBUTING.md)。

## 从源码运行

需要 Python 3.12。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt --no-deps
.\.venv\Scripts\python.exe main_debug.py
```

运行测试、检查文案和严格构建文档：

```powershell
.\.venv\Scripts\python.exe run_tests.py
.\.venv\Scripts\python.exe .agents\skills\ok-script-i18n\scripts\task_i18n_helper.py check --i18n i18n
.\.venv\Scripts\python.exe -m mkdocs build --strict
```

`tools/check.py` 会一起执行上述检查。更多说明见[开发与发布](https://yibotvt.github.io/docs/development/)和 [`AGENTS.md`](AGENTS.md)。

红藤卡牌的商店权重与拉格成长可与官方资源表对照校验：`tools/game_kb` 可离线解包游戏资源包、导出卡牌知识，并把文本、脚本摘要、界面、协议与图片清单整理成可检索的本地对话知识库（`knowledge build/search`），`src/cardgame/official_facts.json` 保存校验用的官方数值，见[开发与发布](https://yibotvt.github.io/docs/development/#game-data-kb)与[全量对话知识库](https://yibotvt.github.io/docs/development/#conversation-knowledge)。

## 许可证与致谢

本项目以 **GNU Affero General Public License v3.0 或更高版本** 开源，详见 [`LICENSE`](LICENSE)。

感谢以下项目与贡献者：

- [ok-script](https://github.com/ok-oldking/ok-script)：自动化框架与任务运行时。
- [ok-script-app](https://github.com/ok-oldking/ok-script-app)：项目模板与桌面应用基础。
- [OnnxOCR](https://github.com/ok-oldking/OnnxOCR)：文字识别支持。
- [PyQt-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets)：界面控件与主题。
- [silverpalace-auto](https://github.com/Gloaming02/silverpalace-auto)：咖啡工坊与红藤卡牌的逻辑、策略及素材参考，MIT 许可。

第三方来源、原始许可和游戏美术素材的权利说明见 [`third_party/`](third_party/) 与 [`icons/README.md`](icons/README.md)。应用图标与游戏素材不适用本项目的 AGPL 许可。
