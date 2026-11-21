"""Compile every stp/locale/*/LC_MESSAGES/django.po to .mo (no GNU gettext needed)."""
import sys
from pathlib import Path

import polib

root = Path(__file__).resolve().parent.parent / "stp" / "locale"
count = 0
for po_path in sorted(root.glob("*/LC_MESSAGES/django.po")):
    polib.pofile(str(po_path)).save_as_mofile(str(po_path.with_suffix(".mo")))
    count += 1
print(f"compiled {count} catalog(s)")
sys.exit(0)
