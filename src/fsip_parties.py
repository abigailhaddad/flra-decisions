"""FSIP party names, from a decision's own page.

The page title (the <title> and the <h1>) is FLRA's title field for the decision, e.g.
"In the Matter of SOCIAL SECURITY ADMINISTRATION and AMERICAN FEDERATION OF GOVERNMENT EMPLOYEES,
COUNCIL 220". The listing has the same names but is empty for 1,058 of 1,072 rows; the page has them.

Two defects in that title field are repaired:
  * a leading "In the Matter of" is dropped (some pages have it, most do not);
  * where the editor typed line breaks without spaces the title comes out glued
    ("...MANAGEMENTandAMERICAN FEDERATION OF GOVERNMENTEMPLOYEES"). If the decision text opens with
    a caption ("In the Matter of ... Case No."), and the caption has the same letters as the title once
    spaces are ignored, the caption's spacing is used. Otherwise only a lowercase "and" stuck
    between capitals is spaced out; other glued words are left as FLRA wrote them (the caller can see this
    in the `parties_source` it records).

parties_from_page(page_html, text="") returns (parties, source); source is "title", "title+caption" or
"title+and_split"; ("", "none") if the page has no usable title.
"""
import html as htmllib
import re

from bs4 import BeautifulSoup

PREFIX = re.compile(r"^\s*In the Matter of\s*", re.I)
CAPTION = re.compile(r"In the Matter of\s+(.{10,600})", re.I | re.S)
ENDS = re.compile(r"\b(?:Case\s+No\.?|\d{2,4}\s+FSIP\s+\d+|DECISION|ARBITRATOR|ARBITRATION|ORDER)\b", re.I)
GLUED_AND = re.compile(r"(?<=[A-Z,.])(and)(?=[A-Z])")  # lowercase only: never inside an upper-case word


def _ws(s):
    return re.sub(r"\s+", " ", htmllib.unescape(s or "").replace("\xa0", " ")).strip()


def _letters(s):
    return re.sub(r"[^A-Za-z0-9]", "", s)  # case kept: a caption with different capitals is not the same text


def page_title(page_html):
    soup = BeautifulSoup(page_html, "lxml")
    t = soup.title.get_text() if soup.title else ""
    return PREFIX.sub("", _ws(t)).strip()


def caption_matching(title, text):
    """The caption in the decision text whose letters equal the title's, with the text's own spacing."""
    want = _letters(title)
    if not want or not text:
        return None
    for m in CAPTION.finditer(text[:3000]):
        cap = m.group(1)
        got, end = "", None
        for i, ch in enumerate(cap):
            if re.match(r"[A-Za-z0-9]", ch):
                got += ch
                if got == want:
                    end = i + 1
                    break
                if not want.startswith(got):
                    break
        if end:
            return _ws(re.sub(r"(?:(?<=\s)|^)\)(?=\s|$)", " ", cap[:end]))  # old captions have a column of lone ")" tokens; ")" closing a "(" stays
    return None


def parties_from_page(page_html, text=""):
    title = page_title(page_html)
    if not title:
        return "", "none"
    cap = caption_matching(title, text)
    if cap and cap != title:
        return cap, "title+caption"
    split = GLUED_AND.sub(r" \1 ", title)
    if split != title:
        return _ws(split), "title+and_split"
    return title, "title"
