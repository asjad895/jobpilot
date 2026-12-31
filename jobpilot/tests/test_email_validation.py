"""Tests for email validation."""
import pytest

from jobpilot.storage.email_validation import is_valid_email, normalize_email, require_valid_email


@pytest.mark.unit
def test_is_valid_email_accepts_common_addresses():
    assert is_valid_email("user@example.com")
    assert is_valid_email("  User.Name+tag@Company.co.uk  ")


@pytest.mark.unit
def test_is_valid_email_rejects_garbage():
    assert not is_valid_email("")
    assert not is_valid_email("not-an-email")
    assert not is_valid_email("missing-at.com")
    assert not is_valid_email("@nodomain.com")


@pytest.mark.unit
def test_require_valid_email_normalizes():
    assert require_valid_email("  Me@Test.ORG ") == "me@test.org"


@pytest.mark.unit
def test_normalize_email_lowercase():
    assert normalize_email("A@B.COM") == "a@b.com"
