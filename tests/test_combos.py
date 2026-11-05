"""Tests for combo parsing against the shapes real dumps actually contain."""

from __future__ import annotations

from core.combos import is_valid_email, parse_line


def test_plain_colon_pair():
    assert parse_line("user@example.com:hunter2") == ("user@example.com", "hunter2")


def test_uppercase_email_is_lowercased():
    assert parse_line("User@Example.COM:pw") == ("user@example.com", "pw")


def test_password_may_contain_colons():
    assert parse_line("user@example.com:a:b:c") == ("user@example.com", "a:b:c")


def test_semicolon_and_pipe_separators():
    assert parse_line("user@example.com;pw") == ("user@example.com", "pw")
    assert parse_line("user@example.com|pw") == ("user@example.com", "pw")


def test_site_prefixed_triplet():
    assert parse_line("https://site.com:user@example.com:pw") == ("user@example.com", "pw")


def test_unicode_local_part_is_kept():
    parsed = parse_line("1024_啊啦西@haijiao.com:pw")
    assert parsed == ("1024_啊啦西@haijiao.com", "pw")


def test_banners_and_blank_lines_are_skipped():
    for line in [
        "",
        "   ",
        "-----",
        "=====",
        "# comment",
        "DEHASHED BY @someone",
        "no separator here",
        "no-at-sign:password",
    ]:
        assert parse_line(line) is None, line


def test_email_validation():
    assert is_valid_email("a@b.co")
    assert not is_valid_email("a@b")
    assert not is_valid_email("@b.co")
    assert not is_valid_email("a b@c.co")
