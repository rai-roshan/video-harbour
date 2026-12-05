"""Supervise one transfer process group until completion or scheduler disconnect."""
import os
import select
import signal
import subprocess
import sys
import time


def main():
    # The inherited scheduler lock stays open until this group has been drained.
    child = subprocess.Popen([sys.executable, *sys.argv[1:]], start_new_session=True,
                             stdin=subprocess.DEVNULL)
    try:
        while child.poll() is None:
            if select.select([sys.stdin.buffer], [], [], 0.1)[0]:
                break
    finally:
        while True:
            child.poll()  # Reap a finished group leader before checking descendants.
            try:
                os.killpg(child.pid, 0)
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                break
            except PermissionError:
                # Darwin can return EPERM while the last group member is exiting.
                # Keep the inherited worker lock until the group actually disappears.
                pass
            time.sleep(0.02)
        child.wait()
    return child.returncode


if __name__ == "__main__":
    sys.exit(main())
