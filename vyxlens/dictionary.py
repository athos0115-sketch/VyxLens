"""VyxLens 사용자 정의 단어·숙어 사전 관리 및 최장 일치 치환 엔진."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

_ASCII_WORD_CHAR_RE = re.compile(r"^[A-Za-z0-9_]$")
_VXTERM_PLACEHOLDER_RE = re.compile(r"^VXTERM(\d+)$")


def _atomic_write_json(target_path: Path, payload: Any) -> None:
    """동일 디렉터리 임시 파일에 UTF-8 JSON을 기록한 뒤 원자적으로 교체한다."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.stem}_",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _build_term_pattern_fragment(term: str) -> str:
    """영숫자 경계를 존중하면서 일본어·특수문자 부분 문자열도 안전하게 매칭할 정규식 조각을 생성한다."""
    escaped = re.escape(term)
    prefix = r"(?<![A-Za-z0-9_])" if _ASCII_WORD_CHAR_RE.match(term[0]) else ""
    suffix = r"(?![A-Za-z0-9_])" if _ASCII_WORD_CHAR_RE.match(term[-1]) else ""
    return f"{prefix}{escaped}{suffix}"


class DictionaryManager:
    """`dictionary.json` CRUD 및 번역 전후 최장 일치 플레이스홀더 보호 관리자."""

    def __init__(self, dict_path: Path | str, auto_save: bool = True) -> None:
        self.dict_path: Path = Path(dict_path)
        self.auto_save: bool = auto_save
        self._enabled: bool = True
        self._entries: dict[str, str] = {}
        self._version: int = 0
        self._compiled_pattern: re.Pattern[str] | None = None

        if self.dict_path.exists():
            self.load()
        elif self.auto_save:
            self.save()

    @property
    def version(self) -> int:
        """사전 내용 또는 활성화 상태 변경 시 증가하는 버전 번호(캐시 무효화용)."""
        return self._version

    def _invalidate_pattern(self) -> None:
        self._compiled_pattern = None
        self._version += 1

    def _get_pattern(self) -> re.Pattern[str] | None:
        """키 길이 내림차순으로 정렬된 최장 일치 정규식을 컴파일·캐시한다."""
        if not self._entries:
            return None
        if self._compiled_pattern is None:
            # 숙어·복합어가 단일 단어보다 먼저 매칭되도록 키 길이 내림차순 정렬
            sorted_keys = sorted(self._entries.keys(), key=lambda k: (-len(k), k))
            fragments = [_build_term_pattern_fragment(key) for key in sorted_keys]
            self._compiled_pattern = re.compile("|".join(fragments))
        return self._compiled_pattern

    def load(self) -> None:
        """UTF-8 JSON 파일에서 사전 데이터를 로드한다. 평면(`{"원문": "치환어"}`) 포맷도 허용한다."""
        if not self.dict_path.exists():
            self._enabled = True
            self._entries = {}
            self._invalidate_pattern()
            return

        with self.dict_path.open("r", encoding="utf-8") as fp:
            raw = json.load(fp)

        if not isinstance(raw, dict):
            raise ValueError(f"사전 JSON 최상위 객체는 dict여야 합니다: {self.dict_path}")

        loaded_entries: dict[str, str] = {}
        if "entries" in raw and isinstance(raw["entries"], dict):
            enabled = bool(raw.get("enabled", True))
            source_map = raw["entries"]
        else:
            # 외부에서 단순 {"원문": "치환어"} 평면 JSON을 가져온 경우도 안전하게 수용
            enabled = bool(raw["enabled"]) if isinstance(raw.get("enabled"), bool) else True
            source_map = {
                k: v
                for k, v in raw.items()
                if not (k == "enabled" and isinstance(v, bool))
            }

        for raw_key, raw_val in source_map.items():
            key = str(raw_key).strip()
            if key:
                loaded_entries[key] = str(raw_val)

        self._enabled = enabled
        self._entries = loaded_entries
        self._invalidate_pattern()

    def save(self) -> None:
        """현재 사전을 표준 구조(`enabled`, `entries`)의 UTF-8 JSON으로 저장한다."""
        payload = {
            "enabled": self._enabled,
            "entries": self._entries,
        }
        _atomic_write_json(self.dict_path, payload)

    def add_entry(self, source: str, target: str) -> None:
        """사전에 `원문 -> 치환어` 항목을 추가한다."""
        key = source.strip()
        if not key:
            raise ValueError("사전 원문(source)은 비어 있을 수 없습니다.")
        self._entries[key] = str(target)
        self._invalidate_pattern()
        if self.auto_save:
            self.save()

    def update_entry(self, source: str, target: str) -> None:
        """기존 사전 항목의 치환어를 갱신한다(없으면 새로 등록)."""
        key = source.strip()
        if not key:
            raise ValueError("사전 원문(source)은 비어 있을 수 없습니다.")
        self._entries[key] = str(target)
        self._invalidate_pattern()
        if self.auto_save:
            self.save()

    def remove_entry(self, source: str) -> bool:
        """사전에서 지정된 원문 항목을 삭제한다. 삭제 성공 여부를 반환한다."""
        key = source.strip()
        if key not in self._entries:
            return False
        del self._entries[key]
        self._invalidate_pattern()
        if self.auto_save:
            self.save()
        return True

    def list_entries(self) -> dict[str, str]:
        """등록된 모든 사전 항목의 사본을 반환한다."""
        return dict(self._entries)

    def set_enabled(self, enabled: bool) -> None:
        """사전 적용 활성화 여부를 변경한다."""
        normalized = bool(enabled)
        if normalized != self._enabled:
            self._enabled = normalized
            self._version += 1
            if self.auto_save:
                self.save()

    def is_enabled(self) -> bool:
        """사전 적용 활성화 여부를 반환한다."""
        return self._enabled

    def apply_pre_translation(self, text: str) -> tuple[str, dict[str, str]]:
        """번역 전 원문에서 사전 항목을 최장 일치 순으로 플레이스홀더(`VXTERM0`, ...)로 마스킹한다."""
        if not self._enabled or not self._entries or not text:
            return text, {}

        pattern = self._get_pattern()
        if pattern is None:
            return text, {}

        term_to_placeholder: dict[str, str] = {}
        placeholder_map: dict[str, str] = {}
        counter = 0

        def _replace(match: re.Match[str]) -> str:
            nonlocal counter
            matched_term = match.group(0)
            if matched_term in term_to_placeholder:
                return term_to_placeholder[matched_term]

            # 원문에 우연히 포함된 토큰과의 충돌을 회피하며 결정적 ASCII 플레이스홀더 할당
            while True:
                candidate = f"VXTERM{counter}"
                counter += 1
                if candidate not in text and candidate not in placeholder_map:
                    break

            term_to_placeholder[matched_term] = candidate
            placeholder_map[candidate] = self._entries[matched_term]
            return candidate

        masked_text = pattern.sub(_replace, text)
        return masked_text, placeholder_map

    def restore_placeholders(
        self,
        translated_text: str,
        placeholder_map: dict[str, str],
    ) -> str:
        """번역 결과에 남아 있는 플레이스홀더를 최종 치환어로 복원한다."""
        if not translated_text or not placeholder_map:
            return translated_text

        result = translated_text
        # VXTERM1이 VXTERM10의 접두사로 오인 치환되지 않도록 긴 플레이스홀더부터 복원
        sorted_items = sorted(
            placeholder_map.items(),
            key=lambda kv: (-len(kv[0]), kv[0]),
        )
        for placeholder, target in sorted_items:
            vx_match = _VXTERM_PLACEHOLDER_RE.match(placeholder)
            if vx_match is not None:
                index_str = vx_match.group(1)
                # 로컬 NMT 엔진이 대소문자 변경이나 내부 공백을 삽입해도 안전하게 복원
                restore_re = re.compile(
                    rf"(?<![A-Za-z0-9_])VXTERM\s*{re.escape(index_str)}(?!\d)",
                    re.IGNORECASE,
                )
                result = restore_re.sub(lambda _m, rep=target: rep, result)
            else:
                result = re.sub(
                    re.escape(placeholder),
                    lambda _m, rep=target: rep,
                    result,
                )
        return result

    def apply_direct(self, text: str) -> str:
        """사전 항목을 원문에서 치환어로 1회 직접 치환한다(이중 치환 방지)."""
        if not self._enabled or not self._entries or not text:
            return text

        pattern = self._get_pattern()
        if pattern is None:
            return text

        return pattern.sub(lambda match: self._entries[match.group(0)], text)
