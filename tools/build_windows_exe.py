"""Build a standalone, windowless Windows EXE; run only on Windows."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    if sys.platform != "win32":
        print("Windows is required to build a Windows EXE.", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT))
    from tray_icon import whale_icon
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo,
        VarStruct, VSVersionInfo,
    )

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist-dir", type=Path, default=ROOT / "dist")
    dist_dir = parser.parse_args().dist_dir.resolve()
    exe = dist_dir / "WeTypeAudioGuard.exe"
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    version_parts = [int(part) for part in version.split(".")]
    file_version = tuple((version_parts + [0, 0])[:4])

    assets = ROOT / "build" / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    version_file = assets / "version.txt"
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=file_version, prodvers=file_version, fileType=1),
        kids=[
            StringFileInfo([StringTable("040904b0", [
                StringStruct("FileDescription", "WeType Audio Guard"),
                StringStruct("FileVersion", version),
                StringStruct("ProductName", "WeType Audio Guard"),
                StringStruct("ProductVersion", version),
            ])]),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    )
    version_file.write_text(str(version_info), encoding="utf-8")
    icon = assets / "WeTypeAudioGuard.ico"
    # Generated entirely from the original Pillow drawing; no third-party icon.
    whale_icon(256, enabled=True).save(
        icon,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
               (64, 64), (128, 128), (256, 256)],
    )

    command = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed", "--noupx",
        "--name", "WeTypeAudioGuard",
        "--icon", str(icon),
        "--distpath", str(dist_dir),
        "--version-file", str(version_file),
        "--workpath", str(ROOT / "build" / "pyinstaller"),
        "--specpath", str(ROOT / "build" / "spec"),
        "--paths", str(ROOT),
        "--hidden-import", "pystray._win32",
        "--collect-submodules", "pycaw",
        "--collect-submodules", "comtypes",
        str(ROOT / "tools" / "packaging_entry.py"),
    ]
    subprocess.run(command, cwd=ROOT, check=True)
    if not exe.is_file():
        raise RuntimeError("PyInstaller did not generate the expected EXE.")
    checksum = hashlib.sha256(exe.read_bytes()).hexdigest()
    checksum_file = exe.with_suffix(".exe.sha256")
    checksum_file.write_text(
        f"{checksum}  {exe.name}\n", encoding="utf-8"
    )
    print("Built:", exe)
    print("SHA256:", checksum)
    print("Verify with: WeTypeAudioGuard.exe --package-smoke-test")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
