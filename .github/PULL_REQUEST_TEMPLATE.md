## 改动说明 / Summary

<!-- 简述要解决的问题、核心改动和必要的设计取舍；一个 PR 尽量聚焦一个议题。 / Briefly describe the problem, key changes, and trade-offs; keep each PR focused. -->

Related issue: <!-- 完整解决某个 issue 请用关闭关键词 `Closes #123`（合并进默认分支后会自动关闭它，`Fixes` / `Resolves` 也可以）；只有确实只完成一部分时才写 `Part of #123`（不会自动关闭）。多个 issue 每个都要写完整关键词，如 `Closes #12, closes #13`；没有对应 issue 删除本行。漏写关闭关键词时，Issue closing reminder 工作流会在 PR 上留下提醒。 / Use a closing keyword such as `Closes #123` when this PR fully resolves an issue (`Fixes` / `Resolves` also work; GitHub auto-closes it on merge into the default branch). Use `Part of #123` only for partial delivery (it does not auto-close). Repeat the full keyword for each issue, e.g. `Closes #12, closes #13`; delete this line if none. The Issue closing reminder workflow will remind you on the PR if a closing keyword is missing. -->

## 验证情况 / Verification

<!-- 如实列出实际执行过的检查及结果。没有在真实游戏上验证的内容请明确说明，不要用离线测试代替真机结论。 / List the checks you actually ran. State clearly what was not verified with the real game. -->

- 自动化检查 / Automated checks:
- 真机验证 / Live game verification: <!-- 已验证 / 未验证 / 不涉及游戏流程；Verified / Not verified / Not applicable -->
- 环境与范围 / Environment & scope: <!-- 如适用：Windows 版本、游戏分辨率与比例、抓屏方式、涉及的流程与次数 / if applicable -->
- 未覆盖范围 / Not covered:

## 框架优先 / Framework-first

<!-- 强制：先复用 ok-script 公共能力（任务生命周期与调度、配置、截图/帧、OCR/模板、键鼠输入、等待、停止与焦点处理、界面扩展点）及仓库已有公共封装，不得在仓库内另起并行实现或绕过框架。 / Mandatory: reuse ok-script public capabilities and existing project wrappers first; do not build parallel implementations or bypass the framework. -->

- [ ] 已优先复用 ok-script 公共能力与仓库已有公共封装 / Reused ok-script public capabilities and existing project wrappers where possible
- [ ] 未新增与框架并行的调度、轮询、输入、识别或配置机制 / No new parallel scheduling, polling, input, recognition, or configuration mechanism
- 新增框架适配或依赖私有接口时的核实依据与影响范围 / Verified limitation and impact scope for any new framework adapter or private-interface dependency: <!-- 不适用写“无” / write "none" if not applicable -->

## 界面截图 / Screenshots

<!-- 涉及用户可见的界面变化时，请附实际界面截图，并遮挡 UID、角色名、聊天内容、个人路径等隐私信息。仅非界面改动可填写下方豁免并说明原因。 / Attach screenshots of the actual UI for user-visible changes, with private information masked. For non-visual changes, fill in the exemption below with a reason. -->

no-ui-change: <!-- 仅非界面改动填写原因；纯界面改动请删除本行 / reason for non-visual changes only; delete this line for UI changes -->
