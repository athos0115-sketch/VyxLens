"""VyxLens 핵심 데이터 모델 및 직렬화 정의."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Mapping, Self

LanguageMode = Literal["auto", "ja", "en"]
OutputMode = Literal["overlay", "bar"]
RunState = Literal["running", "paused", "stopped"]
CaptureStatus = Literal[
    "translated_ready",
    "unchanged_hash",
    "stabilizing",
    "no_hit",
    "afterimage",
    "drm_blocked",
]

_VALID_LANGUAGE_MODES: tuple[str, ...] = ("auto", "ja", "en")
_VALID_OUTPUT_MODES: tuple[str, ...] = ("overlay", "bar")
_VALID_RUN_STATES: tuple[str, ...] = ("running", "paused", "stopped")
_VALID_CAPTURE_STATUSES: tuple[str, ...] = (
    "translated_ready",
    "unchanged_hash",
    "stabilizing",
    "no_hit",
    "afterimage",
    "drm_blocked",
)


def _parse_int_pair(raw: Any) -> tuple[int, int] | None:
    """저장된 `[a, b]` 정수 쌍을 `(a, b)` 튜플로 복원한다."""
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            return (int(raw[0]), int(raw[1]))
        except (TypeError, ValueError):
            return None
    return None


@dataclass(slots=True)
class ROIConfig:
    """캡처 대상 관심 영역(ROI) 및 우선순위 설정."""

    id: str
    name: str
    x: int
    y: int
    width: int
    height: int
    priority: int = 1
    enabled: bool = True
    monitor_index: int | None = None
    dpi_scale: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        monitor_raw = data.get("monitor_index")
        return cls(
            id=str(data.get("id", "roi-1")),
            name=str(data.get("name", "ROI 1")),
            x=int(data.get("x", 0)),
            y=int(data.get("y", 0)),
            width=int(data.get("width", 640)),
            height=int(data.get("height", 120)),
            priority=int(data.get("priority", 1)),
            enabled=bool(data.get("enabled", True)),
            monitor_index=int(monitor_raw) if monitor_raw is not None else None,
            dpi_scale=float(data.get("dpi_scale", 1.0)),
        )


@dataclass(slots=True)
class TypographyConfig:
    """자막 출력 타이포그래피 및 다중 라인 병합 설정."""

    font_family: str = "Pretendard"
    custom_font_path: str | None = None
    font_size: int = 18
    letter_spacing: float = 0.0
    line_spacing: float = 1.2
    merge_multiline: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        custom_path_raw = data.get("custom_font_path")
        custom_path = str(custom_path_raw) if custom_path_raw else None
        return cls(
            font_family=str(data.get("font_family", "Pretendard")),
            custom_font_path=custom_path,
            font_size=int(data.get("font_size", 18)),
            letter_spacing=float(data.get("letter_spacing", 0.0)),
            line_spacing=float(data.get("line_spacing", 1.2)),
            merge_multiline=bool(data.get("merge_multiline", True)),
        )


@dataclass(slots=True)
class CaptureConfig:
    """화면 캡처 주기, 안정화, 잔상 및 3상태 오버레이 투명도·DRM 감지 설정."""

    interval_ms: int = 120
    stabilize_count: int = 2
    afterimage_ms: int = 1500
    setup_overlay_alpha: float = 0.55
    active_overlay_alpha: float = 0.90
    paused_overlay_alpha: float = 0.65
    stopped_overlay_alpha: float = 0.20
    drm_luma_threshold: float = 8.0
    drm_std_threshold: float = 2.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        return cls(
            interval_ms=int(data.get("interval_ms", 120)),
            stabilize_count=max(1, int(data.get("stabilize_count", 2))),
            afterimage_ms=max(0, int(data.get("afterimage_ms", 1500))),
            setup_overlay_alpha=float(data.get("setup_overlay_alpha", 0.55)),
            active_overlay_alpha=float(data.get("active_overlay_alpha", 0.90)),
            paused_overlay_alpha=float(data.get("paused_overlay_alpha", 0.65)),
            stopped_overlay_alpha=float(data.get("stopped_overlay_alpha", 0.20)),
            drm_luma_threshold=float(data.get("drm_luma_threshold", 8.0)),
            drm_std_threshold=float(data.get("drm_std_threshold", 2.0)),
        )


@dataclass(slots=True)
class TranslationConfig:
    """언어 라우팅, 사전 결합 및 히스토리 버퍼 설정."""

    language_mode: LanguageMode = "auto"
    target_language: str = "ko"
    use_dictionary: bool = True
    max_history: int = 200

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        mode_raw = str(data.get("language_mode", "auto"))
        language_mode: LanguageMode = (
            mode_raw if mode_raw in _VALID_LANGUAGE_MODES else "auto"  # type: ignore[assignment]
        )
        return cls(
            language_mode=language_mode,
            target_language=str(data.get("target_language", "ko")),
            use_dictionary=bool(data.get("use_dictionary", True)),
            max_history=max(1, int(data.get("max_history", 200))),
        )


@dataclass(slots=True)
class AppConfig:
    """애플리케이션 전역 런타임 및 자동 저장 설정."""

    active_profile: str = "Default"
    output_mode: OutputMode = "overlay"
    theme: str = "darkroom_filament"
    emeet_enabled: bool = True
    rois: list[ROIConfig] = field(default_factory=list)
    typography: TypographyConfig = field(default_factory=TypographyConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    translation: TranslationConfig = field(default_factory=TranslationConfig)
    simple_pos: tuple[int, int] | None = None
    overlay_pos: tuple[int, int] | None = None
    overlay_size: tuple[int, int] | None = None
    bar_pos: tuple[int, int] | None = None
    bar_size: tuple[int, int] | None = None
    emeet_hotkey: str = "Ctrl+Alt+P"
    emeet_suppress_mute_conflict: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_profile": self.active_profile,
            "output_mode": self.output_mode,
            "theme": self.theme,
            "emeet_enabled": self.emeet_enabled,
            "rois": [roi.to_dict() for roi in self.rois],
            "typography": self.typography.to_dict(),
            "capture": self.capture.to_dict(),
            "translation": self.translation.to_dict(),
            "simple_pos": list(self.simple_pos) if self.simple_pos is not None else None,
            "overlay_pos": list(self.overlay_pos) if self.overlay_pos is not None else None,
            "overlay_size": list(self.overlay_size) if self.overlay_size is not None else None,
            "bar_pos": list(self.bar_pos) if self.bar_pos is not None else None,
            "bar_size": list(self.bar_size) if self.bar_size is not None else None,
            "emeet_hotkey": self.emeet_hotkey,
            "emeet_suppress_mute_conflict": self.emeet_suppress_mute_conflict,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        mode_raw = str(data.get("output_mode", "overlay"))
        output_mode: OutputMode = (
            mode_raw if mode_raw in _VALID_OUTPUT_MODES else "overlay"  # type: ignore[assignment]
        )
        rois_raw = data.get("rois") or []
        rois = [ROIConfig.from_dict(item) for item in rois_raw if isinstance(item, Mapping)]
        typo_raw = data.get("typography")
        cap_raw = data.get("capture")
        trans_raw = data.get("translation")
        hotkey_raw = data.get("emeet_hotkey", "Ctrl+Alt+P")

        return cls(
            active_profile=str(data.get("active_profile", "Default")) or "Default",
            output_mode=output_mode,
            theme=str(data.get("theme", "darkroom_filament")) or "darkroom_filament",
            emeet_enabled=bool(data.get("emeet_enabled", True)),
            rois=rois,
            typography=(
                TypographyConfig.from_dict(typo_raw)
                if isinstance(typo_raw, Mapping)
                else TypographyConfig()
            ),
            capture=(
                CaptureConfig.from_dict(cap_raw)
                if isinstance(cap_raw, Mapping)
                else CaptureConfig()
            ),
            translation=(
                TranslationConfig.from_dict(trans_raw)
                if isinstance(trans_raw, Mapping)
                else TranslationConfig()
            ),
            simple_pos=_parse_int_pair(data.get("simple_pos")),
            overlay_pos=_parse_int_pair(data.get("overlay_pos")),
            overlay_size=_parse_int_pair(data.get("overlay_size")),
            bar_pos=_parse_int_pair(data.get("bar_pos")),
            bar_size=_parse_int_pair(data.get("bar_size")),
            emeet_hotkey=str(hotkey_raw) if hotkey_raw is not None else "Ctrl+Alt+P",
            emeet_suppress_mute_conflict=bool(
                data.get("emeet_suppress_mute_conflict", True)
            ),
        )


@dataclass(slots=True)
class ProfileData:
    """저장·백업·불러오기 가능한 사용자 프로필 스냅샷."""

    name: str
    rois: list[ROIConfig] = field(default_factory=list)
    typography: TypographyConfig = field(default_factory=TypographyConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    translation: TranslationConfig = field(default_factory=TranslationConfig)
    output_mode: str = "overlay"
    overlay_pos: tuple[int, int] | None = None
    overlay_size: tuple[int, int] | None = None
    bar_pos: tuple[int, int] | None = None
    bar_size: tuple[int, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "rois": [roi.to_dict() for roi in self.rois],
            "typography": self.typography.to_dict(),
            "capture": self.capture.to_dict(),
            "translation": self.translation.to_dict(),
            "output_mode": self.output_mode,
            "overlay_pos": list(self.overlay_pos) if self.overlay_pos is not None else None,
            "overlay_size": list(self.overlay_size) if self.overlay_size is not None else None,
            "bar_pos": list(self.bar_pos) if self.bar_pos is not None else None,
            "bar_size": list(self.bar_size) if self.bar_size is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        mode_raw = str(data.get("output_mode", "overlay"))
        output_mode = mode_raw if mode_raw in _VALID_OUTPUT_MODES else "overlay"
        rois_raw = data.get("rois") or []
        rois = [ROIConfig.from_dict(item) for item in rois_raw if isinstance(item, Mapping)]
        typo_raw = data.get("typography")
        cap_raw = data.get("capture")
        trans_raw = data.get("translation")

        return cls(
            name=str(data.get("name", "Default")) or "Default",
            rois=rois,
            typography=(
                TypographyConfig.from_dict(typo_raw)
                if isinstance(typo_raw, Mapping)
                else TypographyConfig()
            ),
            capture=(
                CaptureConfig.from_dict(cap_raw)
                if isinstance(cap_raw, Mapping)
                else CaptureConfig()
            ),
            translation=(
                TranslationConfig.from_dict(trans_raw)
                if isinstance(trans_raw, Mapping)
                else TranslationConfig()
            ),
            output_mode=output_mode,
            overlay_pos=_parse_int_pair(data.get("overlay_pos")),
            overlay_size=_parse_int_pair(data.get("overlay_size")),
            bar_pos=_parse_int_pair(data.get("bar_pos")),
            bar_size=_parse_int_pair(data.get("bar_size")),
        )


@dataclass(slots=True)
class OCRResult:
    """단일 프레임 OCR 인식 결과."""

    text: str
    lines: list[str]
    language: str
    confidence: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        lines_raw = data.get("lines") or []
        return cls(
            text=str(data.get("text", "")),
            lines=[str(line) for line in lines_raw],
            language=str(data.get("language", "")),
            confidence=float(data.get("confidence", 1.0)),
        )


@dataclass(slots=True)
class CaptureStepResult:
    """다중 ROI 캡처 파이프라인의 단일 사이클 실행 결과."""

    status: CaptureStatus
    roi_id: str | None = None
    roi_name: str | None = None
    raw_text: str = ""
    display_text: str = ""
    translated_text: str = ""
    source_language: str = ""
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        status_raw = str(data.get("status", "no_hit"))
        status: CaptureStatus = (
            status_raw if status_raw in _VALID_CAPTURE_STATUSES else "no_hit"  # type: ignore[assignment]
        )
        roi_id_raw = data.get("roi_id")
        roi_name_raw = data.get("roi_name")
        return cls(
            status=status,
            roi_id=str(roi_id_raw) if roi_id_raw is not None else None,
            roi_name=str(roi_name_raw) if roi_name_raw is not None else None,
            raw_text=str(data.get("raw_text", "")),
            display_text=str(data.get("display_text", "")),
            translated_text=str(data.get("translated_text", "")),
            source_language=str(data.get("source_language", "")),
            message=str(data.get("message", "")),
        )


@dataclass(slots=True)
class HistoryEntry:
    """세션 내 자막 번역 히스토리 항목."""

    raw_text: str
    translated_text: str
    source_language: str
    roi_id: str | None = None
    timestamp: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        roi_id_raw = data.get("roi_id")
        return cls(
            raw_text=str(data.get("raw_text", "")),
            translated_text=str(data.get("translated_text", "")),
            source_language=str(data.get("source_language", "")),
            roi_id=str(roi_id_raw) if roi_id_raw is not None else None,
            timestamp=float(data.get("timestamp", 0.0)),
        )
