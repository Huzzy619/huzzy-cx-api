"""Small helpers for audit HTTP views."""


def page_bounds(page: int, page_size: int) -> tuple[int, int, int]:
    size = min(max(page_size, 1), 100)
    number = max(page, 1)
    return number, size, (number - 1) * size
