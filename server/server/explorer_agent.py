import os
import time
import json
from typing import List, Dict, Any, Optional
from collections import defaultdict

from atproto import Client
from server.logger import logger
from server.bsky_client import BlueskyAuthRequired, get_authenticated_client

def convert_list_url_to_at_uri(url_or_uri):
    """
    Convert Bluesky list URL to AT Protocol URI, or return as-is if already AT URI
    
    Args:
        url_or_uri: Either a Bluesky list URL or AT Protocol URI
        
    Returns:
        AT Protocol URI string
    """
    import re
    
    # If already an AT Protocol URI, return as-is
    if url_or_uri.startswith('at://'):
        logger.info(f"Input is already AT Protocol URI: {url_or_uri}")
        return url_or_uri
    
    # Parse Bluesky list URL format: https://bsky.app/profile/{handle-or-did}/lists/{list-id}
    bluesky_pattern = r'https://bsky\.app/profile/([^/]+)/lists/([^/?#]+)'
    match = re.match(bluesky_pattern, url_or_uri)
    
    if not match:
        logger.warning(f"Unrecognized list URL format, returning as-is: {url_or_uri}")
        return url_or_uri
    
    profile_identifier = match.group(1)
    list_id = match.group(2)
    
    logger.info(f"Parsed Bluesky list URL - profile: {profile_identifier}, list_id: {list_id}")
    
    # If profile_identifier is already a DID, use it directly
    if profile_identifier.startswith('did:'):
        did = profile_identifier
        logger.info(f"Profile identifier is already a DID: {did}")
    else:
        # For handles, try multiple resolution methods
        logger.info(f"Resolving handle to DID: {profile_identifier}")
        
        # Method 1: Try the standard resolve_handle method
        from server.planner_agent import resolve_handle_to_did
        did = resolve_handle_to_did(profile_identifier)
        
        # Method 2: If that fails, try profile lookup as fallback
        if not did:
            logger.info(f"Standard resolution failed, trying profile lookup for: {profile_identifier}")
            try:
                client = get_bluesky_client()
                
                # Log active authentication before API call
                account_info = get_authenticated_account_info(client)
                logger.info(f"[API-CALL] About to call get_profile for list URL resolution - Authenticated as: handle={account_info['handle']}, did={account_info['did']}")
                
                profile = client.app.bsky.actor.get_profile(params={'actor': profile_identifier})
                did = profile.did
                logger.info(f"Successfully resolved handle {profile_identifier} to DID via profile: {did}")
            except Exception as e:
                logger.error(f"Profile lookup also failed for {profile_identifier}: {str(e)}")
        
        if not did:
            logger.error(f"Failed to resolve handle {profile_identifier} to DID using all methods")
            return url_or_uri
    
    # Construct AT Protocol URI for list
    at_uri = f"at://{did}/app.bsky.graph.list/{list_id}"
    logger.info(f"Converted Bluesky list URL to AT URI: {url_or_uri} → {at_uri}")
    
    return at_uri

def get_authenticated_account_info(client) -> dict:
    """Get basic info about the currently authenticated Bluesky client."""
    try:
        for loc in ('_session', '_auth'):
            obj = getattr(client, loc, None)
            if obj:
                handle = getattr(obj, 'handle', None)
                did = getattr(obj, 'did', None)
                if handle or did:
                    return {'handle': handle or 'unknown', 'did': did or 'unknown'}
                auth = getattr(obj, 'auth', None)
                if auth:
                    return {
                        'handle': getattr(auth, 'handle', 'unknown'),
                        'did': getattr(auth, 'did', 'unknown'),
                    }
        handle = getattr(client, 'handle', None) or getattr(client, 'me_handle', None)
        did = getattr(client, 'did', None) or getattr(client, 'me_did', None)
        if handle or did:
            return {'handle': handle or 'unknown', 'did': did or 'unknown'}
    except Exception:
        pass
    return {'handle': 'unknown', 'did': 'unknown'}

def get_bluesky_client(user_handle=None, user_password=None, user_jwt=None) -> Client:
    """Get or create a Bluesky client instance using the atproto SDK.

    The SDK does not support DPoP, so this never uses an OAuth session.
    OAuth-authenticated calls go through ``pds_xrpc_get`` in ``bsky_client``.
    Resolution order: explicit handle/password → ``USER_HANDLE`` /
    ``USER_PASSWORD`` from the environment.
    """
    return get_authenticated_client(
        user_handle=user_handle,
        user_password=user_password,
    )

def _client_from_credentials(user_credentials=None) -> Client:
    """Build an authenticated Bluesky client from optional user credentials."""
    if user_credentials:
        return get_bluesky_client(
            user_handle=user_credentials.get('handle'),
            user_password=user_credentials.get('password'),
            user_jwt=user_credentials.get('jwt'),
        )
    return get_bluesky_client()


def _is_oauth_only(user_credentials) -> bool:
    """True if the credentials describe an OAuth-only user (a stored OAuth
    session keyed by DID, with no app-password handle/password)."""
    if not user_credentials:
        return False
    return bool(user_credentials.get('user_did')) and not (
        user_credentials.get('handle') and user_credentials.get('password')
    )


def _oauth_xrpc_get(user_credentials, nsid: str, params: dict) -> Optional[dict]:
    """Try an OAuth XRPC GET if user_credentials has a user_did with an OAuth session.

    Returns the parsed JSON response or None (caller should fall back to SDK).
    """
    user_did = (user_credentials or {}).get('user_did')
    if not user_did:
        return None
    try:
        from server.bsky_client import pds_xrpc_get
        return pds_xrpc_get(user_did, nsid, params)
    except Exception as e:
        logger.warning(f"[AUTH-PATH] OAuth XRPC {nsid} failed, falling back to SDK: {e}")
        return None


def _fetch_feed_posts(
    user_credentials,
    nsid: str,
    params: dict,
    response_key: str = "feed",
    unwrap_post: bool = True,
) -> Optional[List[Dict[str, Any]]]:
    """Unified OAuth-then-SDK feed fetcher.

    Tries OAuth XRPC first; falls back to the SDK client. Returns a list
    of formatted posts, or None if a higher-level caller needs custom
    SDK handling (only used by ``explore_starter_pack_feed``).

    *response_key*: top-level key in the XRPC JSON response that holds items.
        Use ``"posts"`` for searchPosts, ``"feed"`` for timeline/feed endpoints.
    *unwrap_post*: when True, each item is expected to have a nested ``"post"``
        dict (feed-style responses). When False, items are posts directly
        (search-style responses).
    """
    resp = _oauth_xrpc_get(user_credentials, nsid, params)
    if resp is not None:
        items = resp.get(response_key, [])
        if unwrap_post:
            posts = [p for item in items if (p := _format_post_from_dict(item.get("post", {}))) is not None]
        else:
            posts = [p for item in items if (p := _format_post_from_dict(item)) is not None]
        logger.info(f"[AUTH-PATH] {nsid} via OAuth returned {len(posts)} posts")
        return posts
    return None


def _sdk_call_or_oauth(
    user_credentials,
    nsid: str,
    params: dict,
    sdk_fn,
    response_key: str = "feed",
    unwrap_post: bool = True,
    label: str = "",
) -> List[Dict[str, Any]]:
    """Try OAuth first, then fall back to an SDK call.

    *sdk_fn*: ``lambda client: ...`` that makes the SDK call and returns
    a list of formatted posts.

    For OAuth-only users we deliberately do NOT fall back to the env-level
    ``USER_HANDLE`` / ``USER_PASSWORD`` service account: that account is
    not the user, and exploring on its behalf would produce wrong results.
    Instead, raise ``BlueskyAuthRequired`` so the caller can mark the job
    as ``auth_required`` and skip the user.
    """
    oauth_posts = _fetch_feed_posts(user_credentials, nsid, params, response_key, unwrap_post)
    if oauth_posts is not None:
        return oauth_posts

    if _is_oauth_only(user_credentials):
        raise BlueskyAuthRequired(user_credentials.get('user_did'))

    try:
        client = _client_from_credentials(user_credentials)
        posts = sdk_fn(client)
        if label:
            logger.info(f"{label} returned {len(posts)} posts (SDK)")
        return posts
    except BlueskyAuthRequired:
        raise
    except Exception as e:
        logger.error(f"Error in {label or nsid}: {e}")
        return []


def execute_search(parameters: Dict[str, Any], user_credentials=None) -> List[Dict[str, Any]]:
    """Execute a search query."""
    query = parameters.get('query', '')
    limit = min(parameters.get('limit', 100), 100)

    if not query:
        logger.warning("No query provided for search")
        return []

    logger.info(f"=== EXPLORER: SEARCH ===")
    logger.info(f"Executing search for query: '{query}' with limit: {limit}")

    return _sdk_call_or_oauth(
        user_credentials,
        nsid="app.bsky.feed.searchPosts",
        params={"q": query, "limit": str(limit)},
        sdk_fn=lambda c: [f for p in c.app.bsky.feed.search_posts(params={"q": query, "limit": limit}).posts if (f := format_post(p)) is not None],
        response_key="posts",
        unwrap_post=False,
        label="Search",
    )

def _format_post_from_dict(post_dict: dict) -> Optional[Dict[str, Any]]:
    """Format a post from raw XRPC JSON to the same shape as format_post."""
    try:
        author = post_dict.get('author', {})
        record = post_dict.get('record', {})
        formatted = {
            'uri': post_dict.get('uri', ''),
            'cid': post_dict.get('cid', ''),
            'author': {
                'did': author.get('did', ''),
                'handle': author.get('handle', ''),
                'display_name': author.get('displayName', author.get('handle', '')),
            },
            'text': record.get('text', ''),
            'created_at': record.get('createdAt', ''),
            'indexed_at': post_dict.get('indexedAt', record.get('createdAt', '')),
            'has_embedded_media': bool(record.get('embed')),
            'reply_parent': None,
            'reply_root': None,
        }
        reply = record.get('reply')
        if reply:
            formatted['reply_parent'] = reply.get('parent', {}).get('uri')
            formatted['reply_root'] = reply.get('root', {}).get('uri')
        return formatted
    except Exception:
        return None


def explore_timeline(parameters: Dict[str, Any], user_credentials=None) -> List[Dict[str, Any]]:
    """Explore a timeline with different algorithms."""
    algorithm = parameters.get('algorithm', 'reverse-chronological')
    limit = min(parameters.get('limit', 100), 100)

    logger.info(f"Exploring timeline with algorithm: {algorithm}, limit: {limit}")

    return _sdk_call_or_oauth(
        user_credentials,
        nsid="app.bsky.feed.getTimeline",
        params={"algorithm": algorithm, "limit": str(limit)},
        sdk_fn=lambda c: [f for item in c.app.bsky.feed.get_timeline(params={"algorithm": algorithm, "limit": limit}).feed if (f := format_post(item.post)) is not None],
        label="Timeline",
    )

def aggregate_feeds(parameters: Dict[str, Any], user_credentials=None) -> List[Dict[str, Any]]:
    """Aggregate posts from custom feeds."""
    feed_uris = parameters.get('feeds', [])
    limit = min(parameters.get('limit_per_feed', 100), 100)

    if not feed_uris:
        logger.warning("No feed URIs provided for aggregation")
        return []

    logger.info(f"=== EXPLORER: AGGREGATE FEEDS ===")
    logger.info(f"Aggregating posts from {len(feed_uris)} feeds")

    all_posts = []
    for feed_uri in feed_uris:
        posts = _sdk_call_or_oauth(
            user_credentials,
            nsid="app.bsky.feed.getFeed",
            params={"feed": feed_uri, "limit": str(limit)},
            sdk_fn=lambda c, u=feed_uri: [f for item in c.app.bsky.feed.get_feed(params={"feed": u, "limit": limit}).feed if (f := format_post(item.post)) is not None],
            label=f"Feed {feed_uri}",
        )
        all_posts.extend(posts)

    logger.info(f"Total posts aggregated from all feeds: {len(all_posts)}")
    return all_posts

def explore_accounts(parameters: Dict[str, Any], user_credentials=None) -> List[Dict[str, Any]]:
    """Get posts from specific accounts."""
    handles = parameters.get('handles', [])
    limit_per_account = min(parameters.get('limit_per_account', 100), 100)

    if not handles:
        logger.warning("No handles provided for account exploration")
        return []

    logger.info(f"=== EXPLORER: EXPLORE ACCOUNTS ===")
    logger.info(f"Exploring {len(handles)} accounts with {limit_per_account} posts per account")

    all_posts = []
    for handle in handles:
        posts = _sdk_call_or_oauth(
            user_credentials,
            nsid="app.bsky.feed.getAuthorFeed",
            params={"actor": handle, "limit": str(limit_per_account)},
            sdk_fn=lambda c, h=handle: [f for item in c.app.bsky.feed.get_author_feed(params={"actor": h, "limit": limit_per_account}).feed if (f := format_post(item.post)) is not None],
            label=f"Account {handle}",
        )
        all_posts.extend(posts)

    logger.info(f"Total posts from all accounts: {len(all_posts)}")
    return all_posts

def explore_list_feed(parameters: Dict[str, Any], user_credentials=None) -> List[Dict[str, Any]]:
    """Get posts from list members using getListFeed API."""
    list_uri = parameters.get('list_uri', '')
    limit = min(parameters.get('limit', 100), 100)

    if not list_uri:
        logger.warning("No list_uri provided for list feed exploration")
        return []

    logger.info(f"=== EXPLORER: LIST FEED ===")
    at_uri = convert_list_url_to_at_uri(list_uri)
    logger.info(f"Exploring list feed: {at_uri} with limit: {limit}")

    return _sdk_call_or_oauth(
        user_credentials,
        nsid="app.bsky.feed.getListFeed",
        params={"list": at_uri, "limit": str(limit)},
        sdk_fn=lambda c: [f for item in c.app.bsky.feed.get_list_feed(params={"list": at_uri, "limit": limit}).feed if (f := format_post(item.post)) is not None],
        label="List feed",
    )

def _collect_member_posts(members, user_credentials) -> List[Dict[str, Any]]:
    """Fetch author-feed posts for a list of starter-pack member DIDs."""
    posts: List[Dict[str, Any]] = []
    for member_did in members:
        if not member_did:
            continue
        posts.extend(_sdk_call_or_oauth(
            user_credentials,
            nsid="app.bsky.feed.getAuthorFeed",
            params={"actor": member_did, "limit": "100"},
            sdk_fn=lambda c, d=member_did: [f for item in c.app.bsky.feed.get_author_feed(actor=d, limit=100).feed if (f := format_post(item.post)) is not None],
            label=f"Starter-pack member {member_did[:20]}",
        ))
    return posts


def _collect_feed_posts(feed_uris, user_credentials) -> List[Dict[str, Any]]:
    """Fetch posts from a list of feed URIs."""
    posts: List[Dict[str, Any]] = []
    for feed_uri in feed_uris[:10]:
        if not feed_uri:
            continue
        posts.extend(_sdk_call_or_oauth(
            user_credentials,
            nsid="app.bsky.feed.getFeed",
            params={"feed": feed_uri, "limit": "100"},
            sdk_fn=lambda c, u=feed_uri: [f for item in c.app.bsky.feed.get_feed(feed=u, limit=100).feed if (f := format_post(item.post)) is not None],
            label=f"Starter-pack feed {feed_uri[:40]}",
        ))
    return posts


def explore_starter_pack_feed(parameters: Dict[str, Any], user_credentials=None) -> List[Dict[str, Any]]:
    """Get posts from starter pack members."""
    starter_pack_uri = parameters.get('starter_pack_uri', '')
    limit = min(parameters.get('limit', 100), 100)

    if not starter_pack_uri:
        logger.warning("No starter_pack_uri provided for starter pack exploration")
        return []

    try:
        logger.info(f"=== EXPLORER: STARTER PACK FEED ===")
        logger.info(f"Exploring starter pack: {starter_pack_uri} with limit: {limit}")

        # Try OAuth for the starter pack metadata
        sp_resp = _oauth_xrpc_get(user_credentials, "app.bsky.graph.getStarterPack", {"starterPack": starter_pack_uri})

        if sp_resp is not None:
            sp_data = sp_resp.get("starterPack", {})
            members = [m.get("subject", {}).get("did", "") for m in sp_data.get("listItemsSample", [])]
            if members:
                posts = _collect_member_posts(members, user_credentials)
            else:
                feed_uris = [f.get("uri", "") for f in sp_data.get("feeds", [])]
                posts = _collect_feed_posts(feed_uris, user_credentials)
        else:
            if _is_oauth_only(user_credentials):
                raise BlueskyAuthRequired(user_credentials.get('user_did'))
            client = _client_from_credentials(user_credentials)
            starter_pack = client.app.bsky.graph.get_starter_pack(starter_pack=starter_pack_uri)
            sp = starter_pack.starter_pack

            if getattr(sp, 'list_items_sample', None):
                member_dids = [m.subject.did for m in sp.list_items_sample]
                posts = _collect_member_posts(member_dids, user_credentials)
            elif getattr(sp, 'feeds', None):
                feed_uris = [f.uri for f in sp.feeds]
                posts = _collect_feed_posts(feed_uris, user_credentials)
            else:
                posts = []

        posts.sort(key=lambda x: x.get('created_at', ''), reverse=True)
        final_posts = posts[:limit]

        logger.info(f"Starter pack exploration returned {len(final_posts)} posts")
        return final_posts

    except BlueskyAuthRequired:
        raise
    except Exception as e:
        logger.error(f"Error exploring starter pack feed: {str(e)}")
        return []

def format_post(post) -> Dict[str, Any]:
    """
    Format a post from the API to a consistent structure
    
    Args:
        post: Post object from Bluesky API
        
    Returns:
        Formatted post dictionary
    """
    try:
        # Extract basic post information
        formatted = {
            'uri': post.uri,
            'cid': post.cid,
            'author': {
                'did': post.author.did,
                'handle': post.author.handle,
                'display_name': getattr(post.author, 'display_name', post.author.handle)
            },
            'text': post.record.text,
            'created_at': post.record.created_at,
            'indexed_at': getattr(post, 'indexed_at', post.record.created_at),
            'has_embedded_media': False,
            'reply_parent': None,
            'reply_root': None
        }
        
        # Check for embedded media
        if hasattr(post.record, 'embed'):
            embed = post.record.embed
            
            # Skip posts with videos
            if hasattr(embed, 'video') or str(type(embed)).find('Video') != -1:
                logger.info(f'🎬 SKIPPING VIDEO POST - Videos not supported for analysis')
                logger.info(f'    📝 Text: {post.record.text[:100]}{"..." if len(post.record.text) > 100 else ""}')
                return None  # Return None to indicate this post should be skipped
            
            if hasattr(embed, 'images'):
                formatted['has_embedded_media'] = True
                formatted['media_type'] = 'images'
                # Extract image blob references for multimodal analysis (JSON-serializable)
                image_refs = []
                for image in embed.images:
                    if hasattr(image, 'image') and hasattr(image.image, 'ref'):
                        blob_ref = image.image.ref
                        # Store blob reference as dict for JSON serialization
                        aspect_ratio = getattr(image, 'aspect_ratio', None)
                        aspect_ratio_dict = None
                        if aspect_ratio and hasattr(aspect_ratio, 'width') and hasattr(aspect_ratio, 'height'):
                            aspect_ratio_dict = {
                                'width': aspect_ratio.width,
                                'height': aspect_ratio.height
                            }
                        
                        image_refs.append({
                            'ref': {
                                'link': str(blob_ref.link) if hasattr(blob_ref, 'link') else None,
                                'mime_type': getattr(blob_ref, 'mime_type', 'image/jpeg')
                            },
                            'alt': getattr(image, 'alt', ''),
                            'aspect_ratio': aspect_ratio_dict
                        })
                formatted['image_refs'] = image_refs
            elif hasattr(embed, 'external'):
                formatted['has_embedded_media'] = True
                formatted['media_type'] = 'link'
                
        # Check for reply information
        if hasattr(post.record, 'reply'):
            if hasattr(post.record.reply, 'parent'):
                formatted['reply_parent'] = post.record.reply.parent.uri
            if hasattr(post.record.reply, 'root'):
                formatted['reply_root'] = post.record.reply.root.uri
                
        return formatted
        
    except Exception as e:
        logger.error(f"Error formatting post: {str(e)}")
        # Return minimal information if formatting fails
        return {
            'uri': getattr(post, 'uri', 'unknown'),
            'cid': getattr(post, 'cid', 'unknown'),
            'text': getattr(post.record, 'text', 'Error formatting post'),
            'error': str(e)
        }

def deduplicate_posts(posts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Remove duplicate posts from a list based on URI
    
    Args:
        posts: List of posts
        
    Returns:
        Deduplicated list of posts
    """
    seen_uris = set()
    unique_posts = []
    
    for post in posts:
        uri = post.get('uri')
        if uri and uri not in seen_uris:
            seen_uris.add(uri)
            unique_posts.append(post)
    
    return unique_posts

def sort_posts(posts: List[Dict[str, Any]], sort_by: str = 'recent') -> List[Dict[str, Any]]:
    """
    Sort posts by specified criteria
    
    Args:
        posts: List of posts
        sort_by: Sorting criteria ('recent', 'relevance')
        
    Returns:
        Sorted list of posts
    """
    if sort_by == 'recent':
        # Sort by indexed_at or created_at timestamp
        return sorted(posts, key=lambda p: p.get('indexed_at', p.get('created_at', '')), reverse=True)
    
    # Default: return as is (preserves original ordering which may have relevance baked in)
    return posts

def execute_plan(plan: List[Dict[str, Any]], limit: int = 500, user_credentials=None) -> List[Dict[str, Any]]:
    """
    Execute a feed building plan and return posts
    
    Args:
        plan: List of actions from planner_agent
        limit: Maximum number of posts to return
        user_credentials: Optional user credentials (dict with handle, password or jwt)
        
    Returns:
        List of posts from executing the plan
    """
    if not plan:
        logger.warning("Empty plan provided to execute_plan")
        return []
    
    logger.info(f"=== EXPLORER: EXECUTING PLAN ===")
    logger.info(f"Plan has {len(plan)} actions, output limit: {limit}")
    logger.info(f"Using user credentials: {bool(user_credentials)}")
    
    all_posts = []
    
    # Sort actions by priority
    priority_map = {'high': 0, 'medium': 1, 'low': 2}
    sorted_actions = sorted(
        plan, 
        key=lambda x: priority_map.get(x.get('priority', 'low'), 3)
    )
    
    logger.info(f"Actions sorted by priority: {', '.join([a.get('action_type', 'unknown') + ' (' + a.get('priority', 'unknown') + ')' for a in sorted_actions])}")
    
    # Execute each action
    for i, action in enumerate(sorted_actions):
        action_type = action.get('action_type')
        parameters = action.get('parameters', {})
        priority = action.get('priority', 'unknown')
        
        try:
            logger.info(f"=== EXPLORER: ACTION {i+1}/{len(sorted_actions)} ===")
            logger.info(f"Executing {action_type} action (priority: {priority})")
            logger.info(f"Parameters: {json.dumps(parameters, indent=2)}")
            
            start_time = time.time()
            
            if action_type == 'SEARCH':
                posts = execute_search(parameters, user_credentials)
            elif action_type == 'TIMELINE':
                posts = explore_timeline(parameters, user_credentials)
            elif action_type == 'AGGREGATE':
                posts = aggregate_feeds(parameters, user_credentials)
            elif action_type == 'EXPLORE_ACCOUNTS':
                posts = explore_accounts(parameters, user_credentials)
            elif action_type == 'EXPLORE_LIST_FEED':
                posts = explore_list_feed(parameters, user_credentials)
            elif action_type == 'EXPLORE_STARTER_PACK_FEED':
                posts = explore_starter_pack_feed(parameters, user_credentials)
            else:
                logger.warning(f"Unknown action type: {action_type}")
                continue
            
            execution_time = time.time() - start_time
            logger.info(f"Action {i+1} ({action_type}) completed in {execution_time:.2f} seconds, returned {len(posts)} posts")
            
            all_posts.extend(posts)

        except BlueskyAuthRequired:
            raise
        except Exception as e:
            logger.error(f"Error executing action {i+1} ({action_type}): {e}")
    
    # Process the combined results
    logger.info(f"=== EXPLORER: POST-PROCESSING ===")
    logger.info(f"Total posts collected from all actions: {len(all_posts)}")
    
    start_time = time.time()
    unique_posts = deduplicate_posts(all_posts)
    logger.info(f"Deduplicated from {len(all_posts)} to {len(unique_posts)} unique posts")
    
    sorted_posts = sort_posts(unique_posts)
    logger.info(f"Posts sorted by recency")
    
    final_posts = sorted_posts[:limit]
    logger.info(f"Final output: {len(final_posts)} posts (limited from {len(sorted_posts)})")
    
    processing_time = time.time() - start_time
    logger.info(f"Post-processing completed in {processing_time:.2f} seconds")
    
    if final_posts:
        logger.info(f"Sample post from final output: {json.dumps({k: final_posts[0][k] for k in ['uri', 'text'] if k in final_posts[0]}, indent=2)}")
    
    # Return limited number of posts
    return final_posts 