import logging
import time
import traceback
from datetime import datetime
import pytz
from typing import List, Dict, Any, Optional
from atproto import Client
import config

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class BlueskyFetcher:
    def __init__(self):
        self.client = Client()
        self.authenticated = False
        
    def authenticate(self) -> bool:
        """Authenticate with Bluesky using credentials from config"""
        try:
            if not config.BLUESKY_HANDLE or not config.BLUESKY_PASSWORD:
                logger.error("Bluesky credentials not configured")
                return False
                
            self.client.login(
                login=config.BLUESKY_HANDLE,
                password=config.BLUESKY_PASSWORD
            )
            self.authenticated = True
            logger.info(f"Successfully authenticated as {config.BLUESKY_HANDLE}")
            return True
            
        except Exception as e:
            logger.error(f"Failed to authenticate with Bluesky: {str(e)}")
            return False

    def _extract_images(self, embed) -> List[str]:
        """Extract image URLs from an embed view (not record)"""
        images = []
        try:
            # Use the embed view which has ready-to-use URLs
            if hasattr(embed, 'images') and embed.images:
                for img in embed.images:
                    # Prefer fullsize, fallback to thumb
                    if getattr(img, 'fullsize', None):
                        images.append(img.fullsize)
                    elif getattr(img, 'thumb', None):
                        images.append(img.thumb)
                                        
        except Exception as e:
            logger.warning(f"Error extracting images: {str(e)}")
        return images
    
    def _extract_videos(self, embed) -> List[str]:
        """Extract video URLs from an embed view (not record)"""
        videos = []
        try:
            # Check for video embed
            if hasattr(embed, 'video') and embed.video:
                # Try to get video URL from embed
                if hasattr(embed.video, 'link'):
                    videos.append(embed.video.link)
                elif hasattr(embed.video, 'ref') and hasattr(embed.video.ref, 'link'):
                    videos.append(embed.video.ref.link)
        except Exception as e:
            logger.warning(f"Error extracting videos: {str(e)}")
        return videos
    
    def _extract_gifs(self, embed) -> List[str]:
        """Extract GIF URLs from an embed view"""
        gifs = []
        try:
            if hasattr(embed, 'images') and embed.images:
                for img in embed.images:
                    # Check if it's a GIF by mime type or URL extension
                    img_url = None
                    if getattr(img, 'fullsize', None):
                        img_url = img.fullsize
                    elif getattr(img, 'thumb', None):
                        img_url = img.thumb
                    
                    if img_url:
                        # Check if URL ends with .gif or contains gif
                        if '.gif' in img_url.lower() or (hasattr(img, 'mime_type') and 'gif' in str(img.mime_type).lower()):
                            gifs.append(img_url)
        except Exception as e:
            logger.warning(f"Error extracting GIFs: {str(e)}")
        return gifs
    
    
    def format_post_for_email(self, post: Dict[str, Any]) -> Dict[str, Any]:
        # Preserve original created_at in ISO format for time filtering
        # Also create formatted_date for display
        original_created_at = post.get('created_at') or post.get('indexed_at', '')
        formatted_date = "Unknown date"
        
        if original_created_at:
            try:
                # Parse the datetime string (assume UTC)
                if isinstance(original_created_at, str):
                    dt_str = original_created_at.replace('Z', '+00:00')
                    if 'T' not in dt_str:
                        # Try timestamp format
                        dt = datetime.fromtimestamp(float(dt_str))
                    else:
                        dt = datetime.fromisoformat(dt_str)
                elif hasattr(original_created_at, 'isoformat'):
                    # Already a datetime object
                    dt = original_created_at
                else:
                    dt = None
                
                if dt:
                    # Ensure it's timezone-aware (UTC)
                    if dt.tzinfo is None:
                        dt = pytz.UTC.localize(dt)
                        # Convert to EDT (Eastern Daylight Time) for display
                    edt = pytz.timezone('US/Eastern')
                    dt_edt = dt.astimezone(edt)
                    formatted_date = dt_edt.strftime('%B %d, %Y at %I:%M %p EDT')
            except Exception as e:
                logger.warning(f"Error formatting date: {str(e)}, using original: {original_created_at}")
                formatted_date = str(original_created_at) if original_created_at else "Unknown date"
        
        # Get the full text without truncation and strip all leading/trailing whitespace
        # This removes spaces, tabs, newlines, and other whitespace characters from the start/end
        text = post.get('text', '')
        if text:
            # Strip all types of whitespace 
            text = text.strip().replace('\u00A0', ' ').strip()  # Replace non-breaking spaces with regular spaces
        else:
            text = ''
        
        # Get or ensure author dict exists
        author = post.get('author', {})
        if not isinstance(author, dict):
            author = {}
        
        # Generate Bluesky URL if not present
        post_url = post.get('url', '')
        if not post_url:
            post_uri = post.get('uri', '')
            author_handle = author.get('handle', '')
            if post_uri and author_handle:
                # Extract record key from URI: at://did:.../app.bsky.feed.post/rkey
                rkey = post_uri.split('/')[-1] if '/' in post_uri else ''
                if rkey:
                    post_url = f"https://bsky.app/profile/{author_handle}/post/{rkey}"
        
        # Extract reply parent data if this post is a reply
        # Check for reply information in multiple possible locations
        reply_parent_data = None
        reply_parent_uri = None
        
        # Check if post has reply information
        if post.get('reply_parent'):
            reply_parent_uri = post.get('reply_parent')
        elif post.get('reply') and isinstance(post.get('reply'), dict):
            reply_obj = post.get('reply', {})
            if reply_obj.get('parent'):
                parent_obj = reply_obj.get('parent', {})
                if isinstance(parent_obj, dict):
                    reply_parent_uri = parent_obj.get('uri', '')
                elif hasattr(parent_obj, 'uri'):
                    reply_parent_uri = getattr(parent_obj, 'uri', '')
        elif hasattr(post, 'record') and hasattr(post.record, 'reply'):
            # Handle Bluesky API object format
            reply_obj = post.record.reply
            if hasattr(reply_obj, 'parent') and reply_obj.parent:
                reply_parent_uri = getattr(reply_obj.parent, 'uri', '')
        
        # Fetch parent post if this is a reply and we have authentication
        if reply_parent_uri and self.authenticated:
            try:
                params = {'uris': [reply_parent_uri]}
                posts_response = self.client.app.bsky.feed.get_posts(params=params)
                
                if posts_response and hasattr(posts_response, 'posts') and posts_response.posts:
                    parent_post_view = posts_response.posts[0]
                    
                    # Extract parent post author info
                    parent_author = {}
                    if hasattr(parent_post_view, 'author'):
                        author = parent_post_view.author
                        parent_author = {
                            'handle': getattr(author, 'handle', 'unknown'),
                            'display_name': getattr(author, 'display_name', getattr(author, 'handle', 'unknown')),
                            'avatar': getattr(author, 'avatar', None)
                        }
                    
                    # Extract parent post text
                    parent_text = ''
                    if hasattr(parent_post_view, 'record') and hasattr(parent_post_view.record, 'text'):
                        parent_text = parent_post_view.record.text
                    
                    # Build parent post URL
                    parent_handle = parent_author.get('handle', 'unknown')
                    if '@' in parent_handle:
                        parent_handle = parent_handle.split('@')[-1]
                    parent_rkey = reply_parent_uri.split('/')[-1] if '/' in reply_parent_uri else ''
                    parent_url = "https://bsky.app"
                    if parent_rkey and parent_handle and parent_handle != 'unknown':
                        parent_url = f"https://bsky.app/profile/{parent_handle}/post/{parent_rkey}"
                    elif parent_handle and parent_handle != 'unknown':
                        parent_url = f"https://bsky.app/profile/{parent_handle}"
                    
                    reply_parent_data = {
                        'author': parent_author,
                        'text': parent_text,
                        'uri': reply_parent_uri,
                        'url': parent_url
                    }
            except Exception as e:
                logger.warning(f"Error fetching reply parent post {reply_parent_uri}: {str(e)}")
        
        # Extract repost data if present
        repost_data = None
        if post.get('repost'):
            repost = post.get('repost', {})
            repost_author = repost.get('author', {})
            repost_handle = repost_author.get('handle', '') if isinstance(repost_author, dict) else str(repost_author) if repost_author else ''
            if '@' in repost_handle:
                repost_handle = repost_handle.split('@')[-1]
            repost_uri = repost.get('uri', '')
            repost_rkey = repost_uri.split('/')[-1] if '/' in repost_uri else ''
            repost_url = "https://bsky.app"
            if repost_rkey and repost_handle and repost_handle != 'unknown':
                repost_url = f"https://bsky.app/profile/{repost_handle}/post/{repost_rkey}"
            elif repost_handle and repost_handle != 'unknown':
                repost_url = f"https://bsky.app/profile/{repost_handle}"
            
            repost_data = {
                'author': {
                    'handle': repost_handle or 'unknown',
                    'display_name': repost_author.get('display_name', repost_handle) if isinstance(repost_author, dict) else repost_handle,
                    'avatar': repost_author.get('avatar') if isinstance(repost_author, dict) else None
                },
                'text': repost.get('text', ''),
                'uri': repost_uri,
                'url': repost_url,
                'images': repost.get('images', []),
                'videos': repost.get('videos', []),
                'gifs': repost.get('gifs', []),
                'embed': repost.get('embed'),
            }
        
        # Extract embed data if present
        embed_data = None
        if post.get('embed'):
            embed = post.get('embed', {})
            
            if isinstance(embed, dict):
                embed_type = embed.get('$type', embed.get('type', ''))
            else:
                embed_type = getattr(embed, '$type', getattr(embed, 'type', ''))
            
            # Handle recordWithMedia first (quote post + media)
            if 'recordWithMedia' in embed_type or embed.get('record') and embed.get('media'):
                media_embed = embed.get('media', {})
                record_embed = embed.get('record', {})
                
                # Extract media (images, external, or video)
                media_data = None
                if isinstance(media_embed, dict):
                    media_type = media_embed.get('$type', '')
                    if 'images' in media_type:
                        # Extract images from media
                        images = media_embed.get('images', [])
                        image_urls = []
                        video_urls = []
                        gif_urls = []
                        for img in images:
                            img_url = None
                            if isinstance(img, dict):
                                img_url = img.get('fullsize') or img.get('thumb', '')
                            elif hasattr(img, 'fullsize'):
                                img_url = img.fullsize
                            elif hasattr(img, 'thumb'):
                                img_url = img.thumb
                            
                            if img_url:
                                url_lower = str(img_url).lower()
                                if any(ext in url_lower for ext in ['.mp4', '.mov', '.webm', '.avi']):
                                    video_urls.append(img_url)
                                elif '.gif' in url_lower:
                                    gif_urls.append(img_url)
                                else:
                                    image_urls.append(img_url)
                        
                        media_data = {
                            'type': 'images',
                            'images': image_urls,
                            'videos': video_urls,
                            'gifs': gif_urls
                        }
                    elif 'external' in media_type:
                        # External link in media
                        external = media_embed.get('external', {})
                        media_data = {
                            'type': 'external',
                            'url': external.get('uri', ''),
                            'title': external.get('title', ''),
                            'description': external.get('description', ''),
                            'thumb': external.get('thumb', '')
                        }
                
                # Extract record (quote post)
                record_data = None
                if isinstance(record_embed, dict):
                    record_type = record_embed.get('$type', '')
                    # Check if record is viewRecord, viewBlocked, or viewNotFound
                    if 'viewRecord' in record_type:
                        # Successfully loaded quote post
                        author = record_embed.get('author', {})
                        value = record_embed.get('value', {})
                        embed_uri = record_embed.get('uri', '')
                        
                        # Build URL
                        embed_handle = author.get('handle', 'unknown') if isinstance(author, dict) else 'unknown'
                        if '@' in embed_handle:
                            embed_handle = embed_handle.split('@')[-1]
                        embed_rkey = embed_uri.split('/')[-1] if '/' in embed_uri else ''
                        embed_url = "https://bsky.app"
                        if embed_rkey and embed_handle and embed_handle != 'unknown':
                            embed_url = f"https://bsky.app/profile/{embed_handle}/post/{embed_rkey}"
                        
                        # Extract nested embeds from quote post
                        quote_images = []
                        quote_videos = []
                        quote_gifs = []
                        nested_embeds = record_embed.get('embeds', []) or (record_embed.get('embed') and [record_embed.get('embed')]) or []
                        for nested_embed in nested_embeds:
                            if isinstance(nested_embed, dict):
                                nested_type = nested_embed.get('$type', '')
                                if 'images' in nested_type:
                                    nested_imgs = nested_embed.get('images', [])
                                    for img in nested_imgs:
                                        img_url = img.get('fullsize') or img.get('thumb', '') if isinstance(img, dict) else ''
                                        if img_url:
                                            quote_images.append(img_url)
                        
                        record_data = {
                            'type': 'post',
                            'author': {
                                'handle': embed_handle,
                                'display_name': author.get('displayName', author.get('display_name', embed_handle)) if isinstance(author, dict) else embed_handle,
                                'avatar': author.get('avatar') if isinstance(author, dict) else None
                            },
                            'text': value.get('text', '') if isinstance(value, dict) else '',
                            'uri': embed_uri,
                            'url': embed_url,
                            'images': quote_images,
                            'videos': quote_videos,
                            'gifs': quote_gifs
                        }
                    elif 'viewBlocked' in record_type:
                        record_data = {'type': 'post', 'blocked': True, 'text': 'Quoted post is blocked.'}
                    elif 'viewNotFound' in record_type:
                        record_data = {'type': 'post', 'not_found': True, 'text': 'Quoted post not found.'}
                
                # Combine media + record
                if media_data and record_data:
                    embed_data = {
                        'type': 'recordWithMedia',
                        'media': media_data,
                        'record': record_data
                    }
                elif record_data:
                    embed_data = record_data
                elif media_data:
                    embed_data = media_data
            
            # Handle app.bsky.embed.record#view 
            elif 'embed.record' in embed_type or 'embed#record' in embed_type:
                embed_record = embed.get('record', {})
                
                if isinstance(embed_record, dict):
                    record_type = embed_record.get('$type', '')
                    
                    # Check if record is viewRecord, viewBlocked, or viewNotFound
                    if 'viewRecord' in record_type:
                        author = embed_record.get('author', {})
                        value = embed_record.get('value', {})
                        embed_uri = embed_record.get('uri', '')
                        
                        # Build URL
                        embed_handle = author.get('handle', 'unknown') if isinstance(author, dict) else 'unknown'
                        if '@' in embed_handle:
                            embed_handle = embed_handle.split('@')[-1]
                        embed_rkey = embed_uri.split('/')[-1] if '/' in embed_uri else ''
                        embed_url = "https://bsky.app"
                        if embed_rkey and embed_handle and embed_handle != 'unknown':
                            embed_url = f"https://bsky.app/profile/{embed_handle}/post/{embed_rkey}"
                        
                        # Extract nested embeds from quote post
                        quote_images = []
                        quote_videos = []
                        quote_gifs = []
                        nested_embeds = embed_record.get('embeds', []) or (embed_record.get('embed') and [embed_record.get('embed')]) or []
                        for nested_embed in nested_embeds:
                            if isinstance(nested_embed, dict):
                                nested_type = nested_embed.get('$type', '')
                                if 'images' in nested_type:
                                    nested_imgs = nested_embed.get('images', [])
                                    for img in nested_imgs:
                                        img_url = img.get('fullsize') or img.get('thumb', '') if isinstance(img, dict) else ''
                                        if img_url:
                                            url_lower = str(img_url).lower()
                                            if any(ext in url_lower for ext in ['.mp4', '.mov', '.webm', '.avi']):
                                                quote_videos.append(img_url)
                                            elif '.gif' in url_lower:
                                                quote_gifs.append(img_url)
                                            else:
                                                quote_images.append(img_url)
                        
                        embed_data = {
                            'type': 'post',
                            'author': {
                                'handle': embed_handle,
                                'display_name': author.get('displayName', author.get('display_name', embed_handle)) if isinstance(author, dict) else embed_handle,
                                'avatar': author.get('avatar') if isinstance(author, dict) else None
                            },
                            'text': value.get('text', '') if isinstance(value, dict) else '',
                            'uri': embed_uri,
                            'url': embed_url,
                            'images': quote_images,
                            'videos': quote_videos,
                            'gifs': quote_gifs
                        }
                    elif 'viewBlocked' in record_type:
                        embed_data = {'type': 'post', 'blocked': True, 'text': 'Quoted post is blocked.'}
                    elif 'viewNotFound' in record_type:
                        embed_data = {'type': 'post', 'not_found': True, 'text': 'Quoted post not found.'}
                    else:
                        # Fallback: try to fetch if we have a URI but record isn't hydrated
                        embed_uri = embed_record.get('uri', '')
                        if embed_uri and self.authenticated:
                            try:
                                params = {'uris': [embed_uri]}
                                posts_response = self.client.app.bsky.feed.get_posts(params=params)
                                
                                if posts_response and hasattr(posts_response, 'posts') and posts_response.posts:
                                    embedded_post_view = posts_response.posts[0]
                                    
                                    # Extract author info
                                    embed_author = {}
                                    if hasattr(embedded_post_view, 'author'):
                                        author = embedded_post_view.author
                                        embed_author = {
                                            'handle': getattr(author, 'handle', 'unknown'),
                                            'display_name': getattr(author, 'display_name', getattr(author, 'handle', 'unknown')),
                                            'avatar': getattr(author, 'avatar', None)
                                        }
                                    
                                    # Extract text
                                    embed_text = ''
                                    if hasattr(embedded_post_view, 'record') and hasattr(embedded_post_view.record, 'text'):
                                        embed_text = embedded_post_view.record.text
                                    
                                    # Extract images, videos, and GIFs from embedded post
                                    embed_images = []
                                    embed_videos = []
                                    embed_gifs = []
                                    if hasattr(embedded_post_view, 'embed') and embedded_post_view.embed:
                                        embed_images = self._extract_images(embedded_post_view.embed)
                                        embed_videos = self._extract_videos(embedded_post_view.embed)
                                        embed_gifs = self._extract_gifs(embedded_post_view.embed)
                                    
                                    # Build URL
                                    embed_handle = embed_author.get('handle', 'unknown')
                                    if '@' in embed_handle:
                                        embed_handle = embed_handle.split('@')[-1]
                                    embed_rkey = embed_uri.split('/')[-1] if '/' in embed_uri else ''
                                    embed_url = "https://bsky.app"
                                    if embed_rkey and embed_handle and embed_handle != 'unknown':
                                        embed_url = f"https://bsky.app/profile/{embed_handle}/post/{embed_rkey}"
                                    elif embed_handle and embed_handle != 'unknown':
                                        embed_url = f"https://bsky.app/profile/{embed_handle}"
                                    
                                    embed_data = {
                                        'type': 'post',
                                        'author': embed_author,
                                        'text': embed_text,
                                        'uri': embed_uri,
                                        'url': embed_url,
                                        'images': embed_images,
                                        'videos': embed_videos,
                                        'gifs': embed_gifs
                                    }
                            except Exception as e:
                                logger.warning(f"Error fetching embedded post {embed_uri}: {str(e)}")
                                # Fallback to basic info if fetch fails
                                embed_rkey = embed_uri.split('/')[-1] if '/' in embed_uri else ''
                                embed_data = {
                                    'type': 'post',
                                    'author': {'handle': 'unknown', 'display_name': 'Unknown', 'avatar': None},
                                    'text': '',
                                    'uri': embed_uri,
                                    'url': f"https://bsky.app" if not embed_rkey else f"https://bsky.app/post/{embed_rkey}",
                                    'images': []
                                }
            # Handle legacy format (if embed already has author/text directly)
            elif embed_type == 'post' or embed.get('author'):
                embed_author = embed.get('author', {})
                embed_handle = embed_author.get('handle', '') if isinstance(embed_author, dict) else str(embed_author) if embed_author else ''
                if '@' in embed_handle:
                    embed_handle = embed_handle.split('@')[-1]
                embed_uri = embed.get('uri', '')
                embed_rkey = embed_uri.split('/')[-1] if '/' in embed_uri else ''
                embed_url = "https://bsky.app"
                if embed_rkey and embed_handle and embed_handle != 'unknown':
                    embed_url = f"https://bsky.app/profile/{embed_handle}/post/{embed_rkey}"
                elif embed_handle and embed_handle != 'unknown':
                    embed_url = f"https://bsky.app/profile/{embed_handle}"
                
                embed_data = {
                    'type': 'post',
                    'author': {
                        'handle': embed_handle or 'unknown',
                        'display_name': embed_author.get('display_name', embed_handle) if isinstance(embed_author, dict) else embed_handle,
                        'avatar': embed_author.get('avatar') if isinstance(embed_author, dict) else None
                    },
                    'text': embed.get('text', ''),
                    'uri': embed_uri,
                    'url': embed_url,
                    'images': embed.get('images', [])
                }
            # Handle external link - app.bsky.embed.external#view
            elif 'embed.external' in embed_type or 'external' in embed_type:
                embed_external = embed.get('external', {})
                if isinstance(embed_external, dict) and embed_external:
                    embed_data = {
                        'type': 'external',
                        'url': embed_external.get('uri', ''),
                        'title': embed_external.get('title', ''),
                        'description': embed_external.get('description', ''),
                        'thumb': embed_external.get('thumb', '')
                    }
            # Handle image embeds - app.bsky.embed.images

            elif embed_type == 'app.bsky.embed.images':
                # Extract image URLs, video URLs, and GIF URLs from the images array
                image_urls = []
                video_urls = []
                gif_urls = []
                
                embed_images = embed.get('images', [])
                if embed_images:
                    for img in embed_images:
                        img_url = None
                        mime_type = None
                        
                        if isinstance(img, dict):
                            # Prefer fullsize, fallback to thumb
                            img_url = img.get('fullsize') or img.get('thumb') or img.get('image')
                            mime_type = img.get('mime_type') or img.get('mimeType') or ''
                        elif hasattr(img, 'fullsize'):
                            img_url = img.fullsize
                            mime_type = getattr(img, 'mime_type', getattr(img, 'mimeType', ''))
                        elif hasattr(img, 'thumb'):
                            img_url = img.thumb
                            mime_type = getattr(img, 'mime_type', getattr(img, 'mimeType', ''))
                        
                        if img_url:
                            mime_lower = str(mime_type).lower()
                            url_lower = str(img_url).lower()
                            
                            # Check if it's a video 
                            if 'video/' in mime_lower or any(ext in url_lower for ext in ['.mp4', '.mov', '.webm', '.avi']):
                                video_urls.append(img_url)
                            # Check if it's a GIF
                            elif 'gif' in mime_lower or '.gif' in url_lower:
                                gif_urls.append(img_url)
                            # Otherwise it's a regular image
                            else:
                                image_urls.append(img_url)
                
                # Create embed_data with all media types
                if image_urls or video_urls or gif_urls:
                    embed_data = {
                        'type': 'images',
                        'images': image_urls,
                        'videos': video_urls,
                        'gifs': gif_urls
                    }
            # Handle video embeds 
            elif embed_type == 'video' or (isinstance(embed, dict) and embed.get('video')):
                video = embed.get('video', {}) if isinstance(embed, dict) and isinstance(embed.get('video'), dict) else {}
                video_url = video.get('link') or video.get('url') or embed.get('uri', '') if isinstance(embed, dict) else ''
                video_thumb = video.get('thumb') or video.get('thumbnail') or ''
                
                embed_data = {
                    'type': 'video',
                    'url': video_url,
                    'thumb': video_thumb
                }
        
        # Extract videos and GIFs from embed if they're in the embed structure
        all_videos = list(post.get('videos', []))
        all_gifs = list(post.get('gifs', []))
        all_images = list(post.get('images', []))
        
        # If embed has videos/gifs/images, merge them
        if embed_data:
            if embed_data.get('videos'):
                all_videos.extend(embed_data.get('videos', []))
            if embed_data.get('gifs'):
                all_gifs.extend(embed_data.get('gifs', []))
            if embed_data.get('type') == 'images' and embed_data.get('images'):
                all_images.extend(embed_data.get('images', []))
        
        # Build return dict
        stats_likes = post.get('like_count', 0) or post.get('stats', {}).get('likes', 0) or 0
        stats_reposts = post.get('repost_count', 0) or post.get('stats', {}).get('reposts', 0) or 0
        stats_replies = post.get('reply_count', 0) or post.get('stats', {}).get('replies', 0) or 0
        
        # Also check if stats are in the post view object (from Bluesky API)
        if hasattr(post, 'like_count'):
            stats_likes = getattr(post, 'like_count', stats_likes) or stats_likes
        if hasattr(post, 'repost_count'):
            stats_reposts = getattr(post, 'repost_count', stats_reposts) or stats_reposts
        if hasattr(post, 'reply_count'):
            stats_replies = getattr(post, 'reply_count', stats_replies) or stats_replies
        
        # Ensure all stats are integers
        stats_likes = int(stats_likes) if stats_likes else 0
        stats_reposts = int(stats_reposts) if stats_reposts else 0
        stats_replies = int(stats_replies) if stats_replies else 0
        
        result = {
            'text': text,
            'url': post_url,
            'uri': post.get('uri', ''),
            'cid': post.get('cid', ''),
            'created_at': original_created_at,  # Keep original ISO format for time filtering
            'created_at_formatted': formatted_date,  # Formatted date for display
            'indexed_at': post.get('indexed_at', original_created_at),  # Preserve indexed_at as fallback
            'author': author,  # Ensure author dict is included (with avatar if available)
            'stats': {
                'likes': stats_likes,
                'reposts': stats_reposts,
                'replies': stats_replies
            },
            'like_count': stats_likes, 
            'repost_count': stats_reposts,
            'reply_count': stats_replies,
            'images': all_images,
            'videos': all_videos,
            'gifs': all_gifs,
            'repost': repost_data,
            'embed': embed_data,
            'reply_parent': reply_parent_data  
        }
        
        if 'like_count' in post:
            result['like_count'] = post.get('like_count', 0)
        if 'repost_count' in post:
            result['repost_count'] = post.get('repost_count', 0)
        if 'reply_count' in post:
            result['reply_count'] = post.get('reply_count', 0)

        for key in ('langs', 'languages', 'lang', 'language'):
            if key in post:
                result[key] = post[key]

        # Preserve relevance priority, category, and source from curator/explorer for email digest
        if '_relevance_priority' in post:
            result['_relevance_priority'] = post['_relevance_priority']
        if '_category' in post:
            result['_category'] = post['_category']
        if '_source' in post:
            result['_source'] = post['_source']

        return result

    def _extract_embed_from_view(self, post_view) -> Dict[str, Any]:
        """Extract images, videos, gifs, and embed data from a Bluesky PostView object."""
        result = {'images': [], 'videos': [], 'gifs': [], 'embed': None, 'repost': None}
        try:
            embed = getattr(post_view, 'embed', None)
            if not embed:
                return result

            embed_type = getattr(embed, 'py_type', '') or getattr(embed, '$type', '')

            # Images embed
            if 'images' in embed_type:
                result['images'] = self._extract_images(embed)
                result['gifs'] = self._extract_gifs(embed)

            # Video embed
            elif 'video' in embed_type:
                thumbnail = getattr(embed, 'thumbnail', None) or ''
                playlist = getattr(embed, 'playlist', None) or ''
                if thumbnail or playlist:
                    result['videos'] = [thumbnail or playlist]

            # External link embed
            elif 'external' in embed_type:
                ext = getattr(embed, 'external', None)
                if ext:
                    result['embed'] = {
                        'type': 'external',
                        'url': getattr(ext, 'uri', '') or '',
                        'title': getattr(ext, 'title', '') or '',
                        'description': getattr(ext, 'description', '') or '',
                        'thumb': getattr(ext, 'thumb', '') or ''
                    }

            # Record (quote post) embed
            elif 'record' in embed_type and 'WithMedia' not in embed_type:
                record = getattr(embed, 'record', None)
                if record and hasattr(record, 'author'):
                    q_author = record.author
                    q_text = ''
                    if hasattr(record, 'value') and hasattr(record.value, 'text'):
                        q_text = record.value.text
                    elif hasattr(record, 'record') and hasattr(record.record, 'text'):
                        q_text = record.record.text
                    q_handle = getattr(q_author, 'handle', 'unknown')
                    q_rkey = (record.uri.split('/')[-1] if hasattr(record, 'uri') and '/' in record.uri else '')
                    q_url = f"https://bsky.app/profile/{q_handle}/post/{q_rkey}" if q_rkey else "https://bsky.app"
                    q_images = []
                    q_videos = []
                    q_gifs = []
                    q_external = None
                    q_embed = getattr(record, 'embeds', [])
                    if q_embed:
                        for qe in q_embed:
                            q_images.extend(self._extract_images(qe))
                            q_gifs.extend(self._extract_gifs(qe))
                            # Check for video in nested embed
                            qe_type = getattr(qe, 'py_type', '') or getattr(qe, '$type', '')
                            if 'video' in qe_type:
                                thumb = getattr(qe, 'thumbnail', None) or ''
                                playlist = getattr(qe, 'playlist', None) or ''
                                if thumb or playlist:
                                    q_videos.append(thumb or playlist)
                            # Check for external link in nested embed
                            if 'external' in qe_type:
                                ext = getattr(qe, 'external', None)
                                if ext:
                                    q_external = {
                                        'type': 'external',
                                        'url': getattr(ext, 'uri', '') or '',
                                        'title': getattr(ext, 'title', '') or '',
                                        'description': getattr(ext, 'description', '') or '',
                                        'thumb': getattr(ext, 'thumb', '') or ''
                                    }
                    embed_result = {
                        'type': 'post',
                        'author': {
                            'handle': q_handle,
                            'display_name': getattr(q_author, 'display_name', q_handle) or q_handle,
                            'avatar': getattr(q_author, 'avatar', '') or ''
                        },
                        'text': q_text or '',
                        'uri': getattr(record, 'uri', ''),
                        'url': q_url,
                        'images': q_images,
                        'videos': q_videos,
                        'gifs': q_gifs
                    }
                    if q_external:
                        embed_result['external'] = q_external
                    result['embed'] = embed_result

            # RecordWithMedia 
            elif 'WithMedia' in embed_type or 'recordWithMedia' in embed_type:
                media = getattr(embed, 'media', None)
                if media:
                    result['images'] = self._extract_images(media)
                    result['gifs'] = self._extract_gifs(media)
                record = getattr(embed, 'record', None)
                if record and hasattr(record, 'record') and hasattr(record.record, 'author'):
                    rec = record.record
                    q_author = rec.author
                    q_handle = getattr(q_author, 'handle', 'unknown')
                    q_text = ''
                    if hasattr(rec, 'value') and hasattr(rec.value, 'text'):
                        q_text = rec.value.text
                    q_rkey = (rec.uri.split('/')[-1] if hasattr(rec, 'uri') and '/' in rec.uri else '')
                    q_url = f"https://bsky.app/profile/{q_handle}/post/{q_rkey}" if q_rkey else "https://bsky.app"
                    # Extract media from the quoted record's embeds
                    rq_images = []
                    rq_videos = []
                    rq_gifs = []
                    rq_external = None
                    rq_embeds = getattr(rec, 'embeds', [])
                    if rq_embeds:
                        for rqe in rq_embeds:
                            rq_images.extend(self._extract_images(rqe))
                            rq_gifs.extend(self._extract_gifs(rqe))
                            rqe_type = getattr(rqe, 'py_type', '') or getattr(rqe, '$type', '')
                            if 'video' in rqe_type:
                                thumb = getattr(rqe, 'thumbnail', None) or ''
                                playlist = getattr(rqe, 'playlist', None) or ''
                                if thumb or playlist:
                                    rq_videos.append(thumb or playlist)
                            if 'external' in rqe_type:
                                ext = getattr(rqe, 'external', None)
                                if ext:
                                    rq_external = {
                                        'type': 'external',
                                        'url': getattr(ext, 'uri', '') or '',
                                        'title': getattr(ext, 'title', '') or '',
                                        'description': getattr(ext, 'description', '') or '',
                                        'thumb': getattr(ext, 'thumb', '') or ''
                                    }
                    rwm_embed = {
                        'type': 'post',
                        'author': {
                            'handle': q_handle,
                            'display_name': getattr(q_author, 'display_name', q_handle) or q_handle,
                            'avatar': getattr(q_author, 'avatar', '') or ''
                        },
                        'text': q_text or '',
                        'uri': getattr(rec, 'uri', ''),
                        'url': q_url,
                        'images': rq_images,
                        'videos': rq_videos,
                        'gifs': rq_gifs
                    }
                    if rq_external:
                        rwm_embed['external'] = rq_external
                    result['embed'] = rwm_embed
        except Exception as e:
            logger.warning(f"Error extracting embed from post view: {str(e)}")
        return result

    def fetch_posts_engagement_batch(self, post_uris: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Fetch engagement stats and author info for multiple posts in a single API call (more efficient)
        """
        if not self.authenticated:
            if not self.authenticate():
                logger.error("Cannot fetch engagement without authentication")
                return {uri: {'likes': 0, 'reposts': 0, 'replies': 0, 'author': {}} for uri in post_uris}
        
        result = {}
        
        # Bluesky API allows up to 25 URIs per request
        batch_size = 25
        for i in range(0, len(post_uris), batch_size):
            batch_uris = post_uris[i:i + batch_size]

            # Rate-limit delay between batches
            if i > 0:
                time.sleep(0.1)

            try:
                # Retry with exponential backoff for rate-limit errors
                posts_response = None
                for attempt in range(3):
                    try:
                        params = {'uris': batch_uris}
                        posts_response = self.client.app.bsky.feed.get_posts(params=params)
                        break  
                    except Exception as api_err:
                        err_str = str(api_err).lower()
                        if '429' in err_str or 'rate' in err_str:
                            backoff = (2 ** attempt)  # 1s, 2s, 4s
                            logger.warning(f"Rate limited on batch {i//batch_size}, attempt {attempt+1}/3, backing off {backoff}s")
                            time.sleep(backoff)
                            if attempt == 2:
                                raise  
                        else:
                            raise  

                if posts_response and hasattr(posts_response, 'posts'):
                    # Create a mapping of URI to post view
                    uri_to_post = {post.uri: post for post in posts_response.posts}
                    
                    for uri in batch_uris:
                        if uri in uri_to_post:
                            post_view = uri_to_post[uri]
                            
                            # Extract engagement stats
                            engagement = {
                                'likes': int(getattr(post_view, 'like_count', 0) or 0),
                                'reposts': int(getattr(post_view, 'repost_count', 0) or 0),
                                'replies': int(getattr(post_view, 'reply_count', 0) or 0)
                            }
                            
                            # Extract author info from post view
                            author_info = {}
                            if hasattr(post_view, 'author') and post_view.author:
                                author = post_view.author
                                author_info = {
                                    'handle': getattr(author, 'handle', ''),
                                    'display_name': getattr(author, 'display_name', '') or getattr(author, 'handle', ''),
                                    'avatar': getattr(author, 'avatar', '') or '',
                                    'did': getattr(author, 'did', ''),
                                    'followers_count': getattr(author, 'followers_count', 0) or getattr(author, 'followersCount', 0) or 0
                                }
                            
                            # Extract embed/media data from the post view
                            embed_info = self._extract_embed_from_view(post_view)

                            result[uri] = {
                                **engagement,
                                'author': author_info,
                                **embed_info
                            }
                        else:
                            result[uri] = {'likes': 0, 'reposts': 0, 'replies': 0, 'author': {}}
                else:
                    # If no response, set all to 0
                    for uri in batch_uris:
                        result[uri] = {'likes': 0, 'reposts': 0, 'replies': 0, 'author': {}}
                        
            except Exception as e:
                logger.warning(f"Error fetching engagement batch: {str(e)}")
                # Set all in batch to 0 on error
                for uri in batch_uris:
                    result[uri] = {'likes': 0, 'reposts': 0, 'replies': 0, 'author': {}}
        
        return result
