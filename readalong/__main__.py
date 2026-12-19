"""CLI: python -m readalong book.epub --chars-per-page 1800 -o marks.json"""
import argparse
import json
import sys

from .core import build_marks, open_epub, page_turn_events


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="readalong", description=__doc__)
    p.add_argument("epub", help="path to an EPUB file you possess")
    p.add_argument("--chars-per-page", type=int, default=1800,
                   help="layout estimate used to derive page boundaries (default 1800)")
    p.add_argument("-o", "--output", help="write marks JSON here (default: stdout)")
    p.add_argument("--summary", action="store_true",
                   help="print a short summary instead of the full marks file")
    args = p.parse_args(argv)

    book = open_epub(args.epub)
    marks = build_marks(book, chars_per_page=args.chars_per_page)

    if args.summary:
        print(f"{marks['title'] or args.epub} by {marks['creator'] or 'unknown'}")
        print(f"spine items: {len(marks['spine'])}  chars: {marks['total_chars']}  "
              f"utterances: {len(marks['utterances'])}  "
              f"estimated pages @ {args.chars_per_page} chars/page: {marks['estimated_pages']}")
        print(f"page-turn events: {len(page_turn_events(marks))}")
        return 0

    payload = json.dumps(marks, ensure_ascii=False, indent=2)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(payload + "\n")
        print(f"wrote {args.output}: {len(marks['utterances'])} utterances, "
              f"{marks['estimated_pages']} estimated pages", file=sys.stderr)
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
