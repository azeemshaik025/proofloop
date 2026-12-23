import math

CONFIDENCE = 0.95
MIN_PASSES = 5
TOO_RARE_PASSES = 59


def passes_needed(failure_rate: float) -> int:
    """Clean passes in a row that a bug failing this often would survive only 5% of the time."""
    if failure_rate <= 0:
        return TOO_RARE_PASSES
    if failure_rate >= 1:
        return MIN_PASSES
    return max(MIN_PASSES, math.ceil(math.log(1 - CONFIDENCE) / math.log(1 - failure_rate)))
