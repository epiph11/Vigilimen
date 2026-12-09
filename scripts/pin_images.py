#!/usr/bin/env python3
"""Pin the unpinned images of the stack by digest (FF-20). Does not talk to any registry.

    python scripts/pin_images.py --list                      # the references that need a digest
    python scripts/pin_images.py plant/image-digests.json    # rewrite plant/*/Dockerfile and plant/docker-compose.yml

The JSON maps a reference exactly as written in the files to the digest tools\\resolve-digests.ps1 found for it:
    {"python:3.12-slim": "sha256:<64 hex>", ...}
Idempotent: an already pinned reference is left alone. A reference with no digest in the JSON is reported, not guessed.
Line endings are kept. Review `git diff plant/` before building.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ff20_image_pinning as ff                                  # noqa: E402

PLANT = ff.PLANT


def unpinned() -> list[str]:
    docker, compose = ff.load()
    refs = []
    for text in docker.values():
        stages = set()
        for line in ff.logical_lines(text):
            m = re.match(r"(?i)FROM\s+(\S+)(?:\s+AS\s+(\S+))?", line)
            if m:
                if m.group(1) not in stages and not ff.DIGEST.search(m.group(1)):
                    refs.append(m.group(1))
                if m.group(2):
                    stages.add(m.group(2))
    for svc in (compose.get("services") or {}).values():
        img = svc.get("image")
        if img and "build" not in svc and not ff.DIGEST.search(img) and img not in ff.EXCEPTIONS:
            refs.append(img)
    return sorted(set(refs))


def rewrite(path: Path, pattern: str, digests: dict[str, str]) -> int:
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    n = 0

    def sub(m):
        nonlocal n
        ref = m.group("ref")
        if ref in digests and not ff.DIGEST.search(ref):
            n += 1
            return m.group("pre") + ref + "@" + digests[ref]
        return m.group(0)

    new = re.sub(pattern, sub, text, flags=re.M | re.I)
    if n:
        path.write_bytes(new.encode("utf-8"))
    return n


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] == "--list":
        print("\n".join(unpinned()))
        return 0
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    digests = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
    bad = {k: v for k, v in digests.items() if not re.fullmatch(r"sha256:[0-9a-f]{64}", v)}
    if bad:
        print(f"refused: not a sha256 digest: {bad}")
        return 1
    changed = 0
    for df in sorted(PLANT.glob("*/Dockerfile")):
        k = rewrite(df, r"(?P<pre>^FROM\s+)(?P<ref>\S+)(?=\s|$)", digests)
        changed += k
        if k:
            print(f"  pinned {k} FROM in {df.relative_to(PLANT)}")
    k = rewrite(PLANT / "docker-compose.yml", r"(?P<pre>^\s*image:\s+)(?P<ref>[^\s#]+)(?=\s|$)", digests)
    changed += k
    if k:
        print(f"  pinned {k} image in docker-compose.yml")
    left = unpinned()
    print(f"{changed} reference(s) pinned." + (f" Still without a digest: {left}" if left else " Nothing left unpinned."))
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
