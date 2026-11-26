"""VyxLens 데스크톱 실시간 자막 번역기 진입점."""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
import tempfile
from pathlib import Path
from typing import Sequence

from vyxlens.config_store import ConfigStore
from vyxlens.single_instance import SingleInstanceGuard
from vyxlens.theme import apply_dpi_and_fonts, build_qss, load_app_icon


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """CLI 실행 옵션을 파싱한다."""
    parser = argparse.ArgumentParser(
        prog="vyxlens",
        description="VyxLens 실시간 자막 OCR·번역 데스크톱 유틸리티",
    )
    parser.add_argument(
        "--test-mode",
        action="store_true",
        help="GUI 데드락 방지를 위해 초기화 후 250ms 뒤 자동 종료합니다.",
    )
    parser.add_argument(
        "--offscreen",
        action="store_true",
        help="QT_QPA_PLATFORM=offscreen 모드로 실행합니다.",
    )
    parser.add_argument(
        "--allow-multi",
        action="store_true",
        help="단일 인스턴스 잠금을 우회하여 다중 실행을 허용합니다.",
    )
    parser.add_argument(
        "--base-dir",
        type=str,
        default=None,
        help="설정·프로필·사전 JSON 저장 루트 디렉터리를 지정합니다.",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Sequence[str] | None = None) -> int:
    """VyxLens PyQt6 애플리케이션을 초기화하고 이벤트 루프를 실행한다."""
    args = parse_args(argv)
    if args.offscreen:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import QApplication

    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("com.vyxion.vyxlens")
        except Exception:
            pass

    # QApplication 생성 전에 PassThrough DPI 라운딩 정책을 먼저 고정
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    qt_argv = [sys.argv[0]] if sys.argv else ["vyxlens"]
    app = QApplication(qt_argv)
    app.setApplicationName("VyxLens")
    app.setOrganizationName("Vyxion")
    apply_dpi_and_fonts(app)
    app_icon = load_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)
    app.setStyleSheet(build_qss())

    guard: SingleInstanceGuard | None = None
    if args.test_mode:
        # 테스트 실행 간 및 실사용 인스턴스와의 충돌을 피하기 위해 격리된 인스턴스 키 사용
        guard = SingleInstanceGuard(
            app_id=f"com.vyxion.vyxlens.test.{os.getpid()}",
            server_name=f"vyxlens_test_{os.getpid()}",
        )
        guard.acquire()
    elif not args.allow_multi:
        guard = SingleInstanceGuard()
        if not guard.acquire():
            return 0

    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    base_dir: Path | None = Path(args.base_dir).resolve() if args.base_dir else None
    if args.test_mode and base_dir is None:
        # --test-mode 실행 시 프로젝트 루트에 테스트용 JSON 파일이 남지 않도록 임시 디렉터리 사용
        temp_dir = tempfile.TemporaryDirectory(prefix="vyxlens_test_")
        base_dir = Path(temp_dir.name)

    from vyxlens.app import VyxLensController

    store = ConfigStore(base_dir=base_dir)
    controller = VyxLensController(
        store,
        single_instance_guard=guard,
        enable_win32_hooks=not args.test_mode,
        start_capture=not args.test_mode,
        auto_start=False,
    )
    app.aboutToQuit.connect(controller.shutdown)
    controller.start()

    if args.test_mode:
        QTimer.singleShot(250, app.quit)

    try:
        return int(app.exec())
    finally:
        controller.shutdown()
        app.processEvents()
        if guard is not None:
            guard.release()
        if temp_dir is not None:
            temp_dir.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
