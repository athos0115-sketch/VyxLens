"""VyxLens 백그라운드 캡처·OCR·번역 워커 및 통합 애플리케이션 컨트롤러."""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Callable

from PyQt6.QtCore import (
    QCoreApplication,
    QEvent,
    QObject,
    Qt,
    QThread,
    QTimer,
    pyqtSignal,
    pyqtSlot,
)

from vyxlens.capture import (
    DRM_BLOCKED_MESSAGE,
    CaptureBackend,
    MSSCaptureBackend,
    MultiROICaptureEngine,
    get_virtual_screen_bounds,
)
from vyxlens.config_store import ConfigStore
from vyxlens.dictionary import DictionaryManager
from vyxlens.global_input import (
    DEFAULT_DEBOUNCE_MS,
    AudioMuteGuard,
    EMeetGlobalListener,
    detect_emeet_conflicts,
    send_media_play_pause,
)
from vyxlens.models import (
    CaptureConfig,
    CaptureStepResult,
    HistoryEntry,
    LanguageMode,
    OutputMode,
    ROIConfig,
    RunState,
    TypographyConfig,
)
from vyxlens.ocr import OCREngine, WinRTOCREngine
from vyxlens.single_instance import SingleInstanceGuard
from vyxlens.theme import load_app_icon
from vyxlens.translator import (
    TranslationPipeline,
    TranslationUnavailableError,
    TranslatorBackend,
)
from vyxlens.ui_overlays import (
    InplaceOverlayWindow,
    QuickDictAddDialog,
    ROISetupOverlayManager,
    SubtitleBarWindow,
)
from vyxlens.ui_settings import DictionaryEditorDialog, SettingsWindow
from vyxlens.ui_simple import SimpleControlWindow


def _clamp_window_pos(x: int, y: int, width: int, height: int) -> tuple[int, int]:
    """저장된 창 좌표를 현재 멀티 모니터 가상 화면 범위 안으로 보정한다."""
    v_left, v_top, v_width, v_height = get_virtual_screen_bounds()
    safe_w = max(1, min(int(width), max(1, v_width)))
    safe_h = max(1, min(int(height), max(1, v_height)))
    max_x = v_left + max(0, v_width - safe_w)
    max_y = v_top + max(0, v_height - safe_h)
    return (
        min(max(int(x), v_left), max_x),
        min(max(int(y), v_top), max_y),
    )


class CaptureWorker(QObject):
    """Qt GUI 스레드 블로킹을 방지하기 위해 전용 QThread에서 캡처·OCR·번역을 실행하는 워커."""

    step_completed = pyqtSignal(object)
    error_occurred = pyqtSignal(str)

    def __init__(
        self,
        engine: MultiROICaptureEngine,
        *,
        interval_ms: int = 120,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._engine = engine
        self._lock = threading.Lock()
        self._interval_ms: int = max(30, int(interval_ms))
        self._rois: list[ROIConfig] = []
        self._language_mode: LanguageMode = "auto"
        self._merge_multiline: bool = True
        self._paused: bool = False
        self._running: bool = False
        self._timer: QTimer | None = None

    def set_snapshot(
        self,
        *,
        rois: list[ROIConfig] | None = None,
        language_mode: LanguageMode | None = None,
        merge_multiline: bool | None = None,
    ) -> None:
        """캡처 사이클에서 참조할 ROI·언어·병합 스냅샷을 스레드 안전하게 갱신한다."""
        with self._lock:
            if rois is not None:
                self._rois = [ROIConfig.from_dict(roi.to_dict()) for roi in rois]
            if language_mode is not None:
                self._language_mode = language_mode
            if merge_multiline is not None:
                self._merge_multiline = bool(merge_multiline)

    def update_capture_config(self, config: CaptureConfig) -> None:
        """캡처 주기 및 감도 설정을 워커와 엔진에 즉시 반영한다."""
        copied = CaptureConfig.from_dict(config.to_dict())
        with self._lock:
            self._interval_ms = max(30, int(copied.interval_ms))
            self._engine._config = copied
        if self._timer is not None and QThread.currentThread() == self.thread():
            self._timer.setInterval(self._interval_ms)

    def set_paused(self, paused: bool) -> None:
        """일시정지 상태에 따라 캡처 사이클 실행 여부를 전환한다."""
        with self._lock:
            self._paused = bool(paused)

    def reset_engine(self) -> None:
        """해시 캐시, 안정화 카운터 및 잔상 상태를 초기화한다."""
        with self._lock:
            self._engine.reset()

    def run_once(self) -> CaptureStepResult | None:
        """단일 캡처·OCR·번역 사이클을 동기 실행하고 결과를 반환한다."""
        with self._lock:
            if self._paused or not self._rois:
                return None
            rois_copy = list(self._rois)
            lang_hint = self._language_mode
            merge_multiline = self._merge_multiline
            return self._engine.process_cycle(
                rois_copy,
                language_hint=lang_hint,
                merge_multiline=merge_multiline,
            )

    @pyqtSlot()
    def start_loop(self) -> None:
        """워커 스레드 내부 이벤트 루프에서 주기적 캡처 타이머를 시작한다."""
        if self._timer is None:
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._on_timeout)
        self._running = True
        self._timer.setInterval(self._interval_ms)
        if not self._timer.isActive():
            self._timer.start()

    @pyqtSlot()
    def stop_loop(self) -> None:
        """워커 스레드 내부에서 타이머·백엔드를 정리하고 스레드 이벤트 루프를 종료한다."""
        self._running = False
        if self._timer is not None:
            self._timer.stop()
            self._timer.deleteLater()
            self._timer = None
        backend = getattr(self._engine, "_backend", None)
        close_fn = getattr(backend, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass
        thread = QThread.currentThread()
        app = QCoreApplication.instance()
        if thread is not None and (app is None or thread is not app.thread()):
            thread.quit()

    @pyqtSlot(int)
    def apply_interval(self, interval_ms: int) -> None:
        """워커 스레드에서 타이머 주기를 안전하게 변경한다."""
        safe_ms = max(30, int(interval_ms))
        with self._lock:
            self._interval_ms = safe_ms
        if self._timer is not None:
            self._timer.setInterval(safe_ms)

    @pyqtSlot()
    def _on_timeout(self) -> None:
        if not self._running:
            return
        try:
            result = self.run_once()
        except Exception as exc:
            self.error_occurred.emit(f"캡처 파이프라인 오류: {exc}")
            return
        if result is not None:
            self.step_completed.emit(result)


class VyxLensController(QObject):
    """VyxLens 코어 엔진, 전역 입력, 심플/상세 UI 및 오버레이를 통합 조율하는 컨트롤러."""

    _stop_worker_requested = pyqtSignal()
    _worker_interval_requested = pyqtSignal(int)

    def __init__(
        self,
        config_store: ConfigStore | None = None,
        *,
        dictionary_manager: DictionaryManager | None = None,
        ocr_engine: OCREngine | None = None,
        capture_backend: CaptureBackend | None = None,
        translator_backend: TranslatorBackend | None = None,
        emeet_listener: EMeetGlobalListener | None = None,
        single_instance_guard: SingleInstanceGuard | None = None,
        media_key_sender: Callable[[int], bool] | None = None,
        conflict_detector: Callable[[], list[str]] | None = None,
        use_audio_mute_guard: bool = False,
        mute_guard: AudioMuteGuard | None = None,
        enable_win32_hooks: bool = True,
        start_capture: bool = True,
        auto_start: bool = True,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.store: ConfigStore = config_store if config_store is not None else ConfigStore()
        self.dictionary: DictionaryManager = (
            dictionary_manager
            if dictionary_manager is not None
            else DictionaryManager(self.store.dictionary_path)
        )
        self._media_key_sender = media_key_sender
        self._conflict_detector = (
            conflict_detector if conflict_detector is not None else detect_emeet_conflicts
        )
        self._enable_win32_hooks = bool(enable_win32_hooks)
        self._start_capture = bool(start_capture)
        self._started: bool = False
        self._is_shutdown: bool = False
        self._run_state: RunState = "running"
        self._last_raw_text: str = ""
        self._last_translated_text: str = ""
        self._last_context_text: str = ""
        self._last_translation_error: str = ""

        cfg = self.store.config
        self.pipeline = TranslationPipeline(
            self.dictionary,
            backend=translator_backend,
            language_mode=cfg.translation.language_mode,
            target_language=cfg.translation.target_language,
            use_dictionary=cfg.translation.use_dictionary and self.dictionary.is_enabled(),
            max_history=cfg.translation.max_history,
        )

        self.ocr_engine: OCREngine = ocr_engine if ocr_engine is not None else WinRTOCREngine()
        self.capture_backend: CaptureBackend = (
            capture_backend if capture_backend is not None else MSSCaptureBackend()
        )
        self.capture_engine = MultiROICaptureEngine(
            config=CaptureConfig.from_dict(cfg.capture.to_dict()),
            ocr_engine=self.ocr_engine,
            backend=self.capture_backend,
            translator=self._translate_for_capture,
        )

        # 워커 스레드 구성 (QObject -> QThread 이동으로 GUI 스레드 블로킹 차단)
        self.worker_thread = QThread(self)
        self.worker_thread.setObjectName("VyxLensCaptureThread")
        self.capture_worker = CaptureWorker(
            self.capture_engine,
            interval_ms=cfg.capture.interval_ms,
        )
        self.capture_worker.moveToThread(self.worker_thread)

        # 전역 입력 및 단일 인스턴스 가드 구성
        self.emeet_listener: EMeetGlobalListener = (
            emeet_listener
            if emeet_listener is not None
            else EMeetGlobalListener(
                hotkey=cfg.emeet_hotkey,
                suppress_mute_conflict=cfg.emeet_suppress_mute_conflict,
                debounce_ms=DEFAULT_DEBOUNCE_MS,
                enable_win32_hooks=enable_win32_hooks,
                use_audio_mute_guard=use_audio_mute_guard,
                mute_guard=mute_guard,
                parent=self,
            )
        )
        self.single_instance_guard: SingleInstanceGuard | None = single_instance_guard

        # UI 창 및 오버레이 구성 (포커스 강탈 방지를 위해 오버레이에 WA_ShowWithoutActivating 적용)
        self.simple_window = SimpleControlWindow()
        self.settings_window = SettingsWindow(self.store, self.dictionary)
        self.inplace_overlay = InplaceOverlayWindow()
        self.subtitle_bar = SubtitleBarWindow()
        self.inplace_overlay.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.subtitle_bar.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.roi_setup_manager = ROISetupOverlayManager(self)
        self.dict_editor_dialog = DictionaryEditorDialog(self.dictionary)

        self._app_icon = load_app_icon()
        if not self._app_icon.isNull():
            for win in (
                self.simple_window,
                self.settings_window,
                self.inplace_overlay,
                self.subtitle_bar,
                self.dict_editor_dialog,
            ):
                win.setWindowIcon(self._app_icon)

        self.simple_window.installEventFilter(self)

        self._wire_signals()
        self._restore_initial_state()

        if auto_start:
            self.start()

    def _wire_signals(self) -> None:
        """컨트롤러·워커·전역 입력·UI 창 간 시그널을 연결한다."""
        # 워커 스레드 라이프사이클 및 결과 수신
        self.worker_thread.started.connect(self.capture_worker.start_loop)
        self.worker_thread.finished.connect(self.capture_worker.deleteLater)
        self._stop_worker_requested.connect(
            self.capture_worker.stop_loop,
            Qt.ConnectionType.QueuedConnection,
        )
        self._worker_interval_requested.connect(
            self.capture_worker.apply_interval,
            Qt.ConnectionType.QueuedConnection,
        )
        self.capture_worker.step_completed.connect(self.handle_capture_result)
        self.capture_worker.error_occurred.connect(self._on_worker_error)

        # 심플 컨트롤 창
        self.simple_window.pause_toggled.connect(self.set_paused)
        self.simple_window.stop_toggled.connect(self.set_stopped)
        self.simple_window.output_mode_changed.connect(self._on_output_mode_changed)
        self.simple_window.language_mode_changed.connect(self._on_language_mode_changed)
        self.simple_window.profile_selected.connect(self._on_profile_selected)
        self.simple_window.roi_setup_toggled.connect(self._on_roi_setup_toggled)
        self.simple_window.overlay_move_toggled.connect(self._on_overlay_move_toggled)
        self.simple_window.open_settings_requested.connect(self.open_settings)
        self.simple_window.position_changed.connect(self._on_simple_position_changed)

        # 상세 설정 창 및 사전 편집기
        self.settings_window.rois_changed.connect(self._on_settings_rois_changed)
        self.settings_window.roi_preview_toggled.connect(self._on_roi_setup_toggled)
        self.settings_window.typography_changed.connect(self._on_typography_changed)
        self.settings_window.capture_changed.connect(self._on_capture_changed)
        self.settings_window.emeet_settings_changed.connect(self._on_emeet_settings_changed)
        self.settings_window.dictionary_changed.connect(self._on_settings_dictionary_changed)
        self.settings_window.profile_changed.connect(self._on_settings_profile_changed)
        self.dict_editor_dialog.dictionary_changed.connect(self._on_dialog_dictionary_changed)

        # 다중 ROI 세팅 오버레이 드래그/리사이즈 저장
        self.roi_setup_manager.roi_geometry_changed.connect(self._on_roi_geometry_changed)

        # 인플레이스 오버레이 & 분리형 자막 바 공통 인터랙션
        for subtitle_win in (self.inplace_overlay, self.subtitle_bar):
            subtitle_win.history_prev_requested.connect(self._on_history_prev)
            subtitle_win.history_next_requested.connect(self._on_history_next)
            subtitle_win.quick_add_dict_requested.connect(self._on_quick_add_dict_requested)
            subtitle_win.edit_dict_requested.connect(self._on_edit_dict_requested)

        self.inplace_overlay.position_changed.connect(self._on_overlay_position_changed)
        self.inplace_overlay.geometry_changed.connect(self._on_overlay_geometry_changed)
        self.subtitle_bar.position_changed.connect(self._on_bar_position_changed)
        self.subtitle_bar.geometry_changed.connect(self._on_bar_geometry_changed)

        # eMeet 노브 푸시 전역 입력
        self.emeet_listener.knob_pushed.connect(self._on_emeet_knob_pushed)
        self.emeet_listener.error_occurred.connect(self._on_worker_error)

        # 단일 인스턴스 활성화 신호
        if self.single_instance_guard is not None:
            self.single_instance_guard.activate_requested.connect(self.activate_main_window)

    def _restore_initial_state(self) -> None:
        """저장된 `ConfigStore` 상태를 모든 UI와 파이프라인에 복원한다."""
        cfg = self.store.config
        self.simple_window.set_profiles(self.store.list_profiles(), cfg.active_profile)
        self.simple_window.set_language_mode(cfg.translation.language_mode)
        self.simple_window.set_output_mode(cfg.output_mode)
        self.simple_window.set_run_state(self._run_state)

        self._apply_typography(cfg.typography)
        self._restore_window_positions()
        self._apply_overlay_run_state()
        self.settings_window.sync_from_store()
        self._sync_worker_snapshot()

    def _apply_overlay_run_state(self) -> None:
        """현재 `run_state`와 3상태 투명도를 인플레이스 오버레이·자막 바에 동시 반영한다."""
        cap = self.store.config.capture
        self.inplace_overlay.set_run_state(
            self._run_state,
            active_alpha=cap.active_overlay_alpha,
            paused_alpha=cap.paused_overlay_alpha,
            stopped_alpha=cap.stopped_overlay_alpha,
        )
        self.subtitle_bar.set_run_state(
            self._run_state,
            active_alpha=cap.active_overlay_alpha,
            paused_alpha=cap.paused_overlay_alpha,
            stopped_alpha=cap.stopped_overlay_alpha,
        )

    def _restore_window_positions(self) -> None:
        """저장된 창 좌표·크기(또는 기본 ROI 위치)를 가상 화면 경계 내로 보정해 복원한다."""
        cfg = self.store.config
        if cfg.simple_pos is not None:
            sx, sy = _clamp_window_pos(
                cfg.simple_pos[0],
                cfg.simple_pos[1],
                self.simple_window.width(),
                self.simple_window.height(),
            )
            self.simple_window.move(sx, sy)

        _, _, v_width, v_height = get_virtual_screen_bounds()

        ov_min_w = max(1, self.inplace_overlay.minimumWidth())
        ov_min_h = max(1, self.inplace_overlay.minimumHeight())
        ov_w, ov_h = (
            cfg.overlay_size
            if cfg.overlay_size is not None
            else (self.inplace_overlay.width(), self.inplace_overlay.height())
        )
        ov_w = min(max(ov_min_w, int(ov_w)), max(ov_min_w, v_width))
        ov_h = min(max(ov_min_h, int(ov_h)), max(ov_min_h, v_height))

        if cfg.overlay_pos is not None:
            ox, oy = _clamp_window_pos(cfg.overlay_pos[0], cfg.overlay_pos[1], ov_w, ov_h)
            self.inplace_overlay.setGeometry(ox, oy, ov_w, ov_h)
        else:
            primary_roi = self._primary_enabled_roi()
            if primary_roi is not None:
                self.inplace_overlay.anchor_to_roi(primary_roi)
            if cfg.overlay_size is not None:
                self.inplace_overlay.resize(ov_w, ov_h)

        bar_min_w = max(1, self.subtitle_bar.minimumWidth())
        bar_min_h = max(1, self.subtitle_bar.minimumHeight())
        bar_w, bar_h = (
            cfg.bar_size
            if cfg.bar_size is not None
            else (self.subtitle_bar.width(), self.subtitle_bar.height())
        )
        bar_w = min(max(bar_min_w, int(bar_w)), max(bar_min_w, v_width))
        bar_h = min(max(bar_min_h, int(bar_h)), max(bar_min_h, v_height))

        if cfg.bar_pos is not None:
            bx, by = _clamp_window_pos(cfg.bar_pos[0], cfg.bar_pos[1], bar_w, bar_h)
            self.subtitle_bar.setGeometry(bx, by, bar_w, bar_h)
        elif cfg.bar_size is not None:
            self.subtitle_bar.resize(bar_w, bar_h)

    def _primary_enabled_roi(self) -> ROIConfig | None:
        enabled = sorted(
            (roi for roi in self.store.config.rois if roi.enabled),
            key=lambda item: item.priority,
        )
        return enabled[0] if enabled else None

    def _sync_worker_snapshot(self) -> None:
        cfg = self.store.config
        self.capture_worker.set_snapshot(
            rois=cfg.rois,
            language_mode=cfg.translation.language_mode,
            merge_multiline=cfg.typography.merge_multiline,
        )

    def _apply_typography(self, typography: TypographyConfig) -> None:
        """인플레이스 오버레이와 분리형 자막 바에 폰트·크기·자간(폴백 포함)을 동시 반영한다."""
        self.inplace_overlay.apply_typography(typography)
        self.subtitle_bar.apply_typography(typography)

    def _translate_for_capture(self, raw_text: str, ocr_language: str) -> str:
        """캡처 워커 스레드에서 호출되는 사전 우선 + 로컬 번역 콜백."""
        del ocr_language
        try:
            translated, _detected = self.pipeline.translate(raw_text)
            self._last_translation_error = ""
            return translated
        except TranslationUnavailableError as exc:
            self._last_translation_error = str(exc)
            return raw_text
        except Exception as exc:
            self._last_translation_error = f"번역 오류: {exc}"
            return raw_text

    def start(self) -> None:
        """심플 컨트롤 창을 표시하고 전역 리스너 및 백그라운드 캡처 워커를 시작한다."""
        if self._started or self._is_shutdown:
            return
        self._started = True

        self.simple_window.show()
        self._sync_output_windows_visibility()

        if self.store.config.emeet_enabled:
            if not self.emeet_listener.is_running:
                self.emeet_listener.start()
            if self._enable_win32_hooks:
                conflicts = self._conflict_detector()
                if conflicts:
                    joined = ", ".join(conflicts)
                    self.simple_window.set_status_message(
                        f"감지된 충돌 가능 앱({joined}): 노브 입력·음소거가 중복 동작할 수 있습니다.",
                        is_error=False,
                    )

        if self._start_capture and not self.worker_thread.isRunning():
            self.worker_thread.start()

    def shutdown(self) -> None:
        """모든 워커 스레드, 전역 입력 리스너 및 창 자원을 안전하게 정리한다."""
        if self._is_shutdown:
            return
        self._is_shutdown = True
        self._started = False

        self.capture_worker.set_paused(True)
        if self.worker_thread.isRunning():
            # stop_loop()이 워커 스레드 내부에서 타이머를 정지·삭제한 뒤 thread.quit()를 호출한다.
            self._stop_worker_requested.emit()
            if not self.worker_thread.wait(2000):
                self.worker_thread.quit()
                self.worker_thread.wait(500)
        else:
            try:
                self.capture_worker.deleteLater()
            except RuntimeError:
                pass

        self.emeet_listener.stop()
        self.roi_setup_manager.hide_all()

        # 창 닫힘/GC 순서에 따른 이벤트 필터 크래시를 막기 위해 먼저 필터와 애니메이션을 해제
        simple = getattr(self, "simple_window", None)
        if simple is not None:
            try:
                simple.removeEventFilter(self)
                simple.status_dot.set_running(False)
            except RuntimeError:
                pass

        settings = getattr(self, "settings_window", None)
        if settings is not None:
            try:
                settings.sidebar_dot.set_running(False)
            except RuntimeError:
                pass

        for win in (
            self.inplace_overlay,
            self.subtitle_bar,
            self.dict_editor_dialog,
            self.settings_window,
            self.simple_window,
        ):
            try:
                win.hide()
                win.close()
                win.deleteLater()
            except RuntimeError:
                pass

        if self.single_instance_guard is not None:
            self.single_instance_guard.release()

    def eventFilter(self, watched: object, event: QEvent) -> bool:
        """심플 컨트롤 창 종료 시 전체 앱 리소스를 함께 정리한다."""
        try:
            simple = getattr(self, "simple_window", None)
            if (
                simple is not None
                and watched is simple
                and event.type() == QEvent.Type.Close
                and not getattr(self, "_is_shutdown", True)
            ):
                self.shutdown()
            return super().eventFilter(watched, event)
        except (RuntimeError, AttributeError):
            return False

    @pyqtSlot()
    def activate_main_window(self) -> None:
        """중복 실행 시도 시 기존 심플 컨트롤 창을 최상단으로 복원한다."""
        if self.simple_window.isMinimized():
            self.simple_window.showNormal()
        else:
            self.simple_window.show()
        self.simple_window.raise_()
        self.simple_window.activateWindow()

    @pyqtSlot()
    def open_settings(self) -> None:
        """상세 설정 창을 최신 상태로 동기화해 독립 윈도우로 연다."""
        self.settings_window.sync_from_store()
        self.settings_window.show()
        self.settings_window.raise_()
        self.settings_window.activateWindow()

    def _active_subtitle_window(self) -> InplaceOverlayWindow | SubtitleBarWindow:
        return (
            self.subtitle_bar
            if self.store.config.output_mode == "bar"
            else self.inplace_overlay
        )

    def _previous_history_context(self) -> str:
        """현재 커서 기준 직전 히스토리 번역문을 분리형 자막 바 문맥으로 반환한다."""
        entries = self.pipeline.history.get_all()
        if len(entries) < 2:
            return ""
        cursor = getattr(self.pipeline.history, "_cursor", len(entries) - 1)
        if 0 < cursor < len(entries):
            return entries[cursor - 1].translated_text
        return ""

    @property
    def run_state(self) -> RunState:
        """현재 3상태 실행 모드(`running` / `paused` / `stopped`)를 반환한다."""
        return self._run_state

    @property
    def _paused(self) -> bool:
        return self._run_state == "paused"

    def _render_subtitle(
        self,
        translated_text: str,
        raw_text: str,
        context_text: str,
    ) -> None:
        self._last_translated_text = translated_text
        self._last_raw_text = raw_text
        self._last_context_text = context_text
        active = self._active_subtitle_window()
        active.set_subtitle(translated_text, raw_text=raw_text, context_text=context_text)
        if self._run_state in ("paused", "stopped") and not active.isVisible():
            active.show()

    def _sync_output_windows_visibility(self) -> None:
        """현재 출력 모드(`overlay` / `bar`)와 3상태 실행 모드에 맞춰 자막 창 가시성을 맞춘다."""
        mode = self.store.config.output_mode
        if mode == "bar":
            self.inplace_overlay.hide()
            self.subtitle_bar.set_subtitle(
                self._last_translated_text,
                raw_text=self._last_raw_text,
                context_text=self._last_context_text,
            )
            self.subtitle_bar.show()
        else:
            self.subtitle_bar.hide()
            self.inplace_overlay.set_subtitle(
                self._last_translated_text,
                raw_text=self._last_raw_text,
                context_text=self._last_context_text,
            )
            if (
                self._run_state in ("paused", "stopped")
                or self.inplace_overlay.move_mode
                or bool(self._last_translated_text)
            ):
                self.inplace_overlay.show()
            else:
                self.inplace_overlay.hide()

    @pyqtSlot(object)
    def handle_capture_result(self, result: CaptureStepResult) -> None:
        """백그라운드 캡처 사이클 결과를 활성 자막 창과 심플 상태 표시에 반영한다."""
        if self._run_state != "running":
            return
        status = result.status
        if status == "translated_ready":
            if self._last_translation_error:
                self.simple_window.set_status_message(self._last_translation_error, is_error=True)
            else:
                self.simple_window.set_status_message("")

            # 저장된 수동 위치가 없으면 방금 매칭된 ROI 위치에 인플레이스 오버레이를 정렬
            if (
                self.store.config.output_mode == "overlay"
                and self.store.config.overlay_pos is None
                and not self.inplace_overlay.move_mode
                and result.roi_id
            ):
                matched = next(
                    (roi for roi in self.store.config.rois if roi.id == result.roi_id),
                    None,
                )
                if matched is not None:
                    self.inplace_overlay.anchor_to_roi(matched)

            context = self._previous_history_context()
            self._render_subtitle(result.translated_text, result.raw_text, context)
            return

        if status == "afterimage":
            self.simple_window.set_status_message("")
            context = self._previous_history_context()
            self._render_subtitle(result.translated_text, result.raw_text, context)
            return

        if status == "drm_blocked":
            self.simple_window.set_status_message(
                result.message or DRM_BLOCKED_MESSAGE,
                is_error=True,
            )
            self._last_translated_text = ""
            self._last_raw_text = ""
            self._last_context_text = ""
            self._active_subtitle_window().clear_subtitle()
            return

        if status == "no_hit":
            self.simple_window.set_status_message("")
            self._last_translated_text = ""
            self._last_raw_text = ""
            self._last_context_text = ""
            self._active_subtitle_window().clear_subtitle()

    @pyqtSlot(str)
    def _on_worker_error(self, message: str) -> None:
        self.simple_window.set_status_message(message, is_error=True)

    def set_run_state(self, state: RunState) -> None:
        """3상태(`running`/`paused`/`stopped`)를 심플 창·캡처 워커·자막 오버레이에 동기화한다."""
        normalized: RunState = (
            state if state in ("running", "paused", "stopped") else "running"  # type: ignore[assignment]
        )
        self._run_state = normalized

        if normalized == "running":
            self.capture_worker.set_paused(False)
        elif normalized == "paused":
            self.capture_worker.set_paused(True)
            if not self._last_translated_text:
                current_entry = self.pipeline.history.current()
                if current_entry is not None:
                    self._last_translated_text = current_entry.translated_text
                    self._last_raw_text = current_entry.raw_text
                    self._last_context_text = self._previous_history_context()
        else:
            self.capture_worker.set_paused(True)
            self.capture_worker.reset_engine()

        self.simple_window.set_run_state(normalized)
        self._apply_overlay_run_state()
        self._sync_output_windows_visibility()

    @pyqtSlot(bool)
    def set_paused(self, paused: bool) -> None:
        """실행/일시정지 상태를 심플 창·캡처 워커·자막 오버레이에 동기화한다."""
        self.set_run_state("paused" if paused else "running")

    @pyqtSlot(bool)
    def set_stopped(self, stopped: bool) -> None:
        """중지(배치 대기) 또는 시작 상태를 심플 창·캡처 워커·자막 오버레이에 동기화한다."""
        self.set_run_state("stopped" if stopped else "running")

    @pyqtSlot(str)
    def _on_emeet_knob_pushed(self, source: str) -> None:
        """eMeet 노브 푸시 시 활성 창 포커스 변경 없이 미디어 키 전송 + 실행/일시정지 토글."""
        del source
        if not self.store.config.emeet_enabled or self._run_state == "stopped":
            return
        send_media_play_pause(sender_fn=self._media_key_sender)
        self.set_run_state("running" if self._run_state == "paused" else "paused")

    @pyqtSlot(str)
    def _on_output_mode_changed(self, mode: str) -> None:
        normalized: OutputMode = "bar" if mode == "bar" else "overlay"
        self.store.set_output_mode(normalized)
        self.simple_window.set_output_mode(normalized)
        self._sync_output_windows_visibility()

    @pyqtSlot(str)
    def _on_language_mode_changed(self, mode: str) -> None:
        normalized: LanguageMode = mode if mode in ("auto", "ja", "en") else "auto"  # type: ignore[assignment]
        updated = replace(self.store.config.translation, language_mode=normalized)
        self.store.update_translation(updated)
        self.pipeline.set_language_mode(normalized)
        self._sync_worker_snapshot()

    @pyqtSlot(str)
    def _on_profile_selected(self, name: str) -> None:
        if not name:
            return
        self.store.switch_profile(name)
        self._apply_full_config_from_store()

    @pyqtSlot(str)
    def _on_settings_profile_changed(self, name: str) -> None:
        del name
        self._apply_full_config_from_store()

    def _apply_full_config_from_store(self) -> None:
        """프로필 전환·삭제 폴백 후 전체 설정을 런타임 엔진과 UI에 일괄 재반영한다."""
        cfg = self.store.config
        self.simple_window.set_profiles(self.store.list_profiles(), cfg.active_profile)
        self.simple_window.set_language_mode(cfg.translation.language_mode)
        self.simple_window.set_output_mode(cfg.output_mode)

        self.pipeline.set_language_mode(cfg.translation.language_mode)
        self.pipeline.set_use_dictionary(
            cfg.translation.use_dictionary and self.dictionary.is_enabled()
        )
        self.capture_worker.update_capture_config(cfg.capture)
        self._worker_interval_requested.emit(cfg.capture.interval_ms)
        self._apply_typography(cfg.typography)
        self._apply_overlay_run_state()
        self._sync_worker_snapshot()
        self.capture_worker.reset_engine()
        self.settings_window.sync_from_store()
        self._restore_window_positions()

        if self.roi_setup_manager.is_visible():
            self._show_roi_setup_overlays()

        self._sync_output_windows_visibility()

    def _show_roi_setup_overlays(self) -> None:
        rois = self.store.config.rois
        include_disabled = bool(rois) and not any(roi.enabled for roi in rois)
        self.roi_setup_manager.show_rois(
            rois,
            alpha=self.store.config.capture.setup_overlay_alpha,
            include_disabled=include_disabled,
        )

    @pyqtSlot(bool)
    def _on_roi_setup_toggled(self, active: bool) -> None:
        show_setup = bool(active)
        self.simple_window.set_roi_setup_active(show_setup)
        self.settings_window.set_roi_preview_active(show_setup)
        if show_setup:
            if not self.store.config.rois:
                default_roi = ROIConfig(
                    id="roi-1",
                    name="ROI 1",
                    x=240,
                    y=620,
                    width=800,
                    height=120,
                    priority=1,
                    enabled=True,
                )
                self.store.update_rois([default_roi])
                self._sync_worker_snapshot()
                self.settings_window.sync_from_store()
            self._show_roi_setup_overlays()
        else:
            self.roi_setup_manager.hide_all()

    @pyqtSlot(str, int, int, int, int)
    def _on_roi_geometry_changed(
        self,
        roi_id: str,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> None:
        updated_rois: list[ROIConfig] = []
        changed = False
        for roi in self.store.config.rois:
            if roi.id == roi_id:
                updated_rois.append(replace(roi, x=x, y=y, width=width, height=height))
                changed = True
            else:
                updated_rois.append(roi)
        if not changed:
            return

        self.store.update_rois(updated_rois)
        self._sync_worker_snapshot()
        self.settings_window.sync_from_store()
        if self.store.config.overlay_pos is None:
            primary = self._primary_enabled_roi()
            if primary is not None and primary.id == roi_id:
                self.inplace_overlay.anchor_to_roi(primary)

    @pyqtSlot(list)
    def _on_settings_rois_changed(self, rois: list[ROIConfig]) -> None:
        del rois
        self._sync_worker_snapshot()
        if self.roi_setup_manager.is_visible():
            self._show_roi_setup_overlays()
        if self.store.config.overlay_pos is None:
            primary = self._primary_enabled_roi()
            if primary is not None:
                self.inplace_overlay.anchor_to_roi(primary)

    @pyqtSlot(bool)
    def _on_overlay_move_toggled(self, enabled: bool) -> None:
        self.inplace_overlay.set_move_mode(enabled)
        if self.store.config.output_mode == "overlay":
            if enabled and not self._last_translated_text:
                self.inplace_overlay.set_subtitle("자막 위치 이동 중 (드래그)", raw_text="")
            elif not enabled and not self._last_translated_text and not self._paused:
                self.inplace_overlay.clear_subtitle()
            self._sync_output_windows_visibility()

    @pyqtSlot(object)
    def _on_typography_changed(self, typography: TypographyConfig) -> None:
        self._apply_typography(typography)
        self._sync_worker_snapshot()

    @pyqtSlot(object)
    def _on_capture_changed(self, capture: CaptureConfig) -> None:
        self.capture_worker.update_capture_config(capture)
        self._worker_interval_requested.emit(capture.interval_ms)
        if self.roi_setup_manager.is_visible():
            self.roi_setup_manager.set_alpha(capture.setup_overlay_alpha)
        self._apply_overlay_run_state()

    @pyqtSlot(bool, str, bool)
    def _on_emeet_settings_changed(
        self,
        enabled: bool,
        hotkey: str,
        suppress_mute_conflict: bool,
    ) -> None:
        self.emeet_listener.set_hotkey(hotkey)
        self.emeet_listener.set_suppress_mute_conflict(suppress_mute_conflict)
        if enabled and not self.emeet_listener.is_running:
            self.emeet_listener.start()
        elif not enabled and self.emeet_listener.is_running:
            self.emeet_listener.stop()

    def _display_history_entry(self, entry: HistoryEntry) -> None:
        """히스토리 탐색으로 선택된 항목을 현재 활성 자막 창에 표시한다."""
        entries = self.pipeline.history.get_all()
        cursor = getattr(self.pipeline.history, "_cursor", -1)
        context_text = ""
        if 0 < cursor < len(entries):
            context_text = entries[cursor - 1].translated_text
        self._render_subtitle(entry.translated_text, entry.raw_text, context_text)

    @pyqtSlot()
    def _on_history_prev(self) -> None:
        entry = self.pipeline.history.step_prev()
        if entry is not None:
            self._display_history_entry(entry)

    @pyqtSlot()
    def _on_history_next(self) -> None:
        entry = self.pipeline.history.step_next()
        if entry is not None:
            self._display_history_entry(entry)

    def add_dictionary_entry(self, source: str, target: str) -> None:
        """사전 항목을 추가하고 번역 캐시·설정 테이블을 즉시 동기화한다."""
        self.dictionary.add_entry(source, target)
        self.pipeline.clear_cache()
        self.capture_worker.reset_engine()
        self.settings_window.refresh_dictionary()
        self.dict_editor_dialog.refresh()

    @pyqtSlot(str, str)
    def _on_quick_add_dict_requested(self, raw_text: str, translated_text: str) -> None:
        del translated_text
        dialog = QuickDictAddDialog(
            source_text=raw_text,
            target_text="",
            parent=self.simple_window,
        )
        if not self._app_icon.isNull():
            dialog.setWindowIcon(self._app_icon)
        if dialog.exec() == QuickDictAddDialog.DialogCode.Accepted:
            source, target = dialog.get_entry()
            if source:
                self.add_dictionary_entry(source, target)

    @pyqtSlot()
    def _on_edit_dict_requested(self) -> None:
        self.dict_editor_dialog.refresh()
        self.dict_editor_dialog.show()
        self.dict_editor_dialog.raise_()
        self.dict_editor_dialog.activateWindow()

    @pyqtSlot()
    def _on_dialog_dictionary_changed(self) -> None:
        self.pipeline.set_use_dictionary(
            self.store.config.translation.use_dictionary and self.dictionary.is_enabled()
        )
        self.pipeline.clear_cache()
        self.capture_worker.reset_engine()
        self.settings_window.refresh_dictionary()

    @pyqtSlot()
    def _on_settings_dictionary_changed(self) -> None:
        self.pipeline.set_use_dictionary(
            self.store.config.translation.use_dictionary and self.dictionary.is_enabled()
        )
        self.pipeline.clear_cache()
        self.capture_worker.reset_engine()
        self.dict_editor_dialog.refresh()

    @pyqtSlot(int, int)
    def _on_simple_position_changed(self, x: int, y: int) -> None:
        self.store.update_config(simple_pos=(x, y))

    @pyqtSlot(int, int)
    def _on_overlay_position_changed(self, x: int, y: int) -> None:
        w = self.inplace_overlay.width()
        h = self.inplace_overlay.height()
        if (
            self.store.config.overlay_pos == (x, y)
            and self.store.config.overlay_size == (w, h)
        ):
            return
        self.store.update_overlay_geometry(x, y, w, h)

    @pyqtSlot(int, int, int, int)
    def _on_overlay_geometry_changed(self, x: int, y: int, width: int, height: int) -> None:
        if (
            self.store.config.overlay_pos == (x, y)
            and self.store.config.overlay_size == (width, height)
        ):
            return
        self.store.update_overlay_geometry(x, y, width, height)

    @pyqtSlot(int, int)
    def _on_bar_position_changed(self, x: int, y: int) -> None:
        w = self.subtitle_bar.width()
        h = self.subtitle_bar.height()
        if (
            self.store.config.bar_pos == (x, y)
            and self.store.config.bar_size == (w, h)
        ):
            return
        self.store.update_bar_geometry(x, y, w, h)

    @pyqtSlot(int, int, int, int)
    def _on_bar_geometry_changed(self, x: int, y: int, width: int, height: int) -> None:
        if (
            self.store.config.bar_pos == (x, y)
            and self.store.config.bar_size == (width, height)
        ):
            return
        self.store.update_bar_geometry(x, y, width, height)
