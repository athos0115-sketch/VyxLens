"""VyxLens 상세 설정 창 및 단어·숙어 사전 편집기 모듈.

Darkroom Filament v1.1 규격을 준수하며, 별도 독립 윈도우(`SettingsWindow`)와
일시정지 우클릭 `[사전 내용 편집]`에서 호출하는 `DictionaryEditorDialog`를 제공한다.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vyxlens.config_store import (
    DEFAULT_PROFILE_NAME,
    DEFAULT_SYSTEM_FONT_FAMILY,
    ConfigStore,
    register_custom_font,
    resolve_font_family,
)
from vyxlens.dictionary import DictionaryManager
from vyxlens.models import CaptureConfig, ROIConfig, TranslationConfig, TypographyConfig
from vyxlens.theme import px_int
from vyxlens.ui_widgets import EmberCoreDot, HairlineDivider, WarmRimCard

_NAV_PAGES: tuple[tuple[str, str], ...] = (
    ("영역 · 우선순위", "자막 감지 영역을 추가·배치하고 First-Hit 우선순위를 지정합니다"),
    ("타이포그래피", "자막 폰트, 커스텀 글꼴, 자간, 줄 간격 및 다중 라인 병합을 설정합니다"),
    ("캡처 · 연동", "캡처 민감도, 안정화 횟수, 잔상 유지 및 eMeet 노브 연동을 설정합니다"),
    ("단어·숙어 사전", "고유명사와 관용구를 원문 → 치환어 형태로 등록하고 즉시 편집합니다"),
    ("프로필 관리", "세팅 프로필을 저장·전환·백업(JSON)·삭제하고 기본값을 복원합니다"),
)


def _repolish(widget: QWidget) -> None:
    """동적 프로퍼티 변경 후 QSS 상태를 즉시 재적용한다."""
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


class _DictionaryEditorPanel(QWidget):
    """`DictionaryEditorDialog`와 `SettingsWindow` 사전 탭이 공유하는 CRUD 패널."""

    dictionary_changed = pyqtSignal()

    def __init__(
        self,
        dictionary_manager: DictionaryManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._dict_manager = dictionary_manager
        self._syncing_table = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(px_int("--space-3"))

        top_row = QHBoxLayout()
        top_row.setSpacing(px_int("--space-2"))

        self.enabled_checkbox = QCheckBox("단어·숙어 사전 우선 치환 활성화", self)
        self.enabled_checkbox.toggled.connect(self._on_enabled_toggled)

        self.count_label = QLabel("0개 항목", self)
        self.count_label.setProperty("role", "muted")

        top_row.addWidget(self.enabled_checkbox)
        top_row.addStretch(1)
        top_row.addWidget(self.count_label)
        layout.addLayout(top_row)

        # 빠른 추가/수정 입력 바
        input_row = QHBoxLayout()
        input_row.setSpacing(px_int("--space-2"))

        self.source_input = QLineEdit(self)
        self.source_input.setProperty("role", "darkroom-input")
        self.source_input.setPlaceholderText("원문 (예: 固有名詞 / Arasaka)")
        self.source_input.textChanged.connect(self._clear_error)

        arrow_label = QLabel("→", self)
        arrow_label.setProperty("role", "secondary")

        self.target_input = QLineEdit(self)
        self.target_input.setProperty("role", "darkroom-input")
        self.target_input.setPlaceholderText("자연스러운 치환어/표현")
        self.target_input.textChanged.connect(self._clear_error)

        self.add_update_button = QPushButton("추가 / 수정", self)
        self.add_update_button.setProperty("role", "cta")
        self.add_update_button.clicked.connect(self._on_add_or_update)

        self.delete_button = QPushButton("선택 삭제", self)
        self.delete_button.setProperty("role", "danger")
        self.delete_button.clicked.connect(self._on_delete_selected)

        input_row.addWidget(self.source_input, 2)
        input_row.addWidget(arrow_label)
        input_row.addWidget(self.target_input, 2)
        input_row.addWidget(self.add_update_button)
        input_row.addWidget(self.delete_button)
        layout.addLayout(input_row)

        self.error_label = QLabel("", self)
        self.error_label.setProperty("role", "error")
        self.error_label.hide()
        layout.addWidget(self.error_label)

        # 원문 / 치환어 테이블 (셀 직접 편집 즉시 저장)
        self.table = QTableWidget(0, 2, self)
        self.table.setProperty("role", "darkroom-table")
        self.table.setHorizontalHeaderLabels(["원문", "치환어"])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        if header is not None:
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        v_header = self.table.verticalHeader()
        if v_header is not None:
            v_header.setVisible(False)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.itemChanged.connect(self._on_table_item_changed)
        layout.addWidget(self.table, 1)

        self.refresh()

    def refresh(self) -> None:
        """`DictionaryManager`의 최신 항목과 활성화 상태를 테이블에 반영한다."""
        self._syncing_table = True
        try:
            self.enabled_checkbox.blockSignals(True)
            self.enabled_checkbox.setChecked(self._dict_manager.is_enabled())
            self.enabled_checkbox.blockSignals(False)

            entries = self._dict_manager.list_entries()
            self.table.setRowCount(0)
            for row_idx, (source, target) in enumerate(entries.items()):
                self.table.insertRow(row_idx)
                src_item = QTableWidgetItem(source)
                src_item.setData(Qt.ItemDataRole.UserRole, source)
                dst_item = QTableWidgetItem(target)
                self.table.setItem(row_idx, 0, src_item)
                self.table.setItem(row_idx, 1, dst_item)

            self.count_label.setText(f"{len(entries)}개 항목")
        finally:
            self._syncing_table = False

    def _clear_error(self) -> None:
        self.source_input.setProperty("state", "")
        _repolish(self.source_input)
        self.error_label.hide()

    def _show_error(self, message: str) -> None:
        self.source_input.setProperty("state", "error")
        _repolish(self.source_input)
        self.error_label.setText(message)
        self.error_label.show()

    def _on_enabled_toggled(self, checked: bool) -> None:
        self._dict_manager.set_enabled(checked)
        self.dictionary_changed.emit()

    def _on_selection_changed(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        src_item = self.table.item(row, 0)
        dst_item = self.table.item(row, 1)
        if src_item is not None:
            self.source_input.setText(src_item.text())
        if dst_item is not None:
            self.target_input.setText(dst_item.text())

    def _on_add_or_update(self) -> None:
        source = self.source_input.text().strip()
        target = self.target_input.text().strip()
        if not source:
            self._show_error("원문(source)을 입력해 주세요")
            return
        self._dict_manager.add_entry(source, target)
        self._clear_error()
        self.refresh()
        self.dictionary_changed.emit()

    def _on_delete_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        src_item = self.table.item(row, 0)
        if src_item is None:
            return
        source = src_item.text().strip()
        if source and self._dict_manager.remove_entry(source):
            self.source_input.clear()
            self.target_input.clear()
            self.refresh()
            self.dictionary_changed.emit()

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._syncing_table:
            return
        row = item.row()
        src_item = self.table.item(row, 0)
        dst_item = self.table.item(row, 1)
        if src_item is None or dst_item is None:
            return

        old_source = str(src_item.data(Qt.ItemDataRole.UserRole) or "")
        new_source = src_item.text().strip()
        new_target = dst_item.text()

        if not new_source:
            # 빈 원문으로 수정 시도 시 이전 키로 복원
            self._syncing_table = True
            try:
                src_item.setText(old_source)
            finally:
                self._syncing_table = False
            self._show_error("원문은 비어 있을 수 없습니다")
            return

        self._syncing_table = True
        try:
            if old_source and old_source != new_source:
                self._dict_manager.remove_entry(old_source)
            self._dict_manager.update_entry(new_source, new_target)
            src_item.setData(Qt.ItemDataRole.UserRole, new_source)
            self.count_label.setText(f"{len(self._dict_manager.list_entries())}개 항목")
        finally:
            self._syncing_table = False

        self._clear_error()
        self.dictionary_changed.emit()


class DictionaryEditorDialog(QDialog):
    """일시정지 우클릭 `[사전 내용 편집]`에서 독립적으로 열리는 사전 편집 다이얼로그."""

    dictionary_changed = pyqtSignal()

    def __init__(
        self,
        dictionary_manager: DictionaryManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("VyxLens 사전 내용 편집")
        self.setModal(False)
        self.resize(640, 460)

        root = QVBoxLayout(self)
        pad = px_int("--space-5")
        root.setContentsMargins(pad, pad, pad, pad)
        root.setSpacing(px_int("--space-3"))

        title = QLabel("단어 · 숙어 사전 편집기", self)
        title.setProperty("role", "card-title")
        subtitle = QLabel(
            "셀을 더블클릭하거나 상단 입력 바에서 자연스러운 표현으로 바로 수정·저장할 수 있습니다",
            self,
        )
        subtitle.setProperty("role", "secondary")
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        self.panel = _DictionaryEditorPanel(dictionary_manager, self)
        self.panel.dictionary_changed.connect(self.dictionary_changed.emit)
        root.addWidget(self.panel, 1)

        # 외부/테스트 접근 편의를 위한 위젯 별칭
        self.enabled_checkbox = self.panel.enabled_checkbox
        self.table = self.panel.table
        self.source_input = self.panel.source_input
        self.target_input = self.panel.target_input
        self.add_update_button = self.panel.add_update_button
        self.delete_button = self.panel.delete_button

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.close_button = QPushButton("닫기", self)
        self.close_button.setProperty("role", "ghost")
        self.close_button.clicked.connect(self.close)
        footer.addWidget(self.close_button)
        root.addLayout(footer)

    def refresh(self) -> None:
        """사전 테이블을 최신 상태로 다시 불러온다."""
        self.panel.refresh()


class SettingsWindow(QMainWindow):
    """VyxLens 상세 설정 독립 윈도우 (Darkroom Filament v1.1)."""

    rois_changed = pyqtSignal(list)
    roi_preview_toggled = pyqtSignal(bool)
    typography_changed = pyqtSignal(object)
    capture_changed = pyqtSignal(object)
    emeet_settings_changed = pyqtSignal(bool, str, bool)
    dictionary_changed = pyqtSignal()
    profile_changed = pyqtSignal(str)

    def __init__(
        self,
        config_store: ConfigStore,
        dictionary_manager: DictionaryManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = config_store
        self._dict_manager = dictionary_manager
        self._syncing = False

        self.setWindowTitle("VyxLens 상세 설정")
        self.setMinimumSize(820, 560)
        self.resize(960, 640)

        central = QWidget(self)
        self.setCentralWidget(central)

        root = QHBoxLayout(central)
        margin = px_int("--space-4")
        root.setContentsMargins(margin, margin, margin, margin)
        root.setSpacing(px_int("--space-4"))

        # 1. 좌측 사이드바 네비게이션
        self.sidebar = WarmRimCard(
            central,
            warm_rim=False,
            surface_token="--bg-sidebar",
            radius=px_int("--radius-card"),
        )
        self.sidebar.setFixedWidth(216)
        side_layout = QVBoxLayout(self.sidebar)
        side_layout.setContentsMargins(
            px_int("--space-3"),
            px_int("--space-4"),
            px_int("--space-3"),
            px_int("--space-4"),
        )
        side_layout.setSpacing(px_int("--space-2"))

        brand_title = QLabel("VyxLens", self.sidebar)
        brand_title.setProperty("role", "card-title")
        brand_sub = QLabel("Darkroom Filament 설정", self.sidebar)
        brand_sub.setProperty("role", "muted")
        side_layout.addWidget(brand_title)
        side_layout.addWidget(brand_sub)
        side_layout.addWidget(HairlineDivider(Qt.Orientation.Horizontal, self.sidebar))

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: list[QPushButton] = []

        for idx, (label, _desc) in enumerate(_NAV_PAGES):
            btn = QPushButton(label, self.sidebar)
            btn.setProperty("role", "nav-item")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _checked, i=idx: self.select_page(i))
            self.nav_group.addButton(btn, idx)
            self.nav_buttons.append(btn)
            side_layout.addWidget(btn)

        side_layout.addStretch(1)
        side_layout.addWidget(HairlineDivider(Qt.Orientation.Horizontal, self.sidebar))

        active_row = QHBoxLayout()
        active_row.setSpacing(px_int("--space-2"))
        self.sidebar_dot = EmberCoreDot(self.sidebar, tone="gold", running=True, size=14)
        self.sidebar_profile_label = QLabel("Default", self.sidebar)
        self.sidebar_profile_label.setProperty("role", "secondary")
        active_row.addWidget(self.sidebar_dot)
        active_row.addWidget(self.sidebar_profile_label, 1)
        side_layout.addLayout(active_row)

        root.addWidget(self.sidebar)

        # 2. 우측 메인 패널 (WarmRimCard 1개에만 1px Warm Rim-Light 적용)
        self.main_card = WarmRimCard(
            central,
            warm_rim=True,
            surface_token="--bg-surface",
            radius=px_int("--radius-card"),
        )
        main_layout = QVBoxLayout(self.main_card)
        main_layout.setContentsMargins(
            px_int("--space-5"),
            px_int("--space-5"),
            px_int("--space-5"),
            px_int("--space-5"),
        )
        main_layout.setSpacing(px_int("--space-3"))

        self.page_title_label = QLabel("", self.main_card)
        self.page_title_label.setProperty("role", "editorial")
        self.page_subtitle_label = QLabel("", self.main_card)
        self.page_subtitle_label.setProperty("role", "secondary")
        self.page_subtitle_label.setWordWrap(True)
        main_layout.addWidget(self.page_title_label)
        main_layout.addWidget(self.page_subtitle_label)
        main_layout.addWidget(HairlineDivider(Qt.Orientation.Horizontal, self.main_card))

        self.pages = QStackedWidget(self.main_card)
        self.pages.addWidget(self._build_roi_page())
        self.pages.addWidget(self._build_typography_page())
        self.pages.addWidget(self._build_capture_page())
        self.pages.addWidget(self._build_dictionary_page())
        self.pages.addWidget(self._build_profile_page())
        main_layout.addWidget(self.pages, 1)

        root.addWidget(self.main_card, 1)

        self.select_page(0)
        self.sync_from_store()

    def select_page(self, index: int) -> None:
        """좌측 사이드바 네비게이션 탭을 전환한다."""
        idx = max(0, min(len(_NAV_PAGES) - 1, int(index)))
        self.pages.setCurrentIndex(idx)
        title, desc = _NAV_PAGES[idx]
        self.page_title_label.setText(title)
        self.page_subtitle_label.setText(desc)
        for i, btn in enumerate(self.nav_buttons):
            active = i == idx
            btn.setChecked(active)
            btn.setProperty("active", "true" if active else "false")
            _repolish(btn)

    def _build_roi_page(self) -> QWidget:
        page = QWidget(self.main_card)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(px_int("--space-3"))

        btn_row = QHBoxLayout()
        btn_row.setSpacing(px_int("--space-2"))

        self.roi_add_button = QPushButton("영역 추가", page)
        self.roi_add_button.setProperty("role", "cta")
        self.roi_add_button.clicked.connect(self.add_roi)

        self.roi_up_button = QPushButton("우선순위 위로", page)
        self.roi_up_button.setProperty("role", "ghost")
        self.roi_up_button.clicked.connect(lambda: self.move_selected_roi(-1))

        self.roi_down_button = QPushButton("우선순위 아래로", page)
        self.roi_down_button.setProperty("role", "ghost")
        self.roi_down_button.clicked.connect(lambda: self.move_selected_roi(1))

        self.roi_preview_button = QPushButton("영역 오버레이 미리보기", page)
        self.roi_preview_button.setProperty("role", "ghost")
        self.roi_preview_button.setCheckable(True)
        self.roi_preview_button.toggled.connect(self.roi_preview_toggled.emit)

        self.roi_delete_button = QPushButton("영역 삭제", page)
        self.roi_delete_button.setProperty("role", "danger")
        self.roi_delete_button.clicked.connect(self.delete_selected_roi)

        btn_row.addWidget(self.roi_add_button)
        btn_row.addWidget(self.roi_up_button)
        btn_row.addWidget(self.roi_down_button)
        btn_row.addWidget(self.roi_preview_button)
        btn_row.addStretch(1)
        btn_row.addWidget(self.roi_delete_button)
        layout.addLayout(btn_row)

        self.roi_list = QListWidget(page)
        self.roi_list.setProperty("role", "darkroom-list")
        self.roi_list.currentRowChanged.connect(self._on_roi_selected)
        layout.addWidget(self.roi_list, 1)

        editor_frame = QFrame(page)
        editor_frame.setProperty("role", "inset-panel")
        form = QFormLayout(editor_frame)
        pad = px_int("--space-3")
        form.setContentsMargins(pad, pad, pad, pad)
        form.setSpacing(px_int("--space-2"))

        self.roi_name_input = QLineEdit(editor_frame)
        self.roi_name_input.setProperty("role", "darkroom-input")
        self.roi_name_input.textEdited.connect(self._on_roi_field_edited)

        self.roi_enabled_checkbox = QCheckBox("이 ROI 영역 캡처 사용", editor_frame)
        self.roi_enabled_checkbox.toggled.connect(self._on_roi_field_edited)

        coord_row = QHBoxLayout()
        coord_row.setSpacing(px_int("--space-2"))
        self.roi_x_spin = QSpinBox(editor_frame)
        self.roi_x_spin.setRange(-10000, 10000)
        self.roi_y_spin = QSpinBox(editor_frame)
        self.roi_y_spin.setRange(-10000, 10000)
        self.roi_w_spin = QSpinBox(editor_frame)
        self.roi_w_spin.setRange(32, 8000)
        self.roi_h_spin = QSpinBox(editor_frame)
        self.roi_h_spin.setRange(20, 8000)
        for spin in (self.roi_x_spin, self.roi_y_spin, self.roi_w_spin, self.roi_h_spin):
            spin.valueChanged.connect(self._on_roi_field_edited)

        coord_row.addWidget(QLabel("X", editor_frame))
        coord_row.addWidget(self.roi_x_spin)
        coord_row.addWidget(QLabel("Y", editor_frame))
        coord_row.addWidget(self.roi_y_spin)
        coord_row.addWidget(QLabel("W", editor_frame))
        coord_row.addWidget(self.roi_w_spin)
        coord_row.addWidget(QLabel("H", editor_frame))
        coord_row.addWidget(self.roi_h_spin)

        self.roi_dpi_spin = QDoubleSpinBox(editor_frame)
        self.roi_dpi_spin.setRange(0.5, 4.0)
        self.roi_dpi_spin.setSingleStep(0.25)
        self.roi_dpi_spin.setDecimals(2)
        self.roi_dpi_spin.valueChanged.connect(self._on_roi_field_edited)

        form.addRow("영역 이름", self.roi_name_input)
        form.addRow("활성 상태", self.roi_enabled_checkbox)
        form.addRow("좌표 · 크기", coord_row)
        form.addRow("모니터 DPI 배율", self.roi_dpi_spin)
        layout.addWidget(editor_frame)

        return page

    def _build_typography_page(self) -> QWidget:
        page = QWidget(self.main_card)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(px_int("--space-3"))

        panel = QFrame(page)
        panel.setProperty("role", "inset-panel")
        form = QFormLayout(panel)
        pad = px_int("--space-4")
        form.setContentsMargins(pad, pad, pad, pad)
        form.setSpacing(px_int("--space-3"))

        self.font_family_combo = QComboBox(panel)
        self._populate_font_families()
        self.font_family_combo.currentTextChanged.connect(self._on_typography_edited)

        font_btn_row = QHBoxLayout()
        font_btn_row.setSpacing(px_int("--space-2"))
        self.custom_font_button = QPushButton("외부 폰트 추가 (.ttf/.otf)", panel)
        self.custom_font_button.setProperty("role", "ghost")
        self.custom_font_button.clicked.connect(self._on_browse_custom_font)

        self.clear_custom_font_button = QPushButton("기본 폰트로 복원", panel)
        self.clear_custom_font_button.setProperty("role", "ghost")
        self.clear_custom_font_button.clicked.connect(self._on_clear_custom_font)

        font_btn_row.addWidget(self.custom_font_button)
        font_btn_row.addWidget(self.clear_custom_font_button)
        font_btn_row.addStretch(1)

        self.custom_font_path_label = QLabel("기본 시스템 폰트 사용 중", panel)
        self.custom_font_path_label.setProperty("role", "muted")
        self.custom_font_path_label.setWordWrap(True)

        self.font_size_spin = QSpinBox(panel)
        self.font_size_spin.setRange(8, 72)
        self.font_size_spin.setSuffix(" pt")
        self.font_size_spin.valueChanged.connect(self._on_typography_edited)

        self.letter_spacing_spin = QDoubleSpinBox(panel)
        self.letter_spacing_spin.setRange(-5.0, 30.0)
        self.letter_spacing_spin.setSingleStep(0.5)
        self.letter_spacing_spin.setDecimals(1)
        self.letter_spacing_spin.setSuffix(" px")
        self.letter_spacing_spin.valueChanged.connect(self._on_typography_edited)

        self.line_spacing_spin = QDoubleSpinBox(panel)
        self.line_spacing_spin.setRange(0.8, 3.0)
        self.line_spacing_spin.setSingleStep(0.05)
        self.line_spacing_spin.setDecimals(2)
        self.line_spacing_spin.valueChanged.connect(self._on_typography_edited)

        self.merge_multiline_checkbox = QCheckBox("다중 라인 자막을 한 문장으로 병합", panel)
        self.merge_multiline_checkbox.toggled.connect(self._on_typography_edited)

        form.addRow("자막 폰트", self.font_family_combo)
        form.addRow("커스텀 글꼴", font_btn_row)
        form.addRow("글꼴 경로 상태", self.custom_font_path_label)
        form.addRow("글자 크기", self.font_size_spin)
        form.addRow("자간 (Letter Spacing)", self.letter_spacing_spin)
        form.addRow("줄 간격", self.line_spacing_spin)
        form.addRow("다중 라인 처리", self.merge_multiline_checkbox)
        layout.addWidget(panel)
        layout.addStretch(1)
        return page

    def _build_capture_page(self) -> QWidget:
        page = QWidget(self.main_card)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(px_int("--space-3"))

        cap_panel = QFrame(page)
        cap_panel.setProperty("role", "inset-panel")
        cap_form = QFormLayout(cap_panel)
        pad = px_int("--space-4")
        cap_form.setContentsMargins(pad, pad, pad, pad)
        cap_form.setSpacing(px_int("--space-2"))

        self.interval_spin = QSpinBox(cap_panel)
        self.interval_spin.setRange(30, 2000)
        self.interval_spin.setSingleStep(10)
        self.interval_spin.setSuffix(" ms")
        self.interval_spin.valueChanged.connect(self._on_capture_edited)

        self.stabilize_spin = QSpinBox(cap_panel)
        self.stabilize_spin.setRange(1, 10)
        self.stabilize_spin.setSuffix(" 회")
        self.stabilize_spin.valueChanged.connect(self._on_capture_edited)

        self.afterimage_spin = QSpinBox(cap_panel)
        self.afterimage_spin.setRange(0, 10000)
        self.afterimage_spin.setSingleStep(100)
        self.afterimage_spin.setSuffix(" ms")
        self.afterimage_spin.valueChanged.connect(self._on_capture_edited)

        self.setup_alpha_spin = QDoubleSpinBox(cap_panel)
        self.setup_alpha_spin.setRange(0.50, 1.00)
        self.setup_alpha_spin.setSingleStep(0.05)
        self.setup_alpha_spin.setDecimals(2)
        self.setup_alpha_spin.valueChanged.connect(self._on_capture_edited)

        self.active_alpha_spin = QDoubleSpinBox(cap_panel)
        self.active_alpha_spin.setRange(0.80, 1.00)
        self.active_alpha_spin.setSingleStep(0.05)
        self.active_alpha_spin.setDecimals(2)
        self.active_alpha_spin.valueChanged.connect(self._on_capture_edited)

        self.paused_alpha_spin = QDoubleSpinBox(cap_panel)
        self.paused_alpha_spin.setRange(0.50, 0.75)
        self.paused_alpha_spin.setSingleStep(0.05)
        self.paused_alpha_spin.setDecimals(2)
        self.paused_alpha_spin.valueChanged.connect(self._on_capture_edited)

        self.stopped_alpha_spin = QDoubleSpinBox(cap_panel)
        self.stopped_alpha_spin.setRange(0.10, 0.30)
        self.stopped_alpha_spin.setSingleStep(0.05)
        self.stopped_alpha_spin.setDecimals(2)
        self.stopped_alpha_spin.valueChanged.connect(self._on_capture_edited)

        self.drm_luma_spin = QDoubleSpinBox(cap_panel)
        self.drm_luma_spin.setRange(0.0, 64.0)
        self.drm_luma_spin.setSingleStep(0.5)
        self.drm_luma_spin.setDecimals(1)
        self.drm_luma_spin.valueChanged.connect(self._on_capture_edited)

        self.drm_std_spin = QDoubleSpinBox(cap_panel)
        self.drm_std_spin.setRange(0.0, 32.0)
        self.drm_std_spin.setSingleStep(0.5)
        self.drm_std_spin.setDecimals(1)
        self.drm_std_spin.valueChanged.connect(self._on_capture_edited)

        cap_form.addRow("캡처 주기", self.interval_spin)
        cap_form.addRow("연속 안정화 횟수", self.stabilize_spin)
        cap_form.addRow("자막 잔상 유지 시간", self.afterimage_spin)
        cap_form.addRow("영역 설정 반투명도 (≥0.50)", self.setup_alpha_spin)
        cap_form.addRow("실행 중 오버레이 투명도 (0.80~1.00)", self.active_alpha_spin)
        cap_form.addRow("일시정지 오버레이 투명도 (0.50~0.75)", self.paused_alpha_spin)
        cap_form.addRow("중지 상태 오버레이 투명도 (0.10~0.30)", self.stopped_alpha_spin)
        cap_form.addRow("DRM 평균 밝기 임계값", self.drm_luma_spin)
        cap_form.addRow("DRM 표준편차 임계값", self.drm_std_spin)
        layout.addWidget(cap_panel)

        input_panel = QFrame(page)
        input_panel.setProperty("role", "inset-panel")
        input_form = QFormLayout(input_panel)
        input_form.setContentsMargins(pad, pad, pad, pad)
        input_form.setSpacing(px_int("--space-2"))

        self.emeet_enabled_checkbox = QCheckBox(
            "eMeet 노브 푸시 전역 연동 (포커스 유지 재생/정지 + 번역 일시정지)",
            input_panel,
        )
        self.emeet_enabled_checkbox.toggled.connect(self._on_emeet_edited)

        self.emeet_suppress_mute_checkbox = QCheckBox(
            "eMeet 기본 음소거 키 충돌 억제",
            input_panel,
        )
        self.emeet_suppress_mute_checkbox.toggled.connect(self._on_emeet_edited)

        self.emeet_hotkey_input = QLineEdit(input_panel)
        self.emeet_hotkey_input.setProperty("role", "darkroom-input")
        self.emeet_hotkey_input.setPlaceholderText("예: Ctrl+Alt+P")
        self.emeet_hotkey_input.editingFinished.connect(self._on_emeet_edited)

        input_form.addRow("전역 입력 연동", self.emeet_enabled_checkbox)
        input_form.addRow("충돌 방지", self.emeet_suppress_mute_checkbox)
        input_form.addRow("대체 전역 단축키", self.emeet_hotkey_input)
        layout.addWidget(input_panel)
        layout.addStretch(1)
        return page

    def _build_dictionary_page(self) -> QWidget:
        page = QWidget(self.main_card)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(px_int("--space-2"))

        self.dict_panel = _DictionaryEditorPanel(self._dict_manager, page)
        self.dict_panel.dictionary_changed.connect(self._on_dictionary_panel_changed)
        layout.addWidget(self.dict_panel, 1)
        return page

    def _build_profile_page(self) -> QWidget:
        page = QWidget(self.main_card)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(px_int("--space-3"))

        save_row = QHBoxLayout()
        save_row.setSpacing(px_int("--space-2"))
        self.profile_name_input = QLineEdit(page)
        self.profile_name_input.setProperty("role", "darkroom-input")
        self.profile_name_input.setPlaceholderText("저장할 프로필 이름 입력")

        self.profile_save_button = QPushButton("프로필 저장", page)
        self.profile_save_button.setProperty("role", "cta")
        self.profile_save_button.clicked.connect(self._on_save_profile_clicked)

        save_row.addWidget(self.profile_name_input, 1)
        save_row.addWidget(self.profile_save_button)
        layout.addLayout(save_row)

        self.profile_list = QListWidget(page)
        self.profile_list.setProperty("role", "darkroom-list")
        layout.addWidget(self.profile_list, 1)

        action_row = QHBoxLayout()
        action_row.setSpacing(px_int("--space-2"))

        self.profile_switch_button = QPushButton("선택 프로필 전환", page)
        self.profile_switch_button.setProperty("role", "ghost")
        self.profile_switch_button.clicked.connect(self.switch_selected_profile)

        self.profile_export_button = QPushButton("JSON 백업 내보내기", page)
        self.profile_export_button.setProperty("role", "ghost")
        self.profile_export_button.clicked.connect(self._on_export_profile_clicked)

        self.profile_import_button = QPushButton("JSON 백업 불러오기", page)
        self.profile_import_button.setProperty("role", "ghost")
        self.profile_import_button.clicked.connect(self._on_import_profile_clicked)

        self.profile_reset_default_button = QPushButton("Default 초기화", page)
        self.profile_reset_default_button.setProperty("role", "ghost")
        self.profile_reset_default_button.clicked.connect(self.reset_default_profile)

        self.profile_delete_button = QPushButton("선택 프로필 삭제", page)
        self.profile_delete_button.setProperty("role", "danger")
        self.profile_delete_button.clicked.connect(self.delete_selected_profile)

        action_row.addWidget(self.profile_switch_button)
        action_row.addWidget(self.profile_export_button)
        action_row.addWidget(self.profile_import_button)
        action_row.addWidget(self.profile_reset_default_button)
        action_row.addStretch(1)
        action_row.addWidget(self.profile_delete_button)
        layout.addLayout(action_row)

        self.profile_status_label = QLabel("", page)
        self.profile_status_label.setProperty("role", "muted")
        self.profile_status_label.setWordWrap(True)
        layout.addWidget(self.profile_status_label)

        return page

    def _populate_font_families(self) -> None:
        preferred = [
            "Pretendard",
            "Malgun Gothic",
            "Inter",
            "Segoe UI",
            "NanumGothic",
        ]
        installed = QFontDatabase.families()
        seen: set[str] = set()
        self.font_family_combo.blockSignals(True)
        self.font_family_combo.clear()
        for family in [*preferred, *installed]:
            if family and family not in seen:
                seen.add(family)
                self.font_family_combo.addItem(family)
        self.font_family_combo.blockSignals(False)

    def sync_from_store(self) -> None:
        """`ConfigStore` 및 `DictionaryManager`의 최신 상태를 모든 설정 탭에 반영한다."""
        self._syncing = True
        try:
            cfg = self._store.config
            self.sidebar_profile_label.setText(cfg.active_profile)

            # 1. ROI 목록
            selected_row = self.roi_list.currentRow()
            self._refresh_roi_list(select_row=selected_row)

            # 2. 타이포그래피
            resolved_family = register_custom_font(cfg.typography)
            if self.font_family_combo.findText(resolved_family) < 0:
                self.font_family_combo.insertItem(0, resolved_family)
            self.font_family_combo.setCurrentText(resolved_family)
            self.font_size_spin.setValue(cfg.typography.font_size)
            self.letter_spacing_spin.setValue(cfg.typography.letter_spacing)
            self.line_spacing_spin.setValue(cfg.typography.line_spacing)
            self.merge_multiline_checkbox.setChecked(cfg.typography.merge_multiline)
            self._update_custom_font_label(cfg.typography, resolved_family)

            # 3. 캡처 & eMeet
            self.interval_spin.setValue(cfg.capture.interval_ms)
            self.stabilize_spin.setValue(cfg.capture.stabilize_count)
            self.afterimage_spin.setValue(cfg.capture.afterimage_ms)
            self.setup_alpha_spin.setValue(cfg.capture.setup_overlay_alpha)
            self.active_alpha_spin.setValue(cfg.capture.active_overlay_alpha)
            self.paused_alpha_spin.setValue(cfg.capture.paused_overlay_alpha)
            self.stopped_alpha_spin.setValue(cfg.capture.stopped_overlay_alpha)
            self.drm_luma_spin.setValue(cfg.capture.drm_luma_threshold)
            self.drm_std_spin.setValue(cfg.capture.drm_std_threshold)

            self.emeet_enabled_checkbox.setChecked(cfg.emeet_enabled)
            self.emeet_suppress_mute_checkbox.setChecked(cfg.emeet_suppress_mute_conflict)
            self.emeet_hotkey_input.setText(cfg.emeet_hotkey)

            # 4. 사전
            self.dict_panel.refresh()

            # 5. 프로필 목록
            self._refresh_profile_list()
        finally:
            self._syncing = False

    def refresh_dictionary(self) -> None:
        """외부(`QuickDictAddDialog` 등) 변경 후 사전 탭을 즉시 갱신한다."""
        self.dict_panel.refresh()

    def set_roi_preview_active(self, active: bool) -> None:
        """영역 오버레이 미리보기 버튼 상태를 외부 상태와 동기화한다."""
        self.roi_preview_button.blockSignals(True)
        self.roi_preview_button.setChecked(bool(active))
        self.roi_preview_button.blockSignals(False)

    def _update_custom_font_label(self, typo: TypographyConfig, resolved_family: str) -> None:
        if typo.custom_font_path:
            path = Path(typo.custom_font_path)
            if path.is_file():
                self.custom_font_path_label.setText(f"등록됨: {path} ({resolved_family})")
                self.custom_font_path_label.setProperty("role", "muted")
            else:
                self.custom_font_path_label.setText(
                    f"폰트 파일 유실 — {DEFAULT_SYSTEM_FONT_FAMILY}로 폴백됨 ({path})"
                )
                self.custom_font_path_label.setProperty("role", "error")
        else:
            self.custom_font_path_label.setText("기본 시스템 폰트 사용 중")
            self.custom_font_path_label.setProperty("role", "muted")
        _repolish(self.custom_font_path_label)

    def _refresh_roi_list(self, select_row: int = 0) -> None:
        rois = sorted(self._store.config.rois, key=lambda r: r.priority)
        self.roi_list.blockSignals(True)
        self.roi_list.clear()
        for roi in rois:
            state_txt = "활성" if roi.enabled else "비활성"
            text = (
                f"#{roi.priority} · {roi.name} "
                f"({roi.x}, {roi.y}, {roi.width}x{roi.height}) [{state_txt}]"
            )
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, roi.id)
            self.roi_list.addItem(item)
        if rois:
            row = max(0, min(len(rois) - 1, select_row))
            self.roi_list.setCurrentRow(row)
        self.roi_list.blockSignals(False)
        self._load_roi_editor(self.roi_list.currentRow())

    def _load_roi_editor(self, row: int) -> None:
        rois = sorted(self._store.config.rois, key=lambda r: r.priority)
        has_sel = 0 <= row < len(rois)
        for w in (
            self.roi_name_input,
            self.roi_enabled_checkbox,
            self.roi_x_spin,
            self.roi_y_spin,
            self.roi_w_spin,
            self.roi_h_spin,
            self.roi_dpi_spin,
        ):
            w.setEnabled(has_sel)
            w.blockSignals(True)
        if has_sel:
            roi = rois[row]
            self.roi_name_input.setText(roi.name)
            self.roi_enabled_checkbox.setChecked(roi.enabled)
            self.roi_x_spin.setValue(roi.x)
            self.roi_y_spin.setValue(roi.y)
            self.roi_w_spin.setValue(roi.width)
            self.roi_h_spin.setValue(roi.height)
            self.roi_dpi_spin.setValue(roi.dpi_scale)
        else:
            self.roi_name_input.clear()
            self.roi_enabled_checkbox.setChecked(False)
        for w in (
            self.roi_name_input,
            self.roi_enabled_checkbox,
            self.roi_x_spin,
            self.roi_y_spin,
            self.roi_w_spin,
            self.roi_h_spin,
            self.roi_dpi_spin,
        ):
            w.blockSignals(False)

    def _on_roi_selected(self, row: int) -> None:
        if not self._syncing:
            self._load_roi_editor(row)

    def _normalize_and_save_rois(self, rois: list[ROIConfig], select_row: int) -> None:
        normalized = [replace(roi, priority=idx + 1) for idx, roi in enumerate(rois)]
        self._store.update_rois(normalized)
        self._syncing = True
        try:
            self._refresh_roi_list(select_row=select_row)
        finally:
            self._syncing = False
        self.rois_changed.emit(self._store.config.rois)

    def add_roi(self) -> ROIConfig:
        """새 ROI 영역을 추가하고 우선순위 끝에 배치한다."""
        rois = sorted(self._store.config.rois, key=lambda r: r.priority)
        existing_ids = {r.id for r in rois}
        idx = len(rois) + 1
        while f"roi-{idx}" in existing_ids:
            idx += 1
        new_roi = ROIConfig(
            id=f"roi-{idx}",
            name=f"ROI {idx}",
            x=160,
            y=540,
            width=960,
            height=140,
            priority=len(rois) + 1,
            enabled=True,
        )
        rois.append(new_roi)
        self._normalize_and_save_rois(rois, select_row=len(rois) - 1)
        return new_roi

    def delete_selected_roi(self) -> bool:
        """현재 선택된 ROI를 삭제하고 우선순위를 재정렬한다."""
        row = self.roi_list.currentRow()
        rois = sorted(self._store.config.rois, key=lambda r: r.priority)
        if not (0 <= row < len(rois)):
            return False
        rois.pop(row)
        self._normalize_and_save_rois(rois, select_row=max(0, row - 1))
        return True

    def move_selected_roi(self, delta: int) -> bool:
        """선택된 ROI의 우선순위를 위(-1) 또는 아래(+1)로 이동한다."""
        row = self.roi_list.currentRow()
        rois = sorted(self._store.config.rois, key=lambda r: r.priority)
        target = row + delta
        if not (0 <= row < len(rois) and 0 <= target < len(rois)):
            return False
        rois[row], rois[target] = rois[target], rois[row]
        self._normalize_and_save_rois(rois, select_row=target)
        return True

    def _on_roi_field_edited(self) -> None:
        if self._syncing:
            return
        row = self.roi_list.currentRow()
        rois = sorted(self._store.config.rois, key=lambda r: r.priority)
        if not (0 <= row < len(rois)):
            return
        updated = replace(
            rois[row],
            name=self.roi_name_input.text().strip() or rois[row].name,
            enabled=self.roi_enabled_checkbox.isChecked(),
            x=self.roi_x_spin.value(),
            y=self.roi_y_spin.value(),
            width=self.roi_w_spin.value(),
            height=self.roi_h_spin.value(),
            dpi_scale=self.roi_dpi_spin.value(),
        )
        rois[row] = updated
        self._normalize_and_save_rois(rois, select_row=row)

    def _on_browse_custom_font(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "커스텀 자막 폰트 선택",
            "",
            "Font Files (*.ttf *.otf)",
        )
        if path_str:
            self.add_custom_font_path(path_str)

    def add_custom_font_path(self, font_path: str) -> str:
        """외부 `.ttf`/`.otf` 폰트를 등록하고 `TypographyConfig`에 즉시 저장한다."""
        candidate = TypographyConfig(
            font_family=self.font_family_combo.currentText() or DEFAULT_SYSTEM_FONT_FAMILY,
            custom_font_path=str(font_path),
            font_size=self.font_size_spin.value(),
            letter_spacing=self.letter_spacing_spin.value(),
            line_spacing=self.line_spacing_spin.value(),
            merge_multiline=self.merge_multiline_checkbox.isChecked(),
        )
        resolved = register_custom_font(candidate)
        final_typo = replace(candidate, font_family=resolved)
        self._store.update_typography(final_typo)

        self._syncing = True
        try:
            if self.font_family_combo.findText(resolved) < 0:
                self.font_family_combo.insertItem(0, resolved)
            self.font_family_combo.setCurrentText(resolved)
            self._update_custom_font_label(final_typo, resolved)
        finally:
            self._syncing = False

        self.typography_changed.emit(self._store.config.typography)
        return resolved

    def _on_clear_custom_font(self) -> None:
        typo = replace(
            self._store.config.typography,
            font_family=DEFAULT_SYSTEM_FONT_FAMILY,
            custom_font_path=None,
        )
        self._store.update_typography(typo)
        self.sync_from_store()
        self.typography_changed.emit(self._store.config.typography)

    def _on_typography_edited(self) -> None:
        if self._syncing:
            return
        current = self._store.config.typography
        typo = TypographyConfig(
            font_family=self.font_family_combo.currentText().strip() or resolve_font_family(current),
            custom_font_path=current.custom_font_path,
            font_size=self.font_size_spin.value(),
            letter_spacing=self.letter_spacing_spin.value(),
            line_spacing=self.line_spacing_spin.value(),
            merge_multiline=self.merge_multiline_checkbox.isChecked(),
        )
        self._store.update_typography(typo)
        self.typography_changed.emit(self._store.config.typography)

    def _on_capture_edited(self) -> None:
        if self._syncing:
            return
        cap = CaptureConfig(
            interval_ms=self.interval_spin.value(),
            stabilize_count=self.stabilize_spin.value(),
            afterimage_ms=self.afterimage_spin.value(),
            setup_overlay_alpha=self.setup_alpha_spin.value(),
            active_overlay_alpha=self.active_alpha_spin.value(),
            paused_overlay_alpha=self.paused_alpha_spin.value(),
            stopped_overlay_alpha=self.stopped_alpha_spin.value(),
            drm_luma_threshold=self.drm_luma_spin.value(),
            drm_std_threshold=self.drm_std_spin.value(),
        )
        self._store.update_capture(cap)
        self.capture_changed.emit(self._store.config.capture)

    def _on_emeet_edited(self) -> None:
        if self._syncing:
            return
        enabled = self.emeet_enabled_checkbox.isChecked()
        suppress = self.emeet_suppress_mute_checkbox.isChecked()
        hotkey = self.emeet_hotkey_input.text().strip() or "Ctrl+Alt+P"
        self._store.update_config(
            emeet_enabled=enabled,
            emeet_suppress_mute_conflict=suppress,
            emeet_hotkey=hotkey,
        )
        self.emeet_settings_changed.emit(enabled, hotkey, suppress)

    def _on_dictionary_panel_changed(self) -> None:
        enabled = self._dict_manager.is_enabled()
        if self._store.config.translation.use_dictionary != enabled:
            updated_trans = replace(self._store.config.translation, use_dictionary=enabled)
            self._store.update_translation(updated_trans)
        self.dictionary_changed.emit()

    def _refresh_profile_list(self) -> None:
        profiles = self._store.list_profiles()
        active = self._store.config.active_profile
        self.profile_list.blockSignals(True)
        self.profile_list.clear()
        for name in profiles:
            label = f"{name} (활성)" if name == active else name
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, name)
            self.profile_list.addItem(item)
            if name == active:
                self.profile_list.setCurrentItem(item)
        self.profile_list.blockSignals(False)

    def _selected_profile_name(self) -> str | None:
        item = self.profile_list.currentItem()
        if item is None:
            return None
        return str(item.data(Qt.ItemDataRole.UserRole) or "")

    def _set_profile_status(self, message: str, *, role: str = "muted") -> None:
        self.profile_status_label.setText(message)
        self.profile_status_label.setProperty("role", role)
        _repolish(self.profile_status_label)

    def _on_save_profile_clicked(self) -> None:
        name = self.profile_name_input.text().strip()
        if not name:
            self._set_profile_status("저장할 프로필 이름을 입력해 주세요", role="error")
            return
        self.save_named_profile(name, set_active=True)
        self.profile_name_input.clear()

    def save_named_profile(self, name: str, *, set_active: bool = True) -> str:
        """지정된 이름으로 현재 설정 프로필을 저장하고 목록을 갱신한다."""
        saved = self._store.save_profile(name, set_active=set_active)
        self.sync_from_store()
        self._set_profile_status(f"프로필 '{saved.name}' 저장 완료")
        if set_active:
            self.profile_changed.emit(self._store.config.active_profile)
        return saved.name

    def switch_selected_profile(self) -> str | None:
        """목록에서 선택된 프로필로 전환한다."""
        name = self._selected_profile_name()
        if not name:
            return None
        self._store.switch_profile(name)
        self.sync_from_store()
        self._set_profile_status(f"프로필 '{name}'(으)로 전환되었습니다")
        self.profile_changed.emit(self._store.config.active_profile)
        return self._store.config.active_profile

    def _on_export_profile_clicked(self) -> None:
        name = self._selected_profile_name() or self._store.config.active_profile
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "프로필 JSON 백업 내보내기",
            f"{name}.json",
            "JSON Files (*.json)",
        )
        if dest:
            self.export_profile_to_path(name, dest)

    def export_profile_to_path(self, name: str, dest_path: Path | str) -> Path:
        """지정된 프로필을 JSON 파일로 백업 내보내기한다."""
        target = self._store.export_profile(name, dest_path)
        self._set_profile_status(f"프로필 '{name}' 내보내기 완료: {target}")
        return target

    def _on_import_profile_clicked(self) -> None:
        src, _ = QFileDialog.getOpenFileName(
            self,
            "프로필 JSON 백업 불러오기",
            "",
            "JSON Files (*.json)",
        )
        if src:
            self.import_profile_from_path(src)

    def import_profile_from_path(
        self,
        src_path: Path | str,
        name: str | None = None,
    ) -> str:
        """외부 JSON 백업에서 프로필을 불러와 저장한다."""
        imported = self._store.import_profile(src_path, name=name)
        self._refresh_profile_list()
        self._set_profile_status(f"프로필 '{imported.name}' 불러오기 완료")
        return imported.name

    def delete_selected_profile(self) -> str | None:
        """선택된 프로필을 삭제하고 필요 시 안전 폴백 안내를 표시한다."""
        name = self._selected_profile_name()
        if not name:
            return None
        return self.delete_profile_by_name(name)

    def delete_profile_by_name(self, name: str) -> str:
        """지정된 프로필을 삭제하며, 활성 프로필 삭제 시 안전 폴백 알림을 표시한다."""
        was_active = self._store.config.active_profile == name
        next_active = self._store.delete_profile(name)
        self.sync_from_store()
        if was_active:
            self._set_profile_status(
                f"활성 프로필 '{name}'이 삭제되어 '{next_active}' 프로필로 안전 전환되었습니다"
            )
        else:
            self._set_profile_status(f"프로필 '{name}' 삭제 완료")
        self.profile_changed.emit(next_active)
        return next_active

    def reset_default_profile(self) -> str:
        """`Default` 프로필을 초기값으로 재설정한다."""
        self._store.reset_default_profile()
        self.sync_from_store()
        self._set_profile_status(f"{DEFAULT_PROFILE_NAME} 프로필이 기본값으로 초기화되었습니다")
        self.profile_changed.emit(self._store.config.active_profile)
        return self._store.config.active_profile
