"""Run the entire server suite from any working directory."""
import argparse
import importlib
import os
import subprocess
import sys
import unittest
from pathlib import Path

SERVER = Path(__file__).resolve().parent
ROOT = SERVER.parent
sys.path[:0] = [str(ROOT), str(SERVER)]
os.chdir(SERVER)
os.environ.setdefault('MASTER_MDB_PATH', str(ROOT / 'master.mdb'))

# Import names differ from distribution names for several dependencies.
# Check real imports (including binary extensions), not just package metadata.
RUNTIME_IMPORTS = {
    "fastapi": ("fastapi",),
    "uvicorn[standard]": ("uvicorn",),
    "msgpack": ("msgpack",),
    "pycryptodome": ("Crypto.Cipher.AES", "Crypto.Util.Padding"),
    "cryptography": ("cryptography.hazmat.primitives.ciphers.aead", "cryptography.x509"),
    "lz4": ("lz4.block",),
    "Pillow": ("PIL.Image",),
    "tzdata": ("tzdata",),
    "httpx": ("httpx",),
}
TOOL_IMPORTS = {
    "UnityPy==1.25.4": ("UnityPy",),
    "apsw-sqlite3mc==3.53.4.0": ("apsw",),
    "numpy": ("numpy",),
}


def dependency_errors(include_tools=False):
    """Report all missing or broken imports in a single pass."""
    packages = dict(RUNTIME_IMPORTS)
    if include_tools:
        packages.update(TOOL_IMPORTS)
    errors = {}
    for package, modules in packages.items():
        failures = []
        for module in modules:
            try:
                importlib.import_module(module)
            except Exception as exc:
                failures.append(f"{module}: {type(exc).__name__}: {exc}")
        if failures:
            errors[package] = failures
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true", help="Only check imports, do not run tests")
    parser.add_argument("--include-tools", action="store_true", help="Also check offline asset/research tooling")
    args = parser.parse_args(argv)
    print(f"Python {sys.version.split()[0]}: {sys.executable}", flush=True)
    errors = dependency_errors(args.include_tools)
    if errors:
        print("Dependency check failed; no tests executed.", file=sys.stderr)
        for package, failures in errors.items():
            for failure in failures:
                print(f"  {package}: {failure}", file=sys.stderr)
        command = [sys.executable, "-m", "pip", "install", "-r", str(SERVER / "requirements-test.txt")]
        if args.include_tools:
            command.extend(["-r", str(SERVER / "requirements.txt")])
        print("Install with the same interpreter:", subprocess.list2cmdline(command), file=sys.stderr)
        return 2
    print("Dependency check OK.", flush=True)
    if args.check_only:
        return 0
    suite = unittest.defaultTestLoader.discover(str(SERVER / 'tests'))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return int(not result.wasSuccessful())


if __name__ == '__main__':
    sys.exit(main())
