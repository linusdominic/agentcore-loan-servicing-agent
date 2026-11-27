#!/usr/bin/env python3
"""Build the Lambda deployment package for the tool functions.

    build/tools.zip   the servicing.tools package and nothing else. Standard library
                      plus the boto3 the runtime provides, so it is the same for both
                      architectures.

The zip is reproducible: entries are sorted and timestamps and permissions are fixed.
The same source gives the same bytes, so `terraform plan` shows a change only when
the code changed.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src" / "servicing"
FIXED_TIME = (1980, 1, 1, 0, 0, 0)


def entries() -> list[tuple[str, Path]]:
    files = [SOURCE / "__init__.py", *sorted((SOURCE / "tools").rglob("*.py"))]
    return [(path.relative_to(SOURCE.parent).as_posix(), path) for path in files]


def main() -> int:
    out = ROOT / "build"
    out.mkdir(exist_ok=True)
    target = out / "tools.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, path in entries():
            info = zipfile.ZipInfo(name, date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())
    data = target.read_bytes()
    manifest = {
        "tools.zip": {
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "files": [name for name, _ in entries()],
        }
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"tools.zip {len(data):,} bytes  sha256 {manifest['tools.zip']['sha256'][:16]}  {len(entries())} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
