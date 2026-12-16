"""多开实例隔离：每个实例独立端口、窗口标题、配置和存档目录。

实例 1 保持原来的路径和行为（config.json / saves / 9229 / 小太阳 / F9）；
实例 2 起使用 instances/<编号>/，端口 9230 起，标题 小太阳2，热键 F10 起。
通过命令行 `--instance N`（或 `run.bat N`）或环境变量 ZIZUO_INSTANCE 指定。
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional, Tuple, Union

ENV_INSTANCE = "ZIZUO_INSTANCE"
ENV_LOCK_RESERVED = "ZIZUO_LOCK_RESERVED"
MAX_INSTANCE = 99


def parse_instance(value: object) -> int:
    """把输入转成 1~99 的实例编号，非法值回退到 1。"""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return 1
    if 1 <= number <= MAX_INSTANCE:
        return number
    return 1


def current_instance() -> int:
    return parse_instance(os.environ.get(ENV_INSTANCE, "1"))


def set_current_instance(value: object) -> int:
    number = parse_instance(value)
    os.environ[ENV_INSTANCE] = str(number)
    return number


def base_root() -> Path:
    """程序根目录（源码目录或 exe 所在目录；macOS 打包后为可写应用数据目录）。"""
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support" / "Zizuo助手"
            base.mkdir(parents=True, exist_ok=True)
            return base
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def data_root(instance: Union[int, None] = None) -> Path:
    """实例的数据根目录：实例 1 是程序根目录，其它实例是 instances/<N>。"""
    number = current_instance() if instance is None else parse_instance(instance)
    if number == 1:
        return base_root()
    path = base_root() / "instances" / str(number)
    path.mkdir(parents=True, exist_ok=True)
    return path


def saves_dir(instance: Union[int, None] = None) -> Path:
    path = data_root(instance) / "saves"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_event(scope: str, message: str) -> None:
    """把多开/窗口事件追加到实例自己的日志文件，方便排查窗口自动关闭。"""
    try:
        path = saves_dir() / "logs" / f"{scope}.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.exists() and path.stat().st_size > 1024 * 1024:
                path.write_text("", encoding="utf-8")
        except OSError:
            pass
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] [实例 {current_instance()}] {message}\n")
    except Exception:  # noqa: BLE001
        pass


def default_port(instance: Union[int, None] = None) -> int:
    number = current_instance() if instance is None else parse_instance(instance)
    return 9229 + (number - 1)


def window_title(instance: Union[int, None] = None) -> str:
    """每个实例窗口标题必须不同，否则按标题找窗口会找错。"""
    number = current_instance() if instance is None else parse_instance(instance)
    return "小太阳" if number == 1 else f"小太阳{number}"


def default_stop_hotkey(instance: Union[int, None] = None) -> str:
    number = current_instance() if instance is None else parse_instance(instance)
    keys = ("f9", "f10", "f11", "f12", "ctrl+f9", "ctrl+f10", "ctrl+f11", "ctrl+f12")
    return keys[(number - 1) % len(keys)]


def instance_dir(instance: Union[int, None] = None) -> Path:
    number = current_instance() if instance is None else parse_instance(instance)
    if number == 1:
        return base_root()
    return base_root() / "instances" / str(number)


def instance_lock_path(instance: Union[int, None] = None) -> Path:
    return instance_dir(instance) / "instance.lock"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return int(code.value) == 259  # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _lock_owner(path: Path) -> int:
    try:
        text = path.read_text(encoding="utf-8").strip().split()
        return int(text[0]) if text else 0
    except (OSError, ValueError):
        return 0


def _lock_alive(path: Path) -> bool:
    if not path.exists():
        return False
    return _pid_alive(_lock_owner(path))


def acquire_instance_lock(instance: Union[int, None] = None) -> Optional[Path]:
    """占用实例锁，防止同一实例编号重复启动。成功返回锁文件路径。"""
    number = current_instance() if instance is None else parse_instance(instance)
    path = instance_lock_path(number)
    path.parent.mkdir(parents=True, exist_ok=True)
    reserved = os.environ.pop(ENV_LOCK_RESERVED, "").strip()
    if reserved == str(number) and path.exists():
        try:
            path.write_text(str(os.getpid()), encoding="utf-8")
            return path
        except OSError:
            return None
    for _ in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            return path
        except FileExistsError:
            if _lock_alive(path):
                return None
            try:
                path.unlink()
            except OSError:
                return None
    return None


def release_instance_lock(
    instance: Union[int, None] = None, path: Optional[Path] = None
) -> None:
    number = current_instance() if instance is None else parse_instance(instance)
    lock = Path(path) if path is not None else instance_lock_path(number)
    try:
        if _lock_owner(lock) in (os.getpid(), 0):
            lock.unlink()
    except OSError:
        pass


def port_in_use(port: int) -> bool:
    try:
        sock = socket.create_connection(("127.0.0.1", int(port)), timeout=0.15)
        sock.close()
        return True
    except OSError:
        return False


def next_free_instance() -> Optional[int]:
    """查找下一个空闲实例编号（从 2 开始）。"""
    me = current_instance()
    for number in range(2, MAX_INSTANCE + 1):
        if number == me:
            continue
        if _lock_alive(instance_lock_path(number)):
            continue
        if port_in_use(default_port(number)):
            continue
        return number
    return None


def launch_new_instance() -> Tuple[int, subprocess.Popen]:
    """启动下一个多开实例（独立进程），返回 (实例编号, 进程对象)。"""
    number = next_free_instance()
    if number is None:
        raise RuntimeError(f"没有空闲实例编号了（最多 {MAX_INSTANCE} 个）")
    root = base_root()
    main_py = root / "main.py"
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--instance", str(number)]
    else:
        if not main_py.exists():
            raise RuntimeError(f"找不到启动入口：{main_py}")
        cmd = [sys.executable, str(main_py), "--instance", str(number)]
    lock = instance_lock_path(number)
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, f"{os.getpid()} reserved".encode("ascii"))
        finally:
            os.close(fd)
    except FileExistsError:
        if _lock_alive(lock):
            raise RuntimeError(f"实例 {number} 正在启动中，请稍后再试")
        try:
            lock.unlink()
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, f"{os.getpid()} reserved".encode("ascii"))
            finally:
                os.close(fd)
        except OSError as exc:
            raise RuntimeError(f"无法占用实例 {number} 的锁文件：{exc}") from exc
    env = os.environ.copy()
    env[ENV_INSTANCE] = str(number)
    env[ENV_LOCK_RESERVED] = str(number)
    try:
        proc = subprocess.Popen(cmd, cwd=str(root), env=env)
    except Exception as exc:
        try:
            lock.unlink()
        except OSError:
            pass
        raise RuntimeError(f"启动实例 {number} 失败：{exc}") from exc
    try:
        lock.write_text(f"{proc.pid} reserved", encoding="utf-8")
    except OSError:
        pass
    log_event("ui", f"启动新实例 {number}，pid={proc.pid}")
    return number, proc
