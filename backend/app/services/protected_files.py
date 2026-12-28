"""Credential files in a private directory (a dedicated Docker volume): directory 0700, files 0600, written atomically
(temporary file + fsync + rename + directory fsync), overwritten before unlinking. Never the database, its backups or
logs. Used by the ChatGPT and Gmail connections (services/chatgpt_account.py, services/gmail_account.py); callers
turn OSError into their own user-facing errors."""
import fcntl
import os
import secrets
from contextlib import contextmanager
from typing import Iterator


def prepare(directory: str) -> str:
    os.makedirs(directory, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    return directory


def read(directory: str, name: str) -> bytes | None:
    try:
        with open(os.path.join(directory, name), "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def write(directory: str, name: str, data: bytes) -> None:
    path = os.path.join(directory, name)
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    dir_fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def remove(directory: str, name: str) -> None:
    path = os.path.join(directory, name)
    try:
        size = os.path.getsize(path)
        with open(path, "r+b") as f:
            f.write(secrets.token_bytes(size))
            f.flush()
            os.fsync(f.fileno())
        os.remove(path)
    except FileNotFoundError:
        pass


@contextmanager
def locked(directory: str) -> Iterator[None]:
    """An exclusive lock across processes (blocking). Callers add their own thread lock."""
    fd = os.open(os.path.join(directory, ".lock"), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
