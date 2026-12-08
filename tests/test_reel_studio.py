"""Reel Studio signature + generate/publish happy-path tests."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models.reel_video import ReelVideo
from app.services.reel_studio_service import (
    build_callback_signature,
    merge_brand_into_design,
    normalize_base_url,
    verify_callback_signature,
)
from app.services.wordpress_service import encrypt_api_key

SQLALCHEMY_DATABASE_URL = "sqlite://"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture()
def db_session():
    Base.metadata.create_all(bind=engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)


@pytest.fixture()
def client(db_session):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture()
def auth_headers(client):
    client.post(
        "/api/auth/register",
        json={"email": "reel@example.com", "password": "securepass", "full_name": "Reel User"},
    )
    login = client.post(
        "/api/auth/login",
        data={"username": "reel@example.com", "password": "securepass"},
    )
    token = login.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_normalize_base_url_defaults_and_paths():
    assert normalize_base_url(None).endswith("/api/v1")
    assert normalize_base_url("https://example.com").endswith("/api/v1")
    assert normalize_base_url("https://example.com/api/v1") == "https://example.com/api/v1"


def test_callback_signature_roundtrip():
    api_key = "test-reel-key-123"
    body = b'{"type":"video.finished","id":"vid_1","videoUrl":"https://cdn.example/v.mp4"}'
    header = build_callback_signature(body, api_key)
    assert header.startswith("sha256=")
    assert verify_callback_signature(body, header, api_key)
    assert not verify_callback_signature(body, "sha256=deadbeef", api_key)
    assert verify_callback_signature(body, header.removeprefix("sha256="), api_key)


def test_merge_brand_into_design_includes_website():
    design = merge_brand_into_design(
        {"brand": "Acme", "voice": {"style": "clean"}},
        website_url="https://acme.test",
        title="Launch day",
        brief="Say hello",
        brand_draft={"brand_voice": "bold", "cta_url": "https://acme.test/offer"},
        duration_seconds=20,
    )
    assert design["websiteUrl"] == "https://acme.test"
    assert design["brand"] == "Acme"
    assert isinstance(design["brand"], str)
    assert design["ctaUrl"] == "https://acme.test/offer"
    assert design["title"] == "Launch day"
    assert design["durationSeconds"] == 20
    assert isinstance(design["voice"], dict)
    assert design["voice"]["style"] == "clean"
    assert design["voice"]["tone"] == "bold"


def test_merge_coerces_wrong_brand_voice_types():
    design = merge_brand_into_design(
        {"brand": {"name": "Wrapped"}, "voice": "friendly"},
        website_url="https://example.com",
        title="Hi",
        brief="",
        brand_draft={"name_suggestion": "Example Co"},
    )
    assert design["brand"] == "Wrapped"
    assert design["voice"] == {"tone": "friendly", "description": "friendly"}


def test_merge_includes_tags():
    from app.services.reel_studio_service import format_caption_with_tags, normalize_tags

    design = merge_brand_into_design(
        {"brand": "Acme"},
        website_url="https://acme.test",
        title="Launch",
        brief="Hi",
        tags=["#Marketing", "shorts", "marketing"],
    )
    assert design["tags"] == ["Marketing", "shorts"]
    assert normalize_tags("#a, b #a") == ["a", "b"]
    assert format_caption_with_tags("Hello", ["Launch"]).endswith("#Launch")


def test_manual_and_auto_tag_merge_and_fallback():
    from app.services.reel_studio_service import (
        fallback_reel_tags,
        merge_manual_and_auto_tags,
    )

    auto = fallback_reel_tags(
        "Launch day for growth",
        "Say hello to customers",
        "Acme Labs",
    )
    assert "AcmeLabs" in auto or "Acme" in auto or any("acme" in t.lower() for t in auto)
    assert "shorts" in [t.lower() for t in auto] or "reels" in [t.lower() for t in auto]

    merged = merge_manual_and_auto_tags(["MyBrand", "custom"], auto, limit=8)
    assert merged[0] == "MyBrand"
    assert merged[1] == "custom"
    assert len(merged) <= 8
    # Manual tags are kept; auto fills remaining without wiping them.
    assert "MyBrand" in merged and "custom" in merged


@pytest.mark.asyncio
async def test_suggest_reel_tags_falls_back_without_llm(monkeypatch):
    from app.services import reel_studio_service as svc

    monkeypatch.setattr(
        "app.services.openrouter_service.has_usable_llm_key",
        lambda: False,
    )
    tags = await svc.suggest_reel_tags("Summer Sale Tips", "Save more", "Bright Co")
    assert tags
    assert all(isinstance(t, str) and t for t in tags)


def test_webhook_updates_job(client, db_session, auth_headers):
    # Create user via auth_headers, then insert job + settings key
    me = client.get("/api/auth/me", headers=auth_headers)
    user_id = me.json()["id"]
    api_key = "webhook-secret-key"
    from app.services.llm_settings_service import upsert_settings

    upsert_settings(db_session, user_id, reel_api_key=api_key, reel_agency_id="agency-1")

    job = ReelVideo(
        id="vid_webhook_1",
        user_id=user_id,
        agency_id="agency-1",
        website_url="https://acme.test",
        title="Hello",
        status="processing",
    )
    db_session.add(job)
    db_session.commit()

    payload = {
        "type": "video.finished",
        "id": "vid_webhook_1",
        "videoUrl": "https://cdn.example/out.mp4",
        "status": "finished",
    }
    raw = json.dumps(payload).encode("utf-8")
    signature = build_callback_signature(raw, api_key)

    response = client.post(
        "/api/webhooks/reel-studio",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-ReelStudio-Signature": signature,
        },
    )
    assert response.status_code == 200
    assert response.json()["ok"] is True

    db_session.refresh(job)
    assert job.status == "done"
    assert job.video_url == "https://cdn.example/out.mp4"


def test_generate_and_publish_happy_path(client, db_session, auth_headers, monkeypatch):
    me = client.get("/api/auth/me", headers=auth_headers)
    user_id = me.json()["id"]
    from app.services.llm_settings_service import upsert_settings

    upsert_settings(
        db_session,
        user_id,
        reel_api_key="reel-key",
        reel_agency_id="agency-xyz",
        reel_api_base_url="https://reel.test/api/v1",
    )

    monkeypatch.setattr(
        "app.services.reel_studio_service.settings.api_public_url",
        "https://api.example.com",
        raising=False,
    )

    with (
        patch(
            "app.api.reels.list_forms",
            new=AsyncMock(return_value={"design": {"brand": {"name": "Acme"}}}),
        ),
        patch(
            "app.api.reels.analyze_brand_sources",
            new=AsyncMock(return_value={"draft": {"brand_voice": "clear"}}),
        ),
        patch(
            "app.api.reels.create_video",
            new=AsyncMock(
                return_value={
                    "id": "vid_gen_1",
                    "status": "queued",
                }
            ),
        ),
        patch(
            "app.api.reels.suggest_reel_tags",
            new=AsyncMock(return_value=["autoOne", "autoTwo", "shorts"]),
        ),
        patch(
            "app.api.reels.publish_reel_video",
            new=AsyncMock(
                return_value=[
                    {
                        "platform": "instagram",
                        "ok": True,
                        "external_id": "ig_1",
                        "url": None,
                        "error": None,
                    }
                ]
            ),
        ),
    ):
        # Force job to done before publish by creating after generate
        generate = client.post(
            "/api/reels/generate",
            headers=auth_headers,
            json={
                "websiteUrl": "https://acme.test",
                "title": "Launch",
                "brief": "Say hi",
                "tags": ["manualTag"],
            },
        )
        assert generate.status_code == 202, generate.text
        body = generate.json()
        assert body["id"] == "vid_gen_1"
        assert body["website_url"] == "https://acme.test"
        assert body["tags"][0] == "manualTag"
        assert "autoOne" in body["tags"]

        job = db_session.query(ReelVideo).filter(ReelVideo.id == "vid_gen_1").first()
        assert job is not None
        job.status = "done"
        job.video_url = "https://cdn.example/reel.mp4"
        db_session.add(job)
        db_session.commit()

        # publish_reel_video is patched at api.reels import site — also update DB via side effect
        async def _publish(db, user, job, **kwargs):
            job.publish_results = [
                {
                    "platform": "instagram",
                    "ok": True,
                    "external_id": "ig_1",
                    "url": None,
                    "error": None,
                }
            ]
            db.add(job)
            db.commit()
            db.refresh(job)
            return job.publish_results

        with patch("app.api.reels.publish_reel_video", new=AsyncMock(side_effect=_publish)):
            published = client.post(
                "/api/reels/vid_gen_1/publish",
                headers=auth_headers,
                json={"platforms": ["instagram"], "caption": "Hello"},
            )
        assert published.status_code == 200, published.text
        assert published.json()["publish_results"][0]["ok"] is True
