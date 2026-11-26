#!/usr/bin/env python3
"""
跨平台排他文件锁抽象 (Cross-Platform File Lock Abstraction)

统一 fcntl (Unix/macOS/Linux) 与 msvcrt (Windows) 两种文件锁实现，
供并发门控锁与看板 seq 锁复用，业务代码零平台分支。

设计要点：
1. acquire_lock(): 加锁（阻塞/非阻塞），加锁成功后写入持有者元数据 (pid + ts)；
2. release_lock(): 解锁并关闭句柄；【不删除锁文件】——删除必须走 remove_lock_file_if_free；
3. remove_lock_file_if_free(): 先非阻塞试锁，确认无持有者后，在仍持锁时删除。
   POSIX 持锁 unlink 后，其他进程再打开该路径只会得到新 inode。
   Windows 默认共享模式不允许删除已打开文件。本模块在 Windows 上用
   FILE_SHARE_DELETE 打开锁文件，因此可以在仍持有字节锁时删除路径。
   删除若仍因共享冲突失败，必须返回 False 并保留原文件，不得先解锁再删，
   以免误删刚刚被其他进程锁上的文件。
4. 绝不删除正在被持有的锁文件（删除持锁文件会让两个进程各持一把锁，破坏排他）。
"""
import ctypes
import os
import sys
import time


class LockBusyError(Exception):
    """锁已被其他进程持有（非阻塞获取失败或阻塞超时）"""


_POLL_BASE_SECONDS = 0.02
_POLL_MAX_SECONDS = 0.2


def _ensure_nonempty(f):
    """Windows msvcrt 字节区间锁要求文件至少 1 字节；Unix flock 无此要求但保持行为一致。"""
    f.seek(0, os.SEEK_END)
    if f.tell() == 0:
        f.write(b"\x00")
        f.flush()
    f.seek(0)


def _lock_nonblocking(f):
    if sys.platform == "win32":
        import msvcrt
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _lock_blocking(f):
    if sys.platform == "win32":
        import msvcrt
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)


def _unlock(f):
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass


def _write_meta(f):
    """在锁内写入持有者元数据 (pid + 时间戳)，便于排查僵尸锁。"""
    try:
        f.seek(0)
        f.truncate()
        f.write(f"pid={os.getpid()} ts={int(time.time())}\n".encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())
    except Exception:
        pass


def _poll_delay(attempt, deadline):
    """非阻塞轮询的有界退避。超时前只睡剩余时间。"""
    delay = min(_POLL_BASE_SECONDS * (2 ** min(attempt, 4)), _POLL_MAX_SECONDS)
    if deadline is None:
        return delay
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return 0.0
    return min(delay, remaining)


class LockHandle:
    """锁句柄：path = 锁文件路径, file = 底层文件对象，支持 with 上下文管理"""

    __slots__ = ("path", "file")

    def __init__(self, path, f):
        self.path = path
        self.file = f

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        release_lock(self)


def _open_lock_file(lock_path):
    """打开锁文件。Windows 带 FILE_SHARE_DELETE，便于持锁时删除路径。"""
    if sys.platform != "win32":
        return open(lock_path, "a+b")
    import msvcrt
    generic = 0x80000000 | 0x40000000
    share_delete = 0x1 | 0x2 | 0x4
    kernel = ctypes.windll.kernel32
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(
        lock_path, generic, share_delete, None, 4, 0x80, None,
    )
    invalid = ctypes.c_void_p(-1).value
    if not handle or handle == invalid:
        return open(lock_path, "a+b")
    try:
        fd = msvcrt.open_osfhandle(int(handle), os.O_RDWR | os.O_BINARY)
    except Exception:
        kernel.CloseHandle(ctypes.c_void_p(handle))
        raise
    return os.fdopen(fd, "a+b", closefd=True)


def _close_quietly(f):
    if f is None:
        return
    try:
        f.close()
    except Exception:
        pass


def acquire_lock(lock_path, blocking=False, timeout=0.0, write_meta=True):
    """获取排他锁。

    :param lock_path: 锁文件路径
    :param blocking: True=阻塞等待; False=非阻塞（拿不到立即抛 LockBusyError）
    :param timeout: blocking=True 时的最大等待秒数（0=无限等待，走真阻塞锁）
    :param write_meta: 加锁成功后是否写入 pid/ts 元数据
    :return: LockHandle
    :raises LockBusyError: 非阻塞获取失败或阻塞超时

    blocking=True 且 timeout>0 时不用会忽略超时的 flock(LOCK_EX) / LK_LOCK，
    改为非阻塞加锁并轮询退避，使超时真实生效。
    timeout==0 的真阻塞保持阻塞语义，不会因为第一次拿不到就失败。
    _ensure_nonempty() 与加锁放在同一异常保护里：Windows 上其他持有者截断
    文件时，锁外写入会 PermissionError，这里按等待策略重试而不是直接失败。
    """
    lock_path = os.path.abspath(lock_path)
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    use_poll = bool(blocking and timeout and float(timeout) > 0)
    deadline = time.monotonic() + float(timeout) if use_poll else None
    attempt = 0
    while True:
        f = _open_lock_file(lock_path)
        try:
            try:
                _ensure_nonempty(f)
                if use_poll or not blocking:
                    _lock_nonblocking(f)
                else:
                    _lock_blocking(f)
            except OSError:
                _close_quietly(f)
                f = None
                if not blocking:
                    raise LockBusyError(lock_path)
                if use_poll and (deadline is None or time.monotonic() >= deadline):
                    raise LockBusyError(lock_path)
                delay = _poll_delay(attempt, deadline)
                attempt += 1
                if use_poll and delay <= 0:
                    raise LockBusyError(lock_path)
                time.sleep(delay if delay > 0 else _POLL_BASE_SECONDS)
                continue
            if write_meta:
                _write_meta(f)
            return LockHandle(lock_path, f)
        except LockBusyError:
            _close_quietly(f)
            raise
        except Exception:
            _close_quietly(f)
            raise


def release_lock(handle):
    """释放锁并关闭句柄。注意：不删除锁文件；删除请使用 remove_lock_file_if_free。"""
    if handle is None:
        return
    f = getattr(handle, "file", None)
    if f is not None:
        _unlock(f)
        try:
            f.close()
        except Exception:
            pass
    handle.file = None


def remove_lock_file_if_free(lock_path):
    """仅当锁文件当前无持有者时才删除。

    返回 True=原路径已删除, False=有持有者、删除失败，或文件本就不存在。
    持锁期间删除失败时保留原文件并释放本次试锁，不得在解锁后再删原路径。
    """
    lock_path = os.path.abspath(lock_path)
    if not os.path.exists(lock_path):
        return False
    handle = None
    try:
        handle = acquire_lock(lock_path, blocking=False, write_meta=False)
    except LockBusyError:
        return False
    except Exception:
        return False
    removed = False
    try:
        try:
            os.remove(lock_path)
            removed = True
        except OSError:
            removed = False
        return removed
    finally:
        release_lock(handle)


def read_lock_meta(lock_path):
    """读取锁文件元数据 {pid, ts}；文件不存在或不可读时返回空 dict。"""
    try:
        with open(lock_path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read(256)
        meta = {}
        for part in content.split():
            if part.startswith("pid="):
                try:
                    meta["pid"] = int(part.split("=", 1)[1])
                except ValueError:
                    pass
            elif part.startswith("ts="):
                try:
                    meta["ts"] = int(part.split("=", 1)[1])
                except ValueError:
                    pass
        return meta
    except Exception:
        return {}
