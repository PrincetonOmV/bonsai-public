"""
Per-feed email digest service.
"""

import os
import sys
import json
import uuid
import hashlib
import re
import unicodedata
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple, List, Dict, Any

from server.logger import logger
from server.database import (
    User, UserFeeds, UserFeed, EmailDigestPosts, EmailDigestSession,
    EmailFeedbackToken, db,
)
from server import config


FREQUENCY_TO_HOURS = {'daily': 24, 'weekly': 168}

_WORD_RE = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?", re.UNICODE)
_URL_RE = re.compile(r"https?://\S+|www\.\S+")
_HANDLE_RE = re.compile(r"[@#][\w.-]+")
_NON_ENGLISH_SCRIPT_RE = re.compile(
    r"[\u0370-\u03ff\u0400-\u052f\u0590-\u05ff\u0600-\u06ff"
    r"\u0900-\u097f\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]"
)
_ENGLISH_SIGNAL_WORDS = {
    'a', 'about', 'after', 'again', 'all', 'also', 'am', 'an', 'and', 'any',
    'are', 'as', 'at', 'back', 'be', 'because', 'been', 'before', 'being',
    'best', 'better', 'big', 'build', 'but', 'by', 'can', 'code', 'could',
    'data', 'day', 'design', 'did', 'do', 'does', 'doing', 'first', 'for',
    'from', 'get', 'go', 'going', 'good', 'great', 'had', 'has', 'have',
    'he', 'her', 'here', 'him', 'his', 'how', 'i', 'if', 'in', 'into', 'is',
    'it', "it's", 'its', 'just', 'know', 'launch', 'like', 'made', 'make',
    'many', 'me', 'model', 'more', 'most', 'my', 'new', 'news', 'no', 'not',
    'now', 'of', 'on', 'one', 'only', 'or', 'our', 'out', 'people', 'post',
    'read', 'really', 'right', 'see', 'she', 'should', 'so', 'some', 'than',
    'that', "that's", 'the', 'their', 'them', 'then', 'there', 'these',
    'they', 'thing', 'think', 'this', 'time', 'to', 'today', 'up', 'update',
    'use', 'using', 'very', 'want', 'was', 'way', 'we', 'well', 'were',
    'what', 'when', 'where', 'which', 'who', 'why', 'will', 'with', 'work',
    'world', 'would', 'you', 'your',
}
_NON_ENGLISH_LATIN_SIGNAL_WORDS = {
    # Spanish
    'al', 'algo', 'como', 'con', 'cuando', 'de', 'del', 'desde', 'donde',
    'el', 'ella', 'ellos', 'en', 'es', 'ese', 'eso', 'esta', 'estan',
    'estar', 'este', 'esto', 'estos', 'fue', 'gran', 'gusta', 'hacer',
    'adios', 'buenos', 'dias', 'gracias', 'hasta', 'hay', 'hola', 'hoy',
    'la', 'las', 'le', 'les', 'lo', 'los', 'mas', 'mi', 'mis', 'mucho',
    'muy', 'para', 'pero', 'por', 'porque',
    'proyecto', 'que', 'quien', 'quiero', 'se', 'ser', 'si', 'sobre',
    'son', 'su', 'sus', 'tambien', 'te', 'tiene', 'todo', 'todos', 'tu',
    'un', 'una', 'unas', 'unos', 'y', 'ya', 'yo',
    # French
    'au', 'aujourd', 'aux', 'avec', 'bonjour', 'ce', 'ceci', 'ces', 'cet', 'cette', 'dans',
    'des', 'du', 'elle', 'elles', 'est', 'et', 'etre', 'ils', 'je',
    'le', 'les', 'leur', 'leurs', 'mais', 'monde', 'nous', 'ou', 'pas',
    'hui', 'merci', 'pense', 'plus', 'pour', 'projet', 'que', 'qui',
    'sa', 'salut', 'se', 'ses', 'son', 'sont', 'sur', 'tout', 'tous',
    'tres', 'une', 'vous',
    # Portuguese
    'agora', 'ainda', 'ao', 'aos', 'as', 'com', 'como', 'da', 'das',
    'de', 'do', 'dos', 'e', 'ela', 'eles', 'em', 'era', 'esse', 'esta',
    'este', 'eu', 'foi', 'hoje', 'isso', 'mais', 'muito', 'na', 'nas',
    'no', 'nos', 'o', 'os', 'ou', 'para', 'pela', 'pelo', 'por',
    'obrigada', 'obrigado', 'ola', 'porque', 'quando', 'que', 'sao',
    'se', 'sem', 'ser', 'sobre', 'tambem', 'tem', 'uma', 'voce',
    # German
    'aber', 'als', 'auch', 'auf', 'aus', 'bei', 'bitte', 'danke', 'das', 'dem', 'den',
    'der', 'des', 'deutsch', 'die', 'dies', 'diese', 'dieser', 'ein',
    'eine', 'einem', 'einen', 'einer', 'es', 'fur', 'haben', 'hat',
    'guten', 'hallo', 'heute', 'ich', 'im', 'in', 'ist', 'mit', 'nicht', 'sich', 'sie',
    'sind', 'tag', 'uber', 'und', 'von', 'war', 'wie', 'wir', 'zu', 'zum',
}


def normalize_frequency(value: Optional[str]) -> str:
    if not value:
        return 'weekly'
    v = value.strip().lower()
    if v in ('day', 'daily', '1d'):
        return 'daily'
    if v in ('week', 'weekly', '7d', '1w'):
        return 'weekly'
    return 'weekly'


def get_time_window_hours(frequency: Optional[str]) -> int:
    return FREQUENCY_TO_HOURS.get(normalize_frequency(frequency), 168)


def _stable_jitter(jitter_key: Optional[str]) -> timedelta:
    try:
        max_minutes = max(0, int(getattr(config, 'EMAIL_DIGEST_JITTER_MINUTES', 0) or 0))
    except Exception:
        max_minutes = 0
    if not jitter_key or max_minutes <= 0:
        return timedelta(0)
    digest = hashlib.sha256(jitter_key.encode('utf-8')).hexdigest()
    return timedelta(minutes=int(digest[:8], 16) % (max_minutes + 1))


def compute_next_send(base_time: datetime, frequency: Optional[str], delivery_time: str = '09:00',
                      tz_name: str = 'UTC', jitter_key: Optional[str] = None) -> datetime:
    """
    Compute next send so that digests arrive at the user's preferred wall-clock time.
    """
    import pytz
    try:
        tz = pytz.timezone(tz_name or 'UTC')
    except Exception:
        tz = pytz.UTC
    if base_time.tzinfo is None:
        base_time = base_time.replace(tzinfo=timezone.utc)
    local = base_time.astimezone(tz)
    try:
        hh, mm = [int(x) for x in (delivery_time or '09:00').split(':')[:2]]
    except Exception:
        hh, mm = 9, 0
    freq = normalize_frequency(frequency)
    jitter = _stable_jitter(jitter_key)
    if freq == 'daily':
        candidate = local.replace(hour=hh, minute=mm, second=0, microsecond=0) + jitter
        if candidate <= local:
            candidate += timedelta(days=1)
    else:
        candidate = local.replace(hour=hh, minute=mm, second=0, microsecond=0) + timedelta(days=7) + jitter
        # ensure strictly in future
        while candidate <= local:
            candidate += timedelta(days=7)
    return candidate.astimezone(timezone.utc)


def _load_email_digest_env() -> str:
    email_digest_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '..', 'email-digest'
    )
    email_digest_path = os.path.abspath(email_digest_path)
    if email_digest_path not in sys.path:
        sys.path.insert(0, email_digest_path)

    env_file = os.path.join(email_digest_path, '.env')
    if os.path.exists(env_file):
        try:
            from dotenv import load_dotenv
            load_dotenv(env_file, override=False)
        except Exception:
            pass
    return email_digest_path


def _get_period_bounds(window_hours: int) -> Tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    return now - timedelta(hours=window_hours), now


def _post_within_window(post, cutoff):
    created_at = post.get('created_at') or post.get('indexed_at')
    if not created_at:
        return True
    try:
        if isinstance(created_at, str):
            from dateutil import parser as dt_parser
            dt = dt_parser.parse(created_at)
        elif hasattr(created_at, 'timestamp'):
            dt = created_at
        else:
            return True
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt >= cutoff
    except Exception:
        return True


def _normalize_lang_code(value) -> Optional[str]:
    if not value:
        return None
    code = str(value).strip().lower().replace('_', '-')
    if not code:
        return None
    return code.split('-')[0]


def _declared_languages(post: Dict[str, Any]) -> set:
    values = []
    for key in ('langs', 'languages', 'lang', 'language'):
        raw = post.get(key)
        if not raw:
            continue
        if isinstance(raw, str):
            values.extend(part.strip() for part in raw.split(','))
        elif isinstance(raw, (list, tuple, set)):
            values.extend(raw)

    record = post.get('record')
    if isinstance(record, dict):
        raw = record.get('langs') or record.get('lang') or record.get('language')
        if isinstance(raw, str):
            values.extend(part.strip() for part in raw.split(','))
        elif isinstance(raw, (list, tuple, set)):
            values.extend(raw)

    return {code for code in (_normalize_lang_code(value) for value in values) if code}


def _strip_accents(value: str) -> str:
    normalized = unicodedata.normalize('NFKD', value)
    return ''.join(ch for ch in normalized if not unicodedata.combining(ch))


def _looks_english_text(text: str) -> bool:
    if not text:
        return True

    cleaned = _HANDLE_RE.sub(' ', _URL_RE.sub(' ', text)).strip()
    if not cleaned:
        return True
    if _NON_ENGLISH_SCRIPT_RE.search(cleaned):
        return False

    alpha_chars = [ch for ch in cleaned if ch.isalpha()]
    if not alpha_chars:
        return True
    non_ascii_alpha = sum(1 for ch in alpha_chars if ord(ch) > 127)
    if non_ascii_alpha / max(1, len(alpha_chars)) > 0.12:
        return False

    words = [_strip_accents(word) for word in _WORD_RE.findall(cleaned.lower())]
    words = [word for word in words if word]
    if not words:
        return True

    non_english_signal_count = sum(1 for word in words if word in _NON_ENGLISH_LATIN_SIGNAL_WORDS)
    english_signal_count = sum(1 for word in words if word in _ENGLISH_SIGNAL_WORDS)

    if non_english_signal_count >= 2 and non_english_signal_count > english_signal_count:
        return False

    if len(words) < 4:
        return english_signal_count > 0 and non_english_signal_count == 0

    return english_signal_count >= 1 and (english_signal_count / len(words)) >= 0.05


def _is_english_post(post: Dict[str, Any]) -> bool:
    """Return True when a post is good for the English-only digest."""
    declared = _declared_languages(post)
    if declared and 'en' not in declared:
        return False
    return _looks_english_text(post.get('text') or '')


def _filter_english_posts(posts: List[Dict[str, Any]], stage: str, feed_id: str) -> List[Dict[str, Any]]:
    english_posts = [post for post in posts if _is_english_post(post)]
    dropped = len(posts) - len(english_posts)
    if dropped:
        logger.info(f"[DIGEST] Dropped {dropped} non-English posts at {stage} for feed {feed_id}")
    return english_posts


def collect_posts_for_digest(user_did: str, feed_id: str) -> int:
    """Push posts from the latest feed generation into the rolling window."""
    try:
        user = User.get(User.did == user_did)
        try:
            feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
        except UserFeeds.DoesNotExist:
            return 0

        try:
            user_feed = UserFeed.get((UserFeed.user == user) & (UserFeed.name == feed_id))
            feed_data = user_feed.get_posts()
        except UserFeed.DoesNotExist:
            return 0

        posts = feed_data.get('posts', []) if isinstance(feed_data, dict) else (feed_data or [])
        if not posts:
            return 0

        freq = normalize_frequency(feed.digest_frequency)
        retention_hours = 48 if freq == 'daily' else 192
        cutoff = datetime.now(timezone.utc) - timedelta(hours=retention_hours)
        posts = [p for p in posts if _post_within_window(p, cutoff)]
        posts = _filter_english_posts(posts, 'collection', feed_id)
        if not posts:
            return 0

        added = EmailDigestPosts.add_posts(user, feed_id, posts)
        EmailDigestPosts.prune_old_posts(max_age_hours=192)
        logger.info(f"[DIGEST] Collected {added} new posts for feed={feed_id} user={user_did[:8]}")
        return added
    except User.DoesNotExist:
        return 0
    except Exception as e:
        logger.error(f"[DIGEST] collect_posts_for_digest error: {e}")
        return 0


def refresh_digest_engagement(user_did: str, feed_id: str, batch_size: int = 500) -> int:
    """Refresh engagement stats on stored digest posts through the feed's platform adapter."""
    try:
        user = User.get(User.did == user_did)
        try:
            feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
        except UserFeeds.DoesNotExist:
            return 0

        post_uris = EmailDigestPosts.get_post_uris_for_feed(user, feed_id, limit=batch_size)
        if not post_uris:
            return 0

        from server.platform_adapters import get_adapter
        adapter = get_adapter(getattr(feed, 'platform', 'bluesky') or 'bluesky', user=user)
        engagement_map = adapter.fetch_posts_engagement_batch(post_uris)

        updated = 0
        for uri, data in engagement_map.items():
            total = data.get('likes', 0) + data.get('reposts', 0) + data.get('replies', 0)
            if total > 0 or data.get('author', {}).get('handle'):
                if EmailDigestPosts.update_post_engagement(uri, data):
                    updated += 1
        logger.info(f"[DIGEST] Refreshed engagement for {updated}/{len(post_uris)} posts")
        return updated
    except User.DoesNotExist:
        return 0
    except Exception as e:
        logger.error(f"[DIGEST] refresh_digest_engagement error: {e}")
        return 0


def _generate_feed_summary(posts) -> Optional[str]:
    """2-sentence English summary of the digest."""
    if not posts or len(posts) < 2:
        return None
    try:
        import openai
    except Exception:
        return None
    try:
        snippets = [(p.get('text') or '')[:120].strip() for p in posts[:15]]
        snippets = [s for s in snippets if s]
        if not snippets:
            return None
        joined = '\n'.join(f'- {s}' for s in snippets)

        if getattr(config, 'USE_AZURE', False):
            client = openai.AzureOpenAI(
                api_key=config.AZURE_OPENAI_KEY,
                api_version=config.OPENAI_API_VERSION,
                azure_endpoint=config.AZURE_OPENAI_ENDPOINT,
            )
            model = config.AZURE_OPENAI_DEPLOYMENT
        elif getattr(config, 'USE_OPENAI', False):
            client = openai.OpenAI(api_key=config.OPENAI_API_KEY)
            model = config.OPENAI_MODEL
        else:
            return None

        system = (
            "Summarize a social media digest in exactly 2 sentences, max 30 words total. "
            "Start with 'Your digest today includes'. List themes and topics only — no names, "
            "no quotes, no filler. Write in English."
        )
        for attempt in range(3):
            try:
                resp = client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": f"Posts:\n{joined}"},
                    ],
                    max_tokens=120,
                    temperature=0.3,
                )
                s = (resp.choices[0].message.content or '').strip().strip('"\'')
                return s[:247] + '...' if len(s) > 250 else s
            except Exception as api_err:
                import time as _t
                if '429' in str(api_err) and attempt < 2:
                    _t.sleep((attempt + 1) * 5)
                    continue
                raise
    except Exception as e:
        logger.warning(f"Could not generate feed summary: {e}")
        return None


def _categorize_posts(posts: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Group ranked posts by their primary category for digest readability. Categories are inferred from post metadata produced upstream """
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for post in posts:
        category_raw = (post.get('_category') or '').strip() or 'General'
        primary = category_raw.split(',')[0].strip() or 'General'
        buckets.setdefault(primary, []).append(post)
    return dict(sorted(buckets.items(), key=lambda item: -len(item[1])))


def send_feed_live_email(user_did: str, feed_id: str) -> bool:
    """'Your feed is live' email sent the first time a feed generates."""
    try:
        user = User.get(User.did == user_did)
        feed = UserFeeds.get_or_none((UserFeeds.id == feed_id) & (UserFeeds.user == user))
        if not feed:
            return False
        if not feed.digest_subscribed or not user.email:
            return False
        if feed.feed_live_email_sent:
            return False

        _load_email_digest_env()
        from resend_sender import ResendSender
        import pytz

        tz_name = user.timezone or 'UTC'
        freq = normalize_frequency(feed.digest_frequency)
        next_send = feed.digest_next_send
        next_send_str = ''
        if next_send:
            try:
                tz = pytz.timezone(tz_name)
                ns = next_send if next_send.tzinfo else pytz.utc.localize(next_send)
                local = ns.astimezone(tz)
                next_send_str = local.strftime(f'%B %d, %Y at %I:%M %p {local.strftime("%Z")}')
            except Exception:
                next_send_str = next_send.strftime('%B %d, %Y at %I:%M %p UTC')

        site = config.SITE_URL.rstrip('/')
        feed_link = f"{site}/manage-feed?feed={feed_id}"
        html = f"""
<div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:600px;margin:0 auto;padding:40px 20px;">
  <h1 style="color:#1a1a1a;font-size:24px;margin-bottom:16px;">Your feed is live!</h1>
  <p style="color:#4a4a4a;font-size:16px;line-height:1.6;">Your feed <strong>{feed.name}</strong> is now active.</p>
  <p style="color:#4a4a4a;font-size:16px;line-height:1.6;">Your first {freq} digest will arrive {('on ' + next_send_str) if next_send_str else 'soon'}.</p>
  <p style="margin-top:24px;"><a href="{feed_link}" style="display:inline-block;background-color:#2563eb;color:#fff;padding:12px 24px;border-radius:8px;text-decoration:none;font-size:16px;font-weight:500;">Configure Your Feed</a></p>
  <p style="color:#888;font-size:14px;margin-top:32px;">You can manage your feed and subscription settings anytime from the Bonsai app.</p>
</div>
"""
        sender = ResendSender()
        ok = sender.send_email(f'Your feed "{feed.name}" is now active', html, [user.email])
        if ok:
            with db.atomic():
                feed_record = UserFeeds.get(UserFeeds.id == feed_id)
                feed_record.feed_live_email_sent = True
                feed_record.save()
            logger.info(f"[FEED-LIVE] Sent to {user.email} for feed {feed.name}")
        return ok
    except Exception as e:
        logger.error(f"[FEED-LIVE] Error: {e}")
        return False


def _dedupe_against_recent(user, feed_id, posts) -> List[Dict[str, Any]]:
    """Remove posts that appeared in this feed's recent digests."""
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=30)
        prev = EmailDigestSession.select().where(
            (EmailDigestSession.user == user) &
            (EmailDigestSession.feed_id == feed_id) &
            (EmailDigestSession.sent_at >= cutoff)
        )
        seen = set()
        for s in prev:
            try:
                raw = s.posts_json
                data = json.loads(raw) if isinstance(raw, str) else raw
                # data may be either a flat list or a categorized dict
                items = data if isinstance(data, list) else (data.get('posts', []) if isinstance(data, dict) else [])
                for p in items:
                    if isinstance(p, dict) and p.get('uri'):
                        seen.add(p['uri'])
            except Exception:
                continue
        if seen:
            return [p for p in posts if p.get('uri') not in seen]
    except Exception as e:
        logger.warning(f"Dedup error (non-fatal): {e}")
    return posts


_KNOWN_CATEGORIES = {
    'tech', 'ai', 'science', 'research', 'space', 'climate',
    'art', 'music', 'film', 'design', 'photography',
    'politics', 'news', 'law', 'activism', 'social justice',
    'humor', 'comedy', 'culture', 'media',
    'sports', 'nature', 'health', 'fitness',
    'pets', 'animals', 'travel',
    'gaming', 'books', 'education', 'history', 'philosophy',
    'finance', 'career', 'food', 'diy', 'lifestyle',
    'community', 'parenting', 'relationships',
}


def _apply_feedback_exclusions(posts: List[Dict[str, Any]], prefs: dict, feed_id: str) -> List[Dict[str, Any]]:
    """Filter posts using email-feedback exclusions before ranking.

    Handles two exclusion types written by the feedback endpoint:
    - Category: content contains '[CategoryName]' → exclude post if ANY category matches
    - Author:   content starts with 'posts from @handle' → exclude posts by that handle
    """
    exclusions = [e for e in (prefs or {}).get('exclusions', []) if e.get('enabled', True) and e.get('_source') == 'in_email_feedback']
    if not exclusions:
        return posts

    excluded_cats: set = set()
    excluded_authors: set = set()

    for excl in exclusions:
        content = (excl.get('content') or '').lower()
        # Extract bracketed category tags written by the feedback endpoint: "less [Tech]: ..."
        for m in re.findall(r'\[([^\]]+)\]', content):
            if m.lower() in _KNOWN_CATEGORIES:
                excluded_cats.add(m.lower())
        # Extract author exclusions: "posts from @handle"
        author_match = re.search(r'posts from @(\S+)', content)
        if author_match:
            excluded_authors.add(author_match.group(1).lower().lstrip('@'))

    if not excluded_cats and not excluded_authors:
        return posts

    filtered = []
    for post in posts:
        handle = (post.get('author') or {}).get('handle', '').lower().lstrip('@')
        if handle and handle in excluded_authors:
            continue
        cats = [c.strip().lower() for c in (post.get('_category') or '').split(',') if c.strip()]
        if cats and any(c in excluded_cats for c in cats):
            continue
        filtered.append(post)

    removed = len(posts) - len(filtered)
    if removed:
        logger.info(f"[DIGEST] Feedback exclusions removed {removed} posts for feed {feed_id} (cats={excluded_cats}, authors={excluded_authors})")
    return filtered


def send_scheduled_digest_for_feed(user_did: str, feed_id: str) -> bool:
    """Main per-feed digest pipeline."""
    try:
        _load_email_digest_env()
        from resend_sender import ResendSender
        from feed_ranker import rank_posts_for_email

        user = User.get(User.did == user_did)
        feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
        if not feed.digest_subscribed or not user.email:
            logger.info(f"[DIGEST] Skip: feed {feed_id} not subscribed or no email")
            return False

        window_hours = get_time_window_hours(feed.digest_frequency)
        posts = EmailDigestPosts.get_posts_for_window(user, feed_id, window_hours, filter_by_created_at=True)
        if not posts:
            try:
                user_feed = UserFeed.get((UserFeed.user == user) & (UserFeed.name == feed_id))
                feed_data = user_feed.get_posts()
                current_posts = feed_data.get('posts', []) if isinstance(feed_data, dict) else (feed_data or [])
                cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
                posts = [p for p in current_posts if _post_within_window(p, cutoff)]
                posts = _filter_english_posts(posts, 'fallback', feed_id)
                if posts:
                    EmailDigestPosts.add_posts(user, feed_id, posts)
            except UserFeed.DoesNotExist:
                posts = []
        if not posts:
            logger.info(f"[DIGEST] No posts in window for feed {feed_id}")
            return False

        # Filter out replies
        posts = [p for p in posts if not (p.get('reply_parent') or p.get('reply_root'))]
        if not posts:
            return False

        # Refresh engagement + author/media via platform adapter
        from server.platform_adapters import get_adapter
        adapter = get_adapter(getattr(feed, 'platform', 'bluesky') or 'bluesky', user=user)

        formatted = [adapter.format_post_for_email(p) for p in posts]
        formatted = _filter_english_posts(formatted, 'send', feed_id)
        if not formatted:
            logger.info(f"[DIGEST] No English posts in window for feed {feed_id}")
            return False

        post_uris = [p.get('uri') for p in formatted if p.get('uri')]
        if post_uris:
            try:
                engagement_map = adapter.fetch_posts_engagement_batch(post_uris)
                for p in formatted:
                    uri = p.get('uri', '')
                    if uri in engagement_map:
                        fresh = engagement_map[uri]
                        p['stats'] = {
                            'likes': fresh.get('likes', p.get('stats', {}).get('likes', 0)),
                            'reposts': fresh.get('reposts', p.get('stats', {}).get('reposts', 0)),
                            'replies': fresh.get('replies', p.get('stats', {}).get('replies', 0)),
                        }
                        p['like_count'] = p['stats']['likes']
                        p['repost_count'] = p['stats']['reposts']
                        p['reply_count'] = p['stats']['replies']
                        if fresh.get('author'):
                            p.setdefault('author', {}).update({k: v for k, v in fresh['author'].items() if v})
                        for key in ('images', 'videos', 'gifs', 'embed', 'repost'):
                            if fresh.get(key):
                                p[key] = fresh[key]
                adapter.hydrate_follower_counts(formatted)
            except Exception as e:
                logger.warning(f"Engagement refresh failed: {e}")

        # Dedup against last 30 days of digests to avoid repeats
        formatted = _dedupe_against_recent(user, feed_id, formatted)
        if not formatted:
            logger.info(f"[DIGEST] All posts already sent previously for feed {feed_id}")
            return False

        # Apply email-feedback exclusions before ranking:
        # category-based (any match) and author-based
        prefs = feed.get_preferences()
        formatted = _apply_feedback_exclusions(formatted, prefs, feed_id)

        # Ranking weights from combined preferences
        ranking_weights = None
        if prefs:
            r = prefs.get('relevance_weight')
            p_ = prefs.get('popularity_weight')
            c = prefs.get('recency_weight')
            if r is not None and p_ is not None and c is not None:
                ranking_weights = {'relevance': r, 'popularity': p_, 'recency': c}

        post_count = int(feed.digest_post_count or 15)
        ranked = rank_posts_for_email(
            formatted,
            ranking_weights=ranking_weights,
            limit=post_count,
            time_period_days=None,
            user_preferences=prefs,
        )
        if not ranked:
            return False

        grouped = _categorize_posts(ranked)

        # Summary + render
        summary = _generate_feed_summary(ranked)

        sender = ResendSender()
        period_start, period_end = _get_period_bounds(window_hours)
        freq_label = {'daily': 'Daily', 'weekly': 'Weekly'}[normalize_frequency(feed.digest_frequency)]
        subject = f'Your {freq_label} Feed Digest — {feed.name}'

        ok = sender.send_digest_email(
            ranked,
            feed.name or "Your Feed",
            recipient_emails=[user.email],
            user_did=user.did,
            api_base_url=config.SITE_URL,
            all_weekly_posts=ranked,
            feed_id=feed.id,
            feed_name=feed.name,
            period_start=period_start,
            period_end=period_end,
            subject=subject,
            feed_summary=summary,
            categorized_posts=grouped,
        )
        return bool(ok)
    except Exception as e:
        logger.error(f"[DIGEST] send_scheduled_digest_for_feed error: {e}", exc_info=True)
        return False
