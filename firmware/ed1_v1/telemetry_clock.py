"""Explicit UTC epoch normalization and ticks-wrap-safe scheduling."""


def unix_seconds(clock, synchronized=False):
    if synchronized is not True:
        raise ValueError("clock synchronization required before timestamping data")
    epoch = clock.gmtime(0)[0]
    if epoch not in (1970, 2000):
        raise ValueError("unsupported firmware epoch")
    raw = clock.time()
    if type(raw) is not int:
        raise ValueError("integer seconds required")
    value = raw + (946684800 if epoch == 2000 else 0)
    if not 1704067200 <= value <= 4102444800:
        raise ValueError("clock outside supported range")
    return value


class MonotonicSeconds:
    def __init__(self, clock):
        self.clock = clock
        self.previous = clock.ticks_ms()
        self.elapsed_ms = 0

    def now(self):
        current = self.clock.ticks_ms()
        delta = self.clock.ticks_diff(current, self.previous)
        if delta < 0:
            raise ValueError("scheduler stalled beyond ticks half-period; reinitialize")
        self.previous = current
        self.elapsed_ms += delta
        return self.elapsed_ms / 1000
