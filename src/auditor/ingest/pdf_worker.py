"""Bounded subprocess for text-layer PDF extraction. Writes a single JSON result."""

import io
import json
import re
import sys
from dataclasses import dataclass
from statistics import median
from typing import Literal

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect


BBox = tuple[float, float, float, float]
_LINE_LIST = re.compile(r"^\s*(?:[•◦▪–—*-]\s+|\(?\d+(?:\.\d+)*[.)]\s+|[A-Za-zА-Яа-я]{1,6}[-–]\d+[.:]?\s+)")
_HEADING = re.compile(r"^(?:часть|раздел|chapter|section)\s+\S+", re.IGNORECASE)


@dataclass(frozen=True)
class Region:
    bbox: BBox
    text: str
    kind: Literal["heading", "paragraph", "list", "table_header", "table_row"]
    table_id: str | None = None
    table_row: int | None = None
    table_column: int | None = None


def _text_regions(page, table_boxes: list[BBox]) -> list[Region]:
    def outside_tables(char: dict) -> bool:
        center_x = (char["x0"] + char["x1"]) / 2
        center_y = (char["top"] + char["bottom"]) / 2
        return not any(x0 <= center_x <= x1 and y0 <= center_y <= y1
                       for x0, y0, x1, y1 in table_boxes)

    lines = page.filter(outside_tables).extract_text_lines(strip=True)
    sizes = [float(char["size"]) for line in lines for char in line.get("chars", [])
             if char["text"].strip()]
    typical_size = median(sizes) if sizes else 0
    regions = []
    for line in lines:
        text = line["text"]
        if not text.strip():
            continue
        chars = [char for char in line.get("chars", []) if char["text"].strip()]
        size = median(float(char["size"]) for char in chars) if chars else 0
        bold = (bool(chars) and sum("bold" in str(char.get("fontname", "")).lower()
                                   for char in chars) / len(chars) >= 0.85)
        is_heading = (len(text) <= 120 and not text.endswith((".", ";"))
                      and (size >= typical_size * 1.22 or bold or _HEADING.match(text)))
        kind = "heading" if is_heading else "list" if _LINE_LIST.match(text) else "paragraph"
        bbox = tuple(float(line[key]) for key in ("x0", "top", "x1", "bottom"))
        regions.append(Region(bbox=bbox, text=text, kind=kind))
    return regions


def _table_regions(page_number: int, tables) -> list[Region]:
    regions = []
    for table_number, table in enumerate(tables, 1):
        values = table.extract()
        for index, (row, cells) in enumerate(zip(table.rows, values, strict=True)):
            # Keep each cell separate. Joining cells would manufacture quotable text.
            for column, (bbox, text) in enumerate(zip(row.cells, cells, strict=True), 1):
                if bbox is not None and text and text.strip():
                    regions.append(Region(
                        bbox=bbox, text=text,
                        kind="table_header" if index == 0 else "table_row",
                        table_id=f"p{page_number}t{table_number}",
                        table_row=index + 1, table_column=column,
                    ))
    return regions


def _paragraphs(regions: list[Region]) -> list[Region]:
    blocks: list[Region] = []
    last_line: Region | None = None
    for region in sorted(regions, key=lambda r: (r.bbox[1], r.bbox[0])):
        if last_line and region.kind == "paragraph" and last_line.kind in {"paragraph", "list"}:
            x0, top, x1, bottom = region.bbox
            height = max(bottom - top, 1)
            same_column = abs(x0 - last_line.bbox[0]) < min(25, 2 * height)
            gap = top - last_line.bbox[3]
            if same_column and -1 <= gap <= height * 0.85:
                previous = blocks.pop()
                first_x, first_top, last_x, _ = previous.bbox
                blocks.append(Region(
                    bbox=(min(first_x, x0), first_top, max(last_x, x1), bottom),
                    text=f"{previous.text}\n{region.text}", kind=previous.kind,
                ))
                last_line = region
                continue
        blocks.append(region)
        last_line = region
    return blocks


def extract(raw: bytes, max_pages: int) -> dict:
    blocks: list[dict] = []
    unreadable: list[int] = []
    section: list[str] = []
    characters = 0
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        count = len(pdf.pages)
        if count > max_pages:
            return {"error": "pages"}
        for page_number, page in enumerate(pdf.pages, 1):
            try:
                tables = page.find_tables()
                regions = _text_regions(page, [table.bbox for table in tables])
                regions.extend(_table_regions(page_number, tables))
                regions = _paragraphs(regions)
            finally:
                page.close()
            if not any(any(char.isalnum() for char in region.text) for region in regions):
                unreadable.append(page_number)
                continue
            # Broken encoding often appears as replacement glyphs or unexpanded CID markers.
            page_text = "\n".join(region.text for region in regions)
            if "\ufffd" in page_text or re.search(r"\(cid:\d+\)", page_text):
                unreadable.append(page_number)
                continue
            characters += len(page_text)
            if characters > 90_000:
                return {"error": "text_limit"}
            for region in regions:
                if region.kind == "heading":
                    section = [region.text]
                blocks.append({
                    "id": f"B{len(blocks) + 1:04}",
                    "kind": region.kind,
                    "section": section,
                    "text": region.text,
                    "page": page_number,
                    "bbox": [round(value, 2) for value in region.bbox],
                    "table_id": region.table_id,
                    "table_row": region.table_row,
                    "table_column": region.table_column,
                })
    return {"blocks": blocks, "unreadable_pages": unreadable, "page_count": count}


def main() -> None:
    if sys.platform != "win32":
        import resource
        limit = 512 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    try:
        result = extract(sys.stdin.buffer.read(), int(sys.argv[1]))
    except PDFPasswordIncorrect:
        result = {"error": "encrypted"}
    except MemoryError:
        result = {"error": "memory"}
    except Exception:
        # Parser exceptions may contain snippets from the document.
        result = {"error": "invalid"}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
