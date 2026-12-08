"""Campaigns: schedule planning, API flow, content prep, publishing and lead capture."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models.social_account import SocialAccount
from app.models.social_campaign import CampaignLead, CampaignSlot, SocialCampaign
from app.models.user import User
from app.schemas.social_post import SocialPostPublishResultItem
from app.services import campaign_planner as planner
from app.services import campaign_service as svc

engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

MINIMAL_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
NOW = datetime(2027, 1, 4, 6, 0, tzinfo=timezone.utc)  # a Monday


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
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _auth_headers(client: TestClient, email: str = "camp@test.com") -> dict[str, str]:
    client.post("/api/auth/register", json={"email": email, "password": "securepass", "full_name": "C"})
    login = client.post("/api/auth/login", data={"username": email, "password": "securepass"})
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


# ---------------------------------------------------------------- planner


def test_schedule_spreads_posts_per_week_in_local_time():
    times = planner.build_schedule_times(
        start_date=date(2027, 1, 4),
        end_date=date(2027, 1, 17),
        posts_per_week=3,
        posting_times=["09:00"],
        tz_name="Asia/Karachi",
        now=NOW - timedelta(days=1),
    )
    assert len(times) == 6
    local = [t.astimezone(planner.resolve_zone("Asia/Karachi")) for t in times]
    assert all(t.hour == 9 and t.minute == 0 for t in local)
    # Mon, Wed, Fri pattern each week (offsets 0, 2, 4)
    assert [t.weekday() for t in local[:3]] == [0, 2, 4]


def test_schedule_skips_times_already_past():
    times = planner.build_schedule_times(
        start_date=date(2027, 1, 4),
        end_date=date(2027, 1, 4),
        posts_per_week=14,
        posting_times=["05:00", "08:00"],
        tz_name="UTC",
        now=NOW,  # 06:00 UTC
    )
    assert [t.hour for t in times] == [8]


def test_schedule_rejects_long_or_inverted_ranges():
    with pytest.raises(ValueError):
        planner.build_schedule_times(
            start_date=date(2027, 2, 1), end_date=date(2027, 1, 1), posts_per_week=3,
            posting_times=[], tz_name="UTC", now=NOW,
        )
    with pytest.raises(ValueError):
        planner.build_schedule_times(
            start_date=date(2027, 1, 1), end_date=date(2027, 6, 1), posts_per_week=3,
            posting_times=[], tz_name="UTC", now=NOW,
        )


def test_invalid_posting_time_rejected():
    with pytest.raises(ValueError):
        planner.normalize_posting_times(["25:00"])
    assert planner.normalize_posting_times(["18:00", "9:00", "18:00"]) == ["09:00", "18:00"]


def test_stages_move_from_awareness_to_conversion():
    stages = planner.assign_stages(20, "leads")
    assert stages[0] == "awareness"
    first_half, second_half = stages[:10], stages[10:]
    assert first_half.count("awareness") > second_half.count("awareness")
    assert second_half.count("conversion") > first_half.count("conversion")
    assert set(stages) == set(planner.STAGES)


def test_followers_goal_is_awareness_heavy():
    stages = planner.assign_stages(20, "followers")
    assert stages.count("awareness") > stages.count("conversion")


def test_engagement_posts_are_carousels():
    stages = ["engagement", "awareness", "conversion", "conversion"]
    assert planner.assign_formats(stages, include_reels=False) == [
        "carousel",
        "graphic",
        "graphic",
        "carousel",
    ]


def test_assign_formats_mixes_reels_when_enabled():
    stages = ["engagement", "engagement", "engagement", "awareness", "awareness", "awareness"]
    formats = planner.assign_formats(stages, include_reels=True)
    assert "reel" in formats
    assert "carousel" in formats
    assert formats.count("reel") >= 1


@pytest.mark.asyncio
async def test_strategy_uses_llm_json_and_fills_gaps_with_fallback():
    slots = planner.plan_slots(
        start_date=date(2027, 1, 4), end_date=date(2027, 1, 10), posts_per_week=3,
        posting_times=["10:00"], tz_name="UTC", goal="leads", now=NOW,
    )
    llm = (
        '{"summary": "Teach then sell", "positioning": "The friendly expert",'
        ' "pillars": [{"name": "Tips", "description": "Quick wins"}],'
        ' "slots": [{"id": 1, "pillar": "Tips", "topic": "Three quick wins", "hook": "Try this", "cta": "Follow"}]}'
    )
    brief = planner.CampaignBrief(name="Spring", goal="leads", offer="Free audit")
    with patch("app.services.openrouter_service.has_usable_llm_key", return_value=True), patch(
        "app.services.openrouter_service.generate_content", new_callable=AsyncMock, return_value=llm
    ):
        strategy = await planner.generate_strategy_and_ideas(brief, slots)
    assert strategy["summary"] == "Teach then sell"
    assert strategy["pillars"][0]["name"] == "Tips"
    assert slots[0].topic == "Three quick wins"
    assert all(s.topic and s.hook and s.cta for s in slots)
    assert sum(strategy["stage_mix"].values()) == len(slots)


@pytest.mark.asyncio
async def test_post_content_falls_back_without_llm():
    brief = planner.CampaignBrief(name="Spring", goal="followers")
    with patch("app.services.openrouter_service.has_usable_llm_key", return_value=False):
        content = await planner.generate_post_content(
            brief, stage="engagement", format="carousel", pillar="Tips", topic="T", hook="H", cta="C"
        )
    assert len(content["slides"]) == planner.CAROUSEL_SLIDES
    assert content["slides"][-1]["body"] == "C"


# ---------------------------------------------------------------- API flow


def _create_payload(**overrides):
    today = datetime.now(timezone.utc).date()
    payload = {
        "name": "Spring launch",
        "goal": "leads",
        "offer": "Free 15-minute audit",
        "platforms": ["facebook", "instagram"],
        "start_date": (today + timedelta(days=1)).isoformat(),
        "end_date": (today + timedelta(days=14)).isoformat(),
        "timezone": "UTC",
        "posts_per_week": 4,
        "posting_times": ["09:00", "18:00"],
    }
    payload.update(overrides)
    return payload


def test_create_campaign_builds_strategy_and_dated_schedule(client, db_session):
    headers = _auth_headers(client)
    with patch("app.services.openrouter_service.has_usable_llm_key", return_value=False):
        res = client.post("/api/campaigns", json=_create_payload(), headers=headers)
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "draft"
    assert body["strategy"]["pillars"]
    assert len(body["slots"]) == body["total_posts"] >= 6
    times = [s["scheduled_at"] for s in body["slots"]]
    assert times == sorted(times)
    assert all(s["status"] == "planned" and s["topic"] for s in body["slots"])
    assert body["lead_page_url"].endswith(body["lead_page_url"].split("/l/")[1])

    listing = client.get("/api/campaigns", headers=headers).json()["campaigns"]
    assert listing[0]["id"] == body["id"]

    approved = client.patch(f"/api/campaigns/{body['id']}", json={"status": "scheduled"}, headers=headers)
    assert approved.json()["status"] == "scheduled"
    paused = client.patch(f"/api/campaigns/{body['id']}", json={"status": "paused"}, headers=headers)
    assert paused.json()["status"] == "paused"


def test_analyze_brand_from_website_drafts_brief(client):
    headers = _auth_headers(client)
    website = {
        "fetch_status": "ok",
        "final_url": "https://acme.test",
        "title": "Acme Dental",
        "meta_description": "Whitening and braces for busy professionals in Lahore.",
        "h1": ["Smile with confidence"],
        "word_count": 420,
    }
    llm = (
        '{"name_suggestion":"Acme Dental spring","brief":"Acme helps Lahore professionals '
        'with whitening and braces.","offer":"Free consult","audience":"Young professionals",'
        '"brand_voice":"Warm and expert","cta_url":"https://acme.test/book"}'
    )
    with patch(
        "app.services.page_fetch_service.fetch_page_signals",
        new_callable=AsyncMock,
        return_value=website,
    ), patch("app.services.openrouter_service.has_usable_llm_key", return_value=True), patch(
        "app.services.openrouter_service.generate_content",
        new_callable=AsyncMock,
        return_value=llm,
    ):
        res = client.post(
            "/api/campaigns/analyze-brand",
            json={"website_url": "acme.test"},
            headers=headers,
        )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["website"]["title"] == "Acme Dental"
    assert "Whitening" in body["source_context"]
    assert body["draft"]["name_suggestion"] == "Acme Dental spring"
    assert body["draft"]["cta_url"] == "https://acme.test/book"


def test_create_campaign_stores_source_context_in_strategy(client):
    headers = _auth_headers(client)
    with patch("app.services.openrouter_service.has_usable_llm_key", return_value=False):
        res = client.post(
            "/api/campaigns",
            json=_create_payload(
                website_url="https://acme.test",
                source_context="Website\n- Title: Acme Dental",
            ),
            headers=headers,
        )
    assert res.status_code == 201, res.text
    sources = res.json()["strategy"]["sources"]
    assert sources["website_url"] == "https://acme.test"
    assert "Acme Dental" in sources["context"]


def test_create_campaign_rejects_bad_dates(client):
    headers = _auth_headers(client)
    res = client.post(
        "/api/campaigns",
        json=_create_payload(start_date="2027-03-01", end_date="2027-02-01"),
        headers=headers,
    )
    assert res.status_code == 400


def test_campaigns_are_private_to_their_owner(client, db_session):
    owner = _auth_headers(client, "owner@test.com")
    with patch("app.services.openrouter_service.has_usable_llm_key", return_value=False):
        cid = client.post("/api/campaigns", json=_create_payload(), headers=owner).json()["id"]
    other = _auth_headers(client, "other@test.com")
    assert client.get(f"/api/campaigns/{cid}", headers=other).status_code == 404


def test_slot_edit_move_skip_and_add(client, db_session):
    headers = _auth_headers(client)
    with patch("app.services.openrouter_service.has_usable_llm_key", return_value=False):
        body = client.post("/api/campaigns", json=_create_payload(), headers=headers).json()
    slot = body["slots"][0]
    new_time = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
    res = client.patch(
        f"/api/campaigns/slots/{slot['id']}",
        json={"scheduled_at": new_time.isoformat(), "format": "carousel", "topic": "New idea"},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    assert res.json()["format"] == "carousel"
    assert res.json()["topic"] == "New idea"

    past = client.patch(
        f"/api/campaigns/slots/{slot['id']}",
        json={"scheduled_at": "2020-01-01T00:00:00Z"},
        headers=headers,
    )
    assert past.status_code == 400

    skipped = client.patch(f"/api/campaigns/slots/{slot['id']}", json={"skip": True}, headers=headers)
    assert skipped.json()["status"] == "skipped"

    added = client.post(
        f"/api/campaigns/{body['id']}/slots",
        json={"scheduled_at": new_time.isoformat(), "stage": "conversion", "topic": "Offer reminder"},
        headers=headers,
    )
    assert added.status_code == 201
    detail = client.get(f"/api/campaigns/{body['id']}", headers=headers).json()
    assert detail["total_posts"] == body["total_posts"]  # one skipped, one added


# ---------------------------------------------------------------- prepare + publish


def _seed_campaign(db, *, require_review=False, status="scheduled", fmt="graphic", platforms=None):
    user = User(email="pub@test.com", password_hash="x")
    db.add(user)
    db.commit()
    campaign = SocialCampaign(
        user_id=user.id, name="Launch", goal="leads", platforms=platforms or ["facebook", "instagram"],
        start_date=date(2027, 1, 4), end_date=date(2027, 1, 10), timezone="UTC", posts_per_week=3,
        posting_times=["09:00"], status=status, require_review=require_review,
        lead_page_slug="abc123", lead_page={"enabled": True},
    )
    db.add(campaign)
    db.commit()
    slot = CampaignSlot(
        campaign_id=campaign.id, user_id=user.id, scheduled_at=NOW + timedelta(hours=2),
        platforms=list(campaign.platforms), format=fmt, stage="conversion", topic="Audit", hook="Hook",
        cta="Book now", status="planned",
    )
    db.add(slot)
    db.commit()
    return user, campaign, slot


@pytest.mark.asyncio
async def test_cron_prepares_upcoming_posts_for_review(db_session, tmp_path):
    _user, _campaign, slot = _seed_campaign(db_session, require_review=True)
    with patch("app.services.openrouter_service.has_usable_llm_key", return_value=False), patch(
        "app.services.campaign_service._render_slide_png", new_callable=AsyncMock, return_value=MINIMAL_PNG_B64
    ), patch("app.services.social_media_storage.UPLOAD_DIR", tmp_path):
        result = await svc.run_due(db_session, now=NOW)
    db_session.refresh(slot)
    assert result["prepared"] == 1
    assert result["published"] == 0  # not due yet, and waiting for review
    assert slot.status == "needs_review"
    assert slot.caption and len(slot.media) == 1


@pytest.mark.asyncio
async def test_cron_publishes_due_ready_graphic(db_session, tmp_path):
    user, campaign, slot = _seed_campaign(db_session)
    db_session.add_all(
        [
            SocialAccount(user_id=user.id, platform="facebook", account_label="Page"),
            SocialAccount(user_id=user.id, platform="instagram", account_label="ig"),
        ]
    )
    db_session.commit()
    (tmp_path / "card.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    slot.media = ["card.png"]
    slot.caption = "Caption"
    slot.slides = [{"headline": "H", "body": "B"}]
    slot.status = "ready"
    db_session.commit()

    calls = []

    async def fake_publish(db, user_id, platform, *, ctx, image_url, image_bytes, platform_options):
        calls.append((platform, ctx.story_caption))
        return SocialPostPublishResultItem(platform=platform, success=True, external_id="1")

    with patch("app.services.social_media_storage.UPLOAD_DIR", tmp_path), patch(
        "app.services.social_post_platform_publish.publish_to_platform", side_effect=fake_publish
    ):
        result = await svc.run_due(db_session, now=NOW + timedelta(hours=3))
    db_session.refresh(slot)
    db_session.refresh(campaign)
    assert result["published"] == 1
    assert slot.status == "published"
    assert {c[0] for c in calls} == {"facebook", "instagram"}
    fb_caption = dict(calls)["facebook"]
    ig_caption = dict(calls)["instagram"]
    assert "/l/abc123?utm_source=facebook" in fb_caption
    assert "Link in bio." in ig_caption
    assert campaign.status == "completed"  # its only post is done


@pytest.mark.asyncio
async def test_paused_campaign_does_not_publish(db_session, tmp_path):
    _user, _campaign, slot = _seed_campaign(db_session, status="paused")
    slot.status = "ready"
    slot.media = ["card.png"]
    db_session.commit()
    result = await svc.run_due(db_session, now=NOW + timedelta(hours=3))
    db_session.refresh(slot)
    assert result == {"prepared": 0, "published": 0, "failed": 0}
    assert slot.status == "ready"


@pytest.mark.asyncio
async def test_carousel_uses_multi_image_publishers(db_session, tmp_path):
    user, _campaign, slot = _seed_campaign(db_session, fmt="carousel")
    db_session.add_all(
        [
            SocialAccount(user_id=user.id, platform="facebook", account_label="Page"),
            SocialAccount(user_id=user.id, platform="instagram", account_label="ig"),
        ]
    )
    for name in ("a.png", "b.png", "c.png"):
        (tmp_path / name).write_bytes(b"\x89PNG\r\n\x1a\nfake")
    slot.media = ["a.png", "b.png", "c.png"]
    slot.caption = "Caption"
    slot.status = "ready"
    db_session.commit()

    fb = AsyncMock(return_value=SocialPostPublishResultItem(platform="facebook", success=True))
    ig = AsyncMock(return_value=SocialPostPublishResultItem(platform="instagram", success=True))
    with patch("app.services.social_media_storage.UPLOAD_DIR", tmp_path), patch(
        "app.services.campaign_service._publish_carousel_facebook", fb
    ), patch("app.services.campaign_service._publish_carousel_instagram", ig):
        await svc.publish_slot(db_session, slot)
    assert slot.status == "published"
    assert len(fb.call_args.kwargs["blobs"]) == 3
    assert len(ig.call_args.kwargs["urls"]) == 3


@pytest.mark.asyncio
async def test_publish_fails_when_no_platform_connected(db_session, tmp_path):
    _user, _campaign, slot = _seed_campaign(db_session, platforms=["instagram"])
    (tmp_path / "card.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    slot.media = ["card.png"]
    slot.status = "ready"
    db_session.commit()
    with patch("app.services.social_media_storage.UPLOAD_DIR", tmp_path):
        await svc.publish_slot(db_session, slot)
    assert slot.status == "failed"
    assert "not connected" in slot.error_message


@pytest.mark.asyncio
async def test_publish_claim_prevents_double_posting(db_session):
    _user, _campaign, slot = _seed_campaign(db_session)
    slot.status = "publishing"
    db_session.commit()
    with pytest.raises(svc.CampaignError):
        await svc.publish_slot(db_session, slot)


# ---------------------------------------------------------------- leads


def test_public_lead_page_and_submit(client, db_session):
    _user, campaign, slot = _seed_campaign(db_session)
    page = client.get("/api/campaigns/public/lead-page/abc123")
    assert page.status_code == 200
    assert page.json()["campaign_name"] == "Launch"

    bad = client.post("/api/campaigns/public/lead-page/abc123", json={"name": "A"})
    assert bad.status_code == 400
    invalid = client.post("/api/campaigns/public/lead-page/abc123", json={"email": "nope"})
    assert invalid.status_code == 400

    ok = client.post(
        "/api/campaigns/public/lead-page/abc123",
        json={"name": "Ana", "email": "ana@example.com", "source": "Instagram", "slot_id": slot.id},
    )
    assert ok.status_code == 201
    bot = client.post(
        "/api/campaigns/public/lead-page/abc123",
        json={"email": "bot@example.com", "website": "spam"},
    )
    assert bot.status_code == 201
    leads = db_session.query(CampaignLead).all()
    assert len(leads) == 1
    assert leads[0].source == "instagram" and leads[0].slot_id == slot.id

    campaign.lead_page = {"enabled": False}
    db_session.commit()
    assert client.get("/api/campaigns/public/lead-page/abc123").status_code == 404


def test_set_slot_media_from_upload_and_library(client, db_session, tmp_path):
    headers = _auth_headers(client, email="media@test.com")
    user = db_session.query(User).filter(User.email == "media@test.com").one()
    campaign = SocialCampaign(
        user_id=user.id,
        name="Media",
        goal="followers",
        platforms=["facebook"],
        start_date=date(2027, 1, 4),
        end_date=date(2027, 1, 10),
        timezone="UTC",
        posts_per_week=1,
        posting_times=["09:00"],
        status="running",
        require_review=False,
    )
    db_session.add(campaign)
    db_session.commit()
    slot = CampaignSlot(
        campaign_id=campaign.id,
        user_id=user.id,
        scheduled_at=NOW + timedelta(hours=2),
        platforms=["facebook"],
        format="graphic",
        stage="awareness",
        topic="Topic",
        caption="Caption",
        slides=[{"headline": "H", "body": "B"}],
        media=["old.png"],
        status="ready",
    )
    db_session.add(slot)
    db_session.commit()

    with patch("app.services.social_media_storage.UPLOAD_DIR", tmp_path), patch(
        "app.services.campaign_service._brand_source_filename",
        new_callable=AsyncMock,
        side_effect=lambda *_args, source_filename, **_kwargs: source_filename,
    ):
        uploaded = client.post(
            f"/api/campaigns/slots/{slot.id}/media",
            json={"images_base64": [MINIMAL_PNG_B64]},
            headers=headers,
        )
        assert uploaded.status_code == 200, uploaded.text
        body = uploaded.json()
        assert body["status"] == "ready"
        assert body["media_urls"]
        filename = body["media_urls"][0].rsplit("/", 1)[-1]

        library = client.get("/api/campaigns/media-library", headers=headers)
        assert library.status_code == 200
        assert any(item["filename"] == filename for item in library.json()["items"])

        picked = client.post(
            f"/api/campaigns/slots/{slot.id}/media",
            json={"filenames": [filename]},
            headers=headers,
        )
        assert picked.status_code == 200
        assert picked.json()["media_urls"]


def test_brand_source_filename_uses_slide_copy_and_logo_settings(db_session, tmp_path):
    import asyncio
    import base64 as b64

    _user, _campaign, slot = _seed_campaign(db_session, require_review=False)
    slot.slides = [{"headline": "Meet customers first", "body": "An outdated site costs trust"}]
    slot.caption = "Full post caption"
    db_session.commit()
    (tmp_path / "source.png").write_bytes(b64.b64decode(MINIMAL_PNG_B64))

    captured = {}

    async def fake_render(**kwargs):
        captured.update(kwargs)
        return MINIMAL_PNG_B64

    with patch("app.services.social_media_storage.UPLOAD_DIR", tmp_path), patch(
        "app.services.weekly_social_media._render_social_card_png",
        side_effect=fake_render,
    ), patch(
        "app.services.openrouter_service._ensure_pro1_highlight_markup",
        side_effect=lambda value: value,
    ):
        branded = asyncio.run(
            svc._brand_source_filename(
                db_session,
                _user,
                slot,
                source_filename="source.png",
                index=0,
                template_settings={"templateVariant": "pro-1", "badgeImageUrl": "https://cdn.test/logo.png"},
            )
        )

    assert branded.endswith(".png")
    assert captured["headline"] == "Meet customers first"
    assert captured["description"] == "An outdated site costs trust"
    assert captured["background_image_url"].endswith("/source.png")
    assert captured["template_settings"]["badgeImageUrl"] == "https://cdn.test/logo.png"


def test_regenerate_graphic_keeps_copy_and_unlocks_published(db_session, tmp_path):
    import asyncio

    _user, _campaign, slot = _seed_campaign(db_session, require_review=False)
    slot.caption = "Keep this caption"
    slot.hashtags = ["websites"]
    slot.slides = [{"headline": "5 seconds", "body": "Make them count"}]
    slot.media = ["old.png"]
    slot.status = "published"
    slot.error_message = "instagram: Instagram is not connected."
    db_session.commit()

    with patch(
        "app.services.campaign_service._render_slide_png",
        new_callable=AsyncMock,
        return_value=MINIMAL_PNG_B64,
    ), patch("app.services.social_media_storage.UPLOAD_DIR", tmp_path), patch(
        "app.services.openrouter_service.has_usable_llm_key", return_value=False
    ):
        updated = asyncio.run(svc.regenerate_slot_graphic(db_session, slot))

    # Always needs_review after a published regenerate so cron won't double-post.
    assert updated.status == "needs_review"
    assert updated.caption == "Keep this caption"
    assert updated.slides == [{"headline": "5 seconds", "body": "Make them count"}]
    assert updated.hashtags == ["websites"]
    assert updated.media and updated.media != ["old.png"]
    assert updated.error_message is None


def test_regenerate_graphic_endpoint(client, db_session, tmp_path):
    headers = _auth_headers(client, email="graphic@test.com")
    user = db_session.query(User).filter(User.email == "graphic@test.com").one()
    campaign = SocialCampaign(
        user_id=user.id,
        name="Graphic",
        goal="followers",
        platforms=["facebook"],
        start_date=date(2027, 1, 4),
        end_date=date(2027, 1, 10),
        timezone="UTC",
        posts_per_week=1,
        posting_times=["09:00"],
        status="running",
        require_review=False,
    )
    db_session.add(campaign)
    db_session.commit()
    slot = CampaignSlot(
        campaign_id=campaign.id,
        user_id=user.id,
        scheduled_at=NOW + timedelta(hours=2),
        platforms=["facebook"],
        format="graphic",
        stage="awareness",
        topic="Topic",
        caption="Caption",
        slides=[{"headline": "H", "body": "B"}],
        media=["old.png"],
        status="ready",
    )
    db_session.add(slot)
    db_session.commit()

    with patch(
        "app.services.campaign_service._render_slide_png",
        new_callable=AsyncMock,
        return_value=MINIMAL_PNG_B64,
    ), patch("app.services.social_media_storage.UPLOAD_DIR", tmp_path), patch(
        "app.services.openrouter_service.has_usable_llm_key", return_value=False
    ):
        response = client.post(f"/api/campaigns/slots/{slot.id}/regenerate-graphic", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["caption"] == "Caption"
    assert body["media_urls"]


def test_cron_endpoint_requires_secret(client):
    with patch("app.api.campaigns.settings") as cfg:
        cfg.weekly_cron_secret = "s3cret"
        assert client.post("/api/campaigns/cron/run-due").status_code == 401
        with patch(
            "app.services.campaign_service.run_due_campaigns",
            new_callable=AsyncMock,
            return_value={"prepared": 0, "published": 0, "failed": 0},
        ):
            ok = client.post("/api/campaigns/cron/run-due", headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200


@pytest.mark.parametrize("count", [1, 2, 5, 7, 20, 33])
@pytest.mark.parametrize("goal", ["followers", "leads"])
def test_stage_counts_match_the_goal_mix(count, goal):
    counts = planner.stage_counts(count, goal)
    assert sum(counts.values()) == count
    for stage, share in planner.STAGE_MIX[goal].items():
        assert abs(counts[stage] - share * count) < 1
    assert sorted(planner.assign_stages(count, goal)) == sorted(
        stage for stage, k in counts.items() for _ in range(k)
    )
