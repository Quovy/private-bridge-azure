"""Builds the customer guide PDF from guide.html, with headless Chromium.

    python3 docs/customer-guide/build.py            # private-bridge-guide.pdf
    python3 docs/customer-guide/build.py --md DIR   # also DIR/index.html (single file) and DIR/index.md

INSTALLER_VERSION is the one place the guide's release is stamped. The bridge and agent versions
come from that release's releases.json entry, so the guide cannot name a pair that never shipped.
Bump it only after re-checking the guide's claims against that tag.

Chromium is Playwright's (npx playwright install chromium), else Chrome or Chromium on PATH,
or the CHROME environment variable.
"""

import argparse
import base64
import glob
import html.parser
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

INSTALLER_VERSION = "0.7.3"
GUIDE_DATE = "30 November 2026"


def newest_first(pattern):
    """Playwright build directories (chromium-1200) by build number, newest first."""
    paths = glob.glob(os.path.expanduser(pattern))
    return sorted(paths, key=lambda p: int(re.search(r"chromium-(\d+)", p).group(1)), reverse=True)


HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SOURCE = HERE / "guide.html"
WORDMARK = HERE / "quovy-wordmark.svg"
PDF = HERE / "private-bridge-guide.pdf"
sys.path.insert(0, str(ROOT / "scripts"))
from release_notes import release_entry

CHROME_CANDIDATES = (
    *newest_first(
        "~/Library/Caches/ms-playwright/chromium-*/chrome-mac*/"
        "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
    ),
    *newest_first("~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "google-chrome",
    "chromium",
)


def wordmark():
    svg = WORDMARK.read_text()
    svg = svg[svg.index("<svg") :]
    return svg.replace('fill="black"', 'fill="currentColor"')


def font_data(match):
    data = base64.b64encode((HERE / "fonts" / match.group(1)).read_bytes()).decode()
    return f'url("data:font/ttf;base64,{data}")'


def render():
    """The guide as one self-contained page: versions filled, fonts and wordmark inlined."""
    entry = release_entry(INSTALLER_VERSION)
    values = {
        "installer": INSTALLER_VERSION,
        "bridge": entry["bridge"],
        "agent": entry["agent"],
        "date": GUIDE_DATE,
        "wordmark": wordmark(),
    }

    def fill(match):
        if match.group(1) not in values:
            raise SystemExit(f"unfilled placeholder {match.group(0)}")
        return values[match.group(1)]

    out = re.sub(r"\{\{([^}]*)\}\}", fill, SOURCE.read_text())
    return re.sub(r'url\("fonts/([\w.-]+)"\)', font_data, out)


def chrome():
    override = os.environ.get("CHROME")
    for candidate in ((override,) if override else CHROME_CANDIDATES):
        path = candidate if os.path.isabs(candidate) else shutil.which(candidate)
        if path and os.path.exists(path):
            return path
    raise SystemExit("needs Chromium: npx playwright install chromium, or set CHROME")


def print_pdf(page, target):
    with tempfile.TemporaryDirectory() as tmp:
        source = pathlib.Path(tmp) / "guide.html"
        source.write_text(page)
        result = subprocess.run(
            [
                chrome(),
                "--headless",
                "--no-pdf-header-footer",
                f"--user-data-dir={tmp}/profile",
                f"--print-to-pdf={target}",
                source.as_uri(),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            raise SystemExit(f"Chromium failed ({result.returncode}):\n{result.stderr}")


HEADING = {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### "}


class MarkdownTwin(html.parser.HTMLParser):
    """A plain-text twin of the guide for readers that do not render HTML. Drops styles,
    SVG internals and the TOC; keeps headings, paragraphs, lists, tables and code."""

    SKIP = frozenset({"svg", "nav"})
    BLOCK = frozenset({"p", "li", "h1", "h2", "h3", "h4", "figcaption", "tr", "div", "section"})

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.line = ""
        self.skip = 0
        self.in_pre = False
        self.row = None
        self.cell = None
        self.header_row = False
        self.label = None

    def flush(self, prefix=""):
        text = self.line if self.in_pre else re.sub(r"\s+", " ", self.line).strip()
        if text:
            self.out.append(prefix + text)
        self.line = ""

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
            if tag == "svg":
                self.label = dict(attrs).get("aria-label")
        if self.skip:
            return
        if tag == "tr":
            self.row = []
            self.header_row = False
        elif tag in ("td", "th"):
            self.cell = ""
            self.header_row = self.header_row or tag == "th"
        elif tag == "pre":
            self.flush()
            self.out.append("```")
            self.in_pre = True
        elif tag == "code" and not self.in_pre:
            self.write("`")
        elif tag == "br":
            self.write(" ")
        elif tag in self.BLOCK:
            self.flush()

    def handle_endtag(self, tag):
        if self.skip:
            if tag in self.SKIP:
                self.skip -= 1
                if tag == "svg" and self.label:
                    self.out.append(f"[Diagram: {self.label}]")
                    self.label = None
            return
        if tag in ("td", "th") and self.row is not None:
            self.row.append(re.sub(r"\s+", " ", self.cell or "").strip().replace("|", "\\|"))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.out.append("| " + " | ".join(self.row) + " |")
            if self.header_row:
                self.out.append("|" + "---|" * len(self.row))
            self.row = None
        elif tag == "pre":
            self.out.extend(self.line.rstrip("\n").split("\n"))
            self.line = ""
            self.out.append("```")
            self.in_pre = False
        elif tag == "code" and not self.in_pre:
            self.write("`")
        elif tag == "table":
            self.out.append("")
        elif tag in HEADING:
            self.flush(HEADING[tag])
            self.out.append("")
        elif tag == "li":
            self.flush("- ")
        elif tag in self.BLOCK:
            self.flush()
            if tag == "p":
                self.out.append("")

    def write(self, data):
        if self.cell is not None:
            self.cell += data
        else:
            self.line += data

    def handle_data(self, data):
        if not self.skip:
            self.write(data)


def markdown_twin(page):
    parser = MarkdownTwin()
    parser.feed(page.split("<body>", 1)[1])
    parser.flush()
    text = "\n".join(parser.out)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--md", metavar="DIR", help="also write DIR/index.html and DIR/index.md")
    args = parser.parse_args(argv)

    page = render()
    print_pdf(page, PDF)
    print(f"wrote {PDF.relative_to(ROOT)} (installer {INSTALLER_VERSION})")
    if args.md:
        out = pathlib.Path(args.md)
        out.mkdir(parents=True, exist_ok=True)
        (out / "index.html").write_text(page)
        (out / "index.md").write_text(markdown_twin(page))
        print(f"wrote {out}/index.html and index.md")


if __name__ == "__main__":
    main(sys.argv[1:])
