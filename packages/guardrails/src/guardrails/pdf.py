"""Find text a human can't see in a PDF: white on white, or too small to read."""

WHITE = {(1,), (1, 1, 1), (0, 0, 0, 0)}     # grey, RGB and CMYK white


def _visible(obj) -> bool:
    if obj["object_type"] != "char":
        return True
    colour = tuple(obj.get("non_stroking_color") or ())
    return obj["size"] >= 2 and colour not in WHITE


def split_page(page) -> tuple[str, str]:
    """One pdfplumber page -> (text a human can see, text hidden by white colour or tiny size)."""
    shown = page.filter(_visible).extract_text() or ""
    hidden = page.filter(lambda o: not _visible(o)).extract_text() or ""
    return shown.strip(), hidden.strip()
