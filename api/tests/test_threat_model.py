"""Every boundary in docs/threat-model.md names a test that still exists."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = re.compile(r"api/tests/(test_\w+\.py)::(test_\w+)")


def test_every_boundary_names_an_existing_test():
    doc = (ROOT / "docs" / "threat-model.md").read_text(encoding="utf-8")
    references = REFERENCE.findall(doc)
    assert len(references) >= 20
    missing = [
        f"{module}::{name}"
        for module, name in references
        if not re.search(
            rf"def {name}\(", (ROOT / "api" / "tests" / module).read_text(encoding="utf-8")
        )
    ]
    assert missing == []
