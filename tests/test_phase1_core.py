"""VyxLens Phase 1 코어 엔진, 사전·번역, 설정 저장소 및 Darkroom 토큰 통합 검증 테스트."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest

from vyxlens import (
    AppConfig,
    CANONICAL_TOKENS,
    CaptureConfig,
    ConfigStore,
    ROIConfig,
    ROI_ACTIVE_ALPHA_DEFAULT,
    ROI_ACTIVE_ALPHA_MIN,
    ROI_OVERLAY_TOKENS,
    ROI_PAUSED_ALPHA_DEFAULT,
    ROI_PAUSED_ALPHA_MAX,
    ROI_PAUSED_ALPHA_MIN,
    ROI_SETUP_ALPHA_DEFAULT,
    ROI_SETUP_ALPHA_MIN,
    ROI_STOPPED_ALPHA_DEFAULT,
    ROI_STOPPED_ALPHA_MAX,
    ROI_STOPPED_ALPHA_MIN,
    TOKENS,
    TranslationConfig,
    TypographyConfig,
    build_qss,
    clamp_active_alpha,
    clamp_paused_alpha,
    clamp_setup_alpha,
    clamp_stopped_alpha,
    float_token,
    get_app_base_dir,
    parse_rgba_tuple,
    resolve_font_family,
    snap_border_rect,
)
from vyxlens.capture import (
    DRM_BLOCKED_MESSAGE,
    MSSCaptureBackend,
    MultiROICaptureEngine,
    clamp_roi_to_virtual_screen,
    compute_frame_hash,
    get_dpi_scale_for_point,
    get_virtual_screen_bounds,
    is_drm_black_frame,
    logical_to_physical_rect,
)
from vyxlens.config_store import DEFAULT_PROFILE_NAME, DEFAULT_SYSTEM_FONT_FAMILY
from vyxlens.dictionary import DictionaryManager
from vyxlens.models import CaptureStepResult, HistoryEntry, OCRResult, ProfileData
from vyxlens.ocr import WinRTOCREngine
from vyxlens.translator import (
    ArgosLocalTranslator,
    HistoryBuffer,
    TranslationPipeline,
    TranslationUnavailableError,
    detect_source_language,
)


# ---------------------------------------------------------------------------
# 테스트용 가짜 클럭 / 캡처 백엔드 / OCR / 번역 백엔드
# ---------------------------------------------------------------------------


class FakeClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance_ms(self, ms: float) -> None:
        self.now += ms / 1000.0


def _make_frame(tag: int, width: int = 64, height: int = 32) -> np.ndarray:
    """DRM 블랙 프레임 임계값을 넘기는 결정적 테스트용 RGB 프레임 생성."""
    frame = np.full((height, width, 3), 24, dtype=np.uint8)
    frame[4:16, 4:24, :] = (40 + (tag * 29) % 180, 90, 200)
    frame[16:28, 24:48, :] = (220, 120 + (tag * 17) % 100, 60)
    return frame


def _make_black_frame(value: int = 0, width: int = 64, height: int = 32) -> np.ndarray:
    return np.full((height, width, 3), value, dtype=np.uint8)


class FakeCaptureBackend:
    def __init__(self, frames_by_roi: dict[str, np.ndarray] | None = None) -> None:
        self.frames_by_roi: dict[str, np.ndarray] = dict(frames_by_roi or {})
        self.grab_calls: list[str] = []

    def virtual_bounds(self) -> tuple[int, int, int, int]:
        return (-1920, 0, 5360, 1440)

    def grab_roi(self, roi: ROIConfig) -> np.ndarray:
        self.grab_calls.append(roi.id)
        return self.frames_by_roi.get(roi.id, _make_frame(0))


class FakeOCREngine:
    def __init__(self) -> None:
        self.hash_to_result: dict[str, OCRResult] = {}
        self.calls: list[tuple[str, str, bool]] = []

    def bind(self, frame: np.ndarray, text: str, language: str = "en", lines: list[str] | None = None) -> None:
        frame_hash = compute_frame_hash(frame)
        self.hash_to_result[frame_hash] = OCRResult(
            text=text,
            lines=lines if lines is not None else ([ln for ln in text.splitlines() if ln] if text else []),
            language=language,
            confidence=1.0,
        )

    def recognize(
        self,
        image_rgb: np.ndarray,
        language_hint: str = "auto",
        merge_multiline: bool = True,
    ) -> OCRResult:
        frame_hash = compute_frame_hash(image_rgb)
        self.calls.append((frame_hash, language_hint, merge_multiline))
        res = self.hash_to_result.get(frame_hash)
        if res is None:
            return OCRResult(text="", lines=[], language="", confidence=0.0)
        if res.lines and len(res.lines) > 1:
            joined = " ".join(res.lines) if merge_multiline else "\n".join(res.lines)
            return OCRResult(text=joined, lines=res.lines, language=res.language, confidence=res.confidence)
        return res


class FakeTranslatorBackend:
    def __init__(self, prefix: str = "KO") -> None:
        self.prefix = prefix
        self.calls: list[tuple[str, str, str]] = []

    def is_available(self, source_lang: str, target_lang: str = "ko") -> bool:
        return True

    def translate(self, text: str, source_lang: str, target_lang: str = "ko") -> str:
        self.calls.append((text, source_lang, target_lang))
        return f"[{self.prefix}:{source_lang}->{target_lang}] {text}"


# ---------------------------------------------------------------------------
# 1~7. 다중 ROI 우선순위, First-Hit True, 해시 스킵, 깜빡임 방지, 다중라인, 잔상, DRM, DPI
# ---------------------------------------------------------------------------


def test_multi_roi_priority_and_first_hit_true() -> None:
    clock = FakeClock()
    backend = FakeCaptureBackend()
    ocr = FakeOCREngine()
    translate_calls: list[tuple[str, str]] = []

    def _tr(text: str, lang: str) -> str:
        translate_calls.append((text, lang))
        return f"번역:{text}"

    engine = MultiROICaptureEngine(
        config=CaptureConfig(stabilize_count=1, afterimage_ms=1500),
        ocr_engine=ocr,
        backend=backend,
        translator=_tr,
        time_fn=clock,
    )

    roi_disabled = ROIConfig(id="roi0", name="Disabled", x=0, y=0, width=100, height=40, priority=0, enabled=False)
    roi_low = ROIConfig(id="roi2", name="Secondary", x=0, y=100, width=100, height=40, priority=2, enabled=True)
    roi_high = ROIConfig(id="roi1", name="Primary", x=0, y=200, width=100, height=40, priority=1, enabled=True)
    rois = [roi_low, roi_disabled, roi_high]

    frame_hit1 = _make_frame(1)
    frame_hit2 = _make_frame(2)
    frame_empty = _make_frame(3)
    ocr.bind(frame_hit1, "Top subtitle", "en")
    ocr.bind(frame_hit2, "Bottom subtitle", "en")
    ocr.bind(frame_empty, "", "en")

    # ROI #1과 #2 모두 텍스트가 있어도 우선순위가 높은 ROI #1만 채택되고 #2는 캡처조차 건너뜀
    backend.frames_by_roi = {"roi1": frame_hit1, "roi2": frame_hit2}
    res1 = engine.process_cycle(rois)
    assert res1.status == "translated_ready"
    assert res1.roi_id == "roi1"
    assert res1.translated_text == "번역:Top subtitle"
    assert backend.grab_calls == ["roi1"]
    assert len(ocr.calls) == 1

    # ROI #1이 비고 ROI #2에 텍스트가 있으면 ROI #2로 폴백 매칭
    backend.grab_calls.clear()
    backend.frames_by_roi = {"roi1": frame_empty, "roi2": frame_hit2}
    res2 = engine.process_cycle(rois)
    assert res2.status == "translated_ready"
    assert res2.roi_id == "roi2"
    assert res2.translated_text == "번역:Bottom subtitle"
    assert backend.grab_calls == ["roi1", "roi2"]

    # 다시 ROI #1이 매칭되면 #2 캐시가 초기화되고 #1만 채택됨
    backend.grab_calls.clear()
    backend.frames_by_roi = {"roi1": frame_hit1, "roi2": frame_hit2}
    res3 = engine.process_cycle(rois)
    assert res3.status == "translated_ready"
    assert res3.roi_id == "roi1"
    assert backend.grab_calls == ["roi1"]


def test_frame_hash_duplicate_skip_and_flicker_prevention() -> None:
    clock = FakeClock()
    backend = FakeCaptureBackend()
    ocr = FakeOCREngine()
    translate_calls: list[str] = []

    engine = MultiROICaptureEngine(
        config=CaptureConfig(stabilize_count=2, afterimage_ms=1500),
        ocr_engine=ocr,
        backend=backend,
        translator=lambda text, lang: (translate_calls.append(text), f"번역:{text}")[1],
        time_fn=clock,
    )
    roi = ROIConfig(id="r1", name="Main", x=10, y=10, width=200, height=50, priority=1)

    f1 = _make_frame(10)
    f2 = _make_frame(11)
    f_flicker = _make_frame(12)
    ocr.bind(f1, "First line", "en")
    ocr.bind(f2, "Second line", "en")
    ocr.bind(f_flicker, "Glitch frame", "en")

    # 1픽셀 변경 시 해시가 달라지고, 동일 배열은 동일 해시
    f1_mutated = f1.copy()
    f1_mutated[0, 0, 0] ^= 1
    assert compute_frame_hash(f1) == compute_frame_hash(f1.copy())
    assert compute_frame_hash(f1) != compute_frame_hash(f1_mutated)

    # 첫 판독 -> stabilizing (번역기 미호출)
    backend.frames_by_roi["r1"] = f1
    r1 = engine.process_cycle([roi])
    assert r1.status == "stabilizing"
    assert len(ocr.calls) == 1
    assert translate_calls == []

    # 중간에 다른 텍스트가 1회 끼면 안정화 카운트 리셋
    backend.frames_by_roi["r1"] = f_flicker
    r_glitch = engine.process_cycle([roi])
    assert r_glitch.status == "stabilizing"
    assert r_glitch.raw_text == "Glitch frame"
    assert len(ocr.calls) == 2
    assert translate_calls == []

    # 새 안정 텍스트 f2 1차 -> stabilizing, 2차(동일 프레임 해시) -> OCR 스킵 + translated_ready
    backend.frames_by_roi["r1"] = f2
    r2_a = engine.process_cycle([roi])
    assert r2_a.status == "stabilizing"
    assert len(ocr.calls) == 3
    assert translate_calls == []

    r2_b = engine.process_cycle([roi])
    assert r2_b.status == "translated_ready"
    assert r2_b.translated_text == "번역:Second line"
    assert len(ocr.calls) == 3  # 동일 해시로 OCR 스킵됨
    assert translate_calls == ["Second line"]

    # 3차(여전히 동일 프레임) -> OCR과 번역 모두 스킵하고 unchanged_hash 반환
    r2_c = engine.process_cycle([roi])
    assert r2_c.status == "unchanged_hash"
    assert r2_c.translated_text == "번역:Second line"
    assert len(ocr.calls) == 3
    assert translate_calls == ["Second line"]


def test_multiline_merge_option_and_afterimage_timer() -> None:
    clock = FakeClock(initial=50.0)
    backend = FakeCaptureBackend()
    ocr = FakeOCREngine()

    engine_merged = MultiROICaptureEngine(
        config=CaptureConfig(stabilize_count=1, afterimage_ms=1500),
        ocr_engine=ocr,
        backend=backend,
        translator=lambda text, lang: f"TR:{text}",
        time_fn=clock,
    )
    roi = ROIConfig(id="r1", name="Main", x=0, y=0, width=300, height=80, priority=1)

    f_multi = _make_frame(20)
    f_empty = _make_frame(21)
    ocr.bind(f_multi, "Line one\nLine two", "en", lines=["Line one", "Line two"])
    ocr.bind(f_empty, "", "en", lines=[])

    # merge_multiline=True -> 공백 병합
    backend.frames_by_roi["r1"] = f_multi
    res_true = engine_merged.process_cycle([roi], merge_multiline=True)
    assert res_true.status == "translated_ready"
    assert res_true.raw_text == "Line one Line two"
    assert res_true.translated_text == "TR:Line one Line two"

    # merge_multiline=False -> 줄바꿈 유지
    engine_split = MultiROICaptureEngine(
        config=CaptureConfig(stabilize_count=1, afterimage_ms=1500),
        ocr_engine=ocr,
        backend=backend,
        translator=lambda text, lang: f"TR:{text}",
        time_fn=clock,
    )
    res_false = engine_split.process_cycle([roi], merge_multiline=False)
    assert res_false.status == "translated_ready"
    assert res_false.raw_text == "Line one\nLine two"
    assert res_false.translated_text == "TR:Line one\nLine two"

    # 잔상 타이머 검증 (afterimage_ms=1500ms)
    backend.frames_by_roi["r1"] = f_empty
    clock.advance_ms(500)
    r_after_500 = engine_merged.process_cycle([roi], merge_multiline=True)
    assert r_after_500.status == "afterimage"
    assert r_after_500.translated_text == "TR:Line one Line two"

    clock.advance_ms(999)  # 총 1499ms
    r_after_1499 = engine_merged.process_cycle([roi], merge_multiline=True)
    assert r_after_1499.status == "afterimage"
    assert r_after_1499.translated_text == "TR:Line one Line two"

    clock.advance_ms(1)  # 총 1500ms 도달 -> 만료
    r_expired = engine_merged.process_cycle([roi], merge_multiline=True)
    assert r_expired.status == "no_hit"
    assert r_expired.translated_text == ""


def test_drm_black_frame_detection() -> None:
    black = _make_black_frame(0)
    near_black = _make_black_frame(5)
    normal = _make_frame(7)

    assert is_drm_black_frame(black) is True
    assert is_drm_black_frame(near_black) is True
    assert is_drm_black_frame(normal) is False

    clock = FakeClock()
    backend = FakeCaptureBackend({"r1": black})
    ocr = FakeOCREngine()
    engine = MultiROICaptureEngine(
        config=CaptureConfig(stabilize_count=1),
        ocr_engine=ocr,
        backend=backend,
        time_fn=clock,
    )
    roi = ROIConfig(id="r1", name="Netflix", x=0, y=0, width=100, height=50, priority=1)

    res = engine.process_cycle([roi])
    assert res.status == "drm_blocked"
    assert res.message == DRM_BLOCKED_MESSAGE
    assert ocr.calls == []  # 검은 화면에는 OCR을 호출하지 않음


def test_dual_monitor_virtual_screen_and_dpi_clamping() -> None:
    v_left, v_top, v_width, v_height = get_virtual_screen_bounds()
    assert v_width > 0 and v_height > 0

    dual_bounds = (-1920, 0, 5360, 1440)  # 좌측 보조 모니터(-1920..0) + 주 3440x1440 모니터
    valid_neg = ROIConfig(id="neg", name="LeftMon", x=-1600, y=1200, width=800, height=120)
    clamped_valid = clamp_roi_to_virtual_screen(valid_neg, dual_bounds)
    assert (clamped_valid.x, clamped_valid.y, clamped_valid.width, clamped_valid.height) == (
        -1600,
        1200,
        800,
        120,
    )

    out_of_bounds = ROIConfig(id="oob", name="OOB", x=-2500, y=2000, width=900, height=200)
    clamped_oob = clamp_roi_to_virtual_screen(out_of_bounds, dual_bounds)
    assert clamped_oob.x == -1920
    assert clamped_oob.y == 1440 - 200
    assert clamped_oob.width == 900
    assert clamped_oob.height == 200

    oversized = ROIConfig(id="big", name="Big", x=4000, y=0, width=9000, height=3000)
    clamped_big = clamp_roi_to_virtual_screen(oversized, dual_bounds)
    assert clamped_big.width == 5360
    assert clamped_big.height == 1440
    assert clamped_big.x == -1920

    scale_here = get_dpi_scale_for_point(0, 0)
    assert isinstance(scale_here, float)
    assert scale_here >= 1.0

    scaled_rect = logical_to_physical_rect(valid_neg, dpi_scale=1.25)
    assert scaled_rect == (-2000, 1500, 1000, 150)


# ---------------------------------------------------------------------------
# 8. WinRT OCR 실동작 스모크 테스트 & MSSCaptureBackend 실캡처 검증
# ---------------------------------------------------------------------------


def _render_subtitle_image(lines: list[str], font_candidates: list[str], size: int = 44) -> np.ndarray:
    font = None
    for path_str in font_candidates:
        p = Path(path_str)
        if p.is_file():
            font = ImageFont.truetype(str(p), size=size)
            break
    if font is None:
        font = ImageFont.load_default(size=size)

    img = Image.new("RGB", (900, 220), color=(18, 19, 22))
    draw = ImageDraw.Draw(img)
    y = 36
    for line in lines:
        draw.text((40, y), line, fill=(242, 243, 245), font=font)
        y += size + 16
    return np.asarray(img, dtype=np.uint8)


def test_winrt_ocr_real_smoke_and_mss_backend() -> None:
    ocr = WinRTOCREngine()
    available = ocr.available_languages()
    assert len(available) > 0

    # 영어 2줄 자막 렌더링 후 merge_multiline True/False 모두 검증
    en_img = _render_subtitle_image(
        ["Hello Netflix World", "Second Subtitle Line"],
        ["C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/segoeui.ttf"],
        size=42,
    )
    if any(tag.lower().startswith("en") for tag in available):
        res_merged = ocr.recognize(en_img, language_hint="en", merge_multiline=True)
        assert "hello" in res_merged.text.lower()
        assert "netflix" in res_merged.text.lower()
        assert "\n" not in res_merged.text
        assert res_merged.language == "en"

        res_split = ocr.recognize(en_img, language_hint="en", merge_multiline=False)
        assert "\n" in res_split.text
        assert len(res_split.lines) == 2

        # 실행 중인 asyncio 이벤트 루프 내부에서도 WinRT OCR이 데드락 없이 동작하는지 검증
        async def _inside_loop() -> OCRResult:
            return ocr.recognize(en_img, language_hint="auto", merge_multiline=True)

        loop_res = asyncio.run(_inside_loop())
        assert "hello" in loop_res.text.lower()

    # 일본어 자막 렌더링 후 WinRT JA 인식 검증 (ja 언어 팩 설치 환경)
    if any(tag.lower().startswith("ja") for tag in available):
        ja_img = _render_subtitle_image(
            ["日本語の字幕テスト"],
            ["C:/Windows/Fonts/meiryo.ttc", "C:/Windows/Fonts/msgothic.ttc"],
            size=48,
        )
        ja_res = ocr.recognize(ja_img, language_hint="auto", merge_multiline=True)
        assert ja_res.language == "ja"
        assert "日本" in ja_res.text or "テスト" in ja_res.text

    # MSSCaptureBackend 인스턴스 생성 및 포커스 무관 소형 슬라이스 캡처
    backend = MSSCaptureBackend()
    try:
        vx, vy, vw, vh = backend.virtual_bounds()
        assert vw > 0 and vh > 0
        slice_roi = ROIConfig(id="smoke", name="Smoke", x=vx, y=vy, width=32, height=32)
        grabbed = backend.grab_roi(slice_roi)
        assert grabbed.shape == (32, 32, 3)
        assert grabbed.dtype == np.uint8
    finally:
        backend.close()


# ---------------------------------------------------------------------------
# 9~10. 단어·숙어 사전, 언어 판별, TranslationPipeline, HistoryBuffer, ArgosLocalTranslator
# ---------------------------------------------------------------------------


def test_dictionary_crud_longest_match_and_placeholder_protection(tmp_path: Path) -> None:
    dict_path = tmp_path / "dictionary.json"
    mgr = DictionaryManager(dict_path)
    assert dict_path.is_file()
    assert mgr.is_enabled() is True

    mgr.add_entry("Knight", "기사")
    mgr.add_entry("Dark Knight", "다크 나이트")
    mgr.add_entry("魔法", "마법")
    mgr.add_entry("魔法少女", "마법소녀")

    # UTF-8 영속성 및 재로드 확인
    reloaded = DictionaryManager(dict_path)
    assert reloaded.list_entries()["Dark Knight"] == "다크 나이트"
    assert reloaded.list_entries()["魔法少女"] == "마법소녀"

    # 최장 일치 우선 적용 (부분 문자열보다 긴 숙어/복합어 우선)
    masked_en, pmap_en = reloaded.apply_pre_translation("The Dark Knight meets a Knight.")
    assert masked_en.count("VXTERM") == 2
    # 서로 다른 두 플레이스홀더로 매핑되었고, 첫 번째가 다크 나이트여야 함
    first_token = masked_en.split()[1]
    second_token = masked_en.split()[4].rstrip(".")
    assert pmap_en[first_token] == "다크 나이트"
    assert pmap_en[second_token] == "기사"

    # MT 엔진이 플레이스홀더 주변 문장을 번역하고 대소문자/공백을 일부 변형해도 복원되어야 함
    restored = reloaded.restore_placeholders(
        f"그 {first_token.lower()} 는 {second_token.replace('VXTERM', 'VXTERM ')} 를 만났다.",
        pmap_en,
    )
    assert restored == "그 다크 나이트 는 기사 를 만났다."

    # 일본어 복합어 최장 일치 & 직접 치환
    assert reloaded.apply_direct("魔法少女と魔法") == "마법소녀と마법"

    # 업데이트/삭제 및 flat JSON 호환 로드
    reloaded.update_entry("Knight", "성기사")
    assert reloaded.list_entries()["Knight"] == "성기사"
    assert reloaded.remove_entry("Knight") is True
    assert reloaded.remove_entry("NonExistent") is False

    flat_path = tmp_path / "flat_dict.json"
    flat_path.write_text(json.dumps({"Kuro": "쿠로"}, ensure_ascii=False), encoding="utf-8")
    flat_mgr = DictionaryManager(flat_path)
    assert flat_mgr.list_entries() == {"Kuro": "쿠로"}


def test_language_detection_pipeline_cache_invalidation_and_history(tmp_path: Path) -> None:
    assert detect_source_language("おはようございます") == "ja"
    assert detect_source_language("カタカナテスト") == "ja"
    assert detect_source_language("漢字混じり Hello") == "ja"
    assert detect_source_language("Hello, world!") == "en"

    mgr = DictionaryManager(tmp_path / "dictionary.json")
    mgr.add_entry("VyxIon", "빅스아이온")
    backend = FakeTranslatorBackend()
    pipeline = TranslationPipeline(
        dictionary=mgr,
        backend=backend,
        language_mode="auto",
        target_language="ko",
        max_history=3,
    )

    # 자동 감지 EN -> KO + 사전 플레이스홀더 보호
    tr1, lang1 = pipeline.translate("Welcome to VyxIon", roi_id="roi1")
    assert lang1 == "en"
    assert "빅스아이온" in tr1
    assert len(backend.calls) == 1
    assert "VyxIon" not in backend.calls[0][0]  # 백엔드에는 마스킹된 플레이스홀더만 전달

    # 동일 입력 캐시 히트 -> 백엔드 미호출
    tr1_cached, _ = pipeline.translate("Welcome  to   VyxIon", roi_id="roi1")
    assert tr1_cached == tr1
    assert len(backend.calls) == 1

    # 사전 수정 시 캐시 자동 무효화
    mgr.update_entry("VyxIon", "빅스온")
    tr1_updated, _ = pipeline.translate("Welcome to VyxIon", roi_id="roi1")
    assert "빅스온" in tr1_updated
    assert len(backend.calls) == 2

    # 사전 비활성화 토글 시에도 캐시 무효화
    mgr.set_enabled(False)
    tr1_no_dict, _ = pipeline.translate("Welcome to VyxIon", roi_id="roi1")
    assert "VyxIon" in tr1_no_dict
    assert len(backend.calls) == 3

    # 플레이스홀더만으로 구성된 텍스트는 백엔드 호출을 생략하고 즉시 복원
    mgr.set_enabled(True)
    calls_before = len(backend.calls)
    tr_only_term, _ = pipeline.translate("VyxIon")
    assert tr_only_term == "빅스온"
    assert len(backend.calls) == calls_before

    # 수동 언어 오버라이드 (영어 문자열에 ja 강제 지정, 일본어 문자열에 en 강제 지정)
    _, forced_ja = pipeline.translate("Hello override", language_mode="ja")
    assert forced_ja == "ja"
    _, forced_en = pipeline.translate("こんにちは", language_mode="en")
    assert forced_en == "en"

    # HistoryBuffer 경계 크기(max_history=3) 및 탐색 검증
    buf = HistoryBuffer(max_history=3)
    for idx in range(5):
        buf.append(
            HistoryEntry(
                raw_text=f"raw-{idx}",
                translated_text=f"tr-{idx}",
                source_language="en",
                timestamp=float(idx),
            )
        )
    assert len(buf) == 3
    assert [e.raw_text for e in buf.get_all()] == ["raw-2", "raw-3", "raw-4"]
    assert buf.current().raw_text == "raw-4"  # type: ignore[union-attr]
    assert buf.step_prev().raw_text == "raw-3"  # type: ignore[union-attr]
    assert buf.step_prev().raw_text == "raw-2"  # type: ignore[union-attr]
    assert buf.step_prev().raw_text == "raw-2"  # type: ignore[union-attr]
    assert buf.step_next().raw_text == "raw-3"  # type: ignore[union-attr]
    assert buf.get_at(99) is None
    buf.clear()
    assert len(buf) == 0
    assert buf.current() is None


def test_argos_local_translator_direct_pivot_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakePair:
        def __init__(self, fn):
            self._fn = fn

        def translate(self, text: str) -> str:
            return self._fn(text)

    class _FakeLang:
        def __init__(self, code: str, pairs: dict[str, _FakePair]):
            self.code = code
            self._pairs = pairs

        def get_translation(self, target: _FakeLang) -> _FakePair | None:
            return self._pairs.get(target.code)

    # 1) en->ko 직통 + ja->en->ko 2-hop 피벗 시뮬레이션
    en_lang = _FakeLang("en", {"ko": _FakePair(lambda t: f"ko({t})")})
    ja_lang = _FakeLang("ja", {"en": _FakePair(lambda t: f"en({t})")})
    ko_lang = _FakeLang("ko", {})

    fake_argos_translate = SimpleNamespace(
        get_installed_languages=lambda: [ja_lang, en_lang, ko_lang]
    )
    translator = ArgosLocalTranslator()
    monkeypatch.setattr(translator, "_import_argos_translate", lambda: fake_argos_translate)

    assert translator.is_available("en", "ko") is True
    assert translator.is_available("ja", "ko") is True
    assert translator.is_available("fr", "ko") is False
    assert translator.translate("Hello", "en", "ko") == "ko(Hello)"
    assert translator.translate("こんにちは", "ja", "ko") == "ko(en(こんにちは))"

    with pytest.raises(TranslationUnavailableError):
        translator.translate("Bonjour", "fr", "ko")

    # 2) ja->ko 직통 모델 존재 시 직통 우선 사용
    ja_direct_lang = _FakeLang(
        "ja",
        {
            "ko": _FakePair(lambda t: f"direct_ko({t})"),
            "en": _FakePair(lambda t: f"en({t})"),
        },
    )
    monkeypatch.setattr(
        translator,
        "_import_argos_translate",
        lambda: SimpleNamespace(get_installed_languages=lambda: [ja_direct_lang, en_lang, ko_lang]),
    )
    assert translator.translate("ありがとう", "ja", "ko") == "direct_ko(ありがとう)"

    # 3) 실제 ArgosLocalTranslator 인스턴스의 샌드박스 안전성 확인 (예외 없이 bool 반환)
    real_translator = ArgosLocalTranslator()
    assert isinstance(real_translator.is_available("en", "ko"), bool)


# ---------------------------------------------------------------------------
# 11. ConfigStore 자동 저장·복원, 프로필 관리, 커스텀 폰트 폴백
# ---------------------------------------------------------------------------


def test_config_store_autosave_profiles_and_font_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConfigStore(base_dir=tmp_path)
    assert store.config_path.is_file()
    assert store.dictionary_path.is_file()
    assert DEFAULT_PROFILE_NAME in store.list_profiles()

    dict_payload = json.loads(store.dictionary_path.read_text(encoding="utf-8"))
    assert dict_payload == {"enabled": True, "entries": {}}

    # 모든 변경 사항이 즉시 config.json에 자동 저장되고 새 인스턴스에서 복원되어야 함
    roi = ROIConfig(id="roi-1", name="Netflix Main", x=-1600, y=900, width=1000, height=140, priority=1)
    store.update_rois([roi])
    store.update_typography(TypographyConfig(font_family="Pretendard", font_size=22, letter_spacing=1.5))
    store.update_capture(CaptureConfig(interval_ms=90, stabilize_count=3, afterimage_ms=2000))
    store.update_translation(TranslationConfig(language_mode="ja", use_dictionary=False, max_history=150))
    store.set_output_mode("bar")
    store.set_emeet_enabled(False)

    restored = ConfigStore(base_dir=tmp_path)
    assert len(restored.config.rois) == 1
    assert restored.config.rois[0].x == -1600
    assert restored.config.typography.font_size == 22
    assert restored.config.typography.letter_spacing == 1.5
    assert restored.config.capture.stabilize_count == 3
    assert restored.config.translation.language_mode == "ja"
    assert restored.config.translation.use_dictionary is False
    assert restored.config.output_mode == "bar"
    assert restored.config.emeet_enabled is False

    # 프로필 저장, 내보내기, 가져오기, 전환
    restored.save_profile("AnimeNight", set_active=True)
    assert restored.config.active_profile == "AnimeNight"
    export_file = tmp_path / "backup" / "anime_backup.json"
    restored.export_profile("AnimeNight", export_file)
    assert export_file.is_file()

    imported = restored.import_profile(export_file, name="ImportedNight")
    assert imported.name == "ImportedNight"
    assert "ImportedNight" in restored.list_profiles()

    # 활성 프로필 삭제 시 남은 프로필(Default 우선)로 안전 전환
    next_active = restored.delete_profile("AnimeNight")
    assert next_active == DEFAULT_PROFILE_NAME
    assert "AnimeNight" not in restored.list_profiles()

    # 남은 마지막 프로필까지 삭제해도 Default 프로필 자동 재생성 및 전환
    restored.delete_profile("ImportedNight")
    after_last_delete = restored.delete_profile(DEFAULT_PROFILE_NAME)
    assert after_last_delete == DEFAULT_PROFILE_NAME
    assert DEFAULT_PROFILE_NAME in restored.list_profiles()

    # 커스텀 폰트 존재 시 유지, 유실 시 시스템 기본 폰트 폴백
    font_file = tmp_path / "CustomSub.ttf"
    font_file.write_bytes(b"dummy-font-bytes")
    typo_ok = TypographyConfig(font_family="CustomSub", custom_font_path=str(font_file))
    assert resolve_font_family(typo_ok) == "CustomSub"

    typo_missing = TypographyConfig(font_family="CustomSub", custom_font_path=str(tmp_path / "missing.ttf"))
    assert resolve_font_family(typo_missing) == DEFAULT_SYSTEM_FONT_FAMILY

    # PyInstaller frozen 경로 동작 검증
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "dist" / "VyxLens.exe"))
    assert get_app_base_dir() == (tmp_path / "dist").resolve()


# ---------------------------------------------------------------------------
# 12. Darkroom Filament v1.1 토큰 및 순흑/순백 금지 검증
# ---------------------------------------------------------------------------


def test_darkroom_filament_tokens_and_roi_alpha_rules() -> None:
    theme_source = Path("c:/Projects/VyxLens/vyxlens/theme.py").read_text(encoding="utf-8")
    qss = build_qss()

    # 순흑(#000000) / 순백(#FFFFFF) 전면 배제
    forbidden_re = re.compile(r"#(?:000000|ffffff)\b", re.IGNORECASE)
    assert not forbidden_re.search(theme_source)
    assert not forbidden_re.search(qss)
    for key, value in TOKENS.items():
        assert not forbidden_re.search(value), f"금지 색상 발견: {key}={value}"

    # UI_darkroom v1.1 표준 84토큰 검증
    assert len(CANONICAL_TOKENS) == 84
    assert CANONICAL_TOKENS["--bg-inset"] == "#0E0F12"
    assert CANONICAL_TOKENS["--bg-canvas"] == "#121316"
    assert CANONICAL_TOKENS["--bg-sidebar"] == "#15161A"
    assert CANONICAL_TOKENS["--bg-surface"] == "#18191D"
    assert CANONICAL_TOKENS["--bg-elevated"] == "#1E2026"
    assert CANONICAL_TOKENS["--filament-gold"] == "#F6C453"
    assert CANONICAL_TOKENS["--filament-orange"] == "#F06E35"
    assert CANONICAL_TOKENS["--filament-red"] == "#E5484D"
    assert CANONICAL_TOKENS["--ember-core"] == "#FFF5DC"
    assert CANONICAL_TOKENS["--cta-bg"] == "#F2F3F5"
    assert CANONICAL_TOKENS["--cta-text"] == "#121316"

    # ROI 세팅 및 3상태 자막 오버레이 알파 규격:
    # - ROI 세팅 >= 0.50
    # - 실행 중(active): 0.85~0.95 (기본 0.90)
    # - 일시정지(paused): 0.50~0.75 (기본 0.65)
    # - 중지(stopped): 0.10~0.30 (기본 0.20)
    assert ROI_SETUP_ALPHA_MIN >= 0.50
    assert ROI_SETUP_ALPHA_DEFAULT >= 0.50
    assert float_token("--roi-setup-alpha") >= 0.50

    assert ROI_ACTIVE_ALPHA_MIN == 0.85
    assert 0.85 <= ROI_ACTIVE_ALPHA_DEFAULT <= 0.95
    assert float_token("--roi-active-alpha") == pytest.approx(0.90)

    assert ROI_PAUSED_ALPHA_MIN == 0.50
    assert ROI_PAUSED_ALPHA_MAX == 0.75
    assert 0.50 <= ROI_PAUSED_ALPHA_DEFAULT <= 0.75
    assert float_token("--roi-paused-alpha") == pytest.approx(0.65)

    assert ROI_STOPPED_ALPHA_MIN == 0.10
    assert ROI_STOPPED_ALPHA_MAX == 0.30
    assert 0.10 <= ROI_STOPPED_ALPHA_DEFAULT <= 0.30
    assert float_token("--roi-stopped-alpha") == pytest.approx(0.20)

    assert clamp_setup_alpha(0.10) == 0.50
    assert clamp_setup_alpha(0.75) == 0.75
    assert clamp_active_alpha(0.40) == 0.80
    assert clamp_active_alpha(0.92) == 0.92
    assert clamp_paused_alpha(0.10) == 0.50
    assert clamp_paused_alpha(0.90) == 0.75
    assert clamp_paused_alpha(0.65) == 0.65
    assert clamp_stopped_alpha(0.02) == 0.10
    assert clamp_stopped_alpha(0.80) == 0.30
    assert clamp_stopped_alpha(0.20) == 0.20

    # 헬퍼 정합성
    assert parse_rgba_tuple(ROI_OVERLAY_TOKENS["--roi-setup-bg"]) == (18, 19, 22, 0.55)
    assert snap_border_rect(10, 20, 100, 50, dpr=2.0) == (10.25, 20.25, 99.5, 49.5)
