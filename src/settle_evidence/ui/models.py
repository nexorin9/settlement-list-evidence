"""表格模型层：QAbstractTableModel 骨架（粘性表头 / 行悬停由视图与 QSS 承担）。

本文件只交付「模型骨架 + 视图工厂」，不接业务数据（T13 接线 state 与 runtime）。
硬约束（uis/UI_BASELINE.md）：

- 数值列右对齐 + tabular-nums（模型发 TextAlignmentRole / FontRole，视图消费）；
- 超过 200 行分页（模型内置 page_size=200，视图不整表重建）；
- 空态渲染在视图层（StatePanel），模型空数据时发空行而不是抛异常。
"""

from __future__ import annotations

from typing import Any, Sequence

from PySide6.QtCore import (
    QAbstractListModel,
    QAbstractTableModel,
    QModelIndex,
    Qt,
)
from PySide6.QtGui import QFont

from . import theme

# 分页阈值：超过 200 行走分页（基线「表格是核查类产品的主界面」）。
PAGE_SIZE_THRESHOLD = 200


class VerdictTableModel(QAbstractTableModel):
    """差异表模型骨架：列固定，数据为 dict 行，支持分页与勾选列。

    勾选列（check）发 CheckStateRole 与可编辑标记。T14 人工确认门：

    - 行数据带 ``basis_ok`` 键时，出处缺失（basis_guard 作废/无出处）的行
      勾选格不带 ItemIsEnabled——勾选框呈禁用态，不可勾选；
      ``basis_ok`` 缺省为 True（骨架期行为不变）；
    - 勾选的写回（store.confirm_verdict + CONFIRM 审计）在 T14 接线层
      （workspace）消费 :meth:`set_confirmed` 与视图点击，模型不碰业务库。
    """

    #: (表头文字, 数据键)。数值列见 NUMERIC_KEYS。
    COLUMNS: tuple[tuple[str, str], ...] = (
        ("勾选", "check"),
        ("字段", "field"),
        ("清单值", "list_value"),
        ("首页值", "home_value"),
        ("结论", "verdict"),
        ("规则", "rule_id"),
        ("字典版本", "dict_version"),
        ("出处", "basis"),
    )

    #: 右对齐 + tabular-nums 的数据键（计数/金额类列）。「出处」列显示出处计数，
    #: 完整出处（record_id/para_no/start_index）在 tooltip 里点回原文。
    NUMERIC_KEYS: frozenset[str] = frozenset({"basis", "amount_total", "count"})

    CHECK_COLUMN = 0

    def __init__(self, rows: list[dict[str, Any]] | None = None, parent: Any = None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = list(rows or [])
        self._page_size = PAGE_SIZE_THRESHOLD
        self._page = 0

    # ------------------------------------------------------------ 勾选可用性（T14 确认门）

    @staticmethod
    def is_checkable(row: dict[str, Any]) -> bool:
        """该行是否允许人工勾选：出处缺失（basis_ok=False）的行不可勾选。

        ``basis_ok`` 缺省 True——骨架期与无出处语义之外的行保持可勾选；
        接线层从库装行时显式写入 ``basis_ok = bool(basis_refs)``。
        """
        return bool(row.get("basis_ok", True))

    # ------------------------------------------------------------ 数据访问

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        """整表替换（T13 会做增量刷新；骨架先用 reset，语义一致）。"""
        self.beginResetModel()
        self._rows = list(rows)
        self._page = min(self._page, max(self.page_count() - 1, 0))
        self.endResetModel()

    def rows(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def page_count(self) -> int:
        if self._page_size <= 0:
            return 1
        return max((len(self._rows) + self._page_size - 1) // self._page_size, 1)

    @property
    def page(self) -> int:
        return self._page

    def set_page(self, page: int) -> None:
        page = max(0, min(page, self.page_count() - 1))
        if page != self._page:
            self._page = page
            top_left = self.index(0, 0)
            bottom_right = self.index(self.page_row_count() - 1, len(self.COLUMNS) - 1)
            self.dataChanged.emit(top_left, bottom_right)

    def page_rows(self) -> list[dict[str, Any]]:
        start = self._page * self._page_size
        return self._rows[start : start + self._page_size]

    def page_row_count(self) -> int:
        return len(self.page_rows())

    def needs_pagination(self) -> bool:
        return len(self._rows) > self._page_size

    # ------------------------------------------------------------ 模型协议

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return self.page_row_count()

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self.COLUMNS)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self.page_rows()[index.row()]
        key = self.COLUMNS[index.column()][1]

        if role == Qt.ItemDataRole.DisplayRole:
            if key == "check":
                return ""  # 勾选列不显示文字，只显示勾选框
            if key == "basis":
                # 出处列 = 计数（右对齐 tabular-nums）；0 出处显式标「0」，
                # 「无出处不进提交集」的语义在 tooltip 与 T33 出处强校验里。
                return str(len(row.get("basis_refs") or []))
            return str(row.get(key, ""))

        if role == Qt.ItemDataRole.TextAlignmentRole and key in self.NUMERIC_KEYS:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        if role == Qt.ItemDataRole.FontRole and key in self.NUMERIC_KEYS:
            return theme.apply_tabular_nums(QFont())

        if role == Qt.ItemDataRole.CheckStateRole and index.column() == self.CHECK_COLUMN:
            # 模型产出的结论默认不勾选（人工确认门默认全不勾，T14 接勾选写回）。
            checked = bool(row.get("confirmed", False))
            return (
                Qt.CheckState.Checked
                if checked
                else Qt.CheckState.Unchecked
            )

        if role == Qt.ItemDataRole.ToolTipRole and key == "basis":
            refs = row.get("basis_refs") or []
            return "\n".join(
                f"{ref.get('record_id', '')} 第 {ref.get('para_no', '')} 段 "
                f"start_index={ref.get('start_index', '')}"
                for ref in refs
            ) or "无出处：该条结论不计入判定、不进提交集"

        if role == Qt.ItemDataRole.ToolTipRole and key == "check" and not self.is_checkable(row):
            return (
                "不可勾选：该条结论无出处（出处未命中已检索段落，basis_guard 已作废），"
                "按出处强校验规则不进提交集；请核对原文后重新取证。"
            )

        return None

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.COLUMNS[section][0]
        if orientation == Qt.Orientation.Vertical and role == Qt.ItemDataRole.DisplayRole:
            return str(section + 1 + self._page * self._page_size)
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.isValid() and index.column() == self.CHECK_COLUMN:
            row = self.page_rows()[index.row()]
            if not self.is_checkable(row):
                # 出处缺失：勾选框禁用态（只可勾选标记、不可启用），不可勾选断言在 tests。
                return Qt.ItemFlag.ItemIsUserCheckable
            return base | Qt.ItemFlag.ItemIsUserCheckable
        return base

    def set_confirmed(self, page_row: int, checked: bool) -> bool:
        """写回一行的勾选状态并发 dataChanged（增量刷新，不整表重建）。

        返回是否实际写入；不可勾选的行拒绝写入（确认门在接线层先拦，这里是
        模型侧的第二道闸）。库里 confirmed/confirmed_by/confirmed_at 的落账
        由接线层走 store.confirm_verdict，模型只持有界面行数据。
        """
        if page_row < 0 or page_row >= len(self.page_rows()):
            return False
        row = self.page_rows()[page_row]
        if not self.is_checkable(row):
            return False
        if bool(row.get("confirmed", False)) == bool(checked):
            return False
        row["confirmed"] = bool(checked)
        index = self.index(page_row, self.CHECK_COLUMN)
        self.dataChanged.emit(index, index)
        return True

    def setData(self, index: QModelIndex, value: Any, role: int = Qt.ItemDataRole.EditRole) -> bool:  # noqa: N802
        """CheckStateRole 通道：视图/委托若走标准编辑路径，同样受确认门约束。"""
        if (
            index.isValid()
            and role == Qt.ItemDataRole.EditRole
            and index.column() == self.CHECK_COLUMN
        ):
            checked = value == Qt.CheckState.Checked or value is True
            return self.set_confirmed(index.row(), checked)
        return False


class SimpleListModel(QAbstractListModel):
    """病例列表 / 取证链步骤视图的轻量模型骨架。

    行数据为 dict，至少含 ``title``；可选 ``subtitle`` / ``state``
    （state 用于左侧病例列表按状态分组着色，T13 接 state 库）。

    T13 增量刷新：:meth:`replace_row` 只发 dataChanged（数据变化），
    结构变化（行数/行序变了）才走 :meth:`set_rows` 的 reset；
    ``bold`` 键让分组标题行以粗体渲染（FontRole，不写裸字号）。
    """

    def __init__(self, rows: list[dict[str, Any]] | None = None, parent: Any = None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = list(rows or [])

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def replace_row(self, index: int, row: dict[str, Any]) -> None:
        """行级替换：只发 dataChanged，不触发整表 reset（T13 增量刷新）。"""
        if 0 <= index < len(self._rows):
            self._rows[index] = row
            item_index = self.index(index, 0)
            self.dataChanged.emit(item_index, item_index)

    def rows(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        row = self._rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return str(row.get("title", ""))
        if role == Qt.ItemDataRole.ToolTipRole:
            return str(row.get("subtitle", "")) or None
        if role == Qt.ItemDataRole.FontRole and row.get("bold"):
            from PySide6.QtGui import QFont

            font = QFont()
            font.setBold(True)  # 分组标题行：只置粗细，字号仍走主题 QSS 令牌
            return font
        return None


def make_table_view(model: Any, parent: Any = None) -> Any:
    """表格视图工厂：粘性表头、行悬停/选中、键盘焦点、分页提示。

    悬停与选中样式在 theme.qss（QTableView::item:hover / :selected），
    焦点环走 QSS :focus；这里只置行为属性，不写裸样式。
    """
    from PySide6.QtWidgets import QTableView

    view = QTableView(parent)
    view.setModel(model)
    view.setAlternatingRowColors(True)
    view.setSelectionBehavior(view.SelectionBehavior.SelectRows)
    view.setSelectionMode(view.SelectionMode.SingleSelection)
    view.setEditTriggers(view.EditTrigger.NoEditTriggers)
    view.setWordWrap(False)
    view.horizontalHeader().setStretchLastSection(True)
    view.horizontalHeader().setHighlightSections(False)
    view.verticalHeader().setVisible(False)
    view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # 焦点可见态不得省略
    return view


def make_list_view(model: Any, parent: Any = None) -> Any:
    """列表视图工厂（病例列表 / 取证链步骤）：键盘焦点 + 行选中。"""
    from PySide6.QtWidgets import QListView

    view = QListView(parent)
    view.setModel(model)
    view.setEditTriggers(view.EditTrigger.NoEditTriggers)
    view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    view.setUniformItemSizes(True)
    return view


__all__ = [
    "PAGE_SIZE_THRESHOLD",
    "SimpleListModel",
    "VerdictTableModel",
    "make_list_view",
    "make_table_view",
]
