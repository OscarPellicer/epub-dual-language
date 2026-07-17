"""Build an installable, dependency-light Calibre plugin ZIP."""

from __future__ import annotations

from pathlib import Path
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "calibre_plugin"
OUTPUT = ROOT / "dist" / "epub_dual_language_calibre_plugin.zip"


def build(output: Path = OUTPUT) -> Path:
    from epub_dual_language.version import __version__

    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        def add_file(source: Path, name: str) -> None:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, source.read_bytes())

        for path in sorted(PLUGIN.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                add_file(path, path.relative_to(PLUGIN).as_posix())
        for path in sorted((ROOT / "epub_dual_language").rglob("*.py")):
            if "__pycache__" not in path.parts and path.name != "cli.py":
                add_file(
                    path,
                    (Path("core") / path.relative_to(ROOT / "epub_dual_language")).as_posix(),
                )
        version_info = zipfile.ZipInfo("VERSION", date_time=(1980, 1, 1, 0, 0, 0))
        version_info.compress_type = zipfile.ZIP_DEFLATED
        version_info.external_attr = 0o644 << 16
        archive.writestr(version_info, __version__ + "\n")
    return output


if __name__ == "__main__":
    print(build())
