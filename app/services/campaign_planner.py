"""Campaign strategy + schedule planning.

The schedule (dates, times, funnel stage, format) is computed here in code so it
is always valid and evenly spread. The LLM only fills in the creative side:
strategy summary, content pillars, and a topic / hook / CTA for each slot.
"""

from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

GOALS = ("followers", "leads")
STAGES = ("awareness", "engagement", "conversion")
FORMATS = ("graphic", "carousel", "reel")
CAMPAIGN_PLATFORMS = ("facebook", "instagram")

MAX_CAMPAIGN_DAYS = 92
MAX_POSTS_PER_WEEK = 14
MAX_SLOTS = 120
IDEA_BATCH_SIZE = 14
# A slot closer than this to "now" cannot be prepared in time, so it is skipped.
MIN_LEAD_TIME = timedelta(minutes=30)

# Common engagement windows for Facebook / Instagram, in the audience's local time.
DEFAULT_POSTING_TIMES = ["09:00", "13:00", "19:00"]

# Share of posts per funnel stage. Followers campaigns lean on reach; leads
# campaigns give more room to conversion posts.
STAGE_MIX = {
    "followers": {"awareness": 0.5, "engagement": 0.35, "conversion": 0.15},
    "leads": {"awareness": 0.3, "engagement": 0.3, "conversion": 0.4},
}

CAROUSEL_SLIDES = 5


@dataclass
class PlannedSlot:
    index: int
    scheduled_at: datetime  # UTC
    local_label: str
    stage: str
    format: str
    pillar: Optional[str] = None
    topic: Optional[str] = None
    hook: Optional[str] = None
    cta: Optional[str] = None


@dataclass
class CampaignBrief:
    name: str
    goal: str
    brief: str = ""
    offer: str = ""
    audience: str = ""
    brand_voice: str = ""
    platforms: list[str] = field(default_factory=lambda: list(CAMPAIGN_PLATFORMS))
    source_context: str = ""


def resolve_zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo((name or "UTC").strip() or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def parse_hhmm(value: str) -> time:
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value or "")
    if not match:
        raise ValueError(f"Invalid time {value!r}; use HH:MM")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise ValueError(f"Invalid time {value!r}; use HH:MM")
    return time(hour, minute)


def normalize_posting_times(values: Optional[list[str]]) -> list[str]:
    cleaned: list[str] = []
    for raw in values or []:
        parsed = parse_hhmm(str(raw))
        label = parsed.strftime("%H:%M")
        if label not in cleaned:
            cleaned.append(label)
    return sorted(cleaned) or list(DEFAULT_POSTING_TIMES)


def _day_offsets(posts_per_week: int) -> list[int]:
    """Spread n posts over a 7-day block; days repeat when n > 7."""
    n = max(1, min(MAX_POSTS_PER_WEEK, int(posts_per_week)))
    return [math.floor(i * 7 / n) for i in range(n)]


def _times_for_day(count: int, times: list[str], rotation: int) -> list[time]:
    parsed = [parse_hhmm(t) for t in times]
    if count == 1:
        return [parsed[rotation % len(parsed)]]
    out = parsed[:count]
    while len(out) < count:
        last = datetime.combine(date.today(), out[-1]) + timedelta(hours=3)
        out.append(last.time() if last.date() == date.today() else time(23, 0))
    return out


def build_schedule_times(
    *,
    start_date: date,
    end_date: date,
    posts_per_week: int,
    posting_times: list[str],
    tz_name: str,
    now: Optional[datetime] = None,
) -> list[datetime]:
    """Dated UTC times for every post between start and end (inclusive)."""
    if end_date < start_date:
        raise ValueError("End date must be on or after the start date")
    if (end_date - start_date).days + 1 > MAX_CAMPAIGN_DAYS:
        raise ValueError(f"Campaigns can run for at most {MAX_CAMPAIGN_DAYS} days")
    zone = resolve_zone(tz_name)
    times = normalize_posting_times(posting_times)
    now = now or datetime.now(timezone.utc)
    earliest = now + MIN_LEAD_TIME
    offsets = _day_offsets(posts_per_week)

    results: list[datetime] = []
    rotation = 0
    block_start = start_date
    while block_start <= end_date:
        per_day: dict[int, int] = {}
        for offset in offsets:
            per_day[offset] = per_day.get(offset, 0) + 1
        for offset in sorted(per_day):
            day = block_start + timedelta(days=offset)
            if day > end_date:
                continue
            for slot_time in _times_for_day(per_day[offset], times, rotation):
                local = datetime.combine(day, slot_time, tzinfo=zone)
                utc = local.astimezone(timezone.utc)
                if utc >= earliest:
                    results.append(utc)
            rotation += 1
        block_start += timedelta(days=7)
    results.sort()
    return results[:MAX_SLOTS]


def stage_counts(count: int, goal: str) -> dict[str, int]:
    """Posts per stage for the goal's mix (largest remainder, totals exactly `count`)."""
    mix = STAGE_MIX.get(goal, STAGE_MIX["followers"])
    raw = {stage: mix[stage] * count for stage in STAGES}
    counts = {stage: math.floor(value) for stage, value in raw.items()}
    leftovers = sorted(STAGES, key=lambda s: (raw[s] - counts[s], mix[s]), reverse=True)
    for stage in leftovers[: count - sum(counts.values())]:
        counts[stage] += 1
    return counts


# How strongly each stage leans toward the start (<1) or the end (>1) of a campaign.
STAGE_TIMING = {"awareness": 1.8, "engagement": 1.0, "conversion": 1 / 1.8}


def assign_stages(count: int, goal: str) -> list[str]:
    """Funnel stage per slot: the goal's mix, with awareness early and conversion late."""
    placed: list[tuple[float, int, str]] = []
    for order, (stage, k) in enumerate(stage_counts(count, goal).items()):
        for j in range(k):
            position = ((j + 0.5) / k) ** STAGE_TIMING[stage]
            placed.append((position, order, stage))
    placed.sort()
    return [stage for _pos, _order, stage in placed]


def assign_formats(stages: list[str], *, include_reels: bool = True) -> list[str]:
    """Assign graphic / carousel / reel. When include_reels, sprinkle reels into awareness + engagement."""
    formats: list[str] = []
    awareness_seen = 0
    engagement_seen = 0
    conversion_seen = 0
    for stage in stages:
        if stage == "engagement":
            if include_reels and engagement_seen % 3 == 1:
                formats.append("reel")
            else:
                formats.append("carousel")
            engagement_seen += 1
        elif stage == "conversion":
            formats.append("carousel" if conversion_seen % 2 == 1 else "graphic")
            conversion_seen += 1
        else:
            if include_reels and awareness_seen % 3 == 2:
                formats.append("reel")
            elif awareness_seen % 4 == 3:
                formats.append("carousel")
            else:
                formats.append("graphic")
            awareness_seen += 1
    return formats


def plan_slots(
    *,
    start_date: date,
    end_date: date,
    posts_per_week: int,
    posting_times: list[str],
    tz_name: str,
    goal: str,
    now: Optional[datetime] = None,
    include_reels: bool = True,
) -> list[PlannedSlot]:
    times = build_schedule_times(
        start_date=start_date,
        end_date=end_date,
        posts_per_week=posts_per_week,
        posting_times=posting_times,
        tz_name=tz_name,
        now=now,
    )
    stages = assign_stages(len(times), goal)
    formats = assign_formats(stages, include_reels=include_reels)
    zone = resolve_zone(tz_name)
    return [
        PlannedSlot(
            index=i + 1,
            scheduled_at=when,
            local_label=when.astimezone(zone).strftime("%a %d %b %H:%M"),
            stage=stages[i],
            format=formats[i],
        )
        for i, when in enumerate(times)
    ]


def stage_mix_summary(stages: list[str]) -> dict[str, int]:
    return {stage: stages.count(stage) for stage in STAGES}


# ---------------------------------------------------------------- LLM side


def _brief_block(brief: CampaignBrief) -> str:
    goal_text = (
        "grow followers on Facebook and Instagram"
        if brief.goal == "followers"
        else "turn followers into leads (people who share their contact details)"
    )
    lines = [
        f"Campaign: {brief.name}",
        f"Goal: {goal_text}",
        f"Platforms: {', '.join(brief.platforms) or 'facebook, instagram'}",
    ]
    if brief.brief:
        lines.append(f"Business / brief: {brief.brief[:1500]}")
    if brief.offer:
        lines.append(f"Offer or lead magnet: {brief.offer[:600]}")
    if brief.audience:
        lines.append(f"Audience: {brief.audience[:600]}")
    if brief.brand_voice:
        lines.append(f"Brand voice: {brief.brand_voice[:200]}")
    if brief.source_context:
        lines.append(f"Brand research (website / Facebook page):\n{brief.source_context[:3500]}")
    return "\n".join(lines)


STAGE_GUIDE = (
    "Stages: awareness = reach new people (tips, relatable problems, bold opinions, shareable);"
    " engagement = make followers comment, save and share (questions, polls, checklists, how-tos);"
    " conversion = move people to act on the offer (proof, results, objections answered, clear CTA)."
)


def _extract_json(raw: str) -> Optional[Any]:
    if not raw:
        return None
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except Exception:
        return None


def _clean(value: Any, limit: int) -> Optional[str]:
    if value is None:
        return None
    text = " ".join(str(value).split()).strip()
    return text[:limit] or None


def fallback_strategy(brief: CampaignBrief) -> dict[str, Any]:
    subject = brief.offer or brief.brief or brief.name
    pillars = [
        {"name": "Education", "description": f"Practical tips that show expertise in {subject[:80]}."},
        {"name": "Proof", "description": "Results, testimonials and before / after stories."},
        {"name": "Behind the scenes", "description": "The people and process behind the brand."},
        {"name": "Offer", "description": "Clear reasons to take the next step now."},
    ]
    summary = (
        "Build reach with useful, shareable posts first, invite comments and saves in the middle, "
        "and close with proof-led posts that point to the offer."
        if brief.goal == "leads"
        else "Lead with shareable, useful posts to reach new people, then use questions and "
        "carousels that earn saves and follows."
    )
    return {"summary": summary, "positioning": None, "pillars": pillars}


FALLBACK_IDEAS = {
    "awareness": [
        ("A common mistake people make with {subject}", "Most people get this wrong.", "Follow for more tips like this."),
        ("3 things nobody tells you about {subject}", "I wish I knew this sooner.", "Share this with a friend who needs it."),
        ("A myth about {subject}, busted", "Stop believing this.", "Follow so you do not miss the next one."),
    ],
    "engagement": [
        ("Quick checklist: {subject}", "Save this for later.", "Comment which step you are on."),
        ("This or that: two ways to approach {subject}", "Which one are you?", "Tell us in the comments."),
        ("Step-by-step guide to {subject}", "Here is the simple version.", "Save this and try it this week."),
    ],
    "conversion": [
        ("Why now is the right time for {subject}", "Here is what changes when you start.", "Tap the link to get started."),
        ("Your questions about {subject}, answered", "Still on the fence? Read this.", "Send us a message or use the link."),
        ("What you get with {subject}", "Everything included, nothing hidden.", "Claim yours through the link."),
    ],
}


def fallback_slot_ideas(
    slots: list[PlannedSlot], brief: CampaignBrief, pillars: list[dict[str, Any]]
) -> None:
    subject = (brief.offer or brief.brief or brief.name)[:80].rstrip(".")
    names = [p.get("name") for p in pillars if p.get("name")] or ["Education"]
    seen = {stage: 0 for stage in STAGES}
    for i, slot in enumerate(slots):
        if slot.topic:
            continue
        slot.pillar = slot.pillar or names[i % len(names)]
        options = FALLBACK_IDEAS.get(slot.stage, FALLBACK_IDEAS["awareness"])
        topic, hook, cta = options[seen.get(slot.stage, 0) % len(options)]
        seen[slot.stage] = seen.get(slot.stage, 0) + 1
        slot.topic = topic.format(subject=subject)
        slot.hook = slot.hook or hook
        slot.cta = slot.cta or cta


async def _generate_json(prompt: str, *, max_tokens: int, system: str) -> Optional[dict[str, Any]]:
    from app.services.openrouter_service import generate_content, has_usable_llm_key

    if not has_usable_llm_key():
        return None
    try:
        raw = await generate_content(
            prompt, max_tokens=max_tokens, temperature=0.8, system=system, timeout_seconds=90.0
        )
    except Exception as exc:
        logger.warning("Campaign planner LLM call failed: %s", exc)
        return None
    data = _extract_json(raw)
    return data if isinstance(data, dict) else None


def _slot_lines(slots: list[PlannedSlot]) -> str:
    return "\n".join(
        f"- id {s.index}: {s.local_label}, stage {s.stage}, format {s.format}" for s in slots
    )


def _apply_ideas(slots: list[PlannedSlot], items: Any) -> None:
    if not isinstance(items, list):
        return
    by_index = {s.index: s for s in slots}
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        slot = by_index.get(idx)
        if not slot:
            continue
        slot.pillar = _clean(item.get("pillar"), 160) or slot.pillar
        slot.topic = _clean(item.get("topic"), 400) or slot.topic
        slot.hook = _clean(item.get("hook"), 300) or slot.hook
        slot.cta = _clean(item.get("cta"), 300) or slot.cta


async def generate_strategy_and_ideas(
    brief: CampaignBrief, slots: list[PlannedSlot]
) -> dict[str, Any]:
    """Fill slots in place with pillar/topic/hook/cta and return the strategy dict."""
    system = (
        "You are a senior social media strategist for Facebook and Instagram. "
        "You plan campaigns that grow followers and convert them to leads. Return only JSON."
    )
    first = slots[:IDEA_BATCH_SIZE]
    prompt = f"""{_brief_block(brief)}

{STAGE_GUIDE}

Plan the campaign strategy, then give an idea for each scheduled post below.

Scheduled posts:
{_slot_lines(first)}

Rules:
- 3 to 5 content pillars that fit the business and goal.
- Each post idea must match its stage and format (a carousel idea needs several points to fill 5 slides).
- Hooks are the first line people read: short, specific, curiosity-driven. No hashtags, no emoji spam.
- CTAs match the stage (follow / comment / save / share for early stages, the offer for conversion).
- Never invent statistics, prices, or customer names.

Return JSON:
{{"summary": "2-3 sentence strategy", "positioning": "one sentence", "pillars": [{{"name": "...", "description": "..."}}],
 "slots": [{{"id": 1, "pillar": "...", "topic": "...", "hook": "...", "cta": "..."}}]}}"""
    data = await _generate_json(prompt, max_tokens=3500, system=system)

    strategy = fallback_strategy(brief)
    if data:
        pillars = []
        for item in data.get("pillars") or []:
            if isinstance(item, dict) and _clean(item.get("name"), 160):
                pillars.append(
                    {
                        "name": _clean(item.get("name"), 160),
                        "description": _clean(item.get("description"), 400) or "",
                    }
                )
        strategy = {
            "summary": _clean(data.get("summary"), 1200) or strategy["summary"],
            "positioning": _clean(data.get("positioning"), 400),
            "pillars": pillars[:5] or strategy["pillars"],
        }
        _apply_ideas(first, data.get("slots"))

    rest = slots[IDEA_BATCH_SIZE:]
    pillar_names = ", ".join(p["name"] for p in strategy["pillars"])
    for start in range(0, len(rest), IDEA_BATCH_SIZE):
        batch = rest[start : start + IDEA_BATCH_SIZE]
        await fill_slot_ideas(brief, batch, strategy, pillar_names=pillar_names, system=system)

    fallback_slot_ideas(slots, brief, strategy["pillars"])
    strategy["stage_mix"] = stage_mix_summary([s.stage for s in slots])
    return strategy


async def fill_slot_ideas(
    brief: CampaignBrief,
    slots: list[PlannedSlot],
    strategy: dict[str, Any],
    *,
    pillar_names: Optional[str] = None,
    system: Optional[str] = None,
    avoid_topics: Optional[list[str]] = None,
) -> None:
    if not slots:
        return
    pillar_names = pillar_names or ", ".join(
        p.get("name", "") for p in (strategy.get("pillars") or []) if isinstance(p, dict)
    )
    avoid = "\n".join(f"- {t}" for t in (avoid_topics or [])[:30] if t)
    prompt = f"""{_brief_block(brief)}

Strategy: {strategy.get('summary') or ''}
Content pillars: {pillar_names}
{STAGE_GUIDE}

Give a fresh idea for each scheduled post below.

Scheduled posts:
{_slot_lines(slots)}
{('Do not repeat these topics:' + chr(10) + avoid) if avoid else ''}

Rules: match each stage and format, short specific hooks, no invented statistics.
Return JSON: {{"slots": [{{"id": 1, "pillar": "...", "topic": "...", "hook": "...", "cta": "..."}}]}}"""
    data = await _generate_json(
        prompt,
        max_tokens=2500,
        system=system or "You are a senior social media strategist. Return only JSON.",
    )
    if data:
        _apply_ideas(slots, data.get("slots"))
    fallback_slot_ideas(slots, brief, strategy.get("pillars") or [])


# ---------------------------------------------------------------- post content


def fallback_post_content(
    *, format: str, topic: str, hook: str, cta: str
) -> dict[str, Any]:
    if format == "carousel":
        slides = [
            {"headline": hook or topic, "body": topic},
            {"headline": "Why it matters", "body": topic},
            {"headline": "What to do", "body": "Start with one small step today."},
            {"headline": "Keep it simple", "body": "Consistency beats perfection."},
            {"headline": "Your next step", "body": cta},
        ]
    elif format == "reel":
        slides = [{"headline": hook or topic, "body": topic}]
    else:
        slides = [{"headline": hook or topic, "body": topic}]
    caption = "\n\n".join(part for part in [hook, topic, cta] if part)
    return {"caption": caption, "hashtags": [], "slides": slides}


def _clean_hashtags(values: Any) -> list[str]:
    out: list[str] = []
    for raw in values if isinstance(values, list) else []:
        tag = re.sub(r"[^\w]", "", str(raw).lstrip("#"))
        if tag and tag.lower() not in {t.lower() for t in out}:
            out.append(tag)
    return out[:12]


async def generate_post_content(
    brief: CampaignBrief,
    *,
    stage: str,
    format: str,
    pillar: str,
    topic: str,
    hook: str,
    cta: str,
) -> dict[str, Any]:
    """Caption, hashtags and slide copy for one post (or reel brief)."""
    fallback = fallback_post_content(format=format, topic=topic, hook=hook, cta=cta)
    if format == "reel":
        slide_rule = (
            "Exactly 1 slide used as the short-video brief: headline is the spoken hook "
            "(at most 8 words), body is what the reel should show (at most 40 words)."
        )
        system = "You write high-performing Instagram Reels / Facebook Reels / YouTube Shorts. Return only JSON."
    elif format == "carousel":
        slide_rule = (
            f"Exactly {CAROUSEL_SLIDES} slides: slide 1 is the hook as a cover, slides 2-4 deliver one point each,"
            " the last slide is the call to action."
        )
        system = "You write high-performing Facebook and Instagram posts. Return only JSON."
    else:
        slide_rule = "Exactly 1 slide: the graphic's headline and a one-line supporting text."
        system = "You write high-performing Facebook and Instagram posts. Return only JSON."
    prompt = f"""{_brief_block(brief)}

Write one {format} post for the {stage} stage.
Pillar: {pillar}
Topic: {topic}
Hook: {hook}
Call to action: {cta}

{slide_rule}
- Slide headline: at most 8 words. Slide body: at most 25 words{" (40 for reels)" if format == "reel" else ""}.
- Caption: opens with the hook, {"40-90" if format == "reel" else "60-150"} words, short paragraphs, ends with the call to action. No hashtags in the caption.
- 5 to 10 relevant hashtags without the # sign.
- Never invent statistics, prices, or customer names.

Return JSON: {{"caption": "...", "hashtags": ["..."], "slides": [{{"headline": "...", "body": "..."}}]}}"""
    data = await _generate_json(
        prompt,
        max_tokens=1500,
        system=system,
    )
    if not data:
        return fallback
    slides = []
    for item in data.get("slides") or []:
        if isinstance(item, dict) and _clean(item.get("headline"), 120):
            slides.append(
                {"headline": _clean(item.get("headline"), 120), "body": _clean(item.get("body"), 300) or ""}
            )
    want = CAROUSEL_SLIDES if format == "carousel" else 1
    if len(slides) < (2 if format == "carousel" else 1):
        slides = fallback["slides"]
    caption = (str(data.get("caption") or "").strip() or fallback["caption"])[:2000]
    return {
        "caption": caption,
        "hashtags": _clean_hashtags(data.get("hashtags")),
        "slides": slides[: max(want, 2) if format == "carousel" else 1][:10],
    }
