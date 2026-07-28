from datetime import datetime
from typing import Optional

from server import config
from server.database import User, UserFeed, UserFeeds
from server.logger import logger

# Define the URI for user feed
uri = f'at://{config.SERVICE_DID}/app.bsky.feed.generator/user-feed'

# Welcome post to show for all scenarios (new users and users with no content)
# Format should be at://did:plc:{didcode}/app.bsky.feed.post/{postid}
WELCOME_POST_URI = "at://did:plc:jfw3qnnuwdqolwk3kxrfbkpq/app.bsky.feed.post/3ltwyqvpma22i"

# Use the same post for both scenarios
DEFAULT_POST_URI = WELCOME_POST_URI
NEW_USER_POST_URI = WELCOME_POST_URI

# First post to always show in successful feeds (when there are posts)
FIRST_POST_URI = "at://did:plc:jfw3qnnuwdqolwk3kxrfbkpq/app.bsky.feed.post/3ltwyy2ol4k2i"

def handler(user_did: str, cursor: Optional[str], limit: int) -> dict:
    """
    Get posts from a user's personalized feed
    
    Args:
        user_did: User DID
        cursor: Pagination cursor
        limit: Maximum number of posts to return
        
    Returns:
        Dictionary with feed posts and cursor
    """
    try:
        logger.info(f"Retrieving feed for user {user_did}")
        logger.info(f"Default welcome post URI is: {DEFAULT_POST_URI}")
        logger.info(f"New user welcome post URI is: {NEW_USER_POST_URI}")
        
        # Check if user exists in our system
        try:
            user = User.get(User.did == user_did)
            logger.info(f"Found user {user_did} in system")
        except User.DoesNotExist:
            logger.error(f"User {user_did} not found in system")
            # Show new user welcome post for users without accounts
            welcome_response = {
                'feed': [{'post': NEW_USER_POST_URI}]
            }
            logger.info(f"User not found, returning new user welcome response")
            return welcome_response
        
        # Find user's active feed
        active_feed = UserFeeds.get_active_feed(user)
        if not active_feed:
            logger.warning(f"No active feed found for user {user_did}")
            # Show welcome post for users without active feeds
            welcome_response = {
                'feed': [{'post': DEFAULT_POST_URI}]
            }
            logger.info(f"No active feed found, returning welcome response")
            return welcome_response
        
        logger.info(f"Found active feed: {active_feed.id} (name: {active_feed.name}) for user {user_did}")
        
        # Look for generated content for this active feed
        # Try both the feed_id and legacy "personal" name for backward compatibility
        try:
            user_feed = UserFeed.select().where(
                (UserFeed.user == user) & 
                ((UserFeed.name == active_feed.id) | (UserFeed.name == 'personal'))
            ).order_by(UserFeed.updated_at.desc()).first()
            
            if not user_feed:
                logger.warning(f"No generated content found for active feed {active_feed.id} or legacy 'personal' feed")
                welcome_response = {
                    'feed': [{'post': DEFAULT_POST_URI}]
                }
                logger.info(f"No generated content found, returning welcome response")
                return welcome_response
                
            logger.info(f"Found generated content for feed name: {user_feed.name}")
            
        except Exception as e:
            logger.error(f"Error looking up generated content: {str(e)}")
            welcome_response = {
                'feed': [{'post': DEFAULT_POST_URI}]
            }
            logger.info(f"Error looking up content, returning welcome response")
            return welcome_response
        
        # Get posts from the feed
        feed_data = user_feed.get_posts()
        logger.info(f"Retrieved feed data of type: {type(feed_data)}")
        
        # Handle different feed data formats
        posts = []
        if isinstance(feed_data, dict):
            # New format: {"posts": [...], "generated_at": "...", "post_count": N}
            if 'posts' in feed_data:
                posts = feed_data['posts']
                logger.info(f"Extracted {len(posts)} posts from new feed format")
            else:
                logger.warning(f"Feed data is dict but missing 'posts' key: {list(feed_data.keys())}")
        elif isinstance(feed_data, list):
            # Legacy format: direct list of posts
            posts = feed_data
            logger.info(f"Using {len(posts)} posts from legacy feed format")
        else:
            logger.warning(f"Unexpected feed data format: {type(feed_data)}")
            posts = []
        
        # If feed exists but is empty, show the regular welcome post
        if not posts:
            logger.info(f"User feed exists but is empty, showing welcome post")
            welcome_response = {
                'feed': [{'post': DEFAULT_POST_URI}]
            }
            logger.info(f"Returning welcome response for empty feed")
            return welcome_response
        
        # Handle pagination
        start = 0
        if cursor:
            try:
                start = int(cursor)
            except ValueError:
                logger.warning(f"Invalid cursor format: {cursor}")
                start = 0
                
        end = start + limit
        current_posts = posts[start:end]
        logger.info(f"Returning posts {start} to {end} (total available: {len(posts)})")
        
        # Create feed items
        feed = []
        
        # Always add the first post as the very first item when there are posts
        if current_posts:
            feed.append({
                'post': FIRST_POST_URI
            })
            logger.info(f"Added first post to feed: {FIRST_POST_URI}")
        
        for post in current_posts:
            if isinstance(post, dict) and 'uri' in post:
                feed.append({
                    'post': post['uri']
                })
            elif isinstance(post, str):
                # Handle case where post might just be a URI string
                feed.append({
                    'post': post
                })
            else:
                logger.warning(f"Unexpected post format in feed: {type(post)} - {post}")
                
        # Create response
        response = {
            'feed': feed
        }
        
        # Add cursor if there are more posts
        if end < len(posts):
            response['cursor'] = str(end)
            logger.info(f"Added cursor for next page: {end}")
            
        logger.info(f"Returning {len(feed)} posts for user {user_did}")
        return response
            
    except Exception as e:
        logger.error(f"Error getting user feed: {str(e)}")
        # Even on error, show welcome post rather than empty feed
        welcome_response = {
            'feed': [{'post': DEFAULT_POST_URI}]
        }
        logger.info(f"Error occurred, returning welcome response: {welcome_response}")
        return welcome_response 