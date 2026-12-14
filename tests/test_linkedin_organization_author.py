"""LinkedIn Company Page author resolution helpers."""

from app.services.linkedin_service import (
    _ORG_PERMISSIONS_HINT,
    _parse_linkedin_company_input,
    _token_has_organization_post_scope,
    can_post_as_organization,
    linkedin_scopes_for_mode,
    organization_id_from_urn,
    organization_urn_from_id,
    resolve_linkedin_author_urn,
)


def test_linkedin_scopes_are_not_mixed():
    member = linkedin_scopes_for_mode('member')
    org = linkedin_scopes_for_mode('organization')
    assert 'w_member_social' in member
    assert 'w_organization_social' not in member
    assert 'w_organization_social' in org
    assert 'w_member_social' not in org


def test_organization_urn_helpers():
    assert organization_urn_from_id("5515715") == "urn:li:organization:5515715"
    assert organization_urn_from_id("urn:li:organization:5515715") == "urn:li:organization:5515715"
    assert organization_id_from_urn("urn:li:organization:5515715") == "5515715"


def test_parse_linkedin_company_input_slug_id_and_admin_url():
    assert _parse_linkedin_company_input("webkitsolutions") == ("webkitsolutions", None)
    assert _parse_linkedin_company_input("145495764") == (None, "145495764")
    assert _parse_linkedin_company_input(
        "https://www.linkedin.com/company/webkitsolutions"
    ) == ("webkitsolutions", None)
    assert _parse_linkedin_company_input(
        "https://www.linkedin.com/company/145495764/admin/dashboard/"
    ) == (None, "145495764")


def test_resolve_author_prefers_default_organization():
    metadata = {
        "person_urn": "urn:li:person:abc",
        "post_as": "organization",
        "default_organization_id": "5515715",
    }
    assert resolve_linkedin_author_urn(metadata) == "urn:li:organization:5515715"


def test_resolve_author_person_override():
    metadata = {
        "person_urn": "urn:li:person:abc",
        "post_as": "organization",
        "default_organization_id": "5515715",
    }
    assert (
        resolve_linkedin_author_urn(metadata, organization_id="person") == "urn:li:person:abc"
    )


def test_resolve_author_falls_back_to_person():
    metadata = {"person_urn": "urn:li:person:abc", "post_as": "person"}
    assert resolve_linkedin_author_urn(metadata) == "urn:li:person:abc"


def test_resolve_author_ignores_org_when_post_as_not_organization():
    """Non-empty default_org must not override personal unless post_as is organization."""
    metadata = {
        "person_urn": "urn:li:person:abc",
        "post_as": "both",
        "default_organization_id": "5515715",
    }
    assert resolve_linkedin_author_urn(metadata) == "urn:li:person:abc"


def test_linkedin_publish_targets_supports_both():
    from app.services.social_post_platform_publish import _linkedin_publish_targets

    assert _linkedin_publish_targets({}) == [None]
    assert _linkedin_publish_targets({"organization_id": "person"}) == ["person"]
    assert _linkedin_publish_targets(
        {"organization_ids": ["person", "145495764"]}
    ) == ["person", "145495764"]
    assert _linkedin_publish_targets(
        {"organization_id": "145495764", "organization_ids": ["person"]}
    ) == ["person", "145495764"]


def test_token_scope_true_when_w_organization_social_granted():
    assert (
        _token_has_organization_post_scope(
            {"granted_scope": "openid w_member_social w_organization_social"}
        )
        is True
    )


def test_token_scope_false_for_legacy_warning_without_granted_scope():
    assert (
        _token_has_organization_post_scope(
            {
                "granted_scope": None,
                "organizations_warning": "LinkedIn denied Page listing (needs Community Management API).",
            }
        )
        is False
    )
    assert (
        _token_has_organization_post_scope({"org_scopes_denied": True, "granted_scope": None})
        is False
    )


def test_can_post_as_organization_blocks_manual_only_pages():
    metadata = {
        "granted_scope": None,
        "organizations": [{"id": "145495764", "name": "Page 145495764", "manual": True}],
        "organizations_warning": _ORG_PERMISSIONS_HINT,
        "org_scopes_denied": True,
    }
    assert can_post_as_organization(metadata) is False


def test_can_post_as_organization_allows_acl_discovered_pages():
    metadata = {
        "granted_scope": "w_member_social w_organization_social rw_organization_admin",
        "organizations": [{"id": "145495764", "name": "Webkit Solutions"}],
        "organizations_warning": None,
        "org_scopes_denied": False,
    }
    assert can_post_as_organization(metadata) is True
