import re

URL_CATEGORY_STORY = "story"
URL_CATEGORY_POST = "post"
URL_CATEGORY_UNKNOWN = "unknown"

INSTAGRAM_URL_CATEGORIES = [
    URL_CATEGORY_STORY,
    URL_CATEGORY_POST,
    URL_CATEGORY_UNKNOWN,
]

INSTAGRAM_URL_QUESTION = (
    "What is the category of this Instagram URL? "
    f"/stories/<username>/ and /stories/<username>/<id>/ are {URL_CATEGORY_STORY}. "
    "/p/<code>/, /<username>/p/<code>/, /reel/<code>/, /reels/<code>/, "
    f"/share/p/<code>/ and /share/reel/<code>/ are {URL_CATEGORY_POST}. "
    f"/stories/highlights/ and /reels/audio/ are {URL_CATEGORY_UNKNOWN}. "
    "Anything else, including profile pages, explore pages and non-Instagram URLs, "
    f"is {URL_CATEGORY_UNKNOWN}."
)

# SaveAPIError codes raised when a fetched profile clashes with stored users
PROFILE_ID_MISMATCH = "ID_MISMATCH"
PROFILE_DUPLICATE_ACCOUNT = "DUPLICATE_ACCOUNT"

# Story columns read by StoryListSerializer and StoryDetailSerializer
STORY_FIELDS = (
    "story_id",
    "user_id",
    "thumbnail",
    "blur_data_url",
    "media",
    "is_flagged",
    "created_at",
    "story_created_at",
)

# User columns left out by InstagramUserListSerializer
LIST_USER_DEFERRED = ("original_profile_picture_url", "raw_api_data", "view_count")

# User columns left out by InstagramUserDetailSerializer
DETAIL_USER_DEFERRED = ("raw_api_data", "view_count")

# Allowed hosts, segments, and patterns for Instagram post URL validation
ALLOWED_INSTAGRAM_HOSTS = frozenset(
    {
        "instagram.com",
        "www.instagram.com",
        "m.instagram.com",
        "instagr.am",
    },
)
RESERVED_INSTAGRAM_SEGMENTS = frozenset(
    {
        "p",
        "reel",
        "reels",
        "tv",
        "stories",
        "explore",
        "accounts",
        "direct",
        "share",
        "audio",
        "highlights",
    },
)
INSTAGRAM_USERNAME_RE = re.compile(
    r"\A(?!.*\.\.)[A-Za-z0-9_](?:[A-Za-z0-9._]{0,28}[A-Za-z0-9_])?\Z",
)
INSTAGRAM_SHORTCODE_ALPHABET = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)
MAX_STANDARD_SHORTCODE_LEN = 28

MAX_PG_INT = 2_147_483_647
MAX_POST_ID_LENGTH = 50
MAX_MEDIA_URL_LENGTH = 2500
MAX_RAW_MEDIA_ITEMS = 50
SUPPORTED_RAW_MEDIA_TYPES = ("image", "video", "carousel", "unknown")
