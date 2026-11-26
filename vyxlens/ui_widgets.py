"""Darkroom Filament v1.1 커스텀 QPainter 공용 위젯 모듈.

QSS(`theme.py`의 `build_qss()`)와 엄격히 분리된 `QPainter` 기반 광학 위젯을 제공한다.
컴포넌트 인라인 스타일시트, 드롭 섀도우 이펙트, 순흑·순백 색상은 일절 사용하지 않는다.
"""

from __future__ import annotations

from PyQt6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QPointF,
    QRectF,
    Qt,
    QVariantAnimation,
)
from PyQt6.QtGui import (
    QColor,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import QFrame, QSizePolicy, QWidget

import vyxlens.theme as theme_mod
from vyxlens.theme import (
    RIM_CLAMP_MAX,
    RIM_CLAMP_MIN,
    float_token,
    ms_int,
    px_int,
    qcolor,
    snap_border_rect,
)

_FILAMENT_TONE_TOKENS: dict[str, str] = {
    "gold": "--filament-gold",
    "orange": "--filament-orange",
    "red": "--filament-red",
}


class EmberCoreDot(QWidget):
    """Darkroom Filament 1:1 광학 상태 도트.

    활성(`running=True`) 및 `MOTION_ENABLED=True`일 때만 외곽 헤일로가
    3200ms 주기로 미세하게 호흡하며, 일시정지/비활성 상태에서는 정적 상태를 유지한다.
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tone: str = "orange",
        running: bool = True,
        size: int = 16,
    ) -> None:
        super().__init__(parent)
        self._tone: str = tone if tone in _FILAMENT_TONE_TOKENS else "orange"
        self._running: bool = bool(running)
        self._breath_phase: float = 0.5
        self._dot_size: int = max(10, int(size))

        self.setFixedSize(self._dot_size, self._dot_size)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._breath_anim = QVariantAnimation(self)
        self._breath_anim.setStartValue(0.0)
        self._breath_anim.setKeyValueAt(0.5, 1.0)
        self._breath_anim.setEndValue(0.0)
        self._breath_anim.setLoopCount(-1)
        self._breath_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._breath_anim.valueChanged.connect(self._on_breath_tick)

        self._sync_animation()

    @property
    def running(self) -> bool:
        """현재 라이브 실행 상태 여부를 반환한다."""
        return self._running

    @property
    def tone(self) -> str:
        """현재 필라멘트 색조(`gold`/`orange`/`red`)를 반환한다."""
        return self._tone

    @property
    def is_breathing(self) -> bool:
        """외곽 헤일로 호흡 애니메이션이 현재 가동 중인지 반환한다."""
        return self._breath_anim.state() == QAbstractAnimation.State.Running

    def set_running(self, running: bool) -> None:
        """실행/일시정지 상태를 전환하고 호흡 애니메이션을 동기화한다."""
        self._running = bool(running)
        self._sync_animation()
        self.update()

    def set_tone(self, tone: str) -> None:
        """필라멘트 색조(`gold`, `orange`, `red`)를 변경한다."""
        normalized = tone if tone in _FILAMENT_TONE_TOKENS else "orange"
        if normalized != self._tone:
            self._tone = normalized
            self.update()

    def set_load(self, load: float) -> None:
        """부하율(0.0~1.0)에 따라 Gold -> Orange -> Red 색온도를 결정론적으로 전환한다."""
        clamped = max(0.0, min(1.0, float(load)))
        if clamped < 0.40:
            self.set_tone("gold")
        elif clamped < 0.72:
            self.set_tone("orange")
        else:
            self.set_tone("red")

    def sync_motion(self) -> None:
        """전역 `MOTION_ENABLED` 변경 사항을 애니메이션 상태에 반영한다."""
        self._sync_animation()
        self.update()

    def _sync_animation(self) -> None:
        if self._running and theme_mod.MOTION_ENABLED:
            duration = max(1, ms_int("--motion-breath"))
            self._breath_anim.setDuration(duration)
            if self._breath_anim.state() != QAbstractAnimation.State.Running:
                self._breath_anim.start()
        else:
            if self._breath_anim.state() == QAbstractAnimation.State.Running:
                self._breath_anim.stop()
            self._breath_phase = 0.5

    def _on_breath_tick(self, value: object) -> None:
        try:
            self._breath_phase = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            self._breath_phase = 0.5
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        """Ember Core와 외곽 헤일로를 QPainter 방사형 그라데이션으로 렌더링한다."""
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        half = min(cx, cy)

        if not self._running:
            # 일시정지/비활성 상태에서는 호흡 없이 차분한 정적 도트만 표시
            core_radius = max(3.0, half * 0.42)
            muted_outer = qcolor("--filament-neutral-border")
            painter.setBrush(muted_outer)
            painter.drawEllipse(QPointF(cx, cy), core_radius + 1.2, core_radius + 1.2)
            painter.setBrush(qcolor("--text-disabled"))
            painter.drawEllipse(QPointF(cx, cy), core_radius, core_radius)
            return

        token_key = _FILAMENT_TONE_TOKENS[self._tone]
        halo_opacity = 0.55 + 0.40 * self._breath_phase
        halo_scale = 0.94 + 0.14 * self._breath_phase
        halo_radius = max(4.0, (half - 0.5) * halo_scale)

        halo_grad = QRadialGradient(cx, cy, halo_radius)
        halo_grad.setColorAt(0.0, qcolor("--ember-core", alpha_override=halo_opacity))
        halo_grad.setColorAt(0.38, qcolor(token_key, alpha_override=0.65 * halo_opacity))
        halo_grad.setColorAt(1.0, qcolor(token_key, alpha_override=0.0))
        painter.setBrush(halo_grad)
        painter.drawEllipse(QPointF(cx, cy), halo_radius, halo_radius)

        core_radius = max(3.0, min(4.0, half * 0.48))
        core_grad = QRadialGradient(cx, cy, core_radius)
        core_grad.setColorAt(0.0, qcolor("--ember-core"))
        core_grad.setColorAt(0.65, qcolor(token_key))
        core_grad.setColorAt(1.0, qcolor(token_key, alpha_override=0.88))
        painter.setBrush(core_grad)
        painter.drawEllipse(QPointF(cx, cy), core_radius, core_radius)


class WarmRimCard(QFrame):
    """Darkroom Filament 표면 카드.

    `snap_border_rect(0.5/dpr)` 기반 `1px` 스페큘러 헤어라인을 그리며,
    `warm_rim=True`일 때만 상단 `1px` 웜 필라멘트 그라데이션 및 미세 상단 워시를 적용한다.
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        warm_rim: bool = False,
        radius: int | None = None,
        surface_token: str = "--bg-surface",
        floating: bool = False,
    ) -> None:
        super().__init__(parent)
        self._warm_rim: bool = bool(warm_rim)
        self._floating: bool = bool(floating)
        self._surface_token: str = surface_token
        self._radius: int = (
            int(radius)
            if radius is not None
            else px_int("--radius-modal" if floating else "--radius-card")
        )
        self._rim_center: float = float_token("--rim-center-default")
        self._rim_tone: str = "gold"

        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        if self._warm_rim:
            self.setMouseTracking(True)

    @property
    def warm_rim(self) -> bool:
        """상단 1px Warm Rim-Light 활성화 여부를 반환한다."""
        return self._warm_rim

    def set_warm_rim(self, enabled: bool) -> None:
        """상단 1px Warm Rim-Light 활성화 여부를 갱신한다."""
        self._warm_rim = bool(enabled)
        self.setMouseTracking(self._warm_rim)
        if not self._warm_rim:
            self._rim_center = float_token("--rim-center-default")
        self.update()

    def set_rim_tone(self, tone: str) -> None:
        """Warm Rim-Light 주 색조(`gold`, `orange`, `red`)를 설정한다."""
        if tone in {"gold", "orange", "red"} and tone != self._rim_tone:
            self._rim_tone = tone
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """포인터 위치에 따라 상단 1px Warm Rim-Light 초점 X를 보정한다."""
        if self._warm_rim and self.width() > 0:
            ratio = event.position().x() / float(self.width())
            self._rim_center = max(RIM_CLAMP_MIN, min(RIM_CLAMP_MAX, ratio))
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: object) -> None:
        """포인터 이탈 시 상단 림라이트 초점을 기본 중앙 비율로 복귀시킨다."""
        if self._warm_rim:
            self._rim_center = float_token("--rim-center-default")
            self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def paintEvent(self, event: QPaintEvent) -> None:
        """카드 배경, 선택적 상단 웜 워시, 물리 픽셀 스냅 1px 헤어라인을 그린다."""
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
        radius = float(min(self._radius, int(min(rw, rh) / 2.0)))

        clip_path = QPainterPath()
        clip_path.addRoundedRect(rect, radius, radius)

        # 1. 카드 표면 채우기
        painter.save()
        painter.setClipPath(clip_path)
        painter.fillPath(clip_path, qcolor(self._surface_token))

        # 2. Warm Rim-Light 활성 시 상단 24px 미세 웜 워시
        if self._warm_rim:
            wash_height = min(24.0, rh)
            wash_grad = QLinearGradient(0.0, ry, 0.0, ry + wash_height)
            wash_grad.setColorAt(0.0, qcolor("--rim-wash"))
            wash_grad.setColorAt(1.0, qcolor("--rim-wash", alpha_override=0.0))
            painter.fillRect(QRectF(rx, ry, rw, wash_height), wash_grad)
        painter.restore()

        # 3. 1px 스페큘러 헤어라인 외곽선
        border_token = "--border-specular-strong" if self._floating else "--border-specular"
        border_pen = QPen(qcolor(border_token))
        border_pen.setWidthF(1.0 / dpr if dpr > 1.0 else 1.0)
        painter.setPen(border_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)

        # 4. 선택적 상단 1px Warm Rim-Light 경계선
        if self._warm_rim:
            rim_pen = QPen()
            rim_pen.setWidthF(1.0 / dpr if dpr > 1.0 else 1.0)
            grad = QLinearGradient(rx, ry, rx + rw, ry)
            center = max(RIM_CLAMP_MIN, min(RIM_CLAMP_MAX, self._rim_center))
            left_stop = max(0.0, center - 0.35)
            right_stop = min(1.0, center + 0.35)

            peak_color: QColor
            mid_color: QColor
            if self._rim_tone == "red":
                peak_color = qcolor("--rim-red")
                mid_color = qcolor("--rim-orange")
            elif self._rim_tone == "orange":
                peak_color = qcolor("--rim-orange")
                mid_color = qcolor("--rim-gold")
            else:
                peak_color = qcolor("--rim-gold")
                mid_color = qcolor("--rim-orange")

            edge_color = qcolor("--border-specular", alpha_override=0.0)
            grad.setColorAt(0.0, edge_color)
            if left_stop > 0.0:
                grad.setColorAt(left_stop, mid_color)
            grad.setColorAt(center, peak_color)
            if right_stop < 1.0:
                grad.setColorAt(right_stop, mid_color)
            grad.setColorAt(1.0, edge_color)

            rim_pen.setBrush(grad)
            painter.save()
            top_clip = QRectF(rx, ry, rw, max(2.0, radius + 1.0))
            painter.setClipRect(top_clip)
            painter.setPen(rim_pen)
            painter.drawRoundedRect(rect, radius, radius)
            painter.restore()


class HairlineDivider(QFrame):
    """Darkroom QSS `hairline-h` / `hairline-v` 역할을 적용한 1px 구분선."""

    def __init__(
        self,
        orientation: Qt.Orientation = Qt.Orientation.Horizontal,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        if orientation == Qt.Orientation.Vertical:
            self.setProperty("role", "hairline-v")
            self.setFixedWidth(1)
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        else:
            self.setProperty("role", "hairline-h")
            self.setFixedHeight(1)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
