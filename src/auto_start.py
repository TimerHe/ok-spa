"""Re-open the ok-spa run switch when the game window becomes usable again.

ok-script pauses the executor when the tracked game window is minimized or
moved out of the screen, but it never resumes the executor by itself.  This
monitor watches the framework's window tracker and presses the same "Start"
path as the run-bar switch when the window becomes available (again).
"""
from ok import Logger

from src.event_log import record_event
from src.config_options import AUTO_START_KEY, game_launch_option

logger = Logger.get_logger(__name__)


def auto_start_enabled():
    """Read the user-facing switch; a broken config must not stop the monitor."""
    try:
        from ok import og

        config = og.global_config.get_config(game_launch_option)
        return bool(config.get(AUTO_START_KEY, True))
    except Exception as e:
        logger.error(f'Failed to read auto start setting: {e}')
        return True


class AutoStartMonitor:
    def __init__(self, executor, controller, enabled=None):
        self.executor = executor
        self.controller = controller
        self.enabled = enabled or auto_start_enabled
        self.was_available = None
        self.was_enabled = None

    def _game_window_ready(self):
        manager = getattr(self.executor, 'device_manager', None)
        if manager is None:
            return False
        window = getattr(manager, 'hwnd_window', None)
        if window is None or getattr(window, 'is_child_session', False):
            return False
        device = manager.get_preferred_device() or {}
        if not isinstance(device, dict) or device.get('device', 'windows') != 'windows':
            return False
        hwnd = getattr(window, 'hwnd', 0) or 0
        return bool(hwnd and getattr(window, 'pos_valid', False))

    def tick(self):
        executor = self.executor
        try:
            if executor.exit_event.is_set():
                return False
            available = self._game_window_ready()
            enabled = bool(self.enabled())
            became_available = available and self.was_available is not True
            turned_on = enabled and self.was_enabled is False
            self.was_available = available
            self.was_enabled = enabled
            if not enabled or not available or not (became_available or turned_on):
                return False
            # Consume this edge only: a manual pause while the window stays
            # available must not be undone on the next timer tick.
            if getattr(executor, 'exclusive_owner', None) is not None or self.controller.starting:
                return False
            if not getattr(executor, 'paused', False):
                return False
            logger.info('Game window is ready; starting ok-spa automatically')
            record_event('auto_start', 'requested')
            self.controller.start()
            return True
        except Exception as e:
            logger.error(f'Auto start check failed: {e}')
            return False
