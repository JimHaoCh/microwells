"""Keep one hardware worker awake and reject disrupted execution timelines."""
import ctypes
import sys
import time


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

# The worker checks at least twice a second during waits. Allow serial timeouts
# and scheduler jitter, but do not run the next action after a prolonged stall.
MAX_CHECKPOINT_GAP = 5.0
SLEEP_TOLERANCE = 0.5


class PowerGuard:
    """Start, check and close on the same worker. No callbacks or polling thread."""

    def __init__(self):
        self._kernel = None
        self._previous = None
        self._last = None

    def start(self) -> bool:
        if self._last is not None:
            return self._previous is not None
        if sys.platform == "win32":
            try:
                kernel = ctypes.WinDLL("kernel32")
                kernel.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
                kernel.SetThreadExecutionState.restype = ctypes.c_uint32
                kernel.QueryUnbiasedInterruptTime.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
                kernel.QueryUnbiasedInterruptTime.restype = ctypes.c_int
                previous = kernel.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            except (AttributeError, OSError) as exc:
                raise RuntimeError("Windows idle sleep protection could not be enabled.") from exc
            if not previous:
                raise RuntimeError("Windows idle sleep protection could not be enabled.")
            self._kernel = kernel
            self._previous = previous
        try:
            self._last = self._sample()
        except Exception:
            self.close()
            raise
        return self._previous is not None

    def _sample(self):
        # Independent of the workflow clock, which can be simulated. Windows
        # QPC includes suspended time, unbiased interrupt time excludes it.
        elapsed = time.monotonic()
        wall = time.time()
        awake = elapsed
        if self._kernel is not None:
            ticks = ctypes.c_uint64()
            try:
                ok = self._kernel.QueryUnbiasedInterruptTime(ctypes.byref(ticks))
            except OSError as exc:
                raise RuntimeError("Windows sleep monitoring failed.") from exc
            if not ok:
                raise RuntimeError("Windows sleep monitoring failed.")
            awake = ticks.value / 10_000_000
        return elapsed, wall, awake

    def check(self) -> None:
        if self._last is None:
            return
        sample = self._sample()
        elapsed, wall, awake = (now - then for now, then in zip(sample, self._last))
        if (not 0 <= elapsed <= MAX_CHECKPOINT_GAP
                or abs(wall - elapsed) > MAX_CHECKPOINT_GAP
                or awake < 0 or abs(elapsed - awake) > SLEEP_TOLERANCE):
            raise RuntimeError("Sleep or a timing interruption was detected. Verify both devices before restarting.")
        self._last = sample

    def close(self) -> None:
        self._last = None
        if self._previous is not None:
            try:
                restored = self._kernel.SetThreadExecutionState(ES_CONTINUOUS | self._previous)
            except OSError as exc:
                raise RuntimeError("Windows idle sleep protection could not be released.") from exc
            if not restored:
                raise RuntimeError("Windows idle sleep protection could not be released.")
            self._previous = None
            self._kernel = None
