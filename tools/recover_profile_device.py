"""One-time, offline Global legacy-device migration using your own Fiddler SAZ.

Run with the server and game stopped. Never use a capture from another device.
This script does not replay the capture, contact any server, or print secrets.
"""
import argparse
import sys
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from app import crypto, profile_sessions, region


def read_udid(path, origin):
    devices = set()
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if not name.startswith("raw/") or not name.endswith("_c.txt"):
                continue
            head, sep, body = archive.read(name).partition(b"\r\n\r\n")
            if not sep:
                continue
            lines = head.decode("latin-1").splitlines()
            parts = lines[0].split()
            if len(parts) != 3 or parts[0] != "POST":
                continue
            if urlsplit(parts[1]).path.strip("/").removeprefix("umamusume/") != "tool/start_session":
                continue
            headers = dict(line.split(":",1) for line in lines[1:] if ":" in line)
            decoded = crypto.decode_request(body, headers)
            if str(decoded.payload.get("viewer_id")) == origin:
                if not profile_sessions._wire_device(decoded.udid_raw):
                    raise ValueError("Capture contains an invalid UDID.")
                devices.add(decoded.udid_raw)
    if len(devices) != 1:
        raise ValueError("Capture must contain exactly one distinct valid UDID for this origin.")
    return devices.pop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("saz", type=Path)
    parser.add_argument("--origin", required=True, help="Physical viewer ID, not the selected profile")
    parser.add_argument("--confirm-origin", required=True, help="Repeat the physical viewer ID to authorize recovery")
    args = parser.parse_args()
    if args.origin != args.confirm_origin:
        parser.error("Origin confirmation does not match.")
    try:
        with region.use_region("global"):
            udid = read_udid(args.saz, args.origin)
            result = profile_sessions.recover_legacy_device(args.origin, udid)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Recovery refused: {exc}\n")
    print("Legacy binding migrated. Restart the server and reconnect." if result["changed"]
          else "Binding already migrated to this device; no changes.")


if __name__ == "__main__":
    main()
