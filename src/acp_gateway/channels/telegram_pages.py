"""Page long Telegram dashboards without splitting a single target or losing its buttons."""

from acp_gateway.channels.telegram_format import LIMIT


def panel_part(value: str) -> int | None:
    if value == "last":
        return None
    if not value.isascii() or not value.isdigit() or len(value) > 2 or int(value) < 1:
        raise ValueError("invalid panel part")
    return int(value)


def panel_window(
    sizes, requested, command, *, destination, reserved, previous=None, following=None
):
    """Keep complete items together. The destination footer is added later by _panel.

    A source page is fetched as one unit. Within that page the same item slice
    drives both the text and the actions, even after the list shrinks.
    """
    # The caller reserves space for the heading, hints and system formatting.
    budget = LIMIT - len(destination) - reserved
    pages = []
    start = used = 0
    for index, length in enumerate(sizes):
        size = length + 2
        if used and used + size > budget:
            pages.append(slice(start, index))
            start = index
            used = 0
        used += size
    pages.append(slice(start, len(sizes)))
    number = min(requested or len(pages), len(pages))
    back = f"{command} {number - 1}" if number > 1 else f"{previous} last" if previous else None
    onward = f"{command} {number + 1}" if number < len(pages) else following
    nav = []
    if back:
        nav.append(("← Назад", back))
    if onward:
        nav.append(("Далее →", onward))
    section = f" · часть {number}/{len(pages)}" if len(pages) > 1 else ""
    return pages[number - 1], section, nav
