"""An XML adapter with an application-supplied projection into canonical records."""
import re
from xml.etree import ElementTree
from .model import Document, Region, Span, digest


def text_nodes(root):
    """Project nonblank text nodes in document order, including mixed-content tails."""
    for value in root.itertext():
        if value.strip():
            yield "text", value, ()


def parse_xml(raw: bytes, *, project=text_nodes, parser_id=None, source_id="", revision=""):
    if project is not text_nodes and not parser_id:
        raise ValueError("custom XML projections require a versioned parser_id")
    text = raw.decode("utf-8-sig")
    if "\x00" in text or re.search(r"<!DOCTYPE\s", text):
        raise ValueError("expected UTF-8 XML without a document type declaration")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as error:
        raise ValueError(f"invalid XML: {error}") from error
    pieces, regions = [], []
    offset = 0
    for role, value, parents in project(root):
        record = value + "\n"
        end = offset + len(record)
        regions.append(Region(Span(offset, end), role, tuple(parents)))
        pieces.append(record)
        offset = end
    return Document("".join(pieces), tuple(regions), parser_id or "xml-text/v1",
                    digest(raw), source_id, revision)
