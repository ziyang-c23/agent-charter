import re
import math
from datetime import datetime


def parse_timestamp(value, *, milliseconds=False, epoch=False):
    if isinstance(value, str) and re.match(r"\d{4}-\d\d-\d\d", value):
        parsed = datetime.fromisoformat(value)
        return parsed.timestamp() if epoch else parsed
    n = float(value)
    if not math.isfinite(n):
        raise ValueError("invalid timestamp")
    seconds = n / 1000 if milliseconds or n > 1e11 else n
    return seconds if epoch else datetime.fromtimestamp(seconds)
