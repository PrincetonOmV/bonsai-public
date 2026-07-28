import time
import threading
from collections import defaultdict

from atproto import models

from server import config
from server.logger import logger
from server.database import Post
from server.bsky_client import get_authenticated_client, reset_client_cache

def _convert_to_ops_format(timeline_posts):
    """Convert timeline posts to the same format as the firehose operations"""
    operations = defaultdict(lambda: {'created': [], 'deleted': []})
    
    logger.debug(f"Processing {len(timeline_posts)} timeline posts")
    
    for feed_view in timeline_posts:
        try:
            post = feed_view.post
            
            # Skip if we don't have the necessary data
            if not hasattr(post, 'record'):
                logger.debug(f"Skipping post without record attribute")
                continue
                
            if not hasattr(post, 'uri') or not hasattr(post, 'cid'):
                logger.debug(f"Skipping post without uri or cid")
                continue
            
            # Create the same structure as firehose data
            record = post.record
            create_info = {
                'uri': post.uri,
                'cid': post.cid,
                'author': post.author.did if hasattr(post.author, 'did') else post.author.handle
            }
            
            operations[models.ids.AppBskyFeedPost]['created'].append({
                'record': record,
                **create_info
            })
            
        except Exception as e:
            logger.error(f"Error processing timeline post: {e}")
    
    logger.debug(f"Converted {len(operations[models.ids.AppBskyFeedPost]['created'])} posts to ops format")
    return operations

def fetch_user_timeline(callback, stop_event=None):
    """
    Fetch posts from the user's timeline and process them similar to the firehose
    """
    client = None
    last_fetch_time = 0
    
    while stop_event is None or not stop_event.is_set():
        try:
            if client is None:
                reset_client_cache()
                client = get_authenticated_client()
                logger.info("Bluesky client connected for user timeline")
            
            # Fetch timeline (limit the rate to once per minute)
            current_time = time.time()
            if current_time - last_fetch_time >= 60:  # fetch once per minute
                logger.debug("Fetching user timeline")
                
                # Get the user's follows feed with reverse-chronological sorting
                # This ensures we get posts from accounts the user follows
                try:
                    timeline = client.app.bsky.feed.get_timeline(params={
                        "limit": 100,
                        "algorithm": "reverse-chronological"  # Get raw chronological feed
                    })
                    logger.debug("Successfully fetched reverse-chronological timeline")
                except Exception as e:
                    logger.error(f"Error fetching reverse-chronological timeline: {e}")
                    
                    # Fall back to default timeline if reverse-chronological fails
                    timeline = client.app.bsky.feed.get_timeline(params={"limit": 100})
                    logger.debug("Fell back to default timeline")
                
                logger.debug(f"Received {len(timeline.feed) if hasattr(timeline, 'feed') else 'unknown'} posts")
                
                # Convert to operations format
                operations = _convert_to_ops_format(timeline.feed)
                
                # Process with the same callback as firehose
                callback(operations)
                
                last_fetch_time = current_time
            
            # Sleep to avoid busy waiting
            time.sleep(10)
            
        except Exception as e:
            logger.error(f"Error fetching user timeline: {e}")
            # Print more detailed error information
            import traceback
            logger.error(traceback.format_exc())
            client = None  # Reset client to force reconnect
            time.sleep(30)  # Wait a bit before retrying

def run(name, operations_callback, stream_stop_event=None):
    """
    Run the user timeline fetcher (same interface as data_stream.run)
    """
    fetch_user_timeline(operations_callback, stream_stop_event) 