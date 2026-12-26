#!/usr/bin/env python3
"""Bundle a reviewed Agency Agents checkout (requires PyYAML)."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

import yaml

SOURCE_REPO = "https://github.com/msitarzewski/agency-agents"
EXCLUDED_SLUGS = {
    "security-ai-generated-code-auditor",
    "security-appsec-engineer",
    "security-architect",
    "security-blockchain-security-auditor",
    "security-cloud-security-architect",
    "security-penetration-tester",
    "security-threat-detection-engineer",
    "security-threat-intelligence-analyst",
    "testing-api-tester",
}
# Update only after reviewing changed or added upstream prompts and their metadata.
REVIEWED_CONTENT_SHA256 = (
    "0b8d1501c5b86ef38bf45d469464294b1f7b4a8d0bf2906de33b298831058970"
)
OUT = Path(__file__).resolve().parents[1] / "api" / "brain" / "data"


def sync(checkout: Path) -> None:
    license_text = (checkout / "LICENSE").read_bytes()
    if not license_text.startswith(b"MIT License"):
        raise ValueError("Expected the upstream MIT License")
    division_bytes = (checkout / "divisions.json").read_bytes()
    divisions = json.loads(division_bytes)["divisions"]
    digest = hashlib.sha256()
    personas = []
    seen = set()
    for division in sorted(divisions):
        for path in sorted((checkout / division).rglob("*.md")):
            slug = path.stem
            if slug in seen:
                raise ValueError(f"Duplicate persona slug: {slug}")
            seen.add(slug)
            if slug in EXCLUDED_SLUGS:
                continue
            raw = path.read_bytes()
            digest.update(path.relative_to(checkout).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(raw).digest())
            front, closing, prompt = raw.decode("utf-8").partition("\n---\n")
            if not closing or not front.startswith("---\n"):
                raise ValueError(f"Missing YAML frontmatter: {path}")
            metadata = yaml.safe_load(front.removeprefix("---\n"))
            row = {
                key: str(metadata.get(key) or "")
                for key in ("name", "description", "color", "emoji", "vibe")
            }
            if not row["name"].strip() or not prompt.strip():
                raise ValueError(f"Missing persona name or prompt: {path}")
            personas.append(
                {
                    **row,
                    "slug": slug,
                    "division": division,
                    "prompt": prompt.strip(),
                    "tool_classes": [
                        "knowledge_read",
                        "job_draft",
                        "staged_external_write",
                    ],
                }
            )
    digest.update(hashlib.sha256(division_bytes).digest())
    digest.update(hashlib.sha256(license_text).digest())
    if digest.hexdigest() != REVIEWED_CONTENT_SHA256:
        raise ValueError(
            f"Review the upstream catalog before bundling: {digest.hexdigest()}"
        )
    if not EXCLUDED_SLUGS <= seen:
        raise ValueError(
            f"Excluded slugs missing upstream: {sorted(EXCLUDED_SLUGS - seen)}"
        )

    catalog = {
        "source_repo": SOURCE_REPO,
        "license": "MIT",
        "divisions": divisions,
        "personas": sorted(personas, key=lambda row: row["slug"]),
    }
    encoded = json.dumps(
        catalog, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    OUT.mkdir(exist_ok=True)
    with (OUT / "agency_personas.json.gz").open("wb") as output:
        with gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as archive:
            archive.write(encoded.encode("utf-8"))
    (OUT / "AGENCY_AGENTS_LICENSE.txt").write_bytes(license_text)
    print(f"Bundled {len(personas)} personas across {len(divisions)} divisions.")
    print(f"Excluded {len(EXCLUDED_SLUGS)}: {', '.join(sorted(EXCLUDED_SLUGS))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "checkout", type=Path, nargs="?", default=Path("/tmp/agency-agents")
    )
    sync(parser.parse_args().checkout)
