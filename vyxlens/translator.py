"""VyxLens 언어 자동 판별, Argos 로컬 오프라인 번역, 히스토리 및 번역 파이프라인."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from .dictionary import DictionaryManager
from .models import HistoryEntry, LanguageMode

# 일본어 히라가나, 가타카나, CJK 한자 영역 정규식
_JA_CHAR_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff]")
_HORIZONTAL_WS_RE = re.compile(r"[ \t\u00a0]+")
_HAS_TRANSLATABLE_CHAR_RE = re.compile(r"[^\W_]", re.UNICODE)


class TranslationUnavailableError(RuntimeError):
    """오프라인 번역 모델(Argos Translate)이 설치되지 않았거나 사용할 수 없을 때 발생한다."""


def detect_source_language(text: str) -> Literal["ja", "en"]:
    """입력 텍스트의 문자 특성을 판별해 일본어(`ja`) 또는 영어(`en`)를 반환한다."""
    if _JA_CHAR_RE.search(text):
        return "ja"
    return "en"


def _normalize_text(text: str) -> str:
    """줄바꿈 구조는 보존하면서 불필요한 수평 공백과 앞뒤 여백을 정리한다."""
    if not text:
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cleaned_lines = [_HORIZONTAL_WS_RE.sub(" ", line).strip() for line in lines]
    non_empty = [line for line in cleaned_lines if line]
    return "\n".join(non_empty).strip()


def _normalize_lang_code(code: str) -> str:
    """`en-US`, `ja_JP` 같은 언어 코드를 기본 ISO 639-1 소문자 코드로 정규화한다."""
    return code.strip().replace("_", "-").split("-", 1)[0].lower()


@runtime_checkable
class TranslatorBackend(Protocol):
    """번역 엔진 백엔드 인터페이스."""

    def translate(self, text: str, source_lang: str, target_lang: str = "ko") -> str: ...

    def is_available(self, source_lang: str, target_lang: str = "ko") -> bool: ...


class ArgosLocalTranslator:
    """`argostranslate` 기반 오프라인 로컬 번역기(`en->ko`, `ja->ko` 직통 또는 `ja->en->ko` 2-hop)."""

    def __init__(self, models_dir: Path | str | None = None) -> None:
        self.models_dir: Path | None = Path(models_dir) if models_dir is not None else None

    def _import_argos_translate(self) -> Any:
        """샌드박스·권한 제한 환경에서 `~/.local` 생성 실패 시 임시 XDG 경로로 폴백해 임포트한다."""
        if "argostranslate.translate" in sys.modules:
            return sys.modules["argostranslate.translate"]

        if self.models_dir is not None:
            os.environ.setdefault("ARGOS_PACKAGES_DIR", str(self.models_dir))

        try:
            import argostranslate.translate as argos_translate
            return argos_translate
        except PermissionError:
            # argostranslate.settings 임포트 도중 실패한 불완전 모듈 상태를 정리
            for mod_name in list(sys.modules.keys()):
                if mod_name == "argostranslate" or mod_name.startswith("argostranslate."):
                    sys.modules.pop(mod_name, None)

            fallback_root = Path(tempfile.gettempdir()) / "vyxlens_argos"
            os.environ.setdefault("XDG_DATA_HOME", str(fallback_root / "data"))
            os.environ.setdefault("XDG_CONFIG_HOME", str(fallback_root / "config"))
            os.environ.setdefault("XDG_CACHE_HOME", str(fallback_root / "cache"))
            try:
                import argostranslate.translate as argos_translate
                return argos_translate
            except (ImportError, OSError) as exc:
                raise TranslationUnavailableError(
                    "argostranslate 오프라인 번역 엔진을 초기화할 수 없습니다. "
                    "설치 상태 및 언어 패키지 경로 권한을 확인하세요."
                ) from exc
        except ImportError as exc:
            raise TranslationUnavailableError(
                "argostranslate 패키지가 설치되어 있지 않습니다. "
                "가상환경에서 `pip install argostranslate` 실행 후 언어 패키지를 설치하세요."
            ) from exc
        except OSError as exc:
            raise TranslationUnavailableError(
                f"argostranslate 초기화 중 파일 시스템 오류가 발생했습니다: {exc}"
            ) from exc

    def _get_installed_languages(self) -> list[Any]:
        argos_translate = self._import_argos_translate()
        return list(argos_translate.get_installed_languages())

    def _resolve_chain(
        self,
        source_lang: str,
        target_lang: str,
    ) -> list[Any]:
        """설치된 Argos 언어 목록에서 직통 또는 `ja->en->ko` 2-hop 번역 체인을 탐색한다."""
        src_code = _normalize_lang_code(source_lang)
        tgt_code = _normalize_lang_code(target_lang)
        if src_code == tgt_code:
            return []

        installed = self._get_installed_languages()
        lang_by_code: dict[str, Any] = {}
        for lang in installed:
            code = _normalize_lang_code(getattr(lang, "code", ""))
            if code and code not in lang_by_code:
                lang_by_code[code] = lang

        src_obj = lang_by_code.get(src_code)
        tgt_obj = lang_by_code.get(tgt_code)
        if src_obj is not None and tgt_obj is not None:
            direct = src_obj.get_translation(tgt_obj)
            if direct is not None:
                return [direct]

            # ja->ko 직통 모델이 없을 경우 ja->en->ko 2단계 피벗 경로를 자동 탐색
            if src_code == "ja" and tgt_code == "ko":
                en_obj = lang_by_code.get("en")
                if en_obj is not None:
                    hop1 = src_obj.get_translation(en_obj)
                    hop2 = en_obj.get_translation(tgt_obj)
                    if hop1 is not None and hop2 is not None:
                        return [hop1, hop2]

        installed_codes = sorted(lang_by_code.keys())
        raise TranslationUnavailableError(
            f"오프라인 Argos 번역 모델을 찾을 수 없습니다 ({src_code} -> {tgt_code}). "
            f"현재 설치된 언어: {installed_codes or '없음'}. "
            "`argostranslate.package.update_package_index()` 후 "
            "`en->ko` 및 `ja->ko`(또는 `ja->en`) 패키지를 설치해 주세요."
        )

    def is_available(self, source_lang: str, target_lang: str = "ko") -> bool:
        """지정된 언어 쌍의 오프라인 번역 가능 여부를 반환한다."""
        src_code = _normalize_lang_code(source_lang)
        tgt_code = _normalize_lang_code(target_lang)
        if src_code == tgt_code:
            return True
        try:
            chain = self._resolve_chain(src_code, tgt_code)
            return len(chain) > 0
        except TranslationUnavailableError:
            return False

    def translate(self, text: str, source_lang: str, target_lang: str = "ko") -> str:
        """오프라인 Argos 모델로 텍스트를 번역한다."""
        if not text:
            return ""
        src_code = _normalize_lang_code(source_lang)
        tgt_code = _normalize_lang_code(target_lang)
        if src_code == tgt_code:
            return text

        chain = self._resolve_chain(src_code, tgt_code)
        result = text
        for step in chain:
            result = str(step.translate(result))
        return result


class HistoryBuffer:
    """일시정지 상태에서 과거·다음 자막을 탐색하기 위한 고정 크기 세션 히스토리 버퍼."""

    def __init__(self, max_history: int = 200) -> None:
        self.max_history: int = max(1, int(max_history))
        self._entries: list[HistoryEntry] = []
        self._cursor: int = -1

    def __len__(self) -> int:
        return len(self._entries)

    def append(self, entry: HistoryEntry) -> None:
        """새 번역 항목을 추가하고 커서를 최신 항목으로 이동한다."""
        self._entries.append(entry)
        if len(self._entries) > self.max_history:
            overflow = len(self._entries) - self.max_history
            del self._entries[:overflow]
        self._cursor = len(self._entries) - 1

    def get_all(self) -> list[HistoryEntry]:
        """보관 중인 전체 히스토리 목록 사본을 반환한다."""
        return list(self._entries)

    def get_at(self, index: int) -> HistoryEntry | None:
        """지정 인덱스의 히스토리 항목을 반환한다(범위 초과 시 `None`)."""
        if 0 <= index < len(self._entries):
            return self._entries[index]
        return None

    def current(self) -> HistoryEntry | None:
        """현재 탐색 커서가 가리키는 히스토리 항목을 반환한다."""
        return self.get_at(self._cursor)

    def step_prev(self) -> HistoryEntry | None:
        """커서를 이전 자막으로 한 단계 이동하고 해당 항목을 반환한다."""
        if not self._entries:
            return None
        self._cursor = max(0, self._cursor - 1)
        return self._entries[self._cursor]

    def step_next(self) -> HistoryEntry | None:
        """커서를 다음 자막으로 한 단계 이동하고 해당 항목을 반환한다."""
        if not self._entries:
            return None
        self._cursor = min(len(self._entries) - 1, self._cursor + 1)
        return self._entries[self._cursor]

    def clear(self) -> None:
        """세션 히스토리와 탐색 커서를 초기화한다."""
        self._entries.clear()
        self._cursor = -1


def _has_translatable_content(masked_text: str, placeholder_map: dict[str, str]) -> bool:
    """플레이스홀더를 제외한 나머지 텍스트에 실제 번역할 문자가 남아 있는지 확인한다."""
    remaining = masked_text
    for placeholder in sorted(placeholder_map.keys(), key=len, reverse=True):
        remaining = remaining.replace(placeholder, "")
    return bool(_HAS_TRANSLATABLE_CHAR_RE.search(remaining))


class TranslationPipeline:
    """사전 최장 일치 보호 + 캐시 + 로컬 번역 + 세션 히스토리를 결합한 통합 파이프라인."""

    def __init__(
        self,
        dictionary: DictionaryManager,
        backend: TranslatorBackend | None = None,
        *,
        language_mode: LanguageMode = "auto",
        target_language: str = "ko",
        use_dictionary: bool = True,
        max_history: int = 200,
        history: HistoryBuffer | None = None,
    ) -> None:
        self.dictionary: DictionaryManager = dictionary
        self.backend: TranslatorBackend = (
            backend if backend is not None else ArgosLocalTranslator()
        )
        self.language_mode: LanguageMode = language_mode
        self.target_language: str = target_language
        self.use_dictionary: bool = use_dictionary
        self.history: HistoryBuffer = (
            history if history is not None else HistoryBuffer(max_history=max_history)
        )
        self._cache: dict[tuple[str, str, str], str] = {}
        self._last_dict_state: tuple[bool, int] = self._current_dict_state()

    def _current_dict_state(self) -> tuple[bool, int]:
        dict_active = self.use_dictionary and self.dictionary.is_enabled()
        return (dict_active, self.dictionary.version if dict_active else 0)

    def _sync_cache_with_dictionary(self) -> bool:
        """사전 편집·토글 변경을 감지해 오래된 번역 캐시를 즉시 무효화한다."""
        current_state = self._current_dict_state()
        if current_state != self._last_dict_state:
            self._cache.clear()
            self._last_dict_state = current_state
        return current_state[0]

    def clear_cache(self) -> None:
        """인메모리 번역 캐시를 수동으로 비운다."""
        self._cache.clear()

    def set_language_mode(self, language_mode: LanguageMode) -> None:
        """번역 언어 라우팅 모드(`auto`, `ja`, `en`)를 변경한다."""
        self.language_mode = language_mode

    def set_use_dictionary(self, enabled: bool) -> None:
        """파이프라인의 사전 결합 사용 여부를 변경한다."""
        self.use_dictionary = bool(enabled)

    def _record_history(
        self,
        raw_text: str,
        translated_text: str,
        source_lang: str,
        roi_id: str | None = None,
    ) -> None:
        last_entries = self.history.get_all()
        if last_entries:
            last = last_entries[-1]
            if (
                last.raw_text == raw_text
                and last.translated_text == translated_text
                and last.source_language == source_lang
            ):
                return
        self.history.append(
            HistoryEntry(
                raw_text=raw_text,
                translated_text=translated_text,
                source_language=source_lang,
                roi_id=roi_id,
                timestamp=time.time(),
            )
        )

    def translate(
        self,
        text: str,
        *,
        language_mode: LanguageMode | None = None,
        roi_id: str | None = None,
    ) -> tuple[str, Literal["ja", "en"]]:
        """원문 자막을 정규화·언어 판별·사전 보호·번역·복원 후 `(번역문, 감지언어)`를 반환한다."""
        normalized = _normalize_text(text)
        if not normalized:
            return "", "en"

        effective_mode: LanguageMode = (
            language_mode if language_mode is not None else self.language_mode
        )
        source_lang: Literal["ja", "en"] = (
            effective_mode
            if effective_mode in ("ja", "en")
            else detect_source_language(normalized)
        )

        dict_active = self._sync_cache_with_dictionary()
        cache_key = (source_lang, self.target_language, normalized)
        if cache_key in self._cache:
            cached_translation = self._cache[cache_key]
            self._record_history(normalized, cached_translation, source_lang, roi_id=roi_id)
            return cached_translation, source_lang

        if dict_active:
            masked_text, placeholder_map = self.dictionary.apply_pre_translation(normalized)
        else:
            masked_text, placeholder_map = normalized, {}

        # 플레이스홀더 외 번역할 원문이 남아 있을 때만 번역 백엔드를 호출
        if _has_translatable_content(masked_text, placeholder_map):
            translated_masked = self.backend.translate(
                masked_text,
                source_lang,
                self.target_language,
            )
        else:
            translated_masked = masked_text

        translated = (
            self.dictionary.restore_placeholders(translated_masked, placeholder_map)
            if placeholder_map
            else translated_masked
        )

        self._cache[cache_key] = translated
        self._record_history(normalized, translated, source_lang, roi_id=roi_id)
        return translated, source_lang
