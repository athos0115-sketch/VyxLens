"""VyxLens 심플 모드 실시간 컨트롤 윈도우 모듈.

Darkroom Filament v1.1 규격을 준수하며, 영상 시청 중 최소 동선으로
프로필 전환, 언어 방향 선택, 실행/일시정지, 출력 모드 전환, ROI 설정 및
상세 설정 창 열기를 수행하는 컴팩트 컨트롤 UI를 제공한다.
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from vyxlens.models import LanguageMode, OutputMode, RunState
from vyxlens.theme import px_int
from vyxlens.ui_widgets import EmberCoreDot, HairlineDivider, WarmRimCard

_LANGUAGE_ITEMS: tuple[tuple[str, LanguageMode], ...] = (
    ("AUTO", "auto"),
    ("JA->KO", "ja"),
    ("EN->KO", "en"),
)


def _repolish(widget: QWidget) -> None:
    """동적 프로퍼티 변경 후 글로벌 QSS 상태를 즉시 재적용한다."""
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


class SimpleControlWindow(QWidget):
    """실시간 영상 시청용 Darkroom Filament 컴팩트 컨트롤 창."""

    pause_toggled = pyqtSignal(bool)
    stop_toggled = pyqtSignal(bool)
    output_mode_changed = pyqtSignal(str)
    language_mode_changed = pyqtSignal(str)
    profile_selected = pyqtSignal(str)
    roi_setup_toggled = pyqtSignal(bool)
    overlay_move_toggled = pyqtSignal(bool)
    open_settings_requested = pyqtSignal()
    position_changed = pyqtSignal(int, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._run_state: RunState = "running"
        self._paused: bool = False
        self._output_mode: OutputMode = "overlay"
        self._language_mode: LanguageMode = "auto"
        self._active_profile: str = "Default"
        self._dragging: bool = False
        self._drag_offset = QPoint()

        self.setWindowTitle("VyxLens")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumWidth(360)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 심플 모드 메인 컴팩트 카드에만 1px Warm Rim-Light 적용
        self.card = WarmRimCard(self, warm_rim=True, floating=True)
        outer.addWidget(self.card)

        card_layout = QVBoxLayout(self.card)
        pad = px_int("--space-4")
        card_layout.setContentsMargins(pad, px_int("--space-3"), pad, px_int("--space-3"))
        card_layout.setSpacing(px_int("--space-3"))

        # 1. 상단 상태 바: EmberCoreDot + 활성 프로필명 + 실행/일시정지 배지 + 창 제어
        header_row = QHBoxLayout()
        header_row.setSpacing(px_int("--space-2"))

        self.status_dot = EmberCoreDot(self.card, tone="orange", running=True, size=16)
        self.title_label = QLabel("VyxLens", self.card)
        self.title_label.setProperty("role", "card-title")

        self.profile_name_label = QLabel("Default", self.card)
        self.profile_name_label.setProperty("role", "muted")

        self.status_badge = QLabel("실행 중", self.card)
        self.status_badge.setProperty("role", "status-badge")
        self.status_badge.setProperty("state", "running")

        self.minimize_button = QPushButton("-", self.card)
        self.minimize_button.setProperty("role", "ghost")
        self.minimize_button.setToolTip("창 최소화")
        self.minimize_button.setFixedSize(26, 26)
        self.minimize_button.clicked.connect(self.showMinimized)

        self.close_button = QPushButton("×", self.card)
        self.close_button.setProperty("role", "ghost")
        self.close_button.setToolTip("종료")
        self.close_button.setFixedSize(26, 26)
        self.close_button.clicked.connect(self.close)

        header_row.addWidget(self.status_dot)
        header_row.addWidget(self.title_label)
        header_row.addWidget(self.profile_name_label)
        header_row.addStretch(1)
        header_row.addWidget(self.status_badge)
        header_row.addWidget(self.minimize_button)
        header_row.addWidget(self.close_button)
        card_layout.addLayout(header_row)

        # 컴팩트 상태/DRM 경고 라벨 (메시지가 있을 때만 표시)
        self.status_message_label = QLabel("", self.card)
        self.status_message_label.setProperty("role", "muted")
        self.status_message_label.setWordWrap(True)
        self.status_message_label.hide()
        card_layout.addWidget(self.status_message_label)

        card_layout.addWidget(HairlineDivider(Qt.Orientation.Horizontal, self.card))

        # 2. 프로필 빠른 선택 + 언어 방향 선택
        selector_row = QHBoxLayout()
        selector_row.setSpacing(px_int("--space-2"))

        self.profile_combo = QComboBox(self.card)
        self.profile_combo.setToolTip("활성 프로필 빠른 전환")
        self.profile_combo.addItem("Default", "Default")
        self.profile_combo.currentIndexChanged.connect(self._on_profile_combo_changed)

        self.language_combo = QComboBox(self.card)
        self.language_combo.setToolTip("번역 언어 방향")
        for label, code in _LANGUAGE_ITEMS:
            self.language_combo.addItem(label, code)
        self.language_combo.currentIndexChanged.connect(self._on_language_combo_changed)

        selector_row.addWidget(self.profile_combo, 3)
        selector_row.addWidget(self.language_combo, 2)
        card_layout.addLayout(selector_row)

        # 3. 일시정지/재개 토글 + 중지/시작 토글 + 출력 모드 전환
        primary_row = QHBoxLayout()
        primary_row.setSpacing(px_int("--space-2"))

        self.pause_button = QPushButton("일시정지", self.card)
        self.pause_button.setProperty("role", "cta")
        self.pause_button.clicked.connect(self._on_pause_clicked)

        self.stop_button = QPushButton("중지", self.card)
        self.stop_button.setProperty("role", "ghost")
        self.stop_button.setToolTip("번역 중지(배치 모드) 또는 시작")
        self.stop_button.clicked.connect(self._on_stop_clicked)

        self.output_mode_button = QPushButton("인플레이스 오버레이", self.card)
        self.output_mode_button.setProperty("role", "ghost")
        self.output_mode_button.setToolTip("인플레이스 오버레이 ↔ 분리형 자막 바 전환")
        self.output_mode_button.clicked.connect(self._on_output_mode_clicked)

        primary_row.addWidget(self.pause_button, 1)
        primary_row.addWidget(self.stop_button, 1)
        primary_row.addWidget(self.output_mode_button, 1)
        card_layout.addLayout(primary_row)

        # 4. 영역 설정(50% 이상 반투명 ROI) + 인플레이스 위치 이동 + 상세 설정
        tools_row = QHBoxLayout()
        tools_row.setSpacing(px_int("--space-2"))

        self.roi_setup_button = QPushButton("영역 설정", self.card)
        self.roi_setup_button.setProperty("role", "ghost")
        self.roi_setup_button.setCheckable(True)
        self.roi_setup_button.setToolTip("다중 ROI 영역 표시 및 드래그·크기 조절")
        self.roi_setup_button.toggled.connect(self.roi_setup_toggled.emit)

        self.overlay_move_button = QPushButton("위치 이동", self.card)
        self.overlay_move_button.setProperty("role", "ghost")
        self.overlay_move_button.setCheckable(True)
        self.overlay_move_button.setToolTip("인플레이스 오버레이 자막 창 위치 이동")
        self.overlay_move_button.toggled.connect(self.overlay_move_toggled.emit)

        self.settings_button = QPushButton("설정", self.card)
        self.settings_button.setProperty("role", "ghost")
        self.settings_button.setToolTip("상세 설정 창 열기")
        self.settings_button.clicked.connect(self.open_settings_requested.emit)

        tools_row.addWidget(self.roi_setup_button, 1)
        tools_row.addWidget(self.overlay_move_button, 1)
        tools_row.addWidget(self.settings_button, 1)
        card_layout.addLayout(tools_row)

    def is_paused(self) -> bool:
        """현재 번역 일시정지 상태를 반환한다."""
        return self._paused

    def is_stopped(self) -> bool:
        """현재 번역 중지(배치) 상태를 반환한다."""
        return self._run_state == "stopped"

    def run_state(self) -> RunState:
        """현재 3상태 실행 모드(`running` / `paused` / `stopped`)를 반환한다."""
        return self._run_state

    def output_mode(self) -> OutputMode:
        """현재 출력 모드(`overlay` 또는 `bar`)를 반환한다."""
        return self._output_mode

    def language_mode(self) -> LanguageMode:
        """현재 번역 언어 방향(`auto` / `ja` / `en`)을 반환한다."""
        return self._language_mode

    def active_profile(self) -> str:
        """현재 표시 중인 활성 프로필 이름을 반환한다."""
        return self._active_profile

    def set_profiles(self, profiles: list[str], active_profile: str) -> None:
        """프로필 목록과 현재 활성 프로필 표시를 동기화한다."""
        names = list(profiles) if profiles else ["Default"]
        if active_profile and active_profile not in names:
            names.append(active_profile)

        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for name in names:
            self.profile_combo.addItem(name, name)
        idx = self.profile_combo.findData(active_profile)
        if idx >= 0:
            self.profile_combo.setCurrentIndex(idx)
        self.profile_combo.blockSignals(False)

        self._active_profile = active_profile or "Default"
        self.profile_name_label.setText(self._active_profile)

    def set_language_mode(self, mode: LanguageMode | str) -> None:
        """언어 방향 콤보박스를 외부 상태와 동기화한다."""
        normalized: LanguageMode = mode if mode in ("auto", "ja", "en") else "auto"  # type: ignore[assignment]
        self._language_mode = normalized
        self.language_combo.blockSignals(True)
        idx = self.language_combo.findData(normalized)
        if idx >= 0:
            self.language_combo.setCurrentIndex(idx)
        self.language_combo.blockSignals(False)

    def set_output_mode(self, mode: OutputMode | str) -> None:
        """출력 모드 버튼 라벨을 외부 상태와 동기화한다."""
        normalized: OutputMode = "bar" if mode == "bar" else "overlay"
        self._output_mode = normalized
        if normalized == "bar":
            self.output_mode_button.setText("분리형 자막 바")
        else:
            self.output_mode_button.setText("인플레이스 오버레이")

    def set_run_state(self, state: RunState) -> None:
        """3상태 실행 모드(`running` / `paused` / `stopped`) 표시를 동기화한다."""
        normalized: RunState = (
            state if state in ("running", "paused", "stopped") else "running"  # type: ignore[assignment]
        )
        self._run_state = normalized
        self._paused = normalized == "paused"

        if normalized == "running":
            self.status_dot.set_tone("orange")
            self.status_dot.set_running(True)
            self.status_badge.setText("실행 중")
            self.status_badge.setProperty("state", "running")
            self.pause_button.setEnabled(True)
            self.pause_button.setText("일시정지")
            self.stop_button.setText("중지")
        elif normalized == "paused":
            self.status_dot.set_tone("gold")
            self.status_dot.set_running(False)
            self.status_badge.setText("일시정지")
            self.status_badge.setProperty("state", "paused")
            self.pause_button.setEnabled(True)
            self.pause_button.setText("재개")
            self.stop_button.setText("중지")
        else:
            self.status_dot.set_tone("red")
            self.status_dot.set_running(False)
            self.status_badge.setText("중지")
            self.status_badge.setProperty("state", "stopped")
            self.pause_button.setEnabled(False)
            self.pause_button.setText("일시정지")
            self.stop_button.setText("시작")
        _repolish(self.status_badge)

    def set_paused(self, paused: bool) -> None:
        """실행/일시정지 상태 표시(EmberCoreDot, 배지, 버튼)를 갱신한다."""
        self.set_run_state("paused" if paused else "running")

    def set_roi_setup_active(self, active: bool) -> None:
        """영역 설정 토글 버튼 상태를 외부 상태와 동기화한다."""
        self.roi_setup_button.blockSignals(True)
        self.roi_setup_button.setChecked(bool(active))
        self.roi_setup_button.blockSignals(False)

    def set_overlay_move_active(self, active: bool) -> None:
        """인플레이스 오버레이 이동 토글 버튼 상태를 동기화한다."""
        self.overlay_move_button.blockSignals(True)
        self.overlay_move_button.setChecked(bool(active))
        self.overlay_move_button.blockSignals(False)

    def set_status_message(self, message: str, *, is_error: bool = False) -> None:
        """DRM 차단 등 컴팩트 상태 안내 메시지를 표시하거나 숨긴다."""
        cleaned = message.strip()
        if not cleaned:
            self.status_message_label.clear()
            self.status_message_label.hide()
            self.set_run_state(self._run_state)
            return

        self.status_message_label.setText(cleaned)
        self.status_message_label.setProperty("role", "error" if is_error else "muted")
        _repolish(self.status_message_label)
        self.status_message_label.show()

        if is_error:
            self.status_dot.set_tone("red")
            self.status_badge.setProperty("state", "error")
            _repolish(self.status_badge)
        elif self._run_state == "running":
            self.status_dot.set_tone("orange")

    def _on_profile_combo_changed(self, index: int) -> None:
        if index < 0:
            return
        name = str(self.profile_combo.itemData(index) or self.profile_combo.currentText())
        if not name:
            return
        self._active_profile = name
        self.profile_name_label.setText(name)
        self.profile_selected.emit(name)

    def _on_language_combo_changed(self, index: int) -> None:
        if index < 0:
            return
        code = str(self.language_combo.itemData(index) or "auto")
        normalized: LanguageMode = code if code in ("auto", "ja", "en") else "auto"  # type: ignore[assignment]
        self._language_mode = normalized
        self.language_mode_changed.emit(normalized)

    def _on_pause_clicked(self) -> None:
        if self._run_state == "stopped":
            return
        next_paused = not self._paused
        self.set_run_state("paused" if next_paused else "running")
        self.pause_toggled.emit(self._paused)

    def _on_stop_clicked(self) -> None:
        next_stopped = self._run_state != "stopped"
        self.set_run_state("stopped" if next_stopped else "running")
        self.stop_toggled.emit(next_stopped)

    def _on_output_mode_clicked(self) -> None:
        next_mode: OutputMode = "bar" if self._output_mode == "overlay" else "overlay"
        self.set_output_mode(next_mode)
        self.output_mode_changed.emit(next_mode)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            target = event.globalPosition().toPoint() - self._drag_offset
            self.move(target)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.position_changed.emit(self.x(), self.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)
