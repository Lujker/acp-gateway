"""Grouping for private Telegram panels with long lists and long selection footers."""

import pytest

from acp_gateway.channels.telegram_format import system_chunks
from acp_gateway.channels.telegram_pages import panel_part, panel_window


@pytest.mark.parametrize("value", ["", "0", "00", "-1", "3.0", "100", "\u0661", "x", "2 "])
def test_rejects_bad_parts(value):
    with pytest.raises(ValueError):
        panel_part(value)


def test_one_section_and_clamping_when_the_list_shrinks():
    for value in ("1", "2", "last", "99"):
        section, suffix, buttons = panel_window(
            [32, 54], panel_part(value), "/updates 0", destination="current", reserved=400
        )
        assert section == slice(0, 2)
        assert not suffix and not buttons


@pytest.mark.parametrize("reserve", [300, 400])
@pytest.mark.parametrize("length", [0, 300, 1050])
def test_all_items_fit_in_one_card_per_page_with_long_unicode_footer(reserve, length):
    blocks = [str(n) + "🔎" * width for n, width in enumerate([120, 450, 49, 64, 259] * 8)]
    destination = "🧪" * length
    seen = []
    for part in range(1, len(blocks) + 1):
        window, suffix, buttons = panel_window(
            [len(s) for s in blocks],
            part,
            "/updates 0",
            destination=destination,
            reserved=reserve,
        )
        assert suffix and blocks[window]
        seen.extend(blocks[window])
        message = "\n\n".join(["x" * (reserve - 40) + suffix, *blocks[window], destination])
        assert len(system_chunks(message)) == 1
        if window.stop == len(blocks):
            break
        assert buttons[-1][1] == f"/updates 0 {part + 1}"
    assert seen == blocks
