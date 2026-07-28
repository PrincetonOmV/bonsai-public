import os
import time
import threading
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional
from server.database import db, User, FeedSchedule, UserFeeds
from server.feed_api import generate_feed_background
from server.logger import scheduled_logger
import uuid

logger = logging.getLogger(__name__)


def _audit_scheduled(
    *,
    mode: str,
    user,
    feed,
    user_did: str,
    status: str,
    job_id: Optional[str] = None,
    duration_s: Optional[float] = None,
    reason: Optional[str] = None,
) -> None:
    """Emit a one-line audit log for a scheduled feed generation event."""
    parts = [
        f'mode={mode}',
        f'handle={getattr(user, "handle", "Unknown")}',
        f'feed="{feed.name}"',
        f'feed_id={feed.id}',
        f'user_did={user_did}',
    ]
    if job_id is not None:
        parts.append(f'job={job_id}')
    parts.append(f'status={status}')
    if duration_s is not None:
        parts.append(f'duration_s={duration_s:.1f}')
    if reason is not None:
        parts.append(f'reason={reason}')
    scheduled_logger.info(' '.join(parts))


class FeedScheduler:
    def __init__(self):
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.check_interval = int(os.getenv('SCHEDULER_CHECK_INTERVAL', '120'))  # Default 60 seconds
        self.enabled = os.getenv('ENABLE_SCHEDULED_FEEDS', 'true').lower() == 'true'
        self.max_concurrent_jobs = int(os.getenv('SCHEDULER_MAX_CONCURRENT_JOBS', '1'))
        self.active_jobs = set()
        
        # NEW: Auto-hourly mode (enabled by default)
        self.auto_hourly_enabled = os.getenv('ENABLE_AUTO_HOURLY', 'true').lower() == 'true'
        self.last_hourly_run = datetime.min.replace(tzinfo=timezone.utc)  # legacy field; not used in continuous mode
        # Continuous auto-hourly per-feed throttle (separate intervals for active vs inactive)
        # Default: active feeds at most once every three hours
        self.auto_active_min_interval = int(os.getenv('AUTO_ACTIVE_MIN_INTERVAL_SECONDS', '10800'))    # 3 hours
        self.auto_inactive_min_interval = int(os.getenv('AUTO_INACTIVE_MIN_INTERVAL_SECONDS', '86400'))  # 24 hours
        self._auto_lock = threading.Lock()
        self._last_auto_run_by_feed = {}
        
        # Inactive feeds are not auto-refreshed by default; set SCHEDULE_INACTIVE_FEEDS=true to enable
        self.include_inactive = os.getenv('SCHEDULE_INACTIVE_FEEDS', 'false').lower() == 'true'
        
        # Initialize throttle records for existing feeds to prevent startup generation
        self._initialize_feed_throttle_records()
        
        if self.auto_hourly_enabled:
            logger.info(f"🕐 Auto-hourly scheduler initialized - Enabled: {self.enabled}, Auto-hourly: ON")
            logger.info(f"   Check interval: {self.check_interval}s, Max concurrent: {self.max_concurrent_jobs}")
        else:
            logger.info(f"📅 Traditional scheduler initialized - Enabled: {self.enabled}, Auto-hourly: OFF")
            logger.info(f"   Check interval: {self.check_interval}s, Max concurrent: {self.max_concurrent_jobs}")
    
    def _initialize_feed_throttle_records(self):
        """Initialize throttle records for all existing feeds to prevent startup generation"""
        try:
            from server.database import UserFeeds
            current_time = datetime.now(timezone.utc)
            
            # Get all existing feeds
            existing_feeds = UserFeeds.select()
            feed_count = existing_feeds.count()
            
            if feed_count > 0:
                logger.info(f"🕐 Initializing throttle records for {feed_count} existing feeds")
                
                with self._auto_lock:
                    for feed in existing_feeds:
                        self._last_auto_run_by_feed[feed.id] = current_time
                        
                logger.info(f"✅ Initialized throttle records for {len(self._last_auto_run_by_feed)} feeds")
            else:
                logger.info("🕐 No existing feeds found, throttle records empty")
                
        except Exception as e:
            logger.error(f"❌ Error initializing feed throttle records: {str(e)}")
            # Continue anyway - worst case is feeds generate on startup
    
    def start(self):
        """Start the background scheduler"""
        if not self.enabled:
            logger.warning("⚠️  Scheduled feeds are DISABLED via ENABLE_SCHEDULED_FEEDS environment variable")
            return
            
        if self.running:
            logger.warning("⚠️  Scheduler is already running")
            return
        
        # Log initial state
        try:
            from server.database import FeedSchedule
            total_schedules = FeedSchedule.select().count()
            enabled_schedules = FeedSchedule.select().where(FeedSchedule.enabled == True).count()
            
            logger.info("🚀 Starting Feed Scheduler")
            logger.info(f"   Total schedules in database: {total_schedules}")
            logger.info(f"   Enabled schedules: {enabled_schedules}")
            logger.info(f"   Check interval: {self.check_interval} seconds") 
            logger.info(f"   Max concurrent jobs: {self.max_concurrent_jobs}")
        except Exception as e:
            logger.warning(f"Could not get initial schedule counts: {e}")
            
        self.running = True
        self.thread = threading.Thread(target=self._scheduler_loop, daemon=True, name="FeedScheduler")
        self.thread.start()
        logger.info("✅ Feed scheduler started successfully")
    
    def stop(self):
        """Stop the background scheduler"""
        if not self.running:
            return
            
        self.running = False
        if self.thread and self.thread.is_alive():
            logger.info("Stopping feed scheduler...")
            self.thread.join(timeout=10)  # Wait up to 10 seconds
            
        logger.info("Feed scheduler stopped")
    
    def _scheduler_loop(self):
        """Main scheduler loop that runs in background thread"""
        if self.auto_hourly_enabled:
            logger.info("🔄 Auto-hourly scheduler loop started")
        else:
            logger.info("🔄 Traditional scheduler loop started")
        
        # Counter to track loop iterations for periodic status logs
        loop_count = 0
        
        while self.running:
            try:
                loop_count += 1
                
                if not self.enabled:
                    if loop_count % 10 == 0:  # Log every 10th iteration
                        logger.debug(f"Scheduled feeds disabled, skipping check (iteration {loop_count})")
                    time.sleep(self.check_interval)
                    continue
                
                # Log periodic status (every 60 checks = ~1 hour with default 60s interval)
                if loop_count % 60 == 0:
                    mode = "auto-hourly" if self.auto_hourly_enabled else "traditional"
                    logger.info(f"📊 Scheduler status ({mode}) - Loop #{loop_count}, Active jobs: {len(self.active_jobs)}")
                    
                # ROUTING: Choose between auto-hourly or traditional scheduling
                if self.auto_hourly_enabled:
                    # NEW: Auto-hourly mode - continuous dispatch with per-feed throttle
                    self._run_auto_hourly_updates()
                else:
                    # OLD: Traditional database-driven scheduling (INTACT for rollback)
                    self._check_due_schedules()
                
            except Exception as e:
                logger.error(f"❌ Error in scheduler loop (iteration {loop_count}): {str(e)}", exc_info=True)
            
            # Sleep for the configured interval
            time.sleep(self.check_interval)
        
        mode = "auto-hourly" if self.auto_hourly_enabled else "traditional"
        logger.info(f"🛑 Scheduler loop ({mode}) ended after {loop_count} iterations")
    
    def _check_due_schedules(self):
        """Check for schedules that are due for execution - study users only"""
        try:
            # Study users list (easy to update)
            STUDY_USERS = {'omelmalki.bsky.social', 'frasalvi.bsky.social', 'ashiquealit.bsky.social'} #{'omelmalki.bsky.social', 'frasalvi.bsky.social', 'felixsimon.bsky.social', 'jordant.bsky.social', 'popowski.bsky.social', 'xiyuannoreply.bsky.social', 'yifanfeng.bsky.social', 'sabrinaherbst.bsky.social', 'rhezab.bsky.social', 'elizabethbitmeehan.com', 'stephanietwang.bsky.social', 'ashiquealit.bsky.social', 'sethkarten.ai', 'fran.pw'}
            
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            logger.debug(f"Checking for due schedules at {now_utc} UTC")
            
            # Get counts for logging
            all_enabled = FeedSchedule.select().where(FeedSchedule.enabled == True)
            all_enabled_count = all_enabled.count()
            logger.debug(f"Total enabled schedules: {all_enabled_count}")
            
            if all_enabled_count > 0 and logger.isEnabledFor(logging.DEBUG):
                for schedule in all_enabled:
                    logger.debug(f"  Schedule {schedule.id}: User {schedule.user.did}, Feed {schedule.feed.id} ({schedule.feed.name}), Next run: {schedule.next_run}")
            
            processed_count = 0
            
            # Priority 1: Study users, active feeds
            study_active = FeedSchedule.select().join(UserFeeds).join(User).where(
                (FeedSchedule.enabled == True) &
                (FeedSchedule.next_run <= now_utc) &
                (User.handle.in_(STUDY_USERS)) &
                (UserFeeds.is_active == True)
            )
            
            processed_count += self._process_schedule_batch(study_active, "Study users (active)", processed_count)
            if len(self.active_jobs) >= self.max_concurrent_jobs:
                return
            
            # Priority 2: Study users, inactive feeds (optional)
            if self.include_inactive:
                study_inactive = FeedSchedule.select().join(UserFeeds).join(User).where(
                    (FeedSchedule.enabled == True) &
                    (FeedSchedule.next_run <= now_utc) &
                    (User.handle.in_(STUDY_USERS)) &
                    (UserFeeds.is_active == False)
                )
                
                processed_count += self._process_schedule_batch(study_inactive, "Study users (inactive)", processed_count)
                if len(self.active_jobs) >= self.max_concurrent_jobs:
                    return
            
            # REMOVED: Non-study users are no longer scheduled automatically
            # Only study users will have their feeds regenerated
            
            if processed_count > 0:
                logger.info(f"✅ Schedule check complete - Total processed: {processed_count}")
            else:
                # Only log every 10th check to avoid spam
                if not hasattr(self, '_debug_counter'):
                    self._debug_counter = 0
                self._debug_counter += 1
                
                if self._debug_counter % 10 == 0:
                    logger.debug(f"No due schedules found (checked {self._debug_counter} times)")
                    
        except Exception as e:
            logger.error(f"❌ Error checking due schedules: {str(e)}", exc_info=True)

    def _process_schedule_batch(self, schedules, batch_name, current_processed_count):
        """Process a batch of schedules with concurrency limits"""
        batch_count = schedules.count()
        if batch_count == 0:
            return 0
            
        logger.info(f"🕒 Processing {batch_count} {batch_name} schedules (active jobs: {len(self.active_jobs)}/{self.max_concurrent_jobs})")
        
        processed_in_batch = 0
        for schedule in schedules:
            if len(self.active_jobs) >= self.max_concurrent_jobs:
                remaining = batch_count - processed_in_batch
                logger.warning(f"⚠️  Max concurrent jobs ({self.max_concurrent_jobs}) reached, skipping remaining {remaining} {batch_name} schedules")
                break
            
            logger.info(f"📋 Processing {batch_name} schedule {schedule.id}: User {schedule.user.handle}, Feed {schedule.feed.id} ({schedule.feed.name})")
            logger.info(f"   Originally due: {schedule.next_run}, Time past due: {datetime.now(timezone.utc).replace(tzinfo=None) - schedule.next_run}")
            
            self._execute_scheduled_feed(schedule)
            processed_in_batch += 1
        
        return processed_in_batch
    
    def _execute_scheduled_feed(self, schedule: FeedSchedule):
        """Execute a scheduled feed generation"""
        try:
            feed = schedule.feed
            user = schedule.user
            user_did = user.did
            feed_id = feed.id
            
            # Prevent duplicate executions
            schedule_key = f"{feed_id}_{schedule.id}"
            if schedule_key in self.active_jobs:
                logger.warning(f"⚠️  Schedule {schedule_key} is already being processed, skipping duplicate execution")
                return
            
            # Log schedule details
            logger.info(f"🚀 Executing schedule {schedule.id}")
            logger.info(f"   User: {user_did} ({user.handle if hasattr(user, 'handle') else 'Unknown'})")
            logger.info(f"   Feed: {feed_id} ({feed.name})")
            logger.info(f"   Schedule: {schedule.regeneration_time} {schedule.timezone}")
            logger.info(f"   Last run: {schedule.last_run}")
            
            # Mark as active
            self.active_jobs.add(schedule_key)
            logger.debug(f"Added {schedule_key} to active jobs (total active: {len(self.active_jobs)})")
            
            # Generate a job ID for this scheduled generation
            job_id = str(uuid.uuid4())
            logger.info(f"🔄 Starting background generation with job ID: {job_id}")
            
            # Start feed generation in background thread
            def run_scheduled_generation():
                generation_start = datetime.now(timezone.utc)
                try:
                    logger.info(f"📝 Generation started at {generation_start} for {schedule_key}")
                    generate_feed_background(job_id, user_did, feed_id, None, True)  # Use default ranking weights, is_incremental=True
                    
                    generation_end = datetime.now(timezone.utc)
                    duration = generation_end - generation_start
                    logger.info(f"✅ Scheduled generation completed for {schedule_key} in {duration.total_seconds():.1f}s")
                    _audit_scheduled(
                        mode='traditional', user=user, feed=feed, user_did=user_did,
                        status='success', job_id=job_id, duration_s=duration.total_seconds(),
                    )

                    # Update schedule after successful generation
                    self._update_schedule_after_run(schedule, success=True)
                    
                except Exception as e:
                    generation_end = datetime.now(timezone.utc)
                    duration = generation_end - generation_start
                    logger.error(f"❌ Scheduled generation failed for {schedule_key} after {duration.total_seconds():.1f}s: {str(e)}")
                    logger.error(f"   Error details: {type(e).__name__}: {str(e)}")
                    
                    self._update_schedule_after_run(schedule, success=False)
                    _audit_scheduled(
                        mode='traditional', user=user, feed=feed, user_did=user_did,
                        status='failure', job_id=job_id, duration_s=duration.total_seconds(),
                    )
                    
                finally:
                    # Remove from active jobs
                    self.active_jobs.discard(schedule_key)
                    logger.debug(f"Removed {schedule_key} from active jobs (remaining active: {len(self.active_jobs)})")
            
            # Start the generation in a separate thread
            gen_thread = threading.Thread(target=run_scheduled_generation, daemon=True, name=f"ScheduledGen-{schedule_key}")
            gen_thread.start()
            logger.debug(f"Started generation thread: {gen_thread.name}")
            
        except Exception as e:
            logger.error(f"❌ Error executing scheduled feed for feed {schedule.feed.id}: {str(e)}", exc_info=True)
            # Remove from active jobs if it was added
            schedule_key = f"{schedule.feed.id}_{schedule.id}"
            self.active_jobs.discard(schedule_key)
            logger.debug(f"Cleaned up failed schedule {schedule_key} from active jobs")
    
    def _update_schedule_after_run(self, schedule: FeedSchedule, success: bool):
        """Update the schedule after a run attempt"""
        try:
            from server.feed_api import calculate_next_run_time
            
            schedule_key = f"{schedule.feed.id}_{schedule.id}"
            logger.info(f"🔄 Updating schedule {schedule_key} after {'successful' if success else 'failed'} run")
            
            with db.atomic():
                old_next_run = schedule.next_run
                current_time = datetime.now(timezone.utc)
                
                # Update last run time
                schedule.last_run = current_time
                logger.debug(f"   Updated last_run to: {schedule.last_run}")
                
                # Calculate next run time
                if success:
                    new_next_run = calculate_next_run_time(
                        schedule.regeneration_time,
                        schedule.days_of_week,
                        schedule.timezone
                    )
                    schedule.next_run = new_next_run
                    
                    time_until_next = new_next_run - current_time.replace(tzinfo=None)
                    logger.info(f"✅ Schedule {schedule_key} updated successfully")
                    logger.info(f"   Previous next run: {old_next_run}")
                    logger.info(f"   New next run: {new_next_run}")
                    logger.info(f"   Time until next run: {time_until_next}")
                else:
                    # If failed, try again in 1 hour
                    import pytz
                    try:
                        user_tz = pytz.timezone(schedule.timezone)
                        logger.debug(f"   Using timezone: {schedule.timezone}")
                    except pytz.exceptions.UnknownTimeZoneError:
                        user_tz = pytz.UTC
                        logger.warning(f"   Unknown timezone {schedule.timezone}, falling back to UTC")
                    
                    now_utc = current_time.replace(tzinfo=pytz.UTC)
                    retry_time = now_utc + timedelta(hours=1)
                    schedule.next_run = retry_time.replace(tzinfo=None)
                    
                    logger.warning(f"⚠️  Schedule {schedule_key} failed - retry scheduled")
                    logger.warning(f"   Previous next run: {old_next_run}")
                    logger.warning(f"   Retry at: {schedule.next_run} (in 1 hour)")
                
                schedule.updated_at = current_time
                schedule.save()
                logger.debug(f"   Schedule {schedule_key} saved to database")
                
        except Exception as e:
            logger.error(f"❌ Error updating schedule after run: {str(e)}", exc_info=True)
            logger.error(f"   Schedule details: ID={schedule.id}, Feed={schedule.feed.id}, User={schedule.user.did}")
    
    def get_status(self):
        """Get scheduler status information"""
        return {
            'enabled': self.enabled,
            'running': self.running,
            'check_interval': self.check_interval,
            'max_concurrent_jobs': self.max_concurrent_jobs,
            'active_jobs': len(self.active_jobs),
            'active_job_keys': list(self.active_jobs)
        }

    def _run_auto_hourly_updates(self):
        """Auto-hourly incremental updates for user feeds"""
        logger.info("🕐 Auto-hourly: dispatching incremental updates (continuous)")

        processed_count = 0
        
        try:
            # Priority 1: Active feeds (all users)
            active_feeds = UserFeeds.select().join(User).where(
                (UserFeeds.is_active == True)
            )
            processed_count += self._process_auto_hourly_batch(active_feeds, "Active feeds", processed_count)
            if len(self.active_jobs) >= self.max_concurrent_jobs:
                return
            
            # Priority 2: Inactive feeds (optional)
            if self.include_inactive:
                inactive_feeds = UserFeeds.select().join(User).where(
                    (UserFeeds.is_active == False)
                )
                processed_count += self._process_auto_hourly_batch(inactive_feeds, "Inactive feeds", processed_count)
                if len(self.active_jobs) >= self.max_concurrent_jobs:
                    return
            
            # All users' feeds are now eligible for auto-hourly regeneration.
            
            if processed_count > 0:
                logger.info(f"✅ Auto-hourly update complete - Processed {processed_count} feeds")
            else:
                logger.info("ℹ️  Auto-hourly check complete - No feeds to process")
                
        except Exception as e:
            logger.error(f"❌ Error in auto-hourly updates: {str(e)}", exc_info=True)

    def _process_auto_hourly_batch(self, feeds, batch_name, current_processed_count):
        """Process a batch of feeds for auto-hourly updates"""
        batch_count = feeds.count()
        if batch_count == 0:
            return 0

        logger.info(f"🕐 Processing {batch_count} {batch_name} feeds for hourly update (active jobs: {len(self.active_jobs)}/{self.max_concurrent_jobs})")

        try:
            from server.database import OAuthSession
            oauth_dids = {row.did for row in OAuthSession.select(OAuthSession.did)}
        except Exception as e:
            logger.warning(f"Failed to load OAuth-session DIDs for pre-flight: {e}")
            oauth_dids = set()

        processed_in_batch = 0
        for feed in feeds:
            if len(self.active_jobs) >= self.max_concurrent_jobs:
                remaining = batch_count - processed_in_batch
                logger.warning(f"⚠️  Max concurrent jobs ({self.max_concurrent_jobs}) reached, skipping remaining {remaining} {batch_name} feeds")
                break
            
            # Per-feed throttle: active vs inactive intervals from env (see auto_*_min_interval)
            last = self._last_auto_run_by_feed.get(feed.id)
            required_interval = self.auto_active_min_interval if getattr(feed, 'is_active', False) else self.auto_inactive_min_interval
            if last and (datetime.now(timezone.utc) - last).total_seconds() < required_interval:
                continue

            if not (feed.user.bluesky_password or feed.user.did in oauth_dids):
                logger.info(
                    f"⏭️  Skipping feed {feed.id} ({feed.name}) for {feed.user.handle}: "
                    "no usable Bluesky credentials (re-auth required)"
                )
                _audit_scheduled(
                    mode='auto-hourly', user=feed.user, feed=feed, user_did=feed.user.did,
                    status='skipped', reason='auth_required',
                )
                with self._auto_lock:
                    self._last_auto_run_by_feed[feed.id] = datetime.now(timezone.utc)
                continue

            logger.info(f"🔄 Auto-hourly update: User {feed.user.handle}, Feed {feed.id} ({feed.name})")
            self._execute_auto_hourly_feed(feed)
            processed_in_batch += 1
        
        return processed_in_batch

    def _execute_auto_hourly_feed(self, feed: UserFeeds):
        """Execute an auto-hourly feed update (incremental)"""
        try:
            user = feed.user
            user_did = user.did
            feed_id = feed.id
            
            # Prevent duplicate executions
            schedule_key = f"{feed_id}_auto_hourly"
            if schedule_key in self.active_jobs:
                logger.warning(f"⚠️  Auto-hourly update {schedule_key} is already being processed, skipping")
                return
            
            # Mark as active
            self.active_jobs.add(schedule_key)
            logger.debug(f"Added {schedule_key} to active jobs (total active: {len(self.active_jobs)})")
            
            # Generate a job ID for this auto-hourly generation
            job_id = str(uuid.uuid4())
            logger.info(f"🔄 Starting auto-hourly incremental generation with job ID: {job_id}")
            
            # Start feed generation in background thread (INCREMENTAL MODE)
            def run_auto_hourly_generation():
                from server.bsky_client import BlueskyAuthRequired

                generation_start = datetime.now(timezone.utc)
                try:
                    logger.info(f"📝 Auto-hourly generation started at {generation_start} for {schedule_key}")
                    # AUTO-HOURLY ALWAYS USES INCREMENTAL MODE (is_incremental=True)
                    generate_feed_background(job_id, user_did, feed_id, None, True)  # is_incremental=True
                    
                    generation_end = datetime.now(timezone.utc)
                    duration = generation_end - generation_start
                    logger.info(f"✅ Auto-hourly generation completed for {schedule_key} in {duration.total_seconds():.1f}s")
                    _audit_scheduled(
                        mode='auto-hourly', user=user, feed=feed, user_did=user_did,
                        status='success', job_id=job_id, duration_s=duration.total_seconds(),
                    )

                except BlueskyAuthRequired as e:
                    generation_end = datetime.now(timezone.utc)
                    duration = generation_end - generation_start
                    logger.warning(
                        f"⏭️  Auto-hourly generation aborted for {schedule_key}: "
                        f"Bluesky re-auth required ({e})"
                    )
                    _audit_scheduled(
                        mode='auto-hourly', user=user, feed=feed, user_did=user_did,
                        status='auth_required', job_id=job_id, duration_s=duration.total_seconds(),
                    )

                except Exception as e:
                    generation_end = datetime.now(timezone.utc)
                    duration = generation_end - generation_start
                    logger.error(f"❌ Auto-hourly generation failed for {schedule_key} after {duration.total_seconds():.1f}s: {str(e)}")
                    logger.error(f"   Error details: {type(e).__name__}: {str(e)}")
                    _audit_scheduled(
                        mode='auto-hourly', user=user, feed=feed, user_did=user_did,
                        status='failure', job_id=job_id, duration_s=duration.total_seconds(),
                    )
                    
                finally:
                    # Remove from active jobs
                    self.active_jobs.discard(schedule_key)
                    logger.debug(f"Removed {schedule_key} from active jobs (remaining active: {len(self.active_jobs)})")
                    # Record last run for throttle
                    with self._auto_lock:
                        self._last_auto_run_by_feed[feed_id] = datetime.now(timezone.utc)
            
            # Start the generation in a separate thread
            gen_thread = threading.Thread(target=run_auto_hourly_generation, daemon=True, name=f"AutoHourly-{schedule_key}")
            gen_thread.start()
            logger.debug(f"Started auto-hourly generation thread: {gen_thread.name}")
            
        except Exception as e:
            logger.error(f"❌ Error executing auto-hourly feed for feed {feed.id}: {str(e)}", exc_info=True)
            # Remove from active jobs if it was added
            schedule_key = f"{feed.id}_auto_hourly"
            self.active_jobs.discard(schedule_key)
            logger.debug(f"Cleaned up failed auto-hourly {schedule_key} from active jobs")


# Email digest scheduler

class DigestScheduler:
    """Independent loop for per-feed digest delivery times."""

    def __init__(self):
        from server import config as _cfg
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.check_interval = _cfg.EMAIL_DIGEST_CHECK_INTERVAL
        self.enabled = _cfg.ENABLE_EMAIL_DIGEST_SCHEDULER
        self.max_concurrent = max(1, _cfg.MAX_CONCURRENT_DIGESTS)
        self._lock = threading.Lock()
        self._in_flight = set()

    def start(self):
        if not self.enabled:
            logger.info("[Digest Scheduler] disabled via ENABLE_EMAIL_DIGEST_SCHEDULER")
            return
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True, name="DigestScheduler")
        self.thread.start()
        logger.info(f"[Digest Scheduler] started (interval={self.check_interval}s, max_concurrent={self.max_concurrent})")

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=10)

    def _loop(self):
        while self.running:
            try:
                self._tick()
            except Exception as e:
                logger.error(f"[Digest Scheduler] tick error: {e}", exc_info=True)
            time.sleep(self.check_interval)

    def _tick(self):
        now = datetime.now(timezone.utc)
        with self._lock:
            available_slots = self.max_concurrent - len(self._in_flight)
            in_flight_feed_ids = [key.replace('digest-', '', 1) for key in self._in_flight]

        if available_slots <= 0:
            return

        due = UserFeeds.select().where(
            (UserFeeds.digest_subscribed == True) &
            ((UserFeeds.digest_next_send.is_null(True)) | (UserFeeds.digest_next_send <= now))
        ).order_by(UserFeeds.digest_next_send.asc()).limit(available_slots)

        if in_flight_feed_ids:
            due = due.where(UserFeeds.id.not_in(in_flight_feed_ids))

        for feed in due:
            with self._lock:
                if len(self._in_flight) >= self.max_concurrent:
                    break
                key = f"digest-{feed.id}"
                if key in self._in_flight:
                    continue
                self._in_flight.add(key)

            thread = threading.Thread(
                target=self._send_one,
                args=(feed.id, feed.user.did),
                daemon=True,
                name=f"DigestSend-{feed.id}",
            )
            thread.start()

    def _send_one(self, feed_id, user_did):
        from server.email_digest_service import send_scheduled_digest_for_feed, compute_next_send

        key = f"digest-{feed_id}"
        try:
            ok = send_scheduled_digest_for_feed(user_did, feed_id)
            now = datetime.now(timezone.utc)
            with db.atomic():
                feed = UserFeeds.get(UserFeeds.id == feed_id)
                if ok:
                    feed.digest_last_sent = now
                    if not feed.initial_digest_sent:
                        feed.initial_digest_sent = True
                    feed.digest_next_send = compute_next_send(
                        now,
                        feed.digest_frequency,
                        feed.digest_delivery_time or '09:00',
                        feed.user.timezone or 'UTC',
                        f'{user_did}:{feed_id}',
                    )
                else:
                    feed.digest_next_send = now + timedelta(hours=1)
                feed.save()
            logger.info(f"[Digest Scheduler] feed={feed_id} sent={ok} next={feed.digest_next_send}")
        except Exception as e:
            logger.error(f"[Digest Scheduler] _send_one error for feed {feed_id}: {e}", exc_info=True)
        finally:
            with self._lock:
                self._in_flight.discard(key)


_digest_scheduler_instance: Optional[DigestScheduler] = None


def get_digest_scheduler() -> DigestScheduler:
    global _digest_scheduler_instance
    if _digest_scheduler_instance is None:
        _digest_scheduler_instance = DigestScheduler()
    return _digest_scheduler_instance


def start_digest_scheduler():
    get_digest_scheduler().start()


def stop_digest_scheduler():
    get_digest_scheduler().stop()


# Global scheduler instance
_scheduler_instance: Optional[FeedScheduler] = None

def get_scheduler() -> FeedScheduler:
    """Get the global scheduler instance"""
    global _scheduler_instance
    if _scheduler_instance is None:
        _scheduler_instance = FeedScheduler()
    return _scheduler_instance

def start_scheduler():
    """Start the global scheduler"""
    scheduler = get_scheduler()
    scheduler.start()
    start_digest_scheduler()

def stop_scheduler():
    """Stop the global scheduler"""
    scheduler = get_scheduler()
    scheduler.stop()
    stop_digest_scheduler()
