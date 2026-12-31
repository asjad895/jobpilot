"""Unit tests verifying Account Login Identity is decoupled from Resume Contact Email."""
import uuid
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.unit
def test_upsert_with_authenticated_user_never_creates_or_reassigns_by_pdf_email():
    from jobpilot.storage.identity import upsert_user_campaign_profile

    auth_user_id = uuid.uuid4()
    auth_user = SimpleNamespace(
        id=auth_user_id,
        email="owner@company.com",
        name="Owner",
        phone=None,
        location=None,
    )
    added_objects = []

    class FakeSession:
        def get(self, model, pk):
            if pk == auth_user_id:
                return auth_user
            return None

        def exec(self, stmt):
            res = MagicMock()
            res.first.return_value = None
            res.all.return_value = []
            return res

        def add(self, obj):
            added_objects.append(obj)

        def commit(self):
            pass

        def refresh(self, obj):
            pass

    fake_db = MagicMock()

    @contextmanager
    def fake_primary():
        yield FakeSession()

    fake_db.get_primary_session = fake_primary

    with patch("jobpilot.storage.identity.NeonDBClient", return_value=fake_db):
        returned_uid = upsert_user_campaign_profile(
            thread_id="cand-decoupled",
            pdf_path="/tmp/resume.pdf",
            extracted_json={
                "email": "different-contact@gmail.com",
                "name": "Owner Resume",
            },
            authenticated_user_id=str(auth_user_id),
        )

    assert returned_uid == str(auth_user_id)
    # Login email MUST remain untouched
    assert auth_user.email == "owner@company.com"

    # Campaign and Profile MUST belong to auth_user_id, while contact email stays on profile
    from jobpilot.schema.models import AgentCampaign, CandidateProfile, User

    assert not any(isinstance(o, User) for o in added_objects)
    campaigns = [o for o in added_objects if isinstance(o, AgentCampaign)]
    profiles = [o for o in added_objects if isinstance(o, CandidateProfile)]
    assert len(campaigns) == 1 and campaigns[0].user_id == auth_user_id
    assert len(profiles) == 1 and profiles[0].user_id == auth_user_id
    assert profiles[0].email == "different-contact@gmail.com"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_critic_node_defaults_missing_pdf_email_to_authenticated_account():
    from jobpilot.intelligence.parser import critic_node

    auth_uid = uuid.uuid4()
    fake_user = SimpleNamespace(id=auth_uid, email="verified@company.com")

    class FakeSession:
        def get(self, model, pk):
            return fake_user if pk == auth_uid else None

    fake_db = MagicMock()

    @contextmanager
    def fake_primary():
        yield FakeSession()

    fake_db.get_primary_session = fake_primary

    state = {
        "candidate_id": "cand-1",
        "user_id": str(auth_uid),
        "pdf_path": "/tmp/r.pdf",
        "extracted_json": {"name": "Alex"},  # NO email on PDF!
        "status": "EXTRACTED",
    }

    with (
        patch("jobpilot.storage.db_neon.NeonDBClient", return_value=fake_db),
        patch("jobpilot.storage.identity.upsert_user_campaign_profile", return_value=str(auth_uid)) as mock_upsert,
        patch("langgraph.types.interrupt", side_effect=AssertionError("Must NOT interrupt when user_id is authenticated!")),
    ):
        out = await critic_node(state)

    assert out["status"] == "VALIDATED"
    assert out["extracted_json"]["email"] == "verified@company.com"
    assert mock_upsert.call_args.args[3] == str(auth_uid)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_process_candidate_forwards_user_id_into_initial_state():
    from jobpilot.worker.main import process_candidate

    captured = {}

    async def fake_ainvoke(initial_state, config=None):
        captured.update(initial_state)
        return {"status": "COMPLETED"}

    fake_workflow = MagicMock()
    fake_workflow.ainvoke = AsyncMock(side_effect=fake_ainvoke)
    ctx = {"workflow": fake_workflow, "pool": None, "store": None, "redis": None}

    async def fake_retry(fn, pool):
        return await fn()

    with patch("jobpilot.storage.checkpoint_retry.with_checkpoint_retry", side_effect=fake_retry):
        status = await process_candidate(ctx, "cand-99", "/tmp/a.pdf", "auth-uuid-99")

    assert status == "COMPLETED"
    assert captured["user_id"] == "auth-uuid-99"
