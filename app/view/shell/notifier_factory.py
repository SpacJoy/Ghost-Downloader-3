from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING

from app.config.cfg import PopupStyle, cfg

if TYPE_CHECKING:
    from app.services.plan import Plan
    from app.services.task_service import TaskService
    from app.signal import Signal
    from app.view.shell.notifier import Notifier


def createNotifier(
    taskService: TaskService,
    speedChanged: Signal,
    submit: Callable[[Coroutine], object],
    activate: Callable[[], None],
    isWindowAway: Callable[[], bool],
    plan: Plan | None = None,
) -> Notifier:
    if cfg.popupStyle.value == PopupStyle.ABDM:
        from app.view.shell.notifier_abdm import AbdmNotifier
        return AbdmNotifier(taskService, speedChanged, submit, activate, isWindowAway, plan)
    from app.view.shell.notifier import Notifier
    return Notifier(taskService, speedChanged, submit, activate, isWindowAway)
