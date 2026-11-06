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


def test_whitespace_inside_email_is_removed():
    # Unicode spaces and stray ASCII spaces both appear mid-address in dumps.
    assert parse_line("1024_clj\u20061996@haijiao.com:pw") == ("1024_clj1996@haijiao.com", "pw")
    assert parse_line("1024_cl j 1996@haijiao.com:pw") == ("1024_clj1996@haijiao.com", "pw")


def test_repeated_at_collapses_to_first_local_and_last_domain():
    assert parse_line("user@qq@haijiao.com:pw") == ("user@haijiao.com", "pw")
    assert parse_line("a@b@c@d@e@f.com:pw") == ("a@f.com", "pw")


def test_dotted_domains_are_tidied():
    assert parse_line("user@.qq.com:pw") == ("user@qq.com", "pw")
    assert parse_line("user@qq..com:pw") == ("user@qq.com", "pw")


def test_repair_does_not_swallow_the_password():
    assert parse_line("user@example.com:pw@other.com") == ("user@example.com", "pw@other.com")


def test_unrepairable_rows_are_still_rejected():
    # No separator after the address, and a domain with no label at all.
    assert parse_line("1024_:l@hj.com1024_klhappyqw") is None
    assert parse_line("user@:pw") is None
