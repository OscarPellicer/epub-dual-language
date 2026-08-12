"""Calibre-backed format conversion around the EPUB translation core."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import shutil
import subprocess
import sys
import time

from .models import CancellationToken


def _hidden_window_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


@dataclass(frozen=True)
class ConversionRoute:
    input_format: str
    output_format: str

    @property
    def stages(self) -> tuple[str, ...]:
        stages: list[str] = []
        if self.input_format != "EPUB":
            stages.append(f"{self.input_format} -> EPUB (Calibre)")
        stages.append("EPUB -> bilingual EPUB")
        if self.output_format != "EPUB":
            stages.append(f"EPUB -> {self.output_format} (Calibre)")
        return tuple(stages)

    def describe(self) -> str:
        # Keep CLI status output encodable by legacy Windows consoles (for
        # example cp1252).  A Unicode arrow can otherwise abort the command
        # before conversion or translation begins.
        return " -> ".join(
            [self.input_format]
            + ([] if self.input_format == "EPUB" else ["EPUB"])
            + ["bilingual EPUB"]
            + ([] if self.output_format == "EPUB" else [self.output_format])
        )

    @property
    def needs_calibre(self) -> bool:
        return self.input_format != "EPUB" or self.output_format != "EPUB"


def format_of(path: Path) -> str:
    suffix = path.suffix.lstrip(".").upper()
    if not suffix:
        raise ValueError(f"Book path must have a format extension: {path}")
    return suffix


def route_for(input_path: Path, output_path: Path) -> ConversionRoute:
    return ConversionRoute(format_of(input_path), format_of(output_path))


class CalibreConverter:
    """Invoke Calibre's stable ``ebook-convert`` command-line boundary."""

    def __init__(self, executable: str | Path | None = None) -> None:
        self.executable = self._resolve_executable(executable)

    @staticmethod
    def _resolve_executable(value: str | Path | None) -> str | None:
        value = value or os.environ.get("EPUB_TRANSLATOR_CALIBRE_PATH")
        if value:
            candidate = Path(value).expanduser()
            if candidate.is_dir():
                candidate = candidate / ("ebook-convert.exe" if os.name == "nt" else "ebook-convert")
            return str(candidate)
        discovered = shutil.which("ebook-convert")
        if discovered:
            return discovered
        sibling = Path(sys.executable).resolve().parent / (
            "ebook-convert.exe" if os.name == "nt" else "ebook-convert"
        )
        return str(sibling) if sibling.is_file() else None

    def require_available(self) -> None:
        if not self.executable or not Path(self.executable).is_file():
            raise RuntimeError(
                "This format route requires Calibre's ebook-convert. Install Calibre, "
                "add ebook-convert to PATH, or pass --calibre-path / set "
                "EPUB_TRANSLATOR_CALIBRE_PATH."
            )

    def validate_pair(self, input_path: Path, output_path: Path) -> None:
        self.require_available()
        completed = subprocess.run(
            [self.executable, str(input_path), str(output_path), "--help"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=30,
            check=False,
            creationflags=_hidden_window_flags(),
        )
        if completed.returncode:
            detail = (completed.stderr or "").strip().splitlines()
            summary = detail[-1] if detail else "Calibre rejected this conversion."
            raise ValueError(
                f"Calibre cannot convert {format_of(input_path)} to "
                f"{format_of(output_path)}: {summary}"
            )

    def convert(
        self,
        input_path: Path,
        output_path: Path,
        *,
        cancellation: CancellationToken | None = None,
    ) -> None:
        self.require_available()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        process = subprocess.Popen(
            [self.executable, str(input_path), str(output_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            creationflags=_hidden_window_flags(),
        )
        while process.poll() is None:
            if cancellation and cancellation.is_cancelled:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                cancellation.raise_if_cancelled()
            time.sleep(0.1)
        output = process.communicate()[0] or ""
        if process.returncode:
            tail = "\n".join(output.splitlines()[-12:])
            raise RuntimeError(
                f"Calibre conversion {format_of(input_path)} -> "
                f"{format_of(output_path)} failed (exit {process.returncode}).\n{tail}"
            )
        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise RuntimeError("Calibre reported success but produced no output file.")
