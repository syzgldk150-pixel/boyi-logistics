"""Make a NoCloud CD without installing anything on Windows."""

import io
import sys
from pathlib import Path


def seed(root, script):
    sys.path.insert(0, str(root / "build" / "pycdlib.zip"))
    try:
        import pycdlib
    finally:
        sys.path.pop(0)
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, joliet=3, rock_ridge="1.09", vol_ident="CIDATA")
    for short, name, body in [
        ("META", "meta-data", b"instance-id: boyi-lab-local-v1\nlocal-hostname: boyi-lab\n"),
        ("USER", "user-data", script.read_bytes().replace(b"\r\n", b"\n")),
    ]:
        iso.add_fp(io.BytesIO(body), len(body), iso_path=f"/{short}.;1", rr_name=name, joliet_path="/" + name)
    iso.write(str(root / "vm" / "seed.iso"))
    iso.close()


if __name__ == "__main__":
    seed(Path(sys.argv[1]), Path(__file__).with_name("provision.sh"))
