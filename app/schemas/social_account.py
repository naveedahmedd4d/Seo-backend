from typing import Any, List, Optional

from pydantic import BaseModel


class SocialAccountResponse(BaseModel):
    id: int
    platform: str
    account_label: Optional[str] = None
    connected: bool = True
    metadata: dict[str, Any] = {}
    created_at: str
    updated_at: Optional[str] = None


class SocialAccountConnectResponse(BaseModel):
    authorization_url: str


class PinterestBoardItem(BaseModel):
    id: str
    name: str


class PinterestBoardsResponse(BaseModel):
    boards: List[PinterestBoardItem]
    default_board_id: Optional[str] = None


class PinterestBoardUpdateRequest(BaseModel):
    board_id: str


class PinterestSetupResponse(BaseModel):
    redirect_uri: str
    has_app_credentials: bool
    client_id: Optional[str] = None
    developer_portal_url: str = "https://developers.pinterest.com/apps/"


class PinterestAppCredentialsRequest(BaseModel):
    client_id: str
    client_secret: str


class PinterestConnectRequest(BaseModel):
    client_id: str
    client_secret: str


class OAuthSetupResponse(BaseModel):
    redirect_uri: str
    has_app_credentials: bool
    client_id: Optional[str] = None
    developer_portal_url: str
    # Facebook (and similar): where App ID/secret come from, and whether this user can edit them.
    credentials_source: Optional[str] = None  # environment | platform_shared | user
    credentials_editable: bool = False
    can_clear_credentials: bool = False
    # Instagram Unified Login: Facebook Login for Business configuration id.
    config_id: Optional[str] = None


class OAuthConnectRequest(BaseModel):
    client_id: str
    client_secret: str


class LinkedInConnectRequest(OAuthConnectRequest):
    """BYO LinkedIn app credentials.

    scope_mode:
      - member: Sign In + Share on LinkedIn (personal profile posts)
      - organization: Sign In + Community Management API (Company Page posts)
    Do not mix those LinkedIn products on one app — LinkedIn rejects combined scopes.
    """

    scope_mode: str = "member"


class FacebookConnectRequest(BaseModel):
    """Optional BYO Meta app credentials. Empty body uses platform-managed Meta app."""

    client_id: Optional[str] = None
    client_secret: Optional[str] = None


class YouTubeConnectRequest(BaseModel):
    """Optional BYO Google OAuth client. Empty body uses platform GOOGLE_CLIENT_*."""

    client_id: Optional[str] = None
    client_secret: Optional[str] = None


class InstagramConnectRequest(BaseModel):
    """BYO Meta App ID/secret + Facebook Login for Business config_id (Unified Login)."""

    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    config_id: Optional[str] = None


class MetaAdminSetupResponse(BaseModel):
    configured: bool
    client_id: Optional[str] = None
    redirect_uri: str
    credentials_source: Optional[str] = None
    editable: bool = True


class MastodonSetupResponse(OAuthSetupResponse):
    instance_url: Optional[str] = None
    developer_portal_url: str = "https://docs.joinmastodon.org/client/intro/"


class MastodonConnectRequest(OAuthConnectRequest):
    instance_url: str


class BlueskyConnectRequest(BaseModel):
    identifier: str
    app_password: str


class BlueskyConnectResponse(BaseModel):
    connected: bool = True
    account_label: Optional[str] = None


class ApiKeyConnectRequest(BaseModel):
    api_key: str
    # Optional Hashnode Publication ID when auto-discovery returns none.
    publication_id: Optional[str] = None


class ApiKeyConnectResponse(BaseModel):
    connected: bool = True
    account_label: Optional[str] = None


class BloggerBlogItem(BaseModel):
    id: str
    name: str


class BloggerBlogsResponse(BaseModel):
    blogs: List[BloggerBlogItem]
    default_blog_id: Optional[str] = None


class BloggerBlogUpdateRequest(BaseModel):
    blog_id: str


class TelegraphConnectRequest(BaseModel):
    short_name: str = "SeoAutomation"
    author_name: Optional[str] = None
    author_url: Optional[str] = None


class TumblrBlogItem(BaseModel):
    name: str
    title: Optional[str] = None
    url: Optional[str] = None


class TumblrBlogsResponse(BaseModel):
    blogs: List[TumblrBlogItem]
    default_blog_name: Optional[str] = None


class TumblrBlogUpdateRequest(BaseModel):
    blog_name: str


class WordPressComSiteItem(BaseModel):
    id: str
    name: str
    url: Optional[str] = None


class WordPressComSitesResponse(BaseModel):
    sites: List[WordPressComSiteItem]
    default_site_id: Optional[str] = None


class WordPressComSiteUpdateRequest(BaseModel):
    site_id: str


class RedditSubredditItem(BaseModel):
    name: str
    title: str


class RedditSubredditsResponse(BaseModel):
    subreddits: List[RedditSubredditItem]
    default_subreddit: Optional[str] = None


class RedditSubredditUpdateRequest(BaseModel):
    subreddit: str


class FacebookPageItem(BaseModel):
    id: str
    name: str


class FacebookPagesResponse(BaseModel):
    pages: List[FacebookPageItem]
    default_page_id: Optional[str] = None


class FacebookPageUpdateRequest(BaseModel):
    page_id: str


class InstagramAccountItem(BaseModel):
    id: str
    username: str


class InstagramAccountsResponse(BaseModel):
    accounts: List[InstagramAccountItem]
    default_instagram_id: Optional[str] = None


class InstagramAccountUpdateRequest(BaseModel):
    instagram_id: str


class SocialAccountTestPostRequest(BaseModel):
    """Optional destination overrides (page, board, blog, subreddit, …)."""

    platform_options: Optional[dict[str, Any]] = None


class SocialAccountTestPostResponse(BaseModel):
    platform: str
    success: bool
    external_id: Optional[str] = None
    external_url: Optional[str] = None
    error: Optional[str] = None


class LinkedInOrganizationItem(BaseModel):
    id: str
    name: str


class LinkedInOrganizationsResponse(BaseModel):
    organizations: List[LinkedInOrganizationItem]
    default_organization_id: Optional[str] = None
    post_as: str = "person"
    warning: Optional[str] = None
    # False when Community Management / w_organization_social is missing.
    can_post_as_organization: bool = False


class LinkedInOrganizationUpdateRequest(BaseModel):
    """Pass organization id, or 'person' to post as the personal profile."""

    organization_id: str


class LinkedInOrganizationAddRequest(BaseModel):
    """Add a Company Page by vanity slug (webkitsolutions) or numeric organization id."""

    vanity_name: Optional[str] = None
    organization_id: Optional[str] = None
