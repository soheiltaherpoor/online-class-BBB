"""Minimal msgid extractor (no GNU gettext): merges new strings into stp/locale/<lang>/LC_MESSAGES/django.po."""
import re
import sys
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parent.parent
PY = re.compile(r"""\b(?:_|gettext|gettext_lazy|ugettext)\(\s*(?P<q>["'])(?P<s>(?:\\.|(?!(?P=q)).)*)(?P=q)\s*[,)]""", re.S)
TRANS = re.compile(r"""\{%\s*trans\s+(?P<q>["'])(?P<s>(?:\\.|(?!(?P=q)).)*)(?P=q)""")
BLOCK = re.compile(r"\{%\s*blocktrans[^%]*%\}(.*?)\{%\s*endblocktrans\s*%\}", re.S)
PLUR = re.compile(r"""verbose_name(?:_plural)?\s*=\s*_\(""")


def unescape(s):
    return s.replace("\\'", "'").replace('\\"', '"').replace("\\n", "\n")


def collect():
    found = {}
    for p in sorted(ROOT.glob("stp/**/*.py")) + sorted(ROOT.glob("config/*.py")):
        if "tests" in p.parts or "migrations" in p.parts:
            continue
        for m in PY.finditer(p.read_text()):
            found.setdefault(unescape(m.group("s")), str(p.relative_to(ROOT)))
    for p in sorted(ROOT.glob("stp/templates/**/*.html")):
        t = p.read_text()
        for m in TRANS.finditer(t):
            found.setdefault(unescape(m.group("s")), str(p.relative_to(ROOT)))
        for m in BLOCK.finditer(t):
            body = re.sub(r"\{\{\s*(\w+)\s*\}\}", r"%(\1)s", " ".join(m.group(1).split()))
            if "{% plural" not in body:
                found.setdefault(body, str(p.relative_to(ROOT)))
    return found


if __name__ == "__main__":
    lang = sys.argv[1] if len(sys.argv) > 1 else "fa"
    po_path = ROOT / "stp" / "locale" / lang / "LC_MESSAGES" / "django.po"
    po = polib.pofile(str(po_path)) if po_path.exists() else polib.POFile()
    po.metadata = po.metadata or {"Content-Type": "text/plain; charset=UTF-8", "Language": lang, "MIME-Version": "1.0", "Content-Transfer-Encoding": "8bit"}
    have = {e.msgid for e in po}
    new = 0
    for msgid, where in collect().items():
        if msgid not in have:
            po.append(polib.POEntry(msgid=msgid, msgstr="", occurrences=[(where, "")]))
            new += 1
    po.save(str(po_path))
    print(f"{new} new, {len(po)} total, {len([e for e in po if not e.msgstr])} untranslated")
