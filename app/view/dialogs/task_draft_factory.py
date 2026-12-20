from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from app.config.cfg import PopupStyle, cfg

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

    from app.services.category_service import CategoryService
    from app.services.feature_service import FeatureService
    from app.services.task_draft import TaskDraft
    from app.view.dialogs.task_draft import TaskDraftDialog


def createTaskDraftDialog(
    draft: TaskDraft,
    featureService: FeatureService,
    categoryService: CategoryService,
    parent: QWidget | None = None,
    onSettingsRequested: Callable[[], None] | None = None,
) -> TaskDraftDialog:
    if cfg.popupStyle.value == PopupStyle.ABDM:
        from app.view.dialogs.task_draft_abdm import TaskDraftDialog as AbdmTaskDraftDialog
        return AbdmTaskDraftDialog(
            draft, featureService, categoryService, parent=parent,
            onSettingsRequested=onSettingsRequested,
        )
    from app.view.dialogs.task_draft import TaskDraftDialog
    return TaskDraftDialog(draft, featureService, categoryService, parent=parent)
