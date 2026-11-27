import re

from markdown_it import MarkdownIt

from auditor.errors import InputError
from auditor.schemas import SourceBlock


def parse_markdown(raw: bytes) -> list[SourceBlock]:
    try:
        text = raw.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        raise InputError("Markdown должен быть сохранён в UTF-8.") from None
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
        raise InputError("Файл Markdown содержит недопустимые управляющие символы.")

    # markdown-it maps lines in its normalized input. Keep the original line endings in each block.
    lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", text)
    tokens = MarkdownIt("commonmark", {"html": True}).enable("table").parse(text)
    sections: list[tuple[int, str]] = []
    blocks: list[SourceBlock] = []
    list_depth = 0
    in_header = False
    table_number = 0
    row_number = 0
    kinds = {
        "heading_open": "heading",
        "paragraph_open": "paragraph",
        "tr_open": "table_row",
        "fence": "code",
        "code_block": "code",
        "html_block": "code",
    }

    for index, token in enumerate(tokens):
        if token.type == "list_item_open":
            list_depth += 1
        elif token.type == "list_item_close":
            list_depth -= 1
        elif token.type in {"thead_open", "thead_close"}:
            in_header = token.type == "thead_open"
        elif token.type == "table_open":
            table_number += 1
            row_number = 0

        kind = kinds.get(token.type)
        if kind is None or token.map is None:
            continue
        start, end = token.map
        if token.type == "heading_open":
            level = int(token.tag[1:])
            while sections and sections[-1][0] >= level:
                sections.pop()
            sections.append((level, tokens[index + 1].content.strip()))
        elif token.type == "paragraph_open" and list_depth:
            kind = "list"
        elif token.type == "tr_open":
            row_number += 1
            if in_header:
                kind = "table_header"

        original = "".join(lines[start:end]).rstrip("\r\n")
        if original.strip():
            blocks.append(SourceBlock(
                id=f"B{len(blocks) + 1:04}", kind=kind,
                section=[title for _, title in sections], text=original,
                line_start=start + 1, line_end=end,
                table_id=f"t{table_number}" if token.type == "tr_open" else None,
                table_row=row_number if token.type == "tr_open" else None,
            ))
    return blocks
