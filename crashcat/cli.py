"""Command-line interface (skeleton; commands are filled in by later phases)."""

import argparse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crashcat",
        description="Group crash reports into issues and track them across weekly files.",
    )
    parser.add_argument("--db", default="crashcat-state.sqlite", help="state file (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ingest", help="process one or more weekly files, in order").add_argument("files", nargs="+")
    sub.add_parser("reset", help="forget every processed file")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    print(f"'{args.command}' is not implemented yet")
    return 1
