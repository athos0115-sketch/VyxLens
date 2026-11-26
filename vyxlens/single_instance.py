"""중복 실행 방지(Single Instance Lock) 및 기존 창 활성화 IPC 모듈."""

from __future__ import annotations

import ctypes
import sys
from typing import Any

from PyQt6.QtCore import QCoreApplication, QObject, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

_ERROR_ALREADY_EXISTS = 183
_ACTIVATE_COMMAND = b"ACTIVATE\n"


class SingleInstanceGuard(QObject):
    """Win32 Mutex와 QLocalServer를 결합해 애플리케이션 중복 실행을 차단한다."""

    activate_requested = pyqtSignal()

    def __init__(
        self,
        app_id: str = "com.vyxion.vyxlens",
        server_name: str | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._app_id = app_id
        self._server_name = server_name or app_id.replace(".", "_")
        self._mutex_name = f"Local\\{self._server_name}_mutex"
        self._mutex_handle: Any = None
        self._server: QLocalServer | None = None
        self._acquired: bool = False

    @property
    def is_acquired(self) -> bool:
        return self._acquired

    @property
    def server_name(self) -> str:
        return self._server_name

    def _acquire_win32_mutex(self) -> bool:
        """Windows 환경에서 명명된 Mutex를 획득한다. 이미 존재하면 False를 반환한다."""
        if sys.platform != "win32":
            return True

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, self._mutex_name)
        last_err = ctypes.get_last_error()
        if not handle:
            return True

        if last_err == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False

        self._mutex_handle = handle
        return True

    def _release_win32_mutex(self) -> None:
        if sys.platform == "win32" and self._mutex_handle:
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle(self._mutex_handle)
            finally:
                self._mutex_handle = None

    def _notify_existing_instance(self, timeout_ms: int = 500) -> bool:
        """이미 실행 중인 첫 번째 인스턴스의 QLocalServer에 활성화 신호를 전송한다."""
        socket = QLocalSocket()
        socket.connectToServer(self._server_name)
        if not socket.waitForConnected(timeout_ms):
            return False

        socket.write(_ACTIVATE_COMMAND)
        socket.flush()
        socket.waitForBytesWritten(timeout_ms)
        # 동일 프로세스/이벤트 루프 테스트에서도 서버 측이 연결과 페이로드를 먼저 수신하도록 이벤트 펌프
        app = QCoreApplication.instance()
        if app is not None:
            app.processEvents()
        socket.waitForReadyRead(100)
        socket.disconnectFromServer()
        if socket.state() != QLocalSocket.LocalSocketState.UnconnectedState:
            socket.waitForDisconnected(200)
        return True

    def _handle_new_connection(self) -> None:
        if self._server is None:
            return

        while self._server.hasPendingConnections():
            client = self._server.nextPendingConnection()
            if client is None:
                continue
            client.readyRead.connect(lambda c=client: self._read_client_payload(c))
            client.readChannelFinished.connect(lambda c=client: self._read_client_payload(c))
            client.disconnected.connect(lambda c=client: self._on_client_disconnected(c))
            if client.bytesAvailable() > 0:
                self._read_client_payload(client)

    def _on_client_disconnected(self, client: QLocalSocket) -> None:
        self._read_client_payload(client)
        client.deleteLater()

    def _read_client_payload(self, client: QLocalSocket) -> None:
        if client.bytesAvailable() <= 0:
            return
        raw = bytes(client.readAll()).decode("utf-8", errors="ignore").strip()
        if "ACTIVATE" in raw:
            self.activate_requested.emit()
            client.write(b"OK\n")
            client.flush()
            client.disconnectFromServer()

    def acquire(self) -> bool:
        """단일 인스턴스 잠금을 시도한다. 이미 실행 중이면 기존 인스턴스에 활성화를 요청하고 False를 반환한다."""
        if self._acquired:
            return True

        if not self._acquire_win32_mutex():
            self._notify_existing_instance()
            return False

        # 비-Windows 환경이거나 잔여 소켓이 살아있는 경우 활성 인스턴스 여부를 한 번 더 확인
        if sys.platform != "win32" and self._notify_existing_instance(timeout_ms=150):
            self._release_win32_mutex()
            return False

        QLocalServer.removeServer(self._server_name)
        server = QLocalServer(self)
        server.newConnection.connect(self._handle_new_connection)
        if not server.listen(self._server_name):
            server.deleteLater()
            self._release_win32_mutex()
            self._notify_existing_instance()
            return False

        self._server = server
        self._acquired = True
        return True

    def release(self) -> None:
        """IPC 서버와 Win32 Mutex 자원을 안전하게 해제한다."""
        if self._server is not None:
            try:
                self._server.close()
                self._server.deleteLater()
            finally:
                self._server = None
            QLocalServer.removeServer(self._server_name)

        self._release_win32_mutex()
        self._acquired = False

    def __enter__(self) -> SingleInstanceGuard:
        return self

    def __exit__(self, *_: object) -> None:
        self.release()
