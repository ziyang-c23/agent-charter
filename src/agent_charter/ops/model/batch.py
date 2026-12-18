"""Only the main thread applies probe results and publishes files."""
import signal
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from threading import Event, current_thread, main_thread

CANCELLED = Event()


@contextmanager
def interruptible(enabled):
    if not enabled or current_thread() is not main_thread():
        yield
        return
    CANCELLED.clear()
    previous = signal.signal(signal.SIGTERM, lambda *_: CANCELLED.set())
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
        CANCELLED.clear()


def completed(jobs, perform):
    """Bound in-flight work, drain finished futures before returning on TERM."""
    def invoke(job):
        if not CANCELLED.is_set():
            return perform(job)

    pool = ThreadPoolExecutor(max_workers=4)
    pending = {}
    jobs = iter(jobs)
    try:
        while True:
            while len(pending) < 4 and not CANCELLED.is_set():
                job = next(jobs, None)
                if job is None:
                    break
                pending[pool.submit(invoke, job)] = job
            if not pending:
                return
            stopping = CANCELLED.is_set()
            if stopping:
                done = [f for f in pending if f.done() and not f.cancelled()]
            else:
                done, _ = wait(pending, timeout=0.025, return_when=FIRST_COMPLETED)
            for future in done:
                result = future.result()
                job = pending.pop(future)
                if result is not None:
                    yield job, result
            if stopping:
                return
    finally:
        pool.shutdown(wait=not CANCELLED.is_set(), cancel_futures=True)
