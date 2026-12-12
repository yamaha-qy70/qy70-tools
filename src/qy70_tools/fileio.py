# SPDX-License-Identifier: GPL-3.0-or-later
"""Publish completed output files."""

import os
import tempfile
from pathlib import Path


def write_new_file(path: Path, data: bytes) -> None:
    """Publish bytes atomically without overwriting an existing path."""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".qy70-", delete=False
        ) as temp:
            temp_path = Path(temp.name)
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
        os.link(temp_path, path)  # Atomic no-clobber publication on Linux.
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
