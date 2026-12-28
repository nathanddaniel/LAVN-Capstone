"""Run a local media child on a borrowed descriptor with bounded output."""

import subprocess
from threading import Event, Thread
from time import monotonic


class MediaProcessTimeout(Exception):
    pass


class MediaProcessLimit(Exception):
    pass


class MediaProcessFailed(Exception):
    def __init__(self, output=b""):
        super().__init__("the local media subprocess failed")
        self._output = output


def run_media_process(command, stream, deadline, *, limit, capture_diagnostics=False):
    if monotonic() >= deadline:
        raise MediaProcessTimeout
    data = bytearray()
    finished = Event()
    failure = None
    stderr = subprocess.STDOUT if capture_diagnostics else subprocess.DEVNULL
    with subprocess.Popen(command, stdin=stream, stdout=subprocess.PIPE, stderr=stderr) as process:
        def drain():
            nonlocal failure
            try:
                while chunk := process.stdout.read(min(32 * 1024, limit + 1)):
                    if len(data) + len(chunk) > limit:
                        failure = MediaProcessLimit
                        return
                    data.extend(chunk)
            except OSError:
                failure = MediaProcessFailed
            finally:
                finished.set()

        reader = Thread(target=drain, name="recording-media-output")
        try:
            try:
                reader.start()
            except RuntimeError:
                raise MediaProcessFailed from None
            if not finished.wait(max(0, deadline - monotonic())):
                raise MediaProcessTimeout
            if failure is not None:
                raise failure
            if process.wait(timeout=max(0, deadline - monotonic())) != 0:
                raise MediaProcessFailed(data)
        except subprocess.TimeoutExpired:
            raise MediaProcessTimeout from None
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            if reader.ident is not None:
                reader.join()
    return data
