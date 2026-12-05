"""Coordinates always index the canonical Unicode text, in code points."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def fingerprint(value) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    return digest(encoded.encode())


@dataclass(frozen=True, order=True)
class Span:
    start: int
    end: int

    def read(self, text: str) -> str:
        return text[self.start:self.end]


@dataclass(frozen=True)
class Region:
    span: Span
    role: str = "body"
    parents: tuple[int, ...] = ()


@dataclass(frozen=True)
class Document:
    text: str
    regions: tuple[Region, ...]
    parser: str
    source_sha256: str
    source_id: str = ""
    revision: str = ""

    def __post_init__(self):
        cursor = 0
        for region in self.regions:
            if region.span.start != cursor or not cursor < region.span.end <= len(self.text):
                raise ValueError("regions must partition the canonical text in source order")
            cursor = region.span.end
        if cursor != len(self.text):
            raise ValueError("incomplete region coverage")


@dataclass(frozen=True)
class Limits:
    target_owned_bytes: int = 2048
    max_input_bytes: int = 4096

    def __post_init__(self):
        if min(self.target_owned_bytes, self.max_input_bytes) < 1:
            raise ValueError("limits must be positive")


@dataclass(frozen=True)
class Chunk:
    id: str
    owned: Span
    context: tuple[Span, ...]
    input_bytes: int

    def render(self, text):
        return "\n".join(s.read(text) for s in (*self.context, self.owned))


@dataclass(frozen=True)
class Gap:
    span: Span
    reason: str


@dataclass(frozen=True)
class Manifest:
    document: Document
    limits: Limits
    resolver: str
    chunks: tuple[Chunk, ...]
    unresolved: tuple[Gap, ...]

    def to_dict(self):
        # Represent immutable tuples as wire-format arrays at every nesting level.
        def json_object(fields):
            return {key: list(value) if isinstance(value, tuple) else value
                    for key, value in fields}

        data = asdict(self, dict_factory=json_object)
        data.update(schema_version=1, planner="byte-planner/v1",
                    offset_unit="unicode-code-point", text_sha256=digest(self.document.text.encode()))
        data["plan_id"] = fingerprint(data)
        return data
