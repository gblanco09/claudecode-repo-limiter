"""Find the working directory of the Claude Code process that launched the policyHelper.

Claude Code runs the helper with no arguments and not in the session's folder (the helper's
own folder on Windows, / on Linux), so the session's folder has to be read from the claude
process itself: walk up the parent chain until a process whose image is claude(.exe) and
read its current directory (from its PEB on Windows, with lsof on macOS and Linux).

Environment variables (PWD, CLAUDE_PID, ...) are deliberately NOT trusted: the user sets
the environment Claude Code starts with, so they could point it at a low-tier repo.
"""
import ctypes
import os
import re
import subprocess
import sys

# claude / claude.exe, plus the name a running binary gets after an auto-update
# (claude.exe.old.<timestamp>.<pid>).
CLAUDE_IMAGE_RE = re.compile(r"^claude(\.exe)?(\.old\.[0-9.]+)?$", re.IGNORECASE)
# Claude Code starts the helper directly; on Windows it's helper.py <- launcher.exe <- claude.
MAX_HOPS = 2 if sys.platform == "win32" else 1


class SessionCwdError(Exception):
    pass


if sys.platform == "win32":
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")
    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_VM_READ = 0x0010

    class _PBI(ctypes.Structure):
        _fields_ = [("ExitStatus", ctypes.c_long), ("PebBaseAddress", ctypes.c_void_p),
                    ("AffinityMask", ctypes.c_void_p), ("BasePriority", ctypes.c_long),
                    ("UniqueProcessId", ctypes.c_void_p),
                    ("InheritedFromUniqueProcessId", ctypes.c_void_p)]

    class _UnicodeString(ctypes.Structure):
        _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort),
                    ("Buffer", ctypes.c_void_p)]

    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_ulong, ctypes.c_void_p,
                                                 ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]

    def _read(h, addr, size):
        buf = ctypes.create_string_buffer(size)
        n = ctypes.c_size_t()
        if not _k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, size, ctypes.byref(n)) or n.value != size:
            raise SessionCwdError("ReadProcessMemory failed (%d)" % ctypes.get_last_error())
        return buf.raw

    def _info(pid, want_cwd):
        h = _k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
        if not h:
            raise SessionCwdError("cannot open process %d (%d)" % (pid, ctypes.get_last_error()))
        try:
            size = wintypes.DWORD(32768)
            name = ctypes.create_unicode_buffer(size.value)
            if not _k32.QueryFullProcessImageNameW(h, 0, name, ctypes.byref(size)):
                raise SessionCwdError("cannot read image of process %d" % pid)
            pbi = _PBI()
            if _ntdll.NtQueryInformationProcess(h, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), None) != 0:
                raise SessionCwdError("NtQueryInformationProcess failed for %d" % pid)
            cwd = None
            if want_cwd:
                # x64 layout: PEB+0x20 -> RTL_USER_PROCESS_PARAMETERS, +0x38 -> CurrentDirectory.DosPath
                params = int.from_bytes(_read(h, pbi.PebBaseAddress + 0x20, 8), "little")
                us = _UnicodeString.from_buffer_copy(_read(h, params + 0x38, ctypes.sizeof(_UnicodeString)))
                cwd = _read(h, us.Buffer, us.Length).decode("utf-16-le")
            return name.value, int(pbi.InheritedFromUniqueProcessId or 0), cwd
        finally:
            _k32.CloseHandle(h)

    def _chain_step(pid):
        image, parent, _ = _info(pid, False)
        return image, parent

    def _cwd_of(pid):
        return _info(pid, True)[2]
else:
    def _chain_step(pid):
        out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)],
                             capture_output=True, text=True, check=True).stdout.strip()
        ppid, _, comm = out.partition(" ")
        return comm.strip(), int(ppid)

    def _cwd_of(pid):
        out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                             capture_output=True, text=True, check=True).stdout
        for line in out.splitlines():
            if line.startswith("n"):
                return line[1:]
        raise SessionCwdError("lsof gave no cwd for %d" % pid)


def find_claude(max_hops=MAX_HOPS):
    """Return (pid, image, chain) of the claude process that started the helper.

    Only the expected number of hops is walked: anything further up (a shell that
    happens to run inside another Claude session) is not the session being configured.
    """
    chain = []
    pid = os.getppid()
    for _ in range(max_hops):
        if pid <= 0:
            break
        image, parent = _chain_step(pid)
        chain.append((pid, image))
        if CLAUDE_IMAGE_RE.match(os.path.basename(image)):
            return pid, image, chain
        pid = parent
    raise SessionCwdError("no claude process among ancestors: %r" % chain)


def session_cwd():
    pid, image, chain = find_claude()
    cwd = _cwd_of(pid)
    if sys.platform == "win32" and len(cwd) > 3:
        cwd = cwd.rstrip("\\")
    return cwd, {"claude_pid": pid, "claude_image": image, "chain": chain}


if __name__ == "__main__":
    print(session_cwd())
