"""A tiny calculator with one deliberate bug."""


def add(a, b):
    return a + b


def subtract(a, b):
    # BUG: should be a - b
    return a + b


def multiply(a, b):
    return a * b
