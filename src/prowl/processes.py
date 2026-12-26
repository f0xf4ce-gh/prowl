"""Keep track of everything we start, so that stopping Prowl stops all of it."""
import os
import signal
import subprocess
import threading

_lock = threading.Lock()
_running = set()
_stopping = False


def kill(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run(args, timeout, stdin=b"", **options):
    """Run in its own process group. Returns the exit code, or None if it ran out of time."""
    with _lock:
        if _stopping:
            raise KeyboardInterrupt
        process = subprocess.Popen(args, stdin=subprocess.PIPE, start_new_session=True, **options)
        _running.add(process)
    try:
        process.communicate(stdin, timeout=timeout)
        return process.returncode
    except subprocess.TimeoutExpired:
        return None
    finally:
        kill(process)
        process.wait()
        with _lock:
            _running.discard(process)


def stop_all():
    global _stopping
    with _lock:
        _stopping = True
        for process in _running:
            kill(process)
