"""Zero-cost analysis of an EPUB's translation workload."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import zipfile

from bs4 import BeautifulSoup

from .chunking import estimate_tokens, make_chunks
from .epub_processor import (
    _extract_units,
    _html_named_entities_to_unicode,
    _opf_path_and_base,
    _spine_documents_from_zip,
    _zip_item_path,
)


COST_ESTIMATE_CONTINGENCY = 1.7


@dataclass(frozen=True)
class BookAnalysis:
    unit_count: int
    source_tokens: int
    minimum_tokens: int
    median_tokens: int
    p90_tokens: int
    maximum_tokens: int
    request_count: int
    estimated_input_tokens: int
    estimated_output_tokens: int

    def estimated_cost(
        self,
        input_per_million: float,
        output_per_million: float,
        contingency: float = COST_ESTIMATE_CONTINGENCY,
    ) -> float:
        base_cost = (
            self.estimated_input_tokens * input_per_million
            + self.estimated_output_tokens * output_per_million
        ) / 1_000_000
        return base_cost * contingency


def analyze_epub(
    path: Path,
    *,
    layout: str = "paragraph",
    sentences_per_unit: int | None = 5,
    chunking_strategy: str = "tokens",
    max_tokens: int = 4000,
    limit_units: int | None = None,
    minimum_unit_characters: int = 0,
) -> BookAnalysis:
    opf_path, base = _opf_path_and_base(path)
    del opf_path
    units = []
    with zipfile.ZipFile(path) as archive:
        for item_id, item_name in _spine_documents_from_zip(path):
            soup = BeautifulSoup(
                _html_named_entities_to_unicode(
                    archive.read(_zip_item_path(base, item_name))
                ),
                "xml",
            )
            units.extend(
                unit
                for unit, _tag in _extract_units(
                    item_id,
                    soup,
                    layout,
                    limit_units,
                    len(units),
                    sentences_per_unit,
                    minimum_unit_characters,
                )
            )
            if limit_units is not None and len(units) >= limit_units:
                break
    sizes = sorted(estimate_tokens(unit.text) for unit in units)
    chunks = make_chunks(units, chunking_strategy, max_tokens)
    source_tokens = sum(sizes)
    # The system prompt, JSON envelope, metadata, and item IDs add overhead to
    # every request. Output is estimated at source length; language pairs vary.
    estimated_input = source_tokens + len(chunks) * 300
    return BookAnalysis(
        unit_count=len(units),
        source_tokens=source_tokens,
        minimum_tokens=sizes[0] if sizes else 0,
        median_tokens=_percentile(sizes, 0.5),
        p90_tokens=_percentile(sizes, 0.9),
        maximum_tokens=sizes[-1] if sizes else 0,
        request_count=len(chunks),
        estimated_input_tokens=estimated_input,
        estimated_output_tokens=source_tokens,
    )


def _percentile(values: list[int], fraction: float) -> int:
    if not values:
        return 0
    return values[max(0, math.ceil(len(values) * fraction) - 1)]
