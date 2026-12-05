import argparse
import json
import sys
from pathlib import Path
from . import Limits, parse, plan, structural_context


def main():
    parser = argparse.ArgumentParser(description="Write a versioned chunk manifest as JSON.")
    parser.add_argument("file", nargs="?", help="UTF-8 input file (default: stdin)")
    parser.add_argument("--media-type", default="text/plain")
    parser.add_argument("--target", type=int, default=2048)
    parser.add_argument("--maximum", type=int, default=4096)
    parser.add_argument("--max-source-bytes", type=int, default=16 * 1024 * 1024)
    args = parser.parse_args()
    try:
        if args.max_source_bytes < 1:
            raise ValueError("--max-source-bytes must be positive")
        if args.file:
            with Path(args.file).open("rb") as stream:
                raw = stream.read(args.max_source_bytes + 1)
        else:
            raw = sys.stdin.buffer.read(args.max_source_bytes + 1)
        if len(raw) > args.max_source_bytes:
            raise ValueError("input exceeds --max-source-bytes")
        doc = parse(raw, media_type=args.media_type, source_id=args.file or "")
        manifest = plan(doc, Limits(args.target, args.maximum), context=structural_context,
                        resolver_id="structural-parents/v1")
        print(json.dumps(manifest.to_dict(), ensure_ascii=True))
    except (OSError, ValueError) as error:
        parser.exit(2, f"docpipe: {error}\n")
