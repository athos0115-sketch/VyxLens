"""Darkroom Filament v1.1 — VyxLens 표준 디자인 토큰 및 PyQt6 QSS/스냅 헬퍼.

UI_darkroom 레퍼런스(`tokens.css` 82개 + PyQt6 알파 헬퍼 2개)와
VyxLens ROI 오버레이 알파 토큰(세팅 >= 50%, 일시정지 < 10%)을 통합 제공한다.
순흑 및 순백 색상 사용을 전면 배제한다.
"""

from __future__ import annotations

import re
from typing import Any

from .config_store import get_resource_path

try:
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor, QFont, QIcon
    from PyQt6.QtWidgets import QApplication

    HAS_PYQT6 = True
except ImportError:  # Phase 1 코어 환경에서는 PyQt6 없이 토큰/QSS만 로드 가능
    Qt = None  # type: ignore[assignment]
    QColor = Any  # type: ignore[misc, assignment]
    QFont = Any  # type: ignore[misc, assignment]
    QIcon = Any  # type: ignore[misc, assignment]
    QApplication = Any  # type: ignore[misc, assignment]
    HAS_PYQT6 = False

# 전역 모션 활성화 플래그 (prefers-reduced-motion 대응)
MOTION_ENABLED: bool = True

# 1px Warm Rim-Light 커서 추적 정규화 X 클램프 경계
RIM_CLAMP_MIN: float = 0.08
RIM_CLAMP_MAX: float = 0.92

# ROI 세팅 및 자막 3상태 오버레이 알파 규격
ROI_SETUP_ALPHA_MIN: float = 0.50
ROI_SETUP_ALPHA_DEFAULT: float = 0.55
ROI_ACTIVE_ALPHA_MIN: float = 0.85
ROI_ACTIVE_ALPHA_DEFAULT: float = 0.90
ROI_PAUSED_ALPHA_MIN: float = 0.50
ROI_PAUSED_ALPHA_MAX: float = 0.75
ROI_PAUSED_ALPHA_DEFAULT: float = 0.65
ROI_STOPPED_ALPHA_MIN: float = 0.10
ROI_STOPPED_ALPHA_MAX: float = 0.30
ROI_STOPPED_ALPHA_DEFAULT: float = 0.20

# Darkroom Filament v1.1 공식 82 + 2 토큰 (84개)
CANONICAL_TOKENS: dict[str, str] = {
    # A. Surface Hierarchy (5)
    "--bg-inset": "#0E0F12",
    "--bg-canvas": "#121316",
    "--bg-sidebar": "#15161A",
    "--bg-surface": "#18191D",
    "--bg-elevated": "#1E2026",
    # B. Specular Hairlines & 1px Warm Rim-Light (8)
    "--border-subtle": "rgba(255, 255, 255, 0.04)",
    "--border-specular": "rgba(255, 255, 255, 0.07)",
    "--border-specular-strong": "rgba(255, 255, 255, 0.12)",
    "--rim-gold": "rgba(246, 196, 83, 0.45)",
    "--rim-orange": "rgba(240, 110, 53, 0.28)",
    "--rim-red": "rgba(229, 72, 77, 0.36)",
    "--rim-wash": "rgba(246, 196, 83, 0.05)",
    "--rim-center-default": "0.50",
    # C. Thermal Filament Spectrum & Semantic Accents (14)
    "--filament-gold": "#F6C453",
    "--filament-orange": "#F06E35",
    "--filament-orange-text": "#F48C5E",
    "--filament-red": "#E5484D",
    "--ember-core": "#FFF5DC",
    "--filament-gold-bg": "rgba(246, 196, 83, 0.12)",
    "--filament-gold-border": "rgba(246, 196, 83, 0.28)",
    "--filament-orange-bg": "rgba(240, 110, 53, 0.14)",
    "--filament-orange-border": "rgba(240, 110, 53, 0.30)",
    "--filament-red-bg": "rgba(229, 72, 77, 0.14)",
    "--filament-red-border": "rgba(229, 72, 77, 0.30)",
    "--filament-neutral-bg": "rgba(255, 255, 255, 0.06)",
    "--filament-neutral-border": "rgba(255, 255, 255, 0.10)",
    "--status-danger-text": "#FCA5A5",
    # D. CTA, Ghost & Typography Colors (10)
    "--cta-bg": "#F2F3F5",
    "--cta-hover": "#E6E8EC",
    "--cta-pressed": "#D8DBE0",
    "--cta-text": "#121316",
    "--btn-ghost-bg": "rgba(255, 255, 255, 0.04)",
    "--btn-ghost-hover": "rgba(255, 255, 255, 0.08)",
    "--text-primary": "#F2F3F5",
    "--text-secondary": "#9EA3AE",
    "--text-muted": "#848A96",
    "--text-disabled": "#50545E",
    # E. Shadows & Backdrop (3 + 알파 헬퍼 2)
    "--shadow-floating": "0 12px 32px rgba(8, 9, 12, 0.55), 0 2px 6px rgba(8, 9, 12, 0.35)",
    "--shadow-card": "0 4px 16px rgba(8, 9, 12, 0.35)",
    "--backdrop-palette": "rgba(8, 9, 12, 0.68)",
    "--shadow-alpha-heavy": "rgba(8, 9, 12, 0.55)",
    "--shadow-alpha-soft": "rgba(8, 9, 12, 0.35)",
    # F. Typography, Spacing, Radius, Breakpoints & Motion (42)
    "--font-sans": '"Inter", "Pretendard", "Segoe UI", "Malgun Gothic", sans-serif',
    "--font-mono": '"JetBrains Mono", "Cascadia Mono", "Consolas", monospace',
    "--text-editorial": "26px",
    "--text-metric": "24px",
    "--text-card-title": "14px",
    "--text-body": "13px",
    "--text-badge": "12px",
    "--text-micro": "11px",
    "--lh-editorial": "32px",
    "--lh-metric": "28px",
    "--lh-card-title": "20px",
    "--lh-body": "18px",
    "--lh-badge": "16px",
    "--lh-micro": "14px",
    "--space-1": "4px",
    "--space-2": "8px",
    "--space-3": "12px",
    "--space-4": "16px",
    "--space-5": "20px",
    "--space-6": "24px",
    "--space-8": "32px",
    "--radius-scroll": "3px",
    "--radius-xs": "6px",
    "--radius-sm": "8px",
    "--radius-item": "10px",
    "--radius-modal": "14px",
    "--radius-card": "16px",
    "--radius-pill": "999px",
    "--bp-min": "760px",
    "--bp-standard": "960px",
    "--bp-wide": "1360px",
    "--bp-content-max": "1120px",
    "--motion-fast": "120ms",
    "--motion-base": "160ms",
    "--motion-overlay": "220ms",
    "--motion-optic": "320ms",
    "--motion-rim-track": "160ms",
    "--motion-rim-decay": "360ms",
    "--motion-breath": "3200ms",
    "--ease-cubic": "cubic-bezier(0.22, 1, 0.36, 1)",
    "--ease-quart": "cubic-bezier(0.25, 1, 0.5, 1)",
    "--ease-overlay": "cubic-bezier(0.16, 1, 0.3, 1)",
}

# VyxLens 전용 ROI 및 3상태 자막 오버레이 확장 토큰 (순흑 #0E0F12/#121316 기반 알파)
ROI_OVERLAY_TOKENS: dict[str, str] = {
    "--roi-setup-alpha": "0.55",
    "--roi-active-alpha": "0.90",
    "--roi-paused-alpha": "0.65",
    "--roi-stopped-alpha": "0.20",
    "--roi-setup-bg": "rgba(18, 19, 22, 0.55)",
    "--roi-setup-border": "rgba(246, 196, 83, 0.60)",
    "--roi-paused-bg": "rgba(18, 19, 22, 0.65)",
    "--roi-paused-border": "rgba(246, 196, 83, 0.38)",
    "--roi-stopped-bg": "rgba(18, 19, 22, 0.20)",
    "--roi-stopped-border": "rgba(255, 255, 255, 0.10)",
    "--subtitle-backdrop": "rgba(14, 15, 18, 0.78)",
}

TOKENS: dict[str, str] = {**CANONICAL_TOKENS, **ROI_OVERLAY_TOKENS}

_RGBA_RE = re.compile(
    r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([0-9.]+)\s*)?\)"
)


def px_int(name: str) -> int:
    """'16px' 토큰을 정수 픽셀로 반환한다."""
    return int(TOKENS[name].replace("px", "").strip())


def ms_int(name: str) -> int:
    """'120ms' 모션 토큰을 밀리초 정수로 반환한다."""
    if not MOTION_ENABLED:
        return 0
    return int(TOKENS[name].replace("ms", "").strip())


def float_token(name: str) -> float:
    """부동소수점 토큰 값을 반환한다."""
    return float(TOKENS[name].strip())


def clamp_setup_alpha(alpha: float) -> float:
    """ROI 세팅 단계 반투명도를 명세 기준(50% 이상, 0.50~1.00)으로 보정한다."""
    return max(ROI_SETUP_ALPHA_MIN, min(1.0, float(alpha)))


def clamp_active_alpha(alpha: float) -> float:
    """실행 중 자막 오버레이 불투명도를 기준 범위(0.80~1.00)로 보정한다."""
    return max(0.80, min(1.0, float(alpha)))


def clamp_paused_alpha(alpha: float) -> float:
    """일시정지 상태 오버레이 반투명도를 기준 범위(0.50~0.75)로 보정한다."""
    return max(ROI_PAUSED_ALPHA_MIN, min(ROI_PAUSED_ALPHA_MAX, float(alpha)))


def clamp_stopped_alpha(alpha: float) -> float:
    """중지 상태 오버레이 반투명도를 배치 기준(0.10~0.30)으로 보정한다."""
    return max(ROI_STOPPED_ALPHA_MIN, min(ROI_STOPPED_ALPHA_MAX, float(alpha)))


def snap_border_rect(
    x: float,
    y: float,
    width: float,
    height: float,
    dpr: float = 1.0,
) -> tuple[float, float, float, float]:
    """물리 픽셀(`0.5 / dpr`) 경계에 1px 스페큘러 헤어라인 사각형을 정렬한다."""
    scale = max(1.0, float(dpr))
    inset = 0.5 / scale
    return (
        float(x) + inset,
        float(y) + inset,
        max(0.0, float(width) - 2.0 * inset),
        max(0.0, float(height) - 2.0 * inset),
    )


def parse_rgba_tuple(
    value: str,
    alpha_override: float | None = None,
) -> tuple[int, int, int, float]:
    """HEX 또는 rgba(...) 문자열을 `(r, g, b, alpha)` 튜플로 변환한다."""
    raw = value.strip()
    if raw.startswith("#"):
        hex_body = raw[1:]
        if len(hex_body) == 6:
            r = int(hex_body[0:2], 16)
            g = int(hex_body[2:4], 16)
            b = int(hex_body[4:6], 16)
            a = 1.0
        elif len(hex_body) == 8:
            r = int(hex_body[0:2], 16)
            g = int(hex_body[2:4], 16)
            b = int(hex_body[4:6], 16)
            a = int(hex_body[6:8], 16) / 255.0
        else:
            raise ValueError(f"지원하지 않는 HEX 색상 형식입니다: {value!r}")
    else:
        match = _RGBA_RE.match(raw)
        if not match:
            raise ValueError(f"지원하지 않는 색상 문자열입니다: {value!r}")
        r, g, b = int(match.group(1)), int(match.group(2)), int(match.group(3))
        a = float(match.group(4)) if match.group(4) is not None else 1.0

    if alpha_override is not None:
        a = alpha_override
    return (r, g, b, max(0.0, min(1.0, a)))


def _require_pyqt6(feature: str) -> None:
    if not HAS_PYQT6:
        raise RuntimeError(f"PyQt6가 설치된 환경에서만 {feature} 기능을 사용할 수 있습니다.")


def parse_color(value: str, alpha_override: float | None = None) -> QColor:
    """HEX 또는 rgba(...) 문자열을 PyQt6 `QColor`로 변환한다."""
    _require_pyqt6("parse_color")
    r, g, b, a = parse_rgba_tuple(value, alpha_override=alpha_override)
    col = QColor(r, g, b)
    col.setAlphaF(a)
    return col


def qcolor(token_name: str, alpha_override: float | None = None) -> QColor:
    """토큰 키에서 `QColor`를 생성한다."""
    return parse_color(TOKENS[token_name], alpha_override=alpha_override)


def font_for(role: str = "body", weight: int | None = None, mono: bool = False) -> QFont:
    """역할별 DIP 픽셀 폰트를 생성한다 (`QFont.setPixelSize` 통일)."""
    _require_pyqt6("font_for")
    role_map = {
        "editorial": ("--text-editorial", QFont.Weight.DemiBold, False, -2.0),
        "metric": ("--text-metric", QFont.Weight.Medium, False, 0.0),
        "card-title": ("--text-card-title", QFont.Weight.Medium, False, 0.0),
        "body": ("--text-body", QFont.Weight.Normal, False, 0.0),
        "badge": ("--text-badge", QFont.Weight.Medium, False, 0.0),
        "micro": ("--text-micro", QFont.Weight.Medium, False, 0.0),
    }
    size_key, default_weight, default_mono, tracking_pct = role_map.get(
        role, ("--text-body", QFont.Weight.Normal, False, 0.0)
    )
    use_mono = mono or default_mono
    families = (
        ["JetBrains Mono", "Cascadia Mono", "Consolas", "monospace"]
        if use_mono
        else ["Inter", "Pretendard", "Segoe UI", "Malgun Gothic", "sans-serif"]
    )
    f = QFont()
    f.setFamilies(families)
    f.setPixelSize(px_int(size_key))
    f.setWeight(QFont.Weight(weight) if weight is not None else default_weight)
    if tracking_pct != 0.0:
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 100.0 + tracking_pct)
    return f


def line_height(role: str = "body") -> int:
    """역할별 기준 행간(DIP px)을 반환한다."""
    lh_map = {
        "editorial": "--lh-editorial",
        "metric": "--lh-metric",
        "card-title": "--lh-card-title",
        "body": "--lh-body",
        "badge": "--lh-badge",
        "micro": "--lh-micro",
        "secondary": "--lh-body",
        "muted": "--lh-micro",
        "error": "--lh-micro",
        "disabled": "--lh-body",
    }
    return px_int(lh_map.get(role, "--lh-body"))


def apply_dpi_and_fonts(app: QApplication) -> None:
    """`PassThrough` DPI 정책 및 기본 폰트를 적용한다."""
    _require_pyqt6("apply_dpi_and_fonts")
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app.setFont(font_for("body"))


def load_app_icon() -> QIcon:
    """번들된 VyxLens 애플리케이션 아이콘(`vyxlens.ico` 우선, `vyxlens_256.png` 폴백)을 로드한다."""
    _require_pyqt6("load_app_icon")
    for candidate in (
        get_resource_path("assets", "windows", "vyxlens.ico"),
        get_resource_path("assets", "windows", "vyxlens_256.png"),
    ):
        if candidate.is_file():
            icon = QIcon(str(candidate))
            if not icon.isNull():
                return icon
    return QIcon()


def build_qss() -> str:
    """`TOKENS` 기반 글로벌 QSS를 생성한다 (raw HEX/rgba 하드코딩 0건)."""
    t = TOKENS
    return f"""
    QWidget {{
        color: {t["--text-primary"]};
        font-family: {t["--font-sans"]};
        font-size: {t["--text-body"]};
        background-color: transparent;
    }}

    QMainWindow, QDialog {{
        background-color: {t["--bg-canvas"]};
        color: {t["--text-primary"]};
    }}

    QFrame[role="surface-card"] {{
        background-color: {t["--bg-surface"]};
        border: 1px solid {t["--border-specular"]};
        border-radius: {t["--radius-card"]};
    }}
    QFrame[role="inset-panel"] {{
        background-color: {t["--bg-inset"]};
        border: 1px solid {t["--border-subtle"]};
        border-radius: {t["--radius-item"]};
    }}
    QFrame[role="command-bar"] {{
        background-color: {t["--bg-surface"]};
        border: 1px solid {t["--border-specular"]};
        border-radius: {t["--radius-pill"]};
    }}

    QLabel[role="editorial"] {{
        font-size: {t["--text-editorial"]};
        font-weight: 600;
        letter-spacing: -0.5px;
        color: {t["--text-primary"]};
    }}
    QLabel[role="metric"] {{
        font-size: {t["--text-metric"]};
        font-weight: 500;
        color: {t["--text-primary"]};
    }}
    QLabel[role="card-title"] {{
        font-size: {t["--text-card-title"]};
        font-weight: 500;
        color: {t["--text-primary"]};
    }}
    QLabel[role="secondary"] {{
        font-size: {t["--text-body"]};
        color: {t["--text-secondary"]};
    }}
    QLabel[role="muted"] {{
        font-size: {t["--text-micro"]};
        color: {t["--text-muted"]};
    }}
    QLabel[role="error"] {{
        font-size: {t["--text-micro"]};
        color: {t["--status-danger-text"]};
    }}
    QLabel[role="disabled"] {{
        font-size: {t["--text-body"]};
        color: {t["--text-disabled"]};
    }}
    QLabel[role="subtitle-overlay"] {{
        background-color: {t["--subtitle-backdrop"]};
        color: {t["--text-primary"]};
        border: 1px solid {t["--border-specular"]};
        border-radius: {t["--radius-item"]};
        padding: {t["--space-2"]} {t["--space-3"]};
    }}
    QLabel[role="subtitle-main"] {{
        color: {t["--text-primary"]};
        font-weight: 500;
        background-color: transparent;
    }}
    QLabel[role="subtitle-context"] {{
        color: {t["--text-secondary"]};
        font-size: {t["--text-badge"]};
        background-color: transparent;
    }}
    QLabel[role="status-badge"] {{
        background-color: {t["--filament-neutral-bg"]};
        border: 1px solid {t["--filament-neutral-border"]};
        border-radius: {t["--radius-pill"]};
        color: {t["--text-secondary"]};
        font-size: {t["--text-badge"]};
        font-weight: 500;
        padding: 2px 10px;
    }}
    QLabel[role="status-badge"][state="running"] {{
        background-color: {t["--filament-orange-bg"]};
        border-color: {t["--filament-orange-border"]};
        color: {t["--filament-orange-text"]};
    }}
    QLabel[role="status-badge"][state="verified"] {{
        background-color: {t["--filament-gold-bg"]};
        border-color: {t["--filament-gold-border"]};
        color: {t["--filament-gold"]};
    }}
    QLabel[role="status-badge"][state="paused"] {{
        background-color: {t["--filament-gold-bg"]};
        border-color: {t["--filament-gold-border"]};
        color: {t["--filament-gold"]};
    }}
    QLabel[role="status-badge"][state="stopped"] {{
        background-color: {t["--filament-neutral-bg"]};
        border-color: {t["--filament-neutral-border"]};
        color: {t["--text-muted"]};
    }}
    QLabel[role="status-badge"][state="error"] {{
        background-color: {t["--filament-red-bg"]};
        border-color: {t["--filament-red-border"]};
        color: {t["--status-danger-text"]};
    }}

    /* 헤어라인 구분선 (QFrame) */
    QFrame[role="hairline-v"] {{
        background-color: {t["--border-specular"]};
        border: none;
    }}
    QFrame[role="hairline-h"] {{
        background-color: {t["--border-subtle"]};
        border: none;
    }}

    /* 버튼 규격 (CTA / Ghost / Nav-Item / Danger — 7-State 준수) */
    QPushButton {{
        background-color: {t["--btn-ghost-bg"]};
        border: 1px solid {t["--border-specular"]};
        border-radius: {t["--radius-sm"]};
        color: {t["--text-primary"]};
        padding: 6px 12px;
    }}
    QPushButton:hover {{
        background-color: {t["--btn-ghost-hover"]};
        border-color: {t["--border-specular-strong"]};
    }}
    QPushButton:pressed {{
        background-color: {t["--bg-elevated"]};
    }}
    QPushButton:disabled {{
        background-color: {t["--bg-inset"]};
        border-color: {t["--border-subtle"]};
        color: {t["--text-disabled"]};
    }}
    QPushButton:focus {{
        border: 2px solid {t["--filament-orange"]};
    }}

    QPushButton[role="cta"] {{
        background-color: {t["--cta-bg"]};
        border: 1px solid {t["--cta-bg"]};
        border-radius: {t["--radius-pill"]};
        color: {t["--cta-text"]};
        font-weight: 600;
        padding: 6px 14px;
    }}
    QPushButton[role="cta"]:hover {{
        background-color: {t["--cta-hover"]};
        border-color: {t["--cta-hover"]};
    }}
    QPushButton[role="cta"]:pressed {{
        background-color: {t["--cta-pressed"]};
        border-color: {t["--cta-pressed"]};
    }}
    QPushButton[role="cta"]:disabled {{
        background-color: {t["--bg-inset"]};
        border-color: {t["--border-subtle"]};
        color: {t["--text-disabled"]};
    }}

    QPushButton[role="ghost"] {{
        background-color: {t["--btn-ghost-bg"]};
        border: 1px solid {t["--border-specular"]};
        border-radius: {t["--radius-pill"]};
        color: {t["--text-primary"]};
        padding: 6px 12px;
    }}
    QPushButton[role="ghost"]:hover {{
        background-color: {t["--btn-ghost-hover"]};
        border-color: {t["--border-specular-strong"]};
    }}
    QPushButton[role="ghost"]:pressed,
    QPushButton[role="ghost"]:checked {{
        background-color: {t["--bg-elevated"]};
        border-color: {t["--border-specular-strong"]};
    }}
    QPushButton[role="ghost"]:disabled {{
        background-color: {t["--bg-inset"]};
        border-color: {t["--border-subtle"]};
        color: {t["--text-disabled"]};
    }}

    QPushButton[role="nav-item"] {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: {t["--radius-item"]};
        color: {t["--text-secondary"]};
        text-align: left;
        padding: 8px 12px;
    }}
    QPushButton[role="nav-item"]:hover {{
        background-color: {t["--btn-ghost-bg"]};
        color: {t["--text-primary"]};
    }}
    QPushButton[role="nav-item"]:checked,
    QPushButton[role="nav-item"][active="true"] {{
        background-color: {t["--bg-elevated"]};
        border: 1px solid {t["--border-specular"]};
        color: {t["--text-primary"]};
    }}
    QPushButton[role="nav-item"]:disabled {{
        color: {t["--text-disabled"]};
    }}

    QPushButton[role="danger"] {{
        background-color: {t["--filament-red-bg"]};
        border: 1px solid {t["--filament-red-border"]};
        border-radius: {t["--radius-sm"]};
        color: {t["--status-danger-text"]};
        padding: 6px 12px;
    }}
    QPushButton[role="danger"]:hover {{
        border-color: {t["--filament-red"]};
    }}
    QPushButton[role="danger"]:pressed {{
        background-color: {t["--bg-elevated"]};
        border-color: {t["--filament-red"]};
    }}
    QPushButton[role="danger"]:disabled {{
        background-color: {t["--bg-inset"]};
        border-color: {t["--border-subtle"]};
        color: {t["--text-disabled"]};
    }}

    /* 다크룸 인풋 (QLineEdit) — 7-State 규격 */
    QLineEdit[role="darkroom-input"] {{
        background-color: {t["--bg-inset"]};
        color: {t["--text-primary"]};
        border: 1px solid {t["--border-specular"]};
        border-radius: {t["--radius-item"]};
        padding: 8px 12px;
    }}
    QLineEdit[role="darkroom-input"]:focus {{
        border: 1px solid {t["--border-specular-strong"]};
    }}
    QLineEdit[role="darkroom-input"][state="error"] {{
        border: 1px solid {t["--filament-red-border"]};
        color: {t["--status-danger-text"]};
    }}
    QLineEdit[role="darkroom-input"][state="error"]:focus {{
        border: 2px solid {t["--filament-red"]};
    }}
    QLineEdit[role="darkroom-input"]:disabled {{
        background-color: {t["--bg-inset"]};
        border: 1px solid {t["--border-subtle"]};
        color: {t["--text-disabled"]};
    }}

    /* 수치 입력 (QSpinBox / QDoubleSpinBox) */
    QSpinBox, QDoubleSpinBox {{
        background-color: {t["--bg-inset"]};
        color: {t["--text-primary"]};
        border: 1px solid {t["--border-specular"]};
        border-radius: {t["--radius-sm"]};
        padding: 4px 8px;
        min-height: 26px;
    }}
    QSpinBox:hover, QDoubleSpinBox:hover {{
        border-color: {t["--border-specular-strong"]};
    }}
    QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 2px solid {t["--filament-orange"]};
    }}
    QSpinBox:disabled, QDoubleSpinBox:disabled {{
        background-color: {t["--bg-inset"]};
        border-color: {t["--border-subtle"]};
        color: {t["--text-disabled"]};
    }}
    QSpinBox::up-button, QDoubleSpinBox::up-button,
    QSpinBox::down-button, QDoubleSpinBox::down-button {{
        background-color: {t["--bg-surface"]};
        border-left: 1px solid {t["--border-subtle"]};
        width: 16px;
    }}

    /* 체크박스 (QCheckBox) */
    QCheckBox {{
        color: {t["--text-primary"]};
        spacing: {t["--space-2"]};
    }}
    QCheckBox:disabled {{
        color: {t["--text-disabled"]};
    }}
    QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border-radius: {t["--radius-xs"]};
        background-color: {t["--bg-inset"]};
        border: 1px solid {t["--border-specular"]};
    }}
    QCheckBox::indicator:hover {{
        border-color: {t["--border-specular-strong"]};
    }}
    QCheckBox::indicator:checked {{
        background-color: {t["--filament-orange"]};
        border-color: {t["--filament-orange"]};
    }}
    QCheckBox::indicator:disabled {{
        background-color: {t["--bg-inset"]};
        border-color: {t["--border-subtle"]};
    }}

    /* 리스트 위젯 (QListWidget[role="darkroom-list"]) */
    QListWidget[role="darkroom-list"] {{
        background-color: {t["--bg-inset"]};
        border: 1px solid {t["--border-specular"]};
        border-radius: {t["--radius-item"]};
        padding: 4px;
        outline: none;
    }}
    QListWidget[role="darkroom-list"]::item {{
        padding: 6px 10px;
        border-radius: {t["--radius-sm"]};
        color: {t["--text-secondary"]};
    }}
    QListWidget[role="darkroom-list"]::item:hover {{
        background-color: {t["--btn-ghost-bg"]};
        color: {t["--text-primary"]};
    }}
    QListWidget[role="darkroom-list"]::item:selected {{
        background-color: {t["--bg-elevated"]};
        color: {t["--text-primary"]};
    }}

    /* 테이블 위젯 (QTableWidget[role="darkroom-table"]) */
    QTableWidget[role="darkroom-table"] {{
        background-color: {t["--bg-inset"]};
        alternate-background-color: {t["--bg-surface"]};
        border: 1px solid {t["--border-specular"]};
        border-radius: {t["--radius-item"]};
        gridline-color: {t["--border-subtle"]};
        color: {t["--text-primary"]};
        selection-background-color: {t["--bg-elevated"]};
        selection-color: {t["--text-primary"]};
        outline: none;
    }}
    QTableWidget[role="darkroom-table"]::item {{
        padding: 6px 8px;
        border-bottom: 1px solid {t["--border-subtle"]};
    }}
    QTableWidget[role="darkroom-table"]::item:selected {{
        background-color: {t["--bg-elevated"]};
        color: {t["--text-primary"]};
    }}
    QTableCornerButton::section {{
        background-color: {t["--bg-surface"]};
        border: none;
        border-bottom: 1px solid {t["--border-specular"]};
    }}
    QHeaderView::section {{
        background-color: {t["--bg-surface"]};
        color: {t["--text-secondary"]};
        font-size: {t["--text-badge"]};
        font-weight: 500;
        padding: 6px 8px;
        border: none;
        border-bottom: 1px solid {t["--border-specular"]};
        border-right: 1px solid {t["--border-subtle"]};
    }}

    /* 컨텍스트 메뉴 (QMenu) */
    QMenu {{
        background-color: {t["--bg-surface"]};
        border: 1px solid {t["--border-specular-strong"]};
        border-radius: {t["--radius-modal"]};
        padding: 6px;
        color: {t["--text-primary"]};
    }}
    QMenu::item {{
        padding: 6px 14px;
        border-radius: {t["--radius-sm"]};
        color: {t["--text-primary"]};
    }}
    QMenu::item:selected {{
        background-color: {t["--bg-elevated"]};
        color: {t["--text-primary"]};
    }}
    QMenu::item:disabled {{
        color: {t["--text-disabled"]};
    }}
    QMenu::separator {{
        height: 1px;
        background-color: {t["--border-subtle"]};
        margin: 4px 8px;
    }}

    /* 얇은 미니멀 스크롤바 */
    QScrollBar:vertical {{
        background: transparent;
        width: 6px;
        margin: 4px 0px;
    }}
    QScrollBar::handle:vertical {{
        background: {t["--border-specular-strong"]};
        border-radius: {t["--radius-scroll"]};
        min-height: 28px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        height: 0px;
        background: transparent;
    }}

    /* 콤보박스 */
    QComboBox {{
        background-color: {t["--bg-surface"]};
        border: 1px solid {t["--border-specular"]};
        border-radius: {t["--radius-item"]};
        color: {t["--text-primary"]};
        font-size: {t["--text-body"]};
        padding: 4px 10px;
        min-height: 26px;
    }}
    QComboBox:hover {{
        background-color: {t["--bg-elevated"]};
        border-color: {t["--border-specular-strong"]};
    }}
    QComboBox:disabled {{
        background-color: {t["--bg-inset"]};
        border-color: {t["--border-subtle"]};
        color: {t["--text-disabled"]};
    }}
    QComboBox::drop-down {{
        border: none;
        width: 18px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {t["--bg-surface"]};
        border: 1px solid {t["--border-specular-strong"]};
        border-radius: {t["--radius-modal"]};
        padding: 4px;
        outline: none;
        color: {t["--text-primary"]};
        selection-background-color: {t["--bg-elevated"]};
    }}
    """
