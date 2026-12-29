"""Offline checks for public entry points. Source versions may be ahead of stable."""

import re
import tomllib
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parents[2]
READMES = ("README.md", "README.ru.md")


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.references = set()
        self.links = set()
        self.languages = set()
        self.scenes = set()
        self.views = set()
        self.assets = []

    def handle_starttag(self, tag, raw):
        attrs = dict(raw)
        if "id" in attrs:
            assert attrs["id"] not in self.ids
            self.ids.add(attrs["id"])
        for attr, values in (
            ("data-lang", self.languages),
            ("data-scene", self.scenes),
            ("data-view", self.views),
        ):
            if attr in attrs:
                values.add(attrs[attr])
        for attr in ("aria-labelledby", "aria-describedby", "aria-controls"):
            self.references.update(attrs.get(attr, "").split())
        if localized := attrs.get("data-guide-ru"):
            assert tag == "a" and attrs.get("href") and attrs.get("data-ru")
            self.links.add(localized)
        if href := attrs.get("href"):
            if href.startswith("#"):
                self.references.add(href[1:])
            elif tag == "a":
                self.links.add(href)
            else:
                assert tag == "link" and attrs.get("rel") == "icon"
                assert href.startswith("data:image/svg+xml,")
        if "src" in attrs or "srcset" in attrs:
            self.assets.append(tag)


def test_stable_installation_instructions_agree():
    guide = read("docs/setup/self-install-pypi.ru.md").split("## Историческая инструкция")[0]
    distribution = read("docs/setup/distribution.md").split("## Release bundle")[0]
    page = read("docs/index.html")
    pins = r"acp-gateway==([\w.+-]+)"
    (version,) = re.findall(pins, read("README.md"))
    for source in (read("README.ru.md"), guide, distribution, page):
        assert re.findall(pins, source) == [version]
    assert f"v{version}<" in page
    assert f'/releases/tag/v{version}"' in page
    assert f"/blob/v{version}/docs/setup/update-{version}.ru.md" in page
    assert f"/blob/v{version}/docs/setup/self-install-pypi.ru.md" in page
    for language in ("", ".ru"):
        assert f"/blob/v{version}/docs/setup/client-hub{language}.md" in page
    assert "acpgw inbox --attention" in page
    assert f"update-{version}.ru.md" in guide
    assert (ROOT / f"docs/releases/{version}.md").is_file()
    assert (ROOT / f"docs/setup/update-{version}.ru.md").is_file()


def test_published_site_and_localized_readmes_agree_with_package_metadata():
    project = tomllib.loads(read("pyproject.toml"))["project"]
    site = project["urls"]["Homepage"]
    assert site == "https://lujker.github.io/acp-gateway/"
    html = read("docs/index.html")
    for language, filename in (("en", "README.md"), ("ru", "README.ru.md")):
        assert f"({site}?lang={language})" in read(filename)
    assert f'property="og:url" content="{site}"' in html
    assert f'property="og:image" content="{site}preview.png"' in html


def test_offline_page_routes_and_links():
    page = Page()
    html = read("docs/index.html")
    page.feed(html)
    page.close()
    assert not page.assets
    assert not page.references - page.ids
    assert page.languages == {"en", "ru"}
    assert page.scenes == page.views == {"request", "allowed", "denied", "saved"}
    assert "navigator.clipboard.writeText" in html
    assert "fetch(" not in html and "XMLHttpRequest" not in html
    assert not re.search(r"@import|url\(\s*['\"]?https?://", html)
    repo = "https://github.com/Lujker/acp-gateway/"
    for link in page.links:
        assert link.startswith("https://"), link
        if link.startswith((repo + "blob/", repo + "tree/")):
            path = link.removeprefix(repo).split("/", 2)[2].partition("#")[0]
            assert (ROOT / path).exists(), link


@pytest.mark.parametrize("filename", READMES)
def test_readme_navigation_and_support(filename):
    readme = read(filename)
    for link in re.findall(r"\]\(([^)]+)\)", readme):
        if not link.startswith("https://"):
            path, _, heading = link.partition("#")
            target = ROOT / (path or filename)
            assert target.is_file(), link
            if heading:
                titles = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.M)
                assert heading in [
                    "-".join(re.sub(r"[^\w\s-]", "", title).lower().split()) for title in titles
                ], link
    assert "docs/banner.svg" in readme and "docs/index.html" in readme
    assert all(f"({other})" in readme for other in READMES if other != filename)
    (support,) = re.findall(r'"(https://[^"]+)"', read(".github/FUNDING.yml"))
    assert support in readme
    assert support in read("docs/index.html")
    assert "/result JOB_ID" in readme and "/delivery JOB_ID" in readme


def test_banner_is_a_self_contained_svg():
    source = read("docs/banner.svg")
    assert "<!" not in source
    svg = ElementTree.fromstring(source)  # noqa: S314 — checked-in source, no DTD or entities
    assert svg.tag == "{http://www.w3.org/2000/svg}svg"
    assert svg.findtext("{*}title") == "ACP Gateway"
    for item in svg.iter():
        assert item.tag.split("}")[-1] not in {"script", "foreignObject", "image"}
        assert not any(key.startswith("on") or key.endswith("href") for key in item.attrib)


def test_pypi_description_has_standalone_links_and_consistent_funding():
    project = tomllib.loads(read("pyproject.toml"))["project"]
    description = project["readme"]
    if isinstance(description, str):
        markdown = read(description)
    else:
        assert description["content-type"] == "text/markdown"
        markdown = description["text"] if "text" in description else read(description["file"])
    links = re.findall(r"\]\(([^)]+)\)", markdown)
    assert links and all(url.startswith("https://") for url in links)
    assert any(url.endswith("/docs/banner.svg") for url in links)
    assert any(url.endswith("/README.ru.md") for url in links)
    assert project["urls"]["Documentation"] in links
    (support,) = re.findall(r'"(https://[^"]+)"', read(".github/FUNDING.yml"))
    assert project["urls"]["Funding"] == support and support in links
    assert "uv tool install --python 3.12 acp-gateway" in markdown
    assert "/delivery JOB_ID" in markdown and "/result JOB_ID" in markdown
