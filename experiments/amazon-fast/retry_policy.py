"""Retry limits and rest periods for the experimental Amazon scanners."""

from random import randint

RETRY_DELAYS_SECONDS = (5, 10, 15, 20)
MAX_ATTEMPTS = 1 + len(RETRY_DELAYS_SECONDS)


def random_rest_seconds():
    return randint(60, 300)
