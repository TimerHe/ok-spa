"""全局配置项定义的唯一所在。

`src/config.py` 是应用配置的组合根。配置项（ConfigOption）本身只是界面/配置数据，
不应要求导入启动器（`quick_launch`）或截图脱敏（`screenshot_privacy`）这些功能模块，
否则配置层会反向依赖高层实现，并把整条子进程/UIA/截图依赖链带进每次导入 `src.config`。

本模块只依赖 ok-script 的配置与图标定义，不导入任何 `src` 模块。功能模块继续从自己
原来的位置再导出这些名字，保持既有引用路径可用。
"""
from __future__ import annotations

from ok.core.icons import Icon
from ok.util.config import ConfigOption

GAME_PATH_KEY = 'Game Path'
AUTO_START_KEY = 'Auto Start When Game Window Is Ready'
GAME_WINDOW_RESOLUTION_KEY = 'Child Session Game Resolution'
KEEP_GAME_WINDOW_RESOLUTION = 'Keep Game Resolution'
# 16:9 choices only: recognition is calibrated for 16:9 game frames.
GAME_WINDOW_RESOLUTION_OPTIONS = (
    KEEP_GAME_WINDOW_RESOLUTION,
    '1280x720',
    '1600x900',
    '1920x1080',
    '2560x1440',
)
game_launch_option = ConfigOption(
    'Game Launch',
    {GAME_PATH_KEY: '', AUTO_START_KEY: True, GAME_WINDOW_RESOLUTION_KEY: KEEP_GAME_WINDOW_RESOLUTION},
    config_type={
        GAME_PATH_KEY: {'type': 'line_edit', 'minimum_width': 480, 'maximum_width': 800},
        GAME_WINDOW_RESOLUTION_KEY: {
            'type': 'drop_down',
            'options': list(GAME_WINDOW_RESOLUTION_OPTIONS),
        },
    },
    config_description={
        GAME_PATH_KEY: '《白银之城》官方启动器 Launcher.exe、其安装目录或游戏目录的完整路径；留空自动查找。',
        AUTO_START_KEY: '检测到游戏窗口可用（未最小化、未移出屏幕）时自动启动右上角的 ok-spa 总开关；关闭后只手动启动。',
        GAME_WINDOW_RESOLUTION_KEY: (
            '在子会话里通过官方启动器启动游戏后，是否把游戏窗口的客户区调整为指定分辨率。'
            '默认「保持游戏自身分辨率」，不调整窗口；选择具体分辨率后只调整本次运行时的窗口大小，'
            '不修改游戏自己的显示设置，也不影响主会话。'
        ),
    },
    icon=Icon.GAME,
)

MASK_ENABLED_KEY = 'Mask Private Info in Screenshots'
privacy_mask_option = ConfigOption(
    'Screenshot Privacy',
    {
        MASK_ENABLED_KEY: True,
    },
    config_type={
        MASK_ENABLED_KEY: {},
    },
    config_description={
        MASK_ENABLED_KEY: (
            'When enabled, the UID in auto-saved, click, manual, and MCP screenshots '
            'and in images sent by notifications is covered with solid black. Game '
            'recognition still uses the original image. Only a confirmed 16:9 view '
            'without dark edge bands uses the fixed UID box; other layouts are '
            'replaced with a blank placeholder so a shifted UID cannot leak. Template '
            'captures, logs, and reports are not masked; do not share unmasked '
            'template-capture images.'
        ),
    },
)

MOUSE_SUPPRESSION_KEY = 'Suppress Physical Mouse During Controlled Gesture (Experimental)'
mouse_suppression_option = ConfigOption(
    'Mouse Input (Experimental)',
    {MOUSE_SUPPRESSION_KEY: False},
    config_type={MOUSE_SUPPRESSION_KEY: {}},
    config_description={
        MOUSE_SUPPRESSION_KEY: (
            '实验性功能，默认关闭。仅在历练页使用默认前台键鼠、通过安全检查并开始一次受控点击时，'
            '短暂屏蔽实体鼠标的移动、按键和滚轮，避免它们在同一窗口内打断键盘前台输入或命中异常点击；'
            '不会拦截后台模式、脚本自己的输入或键盘。若钩子不可用则沿用原有安全检查，'
            '若点击前取消则不再发送点击。仅在本次点击发送期间生效，最多约 200 毫秒；'
            '不会提高点击成功判定，仍需真机验证。'
        ),
    },
)

__all__ = [
    'AUTO_START_KEY',
    'GAME_PATH_KEY',
    'GAME_WINDOW_RESOLUTION_KEY',
    'GAME_WINDOW_RESOLUTION_OPTIONS',
    'KEEP_GAME_WINDOW_RESOLUTION',
    'MASK_ENABLED_KEY',
    'MOUSE_SUPPRESSION_KEY',
    'game_launch_option',
    'mouse_suppression_option',
    'privacy_mask_option',
]
