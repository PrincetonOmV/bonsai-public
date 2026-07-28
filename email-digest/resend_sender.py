"""
Resend wrapper with per-feed digest support.
"""

import logging
import time
import os
import sys
import uuid
import json
import traceback
from typing import List, Dict, Any, Optional

import resend
from resend.exceptions import ResendError
import config

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# Supported feedback actions.
_FEEDBACK_ACTIONS = ('more_topic', 'less_topic', 'more_author', 'less_author')

# Transient HTTP statuses worth retrying with backoff.
_RETRYABLE_CODES = (429, 500, 502, 503, 504)

# Resend rejects requests with more than 50 "to" addresses.
_MAX_RECIPIENTS_PER_SEND = 50


class ResendSender:
    # NOTE: Resend has no per-email tracking toggle (the old SendGrid sender
    # disabled click tracking per message). Click/open tracking must be turned
    # off for the sending domain in the Resend dashboard, otherwise feedback
    # links in digests get rewritten to tracking redirects.

    def __init__(self):
        if not config.RESEND_API_KEY:
            raise ValueError("RESEND_API_KEY not configured")
        if not config.FROM_EMAIL or '@' not in config.FROM_EMAIL:
            raise ValueError(f"Invalid FROM_EMAIL: {config.FROM_EMAIL}")
        logger.info(f"Resend sender initialized (from: {config.FROM_EMAIL})")
        resend.api_key = config.RESEND_API_KEY
        if config.FROM_NAME:
            self.from_address = f"{config.FROM_NAME} <{config.FROM_EMAIL}>"
        else:
            self.from_address = config.FROM_EMAIL

    def send_email(self, subject: str, html_content: str, recipients: List[str],
                   plain_text: Optional[str] = None) -> bool:
        try:
            max_size = 25 * 1024 * 1024
            if len(html_content.encode('utf-8')) > max_size:
                logger.error(f"Email content too large: {len(html_content)} bytes")
                return False
            if not recipients:
                return False

            batches = [recipients[i:i + _MAX_RECIPIENTS_PER_SEND]
                       for i in range(0, len(recipients), _MAX_RECIPIENTS_PER_SEND)]
            return all(self._send_batch(subject, html_content, batch, plain_text)
                       for batch in batches)
        except Exception as e:
            logger.error(f"Error preparing email: {e}")
            return False

    def _send_batch(self, subject: str, html_content: str, recipients: List[str],
                    plain_text: Optional[str]) -> bool:
        params: resend.Emails.SendParams = {
            "from": self.from_address,
            "to": recipients,
            "subject": subject,
            "html": html_content,
        }
        if plain_text:
            params["text"] = plain_text

        retry_delay = 2
        for attempt in range(1, 4):
            try:
                response = resend.Emails.send(params)
                if isinstance(response, dict) and response.get('id'):
                    return True
                logger.error("Resend rejected send (no email id in response)")
                return False
            except ResendError as e:
                code = getattr(e, 'code', None)
                try:
                    code = int(code)
                except (TypeError, ValueError):
                    code = None
                if code not in _RETRYABLE_CODES:
                    logger.error(f"Resend rejected send (code {code}): {e}")
                    return False
                if attempt < 3:
                    logger.warning(f"Resend transient error (code {code}), attempt {attempt}/3: {e}")
                    time.sleep(retry_delay)
                    retry_delay *= 2
                    continue
                logger.error(f"Resend send error (final): {e}")
                return False
            except Exception as e:
                # Network-level errors (timeouts, connection resets): retry with backoff.
                if attempt < 3:
                    logger.warning(f"Resend send error, attempt {attempt}/3: {e}")
                    time.sleep(retry_delay)
                    retry_delay *= 2
                    continue
                logger.error(f"Resend send error (final): {e}")
                return False
        return False

    def send_digest_email(
        self,
        posts: List[Dict[str, Any]],
        author_name: str,
        recipient_emails: Optional[List[str]] = None,
        user_did: Optional[str] = None,
        api_base_url: Optional[str] = None,
        all_weekly_posts: Optional[List[Dict[str, Any]]] = None,
        feed_id: Optional[str] = None,
        feed_name: Optional[str] = None,
        period_start=None,
        period_end=None,
        subject: Optional[str] = None,
        feed_summary: Optional[str] = None,
        categorized_posts: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> bool:
        if not posts:
            return False
        recipients = recipient_emails or config.RECIPIENT_EMAILS
        if not recipients:
            return False

        # Resend suppresses bounced/complained addresses automatically at send time.
        recipients = [e.strip() for e in recipients if e and '@' in e]
        if not recipients:
            return False

        # Mint feedback + session tokens against the server DB
        digest_token = None
        pending_session = None
        if user_did:
            try:
                server_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'server')
                if server_path not in sys.path:
                    sys.path.insert(0, server_path)

                from server.database import EmailFeedbackToken, EmailDigestSession, User, db
                from datetime import datetime, timedelta
                import pytz

                try:
                    user = User.get(User.did == user_did)
                except User.DoesNotExist:
                    user = None

                if user and all_weekly_posts:
                    digest_token = str(uuid.uuid4())
                    period_end_dt = period_end or datetime.now(pytz.UTC)
                    period_start_dt = period_start or (period_end_dt - timedelta(days=7))
                    session_payload = categorized_posts or {'': all_weekly_posts}
                    pending_session = {
                        'token': digest_token,
                        'user': user,
                        'feed_id': feed_id,
                        'feed_name': feed_name or author_name,
                        'posts_json': json.dumps(all_weekly_posts),
                        'categories_json': json.dumps(list(session_payload.keys())),
                        'week_start': period_start_dt,
                        'week_end': period_end_dt,
                    }

                if user:
                    with db.atomic():
                        for post in posts:
                            post_uri = post.get('uri', '')
                            post_text = post.get('text', '')
                            post_author = post.get('author', {}).get('handle', '') if isinstance(post.get('author'), dict) else ''
                            post_category = (post.get('_category') or '').split(',')[0].strip() or None
                            signals = post.get('_why_signals') or {}

                            try:
                                for action in _FEEDBACK_ACTIONS:
                                    t = str(uuid.uuid4())
                                    post[f'_token_{action}'] = t
                                    EmailFeedbackToken.create(
                                        token=t, user=user, feed_id=feed_id,
                                        digest_token=digest_token, post_uri=post_uri,
                                        post_text=post_text or '', post_author=post_author or '',
                                        post_category=post_category,
                                        ranking_signals_json=json.dumps(signals),
                                    )
                            except Exception as token_err:
                                logger.error(f"Token create error: {token_err}")
            except Exception as e:
                logger.error(f"Feedback token setup failed: {e}")
                traceback.print_exc()

        # Render
        from mjml_processor import MJMLProcessor
        processor = MJMLProcessor()
        html_content = processor.generate_email_html(
            posts, author_name,
            api_base_url=api_base_url, digest_token=digest_token,
            feed_summary=feed_summary, categorized_posts=categorized_posts,
        )

        if not subject:
            subject = config.EMAIL_SUBJECT or "Your Feed Digest"

        ok = self.send_email(subject, html_content, recipients)

        if ok and pending_session:
            try:
                from server.database import EmailDigestSession as _EDS
                _EDS.create(**pending_session)
            except Exception as e:
                logger.error(f"Error creating digest session after send: {e}")
        return ok
