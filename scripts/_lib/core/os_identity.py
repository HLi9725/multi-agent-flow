# -*- coding: utf-8 -*-
"""进程令牌上的操作系统账户名。不读取环境变量，也不使用线程模拟令牌。"""
from __future__ import annotations

import ctypes
import os


def current_os_user() -> str:
    if os.name == "nt":
        return _windows_process_user()
    try:
        import pwd

        return str(pwd.getpwuid(os.geteuid()).pw_name or "").strip()
    except (ImportError, KeyError, OSError, AttributeError):
        return ""


def _windows_process_user() -> str:
    try:
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        advapi.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)]
        advapi.OpenProcessToken.restype = ctypes.c_int
        advapi.GetTokenInformation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        advapi.GetTokenInformation.restype = ctypes.c_int
        advapi.LookupAccountSidW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong),
        ]
        advapi.LookupAccountSidW.restype = ctypes.c_int
        token = ctypes.c_void_p()
        if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
            return ""
    except (AttributeError, OSError):
        return ""
    try:
        length = ctypes.c_ulong(0)
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(length))
        if length.value <= 0:
            return ""
        raw = ctypes.create_string_buffer(length.value)
        if not advapi.GetTokenInformation(token, 1, raw, length, ctypes.byref(length)):
            return ""
        sid = ctypes.cast(raw, ctypes.POINTER(ctypes.c_void_p))[0]
        name = ctypes.create_unicode_buffer(256)
        name_size = ctypes.c_ulong(len(name))
        domain = ctypes.create_unicode_buffer(256)
        domain_size = ctypes.c_ulong(len(domain))
        sid_use = ctypes.c_ulong()
        if not advapi.LookupAccountSidW(
            None,
            sid,
            name,
            ctypes.byref(name_size),
            domain,
            ctypes.byref(domain_size),
            ctypes.byref(sid_use),
        ):
            return ""
        return str(name.value or "").strip()
    except (AttributeError, OSError, ValueError):
        return ""
    finally:
        if token:
            kernel.CloseHandle(token)
