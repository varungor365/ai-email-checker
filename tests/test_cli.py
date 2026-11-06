"""CLI surface tests (no network)."""

from __future__ import annotations

from tools.check_combos import build_parser


def test_parser_defaults():
    args = build_parser().parse_args(["combos.txt"])
    assert args.combo_file == "combos.txt"
    assert args.resume is False
    assert args.state is None
    assert args.concurrency == 32


def test_parser_resume_and_state():
    args = build_parser().parse_args(["combos.txt", "--resume", "--state", "run.jsonl"])
    assert args.resume is True
    assert args.state == "run.jsonl"
