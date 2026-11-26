"""Windows OCR(WinRT) 기반 문자 인식 엔진 모듈."""

from __future__ import annotations

import asyncio
import re
import threading
from typing import Any, Callable, Coroutine, Protocol, TypeVar

import numpy as np

from vyxlens.models import OCRResult

_T = TypeVar("_T")

# 일본어 문자(히라가나, 가타카나, CJK 한자) 판별 정규식
_JA_CHAR_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff]")
# ASCII 영숫자/문장부호 경계 판별 (다중 라인 병합 시 공백 삽입 기준)
_ASCII_BOUNDARY_RE = re.compile(r"[A-Za-z0-9.,!?;:'\")\]\-]$")
_ASCII_START_RE = re.compile(r"^[A-Za-z0-9(\[\"'`]")


class OCREngine(Protocol):
    """OCR 엔진 공통 프로토콜."""

    def recognize(
        self,
        image_rgb: np.ndarray,
        language_hint: str = "auto",
        merge_multiline: bool = True,
    ) -> OCRResult:
        """RGB 이미지 배열에서 텍스트를 추출해 OCRResult를 반환한다."""
        ...


def _contains_japanese(text: str) -> bool:
    return bool(_JA_CHAR_RE.search(text))


def _join_segments(segments: list[str]) -> str:
    """세그먼트 목록을 CJK/영문 경계 규칙에 따라 자연스럽게 이어 붙인다."""
    cleaned = [seg.strip() for seg in segments if seg and seg.strip()]
    if not cleaned:
        return ""

    merged = cleaned[0]
    for nxt in cleaned[1:]:
        # 영문/ASCII 문장·단어 연결이면 공백을 두고, 일본어 등 CJK 문맥이면 공백 없이 이어 붙인다.
        if _ASCII_BOUNDARY_RE.search(merged) and _ASCII_START_RE.search(nxt):
            merged = f"{merged} {nxt}"
        else:
            merged = f"{merged}{nxt}"
    return re.sub(r"[ \t]{2,}", " ", merged).strip()


def _merge_ocr_lines(lines: list[str], merge_multiline: bool) -> str:
    """추출된 OCR 라인 목록을 옵션에 따라 단일 문자열 또는 줄바꿈 유지 문자열로 결합한다."""
    cleaned = [line.strip() for line in lines if line and line.strip()]
    if not cleaned:
        return ""
    if not merge_multiline:
        return "\n".join(cleaned)
    return _join_segments(cleaned)


def _run_winrt_async(coro_factory: Callable[[], Coroutine[Any, Any, _T]]) -> _T:
    """현재 스레드의 asyncio 이벤트 루프 유무와 무관하게 WinRT 비동기 작업을 동기 실행한다."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())

    # 이미 실행 중인 이벤트 루프 내부에서 호출된 경우 별도 스레드에서 안전하게 실행
    result_box: list[_T] = []
    error_box: list[BaseException] = []

    def _runner() -> None:
        try:
            result_box.append(asyncio.run(coro_factory()))
        except BaseException as exc:  # pragma: no cover - 예외 전달용
            error_box.append(exc)

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    thread.join()

    if error_box:
        raise error_box[0]
    return result_box[0]


def _normalize_image_to_bgra(image_rgb: np.ndarray) -> tuple[bytes, int, int]:
    """입력 RGB/RGBA/Grayscale NumPy 배열을 WinRT SoftwareBitmap용 BGRA8 바이트로 변환한다."""
    arr = np.asarray(image_rgb)
    if arr.ndim == 2:
        h, w = arr.shape
        if h <= 0 or w <= 0:
            return b"", 0, 0
        rgb = np.stack((arr, arr, arr), axis=-1)
    elif arr.ndim == 3 and arr.shape[2] >= 3:
        h, w, _ = arr.shape
        if h <= 0 or w <= 0:
            return b"", 0, 0
        rgb = arr[:, :, :3]
    else:
        raise ValueError(f"지원하지 않는 이미지 배열 형태입니다: {arr.shape}")

    if rgb.dtype != np.uint8:
        rgb = np.clip(rgb, 0, 255).astype(np.uint8)

    bgra = np.empty((h, w, 4), dtype=np.uint8)
    bgra[:, :, 0] = rgb[:, :, 2]
    bgra[:, :, 1] = rgb[:, :, 1]
    bgra[:, :, 2] = rgb[:, :, 0]
    bgra[:, :, 3] = 255
    return np.ascontiguousarray(bgra).tobytes(), int(w), int(h)


class WinRTOCREngine:
    """Windows 내장 WinRT OCR API를 사용하는 로컬 OCR 엔진."""

    def __init__(
        self,
        ja_candidates: tuple[str, ...] = ("ja", "ja-JP"),
        en_candidates: tuple[str, ...] = ("en-US", "en-GB", "en"),
    ) -> None:
        self._ja_candidates = ja_candidates
        self._en_candidates = en_candidates
        self._engine_cache: dict[str, Any] = {}
        self._winrt_modules: tuple[Any, Any, Any, Any, Any, Any] | None = None

    def _load_winrt(self) -> tuple[Any, Any, Any, Any, Any, Any]:
        """WinRT 관련 모듈을 지연 임포트한다."""
        if self._winrt_modules is None:
            try:
                from winrt.windows.globalization import Language
                from winrt.windows.graphics.imaging import (
                    BitmapAlphaMode,
                    BitmapPixelFormat,
                    SoftwareBitmap,
                )
                from winrt.windows.media.ocr import OcrEngine
                from winrt.windows.storage.streams import DataWriter
            except ImportError as exc:
                raise RuntimeError(
                    "WinRT OCR 패키지가 설치되어 있지 않습니다. "
                    "`winrt-Windows.Media.Ocr` 및 관련 패키지를 확인하세요."
                ) from exc

            self._winrt_modules = (
                Language,
                BitmapAlphaMode,
                BitmapPixelFormat,
                SoftwareBitmap,
                OcrEngine,
                DataWriter,
            )
        return self._winrt_modules

    def available_languages(self) -> list[str]:
        """시스템에 설치된 Windows OCR 인식 언어 태그 목록을 반환한다."""
        _, _, _, _, OcrEngine, _ = self._load_winrt()
        return [str(lang.language_tag) for lang in OcrEngine.available_recognizer_languages]

    def _resolve_engine(self, bucket: str) -> tuple[Any | None, str]:
        """요청된 언어 버킷('ja' 또는 'en')에 맞는 WinRT OcrEngine을 생성·캐시한다."""
        if bucket in self._engine_cache:
            return self._engine_cache[bucket]

        Language, _, _, _, OcrEngine, _ = self._load_winrt()
        candidates = self._ja_candidates if bucket == "ja" else self._en_candidates
        available = self.available_languages()

        # 명시 후보 우선 시도 후, 동일 접두사의 설치된 언어 태그 탐색
        ordered_tags: list[str] = list(candidates)
        for tag in available:
            if tag.lower().startswith(bucket.lower()) and tag not in ordered_tags:
                ordered_tags.append(tag)

        for tag in ordered_tags:
            try:
                lang_obj = Language(tag)
                if OcrEngine.is_language_supported(lang_obj):
                    engine = OcrEngine.try_create_from_language(lang_obj)
                    if engine is not None:
                        resolved_tag = str(engine.recognizer_language.language_tag)
                        self._engine_cache[bucket] = (engine, resolved_tag)
                        return engine, resolved_tag
            except Exception:
                continue

        self._engine_cache[bucket] = (None, "")
        return None, ""

    def _fallback_profile_engine(self) -> tuple[Any | None, str]:
        """언어별 생성 실패 시 사용자 프로필 기본 언어 OCR 엔진을 시도한다."""
        if "_profile" in self._engine_cache:
            return self._engine_cache["_profile"]

        _, _, _, _, OcrEngine, _ = self._load_winrt()
        engine = OcrEngine.try_create_from_user_profile_languages()
        tag = str(engine.recognizer_language.language_tag) if engine is not None else ""
        self._engine_cache["_profile"] = (engine, tag)
        return engine, tag

    def _create_software_bitmap(self, bgra_bytes: bytes, width: int, height: int) -> Any:
        """BGRA8 바이트 버퍼로 WinRT SoftwareBitmap을 생성한다."""
        _, BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap, _, DataWriter = self._load_winrt()

        writer = DataWriter()
        writer.write_bytes(bgra_bytes)
        ibuffer = writer.detach_buffer()
        return SoftwareBitmap.create_copy_from_buffer(
            ibuffer,
            BitmapPixelFormat.BGRA8,
            width,
            height,
            BitmapAlphaMode.PREMULTIPLIED,
        )

    def _recognize_with_engine(
        self,
        engine: Any,
        bgra_bytes: bytes,
        width: int,
        height: int,
    ) -> list[str]:
        """지정된 WinRT OcrEngine으로 비동기 OCR을 실행해 라인 목록을 반환한다."""

        async def _do_ocr() -> list[str]:
            bitmap = self._create_software_bitmap(bgra_bytes, width, height)
            result = await engine.recognize_async(bitmap)
            lines: list[str] = []
            for line in result.lines:
                words = getattr(line, "words", None)
                if words:
                    # WinRT가 일본어 단어 사이에도 공백을 삽입하므로 words 단위로 재조합해 CJK 공백을 제거한다.
                    line_text = _join_segments([str(word.text) for word in words])
                else:
                    line_text = str(line.text).strip()
                if line_text:
                    lines.append(line_text)
            if not lines and getattr(result, "text", ""):
                raw_text = str(result.text).strip()
                if raw_text:
                    lines = [raw_text]
            return lines

        return _run_winrt_async(_do_ocr)

    def recognize(
        self,
        image_rgb: np.ndarray,
        language_hint: str = "auto",
        merge_multiline: bool = True,
    ) -> OCRResult:
        """RGB 이미지에서 일본어 또는 영어 자막 텍스트를 인식한다."""
        bgra_bytes, width, height = _normalize_image_to_bgra(image_rgb)
        if width <= 0 or height <= 0 or not bgra_bytes:
            return OCRResult(text="", lines=[], language="", confidence=0.0)

        hint_norm = (language_hint or "auto").strip().lower()
        ja_engine, _ = self._resolve_engine("ja")
        en_engine, _ = self._resolve_engine("en")

        if hint_norm.startswith("ja"):
            target_engine = ja_engine
            target_lang = "ja"
        elif hint_norm.startswith("en"):
            target_engine = en_engine
            target_lang = "en"
        else:
            # auto 모드: 일본어 엔진이 가용하면 먼저 시도하고, 일본어 문자가 없으면 영어 엔진으로 정밀 재인식한다.
            if ja_engine is not None:
                ja_lines = self._recognize_with_engine(ja_engine, bgra_bytes, width, height)
                ja_merged = _merge_ocr_lines(ja_lines, merge_multiline)
                if ja_merged and _contains_japanese(ja_merged):
                    return OCRResult(
                        text=ja_merged,
                        lines=ja_lines,
                        language="ja",
                        confidence=1.0,
                    )
                if en_engine is not None:
                    en_lines = self._recognize_with_engine(en_engine, bgra_bytes, width, height)
                    en_merged = _merge_ocr_lines(en_lines, merge_multiline)
                    if en_merged:
                        resolved = "ja" if _contains_japanese(en_merged) else "en"
                        return OCRResult(
                            text=en_merged,
                            lines=en_lines,
                            language=resolved,
                            confidence=1.0,
                        )
                if ja_merged:
                    return OCRResult(
                        text=ja_merged,
                        lines=ja_lines,
                        language="en",
                        confidence=1.0,
                    )
                return OCRResult(text="", lines=[], language="", confidence=0.0)

            target_engine = en_engine
            target_lang = "en"

        if target_engine is None:
            fallback_engine, fallback_tag = self._fallback_profile_engine()
            if fallback_engine is None:
                raise RuntimeError(
                    f"요청된 OCR 언어({language_hint})에 대한 Windows OCR 엔진을 초기화할 수 없습니다."
                )
            target_engine = fallback_engine
            target_lang = "ja" if fallback_tag.lower().startswith("ja") else "en"

        lines = self._recognize_with_engine(target_engine, bgra_bytes, width, height)
        merged_text = _merge_ocr_lines(lines, merge_multiline)
        if not merged_text:
            return OCRResult(text="", lines=[], language="", confidence=0.0)

        detected_lang = "ja" if _contains_japanese(merged_text) else target_lang
        return OCRResult(
            text=merged_text,
            lines=lines,
            language=detected_lang,
            confidence=1.0,
        )
