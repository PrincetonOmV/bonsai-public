import os
import logging
import os.path

from dotenv import load_dotenv

from server.logger import logger

load_dotenv()

SERVICE_DID = os.environ.get('SERVICE_DID')
HOSTNAME = os.environ.get('HOSTNAME')
FLASK_RUN_FROM_CLI = os.environ.get('FLASK_RUN_FROM_CLI')

# Add user credentials for personal feed mode
USER_HANDLE = os.environ.get('USER_HANDLE')
USER_PASSWORD = os.environ.get('USER_PASSWORD')

"""AI provider configuration

Supports both Azure OpenAI and standard OpenAI. If Azure variables are set,
the app will use Azure; otherwise, if OPENAI_API_KEY is set, it will use
standard OpenAI.
"""

# Standard OpenAI settings
OPENAI_API_KEY = os.environ.get('OPENAI_API_KEY')
OPENAI_BASE_URL = os.environ.get('OPENAI_BASE_URL')
OPENAI_MODEL = os.environ.get('OPENAI_MODEL', 'gpt-4o-mini')

# Azure OpenAI settings
AZURE_OPENAI_KEY = os.environ.get('AZURE_OPENAI_KEY')
AZURE_OPENAI_ENDPOINT = os.environ.get('AZURE_OPENAI_ENDPOINT')
AZURE_OPENAI_DEPLOYMENT = os.environ.get('AZURE_OPENAI_DEPLOYMENT')
OPENAI_API_VERSION = os.environ.get('OPENAI_API_VERSION', '2023-05-15')

# Provider flags
USE_AZURE = bool(AZURE_OPENAI_KEY and AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_DEPLOYMENT)
USE_OPENAI = bool(OPENAI_API_KEY)

# Check if AI features are available
AI_ENABLED = USE_AZURE or USE_OPENAI

# Unified model name for chat.completions calls
MODEL_NAME = AZURE_OPENAI_DEPLOYMENT if USE_AZURE else OPENAI_MODEL

# Model selection for different contexts
AZURE_OPENAI_DEPLOYMENT_MINI = os.environ.get('AZURE_OPENAI_DEPLOYMENT_MINI', 'gpt-4o-mini')
OPENAI_MODEL_MINI = os.environ.get('OPENAI_MODEL_MINI', 'gpt-4o-mini')

# Embedding model configuration (for cost-efficient content filtering)
EMBEDDING_MODEL = os.environ.get('EMBEDDING_MODEL', 'text-embedding-3-small')
EMBEDDING_DIMENSIONS = int(os.environ.get('EMBEDDING_DIMENSIONS', '1536'))

# Embedding similarity thresholds
EMBEDDING_PREFERENCE_THRESHOLD = float(os.environ.get('EMBEDDING_PREFERENCE_THRESHOLD', '0.2'))
EMBEDDING_EXCLUSION_THRESHOLD = float(os.environ.get('EMBEDDING_EXCLUSION_THRESHOLD', '0.5'))

# Max parallel LLM calls when ranking by relevance (batch_filter → should_include_post)
CURATOR_LLM_MAX_WORKERS = int(os.environ.get('CURATOR_LLM_MAX_WORKERS', '10'))

def get_model_for_context(context="manual", has_images=False):
    """
    Select the appropriate AI model based on context and content type.
    
    Args:
        context: "scheduled", "manual", "firehose", or "other"
        has_images: Whether the content includes images (requires vision model)
    
    Returns:
        str: Model name/deployment to use
    """
    # Always use full model for multimodal content (images require vision)
    if has_images:
        return AZURE_OPENAI_DEPLOYMENT if USE_AZURE else OPENAI_MODEL
    
    # For scheduled operations, use cost-efficient mini model
    if context == "scheduled":
        return AZURE_OPENAI_DEPLOYMENT_MINI if USE_AZURE else OPENAI_MODEL_MINI
    
    # For manual/real-time/firehose operations, use premium model for best quality
    # Firehose processing is critical and needs high accuracy
    return AZURE_OPENAI_DEPLOYMENT if USE_AZURE else OPENAI_MODEL

# Removed hardcoded CURATED_FEEDS - now using real database content from scraping
# CURATED_FEEDS = [] # Deleted - rely on DiscoveredContent database instead

from server.atproto_oauth import DEFAULT_SCOPE as _DEFAULT_OAUTH_SCOPE

# OAuth configuration
ALLOWED_ORIGIN = os.environ.get('ALLOWED_ORIGIN', 'http://localhost:3000')
OAUTH_CLIENT_ID = os.environ.get('OAUTH_CLIENT_ID', f'{ALLOWED_ORIGIN}/api/oauth/client-metadata.json')
OAUTH_REDIRECT_URI = os.environ.get('OAUTH_REDIRECT_URI', f'{ALLOWED_ORIGIN}/api/oauth/callback')
OAUTH_SCOPE = os.environ.get('OAUTH_SCOPE', _DEFAULT_OAUTH_SCOPE)
AUTH_MODE = os.environ.get('AUTH_MODE', 'both')  # "oauth", "app_password", or "both"

# Path to persistent OAuth client secret key (JWK). Auto-generated on first run if absent.
OAUTH_CLIENT_SECRET_JWK_PATH = os.environ.get(
    'OAUTH_CLIENT_SECRET_JWK_PATH',
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'oauth_client_secret.jwk.json'),
)

# Stream mode: "firehose", "user_feed", or "planned"
STREAM_MODE = os.environ.get('STREAM_MODE', 'firehose')

# Path to content profile for planned mode
CONTENT_PROFILE_PATH = os.environ.get('CONTENT_PROFILE_PATH')

if FLASK_RUN_FROM_CLI:
    logger.setLevel(logging.DEBUG)

if not HOSTNAME:
    raise RuntimeError('You should set "HOSTNAME" environment variable first.')

if not SERVICE_DID:
    SERVICE_DID = f'did:web:{HOSTNAME}'


FEED_URI = os.environ.get('FEED_URI')
if not FEED_URI:
    raise RuntimeError('Publish your feed first (run publish_feed.py) to obtain Feed URI. '
                       'Set this URI to "FEED_URI" environment variable.')


def _get_bool_env_var(value: str) -> bool:
    if value is None:
        return False

    normalized_value = value.strip().lower()
    if normalized_value in {'1', 'true', 't', 'yes', 'y'}:
        return True

    return False


IGNORE_ARCHIVED_POSTS = _get_bool_env_var(os.environ.get('IGNORE_ARCHIVED_POSTS'))
IGNORE_REPLY_POSTS = _get_bool_env_var(os.environ.get('IGNORE_REPLY_POSTS'))

# Email digest scheduler
ENABLE_EMAIL_DIGEST_SCHEDULER = _get_bool_env_var(os.environ.get('ENABLE_EMAIL_DIGEST_SCHEDULER', 'true'))
EMAIL_DIGEST_CHECK_INTERVAL = int(os.environ.get('EMAIL_DIGEST_CHECK_INTERVAL', '300'))
MAX_CONCURRENT_DIGESTS = int(os.environ.get('MAX_CONCURRENT_DIGESTS', '3'))
EMAIL_DIGEST_JITTER_MINUTES = int(os.environ.get('EMAIL_DIGEST_JITTER_MINUTES', '15'))

# Public site URL used in email links. Falls back to HOSTNAME.
SITE_URL = os.environ.get('SITE_URL') or (f'https://{HOSTNAME}' if HOSTNAME else 'https://getbonsai.org')
