"""Deliver terminal Ctrl+C at a protocol boundary in a private child PTY."""
import errno
import os
import pty
import select
import signal
import subprocess
import time
from unittest.mock import patch

from rm_backups import require
import remove

TIMEOUT = 90


def launch(case, boundary):
    # Only the private test child pauses. No delay hooks in the shipped launcher.
    class PausingWorker(subprocess.Popen):
        def __enter__(self):
            super().__enter__()
            read = self.stdout.readline

            def receive(*args):
                line = read(*args)
                if line == boundary:
                    print("ARMED", flush=True)
                    # A SIGINT arriving between the print and pause() can
                    # leave Python asleep with its handler still pending.
                    # Return to the interpreter even if the signal races us.
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        time.sleep(0.05)
                    raise RuntimeError("terminal did not deliver Ctrl+C")
                return line

            self.stdout.readline = receive
            return self

        def __exit__(self, *args):
            try:
                super().__exit__(*args)
            finally:
                # The real launcher closes stdin on KeyboardInterrupt. Wait for
                # Windows to release its pins before the parent checks the tree.
                self.wait(timeout=20)

    os.chdir(case)
    os.environ.update(WSL_TURBO_ENABLE_RM="1", WSL_TURBO_TRACE="1")
    with patch.object(subprocess, "Popen", PausingWorker), \
            patch.object(os, "execvp", side_effect=RuntimeError("unexpected fallback")), \
            patch.object(os, "execv", side_effect=RuntimeError("unexpected fallback")):
        return remove.cli(["rm", "-rf", "--", "tree"])


def interrupt(case, boundary):
    pid, master = pty.fork()
    if pid == 0:
        status = 1
        try:
            signal.signal(signal.SIGINT, signal.default_int_handler)
            # Bound waitpid even if the launcher hangs or ignores SIGHUP.
            # Only the private PTY child gets the alarm.
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGALRM})
            signal.alarm(TIMEOUT)
            status = launch(case, boundary)
        finally:
            os._exit(status)

    sent = False
    transcript = b""
    deadline = time.monotonic() + TIMEOUT
    try:
        while True:
            remaining = deadline - time.monotonic()
            require(remaining > 0 and select.select([master], [], [], remaining)[0],
                    "timed out waiting for the interrupt test")
            try:
                chunk = os.read(master, 1024)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not chunk:
                break
            transcript += chunk
            require(len(transcript) < 8192, "unexpected terminal output")
            if not sent and b"ARMED" in transcript:
                os.write(master, b"\x03")
                sent = True
    finally:
        os.close(master)
        _, status = os.waitpid(pid, 0)
    require(sent and os.waitstatus_to_exitcode(status) == 130 and
            b"interrupted, check the directory" in transcript and b"system rm" not in transcript,
            "Ctrl+C did not stop the launcher cleanly at the requested boundary")
