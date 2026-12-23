"""Shared hold times for game-facing key input.

The game samples input on its own render loop, so a press that lasts less than
a couple of frames can fall between two samples and be dropped entirely.
ok-script's ``send_key`` holds a key for 20 ms by default (``ok/task/task.py``),
which is under one frame at 60 fps; the interaction key (F) and the back key
(Esc) were lost intermittently for exactly that reason (issue #44: the training
reward chest kept the "F 领取奖励" prompt up for 10 seconds, and the estate
menu never opened).

Every ok-spa key send that has to be observed by the game uses
``KEY_HOLD_SECONDS`` instead of the 20 ms default.  Clicks already hold longer
(``TaskRewardsSession.CLICK_HOLD_SECONDS``) for the same reason.

Text entry and combat key sequences keep their own short timings: those keys
are repeatable and are re-sent by their feature loop, while F/Esc are single
decisions where a dropped press costs a whole step.
"""

# 200 ms: the value the ok family's other tools use for the interaction key
# (绝区零 OneDragon press_time=0.2, 崩铁 0.2).  It covers about twelve frames at
# 60 fps, so a busy render loop cannot swallow the press.
KEY_HOLD_SECONDS = 0.20
