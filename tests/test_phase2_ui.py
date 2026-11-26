"""VyxLens Phase 2 Darkroom UI, 오버레이, 전역 입력 훅 및 통합 실행 검증 테스트."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterator

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent
from PyQt6.QtWidgets import QApplication

from vyxlens.app import VyxLensController
from vyxlens.config_store import (
    DEFAULT_PROFILE_NAME,
    DEFAULT_SYSTEM_FONT_FAMILY,
    ConfigStore,
    get_app_base_dir,
    get_resource_path,
)
from vyxlens.dictionary import DictionaryManager
from vyxlens.global_input import (
    CONSUMER_USAGE_MUTE,
    DEFAULT_DEBOUNCE_MS,
    VK_MEDIA_PLAY_PAUSE,
    VK_VOLUME_MUTE,
    AudioMuteGuard,
    EMeetGlobalListener,
    _RID_DEVICE_INFO,
    detect_emeet_conflicts,
    parse_consumer_hid_reports,
    send_media_play_pause,
)
from vyxlens.models import (
    CaptureConfig,
    CaptureStepResult,
    HistoryEntry,
    OCRResult,
    ROIConfig,
    TypographyConfig,
)
from vyxlens.single_instance import SingleInstanceGuard
import vyxlens.theme as theme_mod
from vyxlens.theme import ROI_SETUP_ALPHA_MIN, build_qss, load_app_icon
from vyxlens.ui_overlays import (
    InplaceOverlayWindow,
    QuickDictAddDialog,
    ROISetupBoxWindow,
    ROISetupOverlayManager,
    SubtitleBarWindow,
)
from vyxlens.ui_settings import DictionaryEditorDialog, SettingsWindow
from vyxlens.ui_simple import SimpleControlWindow
from vyxlens.ui_widgets import EmberCoreDot, WarmRimCard


# ---------------------------------------------------------------------------
# 오프스크린 QApplication 및 테스트용 더미 백엔드
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["vyxlens-test"])
    app.setStyleSheet(build_qss())
    yield app
    app.processEvents()


class _DummyCaptureBackend:
    def virtual_bounds(self) -> tuple[int, int, int, int]:
        return (0, 0, 1920, 1080)

    def grab_roi(self, roi: ROIConfig) -> np.ndarray:
        return np.full((max(4, roi.height), max(4, roi.width), 3), 32, dtype=np.uint8)


class _DummyOCREngine:
    def recognize(
        self,
        image_rgb: np.ndarray,
        language_hint: str = "auto",
        merge_multiline: bool = True,
    ) -> OCRResult:
        del image_rgb, language_hint, merge_multiline
        return OCRResult(text="", lines=[], language="", confidence=0.0)


class _DummyTranslatorBackend:
    def is_available(self, source_lang: str, target_lang: str = "ko") -> bool:
        return True

    def translate(self, text: str, source_lang: str, target_lang: str = "ko") -> str:
        return f"번역:{text}"


class _FakeClock:
    def __init__(self, initial: float = 10.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance_ms(self, ms: float) -> None:
        self.now += ms / 1000.0


def _make_controller(
    tmp_path: Path,
    *,
    media_sender: list[int] | None = None,
    clock: _FakeClock | None = None,
) -> VyxLensController:
    store = ConfigStore(base_dir=tmp_path)
    dict_mgr = DictionaryManager(store.dictionary_path)
    listener = EMeetGlobalListener(
        enable_win32_hooks=False,
        time_fn=clock if clock is not None else _FakeClock(),
    )
    sent_keys = media_sender if media_sender is not None else []
    controller = VyxLensController(
        store,
        dictionary_manager=dict_mgr,
        ocr_engine=_DummyOCREngine(),
        capture_backend=_DummyCaptureBackend(),
        translator_backend=_DummyTranslatorBackend(),
        emeet_listener=listener,
        media_key_sender=lambda vk: (sent_keys.append(vk), True)[1],
        enable_win32_hooks=False,
        start_capture=False,
        auto_start=True,
    )
    return controller


# ---------------------------------------------------------------------------
# 1. Darkroom Filament v1.1 정적 준수 및 QPainter 공용 위젯 검증
# ---------------------------------------------------------------------------


def test_darkroom_static_rules_and_custom_widgets(qapp: QApplication, monkeypatch: pytest.MonkeyPatch) -> None:
    del qapp
    project_root = Path("c:/Projects/VyxLens")
    py_files = sorted((project_root / "vyxlens").glob("*.py")) + [project_root / "main.py"]
    forbidden_hex = re.compile(r"#(?:000000|ffffff)\b", re.IGNORECASE)

    for path in py_files:
        text = path.read_text(encoding="utf-8")
        assert not forbidden_hex.search(text), f"순흑/순백 금지 위반: {path}"
        assert "QGraphicsDropShadowEffect" not in text, f"DropShadow 금지 위반: {path}"
        if path.name != "main.py":
            assert "setStyleSheet(" not in text, f"인라인 QSS 금지 위반: {path}"

    # EmberCoreDot: 실행 중 + MOTION_ENABLED=True 일 때만 호흡, 일시정지/모션 비활성 시 정적
    dot = EmberCoreDot(tone="orange", running=True, size=16)
    assert dot.is_breathing is True
    dot.set_running(False)
    assert dot.is_breathing is False
    dot.set_running(True)
    assert dot.is_breathing is True
    dot.set_load(0.20)
    assert dot.tone == "gold"
    dot.set_load(0.55)
    assert dot.tone == "orange"
    dot.set_load(0.85)
    assert dot.tone == "red"

    monkeypatch.setattr(theme_mod, "MOTION_ENABLED", False)
    dot.sync_motion()
    assert dot.is_breathing is False

    # WarmRimCard: warm_rim 옵션 및 커서 X 클램프 동작
    card = WarmRimCard(warm_rim=True, floating=True)
    card.resize(300, 120)
    assert card.warm_rim is True
    move_ev = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(0.0, 10.0),
        QPointF(0.0, 10.0),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    card.mouseMoveEvent(move_ev)
    assert card._rim_center == theme_mod.RIM_CLAMP_MIN
    card.leaveEvent(QEvent(QEvent.Type.Leave))
    assert card._rim_center == pytest.approx(0.50)

    dot.close()
    card.close()


# ---------------------------------------------------------------------------
# 2. SimpleControlWindow 상태 표시 · 프로필 · 출력 모드 · ROI 설정 · 설정 열기
# ---------------------------------------------------------------------------


def test_simple_control_window_controls_and_controller_wiring(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    controller = _make_controller(tmp_path)
    try:
        simple = controller.simple_window
        controller.store.save_profile("NetflixJP", set_active=False)
        simple.set_profiles(controller.store.list_profiles(), DEFAULT_PROFILE_NAME)

        assert simple.active_profile() == DEFAULT_PROFILE_NAME
        assert simple.profile_name_label.text() == DEFAULT_PROFILE_NAME
        assert simple.status_badge.text() == "실행 중"
        assert simple.language_mode() == "auto"

        # 프로필 드롭다운 전환
        idx_jp = simple.profile_combo.findData("NetflixJP")
        assert idx_jp >= 0
        simple.profile_combo.setCurrentIndex(idx_jp)
        assert controller.store.config.active_profile == "NetflixJP"

        # 출력 모드 전환: overlay <-> bar
        assert simple.output_mode() == "overlay"
        simple.output_mode_button.click()
        assert simple.output_mode() == "bar"
        assert controller.store.config.output_mode == "bar"
        assert controller.subtitle_bar.isVisible() is True
        assert controller.inplace_overlay.isVisible() is False

        simple.output_mode_button.click()
        assert simple.output_mode() == "overlay"
        assert controller.store.config.output_mode == "overlay"
        assert controller.subtitle_bar.isVisible() is False

        # ROI 설정 토글 -> >= 50% 반투명 ROI 세팅 오버레이 활성화
        simple.roi_setup_button.click()
        assert controller.roi_setup_manager.is_visible() is True
        assert len(controller.roi_setup_manager.boxes()) >= 1
        simple.roi_setup_button.click()
        assert controller.roi_setup_manager.is_visible() is False

        # 설정 버튼 -> SettingsWindow 표시
        opened: list[bool] = []
        simple.open_settings_requested.connect(lambda: opened.append(True))
        simple.settings_button.click()
        assert opened == [True]
        assert controller.settings_window.isVisible() is True
        qapp.processEvents()
    finally:
        controller.shutdown()


# ---------------------------------------------------------------------------
# 3. ROISetupOverlayManager / ROISetupBoxWindow (>=50% 반투명 & 드래그 영속성)
# ---------------------------------------------------------------------------


def test_roi_setup_overlay_alpha_badge_and_drag_persistence(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    controller = _make_controller(tmp_path)
    try:
        roi = ROIConfig(id="roi-1", name="MainSub", x=100, y=500, width=480, height=110, priority=1)
        controller.store.update_rois([roi])
        controller.simple_window.roi_setup_button.setChecked(True)

        boxes = controller.roi_setup_manager.boxes()
        assert "roi-1" in boxes
        box = boxes["roi-1"]
        assert box.setup_alpha >= ROI_SETUP_ALPHA_MIN
        assert box.badge_text == "#1 · MainSub"

        # 0.50 미만 값 전달 시에도 clamp_setup_alpha에 의해 0.50 이상으로 유지
        box.set_alpha(0.20)
        assert box.setup_alpha >= 0.50

        # 마우스 드래그 시뮬레이션 -> roi_geometry_changed -> ConfigStore 즉시 저장
        box.setGeometry(100, 500, 480, 110)
        start_local = QPointF(40.0, 40.0)
        start_global = QPointF(box.mapToGlobal(QPoint(40, 40)))
        end_global = QPointF(start_global.x() + 60.0, start_global.y() + 25.0)

        box.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                start_local,
                start_global,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        box.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                start_local,
                end_global,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        box.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                start_local,
                end_global,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        qapp.processEvents()

        saved_roi = controller.store.config.rois[0]
        assert saved_roi.x == 160
        assert saved_roi.y == 525
    finally:
        controller.shutdown()


# ---------------------------------------------------------------------------
# 4. InplaceOverlayWindow & SubtitleBarWindow (클릭 투과, <10% 일시정지, 히스토리·우클릭 사전)
# ---------------------------------------------------------------------------


def test_overlays_click_through_paused_history_and_quick_dict(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    controller = _make_controller(tmp_path)
    try:
        # 히스토리 2개 축적
        controller.pipeline.history.append(
            HistoryEntry(raw_text="First raw", translated_text="첫 번째 자막", source_language="en")
        )
        controller.pipeline.history.append(
            HistoryEntry(raw_text="Second raw", translated_text="두 번째 자막", source_language="en")
        )
        controller.handle_capture_result(
            CaptureStepResult(
                status="translated_ready",
                roi_id="roi-1",
                raw_text="Second raw",
                translated_text="두 번째 자막",
                source_language="en",
            )
        )

        overlay = controller.inplace_overlay
        # 실행 중: 클릭 투과 활성화
        assert overlay.is_paused() is False
        assert bool(overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput) is True
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is True

        # 일시정지 전환: 클릭 투과 해제, 배경 알파 0.50~0.75 (기본 0.65)
        controller.set_paused(True)
        assert overlay.is_paused() is True
        assert 0.50 <= overlay.current_overlay_alpha <= 0.75
        assert overlay.current_overlay_alpha == pytest.approx(0.65)
        assert bool(overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput) is False
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is False

        # 휠 업 -> 이전 자막, PageDown -> 다음 자막
        wheel_up = QWheelEvent(
            QPointF(20.0, 20.0),
            QPointF(20.0, 20.0),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        overlay.wheelEvent(wheel_up)
        assert overlay.translated_text == "첫 번째 자막"

        page_down = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_PageDown, Qt.KeyboardModifier.NoModifier)
        overlay.keyPressEvent(page_down)
        assert overlay.translated_text == "두 번째 자막"

        # 컨텍스트 메뉴 항목 검증 & QuickDictAddDialog 사전 추가 연동
        menu = overlay.create_context_menu()
        action_texts = [act.text() for act in menu.actions()]
        assert "[사전에 바로 추가]" in action_texts
        assert "[사전 내용 편집]" in action_texts

        quick_dlg = QuickDictAddDialog(source_text="Arasaka", target_text="아라사카")
        submitted: list[tuple[str, str]] = []
        quick_dlg.entry_submitted.connect(lambda s, t: submitted.append((s, t)))
        quick_dlg.add_button.click()
        assert submitted == [("Arasaka", "아라사카")]
        controller.add_dictionary_entry(*submitted[0])
        assert controller.dictionary.list_entries()["Arasaka"] == "아라사카"
        quick_dlg.close()

        # 분리형 자막 바 검증: 문맥 줄 + 0.50~0.75 일시정지 알파 + PageUp/Wheel 탐색
        bar = controller.subtitle_bar
        controller.simple_window.output_mode_button.click()  # -> bar 모드
        assert bar.is_paused() is True
        assert 0.50 <= bar.current_overlay_alpha <= 0.75
        assert bar.current_overlay_alpha == pytest.approx(0.65)
        assert bar.main_label.text() == "두 번째 자막"
        assert bar.context_label.text() == "첫 번째 자막"

        page_up = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_PageUp, Qt.KeyboardModifier.NoModifier)
        bar.keyPressEvent(page_up)
        assert bar.main_label.text() == "첫 번째 자막"

        wheel_down = QWheelEvent(
            QPointF(20.0, 20.0),
            QPointF(20.0, 20.0),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        bar.wheelEvent(wheel_down)
        assert bar.main_label.text() == "두 번째 자막"

        bar_menu_texts = [act.text() for act in bar.create_context_menu().actions()]
        assert "[사전에 바로 추가]" in bar_menu_texts
        assert "[사전 내용 편집]" in bar_menu_texts
        qapp.processEvents()
    finally:
        controller.shutdown()


# ---------------------------------------------------------------------------
# 5. SettingsWindow & DictionaryEditorDialog (ROI·폰트·자간·감도·사전·프로필)
# ---------------------------------------------------------------------------


def test_settings_window_and_dictionary_editor_dialog(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    store = ConfigStore(base_dir=tmp_path)
    dict_mgr = DictionaryManager(store.dictionary_path)
    settings = SettingsWindow(store, dict_mgr)
    dict_dialog = DictionaryEditorDialog(dict_mgr)
    overlay = InplaceOverlayWindow()

    try:
        # 5-1. ROI 추가, 우선순위 이동, 삭제
        r1 = settings.add_roi()
        r2 = settings.add_roi()
        assert [r.id for r in store.config.rois] == [r1.id, r2.id]
        settings.roi_list.setCurrentRow(1)
        assert settings.move_selected_roi(-1) is True
        assert [r.id for r in store.config.rois] == [r2.id, r1.id]
        assert store.config.rois[0].priority == 1
        assert settings.delete_selected_roi() is True
        assert [r.id for r in store.config.rois] == [r1.id]

        # 5-2. 커스텀 폰트 등록 및 유실 시 Malgun Gothic 폴백 + 자간(letter_spacing)
        real_ttf = Path("C:/Windows/Fonts/arial.ttf")
        if real_ttf.is_file():
            resolved = settings.add_custom_font_path(str(real_ttf))
            assert resolved
            assert store.config.typography.custom_font_path == str(real_ttf)

        missing_font = tmp_path / "deleted_font.ttf"
        fallback = settings.add_custom_font_path(str(missing_font))
        assert fallback == DEFAULT_SYSTEM_FONT_FAMILY
        assert "폴백" in settings.custom_font_path_label.text()

        settings.letter_spacing_spin.setValue(2.5)
        settings.merge_multiline_checkbox.setChecked(False)
        assert store.config.typography.letter_spacing == pytest.approx(2.5)
        assert store.config.typography.merge_multiline is False

        applied_font = overlay.apply_typography(store.config.typography)
        assert applied_font.letterSpacing() == pytest.approx(2.5)

        # 5-3. 캡처 감도 설정
        settings.interval_spin.setValue(80)
        settings.stabilize_spin.setValue(3)
        settings.afterimage_spin.setValue(2200)
        assert store.config.capture.interval_ms == 80
        assert store.config.capture.stabilize_count == 3
        assert store.config.capture.afterimage_ms == 2200

        # 5-4. DictionaryEditorDialog CRUD 및 Settings 사전 동기화
        dict_dialog.source_input.setText("Nakama")
        dict_dialog.target_input.setText("동료")
        dict_dialog.add_update_button.click()
        assert dict_mgr.list_entries()["Nakama"] == "동료"
        dict_dialog.table.selectRow(0)
        dict_dialog.delete_button.click()
        assert "Nakama" not in dict_mgr.list_entries()

        # 5-5. 프로필 저장, 내보내기, 가져오기, 활성 삭제 시 Default 안전 폴백
        assert settings.save_named_profile("DramaMode", set_active=True) == "DramaMode"
        assert store.config.active_profile == "DramaMode"
        export_path = tmp_path / "drama_export.json"
        settings.export_profile_to_path("DramaMode", export_path)
        assert export_path.is_file()
        assert settings.import_profile_from_path(export_path, name="DramaCopy") == "DramaCopy"
        assert "DramaCopy" in store.list_profiles()

        next_active = settings.delete_profile_by_name("DramaMode")
        assert next_active == DEFAULT_PROFILE_NAME
        assert store.config.active_profile == DEFAULT_PROFILE_NAME
        assert "안전 전환" in settings.profile_status_label.text()
        qapp.processEvents()
    finally:
        overlay.close()
        dict_dialog.close()
        settings.close()


# ---------------------------------------------------------------------------
# 6. SingleInstanceGuard 중복 실행 방지 & 활성화 시그널
# ---------------------------------------------------------------------------


def test_single_instance_guard_blocks_second_and_signals_activate(qapp: QApplication) -> None:
    unique_id = f"com.vyxion.vyxlens.test.guard.{os.getpid()}"
    server_name = f"vyxlens_guard_test_{os.getpid()}"
    g1 = SingleInstanceGuard(app_id=unique_id, server_name=server_name)
    g2 = SingleInstanceGuard(app_id=unique_id, server_name=server_name)

    activated: list[bool] = []
    g1.activate_requested.connect(lambda: activated.append(True))

    try:
        assert g1.acquire() is True
        assert g2.acquire() is False

        for _ in range(25):
            qapp.processEvents()
            if activated:
                break
        assert activated == [True]
    finally:
        g2.release()
        g1.release()


# ---------------------------------------------------------------------------
# 7. EMeetGlobalListener 디바운스, VK_MEDIA_PLAY_PAUSE 송출 & 포커스 비변경 토글
# ---------------------------------------------------------------------------


def test_emeet_knob_push_debounce_media_key_and_pause_toggle(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    clock = _FakeClock(initial=20.0)
    sent_keys: list[int] = []
    controller = _make_controller(tmp_path, media_sender=sent_keys, clock=clock)
    try:
        # send_media_play_pause 단위 검증
        direct_keys: list[int] = []
        assert send_media_play_pause(sender_fn=lambda vk: (direct_keys.append(vk), True)[1]) is True
        assert direct_keys == [VK_MEDIA_PLAY_PAUSE]

        assert controller.simple_window.is_paused() is False

        # 1회 노브 푸시 -> 미디어 키 전송 + VyxLens 일시정지 토글
        assert controller.emeet_listener.simulate_knob_push("emeet_hid:0x328F") is True
        assert sent_keys == [VK_MEDIA_PLAY_PAUSE]
        assert controller.simple_window.is_paused() is True
        assert controller.inplace_overlay.is_paused() is True
        assert 0.50 <= controller.inplace_overlay.current_overlay_alpha <= 0.75

        # 100ms 뒤 중복 푸시 -> 300ms 디바운스 창에 의해 무시됨
        clock.advance_ms(100)
        assert controller.emeet_listener.simulate_knob_push("emeet_hid:0x328F") is False
        assert sent_keys == [VK_MEDIA_PLAY_PAUSE]
        assert controller.simple_window.is_paused() is True

        # 300ms 경과 후 재푸시 -> 미디어 키 재전송 + VyxLens 재개
        clock.advance_ms(300)
        assert controller.emeet_listener.simulate_knob_push("emeet_hid:0x328F") is True
        assert sent_keys == [VK_MEDIA_PLAY_PAUSE, VK_MEDIA_PLAY_PAUSE]
        assert controller.simple_window.is_paused() is False
        qapp.processEvents()
    finally:
        controller.shutdown()


# ---------------------------------------------------------------------------
# 8. main.py --test-mode 오프스크린 서브프로세스 정상 기동·종료 검증
# ---------------------------------------------------------------------------


def test_main_test_mode_subprocess_exits_cleanly(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    proc = subprocess.run(
        [
            sys.executable,
            "c:/Projects/VyxLens/main.py",
            "--test-mode",
            "--offscreen",
            "--base-dir",
            str(tmp_path),
        ],
        cwd="c:/Projects/VyxLens",
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "killTimer" not in proc.stderr
    assert "Timers cannot be stopped from another thread" not in proc.stderr
    assert (tmp_path / "config.json").is_file()
    assert (tmp_path / "dictionary.json").is_file()


# ---------------------------------------------------------------------------
# 9. Consumer Control 0x00E2 파싱, 180ms 디바운스, VK_VOLUME_MUTE 억제 & 충돌 탐지
# ---------------------------------------------------------------------------


def test_consumer_0x00e2_hid_parsing_rising_edge_and_180ms_debounce(qapp: QApplication) -> None:
    del qapp
    assert CONSUMER_USAGE_MUTE == 0x00E2
    assert DEFAULT_DEBOUNCE_MS == 180

    # [02 E2 00] -> dial_press, [02 00 00] -> dial_release, [02 E9 00] -> 무관 코드
    assert parse_consumer_hid_reports(bytes([0x02, 0xE2, 0x00])) == (True, False)
    assert parse_consumer_hid_reports(bytes([0x02, 0x00, 0x00])) == (False, True)
    assert parse_consumer_hid_reports(bytes([0x02, 0xE9, 0x00])) == (False, False)

    clock = _FakeClock(initial=100.0)
    listener = EMeetGlobalListener(enable_win32_hooks=False, time_fn=clock)
    pushed: list[str] = []
    listener.knob_pushed.connect(pushed.append)

    # EMEET_VENDOR_IDS 외 VID(0x1234)라도 usage_page=0x0C + 0x00E2면 1회 트리거
    assert (
        listener.process_raw_hid_packet(
            vendor_id=0x1234,
            usage_page=0x0C,
            device_key=9001,
            raw_bytes=bytes([0x02, 0xE2, 0x00]),
        )
        is True
    )
    assert len(pushed) == 1

    # release 전 반복 val=1 패킷은 상승 에지가 아니므로 무시
    clock.advance_ms(500)
    assert (
        listener.process_raw_hid_packet(
            vendor_id=0x1234,
            usage_page=0x0C,
            device_key=9001,
            raw_bytes=bytes([0x02, 0xE2, 0x00]),
        )
        is False
    )
    assert len(pushed) == 1

    # dial_release([02 00 00])는 트리거하지 않고 상태만 초기화
    assert (
        listener.process_raw_hid_packet(
            vendor_id=0x1234,
            usage_page=0x0C,
            device_key=9001,
            raw_bytes=bytes([0x02, 0x00, 0x00]),
        )
        is False
    )
    assert len(pushed) == 1
    assert listener._last_hid_pressed[9001] is False

    # 첫 발화(t=100.0) 기준 179ms 이내 재눌림(bounce)은 180ms 디바운스로 차단
    clock = _FakeClock(initial=200.0)
    listener_deb = EMeetGlobalListener(enable_win32_hooks=False, time_fn=clock)
    deb_pushed: list[str] = []
    listener_deb.knob_pushed.connect(deb_pushed.append)

    assert listener_deb.process_raw_hid_packet(
        vendor_id=0x1234,
        usage_page=0x0C,
        device_key=7,
        raw_bytes=bytes([0x02, 0xE2, 0x00]),
    ) is True
    assert listener_deb.process_raw_hid_packet(
        vendor_id=0x1234,
        usage_page=0x0C,
        device_key=7,
        raw_bytes=bytes([0x02, 0x00, 0x00]),
    ) is False

    clock.advance_ms(179)
    assert listener_deb.process_raw_hid_packet(
        vendor_id=0x1234,
        usage_page=0x0C,
        device_key=7,
        raw_bytes=bytes([0x02, 0xE2, 0x00]),
    ) is False
    assert len(deb_pushed) == 1

    # release 후 180ms 경과(t+180ms) 시 재발화 허용
    assert listener_deb.process_raw_hid_packet(
        vendor_id=0x1234,
        usage_page=0x0C,
        device_key=7,
        raw_bytes=bytes([0x02, 0x00, 0x00]),
    ) is False
    clock.advance_ms(1)
    assert listener_deb.process_raw_hid_packet(
        vendor_id=0x1234,
        usage_page=0x0C,
        device_key=7,
        raw_bytes=bytes([0x02, 0xE2, 0x00]),
    ) is True
    assert len(deb_pushed) == 2


def test_wh_keyboard_ll_mute_suppression_and_shared_debounce_order(qapp: QApplication) -> None:
    del qapp
    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    WM_SYSKEYDOWN = 0x0104
    WM_SYSKEYUP = 0x0105
    LLKHF_INJECTED = 0x00000010

    # 1) 0x00E2 먼저 도착 -> 5ms 후 VK_VOLUME_MUTE 도착: OS 음소거는 차단(True)하되 1회만 트리거
    clock_a = _FakeClock(initial=300.0)
    listener_a = EMeetGlobalListener(
        suppress_mute_conflict=True,
        enable_win32_hooks=False,
        time_fn=clock_a,
    )
    hits_a: list[str] = []
    listener_a.knob_pushed.connect(hits_a.append)

    assert listener_a.process_raw_hid_packet(
        vendor_id=0x1234,
        usage_page=0x0C,
        device_key=11,
        raw_bytes=bytes([0x02, 0xE2, 0x00]),
    ) is True
    clock_a.advance_ms(5)
    assert listener_a.process_keyboard_mute_event(
        vk_code=VK_VOLUME_MUTE, wparam=WM_KEYDOWN, flags=0
    ) is True
    assert listener_a.process_keyboard_mute_event(
        vk_code=VK_VOLUME_MUTE, wparam=WM_KEYUP, flags=0
    ) is True
    assert listener_a.process_keyboard_mute_event(
        vk_code=VK_VOLUME_MUTE, wparam=WM_SYSKEYUP, flags=0
    ) is True
    assert len(hits_a) == 1

    # 2) VK_VOLUME_MUTE 먼저 도착 -> 5ms 후 0x00E2 도착: 역시 1회만 트리거
    clock_b = _FakeClock(initial=400.0)
    listener_b = EMeetGlobalListener(
        suppress_mute_conflict=True,
        enable_win32_hooks=False,
        time_fn=clock_b,
    )
    hits_b: list[str] = []
    listener_b.knob_pushed.connect(hits_b.append)

    assert listener_b.process_keyboard_mute_event(
        vk_code=VK_VOLUME_MUTE, wparam=WM_SYSKEYDOWN, flags=0
    ) is True
    clock_b.advance_ms(5)
    assert listener_b.process_raw_hid_packet(
        vendor_id=0x1234,
        usage_page=0x0C,
        device_key=12,
        raw_bytes=bytes([0x02, 0xE2, 0x00]),
    ) is False
    assert hits_b == ["emeet_mute_filter"]

    # 3) 주입된(INJECTED) VK_VOLUME_MUTE 및 suppress_mute_conflict=False일 때는 통과(False)
    assert listener_b.process_keyboard_mute_event(
        vk_code=VK_VOLUME_MUTE, wparam=WM_KEYDOWN, flags=LLKHF_INJECTED
    ) is False

    listener_off = EMeetGlobalListener(
        suppress_mute_conflict=False,
        enable_win32_hooks=False,
        time_fn=clock_b,
    )
    hits_off: list[str] = []
    listener_off.knob_pushed.connect(hits_off.append)
    assert listener_off.process_keyboard_mute_event(
        vk_code=VK_VOLUME_MUTE, wparam=WM_KEYDOWN, flags=0
    ) is False
    assert listener_off.process_keyboard_mute_event(
        vk_code=VK_VOLUME_MUTE, wparam=WM_KEYUP, flags=0
    ) is False
    assert hits_off == []


def test_controller_0x00e2_choice_b2_focus_preservation_and_conflicts(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _FakeClock(initial=500.0)
    sent_keys: list[int] = []
    mute_state = {"muted": False, "set_calls": []}

    guard = AudioMuteGuard(
        enabled=True,
        get_mute_fn=lambda: mute_state["muted"],
        set_mute_fn=lambda m: (mute_state["set_calls"].append(m), mute_state.__setitem__("muted", m), True)[2],
    )
    listener = EMeetGlobalListener(
        enable_win32_hooks=False,
        mute_guard=guard,
        time_fn=clock,
    )

    store = ConfigStore(base_dir=tmp_path)
    dict_mgr = DictionaryManager(store.dictionary_path)
    controller = VyxLensController(
        store,
        dictionary_manager=dict_mgr,
        ocr_engine=_DummyOCREngine(),
        capture_backend=_DummyCaptureBackend(),
        translator_backend=_DummyTranslatorBackend(),
        emeet_listener=listener,
        media_key_sender=lambda vk: (sent_keys.append(vk), True)[1],
        conflict_detector=lambda: ["NEXUS Remapper", "eMeetLink"],
        enable_win32_hooks=True,
        start_capture=False,
        auto_start=False,
    )
    try:
        # start() 시 충돌 앱 감지 비차단 경고 표시 검증
        controller.start()
        assert controller.simple_window.status_message_label.isVisible() is True
        assert "NEXUS Remapper" in controller.simple_window.status_message_label.text()
        assert "eMeetLink" in controller.simple_window.status_message_label.text()
        assert controller.simple_window.status_badge.property("state") == "running"

        # 포커스 강탈(activateWindow / raise_) 금지 스파이 설치
        focus_calls: list[str] = []
        for win_name, win in (
            ("simple", controller.simple_window),
            ("overlay", controller.inplace_overlay),
            ("bar", controller.subtitle_bar),
            ("settings", controller.settings_window),
        ):
            monkeypatch.setattr(win, "activateWindow", lambda n=win_name: focus_calls.append(f"{n}.activateWindow"))
            monkeypatch.setattr(win, "raise_", lambda n=win_name: focus_calls.append(f"{n}.raise_"))

        # 히스토리 추가 후 0x00E2 dial_press -> VK_MEDIA_PLAY_PAUSE + 일시정지(0.65 알파, 히스토리/메뉴)
        controller.pipeline.history.append(
            HistoryEntry(raw_text="Raw", translated_text="현재 자막", source_language="en")
        )
        assert listener.process_raw_hid_packet(
            vendor_id=0x1234,
            usage_page=0x0C,
            device_key=77,
            raw_bytes=bytes([0x02, 0xE2, 0x00]),
        ) is True
        assert sent_keys == [VK_MEDIA_PLAY_PAUSE]
        assert controller.simple_window.is_paused() is True
        assert controller.inplace_overlay.is_paused() is True
        assert 0.50 <= controller.inplace_overlay.current_overlay_alpha <= 0.75
        assert focus_calls == []

        # 펌웨어/드라이버가 OS 음소거를 True로 뒤집었다고 가정 -> dial_release 시 AudioMuteGuard가 False로 복원
        mute_state["muted"] = True
        assert listener.process_raw_hid_packet(
            vendor_id=0x1234,
            usage_page=0x0C,
            device_key=77,
            raw_bytes=bytes([0x02, 0x00, 0x00]),
        ) is False
        assert sent_keys == [VK_MEDIA_PLAY_PAUSE]
        assert controller.simple_window.is_paused() is True
        assert mute_state["muted"] is False
        assert mute_state["set_calls"] == [False]

        # 180ms 이상 경과 후 두 번째 0x00E2 -> VK_MEDIA_PLAY_PAUSE + 재개 (포커스 강탈 없음)
        clock.advance_ms(200)
        assert listener.process_raw_hid_packet(
            vendor_id=0x1234,
            usage_page=0x0C,
            device_key=77,
            raw_bytes=bytes([0x02, 0xE2, 0x00]),
        ) is True
        assert sent_keys == [VK_MEDIA_PLAY_PAUSE, VK_MEDIA_PLAY_PAUSE]
        assert controller.simple_window.is_paused() is False
        assert focus_calls == []

        # detect_emeet_conflicts 및 비활성 AudioMuteGuard 폴백 검증
        assert detect_emeet_conflicts(["explorer.exe", "NEXUS Remapper.exe", "eMeetLink.exe"]) == [
            "NEXUS Remapper",
            "eMeetLink",
        ]
        assert detect_emeet_conflicts(["notepad.exe"]) == []
        assert isinstance(detect_emeet_conflicts(), list)

        disabled_guard = AudioMuteGuard(enabled=False, get_mute_fn=lambda: True, set_mute_fn=lambda _m: True)
        assert disabled_guard.snapshot() is None
        assert disabled_guard.restore_if_flipped(False) is False
        qapp.processEvents()
    finally:
        controller.shutdown()


# ---------------------------------------------------------------------------
# 10. 3상태 투명도(running/paused/stopped), 8방향 리사이즈, Win32 32B 및 타이머 정리
# ---------------------------------------------------------------------------


def test_three_state_opacity_and_simple_stop_button(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    controller = _make_controller(tmp_path)
    try:
        simple = controller.simple_window
        overlay = controller.inplace_overlay
        bar = controller.subtitle_bar
        settings = controller.settings_window

        # 1) running 상태 (~0.90, 클릭 투과, 실행 중 배지)
        assert controller.run_state == "running"
        assert simple.run_state() == "running"
        assert simple.status_badge.text() == "실행 중"
        assert simple.status_badge.property("state") == "running"
        assert simple.stop_button.text() == "중지"
        assert simple.pause_button.isEnabled() is True
        assert overlay.current_overlay_alpha == pytest.approx(0.90)
        assert bar.current_overlay_alpha == pytest.approx(0.90)

        # 2) paused 상태 (~0.65, 휠/PageUp/PageDown/컨텍스트 메뉴 활성)
        controller.pipeline.history.append(
            HistoryEntry(raw_text="Raw 1", translated_text="이전 자막", source_language="en")
        )
        controller.pipeline.history.append(
            HistoryEntry(raw_text="Raw 2", translated_text="현재 자막", source_language="en")
        )
        simple.pause_button.click()
        assert controller.run_state == "paused"
        assert simple.status_badge.text() == "일시정지"
        assert simple.status_badge.property("state") == "paused"
        assert simple.pause_button.text() == "재개"
        assert overlay.current_overlay_alpha == pytest.approx(0.65)
        assert overlay.isVisible() is True
        assert len(overlay.create_context_menu().actions()) == 2

        # 3) stopped 상태 (~0.20, 배치용 창 유지 표시, pause_button 비활성)
        simple.stop_button.click()
        assert controller.run_state == "stopped"
        assert simple.is_stopped() is True
        assert simple.status_badge.text() == "중지"
        assert simple.status_badge.property("state") == "stopped"
        assert simple.stop_button.text() == "시작"
        assert simple.pause_button.isEnabled() is False
        assert overlay.is_stopped() is True
        assert overlay.current_overlay_alpha == pytest.approx(0.20)
        assert overlay.isVisible() is True
        assert "중지" in overlay.hint_label.text()
        assert bar.current_overlay_alpha == pytest.approx(0.20)

        # 4) 시작 버튼으로 재시작 -> running 복귀
        simple.stop_button.click()
        assert controller.run_state == "running"
        assert simple.status_badge.text() == "실행 중"
        assert simple.pause_button.isEnabled() is True
        assert overlay.current_overlay_alpha == pytest.approx(0.90)

        # 5) SettingsWindow 3상태 투명도 스핀박스 연동 검증
        settings.active_alpha_spin.setValue(0.86)
        settings.paused_alpha_spin.setValue(0.58)
        settings.stopped_alpha_spin.setValue(0.16)
        assert controller.store.config.capture.active_overlay_alpha == pytest.approx(0.86)
        assert controller.store.config.capture.paused_overlay_alpha == pytest.approx(0.58)
        assert controller.store.config.capture.stopped_overlay_alpha == pytest.approx(0.16)
        assert overlay.current_overlay_alpha == pytest.approx(0.86)
        qapp.processEvents()
    finally:
        controller.shutdown()


def test_eight_direction_resize_and_geometry_persistence(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    controller = _make_controller(tmp_path)
    try:
        overlay = controller.inplace_overlay
        controller.set_stopped(True)
        overlay.setGeometry(120, 480, 500, 100)
        qapp.processEvents()

        # 8방향 히트 테스트 및 커서 확인
        assert overlay._hit_test_edges(QPoint(2, 2)) == "top-left"
        assert overlay._hit_test_edges(QPoint(498, 2)) == "top-right"
        assert overlay._hit_test_edges(QPoint(2, 98)) == "bottom-left"
        assert overlay._hit_test_edges(QPoint(498, 98)) == "bottom-right"
        assert overlay._hit_test_edges(QPoint(2, 50)) == "left"
        assert overlay._hit_test_edges(QPoint(498, 50)) == "right"
        assert overlay._hit_test_edges(QPoint(250, 2)) == "top"
        assert overlay._hit_test_edges(QPoint(250, 98)) == "bottom"

        overlay._update_hover_cursor(QPoint(498, 50))
        assert overlay.cursor().shape() == Qt.CursorShape.SizeHorCursor
        overlay._update_hover_cursor(QPoint(250, 98))
        assert overlay.cursor().shape() == Qt.CursorShape.SizeVerCursor
        overlay._update_hover_cursor(QPoint(498, 98))
        assert overlay.cursor().shape() == Qt.CursorShape.SizeFDiagCursor
        overlay._update_hover_cursor(QPoint(498, 2))
        assert overlay.cursor().shape() == Qt.CursorShape.SizeBDiagCursor

        # 우하단 모서리 드래그 리사이즈 -> geometry_changed -> ConfigStore + 활성 프로필 저장
        start_local = QPointF(497.0, 97.0)
        start_global = QPointF(overlay.mapToGlobal(QPoint(497, 97)))
        end_global = QPointF(start_global.x() + 140.0, start_global.y() + 40.0)
        overlay.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                start_local,
                start_global,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        overlay.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                start_local,
                end_global,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        overlay.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                start_local,
                end_global,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        qapp.processEvents()

        assert controller.store.config.overlay_pos == (120, 480)
        assert controller.store.config.overlay_size == (640, 140)
        default_profile = controller.store.load_profile(DEFAULT_PROFILE_NAME)
        assert default_profile.overlay_pos == (120, 480)
        assert default_profile.overlay_size == (640, 140)

        # 분리형 자막 바 좌측 상단 리사이즈 -> geometry_changed -> ConfigStore 저장
        controller.simple_window.output_mode_button.click()
        bar = controller.subtitle_bar
        bar.setGeometry(200, 700, 700, 120)
        qapp.processEvents()
        b_start_local = QPointF(2.0, 2.0)
        b_start_global = QPointF(bar.mapToGlobal(QPoint(2, 2)))
        b_end_global = QPointF(b_start_global.x() - 40.0, b_start_global.y() - 20.0)
        bar.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                b_start_local,
                b_start_global,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        bar.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                b_start_local,
                b_end_global,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        bar.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                b_start_local,
                b_end_global,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        qapp.processEvents()

        assert controller.store.config.bar_pos == (160, 680)
        assert controller.store.config.bar_size == (740, 140)
    finally:
        controller.shutdown()

    # 새 컨트롤러에서 저장된 overlay/bar 위치·크기 복원 확인
    restored_controller = _make_controller(tmp_path)
    try:
        assert restored_controller.inplace_overlay.geometry().getRect() == (120, 480, 640, 140)
        assert restored_controller.subtitle_bar.geometry().getRect() == (160, 680, 740, 140)
    finally:
        restored_controller.shutdown()


def test_win32_rid_device_info_and_worker_timer_clean_shutdown(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    # 1) Win32 64-bit _RID_DEVICE_INFO 구조체 크기(32바이트) 및 실제 훅 시작/중지 검증
    assert ctypes.sizeof(_RID_DEVICE_INFO) == 32
    real_listener = EMeetGlobalListener(enable_win32_hooks=True)
    hook_errors: list[str] = []
    real_listener.error_occurred.connect(hook_errors.append)
    try:
        assert real_listener.start() is True
        assert real_listener.is_running is True
        assert real_listener._hwnd is not None
    finally:
        real_listener.stop()
    assert real_listener.is_running is False
    assert hook_errors == []

    # 2) start_capture=True 실워커 스레드/QTimer 가동 후 shutdown() 시 Qt cross-thread 경고 0건
    qt_warnings: list[str] = []
    from PyQt6.QtCore import qInstallMessageHandler

    prev_handler = qInstallMessageHandler(
        lambda mode, ctx, msg: qt_warnings.append(str(msg))
    )
    store = ConfigStore(base_dir=tmp_path)
    dict_mgr = DictionaryManager(store.dictionary_path)
    controller = VyxLensController(
        store,
        dictionary_manager=dict_mgr,
        ocr_engine=_DummyOCREngine(),
        capture_backend=_DummyCaptureBackend(),
        translator_backend=_DummyTranslatorBackend(),
        enable_win32_hooks=False,
        start_capture=True,
        auto_start=True,
    )
    try:
        assert controller.worker_thread.isRunning() is True
        for _ in range(10):
            qapp.processEvents()
        controller.shutdown()
        qapp.processEvents()
        assert controller.worker_thread.isRunning() is False
    finally:
        controller.shutdown()
        qapp.processEvents()
        qInstallMessageHandler(prev_handler)

    joined_warnings = "\n".join(qt_warnings)
    assert "killTimer" not in joined_warnings
    assert "Timers cannot be stopped from another thread" not in joined_warnings


# ---------------------------------------------------------------------------
# 11. Phase 3 아이콘 적용 및 PyInstaller 번들 리소스/영속 경로 분리 검증
# ---------------------------------------------------------------------------


def test_phase3_app_icon_and_frozen_resource_paths(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del qapp
    ico_path = Path("c:/Projects/VyxLens/assets/windows/vyxlens.ico")
    png_path = Path("c:/Projects/VyxLens/assets/windows/vyxlens_256.png")
    assert ico_path.is_file()
    assert png_path.is_file()

    app_icon = load_app_icon()
    assert not app_icon.isNull()

    controller = _make_controller(tmp_path)
    try:
        assert not controller.simple_window.windowIcon().isNull()
        assert not controller.settings_window.windowIcon().isNull()
        assert not controller.subtitle_bar.windowIcon().isNull()
        assert not controller.dict_editor_dialog.windowIcon().isNull()
        assert not controller.inplace_overlay.windowIcon().isNull()
    finally:
        controller.shutdown()

    # PyInstaller frozen 환경: 리소스(_MEIPASS) vs 영속 데이터(exe 부모 폴더) 분리 확인
    exe_dir = tmp_path / "dist" / "VyxLens"
    meipass_dir = exe_dir / "_internal"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "VyxLens.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass_dir), raising=False)

    assert get_app_base_dir() == exe_dir.resolve()
    assert get_app_base_dir() != meipass_dir.resolve()
    assert get_resource_path("assets", "windows", "vyxlens.ico") == (
        meipass_dir.resolve() / "assets" / "windows" / "vyxlens.ico"
    )
