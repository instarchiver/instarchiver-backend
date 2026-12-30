# AGENTS.md

This file gives coding agents guidance for working with code in this repository.

## Project Overview

Instarchiver Backend is a Django 5.2 REST API service for archiving Instagram content. Built on the cookiecutter-django template, it uses PostgreSQL, Redis, and Celery for background processing.

## Writing Guidelines

Always use the `humanizer:humanizer` skill when writing or editing prose, including:

- Documentation (README, AGENTS.md, files under `docs/`)
- Docstrings and code comments
- Commit messages and pull request descriptions
- Changelogs, API descriptions (drf-spectacular `help_text`, `summary`, `description`), and user-facing messages

Write the text first, then run it through the humanizer before saving.

If the skill isn't installed, install it first with `/plugin marketplace add blader/humanizer` and then `/plugin install humanizer@humanizer`.

Don't wrap names in double backticks (``` ``text`` ```) in docstrings and comments. Write them plainly, e.g. "the message id" or /start.

## Coding Guidelines

Always use the `ponytail:ponytail` skill for coding work: writing, fixing, refactoring, reviewing, or designing code, and choosing dependencies.

## Documentation Lookup

Always use Context7 (the `context7` MCP server) to look up current docs for any library, framework, SDK, API, or CLI tool, including Django, DRF, Celery, drf-spectacular, Stripe, and the OpenAI SDK. Do this even when you think you already know the answer. Start with `resolve-library-id`, then `query-docs`. Prefer it over web search for library docs.

If the server isn't available, install it first with `claude mcp add --scope user context7 -- npx -y @upstash/context7-mcp`.

## Planning Guidelines

Write every plan in Indonesian, including plan mode, specs, task breakdowns, and the revised plan you show after the evil reviewer pass. Everything that goes into the repo stays in English: code, identifiers, docstrings, comments, commit messages, PR descriptions, and documentation files.

Every plan gets an evil reviewer pass before it is presented or executed. This covers plan mode, the `agent-skills:plan` / `agent-skills:planning-and-task-breakdown` skills, specs, and any multi-step implementation plan.

The evil reviewer is a fresh-context subagent run through the `agent-skills:doubt-driven-development` skill. Give it the plan and the relevant code, and tell it to attack the plan: wrong assumptions about the codebase, missing steps, migrations or data that could break, Celery/signal side effects, security holes, and simpler alternatives that were skipped.

The reviewer checks every library or API claim in the plan against Context7 (`resolve-library-id`, then `query-docs`) before accepting it. That covers Django, DRF, Celery, drf-spectacular, Stripe, the OpenAI SDK, and any external API the plan calls. Write this into the reviewer's prompt instead of relying on it to pick up this file. A claim that contradicts the docs is a finding, and so is one Context7 can't confirm. If Context7 isn't available, the reviewer says so in its report.

The reviewer also hunts for edge cases the plan doesn't handle, and each finding names the input or state that breaks it. A finding without a concrete failure scenario gets dropped. Check at least:

- empty, null, or malformed input, including external API responses with missing fields
- duplicates and races: two workers or requests on the same row, a webhook or Telegram update delivered twice, unique constraints
- Celery retries: whether the task is idempotent, what a failure halfway through leaves behind, and what happens when the task runs again
- existing production rows that don't fit the new schema or code path, and whether the migration can be reversed
- external failures: timeouts, rate limits, and 4xx/5xx responses from SaveAPI, the Core API, Telegram, Stripe, and OpenAI
- permissions: who can reach the new code path, and whether it can expose another user's data
- timezones, large tables, and pagination, where the plan touches them

After the review:

- Fix the plan for every valid finding.
- For findings you reject, say why in one line.
- Show the user the revised plan along with a short summary of what the reviewer found.

## Development Commands

All development is done through Docker using justfile commands or docker-compose directly.

### Running the Server

**Start all services:**
```bash
just up
# or
docker-compose -f docker-compose.local.yml up
```

**Build containers:**
```bash
just build
# or
docker-compose -f docker-compose.local.yml build
```

**Stop containers:**
```bash
just down
# or
docker-compose -f docker-compose.local.yml down
```

**View logs:**
```bash
just logs
# or for specific service
just logs django
```

**Remove containers and volumes:**
```bash
just prune
```

### Django Management Commands

**Run any manage.py command:**
```bash
just manage <command>
# Examples:
just manage migrate
just manage makemigrations
just manage createsuperuser
just manage shell
```

**Run custom Django command:**
```bash
just django <command>
# Example:
just django python manage.py showmigrations
```

### Testing

**Run all tests:**
```bash
just manage test
# or with pytest
just django pytest
```

**Run specific test file:**
```bash
just django pytest path/to/test_file.py
```

**Run with coverage:**
```bash
just django coverage run -m pytest
just django coverage html
```

**Test settings:** Tests use `config.settings.test` (configured in [pyproject.toml:4](pyproject.toml#L4))

### Code Quality

**Format code:**
```bash
just django ruff format
```

**Lint and auto-fix:**
```bash
just django ruff check --fix
```

**Type checking:**
```bash
just django mypy core
```

**Pre-commit hooks (run in container):**
```bash
just django pre-commit run --all-files
```

The project uses Ruff for linting/formatting with strict rules (see [pyproject.toml:56-138](pyproject.toml#L56-L138)), django-upgrade targeting Django 5.0, and djLint for template formatting.

## Architecture

### Settings Structure

Django settings are split by environment in `config/settings/`:
- `base.py` - Shared configuration
- `local.py` - Development settings
- `production.py` - Production settings
- `test.py` - Test settings
- `unfold_admin.py` - Admin UI configuration

Settings are selected via `DJANGO_SETTINGS_MODULE` environment variable (default: `config.settings.local`).

### App Structure

**Core Apps:**

- `core/` - Main application with users module and utilities
- `instagram/` - Instagram data models and archiving logic
- `authentication/` - Firebase authentication integration
- `settings/` - Database-backed configuration (singleton models)
- `api_logs/` - API request logging for external calls
- `payments/` - Stripe payment integration with its own models, views, serializers, tasks, and gateways; accessible at `/payments/`
- `telegram_bot/` - Telegram bot data and webhook. `TelegramUser` stores a bot user's Telegram profile and links 1:1 to a Django user, which gets created automatically on first save. The bot calls live on it too (`send_message()`, `send_chat_action()`). `send_message()` requires the id of the user's message, so every bot message is a reply. `utils.py` has `upsert_telegram_user()` and `call_telegram_api()`, which is the only code that makes HTTP calls to Telegram and masks the bot token in logs
- `archive_requests/` - Logs of POST /instagram/posts/ and POST /instagram/stories/ requests. `PostArchiveRequest` and `StoryArchiveRequest` share the abstract `ArchiveRequest` base. Each keeps one row per request that passed validation, with the payload, client IP, status, error and the archived post or story. Requests that fail validation (400) are not logged. The admin is read-only and sits under "API Monitoring"

**Configuration:**
- `config/` - Django project configuration (URLs, ASGI, WSGI, Celery)

### URL Routing

Main URL configuration in [config/urls.py](config/urls.py):
- Root (`/`) redirects to API docs
- `/admin/` - Django admin interface
- `/authentication/` - Firebase auth endpoints
- `/instagram/` - Instagram archiving endpoints. POST /instagram/posts/ validates the payload, checks the daily quota, saves a `PostArchiveRequest`, queues `process_post_archive_request` and replies 202 with the request id and status. The task saves the post later, so the response never includes it. The daily quota counts the user's pending and processing requests from the last 24 hours, plus the successful ones that saved a new post. POST /instagram/stories/ follows the same steps for one story sent by the browser extension as `{"raw": {...}}`, where `productType` must be `story`. It saves a `StoryArchiveRequest`, queues `process_story_archive_request` and has its own daily quota of 1000. Media URLs in the payload are not checked against Instagram hosts
- `/telegram/webhook/` - Telegram webhook. It checks the `X-Telegram-Bot-Api-Secret-Token` header, creates or updates the sender's `TelegramUser`, then passes the message to a command method on `TelegramWebhookView` (`handle_start()` for /start, `handle_unknown()` for anything else). To add a command, write a new method and add it to the dispatch dict in `_handle_update()`. Replies go through `_reply()`, which queues the `reply_to_message` Celery task. The webhook only handles private chats and skips duplicate `update_id`s.
- `/health/` - Health check endpoints
- `/docs/` - Swagger/OpenAPI documentation (drf-spectacular). Production builds static files into `static_docs/docs/` during the Docker build and serves them through WhiteNoise; local and test settings generate them dynamically
- `/schema/` - OpenAPI schema. Production serves the pre-rendered YAML or JSON from `static_docs/docs/` through `StaticSchemaView` with `?format=` and `Accept` negotiation

API routers in [config/api_router.py](config/api_router.py) use DRF's DefaultRouter (debug mode) or SimpleRouter (production).

### Models Architecture

**Two User Models:**
1. `core.users.models.User` - Django authentication user (extends AbstractUser)
2. `instagram.models.User` - Instagram profile data with UUID primary key

**Instagram Models** ([instagram/models/](instagram/models/)):

- `User` - Instagram user profiles with auto-update flags; tracks profile pictures, biography, follower counts, verification status; uses `simple_history` for change tracking
- `Story` / `Post` - Content models with AI features; both extend `InstagramModerationMixin` ([instagram/models/mixins.py](instagram/models/mixins.py)) which adds `is_flagged`, `moderation_result`, `moderated_at` fields
- `PostMedia` - Individual media items within a post
- `Credit` - Story credits/payments tracking

**Settings Models** ([settings/models.py](settings/models.py)):
- `OpenAISetting` - OpenAI API configuration
- `CoreAPISetting` - External Core API credentials
- `FirebaseAdminSetting` - Firebase service account JSON
- `StripeSetting` - Stripe payment credentials
- `TelegramSetting` - Telegram bot token and webhook secret. Register the webhook with the "Set Webhook" action on its admin page. Open the admin over HTTPS, because Telegram rejects plain HTTP webhook URLs.
- All use `SingletonModel` from `django-solo` for single-instance configuration

### External API Integration

**Core API Client** ([core/utils/core_api.py](core/utils/core_api.py)):
- Centralized API client for external Instagram data service
- Automatically logs all requests to `APIRequestLog` model
- Retrieves configuration from `CoreAPISetting` singleton
- All requests include timing, status, headers, and error tracking

**SaveAPI Client** ([core/utils/saveapi.py](core/utils/saveapi.py)):
- Stories, profiles and posts all come from SaveAPI. `fetch_post_detail()` calls `/v1/download` with a post URL and `full_meta=true`
- `fetch_user_stories()` calls `/v1/download` with the user's story URL. `fetch_user_profile()` calls `/v1/instagram/profile?username=`. Each request is logged to `APIRequestLog` with the `Authorization` header masked
- Configure it with `saveapi_url` and `saveapi_api_key` on `CoreAPISetting`
- Profiles can only be looked up by username. `User.update_profile_from_api()` raises `SaveAPIError` with code `ID_MISMATCH` when the returned id differs from the stored `instagram_id` (the username now belongs to another account), and `DUPLICATE_ACCOUNT` when the returned id or username is already on another row. Neither is retried. `credits` is dropped before the response is stored in `raw_api_data`
- HTTP errors are raised as `SaveAPIError` with `code`, `status_code`, `retryable` and `retry_after` (the Retry-After header in seconds, or None). `is_rate_limited` is True for a 429 or the `RATE_LIMITED` code. Story and profile tasks retry only when `is_retryable_error()` returns True, which covers timeouts, connection errors, 429/5xx and the `RATE_LIMITED` code
- When SaveAPI rate limits a story or profile task and sends Retry-After, the task queues itself again with `apply_async(countdown=retry_after)`, with no attempt limit. Without the header, or in eager mode, it uses the normal `task.retry()` backoff
- The module has no type hints. Argument and return types are written in the docstrings
- SaveAPI returns no story IDs or timestamps, so `Story.story_id` is the SHA-1 of the media URL path and `story_created_at` is the fetch time. Video stories have no thumbnail URL; the thumbnail is cut from a frame of the downloaded video

### Background Tasks

**Celery Configuration** ([config/celery_app.py](config/celery_app.py)):
- App name: `"core"`
- Auto-discovers tasks from all installed apps
- Uses Django settings with `CELERY_` prefix
- Uses `django_celery_beat.schedulers:DatabaseScheduler` — periodic tasks are managed in the database, not in code. Create/edit them via Django admin at `/admin/django_celery_beat/periodictask/`
- Every task runs on one worker. Redis message priorities are on, 0 is the highest, and tasks default to 5. `telegram_bot` tasks pass `priority=0` to `@shared_task` so bot replies skip ahead of the instagram backlog. New telegram tasks need it too, because a `task_routes` entry loses to the default priority

**Task Examples** ([instagram/tasks/](instagram/tasks/)):

- `update_profile_picture_from_url()` - Downloads and updates profile pictures using hash comparison to detect actual content changes; configured with retries (max 3, 60s delay)
- `story_generate_blur_data_url()` / `auto_generate_story_blur_data_urls()` - Blur placeholders for stories, built from the stored `thumbnail` file. Stories that only have a `thumbnail_url` are skipped
- `generate_story_embedding()` / `periodic_generate_story_embeddings()` - pgvector embeddings from thumbnail images
- `moderate_story_content()` / `periodic_moderate_story_content()` - OpenAI moderation API flagging
- `download_post_thumbnail_from_url()` / `periodic_download_post_thumbnails()` - Download a post's `thumbnail_url` into `thumbnail`. `thumbnail_url` is the first media item's URL, not `meta.thumbnail`, which is sometimes the video. When it is a video, the whole file is downloaded and one frame is stored as a JPEG. Instagram CDN URLs expire, so the periodic task only queues posts archived in the last 7 days. When process_post_archive_request saves a new post, `queue_post_pipeline()` queues it right away. Posts saved any other way wait for the next run. The task doesn't retry a failed download; the next periodic run queues it again, so schedule that task hourly
- `process_post_thumbnail()` / `periodic_process_post_thumbnails()` - Fill a post's `blur_data_url`, `width` and `height` from the stored `thumbnail` file once the download task has saved it. The size follows the EXIF orientation, and the blur is always a JPEG
- `generate_post_embedding()` / `periodic_generate_post_embeddings()` - pgvector embeddings of a post's stored `thumbnail` through OpenRouter. Each run queues the newest 500 posts at most, because every call is paid, and skips old thumbnails stored as video files
- `create_post_media()` / `periodic_create_post_media()` - Create one `PostMedia` row per item in `Post.raw_data["medias"]`, with the item's index as `reference`. Images get their URL as `thumbnail_url`; videos get none. Posts whose first media item has no URL are skipped. `save_post_from_saveapi()` already creates the rows for a new post in the same transaction as the post, so the periodic task only fills in older posts
- `download_post_media_from_url()` / `periodic_download_post_media()` - Download `PostMedia.media_url` into `media`, videos included. `width` and `height` are read from the downloaded file; when it can't be read, the SaveAPI values stay. Like the post thumbnail, only media of posts archived in the last 7 days are queued
- `generate_post_media_thumbnail()` / `periodic_generate_post_media_thumbnails()` - Fill `PostMedia.thumbnail` from the stored `media` file, so it works after the CDN URL expires. An image is its own thumbnail (both fields point at the same file); a video gets one JPEG frame. The file is tried as an image first, so a video saved as `.bin` is still handled. Each run queues the newest 500 rows of posts archived in the last 14 days, so a file that never yields a thumbnail is not read forever
- Post tasks only trigger work: each regular task in `instagram/tasks/post.py` is one call to a classmethod on `Post` or `PostMedia` (for example `Post.process_thumbnail_by_id()`), which holds the lookup and the result dict. The `NEEDS_*` filters live in `instagram/models/post.py`
- Each file in `instagram/tasks/` lists regular tasks first, then periodic (Celery Beat) tasks below a separator comment. Add new tasks to the matching section
- `process_post_archive_request()` ([archive_requests/tasks.py](archive_requests/tasks.py)) - Archives the post of a queued POST /instagram/posts/ request through `PostArchiveRequest.process()`. It only claims a `pending` row, so a duplicate message does nothing. A SaveAPI rate limit with Retry-After requeues it, other retryable errors retry up to 3 times, and every other error marks the row `failed` with an `error_code`. Eager mode never requeues or retries. Production workers run with `--pool=threads`, which ignores time limits, so a worker restart mid-task leaves the row in `processing`. When it saves a new post, it calls `queue_post_pipeline()` on commit. That queues one chain for the post (thumbnail download, processing, embedding) and one per `PostMedia` row (download, then thumbnail), so the post doesn't wait for the periodic tasks
- `process_story_archive_request()` ([archive_requests/tasks.py](archive_requests/tasks.py)) - Saves the story of a queued POST /instagram/stories/ request through `Story.archive_from_instagram_raw()`. The story id is the SHA-1 of the media URL path (the video URL for videos, the image URL for images), the same as SaveAPI stories. A story already stored under its Instagram pk, as /instagram/inject-data/ does, counts as archived. The task only claims a `pending` row. It calls no outside API, so it never retries and any error marks the row `failed`. The `post_save` signal on `Story` queues the file downloads

### AI Features

`Story` and `Post` both have AI-enrichment fields. Both get thumbnail embeddings from Celery tasks; only stories are moderated so far:

**Story pipeline:**

1. **embedding** (`VectorField`, 1536 dimensions, pgvector) — Vector embedding generated directly from the thumbnail image via OpenRouter. Generated by `generate_story_embedding()`.

**Similarity search** — `StorySimilarView` at `/instagram/stories/<id>/similar/` and `PostSimilarView` at `/instagram/posts/<id>/similar/` return ranked results using L2Distance. Requires the `pgvector` PostgreSQL extension.

OpenAI utilities live in [core/utils/openai.py](core/utils/openai.py): `get_openai_client()`, `generate_text_embedding()`, `moderate_image_content()`.

### Content Moderation

Stories and Posts use `InstagramModerationMixin` ([instagram/models/mixins.py](instagram/models/mixins.py)) which adds:

- `is_flagged` (BooleanField)
- `moderation_result` (JSONField — raw OpenAI moderation response)
- `moderated_at` (DateTimeField)

Moderation is triggered by the `moderate_story_content()` Celery task, which calls `moderate_image_content()` from `core/utils/openai.py` using OpenAI's `omni-moderation-latest` model. It requires `thumbnail` to be present. Posts have no moderation task yet.

### Signal Handlers

[instagram/signals/](instagram/signals/) contains `post_save` receivers that automatically download media files when objects are created with URL fields:

- `story.py` — downloads `thumbnail_url` → `thumbnail` and `media_url` → `media`
- `user.py` — downloads profile pictures

The download utility `download_file_from_url()` is in [core/utils/download.py](core/utils/download.py).

### Authentication

**Firebase Integration** ([authentication/firebase.py](authentication/firebase.py)):
- Loads service account JSON from `FirebaseAdminSetting` database model
- Dynamically reloads credentials when changed
- Handles app re-initialization for configuration updates

### Testing Strategy

**Coverage Configuration** ([pyproject.toml:11-14](pyproject.toml#L11-L14)):
- Includes: `core/**`, `settings/**`, `api_logs/**`
- Excludes: `*/migrations/*`, `*/tests/*`
- Uses `django_coverage_plugin`

**MyPy Configuration** ([pyproject.toml:16-35](pyproject.toml#L16-L35)):
- Uses `mypy_django_plugin` and `mypy_drf_plugin`
- Ignores errors in migrations
- Test settings: `config.settings.test`

**Test Fixtures** ([instagram/tests/factories.py](instagram/tests/factories.py)):

- Uses `factory_boy` (`DjangoModelFactory`) for test data — `UserFactory`, `StoryFactory`, `PostFactory`, `PostMediaFactory`
- Tests use a mix of `django.test.TestCase` and plain pytest; mocking is done with `unittest.mock`

### Docker Services

**Local development** (`docker-compose.local.yml`):
- Django app (port 8000)
- PostgreSQL database
- Redis cache
- Mailpit (email testing, port 8025)
- Celery worker + beat
- Flower (Celery monitoring, port 5555)

**Production** (`docker-compose.production.yml`):
- Optimized builds with Gunicorn
- No debug tools or Mailpit

## Important Patterns

### Database-Backed Configuration

Configuration values (API keys, URLs, Firebase credentials) are stored in database models, not environment variables. This allows runtime configuration changes without redeployment. Access via:

```python
from settings.models import CoreAPISetting, OpenAISetting, FirebaseAdminSetting

# Get singleton instance
settings = CoreAPISetting.get_solo()
api_url = settings.api_url
```

Production sets `SOLO_CACHE = "default"` (Redis) with `SOLO_CACHE_TIMEOUT = 60` in `config/settings/production.py` so Gunicorn and Celery workers share cached singletons. Local and test settings leave `SOLO_CACHE` as `None` because they use `LocMemCache`.

Django admin saves and `.save()` update the cache via `set_to_cache()`, and `.delete()` invalidates it via `clear_cache()`. One exception is `PaymentSettingAdmin`, which does not inherit `SingletonModelAdmin`, so admin bulk deletes run `queryset.delete()` and bypass `clear_cache()`.

Call `Model.clear_cache()` (for example `CoreAPISetting.clear_cache()`) after any operation that bypasses `.save()` or changes cached model state: direct SQL edits, `queryset.update()`, `queryset.delete()`, migrations that alter `SingletonModel` fields, or Django version upgrades. `IGNORE_EXCEPTIONS` in `django-redis` catches Redis connection, timeout, and response errors; pickle deserialization errors still propagate.

Never run `cache.clear()` in production. `CACHES["default"]` shares Redis DB 0 with the Celery broker, and `django-redis` runs `FLUSHDB`, which wipes queued Celery tasks and Telegram duplicate-update keys.

### API Request Logging

All external API calls automatically log to `APIRequestLog` via `core.utils.core_api.make_request()`. The log captures:
- Request method, URL, headers, params, body
- Response status, headers, body
- Duration in milliseconds
- Status (pending, success, error, timeout)

### Image Upload Patterns

Models use callable upload paths (e.g., `get_user_profile_picture_upload_location`) for organized media storage. The `instagram/misc.py` module defines these path generators.

### Auto-Update Flags

Instagram user models have boolean flags like `allow_auto_update_stories` and `allow_auto_update_profile` to control automated background updates.

## Environment Setup

**Local development requires:**
- Docker and Docker Compose
- Just command runner (optional, for convenience)

**Environment files:**
- `.envs/.local/.django` - Django configuration
- `.envs/.local/.postgres` - Database credentials

Docker Compose handles PostgreSQL, Redis, Celery, and all other services automatically.

**Production:**
- Configure environment variables or use `.envs/.production/`
- Set `DJANGO_DEBUG=False`, configure `ALLOWED_HOSTS`, `SECRET_KEY`, `SENTRY_DSN`

## API Documentation

With server running, access:
- **Swagger UI:** http://localhost:8000/docs/
- **OpenAPI Schema:** http://localhost:8000/schema/
- **Admin:** http://localhost:8000/admin/
