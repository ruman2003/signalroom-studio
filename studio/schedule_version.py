"""Version the local editorial and release implementations without opening runtime storage."""

import hashlib
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def release_hash():
    root = Path(__file__).resolve().parent
    files = {root / "media.py", root / "speech.py", root / "inspection.py"}
    for pattern in (
        "editor*.py",
        "world*.py",
        "discovery*.py",
        "grok*.py",
        "schedule*.py",
    ):
        files.update(root.glob(pattern))
    hashes = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(files)
    }
    return hashlib.sha256(
        json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
