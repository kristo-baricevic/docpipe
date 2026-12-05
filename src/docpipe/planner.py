"""Pure chunk planning. Domain-specific context is supplied by the caller."""
from graphlib import TopologicalSorter, CycleError
from typing import Callable
from .model import Chunk, Document, Gap, Limits, Manifest, Span


Resolver = Callable[[Document, int], tuple[int, ...]]


def structural_context(document: Document, index: int) -> tuple[int, ...]:
    return document.regions[index].parents


def _boundary(text, start, end, limit):
    # One code point occupies at least one UTF-8 byte. Never cut an encoded character.
    prefix = text[start:min(end, start + limit)].encode()[:limit].decode(errors="ignore")
    if start + len(prefix) < end:
        for delimiter in ("\n", ". ", " "):
            pos = prefix.rfind(delimiter)
            if pos >= len(prefix) // 2:
                return start + pos + len(delimiter)
    return start + len(prefix)


def plan(document: Document, limits: Limits = Limits(), *, context: Resolver | None = None,
         resolver_id: str | None = None) -> Manifest:
    if context is not None and not resolver_id:
        raise ValueError("a custom context resolver needs a versioned resolver_id")
    if context is None and resolver_id is not None:
        raise ValueError("resolver_id requires a resolver")
    # Resolvers return the complete ordered set of required context for each region.
    graph = {}
    for i in range(len(document.regions)):
        refs = tuple(dict.fromkeys(context(document, i))) if context else ()
        if any(type(ref) is not int or not 0 <= ref < len(document.regions) for ref in refs):
            raise ValueError("unknown context region")
        graph[i] = refs
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as error:
        raise ValueError("cyclic context references") from error

    chunks, gaps = [], []
    for index, region in enumerate(document.regions):
        refs = tuple(document.regions[i].span for i in graph[index])
        overhead = sum(len(s.read(document.text).encode()) + 1 for s in refs)
        room = min(limits.target_owned_bytes, limits.max_input_bytes - overhead)
        start, end = region.span.start, region.span.end
        if room <= 0:
            gaps.append(Gap(region.span, "required_context_exceeds_budget"))
            continue
        while start < end:
            stop = _boundary(document.text, start, end, room)
            if stop == start:
                gaps.append(Gap(Span(start, start + 1), "code_point_exceeds_available_bytes"))
                start += 1
                continue
            span = Span(start, stop)
            size = overhead + len(span.read(document.text).encode())
            chunks.append(Chunk(f"{start}:{stop}", span, refs, size))
            start = stop
    return Manifest(document, limits, resolver_id or "none/v1", tuple(chunks), tuple(gaps))
