from datetime import datetime, timezone, timedelta
import json
import peewee
from server.logger import logger

# Configure SQLite database with optimized settings
import os
db_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'feed_database.db')
db = peewee.SqliteDatabase(db_path, pragmas={
    'journal_mode': 'wal',        # Use Write-Ahead Logging for better concurrency
    'cache_size': 10000,          # Increase cache size for better performance
    'foreign_keys': 1,            # Enable foreign key constraints
    'ignore_check_constraints': 0, # Enforce check constraints
    'synchronous': 1,             # NORMAL synchronous mode (1) is faster than FULL (2)
    'busy_timeout': 5000,         # Wait up to 5 seconds when the database is locked
    'temp_store': 2               # Store temp tables in memory for better performance
})


class BaseModel(peewee.Model):
    class Meta:
        database = db


class Post(BaseModel):
    uri = peewee.CharField(index=True)
    cid = peewee.CharField()
    reply_parent = peewee.CharField(null=True, default=None)
    reply_root = peewee.CharField(null=True, default=None)
    indexed_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))


class SubscriptionState(BaseModel):
    service = peewee.CharField(unique=True)
    cursor = peewee.BigIntegerField()


class User(BaseModel):
    did = peewee.CharField(primary_key=True)
    handle = peewee.CharField()
    bluesky_handle = peewee.CharField(null=True)  # Bluesky account handle
    bluesky_password = peewee.CharField(null=True)  # Bluesky account password
    timezone = peewee.CharField(default='UTC')  # User's timezone
    email = peewee.CharField(null=True, unique=True)
    email_digest_subscribed = peewee.BooleanField(default=False)
    research_consent = peewee.BooleanField(null=True, default=None)  # null = not yet asked
    research_consent_date = peewee.DateTimeField(null=True, default=None)
    created_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    last_login = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))

class UserPreferences(BaseModel):
    user = peewee.ForeignKeyField(User, backref='preferences', on_delete='CASCADE')
    preferences_json = peewee.TextField(default='{"preferences":[],"exclusions":[],"proportions":[]}')
    updated_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    
    def get_preferences(self):
        """Get the user preferences as a dictionary"""
        prefs = {}
        if self.preferences_json:
            try:
                prefs = json.loads(self.preferences_json)
            except Exception as e:
                logger.error(f"Error parsing preferences JSON: {e}")
        return prefs
    
    def set_preferences(self, preferences):
        """Set the user preferences from a dictionary"""
        try:
            self.preferences_json = json.dumps(preferences)
            logger.debug(f"Saved preferences for user {self.user.did} ({len(self.preferences_json)} bytes)")
        except Exception as e:
            logger.error(f"Error setting preferences: {e}", exc_info=True)
            raise
    
    def get_active_preferences(self, current_time=None):
        """Get all preferences regardless of time"""
        prefs = self.get_preferences()
        return prefs.get('preferences', [])
    
    def get_active_exclusions(self, current_time=None):
        """Get all exclusions regardless of time"""
        prefs = self.get_preferences()
        return prefs.get('exclusions', [])
    
    def get_active_proportions(self, current_time=None):
        """Get the global proportion settings"""
        prefs = self.get_preferences()
        
        # Default to first proportion if none exist
        if prefs.get('proportions') and len(prefs.get('proportions', [])) > 0:
            return prefs['proportions'][0]
        return None


# New UserFeeds model - stores feed configurations with JSON for user-specific data
class UserFeeds(BaseModel):
    id = peewee.CharField(primary_key=True)  # feed_id like "main", "tech", etc.
    user = peewee.ForeignKeyField(User, backref='user_feeds', on_delete='CASCADE')
    name = peewee.CharField()  # Display name like "Main", "Tech News"
    is_active = peewee.BooleanField(default=False)  # One active feed per user
    preferences_json = peewee.TextField(default='{"preferences":[],"exclusions":[]}')  # User-specific preferences/exclusions
    digest_subscribed = peewee.BooleanField(default=False, index=True)
    digest_frequency = peewee.CharField(default='weekly')
    digest_post_count = peewee.IntegerField(default=15)
    digest_delivery_time = peewee.CharField(default='09:00')
    digest_last_sent = peewee.DateTimeField(null=True)
    digest_next_send = peewee.DateTimeField(null=True, index=True)
    initial_digest_sent = peewee.BooleanField(default=False)
    feed_live_email_sent = peewee.BooleanField(default=False)
    created_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    updated_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    
    @classmethod
    def get_active_feed(cls, user):
        """Get the active feed for a user, or None if no active feed exists"""
        try:
            return cls.get((cls.user == user) & (cls.is_active == True))
        except cls.DoesNotExist:
            return None
    
    def get_preferences(self):
        """Get the feed preferences as a dictionary"""
        try:
            if not self.preferences_json:
                return {"preferences": [], "exclusions": []}
            return json.loads(self.preferences_json)
        except Exception as e:
            logger.error(f"Error parsing feed preferences JSON: {e}")
            return {"preferences": [], "exclusions": []}
    
    def set_preferences(self, preferences):
        """Set the feed preferences from a dictionary"""
        try:
            self.preferences_json = json.dumps(preferences)
            self.updated_at = datetime.now(timezone.utc)
            logger.info(f"Set preferences for feed {self.id} (user: {self.user.did})")
        except Exception as e:
            logger.error(f"Error setting feed preferences: {e}")
            raise
    
    def get_enabled_preferences(self):
        """Get only enabled preferences"""
        prefs = self.get_preferences()
        enabled_prefs = []
        for pref in prefs.get('preferences', []):
            # If 'enabled' field doesn't exist, assume it's enabled (backward compatibility)
            if pref.get('enabled', True):
                enabled_prefs.append(pref)
        return enabled_prefs
    
    def get_enabled_exclusions(self):
        """Get only enabled exclusions"""
        prefs = self.get_preferences()
        enabled_exclusions = []
        for excl in prefs.get('exclusions', []):
            # If 'enabled' field doesn't exist, assume it's enabled (backward compatibility)
            if excl.get('enabled', True):
                enabled_exclusions.append(excl)
        return enabled_exclusions
    
    def toggle_preference_enabled(self, pref_id, pref_type='preferences'):
        """Toggle the enabled status of a preference or exclusion"""
        try:
            prefs = self.get_preferences()
            target_list = prefs.get(pref_type, [])
            
            for item in target_list:
                if item.get('id') == pref_id:
                    current_enabled = item.get('enabled', True)
                    item['enabled'] = not current_enabled
                    self.set_preferences(prefs)
                    self.save()
                    logger.info(f"Toggled {pref_type} {pref_id} enabled status to {not current_enabled}")
                    return not current_enabled
            
            logger.warning(f"Could not find {pref_type} with id {pref_id}")
            return None
        except Exception as e:
            logger.error(f"Error toggling {pref_type} {pref_id}: {e}")
            raise

# FeedSources model - stores content sources for feeds (normalized for analytics)
class FeedSources(BaseModel):
    id = peewee.AutoField()  # Auto-incrementing primary key
    feed = peewee.ForeignKeyField(UserFeeds, backref='sources', on_delete='CASCADE')
    source_type = peewee.CharField(index=True)  # "following", "feed", "accounts", "search" - indexed for analytics
    source_label = peewee.CharField()  # Human-readable name
    source_config = peewee.TextField(default='{}')  # JSON config for the source type
    order_index = peewee.IntegerField(default=0)  # For UI ordering
    is_enabled = peewee.BooleanField(default=True)  # Enable/disable source without deleting
    created_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    
    def get_config(self):
        """Get the source configuration as a dictionary"""
        try:
            if not self.source_config:
                return {}
            return json.loads(self.source_config)
        except Exception as e:
            logger.error(f"Error parsing source config JSON: {e}")
            return {}
    
    def set_config(self, config):
        """Set the source configuration from a dictionary"""
        try:
            # Include metadata if provided
            full_config = {
                **config,
                'metadata': config.get('metadata', {})
            }
            self.source_config = json.dumps(full_config)
            logger.info(f"Set config for source {self.id} (type: {self.source_type})")
        except Exception as e:
            logger.error(f"Error setting source config: {e}")
            raise
    
    @classmethod
    def get_enabled_sources(cls, feed):
        """Get only enabled sources for a feed"""
        return cls.select().where((cls.feed == feed) & (cls.is_enabled == True)).order_by(cls.order_index)


class UserFeed(BaseModel):
    user = peewee.ForeignKeyField(User, backref='feeds', on_delete='CASCADE')
    name = peewee.CharField()
    posts_json = peewee.TextField(default='[]')
    created_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    updated_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    
    def get_posts(self):
        """Get the stored posts from the feed"""
        try:
            if not self.posts_json:
                return []
            return json.loads(self.posts_json)
        except Exception as e:
            logger.error(f"Error parsing posts JSON: {e}")
            return []
    
    def set_posts(self, posts_list):
        """Store a list of posts in the feed"""
        try:
            self.posts_json = json.dumps(posts_list)
            self.updated_at = datetime.now(timezone.utc)
            logger.info(f"Set {len(posts_list)} posts for user feed {self.name}")
        except Exception as e:
            logger.error(f"Error setting posts: {e}")
            raise


class OAuthSession(BaseModel):
    did = peewee.CharField(primary_key=True)
    access_token = peewee.TextField()
    refresh_token = peewee.TextField()
    dpop_private_jwk = peewee.TextField()
    dpop_authserver_nonce = peewee.CharField(default='')
    dpop_pds_nonce = peewee.CharField(default='')
    authserver_url = peewee.CharField()
    pds_url = peewee.CharField()
    token_expires_at = peewee.DateTimeField(null=True)
    granted_scope = peewee.CharField(default='')  # space-separated OAuth scopes granted by the auth server
    created_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    updated_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))

    def to_dict(self):
        """Return session data as a dict for use with atproto_oauth helpers."""
        return {
            'did': self.did,
            'access_token': self.access_token,
            'refresh_token': self.refresh_token,
            'dpop_private_jwk': self.dpop_private_jwk,
            'dpop_authserver_nonce': self.dpop_authserver_nonce,
            'dpop_pds_nonce': self.dpop_pds_nonce,
            'authserver_url': self.authserver_url,
            'pds_url': self.pds_url,
            'token_expires_at': self.token_expires_at,
            'granted_scope': self.granted_scope,
        }

    def has_write_scope(self) -> bool:
        """Return True when the granted OAuth scope authorizes PDS writes."""
        from server.atproto_oauth import scope_includes_write
        return scope_includes_write(self.granted_scope)


class FeedGenerationJob(BaseModel):
    id = peewee.CharField(primary_key=True)  # UUID
    user = peewee.ForeignKeyField(User, backref='feed_jobs', on_delete='CASCADE')
    status = peewee.CharField(default='queued')  # queued, processing, completed, failed
    progress = peewee.IntegerField(default=0)  # 0-100
    current_action = peewee.CharField(default='Initializing')
    error_message = peewee.TextField(null=True)
    created_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    updated_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    completed_at = peewee.DateTimeField(null=True)


class FeedSchedule(BaseModel):
    feed = peewee.ForeignKeyField(UserFeeds, backref='schedule', on_delete='CASCADE', unique=True)
    user = peewee.ForeignKeyField(User, backref='feed_schedules', on_delete='CASCADE')  # Denormalized for performance
    enabled = peewee.BooleanField(default=True)
    regeneration_time = peewee.CharField(default='01:00')  # HH:MM format
    days_of_week = peewee.CharField(default='mon,tue,wed,thu,fri,sat,sun')  # Comma-separated days
    timezone = peewee.CharField(default='UTC')  # User's timezone
    last_run = peewee.DateTimeField(null=True)
    next_run = peewee.DateTimeField(null=True)
    created_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    updated_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))


# Email digest storage

class EmailDigestPosts(BaseModel):
    id = peewee.AutoField()
    user = peewee.ForeignKeyField(User, backref='email_digest_posts', on_delete='CASCADE')
    feed_id = peewee.CharField(index=True)
    post_uri = peewee.CharField(index=True)
    post_json = peewee.TextField()
    post_created_at = peewee.DateTimeField(index=True)
    collected_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc), index=True)

    class Meta:
        database = db
        indexes = (
            (('user', 'feed_id', 'collected_at'), False),
            (('user', 'feed_id', 'post_created_at'), False),
            (('user', 'feed_id', 'post_uri'), True),
        )

    @classmethod
    def get_posts_for_window(cls, user, feed_id, window_hours, since_time=None, filter_by_created_at=False):
        if since_time:
            cutoff = since_time
            if cutoff.tzinfo is None:
                cutoff = cutoff.replace(tzinfo=timezone.utc)
        else:
            cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)

        if filter_by_created_at:
            posts = cls.select().where(
                (cls.user == user) & (cls.feed_id == feed_id) & (cls.post_created_at >= cutoff)
            ).order_by(cls.post_created_at.desc())
        else:
            posts = cls.select().where(
                (cls.user == user) & (cls.feed_id == feed_id) & (cls.collected_at >= cutoff)
            ).order_by(cls.collected_at.desc())

        result = []
        for row in posts:
            try:
                result.append(json.loads(row.post_json))
            except Exception as e:
                logger.error(f"Error parsing digest post JSON: {e}")
        return result

    @classmethod
    def add_posts(cls, user, feed_id, posts):
        added = 0
        with db.atomic():
            for post in posts:
                post_uri = post.get('uri', '')
                if not post_uri:
                    continue
                created_at = post.get('created_at') or post.get('indexed_at')
                now_utc = datetime.now(timezone.utc)
                post_created_at = now_utc
                if created_at:
                    try:
                        if isinstance(created_at, str):
                            post_created_at = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
                        elif hasattr(created_at, 'isoformat'):
                            post_created_at = created_at
                        if post_created_at.tzinfo is None:
                            post_created_at = post_created_at.replace(tzinfo=timezone.utc)
                        if post_created_at > now_utc:
                            post_created_at = now_utc
                    except Exception:
                        pass
                try:
                    post_json_str = json.dumps(post)
                    if post.get('_source'):
                        result = cls.insert(
                            user=user, feed_id=feed_id, post_uri=post_uri,
                            post_json=post_json_str, post_created_at=post_created_at,
                        ).on_conflict(
                            conflict_target=[cls.user, cls.feed_id, cls.post_uri],
                            update={cls.post_json: post_json_str},
                        ).execute()
                    else:
                        result = cls.insert(
                            user=user, feed_id=feed_id, post_uri=post_uri,
                            post_json=post_json_str, post_created_at=post_created_at,
                        ).on_conflict_ignore().execute()
                    if result:
                        added += 1
                except Exception as e:
                    logger.debug(f"Could not add digest post {post_uri}: {e}")
        return added

    @classmethod
    def prune_old_posts(cls, max_age_hours=192):
        cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
        total_deleted = cls.delete().where(cls.collected_at < cutoff).execute()
        if total_deleted:
            logger.info(f"Pruned {total_deleted} digest posts")
        return total_deleted

    @classmethod
    def update_post_engagement(cls, post_uri: str, engagement: dict):
        try:
            updated = 0
            for row in cls.select().where(cls.post_uri == post_uri):
                post_data = json.loads(row.post_json)
                post_data['like_count'] = engagement.get('likes', post_data.get('like_count', 0))
                post_data['repost_count'] = engagement.get('reposts', post_data.get('repost_count', 0))
                post_data['reply_count'] = engagement.get('replies', post_data.get('reply_count', 0))
                if 'stats' in post_data:
                    post_data['stats']['likes'] = post_data['like_count']
                    post_data['stats']['reposts'] = post_data['repost_count']
                    post_data['stats']['replies'] = post_data['reply_count']
                author_info = engagement.get('author', {})
                if author_info:
                    post_data.setdefault('author', {})
                    for k, v in author_info.items():
                        if v:
                            post_data['author'][k] = v
                row.post_json = json.dumps(post_data)
                row.save()
                updated += 1
            return updated > 0
        except Exception as e:
            logger.debug(f"Error updating engagement for {post_uri}: {e}")
            return False

    @classmethod
    def get_post_uris_for_feed(cls, user, feed_id, limit=None):
        query = cls.select(cls.post_uri).where(
            (cls.user == user) & (cls.feed_id == feed_id)
        ).order_by(cls.collected_at.desc())
        if limit:
            query = query.limit(limit)
        return [row.post_uri for row in query]

    @classmethod
    def clear_window_for_feed(cls, user, feed_id):
        return cls.delete().where(
            (cls.user == user) & (cls.feed_id == feed_id)
        ).execute()


class EmailDigestSession(BaseModel):
    token = peewee.CharField(primary_key=True, index=True)
    user = peewee.ForeignKeyField(User, backref='email_digest_sessions', on_delete='CASCADE')
    feed_id = peewee.CharField(null=True)
    feed_name = peewee.CharField(null=True)
    posts_json = peewee.TextField()
    categories_json = peewee.TextField(default='[]')
    sent_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    week_start = peewee.DateTimeField(null=True)
    week_end = peewee.DateTimeField(null=True)

    class Meta:
        database = db
        indexes = (
            (('user', 'sent_at'), False),
            (('user', 'feed_id', 'sent_at'), False),
        )


class EmailFeedbackToken(BaseModel):
    token = peewee.CharField(primary_key=True, index=True)
    user = peewee.ForeignKeyField(User, backref='email_feedback_tokens', on_delete='CASCADE')
    feed_id = peewee.CharField(null=True)
    digest_token = peewee.CharField(null=True, index=True)
    post_uri = peewee.CharField()
    post_text = peewee.TextField()
    post_author = peewee.CharField(null=True)
    post_category = peewee.CharField(null=True)
    feedback_type = peewee.CharField(null=True)
    feedback_reason = peewee.TextField(null=True)
    ranking_signals_json = peewee.TextField(default='{}')
    processed = peewee.BooleanField(default=False)
    created_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))
    processed_at = peewee.DateTimeField(null=True)


# Thread safety for job updates
import threading

# Dictionary to store locks for each job
_job_locks = {}
_locks_lock = threading.Lock()

def get_job_lock(job_id):
    """Get a thread lock for a specific job ID"""
    with _locks_lock:
        if job_id not in _job_locks:
            _job_locks[job_id] = threading.Lock()
        return _job_locks[job_id]

def clean_job_lock(job_id):
    """Remove a job lock when no longer needed"""
    with _locks_lock:
        if job_id in _job_locks:
            del _job_locks[job_id]


def _table_columns(table: str) -> set[str]:
    return {col.name for col in db.get_columns(table)}


def _repair_sqlite_if_needed() -> None:
    """Fix minor index drift so ALTER TABLE migrations can run."""
    integrity = db.execute_sql('PRAGMA integrity_check;').fetchone()[0]
    if integrity == 'ok':
        return
    logger.warning(f"Database integrity check reported: {integrity!r}; running REINDEX")
    db.execute_sql('REINDEX;')
    db.execute_sql('PRAGMA wal_checkpoint(TRUNCATE);')
    integrity = db.execute_sql('PRAGMA integrity_check;').fetchone()[0]
    if integrity != 'ok':
        raise RuntimeError(
            f"SQLite database at {db_path} failed integrity check after REINDEX: {integrity}. "
            "Back up feed_database.db and contact ops before restarting."
        )


def _add_sqlite_column(table: str, column: str, definition: str) -> bool:
    """Add a column with raw ALTER TABLE (idempotent, no Peewee table-rebuild)."""
    if column in _table_columns(table):
        return False
    db.execute_sql(f'ALTER TABLE "{table}" ADD COLUMN "{column}" {definition}')
    return True


def _run_migrations():
    """Add new columns to existing SQLite databases without dropping data."""
    _repair_sqlite_if_needed()
    tables = set(db.get_tables())
    if 'user' not in tables:
        return

    added = 0

    for column, definition in (
        ('research_consent', 'INTEGER'),
        ('research_consent_date', 'DATETIME'),
        ('email', 'TEXT'),
        ('email_digest_subscribed', 'INTEGER NOT NULL DEFAULT 0'),
    ):
        if _add_sqlite_column('user', column, definition):
            added += 1

    if _add_sqlite_column('oauthsession', 'granted_scope', "TEXT NOT NULL DEFAULT ''"):
        added += 1

    for column, definition in (
        ('digest_subscribed', 'INTEGER NOT NULL DEFAULT 0'),
        ('digest_frequency', "TEXT NOT NULL DEFAULT 'weekly'"),
        ('digest_post_count', 'INTEGER NOT NULL DEFAULT 15'),
        ('digest_delivery_time', "TEXT NOT NULL DEFAULT '09:00'"),
        ('digest_last_sent', 'DATETIME'),
        ('digest_next_send', 'DATETIME'),
        ('initial_digest_sent', 'INTEGER NOT NULL DEFAULT 0'),
        ('feed_live_email_sent', 'INTEGER NOT NULL DEFAULT 0'),
    ):
        if _add_sqlite_column('userfeeds', column, definition):
            added += 1

    if 'emaildigestsession' in tables:
        if _add_sqlite_column('emaildigestsession', 'categories_json', "TEXT NOT NULL DEFAULT '[]'"):
            added += 1
    if 'emailfeedbacktoken' in tables:
        if _add_sqlite_column('emailfeedbacktoken', 'post_category', 'TEXT'):
            added += 1

    if added:
        logger.info(f"Applied {added} schema column migrations")

    if 'userfeeds' in tables and 'digest_subscribed' not in _table_columns('userfeeds'):
        raise RuntimeError('userfeeds.digest_subscribed missing after migrations')


def _create_indexes() -> None:
    db.execute_sql(
        'CREATE INDEX IF NOT EXISTS userfeeds_digest_due_idx '
        'ON userfeeds (digest_subscribed, digest_next_send)'
    )
    db.execute_sql(
        'CREATE INDEX IF NOT EXISTS emaildigestposts_user_feed_created_idx '
        'ON emaildigestposts (user_id, feed_id, post_created_at)'
    )
    db.execute_sql(
        'CREATE INDEX IF NOT EXISTS emaildigestsession_user_feed_sent_idx '
        'ON emaildigestsession (user_id, feed_id, sent_at)'
    )


if db.is_closed():
    db.connect()
    # Verify WAL mode is enabled
    cursor = db.execute_sql('PRAGMA journal_mode;')
    journal_mode = cursor.fetchone()[0]
    if journal_mode.upper() != 'WAL':
        logger.warning(f"Database is not in WAL mode! Current mode: {journal_mode}")

    # Add columns before Peewee creates indexes (e.g. unique user.email)
    _run_migrations()

    db.create_tables([
        Post, SubscriptionState, User, UserPreferences, UserFeeds, FeedSources,
        UserFeed, FeedGenerationJob, FeedSchedule, OAuthSession,
        EmailDigestPosts, EmailDigestSession, EmailFeedbackToken,
    ])

    _create_indexes()