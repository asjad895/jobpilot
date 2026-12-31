"""Backward-compat re-export.

CandidateProfile was previously defined here as an orphaned prototype.
It is now the primary normalized table in schema/models.py.
All imports from this module continue to work unchanged.
"""
from jobpilot.schema.models import CandidateProfile  # noqa: F401

__all__ = ["CandidateProfile"]
