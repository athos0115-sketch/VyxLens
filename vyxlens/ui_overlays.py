"""VyxLens Darkroom Filament 오버레이 및 플로팅 자막 창 모듈.

- `QuickDictAddDialog`: 일시정지 우클릭 메뉴 `[사전에 바로 추가]` 1줄 입력 다이얼로그
- `ROISetupBoxWindow` / `ROISetupOverlayManager`: 세팅 단계 50% 이상 반투명 다중 ROI 드래그/리사이즈 박스
- `InplaceOverlayWindow`: 영상 위 인플레이스 자막 오버레이 (실행 중 클릭 투과 / 일시정지 시 10% 미만 반투명 + 히스토리·사전 인터랙션)
- `SubtitleBarWindow`: 이전 문맥 + 현재 번역문을 표시하는 분리형 자막 바 창
"""

from __future__ import annotations

from dataclasses import replace
from typing import Callable

from PyQt6.QtCore import QObject, QPoint, QRect, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QContextMenuEvent,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from vyxlens.capture import clamp_roi_to_virtual_screen, get_virtual_screen_bounds
from vyxlens.config_store import register_custom_font
from vyxlens.models import ROIConfig, RunState, TypographyConfig
from vyxlens.theme import (
    ROI_ACTIVE_ALPHA_DEFAULT,
    ROI_PAUSED_ALPHA_DEFAULT,
    ROI_SETUP_ALPHA_DEFAULT,
    ROI_STOPPED_ALPHA_DEFAULT,
    clamp_active_alpha,
    clamp_paused_alpha,
    clamp_setup_alpha,
    clamp_stopped_alpha,
    font_for,
    px_int,
    qcolor,
    snap_border_rect,
)

_RESIZE_HANDLE_SIZE = 18
_EDGE_RESIZE_MARGIN = 8
_MIN_ROI_WIDTH = 48
_MIN_ROI_HEIGHT = 28
_PAUSED_HINT_TEXT = "일시정지 · 휠/PageUp·Down 히스토리 · 우클릭 사전"
_STOPPED_HINT_TEXT = "중지 · 테두리 드래그로 크기·위치 배치"

_EDGE_CURSORS: dict[str, Qt.CursorShape] = {
    "left": Qt.CursorShape.SizeHorCursor,
    "right": Qt.CursorShape.SizeHorCursor,
    "top": Qt.CursorShape.SizeVerCursor,
    "bottom": Qt.CursorShape.SizeVerCursor,
    "top-left": Qt.CursorShape.SizeFDiagCursor,
    "bottom-right": Qt.CursorShape.SizeFDiagCursor,
    "top-right": Qt.CursorShape.SizeBDiagCursor,
    "bottom-left": Qt.CursorShape.SizeBDiagCursor,
}


def _build_subtitle_qfont(
    typography: TypographyConfig,
    *,
    point_size_override: int | None = None,
) -> QFont:
    """`TypographyConfig`를 `QFont` API로 변환한다(인라인 QSS 미사용)."""
    family = register_custom_font(typography)
    font = QFont()
    font.setFamilies([family, "Pretendard", "Malgun Gothic", "sans-serif"])
    size_pt = (
        max(8, int(point_size_override))
        if point_size_override is not None
        else max(8, int(typography.font_size))
    )
    font.setPointSize(size_pt)
    if float(typography.letter_spacing) != 0.0:
        font.setLetterSpacing(
            QFont.SpacingType.AbsoluteSpacing,
            float(typography.letter_spacing),
        )
    return font


def _repolish_widget(widget: QWidget) -> None:
    """동적 프로퍼티 변경 후 QSS 상태를 즉시 재적용한다."""
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


class QuickDictAddDialog(QDialog):
    """일시정지 우클릭 `[사전에 바로 추가]` 전용 1줄 빠른 등록 다이얼로그."""

    entry_submitted = pyqtSignal(str, str)

    def __init__(
        self,
        source_text: str = "",
        target_text: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("사전에 바로 추가")
        self.setModal(True)
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)
        root.setContentsMargins(
            px_int("--space-5"),
            px_int("--space-5"),
            px_int("--space-5"),
            px_int("--space-5"),
        )
        root.setSpacing(px_int("--space-3"))

        title_label = QLabel("단어 · 숙어 빠른 추가", self)
        title_label.setProperty("role", "card-title")
        root.addWidget(title_label)

        desc_label = QLabel("원문과 치환어를 입력하면 다음 번역부터 즉시 우선 반영됩니다", self)
        desc_label.setProperty("role", "secondary")
        desc_label.setWordWrap(True)
        root.addWidget(desc_label)

        row_layout = QHBoxLayout()
        row_layout.setSpacing(px_int("--space-2"))

        self.source_input = QLineEdit(self)
        self.source_input.setProperty("role", "darkroom-input")
        self.source_input.setPlaceholderText("원문 (예: 固有名詞)")
        self.source_input.setText(source_text.strip())

        arrow_label = QLabel("→", self)
        arrow_label.setProperty("role", "secondary")

        self.target_input = QLineEdit(self)
        self.target_input.setProperty("role", "darkroom-input")
        self.target_input.setPlaceholderText("치환어 (예: 고유명사)")
        self.target_input.setText(target_text.strip())

        row_layout.addWidget(self.source_input, 1)
        row_layout.addWidget(arrow_label)
        row_layout.addWidget(self.target_input, 1)
        root.addLayout(row_layout)

        self.error_label = QLabel("", self)
        self.error_label.setProperty("role", "error")
        self.error_label.hide()
        root.addWidget(self.error_label)

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(px_int("--space-2"))
        btn_layout.addStretch(1)

        self.cancel_button = QPushButton("취소", self)
        self.cancel_button.setProperty("role", "ghost")
        self.cancel_button.clicked.connect(self.reject)

        self.add_button = QPushButton("사전에 추가", self)
        self.add_button.setProperty("role", "cta")
        self.add_button.setDefault(True)
        self.add_button.clicked.connect(self._on_submit)

        btn_layout.addWidget(self.cancel_button)
        btn_layout.addWidget(self.add_button)
        root.addLayout(btn_layout)

        self.source_input.textChanged.connect(self._clear_error)
        self.target_input.textChanged.connect(self._clear_error)

        if source_text.strip():
            self.target_input.setFocus()
        else:
            self.source_input.setFocus()

    def get_entry(self) -> tuple[str, str]:
        """현재 입력된 `(원문, 치환어)` 쌍을 반환한다."""
        return self.source_input.text().strip(), self.target_input.text().strip()

    def _clear_error(self) -> None:
        self.source_input.setProperty("state", "")
        self.target_input.setProperty("state", "")
        _repolish_widget(self.source_input)
        _repolish_widget(self.target_input)
        self.error_label.hide()

    def _on_submit(self) -> None:
        source, target = self.get_entry()
        if not source or not target:
            if not source:
                self.source_input.setProperty("state", "error")
                _repolish_widget(self.source_input)
            if not target:
                self.target_input.setProperty("state", "error")
                _repolish_widget(self.target_input)
            self.error_label.setText("원문과 치환어를 모두 입력해 주세요")
            self.error_label.show()
            return

        self.entry_submitted.emit(source, target)
        self.accept()


class ROISetupBoxWindow(QWidget):
    """영역 설정/미리보기 단계의 50% 이상 반투명 다중 ROI 드래그·리사이즈 창."""

    roi_geometry_changed = pyqtSignal(str, int, int, int, int)

    def __init__(
        self,
        roi: ROIConfig,
        *,
        alpha: float = ROI_SETUP_ALPHA_DEFAULT,
        bounds_fn: Callable[[], tuple[int, int, int, int]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._bounds_fn = bounds_fn or get_virtual_screen_bounds
        self._alpha: float = clamp_setup_alpha(alpha)
        self._roi: ROIConfig = self._clamp_roi(roi)
        self._drag_mode: str | None = None
        self._drag_origin_global = QPoint()
        self._drag_origin_geom = QRect()

        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(_MIN_ROI_WIDTH, _MIN_ROI_HEIGHT)
        self.setMouseTracking(True)
        self.setGeometry(
            self._roi.x,
            self._roi.y,
            max(_MIN_ROI_WIDTH, self._roi.width),
            max(_MIN_ROI_HEIGHT, self._roi.height),
        )

    @property
    def roi_id(self) -> str:
        """ROI 고유 식별자를 반환한다."""
        return self._roi.id

    @property
    def roi(self) -> ROIConfig:
        """현재 반영된 `ROIConfig` 스냅샷을 반환한다."""
        return self._roi

    @property
    def setup_alpha(self) -> float:
        """세팅 오버레이 반투명도(항상 0.50 이상)를 반환한다."""
        return self._alpha

    @property
    def badge_text(self) -> str:
        """우선순위 번호와 ROI 이름을 조합한 배지 텍스트를 반환한다."""
        return f"#{self._roi.priority} · {self._roi.name}"

    def _clamp_roi(self, roi: ROIConfig) -> ROIConfig:
        bounds = self._bounds_fn()
        sized = replace(
            roi,
            width=max(_MIN_ROI_WIDTH, int(roi.width)),
            height=max(_MIN_ROI_HEIGHT, int(roi.height)),
        )
        return clamp_roi_to_virtual_screen(sized, bounds=bounds)

    def update_roi(self, roi: ROIConfig, *, alpha: float | None = None) -> None:
        """외부에서 변경된 ROI 메타데이터 및 알파 값을 즉시 동기화한다."""
        if alpha is not None:
            self._alpha = clamp_setup_alpha(alpha)
        self._roi = self._clamp_roi(roi)
        self.setGeometry(self._roi.x, self._roi.y, self._roi.width, self._roi.height)
        self.update()

    def set_alpha(self, alpha: float) -> None:
        """세팅 오버레이 반투명도를 0.50 이상 범위로 갱신한다."""
        self._alpha = clamp_setup_alpha(alpha)
        self.update()

    def _is_in_resize_handle(self, pos: QPoint) -> bool:
        return (
            pos.x() >= self.width() - _RESIZE_HANDLE_SIZE
            and pos.y() >= self.height() - _RESIZE_HANDLE_SIZE
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """좌클릭 위치에 따라 이동 또는 우하단 리사이즈 모드를 시작한다."""
        if event.button() == Qt.MouseButton.LeftButton:
            local_pos = event.position().toPoint()
            self._drag_mode = "resize" if self._is_in_resize_handle(local_pos) else "move"
            self._drag_origin_global = event.globalPosition().toPoint()
            self._drag_origin_geom = self.geometry()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """드래그 중에는 가상 화면 경계 내에서 위치·크기를 실시간으로 조정한다."""
        local_pos = event.position().toPoint()
        if self._drag_mode is None:
            self.setCursor(
                Qt.CursorShape.SizeFDiagCursor
                if self._is_in_resize_handle(local_pos)
                else Qt.CursorShape.SizeAllCursor
            )
            super().mouseMoveEvent(event)
            return

        delta = event.globalPosition().toPoint() - self._drag_origin_global
        if self._drag_mode == "resize":
            new_x = self._drag_origin_geom.x()
            new_y = self._drag_origin_geom.y()
            new_w = max(_MIN_ROI_WIDTH, self._drag_origin_geom.width() + delta.x())
            new_h = max(_MIN_ROI_HEIGHT, self._drag_origin_geom.height() + delta.y())
        else:
            new_x = self._drag_origin_geom.x() + delta.x()
            new_y = self._drag_origin_geom.y() + delta.y()
            new_w = self._drag_origin_geom.width()
            new_h = self._drag_origin_geom.height()

        clamped = self._clamp_roi(
            replace(self._roi, x=new_x, y=new_y, width=new_w, height=new_h)
        )
        self._roi = clamped
        self.setGeometry(clamped.x, clamped.y, clamped.width, clamped.height)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """드래그/리사이즈 완료 시 보정된 좌표를 `roi_geometry_changed`로 통지한다."""
        if event.button() == Qt.MouseButton.LeftButton and self._drag_mode is not None:
            self._drag_mode = None
            geom = self.geometry()
            self._roi = replace(
                self._roi,
                x=geom.x(),
                y=geom.y(),
                width=geom.width(),
                height=geom.height(),
            )
            self.roi_geometry_changed.emit(
                self._roi.id,
                geom.x(),
                geom.y(),
                geom.width(),
                geom.height(),
            )
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        """50% 이상 반투명 배경, 골드 테두리, 우선순위 배지 및 리사이즈 그립을 그린다."""
        del event
        w = float(self.width())
        h = float(self.height())
        if w <= 1.0 or h <= 1.0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        dpr = max(1.0, float(self.devicePixelRatioF()))
        rx, ry, rw, rh = snap_border_rect(0.0, 0.0, w, h, dpr=dpr)
        rect = QRectF(rx, ry, rw, rh)
        radius = float(px_int("--radius-sm"))

        # 1. 50% 이상 반투명 다크룸 배경
        fill_color = qcolor("--bg-canvas", alpha_override=self._alpha)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill_color)
        painter.drawRoundedRect(rect, radius, radius)

        # 2. 활성 ROI는 필라멘트 골드 테두리, 비활성은 스페큘러 약화 테두리
        border_color = (
            qcolor("--filament-gold", alpha_override=min(1.0, max(0.65, self._alpha + 0.25)))
            if self._roi.enabled
            else qcolor("--border-specular-strong", alpha_override=max(0.50, self._alpha))
        )
        pen = QPen(border_color)
        pen.setWidthF(2.0 if self._roi.enabled else 1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)

        # 3. 좌상단 우선순위 번호 + ROI 이름 배지
        badge_font = font_for("badge")
        painter.setFont(badge_font)
        fm = painter.fontMetrics()
        text_w = fm.horizontalAdvance(self.badge_text)
        text_h = fm.height()
        pill_w = min(rw - 12.0, float(text_w + 18))
        pill_h = float(text_h + 8)
        if pill_w > 24.0 and pill_h < rh - 6.0:
            pill_rect = QRectF(rx + 6.0, ry + 6.0, pill_w, pill_h)
            painter.setPen(QPen(qcolor("--filament-gold-border"), 1.0))
            painter.setBrush(qcolor("--bg-inset", alpha_override=max(0.80, self._alpha)))
            painter.drawRoundedRect(pill_rect, float(px_int("--radius-xs")), float(px_int("--radius-xs")))

            painter.setPen(
                qcolor("--filament-gold") if self._roi.enabled else qcolor("--text-secondary")
            )
            painter.drawText(
                pill_rect.adjusted(8.0, 0.0, -8.0, 0.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self.badge_text,
            )

        # 4. 우하단 리사이즈 핸들 대각선 그립
        grip_pen = QPen(qcolor("--filament-gold" if self._roi.enabled else "--text-muted"), 1.5)
        painter.setPen(grip_pen)
        for offset in (6.0, 11.0):
            painter.drawLine(
                int(w - offset - 3.0),
                int(h - 4.0),
                int(w - 4.0),
                int(h - offset - 3.0),
            )


class ROISetupOverlayManager(QObject):
    """복수 ROI 세팅 오버레이 창들을 우선순위 순으로 생성·동기화하는 매니저."""

    roi_geometry_changed = pyqtSignal(str, int, int, int, int)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        bounds_fn: Callable[[], tuple[int, int, int, int]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._bounds_fn = bounds_fn or get_virtual_screen_bounds
        self._boxes: dict[str, ROISetupBoxWindow] = {}
        self._alpha: float = ROI_SETUP_ALPHA_DEFAULT
        self._visible: bool = False

    def boxes(self) -> dict[str, ROISetupBoxWindow]:
        """현재 관리 중인 `roi_id -> ROISetupBoxWindow` 매핑 사본을 반환한다."""
        return dict(self._boxes)

    def is_visible(self) -> bool:
        """ROI 세팅 오버레이 표시 여부를 반환한다."""
        return self._visible

    def set_alpha(self, alpha: float) -> None:
        """표시 중인 모든 ROI 세팅 박스의 반투명도를 0.50 이상으로 갱신한다."""
        self._alpha = clamp_setup_alpha(alpha)
        for box in self._boxes.values():
            box.set_alpha(self._alpha)

    def show_rois(
        self,
        rois: list[ROIConfig],
        alpha: float = ROI_SETUP_ALPHA_DEFAULT,
        *,
        include_disabled: bool = False,
    ) -> None:
        """활성(또는 전체) ROI 목록에 맞춰 세팅 박스를 화면에 표시한다."""
        self._alpha = clamp_setup_alpha(alpha)
        target_rois = sorted(
            (roi for roi in rois if include_disabled or roi.enabled),
            key=lambda item: item.priority,
        )
        target_ids = {roi.id for roi in target_rois}

        # 제거되거나 비활성화된 기존 박스 정리
        for existing_id in list(self._boxes.keys()):
            if existing_id not in target_ids:
                box = self._boxes.pop(existing_id)
                box.hide()
                box.deleteLater()

        for roi in target_rois:
            box = self._boxes.get(roi.id)
            if box is None:
                box = ROISetupBoxWindow(
                    roi,
                    alpha=self._alpha,
                    bounds_fn=self._bounds_fn,
                )
                box.roi_geometry_changed.connect(self.roi_geometry_changed.emit)
                self._boxes[roi.id] = box
            else:
                box.update_roi(roi, alpha=self._alpha)
            box.show()
            box.raise_()

        self._visible = True

    def hide_all(self) -> None:
        """모든 ROI 세팅 오버레이 창을 숨기고 정리한다."""
        self._visible = False
        for box in self._boxes.values():
            box.hide()
            box.deleteLater()
        self._boxes.clear()


class _BaseSubtitleWindow(QWidget):
    """인플레이스 오버레이와 분리형 자막 바의 공통 3상태 알파·8방향 리사이즈·인터랙션 기반 클래스."""

    history_prev_requested = pyqtSignal()
    history_next_requested = pyqtSignal()
    quick_add_dict_requested = pyqtSignal(str, str)
    edit_dict_requested = pyqtSignal()
    position_changed = pyqtSignal(int, int)
    geometry_changed = pyqtSignal(int, int, int, int)

    def __init__(
        self,
        *,
        active_alpha: float = ROI_ACTIVE_ALPHA_DEFAULT,
        paused_alpha: float = ROI_PAUSED_ALPHA_DEFAULT,
        stopped_alpha: float = ROI_STOPPED_ALPHA_DEFAULT,
        always_resizable: bool = False,
        bounds_fn: Callable[[], tuple[int, int, int, int]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._bounds_fn = bounds_fn or get_virtual_screen_bounds
        self._run_state: RunState = "running"
        self._active_alpha: float = clamp_active_alpha(active_alpha)
        self._paused_alpha: float = clamp_paused_alpha(paused_alpha)
        self._stopped_alpha: float = clamp_stopped_alpha(stopped_alpha)
        self._always_resizable: bool = bool(always_resizable)
        self._raw_text: str = ""
        self._translated_text: str = ""
        self._context_text: str = ""
        self._typography: TypographyConfig = TypographyConfig()
        self._hovered: bool = False
        self._draggable: bool = False
        self._dragging: bool = False
        self._resize_edge: str = ""
        self._drag_origin_global = QPoint()
        self._drag_origin_geom = QRect()

        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

    @property
    def run_state(self) -> RunState:
        """현재 3상태 실행 모드(`running`/`paused`/`stopped`)를 반환한다."""
        return self._run_state

    @property
    def current_overlay_alpha(self) -> float:
        """현재 실행 상태에 대응하는 배경 표면 알파 값을 반환한다."""
        if self._run_state == "paused":
            return self._paused_alpha
        if self._run_state == "stopped":
            return self._stopped_alpha
        return self._active_alpha

    @property
    def raw_text(self) -> str:
        """현재 표시 중인 원문 자막 텍스트를 반환한다."""
        return self._raw_text

    @property
    def translated_text(self) -> str:
        """현재 표시 중인 번역 자막 텍스트를 반환한다."""
        return self._translated_text

    @property
    def context_text(self) -> str:
        """직전 문맥 자막 텍스트를 반환한다."""
        return self._context_text

    def is_paused(self) -> bool:
        """일시정지 인터랙션 모드 활성화 여부를 반환한다."""
        return self._run_state == "paused"

    def is_stopped(self) -> bool:
        """중지(배치 대기) 상태 여부를 반환한다."""
        return self._run_state == "stopped"

    def _is_resizable(self) -> bool:
        return self._always_resizable or self._run_state in ("paused", "stopped")

    def set_run_state(
        self,
        state: RunState,
        *,
        active_alpha: float | None = None,
        paused_alpha: float | None = None,
        stopped_alpha: float | None = None,
    ) -> None:
        """3상태(`running`/`paused`/`stopped`) 및 각 상태별 배경 투명도를 전환한다."""
        normalized: RunState = state if state in ("running", "paused", "stopped") else "running"
        if active_alpha is not None:
            self._active_alpha = clamp_active_alpha(active_alpha)
        if paused_alpha is not None:
            self._paused_alpha = clamp_paused_alpha(paused_alpha)
        if stopped_alpha is not None:
            self._stopped_alpha = clamp_stopped_alpha(stopped_alpha)
        self._run_state = normalized
        self._on_run_state_changed()
        self.update()

    def set_paused(self, paused: bool, paused_alpha: float | None = None) -> None:
        """실행/일시정지 모드를 전환한다."""
        self.set_run_state("paused" if paused else "running", paused_alpha=paused_alpha)

    def _on_run_state_changed(self) -> None:
        """하위 클래스에서 클릭 투과·힌트 라벨 등 상태 전환을 반영한다."""

    def create_context_menu(self) -> QMenu:
        """일시정지 상태 전용 Darkroom 사전 컨텍스트 메뉴를 생성한다."""
        menu = QMenu(self)
        quick_add_action = QAction("[사전에 바로 추가]", menu)
        quick_add_action.triggered.connect(
            lambda: self.quick_add_dict_requested.emit(self._raw_text, self._translated_text)
        )
        edit_dict_action = QAction("[사전 내용 편집]", menu)
        edit_dict_action.triggered.connect(self.edit_dict_requested.emit)
        menu.addAction(quick_add_action)
        menu.addAction(edit_dict_action)
        return menu

    def wheelEvent(self, event: QWheelEvent) -> None:
        """일시정지 상태에서 마우스 휠로 이전/다음 자막 히스토리를 탐색한다."""
        if not self.is_paused():
            super().wheelEvent(event)
            return

        delta = event.angleDelta().y()
        if delta == 0:
            delta = event.pixelDelta().y()
        if delta > 0:
            self.history_prev_requested.emit()
            event.accept()
            return
        if delta < 0:
            self.history_next_requested.emit()
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """일시정지 상태에서 `PageUp`/`PageDown`으로 자막 히스토리를 탐색한다."""
        if self.is_paused():
            if event.key() == Qt.Key.Key_PageUp:
                self.history_prev_requested.emit()
                event.accept()
                return
            if event.key() == Qt.Key.Key_PageDown:
                self.history_next_requested.emit()
                event.accept()
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        """일시정지 상태에서만 우클릭 사전 컨텍스트 메뉴를 표시한다."""
        if not self.is_paused():
            event.ignore()
            return
        menu = self.create_context_menu()
        menu.exec(event.globalPos())
        event.accept()

    def enterEvent(self, event: object) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hovered = False
        if not self._resize_edge and not self._dragging:
            self.unsetCursor()
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def _hit_test_edges(self, pos: QPoint) -> str:
        """포인터 위치가 8방향 테두리/모서리 리사이즈 영역(~8px)에 있는지 판별한다."""
        if not self._is_resizable():
            return ""
        left = pos.x() <= _EDGE_RESIZE_MARGIN
        right = pos.x() >= self.width() - _EDGE_RESIZE_MARGIN
        top = pos.y() <= _EDGE_RESIZE_MARGIN
        bottom = pos.y() >= self.height() - _EDGE_RESIZE_MARGIN

        if top and left:
            return "top-left"
        if top and right:
            return "top-right"
        if bottom and left:
            return "bottom-left"
        if bottom and right:
            return "bottom-right"
        if left:
            return "left"
        if right:
            return "right"
        if top:
            return "top"
        if bottom:
            return "bottom"
        return ""

    def _update_hover_cursor(self, pos: QPoint) -> None:
        edge = self._hit_test_edges(pos)
        if edge:
            self.setCursor(_EDGE_CURSORS[edge])
        elif self._draggable:
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            local_pos = event.position().toPoint()
            edge = self._hit_test_edges(local_pos)
            if edge:
                self._resize_edge = edge
                self._drag_origin_global = event.globalPosition().toPoint()
                self._drag_origin_geom = self.geometry()
                event.accept()
                return
            if self._draggable:
                self._dragging = True
                self._drag_origin_global = event.globalPosition().toPoint()
                self._drag_origin_geom = self.geometry()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._resize_edge and (event.buttons() & Qt.MouseButton.LeftButton):
            delta = event.globalPosition().toPoint() - self._drag_origin_global
            g = self._drag_origin_geom
            left, top = g.x(), g.y()
            right, bottom = g.x() + g.width(), g.y() + g.height()
            min_w = max(1, self.minimumWidth())
            min_h = max(1, self.minimumHeight())

            v_left, v_top, v_w, v_h = self._bounds_fn()
            v_right = v_left + max(min_w, int(v_w))
            v_bottom = v_top + max(min_h, int(v_h))

            if "left" in self._resize_edge:
                left = max(v_left, min(right - min_w, left + delta.x()))
            if "right" in self._resize_edge:
                right = min(v_right, max(left + min_w, right + delta.x()))
            if "top" in self._resize_edge:
                top = max(v_top, min(bottom - min_h, top + delta.y()))
            if "bottom" in self._resize_edge:
                bottom = min(v_bottom, max(top + min_h, bottom + delta.y()))

            self.setGeometry(left, top, right - left, bottom - top)
            event.accept()
            return

        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            delta = event.globalPosition().toPoint() - self._drag_origin_global
            v_left, v_top, v_w, v_h = self._bounds_fn()
            v_right = v_left + max(1, int(v_w))
            v_bottom = v_top + max(1, int(v_h))
            w = self._drag_origin_geom.width()
            h = self._drag_origin_geom.height()
            new_x = min(max(self._drag_origin_geom.x() + delta.x(), v_left), max(v_left, v_right - w))
            new_y = min(max(self._drag_origin_geom.y() + delta.y(), v_top), max(v_top, v_bottom - h))
            self.move(new_x, new_y)
            event.accept()
            return

        self._update_hover_cursor(event.position().toPoint())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and (self._resize_edge or self._dragging):
            self._resize_edge = ""
            self._dragging = False
            geom = self.geometry()
            self.position_changed.emit(geom.x(), geom.y())
            self.geometry_changed.emit(geom.x(), geom.y(), geom.width(), geom.height())
            self._update_hover_cursor(event.position().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _paint_backdrop(self, event: QPaintEvent, *, radius_token: str) -> None:
        """Darkroom 3상태 반투명 배경, 1px 스페큘러 헤어라인 및 리사이즈 그립을 그린다."""
        del event
        w = float(self.width())
        h = float(self.height())
        if w <= 1.0 or h <= 1.0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        dpr = max(1.0, float(self.devicePixelRatioF()))
        rx, ry, rw, rh = snap_border_rect(0.0, 0.0, w, h, dpr=dpr)
        rect = QRectF(rx, ry, rw, rh)
        radius = float(px_int(radius_token))

        bg_token = "--bg-canvas" if self._run_state == "running" else "--bg-inset"
        bg_color = qcolor(bg_token, alpha_override=self.current_overlay_alpha)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.fillPath(path, bg_color)

        if self._run_state == "paused":
            border_token = "--border-specular-strong" if self._hovered else "--roi-paused-border"
        elif self._run_state == "stopped":
            border_token = "--border-specular-strong" if self._hovered else "--roi-stopped-border"
        else:
            border_token = "--border-specular"

        pen = QPen(qcolor(border_token))
        pen.setWidthF(1.0 / dpr if dpr > 1.0 else 1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)

        if self._is_resizable():
            grip_token = "--filament-gold" if self._run_state == "paused" else "--border-specular-strong"
            grip_pen = QPen(qcolor(grip_token), 1.5)
            painter.setPen(grip_pen)
            for offset in (5.0, 10.0):
                painter.drawLine(
                    int(w - offset - 3.0),
                    int(h - 4.0),
                    int(w - 4.0),
                    int(h - offset - 3.0),
                )


class InplaceOverlayWindow(_BaseSubtitleWindow):
    """영상 자막 영역 위에 겹쳐 표시되는 인플레이스 오버레이 창."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        bounds_fn: Callable[[], tuple[int, int, int, int]] | None = None,
    ) -> None:
        super().__init__(
            active_alpha=ROI_ACTIVE_ALPHA_DEFAULT,
            paused_alpha=ROI_PAUSED_ALPHA_DEFAULT,
            stopped_alpha=ROI_STOPPED_ALPHA_DEFAULT,
            always_resizable=False,
            bounds_fn=bounds_fn,
            parent=parent,
        )
        self._move_mode: bool = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            px_int("--space-4"),
            px_int("--space-2"),
            px_int("--space-4"),
            px_int("--space-2"),
        )
        layout.setSpacing(px_int("--space-1"))

        self.main_label = QLabel("", self)
        self.main_label.setProperty("role", "subtitle-main")
        self.main_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.main_label.setWordWrap(True)
        self.main_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.hint_label = QLabel(_PAUSED_HINT_TEXT, self)
        self.hint_label.setProperty("role", "muted")
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hint_label.hide()

        layout.addWidget(self.main_label)
        layout.addWidget(self.hint_label)

        self.setMinimumSize(320, 64)
        self.resize(640, 96)
        self.apply_typography(TypographyConfig())
        self._sync_click_through()

    @property
    def move_mode(self) -> bool:
        """인플레이스 오버레이 수동 위치 이동 모드 활성화 여부를 반환한다."""
        return self._move_mode

    def _is_resizable(self) -> bool:
        return self._move_mode or super()._is_resizable()

    def set_move_mode(self, enabled: bool) -> None:
        """실행 중 수동 위치 이동·리사이즈를 위한 드래그 가능 모드를 토글한다."""
        self._move_mode = bool(enabled)
        self._sync_click_through()
        self.update()

    def _on_run_state_changed(self) -> None:
        if self._run_state == "paused":
            self.hint_label.setText(_PAUSED_HINT_TEXT)
            self.hint_label.show()
        elif self._run_state == "stopped":
            self.hint_label.setText(_STOPPED_HINT_TEXT)
            self.hint_label.show()
        else:
            self.hint_label.hide()

        self._sync_click_through()

        if self._run_state == "stopped":
            if not self.isVisible():
                self.show()
        elif self._run_state == "running" and not self._translated_text and not self._move_mode:
            self.hide()

    def _sync_click_through(self) -> None:
        click_through = (self._run_state == "running") and (not self._move_mode)
        self._draggable = not click_through
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, click_through)

        current_transparent = bool(self.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        current_no_focus = bool(self.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        if current_transparent != click_through or current_no_focus != click_through:
            was_visible = self.isVisible()
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, click_through)
            self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, click_through)
            if was_visible:
                self.show()

    def apply_typography(self, typography: TypographyConfig) -> QFont:
        """사용자 타이포그래피 설정(커스텀 폰트·크기·자간)을 `QFont`로 적용한다."""
        self._typography = TypographyConfig.from_dict(typography.to_dict())
        font = _build_subtitle_qfont(self._typography)
        self.main_label.setFont(font)
        return font

    def anchor_to_roi(self, roi: ROIConfig) -> None:
        """지정된 ROI 좌표에 맞춰 인플레이스 오버레이 위치와 너비를 맞춘다."""
        bounds = self._bounds_fn()
        width = max(320, int(roi.width))
        height = max(68, int(roi.height))
        clamped = clamp_roi_to_virtual_screen(
            replace(roi, width=width, height=height),
            bounds=bounds,
        )
        self.setGeometry(clamped.x, clamped.y, clamped.width, clamped.height)

    def set_subtitle(
        self,
        translated_text: str,
        raw_text: str = "",
        context_text: str = "",
    ) -> None:
        """번역 자막 및 원문을 갱신한다."""
        self._translated_text = translated_text.strip()
        self._raw_text = raw_text.strip()
        self._context_text = context_text.strip()
        self.main_label.setText(self._translated_text)

        if self._translated_text or self._run_state == "stopped":
            if not self.isVisible():
                self.show()
        elif self._run_state == "running" and not self._move_mode:
            self.hide()

    def clear_subtitle(self) -> None:
        """표시 중인 자막을 비우고 실행 중이면 창을 숨긴다."""
        self.set_subtitle("", raw_text="", context_text="")

    def paintEvent(self, event: QPaintEvent) -> None:
        self._paint_backdrop(event, radius_token="--radius-item")


class SubtitleBarWindow(_BaseSubtitleWindow):
    """직전 문맥과 현재 번역 자막을 함께 표시하는 분리형 플로팅 자막 바 창."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        bounds_fn: Callable[[], tuple[int, int, int, int]] | None = None,
    ) -> None:
        super().__init__(
            active_alpha=ROI_ACTIVE_ALPHA_DEFAULT,
            paused_alpha=ROI_PAUSED_ALPHA_DEFAULT,
            stopped_alpha=ROI_STOPPED_ALPHA_DEFAULT,
            always_resizable=True,
            bounds_fn=bounds_fn,
            parent=parent,
        )
        self._draggable = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            px_int("--space-5"),
            px_int("--space-3"),
            px_int("--space-5"),
            px_int("--space-3"),
        )
        layout.setSpacing(px_int("--space-1"))

        self.context_label = QLabel("", self)
        self.context_label.setProperty("role", "subtitle-context")
        self.context_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.context_label.setWordWrap(True)
        self.context_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.main_label = QLabel("자막 대기 중", self)
        self.main_label.setProperty("role", "subtitle-main")
        self.main_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.main_label.setWordWrap(True)
        self.main_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.hint_label = QLabel(_PAUSED_HINT_TEXT, self)
        self.hint_label.setProperty("role", "muted")
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hint_label.hide()

        layout.addWidget(self.context_label)
        layout.addWidget(self.main_label)
        layout.addWidget(self.hint_label)

        self.setMinimumSize(460, 88)
        self.resize(760, 118)
        self.apply_typography(TypographyConfig())

    def _on_run_state_changed(self) -> None:
        if self._run_state == "paused":
            self.hint_label.setText(_PAUSED_HINT_TEXT)
            self.hint_label.show()
        elif self._run_state == "stopped":
            self.hint_label.setText(_STOPPED_HINT_TEXT)
            self.hint_label.show()
        else:
            self.hint_label.hide()

    def apply_typography(self, typography: TypographyConfig) -> QFont:
        """사용자 타이포그래피 설정을 메인·문맥 자막 라벨에 `QFont`로 적용한다."""
        self._typography = TypographyConfig.from_dict(typography.to_dict())
        main_font = _build_subtitle_qfont(self._typography)
        context_size = max(10, int(self._typography.font_size) - 4)
        context_font = _build_subtitle_qfont(
            self._typography,
            point_size_override=context_size,
        )
        self.main_label.setFont(main_font)
        self.context_label.setFont(context_font)
        return main_font

    def set_subtitle(
        self,
        translated_text: str,
        raw_text: str = "",
        context_text: str = "",
    ) -> None:
        """이전 문맥 줄과 현재 번역 줄을 갱신한다."""
        self._translated_text = translated_text.strip()
        self._raw_text = raw_text.strip()
        self._context_text = context_text.strip()

        self.context_label.setText(self._context_text)
        self.context_label.setVisible(bool(self._context_text))
        self.main_label.setText(self._translated_text if self._translated_text else "자막 대기 중")

    def clear_subtitle(self) -> None:
        """자막 바 내용을 대기 상태로 되돌린다."""
        self.set_subtitle("", raw_text="", context_text="")

    def paintEvent(self, event: QPaintEvent) -> None:
        self._paint_backdrop(event, radius_token="--radius-card")
