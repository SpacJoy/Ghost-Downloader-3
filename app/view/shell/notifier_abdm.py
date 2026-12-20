from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint
from PySide6.QtGui import QGuiApplication

from app.config.cfg import NoticeStyle, TaskPopupPlace, cfg
from app.models.task import TaskStatus
from app.platform.desktop_notification import buildTaskCompleted, buildTaskFailed, toFileIcon
from app.view.shell.notifier import MAX_SHOWN_TASK_POPUPS, TASK_POPUP_PREFIX, Notifier

if TYPE_CHECKING:
    from app.services.plan import Plan
    from app.view.shell.task_popup_abdm import AbdmPopup, TaskCompletedPopup, TaskPopup


class AbdmNotifier(Notifier):
    """ABDM 风格的任务弹窗：进度窗与完成窗是独立普通窗口，不走 PopupStack。"""

    def __init__(self, taskService, speedChanged, submit, activate, isWindowAway, plan: Plan | None = None) -> None:
        self._plan = plan
        super().__init__(taskService, speedChanged, submit, activate, isWindowAway)
        self._taskWindows: dict[str, AbdmPopup] = {}
        taskService.taskRedownloaded.connect(self._onTaskRedownloaded)

    def openTaskPopup(self, task) -> None:
        if self._isClosed:
            return
        # 已下完的任务从右键菜单叫出来的是完成窗，不是进度窗
        if task.status == TaskStatus.COMPLETED:
            self._openCompletedWindow(task, hasSound=False)
            return
        self._openTaskWindow(task)

    def close(self) -> None:
        if self._isClosed:
            return
        self._taskService.taskRedownloaded.disconnect(self._onTaskRedownloaded)
        for popupId in list(self._taskWindows):
            self._removeTaskWindow(popupId)
        super().close()

    def _toTaskWindowPos(self, window: AbdmPopup) -> QPoint:
        # 独立窗口居中摆放，多个窗口依次错开一点
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return QPoint(0, 0)
        area = screen.availableGeometry()
        step = 24 * min(len(self._taskWindows), 6)
        # width() 受 setFixedWidth 约束，sizeHint().width() 会偏小，横向用 width()
        return QPoint(area.center().x() - window.width() // 2 + step,
                      area.center().y() - window.sizeHint().height() // 2 + step)

    def _bindTaskWindow(self, window: AbdmPopup, popupId: str, at: QPoint) -> None:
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

    def _runningWindowCount(self) -> int:
        from app.view.shell.task_popup_abdm import TaskPopup
        return sum(1 for item in self._taskWindows.values() if isinstance(item, TaskPopup))

    def _openTaskWindow(self, task) -> None:
        popupId = f"{TASK_POPUP_PREFIX}{task.taskId}"
        existing = self._taskWindows.get(popupId)
        if existing is not None:
            existing.raise_()
            return
        # 只限制同时在跑的进度窗数量，完成窗留在屏幕上等用户自己关
        if self._runningWindowCount() >= MAX_SHOWN_TASK_POPUPS:
            return
        from app.view.shell.task_popup_abdm import TaskPopup
        window = TaskPopup(task, self._taskService, self._speedChanged, self._plan)
        self._bindTaskWindow(window, popupId, self._toTaskWindowPos(window))

    def _openCompletedWindow(self, task, hasSound: bool, at: QPoint | None = None) -> None:
        from app.view.shell.task_popup_abdm import TaskCompletedPopup
        popupId = f"{TASK_POPUP_PREFIX}{task.taskId}"
        window = TaskCompletedPopup(task)
        window.hasSound = hasSound
        position = at if at is not None else self._toTaskWindowPos(window)
        self._bindTaskWindow(window, popupId, position)
        if hasSound:
            self._sound.play()

    def _onTaskStarted(self, task) -> None:
        if task.taskId not in self._candidates:
            return
        self._candidates.discard(task.taskId)
        if cfg.noticeStyle.value != NoticeStyle.POPUP or cfg.taskPopupPlace.value == TaskPopupPlace.OFF:
            return
        self._openTaskWindow(task)

    def _onTaskRedownloaded(self, task) -> None:
        if self._isClosed:
            return
        popupId = f"{TASK_POPUP_PREFIX}{task.taskId}"
        # 重新下载沿用原来的 taskId，先把旧的完成窗或进度窗关掉，否则只会抬起旧窗
        self._removeTaskWindow(popupId)
        # 重新下载不会发 taskAdded，这里直接开进度窗；清掉候选避免随后 taskStarted 再开一次
        self._candidates.discard(task.taskId)
        if cfg.noticeStyle.value != NoticeStyle.POPUP or cfg.taskPopupPlace.value == TaskPopupPlace.OFF:
            return
        self._openTaskWindow(task)

    def _onTaskRemoved(self, taskId: str) -> None:
        self._candidates.discard(taskId)
        self._removeTaskWindow(f"{TASK_POPUP_PREFIX}{taskId}")

    def _onTaskCompleted(self, task) -> None:
        if self._isClosed:
            return
        popupId = f"{TASK_POPUP_PREFIX}{task.taskId}"
        # 已经在弹进度窗的任务，原地换成完成窗，不再叠一条系统通知
        replaced = self._taskWindows.pop(popupId, None)
        if replaced is None:
            self.send(buildTaskCompleted(task, toFileIcon(task.outputPath)))
            return
        position = replaced.pos()
        replaced.close()
        replaced.deleteLater()
        hasSound = cfg.isNoticeSoundEnabled.value
        self._openCompletedWindow(task, hasSound=hasSound, at=position)

    def _onTaskFailed(self, task) -> None:
        if self._isClosed:
            return
        self._removeTaskWindow(f"{TASK_POPUP_PREFIX}{task.taskId}")
        self.send(buildTaskFailed(task, self._activate))
