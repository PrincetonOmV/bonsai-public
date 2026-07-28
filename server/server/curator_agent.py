import os
import openai
import time
import json
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from io import BytesIO
from PIL import Image
from collections import deque
from atproto import models
from server.logger import logger
from server import config
import numpy as np
import hashlib

# Rate limiter - max 500 requests per minute (increased from 300)
request_times = deque(maxlen=500)

# ===== EMBEDDING-BASED CONTENT FILTERING =====
# Cost-efficient alternative to LLM-based filtering
# Uses OpenAI text-embedding-3-small (~200x cheaper than GPT-4o)

# Cache for user preference embeddings (keyed by hash of preferences)
_preference_embeddings_cache = {}

MAX_CANDIDATES = 200

def _extract_post_text_with_alt(post_data):
    """
    Extract post text combined with image alt-text for embedding.
    This allows us to filter image posts without using expensive vision models.
    
    Args:
        post_data: Post dict, record object, or string
        
    Returns:
        str: Combined text content including alt-text from images
    """
    text_parts = []
    
    try:
        # Extract main post text
        if isinstance(post_data, dict):
            text_parts.append(post_data.get('text', ''))
            
            # Extract alt-text from image_refs if available
            if post_data.get('image_refs'):
                for img_ref in post_data['image_refs']:
                    alt = img_ref.get('alt', '')
                    if alt:
                        text_parts.append(f"[Image: {alt}]")
                        
        elif hasattr(post_data, 'text'):
            text_parts.append(post_data.text)
            
            # Extract alt-text from embed if it's an image embed
            if hasattr(post_data, 'embed') and post_data.embed:
                embed = post_data.embed
                # Handle AppBskyEmbedImages.Main
                if hasattr(embed, 'images'):
                    for img in embed.images:
                        alt = getattr(img, 'alt', '')
                        if alt:
                            text_parts.append(f"[Image: {alt}]")
        else:
            text_parts.append(str(post_data))
            
    except Exception as e:
        logger.warning(f"⚠️ Error extracting alt-text: {str(e)}")
        # Fall back to just the post text
        if isinstance(post_data, dict):
            text_parts = [post_data.get('text', '')]
        elif hasattr(post_data, 'text'):
            text_parts = [post_data.text]
        else:
            text_parts = [str(post_data)]
    
    return " ".join(filter(None, text_parts))


def _get_openai_client():
    """Get OpenAI client (Azure or standard)"""
    if getattr(config, 'USE_AZURE', False):
        return openai.AzureOpenAI(
            api_key=os.getenv("AZURE_OPENAI_KEY"),
            api_version=os.getenv("OPENAI_API_VERSION", "2023-05-15"),
            azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT")
        )
    else:
        return openai.OpenAI(
            api_key=os.getenv("OPENAI_API_KEY"),
            base_url=os.getenv("OPENAI_BASE_URL", None)
        )


def _hash_preferences(user_preferences):
    """Create a stable hash of user preferences for cache key"""
    if not user_preferences:
        return "empty"
    
    prefs = user_preferences.get('preferences', [])
    excls = user_preferences.get('exclusions', [])
    
    # Create deterministic string representation
    pref_str = "|".join(sorted([f"{p['content']}:{p['importance']}" for p in prefs]))
    excl_str = "|".join(sorted([f"{e['content']}:{e['importance']}" for e in excls]))
    
    combined = f"P:{pref_str}||E:{excl_str}"
    return hashlib.md5(combined.encode()).hexdigest()


def get_embeddings(texts, model=None):
    """
    Get embeddings for a list of texts using OpenAI API
    
    Args:
        texts: List of strings to embed
        model: Embedding model to use (defaults to config.EMBEDDING_MODEL)
        
    Returns:
        np.ndarray: Array of embeddings with shape (len(texts), dimensions)
    """
    if not texts:
        return np.array([])
    
    # API rejects empty strings; ensure every item is a non-empty string (preserve order/length for batch alignment)
    normalized = []
    for t in texts:
        s = t if isinstance(t, str) else str(t) if t is not None else " "
        normalized.append(s.strip() if s.strip() else " ")
    
    model = model or getattr(config, 'EMBEDDING_MODEL', 'text-embedding-3-small')
    
    try:
        client = _get_openai_client()
        
        # Apply rate limiting
        rate_limit()
        
        logger.debug(f"Generating embeddings for {len(normalized)} texts using {model}")
        start_time = time.time()
        
        response = client.embeddings.create(
            model=model,
            input=normalized
        )
        
        elapsed = time.time() - start_time
        logger.debug(f"Generated {len(normalized)} embeddings in {elapsed:.2f}s")
        
        # Extract embeddings and convert to numpy array
        embeddings = np.array([item.embedding for item in response.data])
        
        return embeddings
        
    except Exception as e:
        logger.error(f"❌ EMBEDDING ERROR: {str(e)}")
        return np.array([])


def cosine_similarity(a, b):
    """
    Compute cosine similarity between two vectors or between a vector and matrix
    
    Args:
        a: Single embedding vector (1D) or matrix of embeddings (2D)
        b: Single embedding vector (1D) or matrix of embeddings (2D)
        
    Returns:
        float or np.ndarray: Similarity score(s) between -1 and 1
    """
    # Handle 1D vs 2D arrays
    if a.ndim == 1:
        a = a.reshape(1, -1)
    if b.ndim == 1:
        b = b.reshape(1, -1)
    
    # Normalize vectors
    a_norm = a / (np.linalg.norm(a, axis=1, keepdims=True) + 1e-10)
    b_norm = b / (np.linalg.norm(b, axis=1, keepdims=True) + 1e-10)
    
    # Compute cosine similarity
    similarity = np.dot(a_norm, b_norm.T)
    
    return similarity


def get_preference_embeddings(user_preferences):
    """
    Get or compute cached embeddings for user preferences and exclusions
    
    Args:
        user_preferences: Dict with 'preferences' and 'exclusions' lists
        
    Returns:
        Dict with 'preference_embeddings', 'exclusion_embeddings', 
        'preference_weights', 'exclusion_weights'
    """
    if not user_preferences:
        return None
    
    cache_key = _hash_preferences(user_preferences)
    
    # Check cache
    if cache_key in _preference_embeddings_cache:
        logger.debug("Using cached preference embeddings")
        return _preference_embeddings_cache[cache_key]
    
    logger.debug("Computing preference embeddings")
    
    preferences = user_preferences.get('preferences', [])
    exclusions = user_preferences.get('exclusions', [])
    
    result = {
        'preference_embeddings': None,
        'exclusion_embeddings': None,
        'preference_weights': [],
        'exclusion_weights': []
    }
    
    # Embed preferences
    if preferences:
        pref_texts = [p['content'] for p in preferences]
        pref_weights = [2.0 if p['importance'] == 'strongly_want' else 1.0 for p in preferences]
        
        pref_embeddings = get_embeddings(pref_texts)
        if pref_embeddings.size > 0:
            result['preference_embeddings'] = pref_embeddings
            result['preference_weights'] = pref_weights
            logger.debug(f"Embedded {len(preferences)} preferences")
    
    # Embed exclusions
    if exclusions:
        excl_texts = [e['content'] for e in exclusions]
        excl_weights = [2.0 if e['importance'] == 'strongly_dont_want' else 1.0 for e in exclusions]
        
        excl_embeddings = get_embeddings(excl_texts)
        if excl_embeddings.size > 0:
            result['exclusion_embeddings'] = excl_embeddings
            result['exclusion_weights'] = excl_weights
            logger.debug(f"Embedded {len(exclusions)} exclusions")
    
    # Cache the result
    _preference_embeddings_cache[cache_key] = result
    logger.debug(f"Cached preference embeddings (key: {cache_key[:8]}...)")
    
    return result


def should_include_post_embedding(post_text, user_preferences=None, author=None, context="manual"):
    """
    Embedding-based post filtering - much cheaper than LLM-based approach.
    
    Uses cosine similarity between post embedding and preference/exclusion embeddings.
    Falls back to LLM for edge cases or posts with images.
    
    Args:
        post_text: The text content of the post (can be dict with 'text' key or string)
        user_preferences: Dict containing 'preferences' and 'exclusions' lists
        author: Optional author information
        context: Context for logging - "scheduled", "manual", "firehose", or "other"
        
    Returns:
        tuple (boolean, int): (should_include, priority_score)
        - should_include: True if post should be included in feed
        - priority_score: 1-10 score indicating post priority
    """
    try:
        # Handle different post input formats
        if isinstance(post_text, dict):
            has_images = post_text.get('has_embedded_media', False) and post_text.get('media_type') == 'images'
            if not author and 'author' in post_text:
                author = post_text['author'].get('handle', 'Unknown')
        elif hasattr(post_text, 'text'):
            has_images = hasattr(post_text, 'embed') and post_text.embed is not None
        else:
            has_images = False
        
        # Extract text content (includes alt-text for images)
        post_content = _extract_post_text_with_alt(post_text)
        
        if has_images:
            logger.debug("Post has images, using text + alt-text for filtering")
        
        # If no preferences, include with neutral priority
        if not user_preferences:
            return True, 3
        
        preferences = user_preferences.get('preferences', [])
        exclusions = user_preferences.get('exclusions', [])
        
        if not preferences and not exclusions:
            return True, 3
        
        # Get preference embeddings (cached)
        pref_data = get_preference_embeddings(user_preferences)
        
        if not pref_data:
            logger.warning(f"⚠️ EMBEDDING: Failed to get preference embeddings, falling back to include")
            return True, 3
        
        # Get post embedding
        post_embedding = get_embeddings([post_content])
        
        if post_embedding.size == 0:
            logger.warning(f"⚠️ EMBEDDING: Failed to embed post, falling back to include")
            return True, 3
        
        # Calculate similarity to exclusions first (these take priority)
        max_exclusion_sim = 0.0
        
        if pref_data['exclusion_embeddings'] is not None:
            excl_sims = cosine_similarity(post_embedding, pref_data['exclusion_embeddings'])[0]
            weighted_excl_sims = excl_sims * np.array(pref_data['exclusion_weights'])
            max_idx = np.argmax(weighted_excl_sims)
            max_exclusion_sim = weighted_excl_sims[max_idx]
        
        # Check for strong exclusion match
        excl_threshold = getattr(config, 'EMBEDDING_EXCLUSION_THRESHOLD', 0.45)
        if max_exclusion_sim >= excl_threshold:
            logger.debug(f"Exclude: high exclusion match ({max_exclusion_sim:.3f} >= {excl_threshold})")
            return False, 0
        
        # Calculate similarity to preferences
        max_preference_sim = 0.0
        
        if pref_data['preference_embeddings'] is not None:
            pref_sims = cosine_similarity(post_embedding, pref_data['preference_embeddings'])[0]
            weighted_pref_sims = pref_sims * np.array(pref_data['preference_weights'])
            max_idx = np.argmax(weighted_pref_sims)
            max_preference_sim = weighted_pref_sims[max_idx]
        
        # Decision logic based on similarity scores
        pref_threshold = getattr(config, 'EMBEDDING_PREFERENCE_THRESHOLD', 0.35)

        # ambiguous_low = getattr(config, 'EMBEDDING_AMBIGUOUS_LOW', 0.30)
        # Check for ambiguous cases that need LLM
        # is_ambiguous = (
        #     (max_exclusion_sim >= ambiguous_low and max_exclusion_sim < excl_threshold) or
        #     (max_preference_sim >= ambiguous_low and max_preference_sim < pref_threshold and max_exclusion_sim > 0.2)
        # )
        
        # if is_ambiguous:
        #     logger.debug("Ambiguous similarity; falling back to LLM")
        #     return should_include_post(post_text, user_preferences, author, context)
        
        # Calculate priority score based on preference similarity
        if max_preference_sim >= pref_threshold * 1.5:  # Strong match
            priority = min(10, int(7 + (max_preference_sim - pref_threshold) * 10))
        elif max_preference_sim >= pref_threshold:  # Good match
            priority = min(7, int(4 + (max_preference_sim - pref_threshold) * 10))
        else:  # Neutral content (no exclusion, weak/no preference)
            priority = 3  # Neutral priority for content diversity
        logger.debug(f"Include with priority={priority} (pref_sim={max_preference_sim:.3f})")
        
        return True, priority
        
    except Exception as e:
        logger.error(f"❌ EMBEDDING ERROR: {str(e)}")
        # Fall back to including with neutral priority
        return True, 3


def batch_filter_posts_embedding(posts, user_preferences, context="manual"):
    """
    Efficiently filter multiple posts using batch embedding.
    Much more efficient than calling should_include_post_embedding for each post.
    
    Args:
        posts: List of posts to filter
        user_preferences: Dict with 'preferences' and 'exclusions'
        context: Context for logging
        
    Returns:
        List of (post, priority) tuples for posts that should be included
    """
    if not posts:
        return []
    
    logger.debug(f"Batch embedding: processing {len(posts)} posts")
    start_time = time.time()
    
    # Collect all posts with their text content (includes alt-text for images)
    text_only_posts = [(post, _extract_post_text_with_alt(post)) for post in posts]
    
    logger.debug(f"Processing {len(text_only_posts)} posts with text + alt-text embedding")
    
    candidates = []
    
    # Process text-only posts in batch
    if text_only_posts and user_preferences:
        preferences = user_preferences.get('preferences', [])
        exclusions = user_preferences.get('exclusions', [])
        
        if preferences or exclusions:
            # Get preference embeddings (cached)
            pref_data = get_preference_embeddings(user_preferences)
            
            if pref_data:
                # Batch embed all post texts
                post_texts = [text for _, text in text_only_posts]
                post_embeddings = get_embeddings(post_texts)
                
                if post_embeddings.size > 0:
                    # Calculate similarities for all posts at once
                    excl_threshold = getattr(config, 'EMBEDDING_EXCLUSION_THRESHOLD', 0.5)
                    pref_threshold = getattr(config, 'EMBEDDING_PREFERENCE_THRESHOLD', 0.2)
                    
                    for i, (post, post_text) in enumerate(text_only_posts):
                        post_emb = post_embeddings[i:i+1]
                        
                        # Check exclusions
                        max_excl_sim = 0.0
                        if pref_data['exclusion_embeddings'] is not None:
                            excl_sims = cosine_similarity(post_emb, pref_data['exclusion_embeddings'])[0]
                            weighted = excl_sims * np.array(pref_data['exclusion_weights'])
                            max_excl_sim = np.max(weighted)
                        
                        if max_excl_sim >= excl_threshold:
                            continue  # Exclude
                        
                        # Check preferences
                        max_pref_sim = 0.0
                        if pref_data['preference_embeddings'] is not None:
                            pref_sims = cosine_similarity(post_emb, pref_data['preference_embeddings'])[0]
                            weighted = pref_sims * np.array(pref_data['preference_weights'])
                            max_pref_sim = np.max(weighted)
                        
                        if max_pref_sim >= pref_threshold:
                            candidates.append((post, max_pref_sim))
           
                else:
                    # Embedding failed, include all with neutral priority
                    # results.extend([(post, 3) for post, _ in text_only_posts])
                    candidates.extend([(post, 0.2) for post, _ in text_only_posts])
            else:
                # No preference embeddings, include all - SHOULD NOT HAPPEN
                candidates.extend([(post, 0.2) for post, _ in text_only_posts])
        else:
            # No preferences/exclusions, include all - SHOULD NOT HAPPEN
            candidates.extend([(post, 0.2) for post, _ in text_only_posts])
    elif text_only_posts:
        # No user preferences, include all - SHOULD NOT HAPPEN
        candidates.extend([(post, 0.2) for post, _ in text_only_posts])
    
    candidates = sorted(candidates, key=lambda x: x[1], reverse=True)
    # candidates = candidates[:MAX_CANDIDATES]

    elapsed = time.time() - start_time
    logger.info(f"Batch embedding: filtered {len(posts)} → {len(candidates)} posts in {elapsed:.2f}s")
    
    return candidates

def download_and_encode_image(image_url, max_size=(800, 800)):
    """
    Download an image from URL and encode it as base64 for OpenAI API (multimodal)
    
    Args:
        image_url: URL of the image to download
        max_size: Maximum size tuple (width, height) to resize image
        
    Returns:
        tuple: (base64_string, mime_type) or (None, None) if error
    """
    try:
        logger.debug(f"Downloading image: {image_url[:80]}...")
        
        # Download the image
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        }
        response = requests.get(image_url, headers=headers, timeout=10)
        response.raise_for_status()
        
        # Open image with PIL
        image = Image.open(BytesIO(response.content))
        
        # Convert to RGB if necessary (for PNG with transparency)
        if image.mode != 'RGB':
            image = image.convert('RGB')
        
        # Resize if needed to reduce token usage
        if image.size[0] > max_size[0] or image.size[1] > max_size[1]:
            image.thumbnail(max_size, Image.Resampling.LANCZOS)
        
        # Convert to base64
        buffer = BytesIO()
        image.save(buffer, format='JPEG', quality=85)
        image_bytes = buffer.getvalue()
        base64_string = base64.b64encode(image_bytes).decode('utf-8')
        mime_type = 'image/jpeg'
        return base64_string, mime_type
        
    except Exception as e:
        logger.error(f"❌ Error processing image {image_url}: {str(e)}")
        return None, None

def rate_limit():
    """Basic rate limiting for API calls"""
    now = time.time()
    if len(request_times) == 500:  # Check if we've made 500 requests
        time_diff = now - request_times[0]
        if time_diff < 60:  # Less than a minute since oldest request
            time.sleep(60 - time_diff)  # Wait until a minute has passed
    request_times.append(now)

def extract_image_urls(post_data):
    """
    Extract image URLs from post data for multimodal analysis
    
    Args:
        post_data: Can be a dict (from feed generation) or a string/record (from firehose)
        
    Returns:
        List of image URLs
    """
    image_urls = []
    
    try:
        # Handle dict format (from feed generation)
        if isinstance(post_data, dict):
            if post_data.get('has_embedded_media') and post_data.get('media_type') == 'images':
                if 'image_refs' in post_data and post_data['image_refs']:
                    image_refs = post_data['image_refs']
                    for image_ref in image_refs:
                        if image_ref.get('ref') and image_ref['ref'].get('link'):
                            blob_link = image_ref['ref']['link']
                            post_uri = post_data.get('uri', '') or getattr(post_data, 'uri', '')
                            if post_uri and post_uri.startswith('at://'):
                                did = post_uri.split('/')[2]
                                image_url = f"https://cdn.bsky.app/img/feed_thumbnail/plain/{did}/{blob_link}@jpeg"
                            else:
                                image_url = f"https://cdn.bsky.app/img/feed_fullsize/plain/{blob_link}"
                            image_urls.append(image_url)
                else:
                    logger.warning("Post has images flag but image_refs not available")
                    return []
        
        # Handle record format (from firehose - models.AppBskyFeedPost.Record)
        elif hasattr(post_data, 'embed') and isinstance(post_data.embed, models.AppBskyEmbedImages.Main):
            for image in post_data.embed.images:
                if hasattr(image, 'image') and hasattr(image.image, 'ref'):
                    blob_ref = image.image.ref
                    blob_link = None
                    if isinstance(blob_ref, str):
                        blob_link = blob_ref
                    elif isinstance(blob_ref, dict) and '$link' in blob_ref:
                        blob_link = blob_ref['$link']
                    elif hasattr(blob_ref, 'link'):
                        blob_link = blob_ref.link
                    else:
                        continue
                    
                    try:
                        did = None
                        if hasattr(post_data, 'author') and hasattr(post_data.author, 'did'):
                            did = post_data.author.did
                        elif hasattr(post_data, 'did'):
                            did = post_data.did
                        if did:
                            image_url = f"https://cdn.bsky.app/img/feed_thumbnail/plain/{did}/{blob_link}@jpeg"
                        else:
                            image_url = f"https://cdn.bsky.app/img/feed_fullsize/plain/{blob_link}"
                        image_urls.append(image_url)
                    except Exception as url_error:
                        logger.debug(f"Error constructing image URL: {url_error}")
                        image_urls.append(f"https://cdn.bsky.app/img/feed_fullsize/plain/{blob_link}")
            
    except Exception as e:
        logger.error(f"Error extracting image URLs: {str(e)}")
    
    logger.debug(f"Extracted {len(image_urls)} image URLs from post")
    return image_urls

def should_include_post(post_text, user_preferences=None, author=None, context="manual"):
    """
    Evaluates if post should be included based on user preferences and exclusions
    Args:
        post_text: The text content of the post to evaluate (can be dict with 'text' key or string)
        user_preferences: Dict containing 'preferences' and 'exclusions' lists with importance levels
        author: Optional author information
        context: Context for model selection - "scheduled", "manual", "firehose", or "other"
    Returns: 
        tuple (boolean, int): (should_include, priority_score)
        - should_include: True if post should be included in feed
        - priority_score: 1-10 score indicating post priority (only meaningful if should_include=True)
    """
    try:
        # Handle different post input formats for backward compatibility
        if isinstance(post_text, dict):
            post_content = post_text.get('text', '')
            if not author and 'author' in post_text:
                author = post_text['author'].get('handle', 'Unknown')
        elif hasattr(post_text, 'text'):
            # Handle record format (models.AppBskyFeedPost.Record)
            post_content = post_text.text
        else:
            # Handle string format
            post_content = post_text
        
        # Extract image URLs for multimodal analysis
        image_urls = extract_image_urls(post_text)
        has_images = len(image_urls) > 0
        
        # Select appropriate model based on context and content type
        selected_model = config.get_model_for_context(context, has_images)
        
        logger.debug(f"Curator context={context} has_images={has_images} model={selected_model}")
            
        # If no preferences provided, include the post with neutral priority
        if not user_preferences:
            return True, 3
            
        preferences = user_preferences.get('preferences', [])
        exclusions = user_preferences.get('exclusions', [])
        
        # If no preferences or exclusions, include the post with neutral priority
        if not preferences and not exclusions:
            return True, 3
            
        # Apply rate limiting
        rate_limit()
        
        logger.debug(f"Evaluating post from {author or 'Unknown'} ({len(preferences)} prefs, {len(exclusions)} exclusions)")
        
        # Format preferences for the prompt
        preferences_formatted = []
        for pref in preferences:
            importance_label = "ALWAYS SHOW" if pref['importance'] == "strongly_want" else "SHOW MORE OFTEN"
            preferences_formatted.append(f"- {pref['content']} [{importance_label}]")
        
        # Format exclusions for the prompt  
        exclusions_formatted = []
        for excl in exclusions:
            importance_label = "NEVER SHOW" if excl['importance'] == "strongly_dont_want" else "SHOW LESS OFTEN"
            exclusions_formatted.append(f"- {excl['content']} [{importance_label}]")
        
        # Create the system prompt
        system_prompt_parts = ["You are a content curator that respects user preferences for their personalized feed."]
        
        if preferences_formatted:
            system_prompt_parts.append(f"""
The user WANTS to see content about these topics:
{chr(10).join(preferences_formatted)}
""")
        
        if exclusions_formatted:
            system_prompt_parts.append(f"""
The user DOES NOT want to see content about these topics:
{chr(10).join(exclusions_formatted)}
""")
        
        # Add multimodal analysis instructions if post has images
        if has_images:
            system_prompt_parts.append("""
MULTIMODAL ANALYSIS INSTRUCTIONS:
- This post contains images - analyze BOTH text and visual content together
- Consider images for mental health concerns, self-harm indicators, or sensitive content
- Look for text within images that might not be captured in the post text
- Consider visual context that might change the meaning of the text
- For mental health content, be especially careful with images showing:
  * Self-harm, scars, or concerning body image content
  * Crisis situations, emergency scenarios, or distressing visual content
  * Medications, hospitals, or therapy settings that might indicate distress
  * Visual indicators of eating disorders, substance use, or self-harm
  * Screenshots of concerning conversations or messages
- Visual context can completely change the meaning of seemingly innocent text
- If images contain concerning content, prioritize safety over user preferences
""")
        
        system_prompt_parts.append("""
EVALUATION GUIDELINES:
1. NEVER SHOW items should be completely blocked - if the post relates to these topics at all, exclude it
2. SHOW LESS OFTEN items should be filtered out unless they're particularly relevant or high-quality
3. SHOW MORE OFTEN items should be given preference - include these posts even if they're borderline relevant
4. ALWAYS SHOW items should be prioritized - include these posts if they relate to the topic at all
5. NEUTRAL CONTENT (doesn't match preferences but not excluded) should be INCLUDED LIBERALLY for feed diversity

CONTENT MATCHING:
- Consider the main topic, theme, and context of the post
- Pay attention to hashtags, mentions, and embedded content
- Look for indirect references and related concepts
- Be more strict with exclusions (NEVER/LESS) and more lenient with preferences (MORE/ALWAYS)
- BE INCLUSIVE of neutral content that doesn't match preferences but isn't excluded

PRIORITY SCORING (for included posts):
- 10: Perfect match for ALWAYS SHOW preferences (exact topic, high quality)
- 8-9: Good match for ALWAYS SHOW preferences (related topic, good quality)
- 6-7: Perfect match for SHOW MORE OFTEN preferences (exact topic)
- 4-5: Good match for SHOW MORE OFTEN preferences (related topic)
- 3-4: Neutral/general interest content (no strong preference match) - INCLUDE THESE FOR DIVERSITY
- 2-3: Borderline relevant but acceptable content - INCLUDE THESE FOR DISCOVERY
- 1: Barely relevant but not harmful content - INCLUDE THESE FOR VARIETY

DECISION PROCESS:
1. First check if the post matches any NEVER SHOW exclusions - if yes, exclude immediately
2. Then check if it matches SHOW LESS OFTEN exclusions - if yes, be very strict about including it
3. Check if it matches any ALWAYS SHOW preferences - if yes, include it with priority 8-10
4. Check if it matches SHOW MORE OFTEN preferences - if yes, include it with priority 4-7
5. If no strong matches AND no exclusions match, DEFAULT TO INCLUDE with priority 2-4 for content diversity
6. Only exclude if the content is clearly harmful, spam, or matches exclusions

CONTENT DIVERSITY PRINCIPLE:
- The user wants a diverse feed that includes content beyond their specific preferences
- If content doesn't match exclusions, lean toward including it for discovery and variety
- Neutral content helps prevent echo chambers and exposes users to new topics
- Only exclude content that is clearly unwanted, not just unrelated to preferences

RESPONSE FORMAT:
- If excluding: respond with 'no'
- If including: respond with 'yes:PRIORITY' where PRIORITY is a number 1-10
- Examples: 'yes:10', 'yes:7', 'yes:3', 'no'
- When in doubt about neutral content, choose 'yes:3' rather than 'no'

'yes:X' = include this post in the user's feed with priority X
'no' = exclude this post from the user's feed""")
        
        system_prompt = "\n".join(system_prompt_parts)
        logger.debug(f"System prompt length: {len(system_prompt)} chars")
        
        # Create the user prompt with post text
        author_context = f"Post author: {author}" if author else ""
        text_content = f"Post text: {post_content}\n{author_context}"
        
        # Initialize OpenAI client (Azure or standard)
        if getattr(config, 'USE_AZURE', False):
            client = openai.AzureOpenAI(
                api_key=os.getenv("AZURE_OPENAI_KEY"),
                api_version=os.getenv("OPENAI_API_VERSION", "2023-05-15"),
                azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT")
            )
        else:
            client = openai.OpenAI(
                api_key=os.getenv("OPENAI_API_KEY"),
                base_url=os.getenv("OPENAI_BASE_URL", None)
            )
        
        # Create multimodal message if post has images
        if has_images:
            user_content = [{"type": "text", "text": text_content}]
            for img_url in image_urls:
                base64_image, mime_type = download_and_encode_image(img_url)
                if base64_image:
                    data_url = f"data:{mime_type};base64,{base64_image}"
                    user_content.append({"type": "image_url", "image_url": {"url": data_url}})
                else:
                    logger.warning("Skipped image due to processing error")
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content}
            ]
            max_tokens = 50
        else:
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text_content}
            ]
            max_tokens = 15
        
        logger.debug(f"Calling OpenAI ({selected_model}, {'multimodal' if has_images else 'text'})")
        
        start_time = time.time()
        
        max_retries = 2
        for attempt in range(max_retries + 1):
            try:
                if attempt > 0:
                    logger.debug(f"OpenAI retry {attempt}/{max_retries}")
                
                response = client.chat.completions.create(
                    model=selected_model,
                    messages=messages,
                    temperature=0.1,
                    max_tokens=max_tokens
                )
                
                api_time = time.time() - start_time
                result = response.choices[0].message.content.strip().lower()
                logger.debug(f"OpenAI response: '{result}' ({api_time:.2f}s)")
                
                # Parse the response for priority
                if result.startswith('yes:'):
                    try:
                        priority_str = result.split(':')[1]
                        priority = max(1, min(10, int(priority_str)))
                        return True, priority
                    except (IndexError, ValueError):
                        logger.warning(f"Invalid priority in response '{result}', defaulting to 3")
                        return True, 3
                elif result == 'yes':
                    return True, 3
                else:
                    logger.debug("Decision: exclude")
                    return False, 0
                    
            except openai.RateLimitError as rate_error:
                if attempt < max_retries:
                    logger.warning(f"OpenAI rate limit, retrying in 30s: {rate_error}")
                    time.sleep(30)
                    continue
                logger.error("Rate limit persisted after retries; excluding post")
                return False, 0
            except openai.APIError as api_error:
                logger.error(f"OpenAI API error: {api_error}")
                return False, 0
            except Exception as general_error:
                logger.error(f"Curator error: {general_error}")
                return False, 0
        
    except Exception as e:
        logger.error(f"Content filtering error: {e}")
        return True, 3  # Include with neutral priority on error 

def calculate_normalized_engagement(post):
    """
    Normalize engagement metrics to 0-1 scale
    
    Args:
        post: Post dictionary with engagement metrics
        
    Returns:
        float: Normalized engagement score (0-1)
    """
    try:
        likes = post.get('like_count', 0)
        reposts = post.get('repost_count', 0) 
        replies = post.get('reply_count', 0)
        
        # Weighted engagement (reposts/replies worth more than likes)
        raw_engagement = likes + (reposts * 3) + (replies * 2)
        
        # Calculate post age in hours
        post_age_hours = calculate_post_age_hours(post)
        
        # Normalize by post age for engagement velocity
        engagement_velocity = raw_engagement / max(post_age_hours, 0.5)
        
        # Convert to 0-1 scale (tune max_velocity based on Bluesky engagement patterns)
        # Typical social media: 1-2 engagement/hour = decent, 5+ = good, 10+ = viral
        max_velocity = 5  # Much more reasonable for social media
        normalized_engagement = min(1.0, engagement_velocity / max_velocity)
        
        return normalized_engagement
        
    except Exception as e:
        logger.error(f"Error calculating engagement: {str(e)}")
        return 0.0

def calculate_post_age_hours(post):
    """
    Calculate post age in hours
    
    Args:
        post: Post dictionary with timestamp
        
    Returns:
        float: Age in hours
    """
    try:
        # Try different timestamp fields
        timestamp_str = post.get('created_at') or post.get('indexed_at')
        if not timestamp_str:
            return 24.0  # Default to 24 hours if no timestamp
        
        # Parse ISO timestamp
        if timestamp_str.endswith('Z'):
            timestamp_str = timestamp_str[:-1] + '+00:00'
        
        from datetime import datetime, timezone
        post_time = datetime.fromisoformat(timestamp_str)
        if post_time.tzinfo is None:
            post_time = post_time.replace(tzinfo=timezone.utc)
        
        now = datetime.now(timezone.utc)
        age_hours = (now - post_time).total_seconds() / 3600
        
        return max(0.01, age_hours)  # Minimum age to avoid division by zero
        
    except Exception as e:
        logger.error(f"Error calculating post age: {str(e)}")
        return 24.0  # Default to 24 hours if parsing fails

# ===== WEIGHTED BORDA COUNT RANKING SYSTEM =====

def rank_posts_by_relevance(posts, user_preferences, context="manual", use_embeddings=True):
    """
    Rank all posts by relevance score using embeddings (default) or LLM fallback.
    When using embeddings, runs LLM (should_include_post) on candidates in parallel to reduce latency.

    Args:
        posts: List of posts to rank
        user_preferences: User preferences for matching
        context: Context for model selection - "scheduled", "manual", "firehose", or "other"
        use_embeddings: If True, use embedding-based filtering (faster/cheaper).
                       If False, use LLM for each post (more accurate but expensive).

    Returns:
        List of (post, rank, score) tuples sorted by relevance (rank 1 = most relevant)
    """
    try:
        logger.debug(f"Borda relevance: {len(posts)} posts (context={context}, embeddings={use_embeddings})")

        candidates = batch_filter_posts_embedding(posts, user_preferences, context)
        llm_batch_size = MAX_CANDIDATES  # Process ranked candidates in groups of 200
        min_included_target = 5

        max_workers = config.CURATOR_LLM_MAX_WORKERS
        scored_posts = []
        def _check_one(candidate):
            post, _ = candidate
            include_post, priority = should_include_post(post, user_preferences, context=context)
            return (post, include_post, priority)

        for batch_start in range(0, len(candidates), llm_batch_size):
            batch_candidates = candidates[batch_start:batch_start + llm_batch_size]
            logger.debug(
                f"Evaluating ranked candidate batch {batch_start // llm_batch_size + 1} "
                f"({len(batch_candidates)} posts)"
            )

            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {executor.submit(_check_one, c): c for c in batch_candidates}
                for future in as_completed(futures):
                    try:
                        post, include_post, priority = future.result()
                        if include_post:
                            scored_posts.append((post, priority))
                    except Exception as e:
                        logger.warning(f"LLM check failed for candidate: {e}")

            if len(scored_posts) >= min_included_target:
                logger.debug(
                    f"Reached inclusion target ({len(scored_posts)} >= {min_included_target}); "
                    "stopping further candidate batches"
                )
                break

        # Sort by priority (higher priority = better = lower rank)
        scored_posts.sort(key=lambda x: x[1], reverse=True)

        # Assign ranks (1 = best)
        ranked_posts = []
        for rank, (post, score) in enumerate(scored_posts, 1):
            ranked_posts.append((post, rank, score))

        logger.debug(f"Relevance: {len(ranked_posts)} included from {len(posts)}")
        return ranked_posts

    except Exception as e:
        logger.error(f"Error ranking posts by relevance: {str(e)}")
        return []


def rank_posts_by_recency(posts):
    """
    Rank all posts by recency (newest first)
    
    Args:
        posts: List of posts to rank
        
    Returns:
        List of (post, rank) tuples sorted by recency (rank 1 = newest)
    """
    try:
        logger.debug(f"Borda recency: {len(posts)} posts")
        
        # Sort by created_at timestamp (newer = better = lower rank)
        posts_with_time = []
        for post in posts:
            timestamp = post.get('created_at', '')
            if not timestamp:
                timestamp = post.get('indexed_at', '')
            posts_with_time.append((post, timestamp))
        
        # Sort by timestamp (newest first)
        posts_with_time.sort(key=lambda x: x[1], reverse=True)
        
        # Assign ranks (1 = newest)
        ranked_posts = []
        for rank, (post, timestamp) in enumerate(posts_with_time, 1):
            ranked_posts.append((post, rank))
        
        if posts_with_time:
            logger.debug(f"Recency range: {posts_with_time[0][1]} to {posts_with_time[-1][1]}")
        return ranked_posts
        
    except Exception as e:
        logger.error(f"Error ranking posts by recency: {str(e)}")
        return []


def rank_posts_by_engagement(posts):
    """
    Rank all posts by engagement metrics (likes + reposts*3 + replies*2)
    
    Args:
        posts: List of posts to rank
        
    Returns:
        List of (post, rank, score) tuples sorted by engagement (rank 1 = most engaging)
    """
    try:
        logger.debug(f"Borda engagement: {len(posts)} posts")
        engagement_posts = []
        
        for post in posts:
            likes = post.get('like_count', 0)
            reposts = post.get('repost_count', 0)
            replies = post.get('reply_count', 0)
            
            # Weighted engagement score (reposts/replies worth more than likes)
            engagement_score = likes + (reposts * 3) + (replies * 2)
            engagement_posts.append((post, engagement_score))
        
        # Sort by engagement (higher engagement = better = lower rank)
        engagement_posts.sort(key=lambda x: x[1], reverse=True)
        
        # Assign ranks (1 = most engaging)
        ranked_posts = []
        for rank, (post, score) in enumerate(engagement_posts, 1):
            ranked_posts.append((post, rank, score))
        
        logger.debug(f"Engagement ranking: {len(ranked_posts)} posts")
        if engagement_posts:
            logger.debug(f"Engagement range: {engagement_posts[0][1]} to {engagement_posts[-1][1]}")
        
        return ranked_posts
        
    except Exception as e:
        logger.error(f"Error ranking posts by engagement: {str(e)}")
        return []


def aggregate_rankings_weighted_borda(posts, user_preferences, weights, context="manual", use_embeddings=True):
    """
    Aggregate three rankings using Weighted Borda Count method
    
    Args:
        posts: List of posts to rank
        user_preferences: User preferences for relevance scoring
        weights: Dict with keys 'relevance', 'popularity', 'recency'
        context: Context for model selection - "scheduled", "manual", "firehose", or "other"
        use_embeddings: If True, use embedding-based filtering (faster/cheaper).
        
    Returns:
        List of posts sorted by final aggregated Borda ranking
    """
    try:
        logger.debug(f"Borda aggregation: {len(posts)} posts weights={weights}")
        
        # Generate three separate rankings
        relevance_ranking = rank_posts_by_relevance(posts, user_preferences, context, use_embeddings)
        recency_ranking = rank_posts_by_recency(posts)
        engagement_ranking = rank_posts_by_engagement(posts)
        
        # Create lookup dictionaries for efficient ranking access
        relevance_ranks = {post.get('uri', id(post)): rank for post, rank, _ in relevance_ranking}
        recency_ranks = {post.get('uri', id(post)): rank for post, rank in recency_ranking}
        engagement_ranks = {post.get('uri', id(post)): rank for post, rank, _ in engagement_ranking}
        
        # Only include posts that passed relevance filtering (LLM said yes)
        eligible_posts = [post for post, _, _ in relevance_ranking]
        
        logger.debug(f"Eligible after relevance: {len(eligible_posts)}")
        final_scores = []
        
        for post in eligible_posts:
            post_uri = post.get('uri', id(post))
            relevance_rank = relevance_ranks.get(post_uri, len(eligible_posts))
            recency_rank = recency_ranks.get(post_uri, len(posts))
            engagement_rank = engagement_ranks.get(post_uri, len(posts))
            final_score = (weights.get('relevance', 0) * relevance_rank +
                          weights.get('popularity', 0) * engagement_rank +
                          weights.get('recency', 0) * recency_rank)
            final_scores.append((post, final_score))
        
        final_scores.sort(key=lambda x: x[1])
        if final_scores:
            logger.info(f"Borda: {len(final_scores)} posts (scores {final_scores[0][1]:.2f}–{final_scores[-1][1]:.2f})")
        
        # Return sorted posts
        return [post for post, _ in final_scores]
        
    except Exception as e:
        logger.error(f"Error in Weighted Borda Count aggregation: {str(e)}")
        return []