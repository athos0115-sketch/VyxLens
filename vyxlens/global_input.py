"""eMeet 노브 푸시 전역 감지 및 포커스 비변경 미디어 키(VK_MEDIA_PLAY_PAUSE) 송출 모듈.

주의 및 아키텍처 메모 (eMeet 노브 / 음소거 충돌):
1. 외부 리매퍼 및 제조사 소프트웨어 충돌:
   - `NEXUS Remapper`와 동시에 실행되면 동일한 HID Consumer Control 패킷을 중복 가로채거나
     가상 키를 이중 주입(double key injection)해 재생/일시정지가 두 번 토글될 수 있다.
   - `eMeetLink`가 실행 중이면 장치 펌웨어·드라이버 레벨의 음소거 상태 동기화가 개입해
     OS 볼륨 음소거가 함께 전환될 수 있다.
2. `WM_INPUT`(`RIDEV_INPUTSINK`)의 수동적 특성 한계:
   - Win32 RawInput(`WM_INPUT`)은 커널/OS 입력 파이프라인을 가로채어 차단(consume)할 수 없는
     수동적(passive) 관찰 API이다. 따라서 장치가 `VK_VOLUME_MUTE`를 우회해 커널 HID 또는
     `eMeetLink` 경로로 직접 OS 음소거를 변경하는 경우 `WM_INPUT`만으로는 차단할 수 없다.
   - 본 모듈은 `WH_KEYBOARD_LL`로 `VK_VOLUME_MUTE`를 선제 차단하고, 공유 180ms 디바운스로
     `0x00E2`와 `VK_VOLUME_MUTE` 중복 발화를 막으며, 필요 시 `detect_emeet_conflicts()` 경고 및
     선택적 CoreAudio `AudioMuteGuard` 폴백 복원으로 충돌을 최소화한다.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import functools
import sys
import threading
import time
from typing import Any, Callable, Iterable

from PyQt6.QtCore import QObject, pyqtSignal

VK_MEDIA_PLAY_PAUSE = 0xB3
VK_VOLUME_MUTE = 0xAD
EMEET_VENDOR_IDS: tuple[int, ...] = (0x328F, 0x2B24, 0x0483)
CONSUMER_USAGE_MUTE = 0x00E2
DEFAULT_DEBOUNCE_MS = 180

_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002

_HWND_MESSAGE = -3
_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_QUIT = 0x0012
_WM_INPUT = 0x00FF
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_SYSKEYDOWN = 0x0104
_WM_SYSKEYUP = 0x0105
_WM_HOTKEY = 0x0312

_WH_KEYBOARD_LL = 13
_LLKHF_INJECTED = 0x00000010

_RIDEV_PAGEONLY = 0x00000020
_RIDEV_INPUTSINK = 0x00000100
_RID_INPUT = 0x10000003
_RIM_TYPEHID = 2
_RIDI_DEVICEINFO = 0x2000000B

_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_WIN = 0x0008
_MOD_NOREPEAT = 0x4000
_HOTKEY_ID = 0x5659

_HID_USAGE_PAGE_TELEPHONY = 0x0B
_HID_USAGE_PAGE_CONSUMER = 0x0C
_HID_USAGE_PAGE_VENDOR_MIN = 0xFF00

_TH32CS_SNAPPROCESS = 0x00000002
_MAX_PATH = 260


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


class _RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wintypes.USHORT),
        ("usUsage", wintypes.USHORT),
        ("dwFlags", wintypes.DWORD),
        ("hwndTarget", wintypes.HWND),
    ]


class _RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", wintypes.DWORD),
        ("dwSize", wintypes.DWORD),
        ("hDevice", wintypes.HANDLE),
        ("wParam", wintypes.WPARAM),
    ]


class _RAWHID_HEADER(ctypes.Structure):
    _fields_ = [
        ("dwSizeHid", wintypes.DWORD),
        ("dwCount", wintypes.DWORD),
    ]


class _RID_DEVICE_INFO_MOUSE(ctypes.Structure):
    _fields_ = [
        ("dwId", wintypes.DWORD),
        ("dwNumberOfButtons", wintypes.DWORD),
        ("dwSampleRate", wintypes.DWORD),
        ("fHasHorizontalWheel", wintypes.BOOL),
    ]


class _RID_DEVICE_INFO_KEYBOARD(ctypes.Structure):
    _fields_ = [
        ("dwType", wintypes.DWORD),
        ("dwSubType", wintypes.DWORD),
        ("dwKeyboardMode", wintypes.DWORD),
        ("dwNumberOfFunctionKeys", wintypes.DWORD),
        ("dwNumberOfIndicators", wintypes.DWORD),
        ("dwNumberOfKeysTotal", wintypes.DWORD),
    ]


class _RID_DEVICE_INFO_HID(ctypes.Structure):
    _fields_ = [
        ("dwVendorId", wintypes.DWORD),
        ("dwProductId", wintypes.DWORD),
        ("dwVersionNumber", wintypes.DWORD),
        ("usUsagePage", wintypes.USHORT),
        ("usUsage", wintypes.USHORT),
    ]


class _RID_DEVICE_INFO_UNION(ctypes.Union):
    _fields_ = [
        ("mouse", _RID_DEVICE_INFO_MOUSE),
        ("keyboard", _RID_DEVICE_INFO_KEYBOARD),
        ("hid", _RID_DEVICE_INFO_HID),
    ]


class _RID_DEVICE_INFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("dwType", wintypes.DWORD),
        ("u", _RID_DEVICE_INFO_UNION),
    ]


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * _MAX_PATH),
    ]


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid_from_parts(d1: int, d2: int, d3: int, d4: tuple[int, ...]) -> _GUID:
    return _GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4))


_CLSID_MMDEVICE_ENUMERATOR = _guid_from_parts(
    0xBCDE0395, 0xE52F, 0x467C, (0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E)
)
_IID_IMMDEVICE_ENUMERATOR = _guid_from_parts(
    0xA95664D2, 0x9614, 0x4F35, (0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6)
)
_IID_IAUDIO_ENDPOINT_VOLUME = _guid_from_parts(
    0x5CDF2C82, 0x841E, 0x4546, (0x97, 0x22, 0x0C, 0xF7, 0x40, 0x78, 0x22, 0x9A)
)


def parse_consumer_hid_reports(
    raw_bytes: bytes,
    *,
    report_size: int | None = None,
    report_count: int = 1,
) -> tuple[bool, bool]:
    """Consumer Control(0x0C) RAW HID 리포트에서 0x00E2 눌림 및 해제(0x0000) 여부를 파싱한다.

    반환값: `(dial_pressed, dial_released)`
    - `raw=[02 E2 00]` -> `(True, False)`
    - `raw=[02 00 00]` -> `(False, True)`
    - 기타 다른 Consumer 사용 코드(예: `[02 E9 00]`) -> `(False, False)`
    """
    if not raw_bytes:
        return False, False

    count = max(1, int(report_count))
    if report_size is not None and report_size > 0:
        size = int(report_size)
    elif count > 1 and len(raw_bytes) >= count:
        size = len(raw_bytes) // count
    else:
        size = len(raw_bytes)

    if size <= 0:
        return False, False

    dial_pressed = False
    dial_released = False

    max_reports = min(count, len(raw_bytes) // size)
    for idx in range(max_reports):
        report = raw_bytes[idx * size : (idx + 1) * size]
        if len(report) < 2:
            continue

        # Report ID(첫 바이트, 예: 0x02)가 포함된 표준 Consumer Control 리포트([02 E2 00]) 우선 검사
        payload = report[1:] if len(report) >= 3 else report
        matched_e2 = False
        for offset in range(0, len(payload) - 1, 2):
            usage = int.from_bytes(payload[offset : offset + 2], "little")
            if usage == CONSUMER_USAGE_MUTE:
                matched_e2 = True
                break

        if matched_e2:
            dial_pressed = True
        elif all(byte == 0 for byte in payload):
            dial_released = True

    return dial_pressed, dial_released


_LRESULT = ctypes.c_ssize_t


@functools.lru_cache(maxsize=1)
def _get_kernel32() -> Any:
    """64비트 Win32 argtypes/restype가 명시된 kernel32 핸들을 반환한다."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


@functools.lru_cache(maxsize=1)
def _get_user32() -> Any:
    """64비트 Win32 argtypes/restype가 명시된 user32 핸들을 반환한다."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = _LRESULT
    user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = _LRESULT
    user32.RegisterRawInputDevices.argtypes = [
        ctypes.POINTER(_RAWINPUTDEVICE),
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.RegisterRawInputDevices.restype = wintypes.BOOL
    user32.GetRawInputData.argtypes = [
        wintypes.HANDLE,
        wintypes.UINT,
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.UINT),
        wintypes.UINT,
    ]
    user32.GetRawInputData.restype = wintypes.UINT
    user32.GetRawInputDeviceInfoW.argtypes = [
        wintypes.HANDLE,
        wintypes.UINT,
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.UINT),
    ]
    user32.GetRawInputDeviceInfoW.restype = wintypes.UINT
    user32.SetWindowsHookExW.argtypes = [
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.HINSTANCE,
        wintypes.DWORD,
    ]
    user32.SetWindowsHookExW.restype = wintypes.HHOOK
    user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    user32.CallNextHookEx.argtypes = [
        wintypes.HHOOK,
        ctypes.c_int,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.CallNextHookEx.restype = _LRESULT
    user32.RegisterHotKey.argtypes = [
        wintypes.HWND,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.SendInput.argtypes = [
        wintypes.UINT,
        ctypes.POINTER(_INPUT),
        ctypes.c_int,
    ]
    user32.SendInput.restype = wintypes.UINT
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.MapVirtualKeyW.restype = wintypes.UINT
    return user32


def _list_running_process_names_win32() -> list[str]:
    """Win32 CreateToolhelp32Snapshot으로 현재 실행 중인 프로세스 이름 목록을 읽기 전용 조회한다."""
    if sys.platform != "win32":
        return []

    kernel32 = _get_kernel32()
    snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return []

    names: list[str] = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                if entry.szExeFile:
                    names.append(str(entry.szExeFile))
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return names


def detect_emeet_conflicts(process_names: Iterable[str] | None = None) -> list[str]:
    """eMeet 노브 입력과 충돌할 수 있는 실행 중 프로세스(NEXUS Remapper, eMeetLink)를 탐지한다."""
    try:
        names = list(process_names) if process_names is not None else _list_running_process_names_win32()
    except Exception:
        return []

    normalized = [name.strip().lower() for name in names if name]
    detected: list[str] = []

    if any("nexus" in name and "remapper" in name for name in normalized) or any(
        "nexusremapper" in name for name in normalized
    ):
        detected.append("NEXUS Remapper")

    if any("emeetlink" in name or "emeet_link" in name or "emeet link" in name for name in normalized):
        detected.append("eMeetLink")

    return detected


class AudioMuteGuard:
    """선택적 CoreAudio(IAudioEndpointVolume) 음소거 상태 스냅샷 및 비파괴 복원 폴백 도우미."""

    def __init__(
        self,
        enabled: bool = False,
        *,
        get_mute_fn: Callable[[], bool | None] | None = None,
        set_mute_fn: Callable[[bool], bool] | None = None,
    ) -> None:
        self._enabled = bool(enabled)
        self._get_mute_fn = get_mute_fn
        self._set_mute_fn = set_mute_fn

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    def _with_endpoint_volume(self, action: Callable[[Any], Any]) -> Any:
        """Win32 CoreAudio COM IAudioEndpointVolume 포인터를 안전하게 획득해 작업을 수행한다."""
        if sys.platform != "win32":
            return None

        ole32 = ctypes.WinDLL("ole32", use_last_error=False)
        coinit_hr = ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
        did_init = coinit_hr in (0, 1)

        enum_ptr = ctypes.c_void_p()
        dev_ptr = ctypes.c_void_p()
        vol_ptr = ctypes.c_void_p()
        try:
            hr = ole32.CoCreateInstance(
                ctypes.byref(_CLSID_MMDEVICE_ENUMERATOR),
                None,
                0x17,  # CLSCTX_ALL
                ctypes.byref(_IID_IMMDEVICE_ENUMERATOR),
                ctypes.byref(enum_ptr),
            )
            if hr != 0 or not enum_ptr.value:
                return None

            enum_vtbl = ctypes.cast(enum_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            get_default_fn = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_void_p),
            )(enum_vtbl[4])
            if get_default_fn(enum_ptr, 0, 1, ctypes.byref(dev_ptr)) != 0 or not dev_ptr.value:
                return None

            dev_vtbl = ctypes.cast(dev_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            activate_fn = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.POINTER(_GUID),
                wintypes.DWORD,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )(dev_vtbl[3])
            if (
                activate_fn(
                    dev_ptr,
                    ctypes.byref(_IID_IAUDIO_ENDPOINT_VOLUME),
                    0x17,
                    None,
                    ctypes.byref(vol_ptr),
                )
                != 0
                or not vol_ptr.value
            ):
                return None

            return action(vol_ptr)
        except Exception:
            return None
        finally:
            for ptr in (vol_ptr, dev_ptr, enum_ptr):
                if ptr.value:
                    try:
                        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                        release_fn = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
                        release_fn(ptr)
                    except Exception:
                        pass
            if did_init:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass

    def _get_system_mute(self) -> bool | None:
        if self._get_mute_fn is not None:
            try:
                return self._get_mute_fn()
            except Exception:
                return None

        def _read(vol_ptr: ctypes.c_void_p) -> bool | None:
            vtbl = ctypes.cast(vol_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            get_mute_fn = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.POINTER(wintypes.BOOL),
            )(vtbl[15])
            muted = wintypes.BOOL(0)
            if get_mute_fn(vol_ptr, ctypes.byref(muted)) == 0:
                return bool(muted.value)
            return None

        return self._with_endpoint_volume(_read)

    def _set_system_mute(self, muted: bool) -> bool:
        if self._set_mute_fn is not None:
            try:
                return bool(self._set_mute_fn(muted))
            except Exception:
                return False

        def _write(vol_ptr: ctypes.c_void_p) -> bool:
            vtbl = ctypes.cast(vol_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            set_mute_fn = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                wintypes.BOOL,
                ctypes.c_void_p,
            )(vtbl[14])
            return set_mute_fn(vol_ptr, wintypes.BOOL(1 if muted else 0), None) == 0

        return bool(self._with_endpoint_volume(_write))

    def snapshot(self) -> bool | None:
        """활성화 시 현재 OS 마스터 음소거 상태를 스냅샷한다(비활성·실패 시 None)."""
        if not self._enabled:
            return None
        return self._get_system_mute()

    def restore_if_flipped(self, previous_muted: bool | None) -> bool:
        """직전 스냅샷과 비교해 음소거 상태가 뒤집혔을 때만 원래 상태로 복원한다."""
        if not self._enabled or previous_muted is None:
            return False
        current = self._get_system_mute()
        if current is None or current == previous_muted:
            return False
        return self._set_system_mute(previous_muted)


def send_media_play_pause(sender_fn: Callable[[int], bool] | None = None) -> bool:
    """현재 활성 창 포커스를 변경하지 않고 시스템 미디어 재생/일시정지 키(VK_MEDIA_PLAY_PAUSE)를 전송한다."""
    if sender_fn is not None:
        return bool(sender_fn(VK_MEDIA_PLAY_PAUSE))

    if sys.platform != "win32":
        return False

    try:
        user32 = _get_user32()
        scan_code = int(user32.MapVirtualKeyW(VK_MEDIA_PLAY_PAUSE, 0))
        down = _INPUT(
            type=_INPUT_KEYBOARD,
            union=_INPUT_UNION(
                ki=_KEYBDINPUT(
                    wVk=VK_MEDIA_PLAY_PAUSE,
                    wScan=scan_code,
                    dwFlags=_KEYEVENTF_EXTENDEDKEY,
                    time=0,
                    dwExtraInfo=0,
                )
            ),
        )
        up = _INPUT(
            type=_INPUT_KEYBOARD,
            union=_INPUT_UNION(
                ki=_KEYBDINPUT(
                    wVk=VK_MEDIA_PLAY_PAUSE,
                    wScan=scan_code,
                    dwFlags=_KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP,
                    time=0,
                    dwExtraInfo=0,
                )
            ),
        )
        arr = (_INPUT * 2)(down, up)
        sent = user32.SendInput(2, arr, ctypes.sizeof(_INPUT))
        return int(sent) == 2
    except Exception:
        return False


def _parse_hotkey(hotkey: str) -> tuple[int, int] | None:
    """'Ctrl+Alt+P' 형식의 단축키 문자열을 Win32 (modifiers, vk_code)로 변환한다."""
    if not hotkey or not hotkey.strip():
        return None

    modifiers = _MOD_NOREPEAT
    vk_code: int | None = None
    for part in (token.strip().upper() for token in hotkey.split("+") if token.strip()):
        if part in ("CTRL", "CONTROL"):
            modifiers |= _MOD_CONTROL
        elif part == "ALT":
            modifiers |= _MOD_ALT
        elif part == "SHIFT":
            modifiers |= _MOD_SHIFT
        elif part in ("WIN", "META", "SUPER"):
            modifiers |= _MOD_WIN
        elif len(part) == 1 and ("A" <= part <= "Z" or "0" <= part <= "9"):
            vk_code = ord(part)
        elif part.startswith("F") and part[1:].isdigit():
            f_num = int(part[1:])
            if 1 <= f_num <= 24:
                vk_code = 0x70 + (f_num - 1)
        elif part == "SPACE":
            vk_code = 0x20

    if vk_code is None:
        return None
    return modifiers, vk_code


class EMeetGlobalListener(QObject):
    """백그라운드 RawInput(HID Consumer 0x00E2/Telephony) + 단축키 폴백 + 음소거 차단 리스너."""

    knob_pushed = pyqtSignal(str)
    error_occurred = pyqtSignal(str)

    def __init__(
        self,
        *,
        hotkey: str = "Ctrl+Alt+P",
        suppress_mute_conflict: bool = True,
        debounce_ms: int = DEFAULT_DEBOUNCE_MS,
        enable_win32_hooks: bool = True,
        use_audio_mute_guard: bool = False,
        mute_guard: AudioMuteGuard | None = None,
        time_fn: Callable[[], float] = time.monotonic,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._hotkey = hotkey
        self._suppress_mute_conflict = suppress_mute_conflict
        self._debounce_ms = max(0, int(debounce_ms))
        self._enable_win32_hooks = enable_win32_hooks
        self._time_fn = time_fn
        self._mute_guard = (
            mute_guard if mute_guard is not None else AudioMuteGuard(enabled=use_audio_mute_guard)
        )

        self._lock = threading.Lock()
        self._running = False
        self._last_emit_time: float | None = None
        self._last_hid_pressed: dict[int, bool] = {}
        self._tracked_e2_devices: set[int] = set()
        self._pending_mute_snapshot: bool | None = None

        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._hwnd: Any = None
        self._ready_event = threading.Event()
        self._wnd_proc_ref: Any = None
        self._ll_hook_proc_ref: Any = None
        self._ll_hook_handle: Any = None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def audio_mute_guard(self) -> AudioMuteGuard:
        return self._mute_guard

    def set_suppress_mute_conflict(self, suppress: bool) -> None:
        """음소거 키 충돌 억제 여부를 갱신한다(실행 중 변경 시 리스너를 재시작)."""
        if self._suppress_mute_conflict == suppress:
            return
        self._suppress_mute_conflict = suppress
        if self._running and self._enable_win32_hooks and sys.platform == "win32":
            self.stop()
            self.start()

    def set_hotkey(self, hotkey: str) -> None:
        """폴백 전역 단축키 문자열을 갱신한다(실행 중 변경 시 리스너를 재시작)."""
        if self._hotkey == hotkey:
            return
        self._hotkey = hotkey
        if self._running and self._enable_win32_hooks and sys.platform == "win32":
            self.stop()
            self.start()

    def _try_emit_debounced(self, source: str) -> bool:
        """공유 디바운스 창(기본 180ms) 내 중복 트리거를 걸러내고 knob_pushed 시그널을 방출한다."""
        now = float(self._time_fn())
        with self._lock:
            if self._last_emit_time is not None:
                elapsed_ms = (now - self._last_emit_time) * 1000.0
                if elapsed_ms < self._debounce_ms:
                    return False
            self._last_emit_time = now

        self.knob_pushed.emit(source)
        return True

    def simulate_knob_push(self, source: str = "simulated") -> bool:
        """테스트 및 수동 검증용으로 노브 푸시 이벤트를 시뮬레이션한다."""
        return self._try_emit_debounced(source)

    def start(self) -> bool:
        """백그라운드 전역 입력 리스너를 시작한다."""
        if self._running:
            return True

        self._running = True
        if not self._enable_win32_hooks or sys.platform != "win32":
            return True

        self._ready_event.clear()
        self._thread = threading.Thread(
            target=self._win32_message_loop,
            name="VyxLensEMeetListener",
            daemon=True,
        )
        self._thread.start()
        self._ready_event.wait(timeout=2.0)
        return self._running

    def stop(self) -> None:
        """백그라운드 메시지 루프, RawInput 및 키보드 훅을 정리하고 종료한다."""
        self._running = False
        if sys.platform == "win32" and self._thread is not None:
            user32 = _get_user32()
            if self._hwnd:
                user32.PostMessageW(self._hwnd, _WM_CLOSE, 0, 0)
            elif self._thread_id:
                user32.PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)
            self._thread.join(timeout=2.0)

        self._thread = None
        self._thread_id = 0
        self._hwnd = None
        self._wnd_proc_ref = None
        self._ll_hook_proc_ref = None
        self._ll_hook_handle = None

    def process_raw_hid_packet(
        self,
        *,
        vendor_id: int,
        usage_page: int,
        device_key: int,
        raw_bytes: bytes,
        report_size: int | None = None,
        report_count: int = 1,
    ) -> bool:
        """파싱된 HID 패킷을 판별해 상승 에지(val=1)에서만 knob_pushed를 발생시킨다.

        - Consumer Control(0x0C): VID 무관하게 `0x00E2`(`[02 E2 00]`) 또는 이미 추적된 `0x00E2`
          장치의 해제 리포트(`[02 00 00]`)를 처리한다.
        - Telephony(0x0B) / Vendor(0xFF00+): `EMEET_VENDOR_IDS` 장치에 대해 눌림 상승 에지를 처리한다.
        - 해제(`dial_release`) 시에는 `_last_hid_pressed[device_key] = False`로 리셋하고 절대 트리거하지 않는다.
        """
        if not raw_bytes:
            return False

        if usage_page == _HID_USAGE_PAGE_CONSUMER:
            dial_pressed, dial_released = parse_consumer_hid_reports(
                raw_bytes,
                report_size=report_size,
                report_count=report_count,
            )
            if not dial_pressed and not dial_released:
                return False

            if dial_pressed:
                self._tracked_e2_devices.add(device_key)
                prev_pressed = self._last_hid_pressed.get(device_key, False)
                # 동일 패킷 내 press+release가 연속 동봉된 경우 최종 상태는 해제(False)로 남긴다.
                self._last_hid_pressed[device_key] = not dial_released
                if not prev_pressed:
                    if self._mute_guard.is_enabled:
                        self._pending_mute_snapshot = self._mute_guard.snapshot()
                    emitted = self._try_emit_debounced(f"emeet_consumer_e2:0x{vendor_id:04X}")
                    if dial_released and self._pending_mute_snapshot is not None:
                        self._mute_guard.restore_if_flipped(self._pending_mute_snapshot)
                        self._pending_mute_snapshot = None
                    return emitted
                if dial_released and self._pending_mute_snapshot is not None:
                    self._mute_guard.restore_if_flipped(self._pending_mute_snapshot)
                    self._pending_mute_snapshot = None
                return False

            # dial_release (val=0, raw=[02 00 00]): 추적 중인 0x00E2 장치 또는 eMeet VID만 상태 리셋
            if device_key in self._tracked_e2_devices or vendor_id in EMEET_VENDOR_IDS:
                self._last_hid_pressed[device_key] = False
                if self._pending_mute_snapshot is not None:
                    self._mute_guard.restore_if_flipped(self._pending_mute_snapshot)
                    self._pending_mute_snapshot = None
            return False

        is_emeet_vid = vendor_id in EMEET_VENDOR_IDS
        is_telephony_or_vendor = (
            usage_page == _HID_USAGE_PAGE_TELEPHONY or usage_page >= _HID_USAGE_PAGE_VENDOR_MIN
        )
        if not (is_emeet_vid and is_telephony_or_vendor):
            return False

        # Telephony/Vendor HID는 Report ID(첫 바이트) 이후 페이로드의 비영(non-zero) 비트로 눌림 판별
        payload = raw_bytes[1:] if len(raw_bytes) > 1 else raw_bytes
        pressed = any(byte != 0 for byte in payload)
        prev_pressed = self._last_hid_pressed.get(device_key, False)
        self._last_hid_pressed[device_key] = pressed

        if pressed and not prev_pressed:
            return self._try_emit_debounced(f"emeet_hid:0x{vendor_id:04X}")
        return False

    def process_keyboard_mute_event(
        self,
        *,
        vk_code: int,
        wparam: int,
        flags: int,
    ) -> bool:
        """WH_KEYBOARD_LL의 VK_VOLUME_MUTE 이벤트를 판별해 억제 여부(True=차단)를 반환한다."""
        if not self._suppress_mute_conflict:
            return False
        if vk_code != VK_VOLUME_MUTE or (flags & _LLKHF_INJECTED):
            return False

        if wparam in (_WM_KEYDOWN, _WM_SYSKEYDOWN):
            # WM_INPUT(0x00E2)과 동일한 180ms 디바운스를 공유해 먼저 도착한 쪽만 1회 트리거
            self._try_emit_debounced("emeet_mute_filter")
            return True
        if wparam in (_WM_KEYUP, _WM_SYSKEYUP):
            return True
        return False

    def _handle_raw_input(self, lparam: int) -> None:
        """WM_INPUT에서 RAWHID 헤더(dwSizeHid, dwCount)를 파싱해 process_raw_hid_packet으로 위임한다."""
        user32 = _get_user32()
        size = wintypes.UINT(0)
        header_size = ctypes.sizeof(_RAWINPUTHEADER)
        hid_header_size = ctypes.sizeof(_RAWHID_HEADER)

        user32.GetRawInputData(
            wintypes.HANDLE(lparam),
            _RID_INPUT,
            None,
            ctypes.byref(size),
            header_size,
        )
        if size.value < header_size + hid_header_size:
            return

        buf = (ctypes.c_ubyte * size.value)()
        copied = user32.GetRawInputData(
            wintypes.HANDLE(lparam),
            _RID_INPUT,
            buf,
            ctypes.byref(size),
            header_size,
        )
        if copied < header_size + hid_header_size:
            return

        header = _RAWINPUTHEADER.from_buffer_copy(buf)
        if header.dwType != _RIM_TYPEHID or not header.hDevice:
            return

        dev_info = _RID_DEVICE_INFO()
        dev_info.cbSize = ctypes.sizeof(_RID_DEVICE_INFO)
        info_size = wintypes.UINT(dev_info.cbSize)
        res = user32.GetRawInputDeviceInfoW(
            header.hDevice,
            _RIDI_DEVICEINFO,
            ctypes.byref(dev_info),
            ctypes.byref(info_size),
        )
        if res == 0xFFFFFFFF:
            return

        hid_header = _RAWHID_HEADER.from_buffer_copy(buf, header_size)
        dw_size_hid = int(hid_header.dwSizeHid)
        dw_count = int(hid_header.dwCount)
        data_start = header_size + hid_header_size
        available_bytes = int(copied) - data_start
        if dw_size_hid <= 0 or dw_count <= 0 or available_bytes <= 0:
            return

        expected_len = min(available_bytes, dw_size_hid * dw_count)
        raw_bytes = bytes(buf[data_start : data_start + expected_len])
        self.process_raw_hid_packet(
            vendor_id=int(dev_info.u.hid.dwVendorId),
            usage_page=int(dev_info.u.hid.usUsagePage),
            device_key=int(header.hDevice),
            raw_bytes=raw_bytes,
            report_size=dw_size_hid,
            report_count=dw_count,
        )

    def _register_raw_input_devices(self, user32: Any, hwnd: Any) -> None:
        """Consumer(0x0C), Telephony(0x0B), Vendor(0xFF00) RawInput 장치를 개별 안전 등록한다."""
        rid_size = ctypes.sizeof(_RAWINPUTDEVICE)

        consumer_page_dev = _RAWINPUTDEVICE(
            _HID_USAGE_PAGE_CONSUMER, 0, _RIDEV_PAGEONLY | _RIDEV_INPUTSINK, hwnd
        )
        if not user32.RegisterRawInputDevices(ctypes.byref(consumer_page_dev), 1, rid_size):
            consumer_fallback_dev = _RAWINPUTDEVICE(
                _HID_USAGE_PAGE_CONSUMER, 0x01, _RIDEV_INPUTSINK, hwnd
            )
            user32.RegisterRawInputDevices(ctypes.byref(consumer_fallback_dev), 1, rid_size)

        for usage_page in (_HID_USAGE_PAGE_TELEPHONY, _HID_USAGE_PAGE_VENDOR_MIN):
            dev = _RAWINPUTDEVICE(usage_page, 0, _RIDEV_PAGEONLY | _RIDEV_INPUTSINK, hwnd)
            user32.RegisterRawInputDevices(ctypes.byref(dev), 1, rid_size)

    def _win32_message_loop(self) -> None:
        """전용 메시지 전용 창과 Win32 훅을 실행하는 백그라운드 스레드 루프."""
        user32 = _get_user32()
        kernel32 = _get_kernel32()
        self._thread_id = int(kernel32.GetCurrentThreadId())

        wndproc_t = ctypes.WINFUNCTYPE(
            _LRESULT,
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )
        hookproc_t = ctypes.WINFUNCTYPE(
            _LRESULT,
            ctypes.c_int,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_INPUT:
                try:
                    self._handle_raw_input(lparam)
                except Exception as exc:
                    self.error_occurred.emit(f"RawInput 처리 오류: {exc}")
                return 0
            if msg == _WM_HOTKEY and wparam == _HOTKEY_ID:
                self._try_emit_debounced(f"hotkey:{self._hotkey}")
                return 0
            if msg == _WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == _WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        def _ll_keyboard_proc(n_code: int, wparam: int, lparam: int) -> int:
            if n_code >= 0:
                info = ctypes.cast(lparam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                if self.process_keyboard_mute_event(
                    vk_code=int(info.vkCode),
                    wparam=int(wparam),
                    flags=int(info.flags),
                ):
                    return 1
            return int(user32.CallNextHookEx(self._ll_hook_handle, n_code, wparam, lparam))

        self._wnd_proc_ref = wndproc_t(_wnd_proc)
        hinstance = kernel32.GetModuleHandleW(None)
        class_name = f"VyxLensEMeetMsgWindow_{id(self)}"

        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._wnd_proc_ref, ctypes.c_void_p)
        wc.hInstance = hinstance
        wc.lpszClassName = class_name

        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            self.error_occurred.emit("eMeet 메시지 창 클래스 등록에 실패했습니다.")
            self._ready_event.set()
            return

        hwnd = user32.CreateWindowExW(
            0,
            class_name,
            class_name,
            0,
            0,
            0,
            0,
            0,
            wintypes.HWND(_HWND_MESSAGE),
            None,
            hinstance,
            None,
        )
        if not hwnd:
            user32.UnregisterClassW(class_name, hinstance)
            self.error_occurred.emit("eMeet 메시지 전용 창 생성에 실패했습니다.")
            self._ready_event.set()
            return

        self._hwnd = hwnd

        # 포커스가 다른 창(넷플릭스 브라우저 등)에 있어도 HID 입력을 받도록 개별 RIDEV_INPUTSINK 등록
        self._register_raw_input_devices(user32, hwnd)

        hotkey_registered = False
        parsed_hk = _parse_hotkey(self._hotkey)
        if parsed_hk is not None:
            mods, vk = parsed_hk
            hotkey_registered = bool(user32.RegisterHotKey(hwnd, _HOTKEY_ID, mods, vk))

        if self._suppress_mute_conflict:
            self._ll_hook_proc_ref = hookproc_t(_ll_keyboard_proc)
            self._ll_hook_handle = user32.SetWindowsHookExW(
                _WH_KEYBOARD_LL,
                ctypes.cast(self._ll_hook_proc_ref, ctypes.c_void_p),
                None,
                0,
            )

        self._ready_event.set()

        msg = wintypes.MSG()
        while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if self._ll_hook_handle:
            user32.UnhookWindowsHookEx(self._ll_hook_handle)
            self._ll_hook_handle = None
        if hotkey_registered:
            user32.UnregisterHotKey(hwnd, _HOTKEY_ID)
        user32.UnregisterClassW(class_name, hinstance)
