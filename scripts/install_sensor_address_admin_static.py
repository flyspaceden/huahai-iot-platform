"""Install the exact reviewed address-maintenance admin build.

The underlying static installer preserves every existing asset, backs up the
old index, and atomically switches the index only after new assets are in
place. This wrapper pins the seven-file build and its predecessor so a later
or unrelated site version cannot be silently overwritten.
"""

import argparse
import json
import sys
from pathlib import Path

import install_sensor_admin_static as installer


ARCHIVE = Path("/data/releases/huahai-sensor-address-20260927/admin-static.tar.gz")
BACKUP = Path("/var/backups/huahai-iot-admin-static/address-880074f-20260928")
OLD_INDEX_SHA256 = "0fcd1668eb9ded8d2eb152c29a0e5cc5c9325aedbe80c8156b9a30153210ee1f"
ARCHIVE_SHA256 = "1df33c532ace86b39e8b28f23af7a025aa8b686f63ae078cd8bdf826274b4f4d"
FILES = (
    "index.html",
    "assets/RealAquacultureWorkspace-DGsHhifN.css",
    "assets/RealAquacultureWorkspace-DdiqKecs.js",
    "assets/ScreenMapGeo-hdqNU5fZ.js",
    "assets/china-provinces-CxOP5e91.geojson",
    "assets/index-C1nXjMef.css",
    "assets/index-Db_oZx0u.js",
)
HASHES = {
    "index.html": "9a58588b9e491d57aedb2fbcaffda926f8089ca8cd9366a27b7979a62e282e71",
    "assets/RealAquacultureWorkspace-DGsHhifN.css": "906b5bd5905f9024216c0b07d638ad36877c4889b77e277b6952d8cfaf01e781",
    "assets/RealAquacultureWorkspace-DdiqKecs.js": "20d35b0f190ebb4fe42a96e1ebb7272a86a90349e31ec1f544ab84eec2ee3697",
    "assets/ScreenMapGeo-hdqNU5fZ.js": "87db80c5e0c426cab2f30ed18862c41f1cbd60356c5f96f4249488e99cca792a",
    "assets/china-provinces-CxOP5e91.geojson": "99adfeded5223848bbe37a0a12f8023e11ee12161c7800521c27db42fdeac275",
    "assets/index-C1nXjMef.css": "10f3a31310ef2466b36d5bd147801d50475cb61a98b83e8da32aeac40156edae",
    "assets/index-Db_oZx0u.js": "527554613446c6f5b6784b57c4fa13e47fed3ec7eabcb68c84f60ab427dba52b",
}
SIZES = {
    "index.html": 529,
    "assets/RealAquacultureWorkspace-DGsHhifN.css": 1909,
    "assets/RealAquacultureWorkspace-DdiqKecs.js": 11789,
    "assets/ScreenMapGeo-hdqNU5fZ.js": 5739,
    "assets/china-provinces-CxOP5e91.geojson": 582522,
    "assets/index-C1nXjMef.css": 104252,
    "assets/index-Db_oZx0u.js": 556012,
}


def install(apply=False, root=installer.DEFAULT_TARGET_ROOT, archive=ARCHIVE, backup=BACKUP, lock=installer.RELEASE_LOCK):
    installer.ARCHIVE_SHA256 = ARCHIVE_SHA256
    installer.EXPECTED_FILES = FILES
    installer.EXPECTED_FILE_SHA256 = HASHES
    installer.EXPECTED_FILE_SIZES = SIZES
    return installer.install(
        target_root=root,
        archive=archive,
        backup_dir=backup,
        apply=apply,
        expected_old_index_sha256=OLD_INDEX_SHA256,
        lock_path=lock,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = install(apply=args.apply)
    except installer.InstallError as exc:
        result = {"status": "BLOCKED", "reason": exc.code}
    except Exception:
        result = {"status": "BLOCKED", "reason": "UNEXPECTED_FAILURE"}
    sys.stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
    return 0 if result["status"] != "BLOCKED" else 1


if __name__ == "__main__":
    sys.exit(main())
