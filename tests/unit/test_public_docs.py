"""Offline checks for the public entry points. Source versions may be ahead of stable."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_stable_installation_instructions_agree():
    guide = read("docs/setup/self-install-pypi.ru.md").split("## Историческая инструкция")[0]
    page = read("docs/index.html")
    pins = r"acp-gateway==([\w.+-]+)"
    (version,) = re.findall(pins, read("README.md"))
    assert re.findall(pins, guide) == [version]
    assert re.findall(pins, page) == [version]
    assert f"v{version}<" in page
    assert f"update-{version}.ru.md" in guide
    assert (ROOT / f"docs/releases/{version}.md").is_file()
    assert (ROOT / f"docs/setup/update-{version}.ru.md").is_file()


def test_public_links():
    page = read("docs/index.html")
    readme = read("README.md")
    for link in re.findall(r"\]\(([^)]+)\)", readme):
        if not link.startswith(("https://", "#")):
            assert (ROOT / link.split("#")[0]).exists(), link

    repo = "https://github.com/Lujker/acp-gateway/"
    for link in re.findall(r'href="([^"]+)"', page):
        if link.startswith("#"):
            assert f'id="{link[1:]}"' in page, link
        elif link.startswith((repo + "blob/", repo + "tree/")):
            assert (ROOT / link.removeprefix(repo).split("/", 2)[2]).exists(), link
        else:
            assert link.startswith("https://"), link

    (support,) = re.findall(r'"(https://[^"]+)"', read(".github/FUNDING.yml"))
    assert support in readme
    assert support in page
