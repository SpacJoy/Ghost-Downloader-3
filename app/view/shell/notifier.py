from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint
from PySide6.QtGui import QGuiApplication

from app.config.cfg import NoticeStyle, TaskPopupPlace, cfg
from app.platform.desktop_notification import (
    NoticeSound, Popup, PopupNotifier, PopupStack, SystemNotifier,
    buildDiskSpaceInsufficient, buildTaskCompleted, buildTaskFailed,
    createDoNotDisturb, toFileIcon,
)

if TYPE_CHECKING:
    from desktop_notifier.common import Notification

    from app.models.task import Task
    from app.services.plan import Plan
    from app.services.task_service import TaskService
    from app.signal import Signal

MAX_SHOWN_TASK_POPUPS = 3
TASK_POPUP_PREFIX = "task:"


class Notifier:
    def __init__(
        self,
        taskService: TaskService,
        speedChanged: Signal,
        submit: Callable[[Coroutine], object],
        activate: Callable[[], None],
        isWindowAway: Callable[[], bool],
        plan: Plan | None = None,
    ) -> None:
        self._taskService = taskService
        self._speedChanged = speedChanged
        self._activate = activate
        self._isWindowAway = isWindowAway
        self._plan = plan
        self._isClosed = False
        self._candidates: set[str] = set()
        # 任务进度窗/完成窗是独立普通窗口，自己维护生命周期，不经过 PopupStack
        self._taskWindows: dict[str, Popup] = {}

        systemNotifier = SystemNotifier(submit)
        self._doNotDisturb = createDoNotDisturb()
        self._sound = NoticeSound()
        self._sendTo: dict[NoticeStyle, Callable[[Notification], None]] = {
            NoticeStyle.SYSTEM: systemNotifier.send,
            NoticeStyle.OFF: self._playSound,
        }
        self._popupStack: PopupStack | None = None
        self._popupNotifier: PopupNotifier | None = None
        if NoticeStyle.POPUP in cfg.noticeStyle.options:
            self._popupStack = PopupStack(self._doNotDisturb, self._sound.play)
            self._popupNotifier = PopupNotifier(self._popupStack)
            self._sendTo[NoticeStyle.POPUP] = self._popupNotifier.send

        taskService.taskAdded.connect(self._onTaskAdded)
        taskService.taskStarted.connect(self._onTaskStarted)
        taskService.taskRemoved.connect(self._onTaskRemoved)
        taskService.taskFailed.connect(self._onTaskFailed)
        taskService.taskCompleted.connect(self._onTaskCompleted)
        taskService.diskSpaceInsufficient.connect(self._onDiskSpaceInsufficient)

    def send(self, notification: Notification) -> None:
        if self._isClosed:
            return
        self._sendTo[cfg.noticeStyle.value](self._applySoundPolicy(notification))

    def request(
        self,
        requestId: str,
        notification: Notification | None,
        fallback: Callable[[], None] | None = None,
    ) -> None:
        if self._isClosed:
            return
        if notification is not None and self._popupNotifier is not None and self._isWindowAway():
            self._popupNotifier.send(notification, requestId)
            return
        if self._popupStack is not None:
            self._popupStack.close(requestId)
        if fallback is not None:
            fallback()

    def openTaskPopup(self, task: Task) -> None:
        if self._isClosed:
            return
        from app.models.task import TaskStatus
        # 已下完的任务从右键菜单叫出来的是完成窗，不是进度窗
        if task.status == TaskStatus.COMPLETED:
            self._openCompletedPopup(task, hasSound=False)
            return
        self._openTaskPopup(task)

    def close(self) -> None:
        if self._isClosed:
            return
        self._isClosed = True
        self._candidates.clear()
        self._taskService.taskAdded.disconnect(self._onTaskAdded)
        self._taskService.taskStarted.disconnect(self._onTaskStarted)
        self._taskService.taskRemoved.disconnect(self._onTaskRemoved)
        self._taskService.taskFailed.disconnect(self._onTaskFailed)
        self._taskService.taskCompleted.disconnect(self._onTaskCompleted)
        self._taskService.diskSpaceInsufficient.disconnect(self._onDiskSpaceInsufficient)
        for popupId in list(self._taskWindows):
            self._removeTaskWindow(popupId)
        self._doNotDisturb.close()
        self._sound.close()
        if self._popupStack is not None:
            self._popupStack.clear()

    def _playSound(self, notification: Notification) -> None:
        if notification.sound and not self._doNotDisturb.isOn():
            self._sound.play()

    def _applySoundPolicy(self, notification: Notification) -> Notification:
        if not cfg.isNoticeSoundEnabled.value:
            return replace(notification, sound=None)
        return notification

    def _toTaskWindowPos(self, window: Popup) -> QPoint:
        # 任务窗是独立窗口，居中摆放；多个窗口依次错开一点，免得完全重叠
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return QPoint(0, 0)
        area = screen.availableGeometry()
        step = 24 * min(len(self._taskWindows), 6)
        # width() 受 setFixedWidth 约束，sizeHint().width() 会偏小，横向用 width()
        return QPoint(area.center().x() - window.width() // 2 + step,
                      area.center().y() - window.sizeHint().height() // 2 + step)

    def _bindTaskWindow(self, window: Popup, popupId: str, at: QPoint) -> None:
        window.exited.connect(lambda: self._removeTaskWindow(popupId))
        self._taskWindows[popupId] = window
        window.move(at)
        window.show()
        window.raise_()

    def _removeTaskWindow(self, popupId: str) -> None:
        window = self._taskWindows.pop(popupId, None)
        if window is None:
            return
        # 窗口自己已经在走关闭流程时不要再 close 一次，否则事件重入
        if not window.isExiting:
            window.close()
        window.deleteLater()

    def _runningPopupCount(self) -> int:
        from app.view.shell.task_popup import TaskPopup
        return sum(1 for item in self._taskWindows.values() if isinstance(item, TaskPopup))

    def _openTaskPopup(self, task: Task) -> None:
        popupId = f"{TASK_POPUP_PREFIX}{task.taskId}"
        if self._taskWindows.get(popupId) is not None:
            self._taskWindows[popupId].raise_()
            return
        # 只限制同时在跑的进度窗数量，完成窗留在屏幕上等用户自己关
        if self._runningPopupCount() >= MAX_SHOWN_TASK_POPUPS:
            return
        from app.view.shell.task_popup import TaskPopup
        window = TaskPopup(task, self._taskService, self._speedChanged, self._plan)
        self._bindTaskWindow(window, popupId, self._toTaskWindowPos(window))

    def _openCompletedPopup(self, task: Task, hasSound: bool) -> None:
        from app.view.shell.task_popup import TaskCompletedPopup
        popupId = f"{TASK_POPUP_PREFIX}{task.taskId}"
        window = TaskCompletedPopup(task)
        window.hasSound = hasSound
        self._bindTaskWindow(window, popupId, self._toTaskWindowPos(window))
        if hasSound:
            self._sound.play()

    def _onTaskAdded(self, task: Task) -> None:
        self._candidates.add(task.taskId)

    def _onTaskStarted(self, task: Task) -> None:
        if task.taskId not in self._candidates:
            return
        self._candidates.discard(task.taskId)
        if cfg.noticeStyle.value != NoticeStyle.POPUP or cfg.taskPopupPlace.value == TaskPopupPlace.OFF:
            return
        self._openTaskPopup(task)

    def _onTaskRemoved(self, taskId: str) -> None:
        self._candidates.discard(taskId)
        self._removeTaskWindow(f"{TASK_POPUP_PREFIX}{taskId}")

    def _onTaskCompleted(self, task: Task) -> None:
        if self._isClosed:
            return
        popupId = f"{TASK_POPUP_PREFIX}{task.taskId}"
        # 已经在弹进度窗的任务，原地换成完成窗，不再叠一条系统通知
        if (replaced := self._taskWindows.pop(popupId, None)) is None:
            self.send(buildTaskCompleted(task, toFileIcon(task.outputPath)))
            return
        position = replaced.pos()
        replaced.close()
        replaced.deleteLater()
        from app.view.shell.task_popup import TaskCompletedPopup
        window = TaskCompletedPopup(task)
        hasSound = cfg.isNoticeSoundEnabled.value
        window.hasSound = hasSound
        self._bindTaskWindow(window, popupId, position)
        if hasSound:
            self._sound.play()

    def _onTaskFailed(self, task: Task) -> None:
        if self._isClosed:
            return
        self._removeTaskWindow(f"{TASK_POPUP_PREFIX}{task.taskId}")
        self.send(buildTaskFailed(task, self._activate))

    def _onDiskSpaceInsufficient(self, free: int, needed: int) -> None:
        self.send(buildDiskSpaceInsufficient(free, needed, self._activate))
