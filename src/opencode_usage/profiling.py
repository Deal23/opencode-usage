"""Best-effort, standard-library-only timing for local workflows."""
from contextlib import contextmanager
import math
from time import perf_counter


def _clock():
    """Return a finite monotonic reading, or None when timing is unavailable."""
    try:
        value = perf_counter()
        return value if math.isfinite(value) else None
    except Exception:
        return None


def _milliseconds(started, finished):
    if started is None or finished is None:
        return 0.0
    try:
        value = (finished - started) * 1000.0
        if math.isfinite(value) and value >= 0:
            return value
    except Exception:
        pass
    return 0.0


def _rounded(value):
    try:
        value = float(value)
        if not math.isfinite(value) or value < 0:
            return 0.0
        return round(value, 3) or 0.0
    except Exception:
        return 0.0


class StageTimer:
    """Collect nonnegative millisecond timings without affecting the workflow.

    Stage names are intentionally small and stable so results can be persisted in
    ``last-sync.json`` and displayed by automation commands. Timing failures are
    swallowed: profiling must never change command success or mask an exception
    from the measured operation.
    """

    def __init__(self, stages=()):
        self._started = _clock()
        self._values = {stage: 0.0 for stage in stages}
        self._finished = False

    @contextmanager
    def stage(self, name):
        started = _clock()
        try:
            yield
        finally:
            self._record(name, _milliseconds(started, _clock()))

    def _record(self, name, elapsed):
        try:
            self._values[name] = _rounded(self._values.get(name, 0.0) + elapsed)
        except Exception:
            pass

    def finish(self, name='total'):
        """Record total elapsed time once and return a JSON-safe snapshot."""
        if not self._finished:
            self._record(name, _milliseconds(self._started, _clock()))
            self._finished = True
        return self.as_dict()

    def as_dict(self):
        try:
            return {name: _rounded(value) for name, value in self._values.items()}
        except Exception:
            return {name: 0.0 for name in self._values}
