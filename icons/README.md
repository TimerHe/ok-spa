# ok-spa 图标 / App icon

当前图标来自项目维护者提供的方形成品图。生成器保留原有构图，不叠加旧版徽标。游戏美术权利归原权利人所有，不适用本项目的 AGPL 许可。

The maintainer supplied the finished square artwork. The generator preserves the composition without adding the legacy badge. Game artwork remains with its respective rights holders and is outside the project's AGPL license.

`icons/tasks/` 中的任务图标是 ok-spa 自绘的单色线条图标，随项目以 AGPL-3.0-or-later 许可提供；界面会按主题和任务赋予底色与描边。任务通过 `BaseTask.icon` 指向对应 SVG，缺少图标的第三方或自定义任务仍显示名称缩写。

The task icons in `icons/tasks/` are original monochrome line artwork for ok-spa, distributed under AGPL-3.0-or-later. The interface adds theme-aware color and tiles; third-party or custom tasks without an icon keep their name-initial fallback.

`icons/gacha/` 中的抽卡分析图标同样是 ok-spa 自绘的原创单色线条图，随项目以 AGPL-3.0-or-later 许可提供，仅用于区分卡池、概览指标和抽卡结果。它们不是游戏原生图标、角色立绘或官方素材；界面只对图标做主题着色和渐变底纹。

The Gacha Analysis icons in `icons/gacha/` are likewise original monochrome line art drawn for ok-spa and distributed under AGPL-3.0-or-later. They only distinguish pools, overview figures, and pull results. They are not native game icons, character portraits, or official assets; the interface adds only theme tinting and gradient backdrops.

```powershell
.\.venv\Scripts\python.exe tools\make_icon.py artwork.png
.\tools\create_shortcut.ps1
```

从仓库根目录运行，生成 512×512 RGBA PNG 和 16/24/32/48/64/128/256 像素 ICO，再刷新桌面和开始菜单快捷方式。若任务栏仍缓存旧的固定项，从开始菜单重新固定 ok-spa。

Run from the repository root to generate a 512×512 RGBA PNG and a seven-size ICO, then refresh the Desktop and Start menu shortcuts. Re-pin ok-spa from Start if a pinned item still displays the previous icon.
