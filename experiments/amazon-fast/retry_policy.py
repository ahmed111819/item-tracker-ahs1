"""Retry limits and rest periods for the experimental Amazon scanners."""

from random import randint

MAX_ATTEMPTS = 4


def random_rest_seconds():
    return randint(60, 300)
