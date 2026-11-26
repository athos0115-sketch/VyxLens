"""다중 ROI 우선순위 캡처, 프레임 안정화, 잔상 타이머 및 DRM 차단 감지 모듈."""

from __future__ import annotations

import ctypes
import hashlib
import re
import sys
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Protocol

import mss
import numpy as np

from vyxlens.models import CaptureConfig, CaptureStepResult, ROIConfig
from vyxlens.ocr import OCREngine

DRM_BLOCKED_MESSAGE = "화면 캡처가 차단되었습니다 (브라우저 하드웨어 가속 끄기 또는 창 배치 확인)"

# Win32 GetSystemMetrics 가상 화면 상수
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79
_MONITOR_DEFAULTTONEAREST = 2
_MDT_EFFECTIVE_DPI = 0


class CaptureBackend(Protocol):
    """화면 픽셀 캡처 백엔드 프로토콜."""

    def grab_roi(self, roi: ROIConfig) -> np.ndarray:
        """지정된 ROI 영역을 RGB NumPy 배열(H, W, 3)로 캡처한다."""
        ...

    def virtual_bounds(self) -> tuple[int, int, int, int]:
        """전체 가상 화면 경계 (left, top, width, height)를 반환한다."""
        ...


def get_virtual_screen_bounds() -> tuple[int, int, int, int]:
    """멀티 모니터 전체 가상 화면 영역 (left, top, width, height)을 반환한다."""
    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            left = int(user32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
            top = int(user32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
            width = int(user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN))
            height = int(user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN))
            if width > 0 and height > 0:
                return left, top, width, height
        except Exception:
            pass

    with mss.MSS() as sct:
        mon = sct.monitors[0]
        return int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"])


def clamp_roi_to_virtual_screen(
    roi: ROIConfig,
    bounds: tuple[int, int, int, int] | None = None,
) -> ROIConfig:
    """ROI 좌표를 가상 화면 범위 안으로 안전하게 보정한다(음수 보조 모니터 좌표 지원)."""
    v_left, v_top, v_width, v_height = bounds if bounds is not None else get_virtual_screen_bounds()
    v_width = max(1, int(v_width))
    v_height = max(1, int(v_height))
    v_right = v_left + v_width
    v_bottom = v_top + v_height

    width = min(max(1, int(roi.width)), v_width)
    height = min(max(1, int(roi.height)), v_height)
    x = min(max(int(roi.x), v_left), v_right - width)
    y = min(max(int(roi.y), v_top), v_bottom - height)

    return replace(roi, x=x, y=y, width=width, height=height)


def get_dpi_scale_for_point(x: int, y: int) -> float:
    """지정된 화면 좌표가 속한 모니터의 DPI 배율(예: 1.0, 1.25, 1.5)을 반환한다."""
    if sys.platform != "win32":
        return 1.0

    try:
        class _POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        user32 = ctypes.windll.user32
        shcore = ctypes.windll.shcore
        pt = _POINT(int(x), int(y))
        hmonitor = user32.MonitorFromPoint(pt, _MONITOR_DEFAULTTONEAREST)
        if not hmonitor:
            return 1.0

        dpi_x = ctypes.c_uint(96)
        dpi_y = ctypes.c_uint(96)
        hr = shcore.GetDpiForMonitor(
            hmonitor,
            _MDT_EFFECTIVE_DPI,
            ctypes.byref(dpi_x),
            ctypes.byref(dpi_y),
        )
        if hr == 0 and dpi_x.value > 0:
            return round(float(dpi_x.value) / 96.0, 4)
    except Exception:
        pass
    return 1.0


def logical_to_physical_rect(
    roi: ROIConfig,
    dpi_scale: float | None = None,
) -> tuple[int, int, int, int]:
    """논리 ROI 좌표를 물리 픽셀 사각형 (x, y, width, height)으로 변환한다."""
    if dpi_scale is not None:
        scale = float(dpi_scale)
    elif roi.dpi_scale > 0 and roi.dpi_scale != 1.0:
        scale = float(roi.dpi_scale)
    else:
        scale = get_dpi_scale_for_point(roi.x, roi.y)

    if scale <= 0:
        scale = 1.0

    return (
        round(roi.x * scale),
        round(roi.y * scale),
        max(1, round(roi.width * scale)),
        max(1, round(roi.height * scale)),
    )


def compute_frame_hash(image_rgb: np.ndarray) -> str:
    """프레임 픽셀 데이터의 결정적 고속 해시를 계산한다."""
    arr = np.asarray(image_rgb)
    if arr.size == 0:
        return hashlib.blake2b(b"empty", digest_size=16).hexdigest()

    contig = np.ascontiguousarray(arr)
    hasher = hashlib.blake2b(digest_size=16)
    hasher.update(f"{contig.shape}:{contig.dtype.str}".encode("ascii"))
    hasher.update(memoryview(contig))
    return hasher.hexdigest()


def is_drm_black_frame(
    image_rgb: np.ndarray,
    luma_threshold: float = 8.0,
    std_threshold: float = 2.0,
) -> bool:
    """DRM 캡처 차단 등으로 인해 화면이 단색/검은 화면인지 판별한다."""
    arr = np.asarray(image_rgb)
    if arr.size == 0:
        return True

    if arr.ndim == 3 and arr.shape[2] >= 3:
        # Rec.601 표준 휘도 계산으로 어두운 단색 화면 정확도 확보
        luma = (
            0.299 * arr[:, :, 0].astype(np.float32)
            + 0.587 * arr[:, :, 1].astype(np.float32)
            + 0.114 * arr[:, :, 2].astype(np.float32)
        )
    else:
        luma = arr.astype(np.float32)

    return float(luma.mean()) <= luma_threshold and float(luma.std()) <= std_threshold


class MSSCaptureBackend:
    """mss 기반 스레드 안전 멀티 모니터 화면 캡처 백엔드."""

    def __init__(self) -> None:
        self._local = threading.local()

    def _get_sct(self) -> mss.MSS:
        sct = getattr(self._local, "sct", None)
        if sct is None:
            sct = mss.MSS()
            self._local.sct = sct
        return sct

    def virtual_bounds(self) -> tuple[int, int, int, int]:
        sct = self._get_sct()
        mon = sct.monitors[0]
        return int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"])

    def grab_roi(self, roi: ROIConfig) -> np.ndarray:
        """타 창 포커스 여부와 무관하게 지정된 화면 좌표의 픽셀을 RGB 배열로 캡처한다."""
        bounds = self.virtual_bounds()
        clamped = clamp_roi_to_virtual_screen(roi, bounds)
        region = {
            "left": clamped.x,
            "top": clamped.y,
            "width": clamped.width,
            "height": clamped.height,
        }
        shot = self._get_sct().grab(region)
        bgra = np.asarray(shot, dtype=np.uint8)
        # mss는 BGRA 순서이므로 RGB(3채널)로 변환
        return np.ascontiguousarray(bgra[:, :, 2::-1])

    def close(self) -> None:
        sct = getattr(self._local, "sct", None)
        if sct is not None:
            sct.close()
            self._local.sct = None


@dataclass(slots=True)
class _ROIState:
    """개별 ROI의 직전 프레임 해시 및 텍스트 감지 캐시."""

    last_hash: str | None = None
    had_text: bool = False
    last_raw_text: str = ""
    last_display_text: str = ""
    last_language: str = ""
    was_drm_blocked: bool = False


def _normalize_ocr_text(text: str, merge_multiline: bool) -> str:
    """비교·안정화 판별을 위해 공백과 줄바꿈을 정규화한다."""
    if not text:
        return ""
    if merge_multiline:
        return re.sub(r"\s+", " ", text).strip()
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


class MultiROICaptureEngine:
    """우선순위 첫 매칭(First-Hit True), 해시 스킵, 깜빡임 방지, 잔상 타이머를 통합 관리한다."""

    def __init__(
        self,
        config: CaptureConfig,
        ocr_engine: OCREngine,
        backend: CaptureBackend | None = None,
        translator: Callable[[str, str], str] | None = None,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._ocr = ocr_engine
        self._backend: CaptureBackend = backend if backend is not None else MSSCaptureBackend()
        self._translator = translator
        self._time_fn = time_fn

        self._roi_states: dict[str, _ROIState] = {}

        # 연속 동일 판독(깜빡임 방지) 대기 상태
        self._pending_roi_id: str | None = None
        self._pending_raw_text: str = ""
        self._pending_count: int = 0

        # 현재 화면에 표시 중인 활성 번역 상태 및 잔상 타이머 기준 시각
        self._has_active_translation: bool = False
        self._active_roi_id: str | None = None
        self._active_roi_name: str | None = None
        self._active_raw_text: str = ""
        self._active_display_text: str = ""
        self._active_translated_text: str = ""
        self._active_language: str = ""
        self._last_active_time: float = 0.0

    def reset(self) -> None:
        """누적된 해시 캐시, 안정화 카운터 및 잔상 상태를 모두 초기화한다."""
        self._roi_states.clear()
        self._reset_pending()
        self._clear_active()

    def _reset_pending(self) -> None:
        self._pending_roi_id = None
        self._pending_raw_text = ""
        self._pending_count = 0

    def _clear_active(self) -> None:
        self._has_active_translation = False
        self._active_roi_id = None
        self._active_roi_name = None
        self._active_raw_text = ""
        self._active_display_text = ""
        self._active_translated_text = ""
        self._active_language = ""
        self._last_active_time = 0.0

    def _clear_lower_priority_states(self, sorted_rois: list[ROIConfig], hit_index: int) -> None:
        """상위 우선순위 ROI가 매칭되었을 때 하위 ROI의 이전 히트 캐시를 비운다."""
        for lower_roi in sorted_rois[hit_index + 1 :]:
            state = self._roi_states.get(lower_roi.id)
            if state is not None:
                state.had_text = False
                state.last_raw_text = ""
                state.last_display_text = ""
                state.last_language = ""

    def _handle_roi_hit(
        self,
        roi: ROIConfig,
        raw_text: str,
        display_text: str,
        language: str,
        now: float,
        frame_unchanged: bool,
    ) -> CaptureStepResult:
        """유효 텍스트가 감지된 첫 번째 ROI에 대해 안정화 및 번역 상태를 전이한다."""
        # 이미 동일한 ROI·원문이 번역 완료되어 활성화 상태인 경우 재번역 없이 유지
        if (
            self._has_active_translation
            and self._active_roi_id == roi.id
            and self._active_raw_text == raw_text
        ):
            self._last_active_time = now
            self._reset_pending()
            return CaptureStepResult(
                status="unchanged_hash",
                roi_id=roi.id,
                roi_name=roi.name,
                raw_text=raw_text,
                display_text=display_text,
                translated_text=self._active_translated_text,
                source_language=language,
            )

        # 연속 N회 동일 원문 판독 여부 카운트 (해시가 동일해 OCR을 스킵했더라도 안정화 카운트는 진행)
        if self._pending_roi_id == roi.id and self._pending_raw_text == raw_text:
            self._pending_count += 1
        else:
            self._pending_roi_id = roi.id
            self._pending_raw_text = raw_text
            self._pending_count = 1

        required_reads = max(1, int(self._config.stabilize_count))
        if self._pending_count < required_reads:
            return CaptureStepResult(
                status="stabilizing",
                roi_id=roi.id,
                roi_name=roi.name,
                raw_text=raw_text,
                display_text=display_text,
                source_language=language,
            )

        # 안정화 완료 -> 번역 실행 및 활성 자막 상태 갱신
        translated = (
            self._translator(raw_text, language) if self._translator is not None else raw_text
        )
        self._has_active_translation = True
        self._active_roi_id = roi.id
        self._active_roi_name = roi.name
        self._active_raw_text = raw_text
        self._active_display_text = display_text
        self._active_translated_text = translated
        self._active_language = language
        self._last_active_time = now
        self._reset_pending()

        return CaptureStepResult(
            status="translated_ready",
            roi_id=roi.id,
            roi_name=roi.name,
            raw_text=raw_text,
            display_text=display_text,
            translated_text=translated,
            source_language=language,
        )

    def process_cycle(
        self,
        rois: list[ROIConfig],
        language_hint: str = "auto",
        merge_multiline: bool = True,
    ) -> CaptureStepResult:
        """단일 캡처 사이클을 실행해 우선순위 첫 매칭·안정화·번역·잔상 상태를 반환한다.

        상태 전이 규칙:
        1. enabled=True 인 ROI만 priority 오름차순으로 검사한다.
        2. 해시가 이전과 같고 이전에 텍스트를 보유 중이었으면 OCR을 스킵한 채 해당 ROI를
           First-Hit True로 채택한다(하위 ROI 스킵).
        3. 해시가 이전과 같고 비어 있었으면 OCR을 스킵하고 다음 우선순위 ROI를 검사한다.
        4. 새 프레임이 DRM 단색/검은 화면이면 차단으로 기록하고, 활성 ROI가 차단되었거나
           모든 활성 ROI가 차단된 경우 status="drm_blocked"를 반환한다.
        5. 어떤 ROI도 텍스트를 반환하지 못하면 잔상 유지 시간(afterimage_ms) 동안
           이전 번역문을 유지하고, 경과 후 status="no_hit"으로 전환한다.
        """
        now = float(self._time_fn())
        enabled_rois = sorted(
            (roi for roi in rois if roi.enabled),
            key=lambda item: item.priority,
        )

        drm_blocked_count = 0
        active_roi_drm_blocked = False

        for idx, roi in enumerate(enabled_rois):
            state = self._roi_states.get(roi.id)
            if state is None:
                state = _ROIState()
                self._roi_states[roi.id] = state

            frame = self._backend.grab_roi(roi)
            frame_hash = compute_frame_hash(frame)

            if frame_hash == state.last_hash:
                if state.was_drm_blocked:
                    drm_blocked_count += 1
                    if self._has_active_translation and self._active_roi_id == roi.id:
                        active_roi_drm_blocked = True
                    continue

                if state.had_text:
                    # 동일 프레임이지만 아직 안정화 완료 전이라면 카운트만 전진, 완료 후에는 즉시 unchanged_hash 반환
                    self._clear_lower_priority_states(enabled_rois, idx)
                    return self._handle_roi_hit(
                        roi=roi,
                        raw_text=state.last_raw_text,
                        display_text=state.last_display_text,
                        language=state.last_language,
                        now=now,
                        frame_unchanged=True,
                    )
                # 이전 프레임도 빈 화면이었으므로 OCR 없이 하위 ROI 검사 계속
                continue

            state.last_hash = frame_hash

            if is_drm_black_frame(
                frame,
                luma_threshold=self._config.drm_luma_threshold,
                std_threshold=self._config.drm_std_threshold,
            ):
                state.had_text = False
                state.last_raw_text = ""
                state.last_display_text = ""
                state.last_language = ""
                state.was_drm_blocked = True
                drm_blocked_count += 1
                if self._has_active_translation and self._active_roi_id == roi.id:
                    active_roi_drm_blocked = True
                continue

            state.was_drm_blocked = False
            ocr_result = self._ocr.recognize(
                frame,
                language_hint=language_hint,
                merge_multiline=merge_multiline,
            )
            normalized = _normalize_ocr_text(ocr_result.text, merge_multiline)
            if not normalized:
                state.had_text = False
                state.last_raw_text = ""
                state.last_display_text = ""
                state.last_language = ""
                continue

            # First-Hit True: 가장 높은 우선순위 ROI에서 텍스트가 감지되면 하위 ROI는 검사하지 않음
            display_text = ocr_result.text.strip() or normalized
            state.had_text = True
            state.last_raw_text = normalized
            state.last_display_text = display_text
            state.last_language = ocr_result.language

            self._clear_lower_priority_states(enabled_rois, idx)
            return self._handle_roi_hit(
                roi=roi,
                raw_text=normalized,
                display_text=display_text,
                language=ocr_result.language,
                now=now,
                frame_unchanged=False,
            )

        # 어떤 ROI에서도 자막을 찾지 못한 경우
        self._reset_pending()

        if enabled_rois and (
            drm_blocked_count == len(enabled_rois) or active_roi_drm_blocked
        ):
            self._clear_active()
            return CaptureStepResult(status="drm_blocked", message=DRM_BLOCKED_MESSAGE)

        if self._has_active_translation:
            elapsed_ms = (now - self._last_active_time) * 1000.0
            if self._config.afterimage_ms > 0 and elapsed_ms < self._config.afterimage_ms:
                return CaptureStepResult(
                    status="afterimage",
                    roi_id=self._active_roi_id,
                    roi_name=self._active_roi_name,
                    raw_text=self._active_raw_text,
                    display_text=self._active_display_text,
                    translated_text=self._active_translated_text,
                    source_language=self._active_language,
                )
            self._clear_active()

        return CaptureStepResult(status="no_hit")
