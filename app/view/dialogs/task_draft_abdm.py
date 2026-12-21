from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QSizePolicy, QVBoxLayout,
)
from loguru import logger
from qframelesswindow import FramelessDialog
from qframelesswindow.titlebar.title_bar_buttons import TitleBarButton, TitleBarButtonState
from qfluentwidgets import (
    FluentIcon, FluentStyleSheet, FluentTitleBar,
    IndeterminateProgressBar, InfoBar, InfoBarIcon, InfoBarPosition,
    MessageBoxBase, PrimarySplitPushButton, PushButton, SubtitleLabel,
    ToolTipFilter,
)

from app.config.cfg import cfg
from app.platform.desktop import raiseWindow, setWindowPinned
from app.view.cards.draft_cards import FailedDraftCard
from app.view.components.card_groups import DraftCardGroup
from app.view.components.draft_form import (
    CategoryRow, MetaColumn, NameRow, PathRow, SubworkerRow, UrlRow,
)
from app.view.components.editors import addRecentFolder
from app.i18n import toLocalizedError

if TYPE_CHECKING:
    from app.models.task import Task, TaskError
    from app.services.task_draft import TaskDraft


class PinButton(TitleBarButton):

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)

    def mouseReleaseEvent(self, e) -> None:
        super().mouseReleaseEvent(e)
        self.setState(
            TitleBarButtonState.HOVER if self.rect().contains(e.position().toPoint()) else TitleBarButtonState.NORMAL
        )

    def paintEvent(self, e) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing)
        _, bgColor = self._getColors()
        if self.isChecked() and self._state == TitleBarButtonState.NORMAL:
            bgColor = self._hoverBgColor
        painter.fillRect(self.rect(), bgColor)

        icon = FluentIcon.UNPIN if self.isChecked() else FluentIcon.PIN
        size = 12
        rect = QRect((self.width() - size) // 2, (self.height() - size) // 2, size, size)
        icon.render(painter, rect)


class StandaloneWrapper(FramelessDialog):

    def __init__(self, dialog: TaskDraftDialog):
        super().__init__()
        self._dialog = dialog
        self.contentLayout = QVBoxLayout(self)
        self.pinButton: PinButton | None = None

        self._initWidget()
        self._initLayout()
        self._bind()

    def _initWidget(self) -> None:
        titleBar = FluentTitleBar(self)
        self.setTitleBar(titleBar)
        self.titleBar.maxBtn.hide()
        self.titleBar.iconLabel.hide()
        self.titleBar.setDoubleClickEnabled(False)
        self.titleBar.setFixedHeight(30)
        if os.environ.get("XDG_SESSION_TYPE") != "wayland" and not os.environ.get("WAYLAND_DISPLAY"):
            self.pinButton = PinButton(self.titleBar)
            self.pinButton.setChecked(cfg.isDraftPinned.value)
            self.pinButton.setToolTip(self.tr("取消置顶") if cfg.isDraftPinned.value else self.tr("置顶"))
            self.pinButton.installEventFilter(ToolTipFilter(self.pinButton))
        FluentStyleSheet.DIALOG.apply(self)

    def _initLayout(self) -> None:
        if self.pinButton is not None:
            self.titleBar.buttonLayout.insertWidget(0, self.pinButton)
        self.contentLayout.setContentsMargins(0, 30, 0, 0)
        self.contentLayout.setSpacing(0)

    def _bind(self) -> None:
        if self.pinButton is not None:
            self.pinButton.toggled.connect(self._onPinToggled)

    def _onPinToggled(self, isPinned: bool) -> None:
        self.pinButton.setToolTip(self.tr("取消置顶") if isPinned else self.tr("置顶"))
        cfg.set(cfg.isDraftPinned, isPinned)
        setWindowPinned(self, isPinned)

    def setContent(self, widget) -> None:
        self.contentLayout.addWidget(widget)

    def takeContent(self, widget) -> None:
        self.contentLayout.removeWidget(widget)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self.pinButton is not None and self.pinButton.isChecked():
            setWindowPinned(self, True)

    def event(self, e) -> bool:
        isHandled = super().event(e)
        if e.type() == QEvent.Type.LayoutRequest:
            self._refreshHeight()
        return isHandled

    def _refreshHeight(self) -> None:
        available = self.screen().availableGeometry()
        height = min(self.contentLayout.sizeHint().height(), available.height())
        self.setFixedHeight(height)
        self.move(self.x(), min(self.y(), available.bottom() - height + 1))

    def reject(self) -> None:
        self._dialog.reject()

    def closeEvent(self, event) -> None:
        event.ignore()
        self._dialog.reject()


class TaskDraftDialog(MessageBoxBase):
    isAbdm = True

    def __init__(self, draft: TaskDraft, featureService, categoryService, parent=None,
                 onSettingsRequested: Callable[[], None] | None = None):
        super().__init__(parent)
        self._draft = draft
        self._featureService = featureService
        self._categoryService = categoryService
        self._onSettingsRequested = onSettingsRequested
        self._parseTimer = QTimer(self, singleShot=True)
        self._standaloneWrapper = StandaloneWrapper(self)
        self.destroyed.connect(self._standaloneWrapper.deleteLater)
        self._isStandalone = False
        self._dragPos = QPoint()
        self.titleLabel = SubtitleLabel(self.tr("添加任务"), self)
        self.urlRow = UrlRow(self)
        self.categoryRow = CategoryRow(categoryService, self)
        self.pathRow = PathRow(self)
        self.nameRow = NameRow(self)
        self.subworkerRow = SubworkerRow(self)
        self.metaColumn = MetaColumn(self)
        self.progressBar = IndeterminateProgressBar(self)
        self.draftGroup = DraftCardGroup(self)
        self.batchButton = PushButton(FluentIcon.COPY, self.tr("批量添加"), self)
        self.importButton = PushButton(FluentIcon.FOLDER_ADD, self.tr("导入文件"), self)
        self.headerLayout = QHBoxLayout()
        self.formLayout = QVBoxLayout()
        self.mainLayout = QHBoxLayout()

        self._initWidget()
        self._initLayout()
        self._bind()

    @property
    def isActive(self) -> bool:
        return self.isVisible() or (self._isStandalone and self._standaloneWrapper.isVisible())

    @property
    def urlEdit(self):
        return self.urlRow.edit

    def _initWidget(self) -> None:
        self.hide()
        self._standaloneWrapper.setWindowTitle(self.titleLabel.text())
        self.widget.setFixedWidth(700)
        self.progressBar.hide()
        self._fileTypes = self._featureService.fileTypes()
        self.importButton.setVisible(bool(self._fileTypes))

        self.buttonLayout.removeWidget(self.yesButton)
        self.yesButton.hide()
        self.yesButton.deleteLater()
        self.yesButton = None
        self.downloadButton = PrimarySplitPushButton(self.tr("下载"), self.buttonGroup)
        self.downloadButton.setDropIcon(FluentIcon.HISTORY)
        self.downloadButton.dropButton.setToolTip(self.tr("稍后下载"))
        self.downloadButton.dropButton.installEventFilter(ToolTipFilter(self.downloadButton.dropButton))
        self.downloadButton.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.downloadButton.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.downloadButton.hBoxLayout.setAlignment(self.downloadButton.button, Qt.AlignmentFlag(0))
        self.buttonLayout.insertWidget(0, self.downloadButton, 1, Qt.AlignmentFlag.AlignVCenter)
        self.cancelButton.setText(self.tr("取消"))

    def _initLayout(self) -> None:
        self.headerLayout.addWidget(self.titleLabel)
        self.headerLayout.addStretch(1)
        self.headerLayout.addWidget(self.batchButton)
        self.headerLayout.addWidget(self.importButton)

        self.formLayout.setContentsMargins(0, 0, 0, 0)
        self.formLayout.setSpacing(8)
        self.formLayout.addWidget(self.categoryRow)
        self.formLayout.addWidget(self.pathRow)
        self.formLayout.addWidget(self.nameRow)

        self.mainLayout.setContentsMargins(0, 0, 0, 0)
        self.mainLayout.setSpacing(16)
        self.mainLayout.addLayout(self.formLayout, 1)
        self.mainLayout.addWidget(self.metaColumn, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)

        self.viewLayout.addLayout(self.headerLayout)
        self.viewLayout.addWidget(self.urlRow)
        self.viewLayout.addWidget(self.progressBar)
        self.viewLayout.addLayout(self.mainLayout)
        self.viewLayout.addWidget(self.subworkerRow)
        self.viewLayout.addWidget(self.draftGroup)

        self.draftGroup.setVisible(False)

    def _bind(self) -> None:
        self._parseTimer.setInterval(1000)
        self._parseTimer.timeout.connect(self._onParseNeeded)
        self.urlRow.edit.textChanged.connect(self._parseTimer.start)
        self.urlRow.pasteRequested.connect(self._onPasteClicked)
        if self._onSettingsRequested is not None:
            self.pathRow.settingsRequested.connect(self._onSettingsRequested)
        self.categoryRow.changed.connect(self._onParseNeeded)
        self.categoryRow.setVisible(cfg.isCategoryEnabled.value)
        cfg.isCategoryEnabled.valueChanged.connect(self._onCategoryEnabledChanged)
        self.pathRow.folderPicker.pathChanged.connect(self._onOptionsChanged)
        self.subworkerRow.slider.valueChanged.connect(self._onOptionsChanged)
        self.nameRow.changed.connect(self._applyName)

        self._draft.parsingBusyChanged.connect(self.progressBar.setVisible, owner=self)
        self._draft.parseSucceeded.connect(self._onParseSucceeded, owner=self)
        self._draft.parseFailed.connect(self._onParseFailed, owner=self)
        self.draftGroup.refreshRequested.connect(self._draft.refreshFailed)
        self._draft.itemsChanged.connect(self._onItemsChanged, owner=self)
        self._draft.itemsCleared.connect(self._onCleared, owner=self)

        self.downloadButton.clicked.connect(self._accept)
        self.downloadButton.dropDownClicked.connect(lambda: self._accept(autoStart=False))
        self.batchButton.clicked.connect(self._onBatchClicked)
        self.importButton.clicked.connect(self._onImportClicked)

    def showStandalone(self) -> None:
        if not self.isActive:
            self._resetOptions()

        if self._isStandalone and self._standaloneWrapper.isVisible():
            raiseWindow(self._standaloneWrapper)
            self.urlRow.edit.setFocus()
            self.urlRow.edit.moveCursor(QTextCursor.MoveOperation.End)
            return

        if self.isVisible() and not self._isStandalone:
            self.setGraphicsEffect(None)
            self.widget.setGraphicsEffect(None)
            QDialog.done(self, QDialog.DialogCode.Rejected)

        if not self._isStandalone:
            self._toStandalone()

        raiseWindow(self._standaloneWrapper)

        if not self.urlRow.edit.toPlainText().strip():
            urls = self._clipboardUrls()
            if urls:
                self.urlRow.edit.appendPlainText("\n".join(urls))
        self.urlRow.edit.setFocus()
        self.urlRow.edit.moveCursor(QTextCursor.MoveOperation.End)

    def showMask(self) -> int:
        if not self.isActive:
            self._resetOptions()
        if self._isStandalone:
            self._toMask()

        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(0, 0, parent.width(), parent.height())
            self.windowMask.resize(self.size())
        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 50))
        self.setMaskColor(QColor(0, 0, 0, 76))

        if not self.urlRow.edit.toPlainText().strip():
            urls = self._clipboardUrls()
            if urls:
                self.urlRow.edit.appendPlainText("\n".join(urls))
        self.urlRow.edit.setFocus()
        self.urlRow.edit.moveCursor(QTextCursor.MoveOperation.End)

        return self.exec()

    def addUrls(self, urls: list[str]) -> None:
        if not urls:
            return
        existing = set(self._urls())
        toAdd = [stripped for u in urls if (stripped := u.strip()) and stripped not in existing]
        if not toAdd:
            return
        self.urlRow.edit.appendPlainText("\n".join(toAdd))
        self._parseTimer.stop()
        self._onParseNeeded()

    def addParsedTasks(self, tasks: list[Task], error: TaskError | None = None) -> None:
        if not tasks:
            return
        # 浏览器扩展/aria2 推过来的任务：addParsedTasks 里 emit 时输入框还是空的，
        # 等 URL 落进输入框后再刷一次，文件名才会回填
        newUrls = self._draft.addParsedTasks(tasks)
        if newUrls:
            self.urlRow.edit.appendPlainText("\n".join(newUrls))
        self._parseTimer.stop()
        self._refreshStats()
        if error is not None:
            QTimer.singleShot(0, lambda: self._showAddError(tasks, error))

    def done(self, code: int, autoStart=True) -> None:
        if code == QDialog.DialogCode.Accepted:
            self._draft.confirm(autoStart=autoStart)
            if self._draft.urls():
                self.urlRow.edit.setPlainText("\n".join(self._draft.urls()))
                return
            addRecentFolder(str(self.pathRow.options()["outputFolder"]))
        else:
            self._draft.clear()

        self.urlRow.edit.clear()
        self._parseTimer.stop()
        self.draftGroup.clear()
        self.draftGroup.updateStats(0, 0, 0)
        self.draftGroup.setVisible(False)
        self.nameRow.setName("")
        self.metaColumn.setMeta(0, None)

        if self._isStandalone:
            self._standaloneWrapper.hide()
        else:
            super().done(code)

    def validate(self) -> bool:
        self._parseTimer.stop()
        self._onParseNeeded()
        return self._draft.canConfirm()

    def eventFilter(self, obj, event: QEvent):
        if obj is not self.windowMask:
            return super().eventFilter(obj, event)

        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._dragPos = event.pos()
            return True

        if event.type() == QEvent.Type.MouseMove and not self._dragPos.isNull():
            window = self.window()
            if window.isMaximized():
                window.showNormal()
            position = window.pos() + event.pos() - self._dragPos
            position.setX(max(0, position.x()))
            position.setY(max(0, position.y()))
            window.move(position)
            return True

        if event.type() == QEvent.Type.MouseButtonRelease:
            self._dragPos = QPoint()

        return super().eventFilter(obj, event)

    def _toStandalone(self) -> None:
        self._hBoxLayout.removeWidget(self.widget)
        self._standaloneWrapper.setContent(self.widget)
        self.widget.setStyleSheet("#centerWidget { border: none; border-radius: 0; }")
        self.widget.setMaximumWidth(16777215)
        self.widget.show()
        self._isStandalone = True

    def _toMask(self) -> None:
        self._standaloneWrapper.hide()
        self._standaloneWrapper.takeContent(self.widget)
        self.widget.setStyleSheet("")
        self.widget.setMaximumWidth(700)
        self._hBoxLayout.addWidget(self.widget, 1, Qt.AlignmentFlag.AlignCenter)
        self.widget.show()
        self._isStandalone = False

    def _accept(self, autoStart=True) -> None:
        if self.validate():
            self.done(QDialog.DialogCode.Accepted, autoStart=autoStart)

    def _options(self) -> dict:
        options: dict = {}
        options.update(self.categoryRow.options())
        options.update(self.pathRow.options())
        options.update(self.subworkerRow.options())
        return options

    def _resetOptions(self) -> None:
        self.categoryRow.reset()
        self.pathRow.reset()
        self.subworkerRow.reset()

    def _onCategoryEnabledChanged(self, isEnabled: bool) -> None:
        self.categoryRow.setVisible(isEnabled)
        self.categoryRow.applyDefault()
        self._onParseNeeded()

    def _onOptionsChanged(self) -> None:
        self._draft.setBaseOptions(self._options())

    def _onParseNeeded(self) -> None:
        self._draft.setBaseOptions(self._options())
        self._draft.setUrls(self._urls())

    def _onParseSucceeded(self, url: str, task: Task) -> None:
        # 先回填名字再建卡片：建卡片出问题不该把文件名一起丢掉
        self._refreshStats()
        try:
            self._buildCard(url)
        except Exception:
            logger.opt(exception=True).warning("构建解析结果卡片失败 {}", url)

    def _buildCard(self, url: str) -> None:
        task = self._draft.taskByUrl(url)
        if task is None:
            return
        card = self._featureService.draftCard(task, self.draftGroup)
        if card is None:
            return
        card.categoryPicked.connect(lambda cid: self._draft.setUrlCategory(url, cid))
        card.editRequested.connect(lambda u=url: self._onEditRequested(u))
        self.draftGroup.addCard(url, card)

    def _dialogParent(self):
        return self._standaloneWrapper if self._isStandalone else self.window()

    def _onEditRequested(self, url: str) -> None:
        from app.view.dialogs.edit_task import DraftEditDialog

        task = self._draft.taskByUrl(url)
        if task is None:
            return
        parent = self._dialogParent()
        dialog = DraftEditDialog(task, self._featureService.optionCards(task, parent), parent)
        dialog.exec()
        dialog.deleteLater()

    def _onParseFailed(self, url: str, error: TaskError) -> None:
        if url not in self._urls():
            self.urlRow.edit.appendPlainText(url)
        card = FailedDraftCard(url, toLocalizedError(error), self.draftGroup)
        card.refreshRequested.connect(lambda: self._draft.refresh(url))
        self.draftGroup.addCard(url, card)
        self._refreshStats()

    def _onPasteClicked(self) -> None:
        urls = self._clipboardUrls()
        if not urls:
            text = QApplication.clipboard().text().strip()
            urls = [line.strip() for line in text.splitlines() if line.strip()]
        if not urls:
            return
        self.addUrls(urls)
        self.urlRow.edit.setFocus()
        self.urlRow.edit.moveCursor(QTextCursor.MoveOperation.End)

    def _applyName(self, name: str) -> None:
        urls = self._urls()
        if len(urls) != 1:
            return
        task = self._draft.taskByUrl(urls[0])
        if task is None:
            return
        if not name:
            self.nameRow.setName(task.name)
            return
        if task.name == name:
            return
        task.setName(name)
        self._buildCard(urls[0])

    def _showAddError(self, tasks: list[Task], error: TaskError) -> None:
        bar = InfoBar(
            icon=InfoBarIcon.ERROR,
            title=self.tr("无法添加任务"),
            content=toLocalizedError(error),
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            duration=-1,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self._standaloneWrapper if self._isStandalone else self,
        )
        if any(task.outputFolder.is_relative_to(cfg.downloadFolder.value) for task in tasks):
            button = PushButton(self.tr("更改默认文件夹"))
            button.clicked.connect(lambda: self._onChangeDefaultFolderClicked(bar))
            bar.addWidget(button)
        bar.show()

    def _onChangeDefaultFolderClicked(self, bar: InfoBar) -> None:
        folder = QFileDialog.getExistingDirectory(self._dialogParent(), self.tr("选择默认下载文件夹"), str(Path.home()))
        if not folder:
            return
        cfg.set(cfg.downloadFolder, folder)
        addRecentFolder(folder)
        self.pathRow.reset()
        bar.close()

    def _onItemsChanged(self) -> None:
        self.draftGroup.setUrls([item.url for item in self._draft.items() if item.task or item.error])
        self._refreshStats()

    def _onCleared(self) -> None:
        self.draftGroup.clear()
        self.draftGroup.updateStats(0, 0, 0)
        self._refreshStats()

    def _refreshStats(self) -> None:
        urls = self._urls()
        tasks = [self._draft.taskByUrl(url) for url in urls]
        # 名字先刷：后面的统计、卡片刷新出异常也不该把文件名一起丢掉
        self._refreshNameRow(urls, tasks)
        successCount = sum(1 for t in tasks if t is not None)
        totalSize = sum(t.fileSize for t in tasks if t is not None and t.fileSize > 0)
        self.draftGroup.updateStats(successCount, self._draft.failCount(), totalSize)
        self._refreshMeta(tasks)
        self._refreshParseSection(urls)

    def _refreshMeta(self, tasks: list) -> None:
        if len(tasks) == 1 and tasks[0] is not None:
            task = tasks[0]
            self.metaColumn.setMeta(task.fileSize, self._canResume(task))
            return
        totalSize = sum(t.fileSize for t in tasks if t is not None and t.fileSize > 0)
        self.metaColumn.setMeta(totalSize, None)

    def _canResume(self, task: Task) -> bool | None:
        steps = task.steps
        if not steps:
            return None
        return getattr(steps[0], "canUseRangeRequests", None)

    def _refreshNameRow(self, urls: list[str], tasks: list) -> None:
        if len(urls) == 1:
            task = tasks[0]
        elif not urls:
            # 解析回调可能早于 URL 落进输入框，这时以草稿里唯一的条目为准
            items = self._draft.items()
            task = items[0].task if len(items) == 1 else None
        else:
            task = None
        if task is None:
            self.nameRow.setName("")
            return
        if not self.nameRow.name():
            self.nameRow.setName(task.name)

    def _refreshParseSection(self, urls: list[str]) -> None:
        if not urls:
            self.draftGroup.setVisible(False)
            return
        if len(urls) > 1:
            self.draftGroup.setVisible(True)
            return
        item = self._draft.itemByUrl(urls[0])
        self.draftGroup.setVisible(item is not None and item.error is not None)

    def _urls(self) -> list[str]:
        text = self.urlRow.edit.toPlainText()
        if not text:
            return []
        return [line.strip() for line in text.splitlines() if line.strip()]

    def _clipboardUrls(self) -> list[str]:
        text = QApplication.clipboard().text()
        return [url for line in text.splitlines()
                if (url := line.strip()) and self._featureService.match(url)]

    def _onBatchClicked(self) -> None:
        from app.view.dialogs.batch_url import BatchUrlDialog
        dialog = BatchUrlDialog(self._dialogParent())
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.addUrls(dialog.urls())
        dialog.deleteLater()

    def _onImportClicked(self) -> None:
        globs = [f"*{ext}" for ft in self._fileTypes for ext in ft.extensions]
        nameFilters = [self.tr("所有可导入文件 ({0})").format(" ".join(globs))]
        nameFilters += [
            f"{ft.displayName} ({' '.join(f'*{ext}' for ext in ft.extensions)})"
            for ft in self._fileTypes
        ]
        paths, _ = QFileDialog.getOpenFileNames(self._dialogParent(), self.tr("导入文件"), "", ";;".join(nameFilters))
        if paths:
            self.addUrls([Path(p).as_uri() for p in paths])
