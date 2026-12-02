"""Content-addressed forecast and snapshot files. A file is never replaced (#36)."""

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hockey_model.json_hash import json_sha256
from hockey_model.types import HockeyModelError


def canonical_bytes(value: Any) -> bytes:
    """Return the one byte form of a JSON value, so equal values have one hash."""
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def bytes_sha256(data: bytes) -> str:
    """Return the SHA-256 of the bytes of a file."""
    return hashlib.sha256(data).hexdigest()


def content_sha256(document: Mapping[str, Any]) -> str:
    """Return the hash of a forecast document without its own ``content_sha256``."""
    return json_sha256({key: value for key, value in document.items() if key != "content_sha256"})


def write_once(path: Path, data: bytes) -> None:
    """Write ``data`` to a new file. An existing file with the same bytes is kept as it is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    partial = Path(name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        partial.chmod(0o644)
        # A link fails when the target exists, so no run can replace a file of another run.
        os.link(partial, path)
    except FileExistsError:
        if path.read_bytes() != data:
            raise HockeyModelError(
                f"write {path}: the file exists with other content, and a forecast file is "
                "never replaced; export to another directory"
            ) from None
    finally:
        partial.unlink(missing_ok=True)
