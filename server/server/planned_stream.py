import os
import json
import time
import threading
from collections import defaultdict
from datetime import datetime
from typing import Set, Dict, Any, Optional

from server import config
from server.logger import logger
from server.planner_agent import create_feed_plan
from server.explorer_agent import execute_plan
from server.user_stream import run as run_user_stream

# Track processed post URIs to avoid duplicates
processed_uris: Set[str] = set()
last_refresh_time = 0
refresh_interval = 1800  # 30 minutes in seconds
retry_count = 0
max_retries = 3

def _load_content_profile():
    """Load the content profile from JSON file"""
    try:
        profile_path = config.CONTENT_PROFILE_PATH
        if not profile_path or not os.path.exists(profile_path):
            logger.error(f"Content profile not found at {profile_path}")
            return None
            
        with open(profile_path, 'r') as f:
            profile = json.load(f)
            
        logger.info(f"Loaded content profile from {profile_path}")
        logger.info(f"CONTENT PROFILE: {json.dumps(profile, indent=2)}")
        return profile
    except Exception as e:
        logger.error(f"Error loading content profile: {str(e)}")
        return None

def _generate_and_execute_plan():
    """Generate a plan using the planner agent and execute it with the explorer"""
    global retry_count
    
    try:
        # Load content profile
        profile = _load_content_profile()
        if not profile:
            return []
            
        # Generate plan from profile
        logger.info("Generating content plan...")
        plan = create_feed_plan(profile)
        logger.info(f"GENERATED PLAN: {json.dumps(plan, indent=2)}")
        
        # Execute plan to get posts
        logger.info(f"Executing plan with {len(plan)} actions...")
        posts = execute_plan(plan, limit=500)
        
        logger.info(f"Plan execution complete. Found {len(posts)} posts.")
        logger.info(f"CANDIDATE POSTS (first 5): {json.dumps([{k: v for k, v in post.items() if k in ['uri', 'text', 'author']} for post in posts[:5]], indent=2)}")
        logger.info(f"Total candidate posts: {len(posts)}")
        retry_count = 0  # Reset retry count on success
        return posts
    except Exception as e:
        logger.error(f"Error in plan generation and execution: {str(e)}")
        retry_count += 1
        return []

def _process_posts_batch(posts, callback):
    """Process posts and send to the operations callback"""
    global processed_uris
    
    # Convert posts to the format expected by operations_callback
    operations = defaultdict(lambda: {'created': [], 'deleted': []})
    
    new_posts = []
    logger.info(f"Processing batch of {len(posts)} posts")
    
    for post in posts:
        # Skip already processed posts
        if post['uri'] in processed_uris:
            continue
            
        # Convert to format expected by operations_callback
        if 'author' in post and 'text' in post:
            # Create a structure that mimics the firehose format
            created_post = {
                'uri': post['uri'],
                'cid': post['cid'],
                'author': post['author']['did'] if isinstance(post['author'], dict) else post['author'],
                'record': type('PostRecord', (), {
                    'text': post['text'],
                    'created_at': post.get('created_at', datetime.now().isoformat()),
                    'reply': type('Reply', (), {
                        'root': type('Root', (), {'uri': post.get('reply_root')}) if post.get('reply_root') else None,
                        'parent': type('Parent', (), {'uri': post.get('reply_parent')}) if post.get('reply_parent') else None,
                    }) if post.get('reply_root') or post.get('reply_parent') else None,
                    'embed': None
                })
            }
            
            new_posts.append(created_post)
            processed_uris.add(post['uri'])
    
    if new_posts:
        # Create a simple, safe representation for logging
        try:
            log_data = []
            for p in new_posts[:5]:
                log_data.append({
                    'uri': p['uri'],
                    # Don't try to access record.text
                    'text_preview': '(Post content available)'
                })
            logger.info(f"FINAL CURATED POSTS (first 5): {json.dumps(log_data, indent=2)}")
        except Exception as e:
            logger.warning(f"Error creating log data: {str(e)}")
        
        operations['app.bsky.feed.post']['created'] = new_posts
        callback(operations)
        logger.info(f"Processed {len(new_posts)} new posts through operations callback")
    
    return len(new_posts)

def _refresh_content(callback, stop_event):
    """Refresh content by generating a new plan and executing it"""
    global last_refresh_time, retry_count
    
    current_time = time.time()
    if current_time - last_refresh_time < refresh_interval:
        return  # Not time to refresh yet
    
    logger.info("=== STARTING CONTENT REFRESH CYCLE ===")
    posts = _generate_and_execute_plan()
    
    if posts:
        # Process the posts
        processed = _process_posts_batch(posts, callback)
        logger.info(f"=== REFRESH CYCLE COMPLETE: Processed {processed} new posts ===")
        last_refresh_time = time.time()
    elif retry_count >= max_retries:
        logger.warning(f"Failed to get posts after {retry_count} attempts. Falling back to user stream.")
        run_user_stream("fallback", callback, stop_event)
    else:
        logger.warning(f"Refresh cycle failed. Attempt {retry_count} of {max_retries}.")
        # Wait a bit before retrying
        time.sleep(10)

def _run_planned_stream(name, operations_callback, stream_stop_event=None):
    """Run the planned stream in a loop"""
    global last_refresh_time
    
    logger.info("Starting planned stream...")
    
    # Initial content load
    _refresh_content(operations_callback, stream_stop_event)
    
    # Continuous refresh loop
    while stream_stop_event is None or not stream_stop_event.is_set():
        try:
            # Check if it's time to refresh
            _refresh_content(operations_callback, stream_stop_event)
            
            # Sleep to avoid busy waiting
            time.sleep(10)
        except Exception as e:
            logger.error(f"Error in planned stream: {str(e)}")
            time.sleep(30)  # Wait longer after an error

def run(name, operations_callback, stream_stop_event=None):
    """Run the planned feed stream (matches interface with other stream modules)"""
    _run_planned_stream(name, operations_callback, stream_stop_event) 