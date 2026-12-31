"""Tests for Neon checkpointer pool helpers."""
import pytest

from jobpilot.storage.checkpoint_pool import neon_checkpoint_pool_kwargs


@pytest.mark.unit
def test_neon_checkpoint_pool_uses_health_check():
    kwargs = neon_checkpoint_pool_kwargs(min_size=2, max_size=8)
    assert kwargs["min_size"] == 2
    assert kwargs["max_size"] == 8
    assert kwargs["check"] is not None
    assert kwargs["max_idle"] == 300.0
    assert kwargs["max_lifetime"] == 1800.0
