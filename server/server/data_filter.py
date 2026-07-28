import datetime
import json
from collections import defaultdict

from atproto import models

from server import config
from server.logger import logger
from server.database import db, Post
from server.curator_agent import should_include_post


def is_archive_post(record: 'models.AppBskyFeedPost.Record') -> bool:
    # Sometimes users will import old posts from Twitter/X which con flood a feed with
    # old posts. Unfortunately, the only way to test for this is to look an old
    # created_at date. However, there are other reasons why a post might have an old
    # date, such as firehose or firehose consumer outages. It is up to you, the feed
    # creator to weigh the pros and cons, amd and optionally include this function in
    # your filter conditions, and adjust the threshold to your liking.
    #
    # See https://github.com/MarshalX/bluesky-feed-generator/pull/21

    archived_threshold = datetime.timedelta(days=1)
    created_at = datetime.datetime.fromisoformat(record.created_at)
    now = datetime.datetime.now(datetime.UTC)

    return now - created_at > archived_threshold


def should_ignore_post(created_post: dict) -> bool:
    record = created_post['record']
    uri = created_post['uri']

    if config.IGNORE_ARCHIVED_POSTS and is_archive_post(record):
        logger.debug(f'Ignoring archived post: {uri}')
        return True

    if config.IGNORE_REPLY_POSTS and record.reply:
        logger.debug(f'Ignoring reply post: {uri}')
        return True

    return False


def add_posts_to_database(posts_to_create):
    """Add a batch of posts to the database"""
    if not posts_to_create:
        return
        
    logger.info(f"=== DATA FILTER: DATABASE ADD ===")
    logger.info(f"Adding batch of {len(posts_to_create)} posts to database")
    try:
        with db.atomic():
            for post_dict in posts_to_create:
                logger.debug(f"Adding post to feed: {post_dict['uri']}")
                Post.create(**post_dict)
        logger.info(f'Successfully added {len(posts_to_create)} posts to database')
    except Exception as e:
        logger.error(f"Error adding posts to database: {e}")


def delete_posts_from_database(posts_to_delete):
    """Delete posts from the database"""
    if not posts_to_delete:
        return
        
    logger.info(f"=== DATA FILTER: DATABASE DELETE ===")
    logger.info(f"Deleting {len(posts_to_delete)} posts from database")
    try:
        post_uris_to_delete = [post['uri'] for post in posts_to_delete]
        deleted_count = Post.delete().where(Post.uri.in_(post_uris_to_delete)).execute()
        logger.info(f'Successfully deleted {deleted_count} posts from database')
    except Exception as e:
        logger.error(f"Error deleting posts from database: {e}")


def operations_callback(ops: defaultdict) -> None:
    # Here we can filter, process, run ML classification, etc.
    # After our feed alg we can save posts into our DB and keep it in sync

    created_posts = ops[models.ids.AppBskyFeedPost]['created']
    deleted_posts = ops[models.ids.AppBskyFeedPost]['deleted']
    
    logger.info(f"=== DATA FILTER: BATCH PROCESSING ===")
    logger.info(f"Received batch with {len(created_posts)} new posts and {len(deleted_posts)} deleted posts")
    
    posts_to_create = []
    posts_ignored = 0
    posts_filtered = 0
    posts_with_images_processed = 0
    posts_with_images_approved = 0
    posts_with_images_rejected = 0
    batch_size = 20  # Add posts in batches of 20
    
    logger.info(f"Processing created posts...")
    start_time = datetime.datetime.now()
    
    for created_post in created_posts:
        author = created_post['author']
        record = created_post['record']

        post_with_images = isinstance(record.embed, models.AppBskyEmbedImages.Main)
        post_with_video = isinstance(record.embed, models.AppBskyEmbedVideo.Main)
        inlined_text = record.text.replace('\n', ' ')

        # Enhanced logging for image posts
        if post_with_images:
            image_count = len(record.embed.images) if record.embed and hasattr(record.embed, 'images') else 0
            logger.info(f'🖼️  NEW POST WITH IMAGES')
            logger.info(f'    📷 Images: {image_count}')
            logger.info(f'    👤 Author: {author}')
            logger.info(f'    📝 Text: {inlined_text[:100]}{"..." if len(inlined_text) > 100 else ""}')
            logger.info(f'    🕐 Created: {record.created_at}')
            logger.info(f'    🚀 Sending to multimodal curator for analysis...')
        else:
            # Standard logging for text-only posts
            logger.debug(
                f'NEW POST '
                f'[CREATED_AT={record.created_at}]'
                f'[AUTHOR={author}]'
                f'[WITH_IMAGE={post_with_images}]'
                f'[WITH_VIDEO={post_with_video}]'
                f': {inlined_text}'
            )

        if should_ignore_post(created_post):
            posts_ignored += 1
            continue

        # Skip posts with videos
        if post_with_video:
            posts_ignored += 1
            logger.info(f'🎬 SKIPPING VIDEO POST - Videos not supported for analysis')
            logger.info(f'    👤 Author: {author}')
            logger.info(f'    📝 Text: {inlined_text[:100]}{"..." if len(inlined_text) > 100 else ""}')
            logger.info(f'    🕐 Created: {record.created_at}')
            continue

        # Track image posts
        if post_with_images:
            posts_with_images_processed += 1
            
        # Use OpenAI to evaluate if this post should be included (pass record for image analysis)
        # Use "firehose" context for real-time processing
        include_post, priority = should_include_post(record, author=author, context="firehose")
        
        if include_post:
            if post_with_images:
                posts_with_images_approved += 1
                logger.info(f"✅ MULTIMODAL POST APPROVED - Priority: {priority}")
                logger.info(f"    📷 Images analyzed and deemed appropriate for feed")
                logger.info(f"    📝 Text: {record.text[:100]}{'...' if len(record.text) > 100 else ''}")
                logger.info(f"    👤 Author: {author}")
                logger.info(f"    ➕ Adding to feed database...")
            else:
                logger.debug(f"Keeping text-only post with priority {priority}: {record.text}")
                
            reply_root = reply_parent = None
            if record.reply:
                reply_root = record.reply.root.uri
                reply_parent = record.reply.parent.uri

            post_dict = {
                'uri': created_post['uri'],
                'cid': created_post['cid'],
                'reply_parent': reply_parent,
                'reply_root': reply_root,
            }
            posts_to_create.append(post_dict)
            
            # Add posts to the database in smaller batches
            if len(posts_to_create) >= batch_size:
                logger.info(f"Reached batch size limit of {batch_size}, adding to database...")
                add_posts_to_database(posts_to_create)
                posts_to_create = []  # Clear the list after adding to database
        else:
            posts_filtered += 1
            if post_with_images:
                posts_with_images_rejected += 1
                logger.info(f"❌ MULTIMODAL POST REJECTED")
                logger.info(f"    📷 Images or content flagged by AI curator")
                logger.info(f"    📝 Text: {record.text[:100]}{'...' if len(record.text) > 100 else ''}")
                logger.info(f"    👤 Author: {author}")
                logger.info(f"    🚫 Excluded from feed")

    # Add any remaining posts
    if posts_to_create:
        logger.info(f"Adding remaining {len(posts_to_create)} posts to database...")
        add_posts_to_database(posts_to_create)

    # Handle post deletions
    if deleted_posts:
        delete_posts_from_database(deleted_posts)
    
    processing_time = (datetime.datetime.now() - start_time).total_seconds()
    
    logger.info(f"=== DATA FILTER: BATCH SUMMARY ===")
    logger.info(f"Total posts processed: {len(created_posts)}")
    logger.info(f"Posts ignored (replies/archives): {posts_ignored}")
    logger.info(f"Posts filtered by curator: {posts_filtered}")
    logger.info(f"Posts added to database: {len(created_posts) - posts_ignored - posts_filtered}")
    logger.info(f"=== MULTIMODAL ANALYSIS SUMMARY ===")
    logger.info(f"📷 Posts with images processed: {posts_with_images_processed}")
    logger.info(f"✅ Image posts approved: {posts_with_images_approved}")
    logger.info(f"❌ Image posts rejected: {posts_with_images_rejected}")
    if posts_with_images_processed > 0:
        approval_rate = (posts_with_images_approved / posts_with_images_processed) * 100
        logger.info(f"📊 Image post approval rate: {approval_rate:.1f}%")
    logger.info(f"Processing completed in {processing_time:.2f} seconds")


def filter_posts_by_recency(posts: list, hours: int = 96) -> list:
    """
    Filter posts to only include those created within the last X hours
    
    Args:
        posts: List of posts with 'created_at' field
        hours: Number of hours to look back (default: 96)
        
    Returns:
        List of posts created within the specified time window
    """
    if not posts:
        return posts
    
    cutoff_time = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=hours)
    
    filtered_posts = []
    for post in posts:
        created_at_str = post.get('created_at', '')
        if created_at_str:
            try:
                # Parse the created_at timestamp
                created_at = datetime.datetime.fromisoformat(created_at_str.replace('Z', '+00:00'))
                
                # Check if the post is within the time window
                if created_at >= cutoff_time:
                    filtered_posts.append(post)
                    
            except (ValueError, TypeError) as e:
                logger.warning(f"Could not parse created_at timestamp '{created_at_str}': {e}")
                # If we can't parse the timestamp, include the post to be safe
                filtered_posts.append(post)
    
    logger.info(f"Filtered posts by recency: {len(posts)} -> {len(filtered_posts)} posts (last {hours} hours)")
    return filtered_posts
