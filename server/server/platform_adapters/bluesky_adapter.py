"""
Bluesky/ATProto adapter — wraps the BlueskyFetcher from /email-digest.
"""

import os
import sys
from typing import List, Dict, Any, Optional

from server.logger import logger


def _ensure_email_digest_on_path():
    email_digest_path = os.path.abspath(
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
            'email-digest',
        )
    )
    if email_digest_path not in sys.path:
        sys.path.insert(0, email_digest_path)


class BlueskyAdapter:
    platform_id = 'bluesky'

    def __init__(self, user=None):
        self.user = user
        _ensure_email_digest_on_path()
        from bluesky_fetcher import BlueskyFetcher 
        from atproto import Client                   
        self._BlueskyFetcher = BlueskyFetcher
        self._AtprotoClient = Client
        self._fetcher: Optional[BlueskyFetcher] = None

    def _ensure_fetcher(self):
        if self._fetcher is not None:
            return self._fetcher
        fetcher = self._BlueskyFetcher()
        # Try per-user credentials first, fall back to public API (no login required for get_posts)
        handle = getattr(self.user, 'bluesky_handle', None) if self.user else None
        password = getattr(self.user, 'bluesky_password', None) if self.user else None
        if handle and password:
            try:
                fetcher.client.login(handle, password)
                fetcher.authenticated = True
                logger.info(f"[BSKY] Authenticated fetcher as {handle}")
            except Exception as e:
                logger.warning(f"[BSKY] Per-user login failed, falling back to public API: {e}")
                fetcher.client = self._AtprotoClient(base_url='https://public.api.bsky.app')
                fetcher.authenticated = True
        else:
            fetcher.client = self._AtprotoClient(base_url='https://public.api.bsky.app')
            fetcher.authenticated = True
        self._fetcher = fetcher
        return fetcher

    def fetch_posts_engagement_batch(self, post_uris: List[str]) -> Dict[str, Dict[str, Any]]:
        if not post_uris:
            return {}
        fetcher = self._ensure_fetcher()
        return fetcher.fetch_posts_engagement_batch(post_uris)

    def format_post_for_email(self, post: Dict[str, Any]) -> Dict[str, Any]:
        fetcher = self._ensure_fetcher()
        formatted = fetcher.format_post_for_email(post)
        if 'stats' not in formatted:
            formatted['stats'] = {
                'likes': formatted.get('like_count', 0),
                'reposts': formatted.get('repost_count', 0),
                'replies': formatted.get('reply_count', 0),
            }
        return formatted

    def hydrate_follower_counts(self, posts: List[Dict[str, Any]]):
        if not posts:
            return
        fetcher = self._ensure_fetcher()
        unique_dids = {p.get('author', {}).get('did') for p in posts if p.get('author', {}).get('did')}
        if not unique_dids:
            return
        dids = list(unique_dids)
        did_to_followers = {}
        for i in range(0, len(dids), 25):
            batch = dids[i:i + 25]
            try:
                resp = fetcher.client.app.bsky.actor.get_profiles({'actors': batch})
                if resp and hasattr(resp, 'profiles'):
                    for profile in resp.profiles:
                        did = getattr(profile, 'did', '')
                        followers = getattr(profile, 'followers_count', 0) or 0
                        if did and followers:
                            did_to_followers[did] = followers
            except Exception as e:
                logger.debug(f"[BSKY] follower count batch failed: {e}")
        for p in posts:
            did = p.get('author', {}).get('did', '')
            if did in did_to_followers:
                p.setdefault('author', {})['followers_count'] = did_to_followers[did]
