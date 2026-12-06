from orchestrator.adapters.keys import NUMERIC_KEYS, PrReference


def test_numeric_keys_read_references_and_branches() -> None:
    assert NUMERIC_KEYS.parse("#123") == "123"
    assert NUMERIC_KEYS.parse("123") == "123"
    assert NUMERIC_KEYS.in_branch("spec/123-add-login") == "123"
    assert NUMERIC_KEYS.in_branch("impl/7") == "7"
    assert NUMERIC_KEYS.display("123") == "#123"
    assert NUMERIC_KEYS.pr_reference("123") == PrReference("[Issue #123]", "Closes #123.")


def test_numeric_keys_refuse_what_is_not_one_issue() -> None:
    for text in ("0", "012", "1234567890123", "REF-12", "#", "", " 12", "12 ", "1e3", "12\n"):
        assert NUMERIC_KEYS.parse(text) is None
    for branch in ("main", "spec/0123-x", "spec/REF-12-x", "123-x", "spec/12x", "spec/12\n"):
        assert NUMERIC_KEYS.in_branch(branch) is None
