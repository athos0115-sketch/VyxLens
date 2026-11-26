"""VyxLens 로컬 JSON 설정·프로필·사전 영속성 저장소."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from .models import (
    AppConfig,
    CaptureConfig,
    OutputMode,
    ProfileData,
    ROIConfig,
    TranslationConfig,
    TypographyConfig,
)

DEFAULT_PROFILE_NAME = "Default"
DEFAULT_SYSTEM_FONT_FAMILY = "Malgun Gothic"
_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def get_app_base_dir() -> Path:
    """PyInstaller 실행 파일과 개발 환경 모두에서 안전한 기준 디렉터리를 반환한다."""
    if getattr(sys, "frozen", False):
        # 패키징된 exe 실행 시 실행 파일이 위치한 폴더를 영속 데이터 루트로 사용
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_resource_path(*parts: str | Path) -> Path:
    """PyInstaller 번들 리소스(`_MEIPASS`) 또는 프로젝트 루트 기준 리소스 경로를 반환한다."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(getattr(sys, "_MEIPASS")).resolve()
    else:
        base = Path(__file__).resolve().parent.parent
    return base.joinpath(*parts) if parts else base


def resolve_font_family(
    typography: TypographyConfig,
    fallback_family: str = DEFAULT_SYSTEM_FONT_FAMILY,
) -> str:
    """커스텀 폰트 파일 유실을 검사하고, 파일이 없으면 시스템 기본 폰트로 폴백한다."""
    if typography.custom_font_path:
        custom_path = Path(typography.custom_font_path)
        if custom_path.is_file():
            return typography.font_family.strip() or custom_path.stem
        # 등록된 커스텀 폰트 파일이 삭제·이동된 경우 안전하게 시스템 폰트로 폴백
        return fallback_family
    return typography.font_family.strip() or fallback_family


def register_custom_font(
    typography: TypographyConfig,
    fallback_family: str = DEFAULT_SYSTEM_FONT_FAMILY,
) -> str:
    """PyQt6 `QFontDatabase`에 커스텀 폰트를 등록하고 실제 적용할 패밀리명을 반환한다."""
    if not typography.custom_font_path:
        return resolve_font_family(typography, fallback_family=fallback_family)

    custom_path = Path(typography.custom_font_path)
    if not custom_path.is_file():
        return fallback_family

    try:
        from PyQt6.QtGui import QFontDatabase, QGuiApplication
    except ImportError:
        return resolve_font_family(typography, fallback_family=fallback_family)

    if QGuiApplication.instance() is None:
        return resolve_font_family(typography, fallback_family=fallback_family)

    font_id = QFontDatabase.addApplicationFont(str(custom_path))
    if font_id < 0:
        # 손상되었거나 지원하지 않는 폰트 파일이면 기본 시스템 폰트로 폴백
        return fallback_family

    families = QFontDatabase.applicationFontFamilies(font_id)
    if families:
        return families[0]
    return resolve_font_family(typography, fallback_family=fallback_family)


def _sanitize_profile_name(name: str) -> str:
    """프로필 이름을 파일명으로 안전하게 정규화한다."""
    cleaned = _INVALID_FILENAME_CHARS_RE.sub("_", name).strip().strip(".")
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"유효하지 않은 프로필 이름입니다: {name!r}")
    return cleaned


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


def _read_json(path: Path) -> Any:
    """UTF-8 인코딩으로 JSON 파일을 읽는다."""
    with path.open("r", encoding="utf-8") as fp:
        return json.load(fp)


class ConfigStore:
    """`config.json`, `profiles/*.json`, `dictionary.json` 자동 저장·복원 관리자."""

    def __init__(self, base_dir: Path | str | None = None) -> None:
        self.base_dir: Path = (
            Path(base_dir).resolve() if base_dir is not None else get_app_base_dir()
        )
        self.config_path: Path = self.base_dir / "config.json"
        self.profiles_dir: Path = self.base_dir / "profiles"
        self.dictionary_path: Path = self.base_dir / "dictionary.json"

        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.profiles_dir.mkdir(parents=True, exist_ok=True)

        self._ensure_dictionary_file()
        self.config: AppConfig = self._restore_startup_state()

    def _ensure_dictionary_file(self) -> None:
        """사전 파일이 없을 때 기본 구조의 `dictionary.json`을 생성한다."""
        if not self.dictionary_path.exists():
            _atomic_write_json(
                self.dictionary_path,
                {"enabled": True, "entries": {}},
            )

    def _profile_path(self, name: str) -> Path:
        safe_name = _sanitize_profile_name(name)
        return self.profiles_dir / f"{safe_name}.json"

    def _default_profile(self) -> ProfileData:
        return ProfileData(
            name=DEFAULT_PROFILE_NAME,
            rois=[],
            typography=TypographyConfig(),
            capture=CaptureConfig(),
            translation=TranslationConfig(),
            output_mode="overlay",
        )

    def _apply_profile_to_config(self, profile: ProfileData) -> None:
        """프로필 데이터를 현재 `AppConfig`에 복사 적용한다."""
        restored = ProfileData.from_dict(profile.to_dict())
        self.config.active_profile = restored.name
        self.config.rois = restored.rois
        self.config.typography = restored.typography
        self.config.capture = restored.capture
        self.config.translation = restored.translation
        output_mode: OutputMode = (
            "bar" if restored.output_mode == "bar" else "overlay"
        )
        self.config.output_mode = output_mode
        self.config.overlay_pos = restored.overlay_pos
        self.config.overlay_size = restored.overlay_size
        self.config.bar_pos = restored.bar_pos
        self.config.bar_size = restored.bar_size

    def _restore_startup_state(self) -> AppConfig:
        """시작 시 설정을 복원하고 누락된 `Default` 프로필·유효하지 않은 활성 프로필을 보정한다."""
        default_path = self._profile_path(DEFAULT_PROFILE_NAME)
        if not default_path.exists():
            _atomic_write_json(default_path, self._default_profile().to_dict())

        if self.config_path.exists():
            try:
                raw = _read_json(self.config_path)
                if isinstance(raw, dict):
                    loaded = AppConfig.from_dict(raw)
                else:
                    loaded = AppConfig()
            except (OSError, json.JSONDecodeError, ValueError):
                loaded = AppConfig()
        else:
            loaded = AppConfig()

        self.config = loaded

        # 저장된 활성 프로필 파일이 존재하지 않으면 남은 프로필 또는 Default로 안전 전환
        available = self.list_profiles()
        if self.config.active_profile not in available:
            fallback_name = (
                DEFAULT_PROFILE_NAME
                if DEFAULT_PROFILE_NAME in available
                else available[0]
            )
            profile = self.load_profile(fallback_name)
            self._apply_profile_to_config(profile)

        _atomic_write_json(self.config_path, self.config.to_dict())
        return self.config

    def load_config(self) -> AppConfig:
        """디스크에서 최신 `config.json`을 다시 읽어 반환한다."""
        if not self.config_path.exists():
            return self.save_config(AppConfig())
        raw = _read_json(self.config_path)
        self.config = AppConfig.from_dict(raw)
        return self.config

    def save_config(self, config: AppConfig | None = None) -> AppConfig:
        """현재 또는 전달된 `AppConfig`를 즉시 `config.json`에 저장한다."""
        if config is not None:
            self.config = config
        _atomic_write_json(self.config_path, self.config.to_dict())
        return self.config

    def update_config(self, **changes: Any) -> AppConfig:
        """지정된 최상위 설정 필드를 갱신하고 즉시 자동 저장한다."""
        for key, value in changes.items():
            if not hasattr(self.config, key):
                raise AttributeError(f"AppConfig에 존재하지 않는 필드입니다: {key}")
            setattr(self.config, key, value)
        return self.save_config()

    def update_rois(self, rois: list[ROIConfig]) -> AppConfig:
        """다중 ROI 목록을 갱신하고 즉시 자동 저장한다."""
        self.config.rois = [ROIConfig.from_dict(r.to_dict()) for r in rois]
        return self.save_config()

    def update_typography(self, typography: TypographyConfig) -> AppConfig:
        """타이포그래피 설정을 갱신하고 즉시 자동 저장한다."""
        self.config.typography = TypographyConfig.from_dict(typography.to_dict())
        return self.save_config()

    def update_capture(self, capture: CaptureConfig) -> AppConfig:
        """캡처 및 감도 설정을 갱신하고 즉시 자동 저장한다."""
        self.config.capture = CaptureConfig.from_dict(capture.to_dict())
        return self.save_config()

    def update_translation(self, translation: TranslationConfig) -> AppConfig:
        """번역 설정을 갱신하고 즉시 자동 저장한다."""
        self.config.translation = TranslationConfig.from_dict(translation.to_dict())
        return self.save_config()

    def set_output_mode(self, output_mode: OutputMode) -> AppConfig:
        """출력 모드(`overlay` / `bar`)를 변경하고 즉시 자동 저장한다."""
        self.config.output_mode = "bar" if output_mode == "bar" else "overlay"
        return self.save_config()

    def set_emeet_enabled(self, enabled: bool) -> AppConfig:
        """eMeet 노브 전역 연동 활성 상태를 변경하고 즉시 자동 저장한다."""
        self.config.emeet_enabled = bool(enabled)
        return self.save_config()

    def _sync_active_profile_geometry(self) -> None:
        """현재 활성 프로필 파일이 존재하면 오버레이·자막 바 위치/크기를 함께 동기화한다."""
        try:
            profile_path = self._profile_path(self.config.active_profile)
        except ValueError:
            return
        if profile_path.is_file():
            self.save_profile(self.config.active_profile)

    def update_overlay_geometry(
        self, x: int, y: int, width: int, height: int
    ) -> AppConfig:
        """인플레이스 오버레이 위치·크기를 갱신하고 `config.json` 및 활성 프로필에 즉시 저장한다."""
        self.config.overlay_pos = (int(x), int(y))
        self.config.overlay_size = (max(1, int(width)), max(1, int(height)))
        self.save_config()
        self._sync_active_profile_geometry()
        return self.config

    def update_bar_geometry(
        self, x: int, y: int, width: int, height: int
    ) -> AppConfig:
        """분리형 자막 바 위치·크기를 갱신하고 `config.json` 및 활성 프로필에 즉시 저장한다."""
        self.config.bar_pos = (int(x), int(y))
        self.config.bar_size = (max(1, int(width)), max(1, int(height)))
        self.save_config()
        self._sync_active_profile_geometry()
        return self.config

    def list_profiles(self) -> list[str]:
        """`profiles/` 디렉터리에 저장된 프로필 이름 목록을 반환한다."""
        names = [p.stem for p in self.profiles_dir.glob("*.json") if p.is_file()]
        names.sort(key=lambda item: (item != DEFAULT_PROFILE_NAME, item.lower()))
        return names

    def save_profile(
        self,
        name: str,
        profile: ProfileData | None = None,
        *,
        set_active: bool = False,
    ) -> ProfileData:
        """현재 설정 또는 전달된 `ProfileData`를 지정 이름의 프로필 파일로 저장한다."""
        safe_name = _sanitize_profile_name(name)
        if profile is None:
            snapshot = ProfileData(
                name=safe_name,
                rois=[ROIConfig.from_dict(r.to_dict()) for r in self.config.rois],
                typography=TypographyConfig.from_dict(self.config.typography.to_dict()),
                capture=CaptureConfig.from_dict(self.config.capture.to_dict()),
                translation=TranslationConfig.from_dict(self.config.translation.to_dict()),
                output_mode=self.config.output_mode,
                overlay_pos=self.config.overlay_pos,
                overlay_size=self.config.overlay_size,
                bar_pos=self.config.bar_pos,
                bar_size=self.config.bar_size,
            )
        else:
            snapshot = ProfileData.from_dict(profile.to_dict())
            snapshot.name = safe_name

        _atomic_write_json(self._profile_path(safe_name), snapshot.to_dict())
        if set_active:
            self._apply_profile_to_config(snapshot)
            self.save_config()
        return snapshot

    def load_profile(self, name: str) -> ProfileData:
        """지정된 이름의 프로필 JSON을 로드해 반환한다."""
        path = self._profile_path(name)
        if not path.is_file():
            raise FileNotFoundError(f"프로필을 찾을 수 없습니다: {name}")
        raw = _read_json(path)
        profile = ProfileData.from_dict(raw)
        profile.name = _sanitize_profile_name(name)
        return profile

    def switch_profile(self, name: str) -> AppConfig:
        """저장된 프로필을 불러와 활성 프로필로 전환하고 즉시 자동 저장한다."""
        profile = self.load_profile(name)
        self._apply_profile_to_config(profile)
        return self.save_config()

    def export_profile(self, name: str, dest_path: Path | str) -> Path:
        """지정된 프로필을 외부 JSON 파일로 백업 내보내기한다."""
        profile = self.load_profile(name)
        target = Path(dest_path)
        _atomic_write_json(target, profile.to_dict())
        return target

    def import_profile(
        self,
        src_path: Path | str,
        name: str | None = None,
    ) -> ProfileData:
        """외부 JSON 백업 파일에서 프로필을 불러와 저장한다."""
        source = Path(src_path)
        if not source.is_file():
            raise FileNotFoundError(f"가져올 프로필 파일이 없습니다: {source}")
        raw = _read_json(source)
        profile = ProfileData.from_dict(raw)
        target_name = _sanitize_profile_name(name if name is not None else profile.name)
        profile.name = target_name
        _atomic_write_json(self._profile_path(target_name), profile.to_dict())
        return profile

    def delete_profile(self, name: str) -> str:
        """프로필을 삭제한다. 활성 프로필 삭제 시 남은 프로필 또는 `Default`로 안전 전환한다."""
        safe_name = _sanitize_profile_name(name)
        path = self._profile_path(safe_name)
        if not path.is_file():
            raise FileNotFoundError(f"삭제할 프로필이 없습니다: {name}")

        was_active = self.config.active_profile == safe_name
        path.unlink()

        if was_active:
            remaining = self.list_profiles()
            if remaining:
                next_name = (
                    DEFAULT_PROFILE_NAME
                    if DEFAULT_PROFILE_NAME in remaining
                    else remaining[0]
                )
                self.switch_profile(next_name)
            else:
                # 모든 프로필이 삭제된 경우 기본 Default 프로필을 즉시 재생성해 전환
                default_profile = self._default_profile()
                _atomic_write_json(
                    self._profile_path(DEFAULT_PROFILE_NAME),
                    default_profile.to_dict(),
                )
                self._apply_profile_to_config(default_profile)
                self.save_config()

        return self.config.active_profile

    def reset_default_profile(self) -> ProfileData:
        """`Default` 프로필을 초기 기본값으로 재설정하고, 활성 중이면 즉시 반영한다."""
        default_profile = self._default_profile()
        _atomic_write_json(
            self._profile_path(DEFAULT_PROFILE_NAME),
            default_profile.to_dict(),
        )
        if self.config.active_profile == DEFAULT_PROFILE_NAME:
            self._apply_profile_to_config(default_profile)
            self.save_config()
        return default_profile
