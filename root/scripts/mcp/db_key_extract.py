#!/usr/bin/env python3
"""Extract the WeChat 4.x SQLCipher passphrase from the running client's memory.

Runs inside the wechat-selkies container as the desktop user (abc). WeChat
caches the raw 32-byte passphrase for each open database; a candidate is
verified with a zero-decrypt HMAC check against page 1 of a sample database,
so false positives are effectively impossible.

Only run this on your own account's container: it reads the process memory of
your own logged-in client. The extracted key unlocks your chat database.
"""

from __future__ import annotations

import ctypes
import hashlib
import hmac
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

PAGE_SIZE = 4096
RESERVE = 80
SALT_SIZE = 16
KEY_SIZE = 32
PTRACE_ATTACH = 16
PTRACE_DETACH = 17
PTRACE_PEEKDATA = 2


class Libc:
    def __init__(self) -> None:
        self.libc = ctypes.CDLL("libc.so.6", use_errno=True)

    def attach(self, pid: int) -> bool:
        return self.libc.ptrace(PTRACE_ATTACH, pid, 0, 0) == 0

    def detach(self, pid: int) -> None:
        self.libc.ptrace(PTRACE_DETACH, pid, 0, 0)


class Iovec(ctypes.Structure):
    _fields_ = [("iov_base", ctypes.c_void_p), ("iov_len", ctypes.c_size_t)]


def wechat_pid() -> int | None:
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/comm", encoding="utf-8") as handle:
                comm = handle.read().strip()
            exe = os.readlink(f"/proc/{entry}/exe")
        except OSError:
            continue
        if comm == "wechat" or exe.endswith("/opt/wechat/wechat"):
            return int(entry)
    return None


def readable_regions(pid: int) -> list[tuple[int, int, str]]:
    regions: list[tuple[int, int, str]] = []
    with open(f"/proc/{pid}/maps") as handle:
        for line in handle:
            parts = line.split(maxsplit=5)
            addr, perms = parts[0], parts[1]
            if "r" not in perms or "w" not in perms or "p" not in perms:
                continue
            start, end = (int(x, 16) for x in addr.split("-"))
            path = parts[5].strip() if len(parts) > 5 else ""
            if path.endswith((".so", ".so.6", ".oat")) or path.startswith(("/usr/lib", "/lib", "/opt/wechat")):
                continue
            regions.append((start, end, path or "[anon]"))
    return regions


def find_sample_dbs() -> list[Path]:
    root = Path("/config/xwechat_files")
    ranked: list[Path] = []
    for db in root.rglob("*.db"):
        name = db.name.lower()
        if name.endswith(("-wal", "-shm")):
            continue
        rank = 0 if "session" in name else (1 if name.startswith("message") else 2)
        ranked.append((rank, db))
    ranked.sort()
    result: list[Path] = []
    for _rank, db in ranked:
        try:
            with db.open("rb") as handle:
                page = handle.read(PAGE_SIZE)
        except OSError:
            continue
        if len(page) == PAGE_SIZE and page[:6] != b"SQLite" and page[:4] != b"\0\0\0\0":
            result.append(db)
        if len(result) >= 3:
            break
    return result


def hmac_key_for(aes_key: bytes, salt: bytes) -> bytes:
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac("sha512", aes_key, mac_salt, 2, KEY_SIZE)


def verify_key(page1: bytes, candidate: bytes) -> bool:
    if len(candidate) != KEY_SIZE or len(page1) != PAGE_SIZE:
        return False
    salt = page1[:SALT_SIZE]
    body_end = PAGE_SIZE - RESERVE
    body = page1[SALT_SIZE:body_end]
    iv = page1[body_end:body_end + 16]
    stored = page1[body_end + 16:body_end + 16 + 64]
    key = hmac_key_for(candidate, salt)
    mac = hmac.new(key, digestmod=hashlib.sha512)
    mac.update(body)
    mac.update(iv)
    mac.update((1).to_bytes(4, "little"))
    return hmac.compare_digest(mac.digest(), stored)


def looks_like_key(blob: bytes) -> bool:
    if blob.count(0) > 4 or len(set(blob)) < 16:
        return False
    consecutive = 0
    for byte in blob:
        if 0x20 <= byte <= 0x7E:
            consecutive += 1
            if consecutive >= 8:
                return False
        else:
            consecutive = 0
    return True


def scan(pid: int, sample_page1: bytes) -> bytes | None:
    libc = Libc()
    if not libc.attach(pid):
        return None
    try:
        time.sleep(0.4)
        os.waitpid(pid, os.WUNTRACED)
        buf = ctypes.create_string_buffer(PAGE_SIZE)
        local = Iovec(ctypes.cast(buf, ctypes.c_void_p), PAGE_SIZE)
        scanned = 0
        for start, end, _path in readable_regions(pid):
            size = end - start
            if size > 1 << 30:
                continue
            offset = start
            while offset < end:
                chunk = min(4 << 20, end - offset)
                remote = Iovec(ctypes.c_void_p(offset), chunk)
                got = libc.libc.process_vm_readv(
                    pid, ctypes.byref(local), 1, ctypes.byref(remote), 1, 0
                )
                if got <= 0:
                    break
                data = buf.raw[:got]
                scanned += got
                for index in range(0, got - KEY_SIZE):
                    candidate = data[index:index + KEY_SIZE]
                    if candidate[0] == 0:
                        continue
                    if not looks_like_key(candidate):
                        continue
                    if verify_key(sample_page1, candidate):
                        return candidate
                offset += chunk
        return None
    finally:
        libc.detach(pid)


def main() -> int:
    pid = wechat_pid()
    if pid is None:
        print("wechat process not found", file=sys.stderr)
        return 1
    samples = find_sample_dbs()
    if not samples:
        print("no encrypted sample database found (login first)", file=sys.stderr)
        return 1
    started = time.time()
    key = None
    for sample in samples:
        with sample.open("rb") as handle:
            page1 = handle.read(PAGE_SIZE)
        key = scan(pid, page1)
        if key is not None:
            break
    if key is None:
        print(f"no key found ({time.time() - started:.0f}s scanned)", file=sys.stderr)
        return 1
    print(key.hex())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
