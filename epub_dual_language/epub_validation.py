"""Small, dependency-light EPUB safety checks."""

from __future__ import annotations

from pathlib import Path
from pathlib import PurePosixPath
from urllib.parse import unquote, urldefrag
import zipfile

from bs4 import BeautifulSoup


def validate_epub(path: Path) -> None:
    if not path.is_file() or not zipfile.is_zipfile(path):
        raise ValueError(f"Output is not a readable EPUB ZIP: {path}")
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError("Output EPUB contains a corrupt ZIP member.")
        names = archive.namelist()
        if "mimetype" not in names:
            raise ValueError("Output EPUB is missing its mimetype member.")
        first = archive.infolist()[0] if archive.infolist() else None
        if first is None or first.filename != "mimetype":
            raise ValueError("EPUB mimetype must be the first ZIP member.")
        if first.compress_type != zipfile.ZIP_STORED:
            raise ValueError("EPUB mimetype must be uncompressed.")
        if archive.read("mimetype") != b"application/epub+zip":
            raise ValueError("Output EPUB has an invalid mimetype value.")
        if "META-INF/container.xml" not in names:
            raise ValueError("Output EPUB is missing META-INF/container.xml.")
        container = BeautifulSoup(archive.read("META-INF/container.xml"), "xml")
        rootfile = container.find("rootfile")
        opf_path = unquote(urldefrag(rootfile.get("full-path"))[0]) if rootfile else None
        if opf_path:
            normalized = PurePosixPath(opf_path)
            if normalized.is_absolute() or ".." in normalized.parts:
                raise ValueError("Output EPUB has an unsafe OPF rootfile path.")
        if not opf_path or opf_path not in names:
            raise ValueError("Output EPUB has no valid OPF rootfile.")


def output_path_for(
    input_path: Path,
    target_language: str,
    naming: str = "suffix",
) -> Path:
    if not target_language.strip() or any(char in target_language for char in "\\/\0\r\n"):
        raise ValueError("Target language must be a plain language name, not a path.")
    if naming == "title":
        return input_path.with_name(
            f"{input_path.stem} (Dual {target_language}).epub"
        )
    return input_path.with_name(
        f"{input_path.stem}.{target_language.lower()}.dual.epub"
    )
