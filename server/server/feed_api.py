import os
import time
import json
import uuid
import threading
import sqlite3
from datetime import datetime, timedelta, timezone
from flask import jsonify, request
from server.database import db, User, UserPreferences, FeedSchedule, FeedGenerationJob, UserFeed, get_job_lock
from server.bsky_client import BlueskyAuthRequired
from server.logger import logger
from server.user_auth import validate_user_auth
import pytz
from server.scheduled_logger import scheduled_generation_logger
# Cache of job data for quicker access
job_cache = {}

TABLE_JOB = FeedGenerationJob._meta.table_name  # Typically 'feed_generation_job'

# Max posts kept after ranking and max stored posts per UserFeed (full + incremental merge)
MAX_STORED_FEED_POSTS = 300

def get_db_path():
    """Get the database path from the connection"""
    cursor = db.execute_sql("PRAGMA database_list;")
    for row in cursor.fetchall():
        if row[1] == 'main':
            return row[2]
    return 'feed_database.db'  # Default fallback

DB_PATH = None

def get_direct_connection():
    """Get a direct SQLite connection to the database"""
    global DB_PATH
    if DB_PATH is None:
        DB_PATH = get_db_path()
        logger.debug(f"Database path: {DB_PATH}")
    
    conn = sqlite3.connect(DB_PATH)
    # Set pragmas for better performance and reliability
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn

def force_wal_checkpoint():
    """Force a WAL checkpoint to ensure changes are visible to all connections"""
    try:
        if not db.is_closed():
            db.execute_sql("PRAGMA wal_checkpoint(FULL);")
            logger.debug("WAL checkpoint completed")
    except Exception as e:
        logger.error(f"Error during WAL checkpoint: {str(e)}")

def direct_create_job(job_id, user_id):
    """Create a job using direct SQL instead of ORM"""
    conn = None
    try:
        now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
        conn = get_direct_connection()
        cursor = conn.cursor()
        
        logger.info(f"Creating job {job_id} for user {user_id} with direct SQL")
        cursor.execute(
            f"INSERT INTO {TABLE_JOB} (id, user_id, status, progress, current_action, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (job_id, user_id, 'queued', 0, 'Initializing feed generation', now, now)
        )
        conn.commit()
        logger.info(f"Job {job_id} created successfully with direct SQL")
        
        # Verify the job was created
        cursor.execute(f"SELECT id, status FROM {TABLE_JOB} WHERE id = ?", (job_id,))
        result = cursor.fetchone()
        if result:
            logger.info(f"Job creation verified: {result}")
        else:
            logger.error(f"Failed to verify job creation")
        
        # Checkpoint to ensure visibility
        cursor.execute("PRAGMA wal_checkpoint(FULL);")
        
        # Cache the job data
        job_cache[job_id] = {
            'id': job_id,
            'user_id': user_id,
            'status': 'queued',
            'progress': 0,
            'current_action': 'Initializing feed generation',
            'created_at': now,
            'updated_at': now
        }
        
        return True
    except Exception as e:
        logger.error(f"Error creating job with direct SQL: {e}")
        return False
    finally:
        if conn:
            conn.close()

def direct_get_job(job_id):
    """Get a job using direct SQL instead of ORM"""
    conn = None
    try:
        conn = get_direct_connection()
        cursor = conn.cursor()
        
        cursor.execute(
            f"SELECT id, user_id, status, progress, current_action, error_message, created_at, updated_at, completed_at "
            f"FROM {TABLE_JOB} WHERE id = ?", 
            (job_id,)
        )
        result = cursor.fetchone()
        conn.close()
        
        if result:
            job_data = {
                'id': result[0],
                'user_id': result[1],
                'status': result[2],
                'progress': result[3],
                'current_action': result[4],
                'error_message': result[5],
                'created_at': result[6],
                'updated_at': result[7],
                'completed_at': result[8]
            }
            # Update the cache
            job_cache[job_id] = job_data
            return job_data
        return None
    except Exception as e:
        logger.error(f"Error getting job with direct SQL: {e}")
        return None
    finally:
        if conn:
            conn.close()

_ALLOWED_JOB_COLUMNS = frozenset({
    'status', 'progress', 'current_action', 'error_message', 'completed_at',
})

def direct_update_job(job_id, updates):
    """Update a job in the database using direct SQL with retries"""
    with get_job_lock(job_id):
        conn = None
        cursor = None
        try:
            conn = get_direct_connection()
            cursor = conn.cursor()
            
            # Build update statement dynamically
            update_parts = []
            params = []
            for key, value in updates.items():
                if key not in _ALLOWED_JOB_COLUMNS:
                    logger.warning(f"Ignoring unknown column '{key}' in job update")
                    continue
                update_parts.append(f"{key} = ?")
                params.append(value)
            
            if not update_parts:
                logger.warning(f"No valid updates provided for job {job_id}")
                return False
            
            # Always update updated_at timestamp
            update_parts.append("updated_at = ?")
            params.append(datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'))
            
            # Add job_id to params
            params.append(job_id)
            
            # Execute update with retries
            update_sql = f"UPDATE {TABLE_JOB} SET {', '.join(update_parts)} WHERE id = ?"
            
            for attempt in range(3):
                try:
                    cursor.execute(update_sql, params)
                    conn.commit()
                    if job_id in job_cache:
                        job_cache[job_id].update(updates)
                    logger.debug(f"Updated job {job_id}")
                    return True
                except Exception as e:
                    if attempt < 2:  # Try 3 times
                        logger.warning(f"Attempt {attempt+1} to update job {job_id} failed: {e}, retrying...")
                        time.sleep(0.5 * (attempt + 1))  # Increasing delay
                    else:
                        logger.error(f"Failed to update job {job_id} after 3 attempts: {e}")
                        if conn:
                            conn.rollback()
                        return False
                        
        except Exception as e:
            logger.error(f"Error updating job {job_id}: {e}")
            if conn:
                conn.rollback()
            return False
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

def register_feed_endpoints(app):
    @app.route('/api/feed/generate', methods=['POST', 'OPTIONS'])
    def generate_feed():
        """Start generating a feed for a user"""
        # Handle preflight requests
        if request.method == 'OPTIONS':
            return '', 204

        # Validate user authentication
        success, user, error_msg = validate_user_auth(request)
        if not success:
            return jsonify({'error': error_msg}), 401
            
        data = request.json or {}
        user_did = user.did
        feed_id = data.get('feedId')  # Optional - if not provided, use active feed
        
        # Extract ranking weights from request (optional)
        ranking_weights = data.get('ranking_weights')
        if ranking_weights:
            logger.info(f"API received ranking weights: {ranking_weights}")
        else:
            logger.info(f"API using default ranking weights")
            
        # Determine which feed to generate
        try:
            if feed_id:
                # Generate specific feed
                try:
                    from server.database import UserFeeds
                    target_feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
                    logger.info(f"Generating specific feed: {feed_id} for user {user_did}")
                except UserFeeds.DoesNotExist:
                    return jsonify({'error': 'Feed not found'}), 404
            else:
                # Generate active feed
                try:
                    from server.database import UserFeeds
                    target_feed = UserFeeds.get((UserFeeds.user == user) & (UserFeeds.is_active == True))
                    logger.info(f"Generating active feed: {target_feed.id} for user {user_did}")
                except UserFeeds.DoesNotExist:
                    return jsonify({'error': 'No active feed found'}), 404
        except Exception as e:
            logger.error(f"Error finding feed for user {user_did}: {str(e)}")
            return jsonify({'error': 'Error finding feed'}), 500
            
        # Create a new job ID
        job_id = str(uuid.uuid4())
        
        try:
            # Create job with direct SQL
            if direct_create_job(job_id, user_did):
                # Start the feed generation in a background thread
                threading.Thread(
                    target=generate_feed_background,
                    args=(job_id, user_did, target_feed.id, ranking_weights, False),  # is_incremental=False for manual generation
                    daemon=True
                ).start()
                
                logger.info(f"Started feed generation job {job_id} for feed {target_feed.id} (user {user_did})")
                
                return jsonify({
                    "success": True,
                    "jobId": job_id,
                    "feedId": target_feed.id
                })
            else:
                return jsonify({'error': 'Failed to create feed generation job'}), 500
        except Exception as e:
            logger.error(f"Error creating feed generation job for user {user_did}: {str(e)}")
            return jsonify({'error': f'Failed to create feed generation job: {str(e)}'}), 500

    @app.route('/api/feed/job-status/<job_id>', methods=['GET'])
    def get_job_status(job_id):
        """Polling endpoint for feed generation progress"""
        success, user, error_msg = validate_user_auth(request)
        if not success:
            return jsonify({'error': error_msg}), 401

        job_data = direct_get_job(job_id)
        if not job_data:
            return jsonify({'error': 'Job not found'}), 404

        if job_data['user_id'] != user.did:
            return jsonify({'error': 'Job not found'}), 404

        return jsonify({
            'progress': job_data['progress'],
            'status': job_data['status'],
            'action': job_data['current_action'],
            'error': job_data['status'] == 'failed',
            'errorMessage': job_data.get('error_message'),
            'complete': job_data['status'] in ('completed', 'failed'),
        })

    @app.route('/api/feeds/<feed_id>/schedule', methods=['GET'])
    def get_feed_schedule(feed_id):
        """Get feed regeneration schedule for a specific feed"""
        # Validate user authentication
        success, user, error_msg = validate_user_auth(request)
        if not success:
            return jsonify({'error': error_msg}), 401

        try:
            from server.database import UserFeeds, FeedSchedule
            
            # Get the feed
            feed = UserFeeds.get_or_none(
                (UserFeeds.id == feed_id) & (UserFeeds.user == user)
            )
            if not feed:
                return jsonify({'error': 'Feed not found'}), 404
            
            # Get the schedule for this feed
            schedule = FeedSchedule.get_or_none(FeedSchedule.feed == feed)
            
            if not schedule:
                # Return default schedule
                return jsonify({
                    'success': True,
                    'schedule': {
                        'enabled': True,
                        'regenerationTime': '01:00',
                        'daysOfWeek': 'mon,tue,wed,thu,fri,sat,sun',
                        'timezone': 'UTC'
                    }
                })
                
            return jsonify({
                'success': True,
                'schedule': {
                    'enabled': schedule.enabled,
                    'regenerationTime': schedule.regeneration_time,
                    'daysOfWeek': schedule.days_of_week,
                    'timezone': schedule.timezone,
                    'lastRun': schedule.last_run.isoformat() if schedule.last_run else None,
                    'nextRun': schedule.next_run.isoformat() if schedule.next_run else None
                }
            })
                
        except Exception as e:
            logger.error(f"Error getting feed schedule: {str(e)}")
            return jsonify({'error': 'Failed to get feed schedule'}), 500
            
    @app.route('/api/feeds/<feed_id>/schedule', methods=['POST', 'OPTIONS'])
    def update_feed_schedule(feed_id):
        """Update feed regeneration schedule for a specific feed"""
        # Handle preflight requests
        if request.method == 'OPTIONS':
            return '', 204

        # Validate user authentication
        success, user, error_msg = validate_user_auth(request)
        if not success:
            return jsonify({'error': error_msg}), 401
            
        data = request.json
        if not data:
            return jsonify({'error': 'Missing request data'}), 400
            
        enabled = data.get('enabled', False)
        regeneration_time = data.get('regenerationTime', '01:00')
        days_of_week = data.get('daysOfWeek', 'mon,tue,wed,thu,fri,sat,sun')
        timezone_str = data.get('timezone', 'UTC')
        
        try:
            from server.database import UserFeeds, FeedSchedule
            
            # Get the feed
            feed = UserFeeds.get_or_none(
                (UserFeeds.id == feed_id) & (UserFeeds.user == user)
            )
            if not feed:
                return jsonify({'error': 'Feed not found'}), 404
            
            # Calculate next run time if enabled
            next_run = None
            if enabled:
                next_run = calculate_next_run_time(regeneration_time, days_of_week, timezone_str)
            
            # Update or create schedule for this feed
            with db.atomic():
                schedule, created = FeedSchedule.get_or_create(
                    feed=feed,
                    defaults={
                        'user': feed.user,
                        'enabled': enabled,
                        'regeneration_time': regeneration_time,
                        'days_of_week': days_of_week,
                        'timezone': timezone_str,
                        'next_run': next_run,
                        'updated_at': datetime.now(timezone.utc)
                    }
                )
                
                if not created:
                    schedule.enabled = enabled
                    schedule.regeneration_time = regeneration_time
                    schedule.days_of_week = days_of_week
                    schedule.timezone = timezone_str
                    schedule.next_run = next_run
                    schedule.updated_at = datetime.now(timezone.utc)
                    schedule.save()
            
            logger.info(f"Updated schedule for feed {feed_id}: enabled={enabled}, time={regeneration_time}, timezone={timezone_str}")
            return jsonify({
                'success': True,
                'message': 'Schedule updated successfully'
            })
                
        except Exception as e:
            logger.error(f"Error updating feed schedule: {str(e)}")
            return jsonify({'error': 'Failed to update feed schedule'}), 500

    # Legacy endpoint for backward compatibility (will be removed later)
    @app.route('/api/feed/schedule', methods=['GET'])
    def get_feed_schedule_legacy():
        """Get feed regeneration schedule for a user - LEGACY"""
        # Validate user authentication
        success, user, error_msg = validate_user_auth(request)
        if not success:
            return jsonify({'error': error_msg}), 401
            
        try:
            from server.database import UserFeeds
            
            # Get the active feed for this user
            active_feed = UserFeeds.get_or_none((UserFeeds.user == user) & (UserFeeds.is_active == True))
            if not active_feed:
                return jsonify({'error': 'No active feed found'}), 404
            
            # Get the schedule for the active feed
            schedule = FeedSchedule.get_or_none(FeedSchedule.feed == active_feed)
            
            if not schedule:
                # Return default schedule with user's timezone
                user_timezone = getattr(user, 'timezone', 'UTC')
                return jsonify({
                    'success': True,
                    'schedule': {
                        'enabled': True,
                        'regenerationTime': '01:00',
                        'daysOfWeek': 'mon,tue,wed,thu,fri,sat,sun',
                        'timezone': user_timezone
                    }
                })
                
            return jsonify({
                'success': True,
                'schedule': {
                    'enabled': schedule.enabled,
                    'regenerationTime': schedule.regeneration_time,
                    'daysOfWeek': schedule.days_of_week,
                    'timezone': schedule.timezone,
                    'lastRun': schedule.last_run.isoformat() if schedule.last_run else None,
                    'nextRun': schedule.next_run.isoformat() if schedule.next_run else None
                }
            })
                
        except User.DoesNotExist:
            return jsonify({'error': 'User not found'}), 404
            
    @app.route('/api/feed/schedule', methods=['POST', 'OPTIONS'])
    def update_feed_schedule_legacy():
        """Update feed regeneration schedule for a user - LEGACY"""
        # Handle preflight requests
        if request.method == 'OPTIONS':
            return '', 204

        # Validate user authentication
        success, user, error_msg = validate_user_auth(request)
        if not success:
            return jsonify({'error': error_msg}), 401
            
        data = request.json or {}
        enabled = data.get('enabled', False)
        regeneration_time = data.get('regenerationTime', '01:00')
        days_of_week = data.get('daysOfWeek', 'mon,tue,wed,thu,fri,sat,sun')
        timezone_str = data.get('timezone', 'UTC')
        
        try:
            from server.database import UserFeeds
            
            # Update user's timezone if provided
            if timezone_str and hasattr(user, 'timezone'):
                user.timezone = timezone_str
                user.save()
            
            # Get the active feed for this user
            active_feed = UserFeeds.get_or_none((UserFeeds.user == user) & (UserFeeds.is_active == True))
            if not active_feed:
                return jsonify({'error': 'No active feed found'}), 404
            
            # Calculate next run time if enabled
            next_run = None
            if enabled:
                next_run = calculate_next_run_time(regeneration_time, days_of_week, timezone_str)
            
            # Update or create schedule for the active feed
            with db.atomic():
                schedule, created = FeedSchedule.get_or_create(
                    feed=active_feed,
                    defaults={
                        'user': user,
                        'enabled': enabled,
                        'regeneration_time': regeneration_time,
                        'days_of_week': days_of_week,
                        'timezone': timezone_str,
                        'next_run': next_run,
                        'updated_at': datetime.now(timezone.utc)
                    }
                )
                
                if not created:
                    schedule.enabled = enabled
                    schedule.regeneration_time = regeneration_time
                    schedule.days_of_week = days_of_week
                    schedule.timezone = timezone_str
                    schedule.next_run = next_run
                    schedule.updated_at = datetime.now(timezone.utc)
                    schedule.save()
            
            return jsonify({
                'success': True,
                'message': 'Schedule updated successfully'
            })
                
        except User.DoesNotExist:
            return jsonify({'error': 'User not found'}), 404
        except Exception as e:
            logger.error(f"Error updating legacy schedule: {e}")
            return jsonify({'error': 'Failed to update schedule'}), 500

def get_last_generation_time(user_did, feed_id):
    """Get the timestamp of the last feed generation for incremental updates"""
    try:
        user = User.get(User.did == user_did)
        user_feed = UserFeed.get((UserFeed.user == user) & (UserFeed.name == feed_id))
        feed_data = user_feed.get_posts()
        
        if isinstance(feed_data, dict) and 'generated_at' in feed_data:
            return feed_data['generated_at']
        elif hasattr(user_feed, 'updated_at') and user_feed.updated_at:
            return user_feed.updated_at.isoformat()
    except (User.DoesNotExist, UserFeed.DoesNotExist):
        pass
    return None

def is_newer_than(post_created_at, cutoff_time):
    """Check if a post was created after the cutoff time"""
    try:
        from dateutil import parser
        post_time = parser.parse(post_created_at)
        cutoff = parser.parse(cutoff_time)
        return post_time > cutoff
    except Exception:
        # If we can't parse dates, include the post to be safe
        return True

def limit_image_posts(candidate_posts, is_incremental, active_logger):
    """
    Limit the number of image posts to control AI processing costs
    
    Args:
        candidate_posts: List of posts to filter
        is_incremental: Whether this is a scheduled (incremental) generation
        active_logger: Logger instance for this job
        
    Returns:
        List of posts with limited image posts
    """
    # Configuration: Conservative limit for scheduled, unchanged for manual
    MAX_IMAGE_POSTS_SCHEDULED = 10    # Very conservative for cost savings
    MAX_IMAGE_POSTS_MANUAL = None     # No limit for manual runs (user experience)
    
    if is_incremental:
        max_image_posts = MAX_IMAGE_POSTS_SCHEDULED
        context = "SCHEDULED"
    else:
        # No limiting for manual runs - user is actively waiting
        active_logger.info(f"=== MANUAL GENERATION: No image post limiting ===")
        active_logger.info(f"Preserving full user experience for manual feed generation")
        return candidate_posts
    
    active_logger.info(f"=== COST OPTIMIZATION: IMAGE POST LIMITING ===")
    active_logger.info(f"Context: {context}")
    active_logger.info(f"Max image posts allowed: {max_image_posts}")
    
    # Import image detection function
    from server.curator_agent import extract_image_urls
    
    # Separate posts into image and text-only
    image_posts = []
    text_posts = []
    
    for post in candidate_posts:
        try:
            # Check if post has images
            image_urls = extract_image_urls(post)
            has_images = len(image_urls) > 0
            
            if has_images:
                image_posts.append(post)
            else:
                text_posts.append(post)
                
        except Exception as e:
            active_logger.warning(f"Error checking post for images: {str(e)}, treating as text-only")
            text_posts.append(post)
    
    original_image_count = len(image_posts)
    original_total = len(candidate_posts)
    
    active_logger.info(f"Original distribution: {len(text_posts)} text, {original_image_count} image posts")
    
    # Limit image posts for scheduled runs only
    if len(image_posts) > max_image_posts:
        # Keep the most recent image posts (assuming posts are roughly time-ordered)
        image_posts = image_posts[:max_image_posts]
        filtered_image_count = len(image_posts)
        
        active_logger.info(f"💰 AGGRESSIVE COST SAVINGS: Limited image posts from {original_image_count} to {filtered_image_count}")
        
        # Calculate cost savings
        posts_filtered = original_image_count - filtered_image_count
        cost_per_image_post = 0.00025  # Approximate cost per image post
        estimated_savings = posts_filtered * cost_per_image_post
        
        active_logger.info(f"💵 Estimated cost savings: ${estimated_savings:.4f} per generation")
        active_logger.info(f"📊 Final image post ratio: {(filtered_image_count / (len(text_posts) + filtered_image_count)) * 100:.1f}%")
        
        # Annual savings projection
        daily_savings = estimated_savings * 48  # 48 scheduled generations per day
        annual_savings = daily_savings * 365
        active_logger.info(f"📈 Projected daily savings: ${daily_savings:.2f}")
        active_logger.info(f"📈 Projected annual savings: ${annual_savings:.0f}")
        
    else:
        active_logger.info(f"✅ Image posts within limit ({original_image_count} ≤ {max_image_posts})")
    
    # Combine filtered results
    filtered_posts = text_posts + image_posts
    
    active_logger.info(f"Final distribution: {len(text_posts)} text, {len(image_posts)} image posts")
    active_logger.info(f"Total posts after limiting: {len(filtered_posts)} (was {original_total})")
    
    return filtered_posts

def filter_posts_background(job_id, candidate_posts, user_preferences, user_did, feed_id, exclude_replies=False, ranking_weights=None, alpha=0.3, is_incremental=False):
    """Background thread function to handle post filtering with Weighted Borda Count ranking"""
    from server.curator_agent import should_include_post, aggregate_rankings_weighted_borda
    from server.database import UserFeed, User, FeedSchedule, clean_job_lock
    from datetime import datetime, timezone
    
    
    # Get job logger for scheduled runs
    from server.scheduled_logger import scheduled_generation_logger
    job_logger = scheduled_generation_logger.get_job_logger(job_id)
    active_logger = job_logger if job_logger else logger
    
    try:
        # Set up ranking weights (default to balanced if not provided)
        if not ranking_weights:
            ranking_weights = {
                'relevance': 0.4,
                'popularity': 0.3,
                'recency': 0.3
            }
        
        active_logger.info(f"=== BORDA COUNT FEED GENERATION ===")
        active_logger.info(f"Using ranking weights: {ranking_weights}")
        active_logger.info(f"Processing {len(candidate_posts)} candidate posts")
        
        # ADDED: Early exit if no posts to process
        if len(candidate_posts) == 0:
            active_logger.warning("No candidate posts to process")

            try:
                with db.atomic():
                    user = User.get(User.did == user_did)

                    if is_incremental:
                        # INCREMENTAL: keep existing content; optionally touch metadata
                        try:
                            existing_feed = UserFeed.get((UserFeed.user == user) & (UserFeed.name == feed_id))
                            existing_data = existing_feed.get_posts()
                            if isinstance(existing_data, dict):
                                existing_data['generated_at'] = datetime.now(timezone.utc).isoformat()
                                existing_feed.posts_json = json.dumps(existing_data)
                                existing_feed.save()
                            active_logger.info("No new posts; kept existing feed content (incremental)")
                        except UserFeed.DoesNotExist:
                            # No existing feed — create empty so welcome post shows
                            feed_data = {
                                'posts': [],
                                'generated_at': datetime.now(timezone.utc).isoformat(),
                                'post_count': 0,
                                'ranking_method': 'weighted_borda_count_incremental',
                                'ranking_weights': ranking_weights,
                                'total_candidates': 0,
                                'filtered_candidates': 0,
                                'alpha': alpha
                            }
                            UserFeed.create(user=user, name=feed_id, posts_json=json.dumps(feed_data))
                            active_logger.info("No existing feed; created empty feed (incremental)")
                    else:
                        # FULL-REFRESH: previous behavior (write empty feed)
                        UserFeed.delete().where(
                            (UserFeed.user == user) & (UserFeed.name == feed_id)
                        ).execute()
                        feed_data = {
                            'posts': [],
                            'generated_at': datetime.now(timezone.utc).isoformat(),
                            'post_count': 0,
                            'ranking_method': 'weighted_borda_count',
                            'ranking_weights': ranking_weights,
                            'total_candidates': 0,
                            'filtered_candidates': 0,
                            'alpha': alpha
                        }
                        UserFeed.create(user=user, name=feed_id, posts_json=json.dumps(feed_data))
                        active_logger.info("Empty feed saved successfully (full-refresh)")
            except Exception as e:
                active_logger.error(f"Error handling no-candidates case: {str(e)}")

            # Complete the job with a clear message
            direct_update_job(job_id, {
                'status': 'completed',
                'progress': 100,
                'current_action': "No new posts found — keeping existing feed" if is_incremental else "Feed generation complete — no posts found"
            })

            return
        
        # Extract exclusion terms for simple text matching (backward compatibility)
        exclusion_terms = [excl['content'] for excl in user_preferences.get('exclusions', [])]

        # NOTE: Duplicate filtering now happens earlier in the pipeline (before curation)
        # This eliminates the need to load existing URIs here since duplicates are already removed
        existing_uris = set()  # Keep empty set for compatibility with existing logic below
        # Track the last time we sent an update
        last_update_time = time.time()
        update_interval = 2.0  # Send update at least every 2 seconds
        
        # Pre-filter posts for replies and exclusions
        filtered_posts = []
        total_posts = len(candidate_posts)
        
        active_logger.info(f"Starting pre-filtering of {total_posts} candidate posts")
        
        # Pre-filter posts for replies and exclusions
        for post_count, post in enumerate(candidate_posts, 1):
            current_time = time.time()
            
            # Send an update based on both post count AND time elapsed
            if post_count % 10 == 0 or (current_time - last_update_time) >= update_interval:
                # Continue Step 3 (Exclusions) progress from 70% to 85%
                progress = 70 + min(15, int((post_count / total_posts) * 15))
                direct_update_job(job_id, {
                    'progress': progress,
                    'current_action': "Pre-filtering posts"
                })
                
                last_update_time = current_time
            
            try:
                # Skip replies if exclude_replies is enabled
                if exclude_replies:
                    is_reply = (post.get('reply_parent') is not None or 
                               post.get('reply_root') is not None)
                    if is_reply:
                        active_logger.debug(f"Post excluded as reply: {post.get('text', '')[:100]}")
                        continue
                
                # In incremental mode, skip posts already present in the existing feed
                if is_incremental and post.get('uri') in existing_uris:
                    active_logger.debug(f"[INCREMENTAL] Skipping already-saved post: {post.get('uri')}")
                    continue

                # Skip posts that match exclusion terms (simple text matching first for performance)
                content = post.get('text', '').lower()
                should_exclude = any(term.lower() in content for term in exclusion_terms if term.strip())
                
                if should_exclude:
                    active_logger.debug(f"Post excluded due to simple exclusion term matching: {post.get('text', '')[:100]}")
                    continue
                
                # Add to filtered posts for Borda Count processing
                filtered_posts.append(post)
                    
            except Exception as e:
                active_logger.error(f"Error pre-filtering post {post_count}: {str(e)}")
                continue
        
        active_logger.info(f"Pre-filtering complete: {len(filtered_posts)} posts remain from {total_posts} candidates")
        
        # Apply Weighted Borda Count ranking
        direct_update_job(job_id, {
            'progress': 85,
            'current_action': "Applying Weighted Borda Count ranking"
        })
        
        # Use Borda Count aggregation (this does LLM filtering + ranking)
        # Pass context based on whether this is scheduled (incremental) or manual generation
        context = "scheduled" if is_incremental else "manual"
        final_posts = aggregate_rankings_weighted_borda(filtered_posts, user_preferences, ranking_weights, context)
        
        active_logger.info(f"Borda Count ranking complete: {len(final_posts)} posts ranked and filtered")
        
        # Log curator agent results for scheduled generations
        if is_incremental:
            active_logger.info(f"🤖 Curator agent processed {len(filtered_posts)} posts → curated {len(final_posts)} posts")
        
        # Take top posts (same cap as stored feed size)
        max_posts = min(MAX_STORED_FEED_POSTS, len(final_posts))
        final_posts = final_posts[:max_posts]
        
        active_logger.info(f"Selected top {len(final_posts)} posts by Borda Count ranking:")
        for i, post in enumerate(final_posts[:10]):  # Log top 10 for debugging
            post_preview = post.get('text', '')[:50] + "..." if post.get('text') else "No text"
            active_logger.info(f"  {i+1}. {post_preview}")
        
        # Final update - completing the feed
        direct_update_job(job_id, {
            'progress': 95,
            'current_action': "Finalizing your personalized feed"
        })
        
        # Store the filtered and ranked posts
        active_logger.info(f"Storing {len(final_posts)} Borda Count ranked posts")
        
        # Store results in database
        try:
            with db.atomic():
                user = User.get(User.did == user_did)
                
                if is_incremental:
                    # INCREMENTAL MODE: Prepend new posts so they appear at the top
                    try:
                        existing_feed = UserFeed.get((UserFeed.user == user) & (UserFeed.name == feed_id))
                        existing_data = existing_feed.get_posts()
                        existing_posts = existing_data.get('posts', []) if isinstance(existing_data, dict) else existing_data
                        existing_uris = {post['uri'] for post in existing_posts}
                        
                        # Filter out duplicates
                        new_posts = [post for post in final_posts if post['uri'] not in existing_uris]
                        # Place new content first to make changes visible on the first page
                        combined_posts = new_posts + existing_posts
                        
                        # Limit total feed size (keep the newest since newest are first)
                        if len(combined_posts) > MAX_STORED_FEED_POSTS:
                            combined_posts = combined_posts[:MAX_STORED_FEED_POSTS]
                            
                        active_logger.info(f"[INCREMENTAL] Adding {len(new_posts)} new posts to {len(existing_posts)} existing (total: {len(combined_posts)})")
                        final_posts = combined_posts
                        
                    except UserFeed.DoesNotExist:
                        # No existing feed, create new one
                        active_logger.info(f"[INCREMENTAL] No existing feed, creating with {len(final_posts)} posts")
                else:
                    # FULL REFRESH MODE: Replace entire feed (existing behavior)
                    active_logger.info(f"[FULL-REFRESH] Replacing feed with {len(final_posts)} posts")
                    UserFeed.delete().where(
                        (UserFeed.user == user) & 
                        (UserFeed.name == feed_id)
                    ).execute()
                
                # Create/Update feed with posts
                feed_data = {
                    'posts': final_posts,
                    'generated_at': datetime.now(timezone.utc).isoformat(),
                    'post_count': len(final_posts),
                    'ranking_method': f"weighted_borda_count{'_incremental' if is_incremental else ''}",
                    'ranking_weights': ranking_weights,  # Store the weights used
                    'total_candidates': total_posts,
                    'filtered_candidates': len(filtered_posts),
                    'alpha': alpha  # Keep for backward compatibility
                }
                
                if is_incremental:
                    # Update existing or create new
                    try:
                        existing_feed = UserFeed.get((UserFeed.user == user) & (UserFeed.name == feed_id))
                        existing_feed.posts_json = json.dumps(feed_data)
                        existing_feed.save()
                    except UserFeed.DoesNotExist:
                        UserFeed.create(
                            user=user,
                            name=feed_id,
                            posts_json=json.dumps(feed_data)
                        )
                else:
                    # Create new (after deletion above)
                    UserFeed.create(
                        user=user,
                        name=feed_id,  # Use actual feed_id instead of hardcoded 'personal'
                        posts_json=json.dumps(feed_data)
                    )
                
            active_logger.info(f"Feed saved successfully with {len(final_posts)} Borda Count ranked posts")
        except Exception as e:
            active_logger.error(f"Error saving feed: {str(e)}")
            raise e
        
        # Job complete
        weights_str = f"R:{ranking_weights['relevance']:.1f} P:{ranking_weights['popularity']:.1f} F:{ranking_weights['recency']:.1f}"
        direct_update_job(job_id, {
            'status': 'completed',
            'progress': 100,
            'current_action': f"Feed generated with {len(final_posts)} posts (Borda Count: {weights_str})"
        })

        try:
            from server.email_digest_service import (
                collect_posts_for_digest, refresh_digest_engagement, send_feed_live_email,
            )
            from server.database import UserFeeds as _UserFeeds
            feed_row = _UserFeeds.get_or_none((_UserFeeds.id == feed_id) & (_UserFeeds.user == user))
            if feed_row and feed_row.digest_subscribed:
                added = collect_posts_for_digest(user_did, feed_id)
                refresh_digest_engagement(user_did, feed_id, batch_size=200)
                if not feed_row.feed_live_email_sent:
                    send_feed_live_email(user_did, feed_id)
                active_logger.info(f"[Digest] Collected {added} posts into digest window for feed {feed_id}")
        except Exception as digest_err:
            active_logger.warning(f"[Digest] post-generation hook failed (non-fatal): {digest_err}")
        
        clean_job_lock(job_id)
        active_logger.info(f"Borda Count feed generation completed for job {job_id} with weights: {weights_str}")
        
    except Exception as e:
        active_logger.error(f"Error in background filtering: {e}")
        
        # Send error update
        direct_update_job(job_id, {
            'status': 'failed',
            'error_message': str(e)
        })
        
        clean_job_lock(job_id)

def generate_feed_background(job_id, user_did, feed_id, ranking_weights=None, is_incremental=False):
    """Background thread function to handle feed generation with Weighted Borda Count ranking"""
    import logging
    from datetime import datetime
    from server.database import User, UserFeed, FeedSchedule, clean_job_lock
    
    logger = logging.getLogger(__name__)

    # Create dedicated logger for scheduled runs
    job_logger = None
    if is_incremental:  # Only for scheduled runs
        try:
            from server.database import User
            user = User.get(User.did == user_did)
            user_handle = getattr(user, 'handle', 'unknown')
            job_logger = scheduled_generation_logger.create_job_logger(
                job_id, user_did, feed_id, is_incremental
            )
            job_logger.info(f"User Handle: {user_handle}")
        except Exception as e:
            logger.error(f"Failed to create job logger: {e}")

    # Use job logger for scheduled runs, regular logger for manual runs
    active_logger = job_logger if job_logger else logger
    
    # Enhanced logging for incremental vs full generation 
    generation_mode = "INCREMENTAL" if is_incremental else "FULL-REFRESH"
    active_logger.info(f"Starting {generation_mode} Borda Count feed generation for user {user_did}, feed {feed_id}")
    if ranking_weights:
        active_logger.info(f"Using custom ranking weights: {ranking_weights}")
    else:
        active_logger.info(f"Using default ranking weights")
    
    try:
        # Get user object
        user = User.get(User.did == user_did)
        
        # Get user credentials: prefer stored app password, then OAuth session
        user_credentials = None
        try:
            if user.handle and user.bluesky_password:
                from server.encryption import decrypt_value
                user_credentials = {
                    'handle': user.handle,
                    'password': decrypt_value(user.bluesky_password)
                }
                active_logger.info(f"Found app-password credentials for user {user_did}")
            else:
                from server.bsky_client import has_oauth_session
                if has_oauth_session(user_did):
                    user_credentials = {'user_did': user_did}
                    active_logger.info(f"[AUTH-PATH] Feed gen: using OAuth session for {user_did}")
                else:
                    active_logger.info(f"No per-user credentials for {user_did}; will use service account")
        except Exception as e:
            active_logger.warning(f"Error checking credentials for user {user_did}: {e}")
        
        # ===== STEP 1: COLLECTION (0-40%) =====
        direct_update_job(job_id, {
            'status': 'processing',
            'progress': 5,
            'current_action': "Collecting posts from your sources"
        })
        
        # Get user preferences and sources using ORM
        preferences = {}
        configured_sources = []
        exclude_replies = False  # Default to include replies
        try:
            from server.database import UserFeeds, FeedSources
            target_feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
            preferences = target_feed.get_preferences()
            
            # Fetch configured sources for this feed (only enabled ones)
            sources_query = FeedSources.get_enabled_sources(target_feed)
            for source in sources_query:
                configured_sources.append({
                    'type': source.source_type,
                    'label': source.source_label,
                    'config': source.get_config()
                })
            
            active_logger.info(f"Retrieved preferences for feed {feed_id} for user {user_did}")
            active_logger.info(f"Retrieved {len(configured_sources)} configured sources for feed {feed_id}")
            
            # Get active exclusions from feed preferences (only enabled ones)
            exclusion_terms = [excl['content'] for excl in target_feed.get_enabled_exclusions()]
            active_logger.info(f"Retrieved {len(exclusion_terms)} active exclusions for feed {feed_id}")
            
            # Get reply inclusion setting from feed preferences (inverted logic)
            include_replies = preferences.get('include_replies', True)
            exclude_replies = not include_replies
            active_logger.info(f"Reply inclusion setting for feed {feed_id}: {include_replies}, excluding: {exclude_replies}")
            
            # Extract ranking weights from feed preferences if not provided
            if not ranking_weights and preferences:
                relevance_weight = preferences.get('relevance_weight')
                popularity_weight = preferences.get('popularity_weight')
                recency_weight = preferences.get('recency_weight')
                
                if relevance_weight is not None and popularity_weight is not None and recency_weight is not None:
                    ranking_weights = {
                        'relevance': relevance_weight,
                        'popularity': popularity_weight,
                        'recency': recency_weight
                    }
                    active_logger.info(f"Extracted ranking weights from feed preferences: {ranking_weights}")
                else:
                    active_logger.info(f"Ranking weights not found in preferences, using defaults")
        except UserFeeds.DoesNotExist:
            active_logger.warning(f"No preferences found for feed {feed_id}, using defaults")
            exclusion_terms = []
        
        # Create feed plan using planner agent with configured sources
        direct_update_job(job_id, {
            'progress': 20,
            'current_action': "Processing your sources"
        })
        
        from server.planner_agent import create_feed_plan
        plan = create_feed_plan(preferences, configured_sources=configured_sources)
        
        # Execute plan to collect posts
        direct_update_job(job_id, {
            'progress': 30,
            'current_action': "Gathering content from your configured sources"
        })
        
        from server.explorer_agent import execute_plan
        candidate_posts = execute_plan(plan, limit=1000, user_credentials=user_credentials)
        active_logger.info(f"execute_plan completed, got {len(candidate_posts)} posts")
        
        # INCREMENTAL MODE: Filter to only new posts since last generation
        if is_incremental:
            last_generation_time = get_last_generation_time(user_did, feed_id)
            if last_generation_time:
                original_count = len(candidate_posts)
                candidate_posts = [
                    post for post in candidate_posts 
                    if is_newer_than(post.get('created_at', ''), last_generation_time)
                ]
                active_logger.info(f"[INCREMENTAL] Filtered to {len(candidate_posts)} posts newer than {last_generation_time} (was {original_count})")
            else:
                active_logger.info(f"[INCREMENTAL] No previous generation found, processing all {len(candidate_posts)} posts")
        else:
            active_logger.info(f"[FULL-REFRESH] Processing all {len(candidate_posts)} posts")
        
        # ADDED: Log if we got 0 posts from execute_plan
        if len(candidate_posts) == 0:
            active_logger.warning(f"[PIPELINE-DEBUG] execute_plan returned 0 posts! This might indicate:")
            active_logger.warning(f"[PIPELINE-DEBUG] - No configured sources")
            active_logger.warning(f"[PIPELINE-DEBUG] - API connectivity issues")
            active_logger.warning(f"[PIPELINE-DEBUG] - Authentication problems")
            active_logger.warning(f"[PIPELINE-DEBUG] - All sources returned empty results")
        
        # Apply 96-hour time filtering after collection
        from server.data_filter import filter_posts_by_recency
        candidate_posts = filter_posts_by_recency(candidate_posts, hours=96)
        active_logger.info(f"[TIME-FILTER] After 96-hour filtering: {len(candidate_posts)} posts remain")
        
        # ADDED: Log if time filtering removed all posts
        if len(candidate_posts) == 0:
            active_logger.warning(f"[PIPELINE-DEBUG] Time filtering removed ALL posts! This might indicate:")
            active_logger.warning(f"[PIPELINE-DEBUG] - All posts are older than 96 hours")
            active_logger.warning(f"[PIPELINE-DEBUG] - Timestamp parsing issues")
            active_logger.warning(f"[PIPELINE-DEBUG] - Clock synchronization problems")
        
        # COST OPTIMIZATION: Limit image posts to control AI processing costs
        candidate_posts = limit_image_posts(candidate_posts, is_incremental, active_logger)
        active_logger.info(f"[COST-FILTER] After image limiting: {len(candidate_posts)} posts remain")
        
                # EARLY DUPLICATE FILTERING: Remove posts that already exist in the feed BEFORE curation
        if is_incremental and len(candidate_posts) > 0:
            try:
                user = User.get(User.did == user_did)
                try:
                    existing_feed = UserFeed.get((UserFeed.user == user) & (UserFeed.name == feed_id))
                    existing_data = existing_feed.get_posts()
                    existing_posts = existing_data.get('posts', []) if isinstance(existing_data, dict) else existing_data
                    existing_uris = {p.get('uri') for p in existing_posts if isinstance(p, dict) and p.get('uri')}
                    
                    if existing_uris:
                        active_logger.info(f"🔍 [DEBUG] === STARTING OPTIMIZATION ===")
                        active_logger.info(f"🔍 [DEBUG] Found {len(existing_uris)} existing URIs in feed")
                        
                        original_count = len(candidate_posts)
                        active_logger.info(f"🔍 [DEBUG] Processing {original_count} candidate posts")
                        
                        # HARD TIMESTAMP CUTOFF: Find the most recent post in existing feed
                        most_recent_timestamp = None
                        if existing_posts:
                            # Get timestamps from existing posts and find the most recent
                            existing_timestamps = []
                            for post in existing_posts:
                                if isinstance(post, dict) and post.get('created_at'):
                                    try:
                                        from dateutil import parser
                                        timestamp = parser.parse(post['created_at'])
                                        existing_timestamps.append(timestamp)
                                    except Exception:
                                        continue
                            
                            if existing_timestamps:
                                most_recent_timestamp = max(existing_timestamps)
                                active_logger.info(f"[TIMESTAMP-CUTOFF] Most recent post in feed: {most_recent_timestamp}")
                        
                        # Filter by both URI duplicates AND timestamp cutoff
                        duplicate_filtered = 0
                        timestamp_filtered = 0
                        
                        if most_recent_timestamp:
                            filtered_posts = []
                            for post in candidate_posts:
                                # Skip duplicates
                                if post.get('uri') in existing_uris:
                                    duplicate_filtered += 1
                                    continue
                                
                                # Check if post is newer than most recent in feed
                                try:
                                    from dateutil import parser
                                    post_timestamp = parser.parse(post.get('created_at', ''))
                                    if post_timestamp > most_recent_timestamp:
                                        filtered_posts.append(post)
                                    else:
                                        timestamp_filtered += 1
                                        active_logger.debug(f"[TIMESTAMP-CUTOFF] Skipping older post: {post.get('created_at')} <= {most_recent_timestamp}")
                                except Exception:
                                    # If we can't parse timestamp, include the post to be safe
                                    filtered_posts.append(post)
                            
                            candidate_posts = filtered_posts
                        else:
                            # No timestamp cutoff possible, just filter duplicates
                            candidate_posts = [
                                post for post in candidate_posts 
                                if post.get('uri') not in existing_uris
                            ]
                            duplicate_filtered = original_count - len(candidate_posts)
                        
                        total_filtered = duplicate_filtered + timestamp_filtered
                        

                        # COMPREHENSIVE DEBUG RESULTS - Show actual filtering results
                        active_logger.info(f"🔍 [DEBUG] === OPTIMIZATION RESULTS ===")
                        active_logger.info(f"🔍 [DEBUG] Original candidate posts: {original_count}")
                        active_logger.info(f"🔍 [DEBUG] Duplicate posts filtered: {duplicate_filtered}")
                        active_logger.info(f"🔍 [DEBUG] Posts older than most recent filtered: {timestamp_filtered}")
                        active_logger.info(f"🔍 [DEBUG] Total posts filtered: {total_filtered}")
                        active_logger.info(f"🔍 [DEBUG] Posts remaining for LLM processing: {len(candidate_posts)}")
                        
                        if total_filtered > 0:
                            estimated_time_saved = total_filtered * 1.0  # ~1 second per LLM call
                            active_logger.info(f"🔍 [DEBUG] Estimated time saved: {estimated_time_saved:.1f} seconds")
                            active_logger.info(f"🔍 [DEBUG] LLM API calls avoided: {total_filtered}")
                        
                        active_logger.info(f"🔍 [DEBUG] === END OPTIMIZATION ===")
                        active_logger.info(f"[SMART-FILTERING] Results from {original_count} candidates:")
                        active_logger.info(f"  - Duplicate posts filtered: {duplicate_filtered}")
                        active_logger.info(f"  - Posts older than most recent filtered: {timestamp_filtered}")
                        active_logger.info(f"  - Total filtered: {total_filtered}")
                        active_logger.info(f"  - Remaining for curation: {len(candidate_posts)}")
                        
                        # Performance impact logging
                        if timestamp_filtered > 0:
                            estimated_time_saved = timestamp_filtered * 1.0  # ~1 second per LLM call
                            active_logger.info(f"[PERFORMANCE] Estimated time saved: {estimated_time_saved:.1f} seconds ({timestamp_filtered} LLM calls avoided)")
                        
                        # Update progress to reflect smart filtering
                        progress_message = f"Filtered {total_filtered} posts ({duplicate_filtered} duplicates, {timestamp_filtered} too old), {len(candidate_posts)} remaining"
                        direct_update_job(job_id, {
                            'progress': 35,
                            'current_action': progress_message
                        })
                    else:
                        active_logger.info(f"[EARLY-DEDUPE] No existing posts found, processing all {len(candidate_posts)} posts")
                        
                except UserFeed.DoesNotExist:
                    active_logger.info("[EARLY-DEDUPE] No existing feed found, processing all posts")
            except Exception as e:
                active_logger.warning(f"[EARLY-DEDUPE] Error loading existing feed: {str(e)}, continuing with all posts")

        # EARLY EXIT: If no new posts to process after deduplication
        if len(candidate_posts) == 0:
            active_logger.info("[EARLY-EXIT] No new posts to process after deduplication, completing job quickly")
            
            # Update job to completion
            direct_update_job(job_id, {
                'status': 'completed',
                'progress': 100,
                'current_action': "No new posts found - feed is up to date"
            })
            
            clean_job_lock(job_id)
            return

        # Finalize job logger for scheduled runs
        if job_logger:
            scheduled_generation_logger.finalize_job_logger(job_id, success=True)
        
        # ===== STEP 2: PREFERENCES (40-70%) =====
        direct_update_job(job_id, {
            'progress': 40,
            'current_action': "Prioritizing content you want to see"
        })
        
        # Add delay to make this step visible
        time.sleep(1.5)
        
        # Simulate preference-based prioritization work
        direct_update_job(job_id, {
            'progress': 55,
            'current_action': "Applying your content preferences"
        })
        
        # Add another delay to keep this step active longer
        time.sleep(1.5)
        
        # ===== STEP 3: EXCLUSIONS (70-100%) =====
        direct_update_job(job_id, {
            'progress': 70,
            'current_action': "Filtering out unwanted content"
        })
        
        # Launch filtering in a background thread
        alpha = 0.3  # Keep for backward compatibility
        thread = threading.Thread(
            target=filter_posts_background,
            args=(job_id, candidate_posts, preferences, user.did, feed_id, exclude_replies, ranking_weights, alpha, is_incremental)
        )
        thread.daemon = True
        thread.start()
        
        # Main thread returns, background thread handles filtering
        active_logger.info(f"Started background filtering for job {job_id}")
            
    except BlueskyAuthRequired as e:
        active_logger.warning(f"Feed generation aborted, Bluesky re-auth required: {e}")
        try:
            direct_update_job(job_id, {
                'status': 'failed',
                'error_message': 'auth_required',
            })
        except Exception as update_error:
            active_logger.error(f"Error updating job status: {update_error}")
        raise

    except Exception as e:
        active_logger.error(f"Error in feed generation: {e}")
        
        try:
            # Update job status to failed with direct SQL
            direct_update_job(job_id, {
                'status': 'failed',
                'error_message': str(e)
            })
                
            # Send error update
            # Try to fetch current job data to include progress if available
            job_data = None
            try:
                job_data = direct_get_job(job_id)
            except Exception:
                job_data = None
        except Exception as update_error:
            active_logger.error(f"Error updating job status: {update_error}")
            
            
def calculate_next_run_time(time_str, days_of_week, timezone_str='UTC'):
    """Calculate the next run time based on schedule settings with timezone support"""
    # Parse time string (HH:MM)
    hour, minute = map(int, time_str.split(':'))
    
    # Parse days of week
    days = days_of_week.split(',')
    day_indices = []
    day_map = {'mon': 0, 'tue': 1, 'wed': 2, 'thu': 3, 'fri': 4, 'sat': 5, 'sun': 6}
    
    for day in days:
        if day in day_map:
            day_indices.append(day_map[day])
    
    # If no valid days, use all days
    if not day_indices:
        day_indices = list(range(7))
    
    # Get current time in the specified timezone
    try:
        user_tz = pytz.timezone(timezone_str)
    except pytz.exceptions.UnknownTimeZoneError:
        logger.warning(f"Unknown timezone: {timezone_str}, falling back to UTC")
        user_tz = pytz.UTC
    
    # Get current time in user's timezone
    now_utc = datetime.now(timezone.utc).replace(tzinfo=pytz.UTC)
    now_user_tz = now_utc.astimezone(user_tz)
    today_index = now_user_tz.weekday()
    
    # If it's before the scheduled time today and today is in the days list,
    # schedule for today
    if now_user_tz.hour < hour or (now_user_tz.hour == hour and now_user_tz.minute < minute):
        if today_index in day_indices:
            next_run_user_tz = now_user_tz.replace(hour=hour, minute=minute, second=0, microsecond=0)
            # Convert back to UTC for storage
            next_run_utc = next_run_user_tz.astimezone(pytz.UTC).replace(tzinfo=None)
            return next_run_utc
    
    # Find the next day to run
    for i in range(1, 8):
        next_day_index = (today_index + i) % 7
        if next_day_index in day_indices:
            days_to_add = i
            break
    else:
        # This shouldn't happen if day_indices is not empty
        days_to_add = 1
    
    # Calculate next run time in user's timezone
    next_run_user_tz = now_user_tz + timedelta(days=days_to_add)
    next_run_user_tz = next_run_user_tz.replace(hour=hour, minute=minute, second=0, microsecond=0)
    
    # Convert back to UTC for storage
    next_run_utc = next_run_user_tz.astimezone(pytz.UTC).replace(tzinfo=None)
    return next_run_utc 
