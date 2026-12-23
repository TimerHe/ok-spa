# ok-spa 应用配置（基于官方 ok-script-app 模板初始化）

import os

from src.config_options import game_launch_option, mouse_suppression_option, privacy_mask_option
from src.compat.ok_script.cursor_sync import CursorSyncBackground


def _runtime_version():
    """发布版从 PyAppify 运行状态取版本；源码运行保持 version 标记。"""
    try:
        import pyappify
        from pyappify.updates import uses_launcher
        # HTTP/ZIP 包带安装清单；Git setup 由启动器拉起，二者都没有工作区版本注入。
        if pyappify.is_package_install() or uses_launcher():
            return getattr(pyappify, 'app_version', None) or 'packaged'
    except Exception:
        pass
    return version


version = "dev"
# PyAppify 以 use_git_url 克隆标签对应的仓库，工作流改写工作区 config.py 不会进入安装包。
# 因此发布版必须在运行时识别：否则会误用 dev，开启开发 MCP 并套用源码任务栏身份。
version = _runtime_version()

gui_config = {
    'type': 'qt',
    'window_size': {
        'width': 1200,
        'height': 800,
        'min_width': 600,
        'min_height': 450,
    },
}

config = {
    'custom_tasks': True,  # 允许在界面里新建、编辑自定义任务
    'debug': False,
    'gui': gui_config,
    'config_folder': 'configs',
    'global_configs': [game_launch_option, privacy_mask_option, mouse_suppression_option],
    'gui_icon': 'icons/icon.png',
    'wait_until_before_delay': 0,
    'wait_until_check_delay': 0,
    'wait_until_settle_time': 0,
    'ocr': {  # 使用 ok-script 自带的 onnxocr（PP-OCRv6）
        'lib': 'onnxocr',
        'auto_simplify': True,
        'params': {
            'use_openvino': True,
        },
    },
    # 模板匹配：登录界面与剧情跳过按钮模板由 ok_templates 的标注导出到 assets/templates，
    # 自动登录 / 自动跳过剧情触发任务分别用 find_one 识别。
    'template_matching': {
        'template_folder': os.path.join('assets', 'templates'),
        'default_horizontal_variance': 0.002,
        'default_vertical_variance': 0.002,
        'default_threshold': 0.8,
    },
    'windows': {  # 目标为 Windows 桌面游戏
        # 《白银之城》PC 客户端进程名（启动器拉起后运行的 Shipping 进程）。
        # 设置后 ok-script 会自动定位该进程的可见窗口，无需在界面里手动选窗口。
        'exe': ['SilverPalaceClient-Win64-Shipping.exe'],
        # 窗口类名实测为 UnrealWindow、窗口标题为 'SilverPalace  '（末尾带两个空格）。
        # 同时限定窗口类名：否则框架会对所有可见顶层窗口调用 psutil 读进程信息，
        # 一旦有残留窗口属于已退出进程就会每 0.2 秒刷出大量错误日志。
        'hwnd_class': 'UnrealWindow',
        # 默认使用 Pynput，回退到 PyDirect。真机验证表明纯 PostMessage 只能可靠地
        # 发送部分键盘输入和普通点击，无法切换历练分类页签，也会让依赖真实前台输入
        # 的辅助战斗失效；因此默认仍是前台键鼠。
        # CursorSyncBackground 是参考 Els00Qan/ok-sp 实现的后台后端：键盘/长按走
        # 窗口消息，UMG 点击先同步真实光标再投递消息，点击后归还光标。它会短暂
        # 移动真实光标；AutoTraining 的历练界面点击已接入该后端（不要求游戏在前台），
        # 纯 PostMessage 仍被拒绝。
        'interaction': ['Pynput', 'PyDirect', CursorSyncBackground],
        # 默认截图方式：优先 WGC 按窗口句柄后台抓取画面，失败时回退 GetWindowDC/BitBlt。
        # 注意：BitBlt 回退在游戏被遮挡时可能拿到旧帧；WGC 不可用的机器需保持游戏可见。
        'capture_method': ['WGC', 'BitBlt_RenderFull', 'BitBlt'],
    },
    # 子会话后台运行（ok-script 内置 ChildSession）：游戏跑在独立的 Windows 会话里，
    # 由 agent 在子会话内抓屏并注入键鼠，宿主桌面可以继续做别的事。
    # 只有存在该键时界面才显示「Child Session」页、连接方式里才有 ChildSession 可选；
    # 还需在页面里启用 Windows 子会话并登录一次；启用或登录后 ok-spa 会自动把抓屏方式
    # 和交互方式切换为 ChildSession，停止子会话或退出时还原（见 src/child_session_methods.py）。
    'child_session': {
        # 子会话页预览画面的宽高比（16:9）。
        'resolution': (1920, 1080),
    },
    # 本项目只支持《白银之城》PC 客户端，不配置 'adb' 键（也不要在配置里写空的 'adb': {}）：
    # ok-script 的 DeviceManager 按 `adb is None` 判断是否关闭 ADB，空字典会被当成
    # “已启用 ADB”，启动后就会探测本机 MuMu 等模拟器并尝试拉起 adb / adb_connect。
    # 省略该键后只枚举 Windows 窗口，不会启动 adb 服务或探测 Android 模拟器。
    'start_timeout': 120,
    # ok-script 3.0.31 的 supported_resolution.ratio 仅支持单一比例，且会强制
    # 修正相对坐标。由 src.resolution 在启动时校验，坐标以实际画幅为准。
    'resolution_modes': {
        '16:9': (1280, 720),
        '16:10': (1280, 800),
    },
    'screenshots_folder': 'screenshots',  # 任务运行时保存的截图，启动时会清理
    'gui_title': 'ok-spa',  # 窗口标题（品牌名已确定为 ok-spa）
    'version': version,
    # 关于页面链接
    'links': {
        'default': {
            'github': 'https://github.com/yiboTvT/ok-spa',
            'download': 'https://github.com/yiboTvT/ok-spa/releases/latest',
            'qq_group': 'https://qm.qq.com/q/gkZUCKG3x6',
            'faq': 'https://yibotvt.github.io/docs/faq/',
            # ok-script 的 share 按钮会直接复制这个值，而不是打开网页。
            'share': 'https://github.com/yiboTvT/ok-spa',
        }
    },
    # 本地开发调试 MCP（仅绑定 127.0.0.1，token 写在 logs/mcp/connections 下）。
    # 开发代理（见 AGENTS.md / tools/mcp_call.py）用它执行探测、重载与截图；
    # 不进行开发时可把 enabled 改为 False，普通任务运行不依赖 MCP。
    'mcp': {
        'enabled': version == 'dev',  # 仅源码运行（dev）默认启用，发布版默认关闭
        'port': 8765,
        'artifact_directory': 'logs/mcp',
        'retention_days': 7,
    },
    # 与 pyappify.yml 中的 Mirror 酱更新源保持一致。
    'mirrorchyan_rid': 'yiboTvT_ok-spa',
    'my_app': ['src.globals', 'Globals'],
    # 独立日常任务页：全部步骤一屏开关、拖动/方向键排序后直接运行。
    'custom_tabs': [
        ['src.daily_tasks_page', 'DailyTasksPage'],
        ['src.run_stats_page', 'RunStatsPage'],
        ['src.gacha_page', 'GachaPage'],
        ['src.accounts_page', 'AccountsPage'],
        ['src.keybindings_page', 'KeybindingsPage'],
    ],
    'onetime_tasks': [
        ['src.tasks.AutoDailyTask', 'AutoDailyTask'],
        ['src.tasks.AutoTrainingTask', 'AutoTrainingTask'],
        ['src.tasks.AutoEstateTask', 'AutoEstateTask'],
        ['src.tasks.AutoRedeemCodeTask', 'AutoRedeemCodeTask'],
        ['src.tasks.AutoCardGameTask', 'AutoCardGameTask'],
        ['src.tasks.AutoCoffeeTask', 'AutoCoffeeTask'],
        ['src.tasks.AutoHotelTask', 'AutoHotelTask'],
        ['src.tasks.TaskProfileTask', 'TaskProfileTask'],
        ['src.tasks.DailyAssistanceTask', 'DailyAssistanceTask'],
    ],
    'trigger_tasks': [
        ['src.tasks.AutoLoginTask', 'AutoLoginTask'],  # 触发任务：识别到登录界面时点击屏幕进入游戏
        ['src.tasks.AutoSkipStoryTask', 'AutoSkipStoryTask'],  # 常驻触发任务：出现剧情跳过按钮时自动点击
        ['src.tasks.AutoCollectCluesTask', 'AutoCollectCluesTask'],  # 常驻触发任务：在线索收集界面内自动点击线索
        ['src.tasks.AutoResolveTask', 'AutoResolveTask'],  # 常驻触发任务：出现「化解」提示时自动右键
        ['src.tasks.AutoDodgeTask', 'AutoDodgeTask'],  # 常驻触发任务：出现「闪避」提示时自动按 Shift
        ['src.tasks.AutoBattleTask', 'AutoBattleTask'],  # 常驻触发任务：锁敌、靠近并长按左键；提示仍由化解/闪避处理
    ],
}
