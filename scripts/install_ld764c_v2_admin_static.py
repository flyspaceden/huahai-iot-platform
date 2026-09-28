"""Install the reviewed seven-file LD764C V2 admin build over G03 UI."""

import argparse
import json
import sys
from pathlib import Path

import install_sensor_admin_static as installer


ARCHIVE = Path("/data/releases/huahai-ld764c-v2-20260928/admin-static.tar.gz")
BACKUP = Path("/var/backups/huahai-iot-admin-static/ld764c-v2-20260928")
OLD_INDEX_SHA256 = "9a58588b9e491d57aedb2fbcaffda926f8089ca8cd9366a27b7979a62e282e71"
ARCHIVE_SHA256 = "a1aaaa73b71f4274a72b44ed3dd3fba3b5ef3135968f1c3e33f3c4aa888f8ad4"
FILES = (
    "index.html",
    "assets/RealAquacultureWorkspace-DGsHhifN.css",
    "assets/RealAquacultureWorkspace-KvXJHbFJ.js",
    "assets/ScreenMapGeo-BbnVx0jw.js",
    "assets/china-provinces-CxOP5e91.geojson",
    "assets/index-C1nXjMef.css",
    "assets/index-F7LKeV8T.js",
)
HASHES = {
    "index.html": "63f96d7c71f881bb1fca64b57b1f8e10010d099a52428f4c71e6e364ab7b39a8",
    "assets/RealAquacultureWorkspace-DGsHhifN.css": "906b5bd5905f9024216c0b07d638ad36877c4889b77e277b6952d8cfaf01e781",
    "assets/RealAquacultureWorkspace-KvXJHbFJ.js": "a009cac3c8d3ae53cc1556de1aff8a50f01058c022e3ee1823332f2aff24f099",
    "assets/ScreenMapGeo-BbnVx0jw.js": "16f7314ee3bf7a903b92f9040669ff0b30cb57f0d6dbcf53fd113f61fd8456f7",
    "assets/china-provinces-CxOP5e91.geojson": "99adfeded5223848bbe37a0a12f8023e11ee12161c7800521c27db42fdeac275",
    "assets/index-C1nXjMef.css": "10f3a31310ef2466b36d5bd147801d50475cb61a98b83e8da32aeac40156edae",
    "assets/index-F7LKeV8T.js": "2b971deb2b99374152e8bc7cf9bb091c2f36b66d2a61d246c462444b29e0e1a2",
}
SIZES = {
    "index.html": 529,
    "assets/RealAquacultureWorkspace-DGsHhifN.css": 1909,
    "assets/RealAquacultureWorkspace-KvXJHbFJ.js": 11789,
    "assets/ScreenMapGeo-BbnVx0jw.js": 5739,
    "assets/china-provinces-CxOP5e91.geojson": 582522,
    "assets/index-C1nXjMef.css": 104252,
    "assets/index-F7LKeV8T.js": 556012,
}


def install(apply=False, root=installer.DEFAULT_TARGET_ROOT, archive=ARCHIVE, backup=BACKUP, lock=installer.RELEASE_LOCK):
    installer.ARCHIVE_SHA256 = ARCHIVE_SHA256
    installer.EXPECTED_FILES = FILES
    installer.EXPECTED_FILE_SHA256 = HASHES
    installer.EXPECTED_FILE_SIZES = SIZES
    return installer.install(
        target_root=root, archive=archive, backup_dir=backup,
        apply=apply, expected_old_index_sha256=OLD_INDEX_SHA256, lock_path=lock,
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
