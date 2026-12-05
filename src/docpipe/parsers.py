import re
from .model import Document, Region, Span, digest


class UnsupportedFormat(ValueError):
    pass


def parse(raw: bytes, *, media_type: str, source_id="", revision="") -> Document:
    """UTF-8 text or Markdown with ATX headings and fenced code blocks."""
    if media_type in ("application/xml", "text/xml"):
        from .xml import parse_xml
        return parse_xml(raw, source_id=source_id, revision=revision)
    if media_type not in ("text/plain", "text/markdown"):
        raise UnsupportedFormat(media_type)
    text = raw.decode("utf-8")
    regions = []
    if media_type == "text/plain":
        if text:
            regions.append(Region(Span(0, len(text))))
        parser = "utf8/v1"
    else:
        parser = "markdown-atx/v1"
        parents = []
        offset = body_start = 0
        fence = None
        for line in text.splitlines(keepends=True):
            content = line.rstrip("\r\n")
            marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", content)
            if fence:
                if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                        and not marker[2].strip()):
                    fence = None
            elif marker:
                fence = marker[1]
            else:
                heading = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+|$)", content)
                if heading:
                    if body_start < offset:
                        regions.append(Region(Span(body_start, offset), parents=tuple(i for _, i in parents)))
                    level = len(heading[1])
                    while parents and parents[-1][0] >= level:
                        parents.pop()
                    index = len(regions)
                    body_start = offset + len(line)
                    regions.append(Region(Span(offset, body_start), "heading", tuple(i for _, i in parents)))
                    parents.append((level, index))
            offset += len(line)
        if body_start < len(text):
            regions.append(Region(Span(body_start, len(text)), parents=tuple(i for _, i in parents)))
    return Document(text, tuple(regions), parser, digest(raw), source_id, revision)
