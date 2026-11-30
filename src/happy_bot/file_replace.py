"""Hold a Linux write lease across a short replacement of an assessed regular file."""

import fcntl
import os
import signal
import subprocess
import sys
from contextlib import contextmanager


def stamp(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_ctime_ns, info.st_size


@contextmanager
def exclusive_access(fd):
    # Only the helper receives the lease-break signal. Other openers wait in
    # the kernel, and an already-open file makes the lease fail before mutation.
    with subprocess.Popen([sys.executable, "-I", __file__, str(fd)], pass_fds=(fd,),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            if child.stdout.read(1) != b"1":
                raise OSError("Cannot obtain exclusive access to replace the file. Close other users of the file and try again.")
            yield
        finally:
            child.stdin.close()


def main():
    fd = int(sys.argv[1])
    signal.signal(signal.SIGIO, signal.SIG_IGN)
    fcntl.fcntl(fd, fcntl.F_SETOWN, os.getpid())
    try:
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
    except OSError:
        return
    try:
        os.write(1, b"1")
        os.read(0, 1)  # EOF also releases the lease if the daemon exits.
    finally:
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)


if __name__ == "__main__":
    main()
