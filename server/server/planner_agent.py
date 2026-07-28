import os
import openai
import time
import json
from collections import deque
from server.logger import logger
from server import config

# Simple rate limiter - max 30 requests per minute
request_times = deque(maxlen=30)

# Define planning prompt directly in the code
PLANNING_PROMPT = """
Based on the user's content preferences, suggest actions to build their feed.
Consider these possible actions:

1. SEARCH: Search for posts, users, or hashtags
2. TIMELINE: Explore user timeline with different algorithms
3. AGGREGATE: Incorporate posts from existing custom feeds
4. EXPLORE_ACCOUNTS: Explore specific accounts or lists

For each suggested action, provide:
- action_type: The type of action (SEARCH, TIMELINE, AGGREGATE, EXPLORE_ACCOUNTS)
- parameters: Specific details for the action
- priority: How important this action is (high, medium, low)
- rationale: Why this action would benefit the user

Always include a TIMELINE action as the first action.

IMPORTANT FORMATTING REQUIREMENTS:
- For SEARCH actions, always include a "query" parameter with a string value (not an array).
- Keep search queries short and focused - use only 1-2 words or a single hashtag per query.
- It's better to create multiple SEARCH actions with focused queries than one with many terms.
- Example good queries: "query": "#AI", "query": "programming tips", "query": "web dev"
- Example bad query: "query": "#AI #programming #webdev #technology #coding" (too many terms)
- For AGGREGATE actions, use a "feeds" parameter with an array of feed URIs selected from the available feeds list.
"""

def rate_limit():
    """Basic rate limiting for API calls"""
    now = time.time()
    if len(request_times) == 30:
        time_diff = now - request_times[0]
        if time_diff < 60:  # Less than a minute since oldest request
            time.sleep(60 - time_diff)  # Wait until a minute has passed
    request_times.append(now)

def create_feed_plan(user_preferences, configured_sources=None, limit=5):
    """
    Creates a feed building plan based on user preferences and configured sources
    Returns: List of actions to build the feed
    """
    try:
        logger.info(f"=== PLANNER: INPUTS ===")
        logger.info(f"Configured sources: {len(configured_sources) if configured_sources else 0}")
        logger.info(f"User preferences: {user_preferences}")
        
        # If we have configured sources, convert them to actions
        if configured_sources:
            actions = convert_sources_to_actions(configured_sources)
            logger.info(f"Converted {len(configured_sources)} sources to {len(actions)} actions")
            
            logger.info(f"=== PLANNER: OUTPUT ===")
            logger.info(f"Created feed plan with {len(actions)} actions from configured sources")
            for i, action in enumerate(actions):
                logger.info(f"Action {i+1}: {action['action_type']} (Priority: {action.get('priority', 'unknown')})")
                logger.info(f"  Parameters: {json.dumps(action.get('parameters', {}))}")
                logger.info(f"  Rationale: {action.get('rationale', 'None provided')}")
            
            return actions
        
        # Fallback to AI-only planning if no sources configured
        logger.info("No configured sources found, falling back to AI-only planning")
        return create_ai_only_plan(user_preferences, limit)
        
    except Exception as e:
        logger.error(f"=== PLANNER: ERROR ===")
        logger.error(f"Error in feed planning: {str(e)}")
        # Return a default plan if there's an error
        default_plan = [
            {
                "action_type": "TIMELINE",
                "parameters": {"algorithm": "reverse-chronological", "limit": 50},
                "priority": "high",
                "rationale": "Fallback to showing recent posts from followed accounts"
            }
        ]
        logger.info(f"Returning default fallback plan")
        return default_plan


def convert_bluesky_url_to_at_uri(url_or_uri):
    """
    Convert Bluesky web URL to AT Protocol URI, or return as-is if already AT URI
    
    Args:
        url_or_uri: Either a Bluesky URL or AT Protocol URI
        
    Returns:
        AT Protocol URI string
    """
    import re
    
    # If already an AT Protocol URI, return as-is
    if url_or_uri.startswith('at://'):
        logger.info(f"Input is already AT Protocol URI: {url_or_uri}")
        return url_or_uri
    
    # Parse Bluesky URL format: https://bsky.app/profile/{handle-or-did}/feed/{feed-name}
    bluesky_pattern = r'https://bsky\.app/profile/([^/]+)/feed/([^/?#]+)'
    match = re.match(bluesky_pattern, url_or_uri)
    
    if not match:
        logger.warning(f"Unrecognized feed URL format, returning as-is: {url_or_uri}")
        return url_or_uri
    
    profile_identifier = match.group(1)
    feed_name = match.group(2)
    
    logger.info(f"Parsed Bluesky URL - profile: {profile_identifier}, feed: {feed_name}")
    
    # If profile_identifier is already a DID, use it directly
    if profile_identifier.startswith('did:'):
        did = profile_identifier
        logger.info(f"Profile identifier is already a DID: {did}")
    else:
        # For handles, resolve to DID using Bluesky API
        logger.info(f"Resolving handle to DID: {profile_identifier}")
        did = resolve_handle_to_did(profile_identifier)
        if not did:
            logger.error(f"Failed to resolve handle {profile_identifier} to DID")
            return url_or_uri
    
    # Construct AT Protocol URI
    at_uri = f"at://{did}/app.bsky.feed.generator/{feed_name}"
    logger.info(f"Converted Bluesky URL to AT URI: {url_or_uri} → {at_uri}")
    
    return at_uri


def resolve_handle_to_did(handle):
    """
    Resolve a Bluesky handle to a DID using the Bluesky API
    
    Args:
        handle: Bluesky handle (e.g., 'alice.bsky.social')
        
    Returns:
        DID string or None if resolution fails
    """
    try:
        from atproto import Client
        
        # Create a client instance for handle resolution
        client = Client()
        
        # Resolve handle to DID
        response = client.com.atproto.identity.resolve_handle(params={'handle': handle})
        did = response.did
        
        logger.info(f"Successfully resolved handle {handle} to DID: {did}")
        return did
        
    except Exception as e:
        logger.error(f"Error resolving handle {handle} to DID: {str(e)}")
        return None


def convert_sources_to_actions(configured_sources):
    """Convert configured sources into executable actions"""
    actions = []
    
    for source in configured_sources:
        source_type = source['type']
        config = source['config']
        label = source['label']
        
        if source_type == 'following':
            actions.append({
                "action_type": "TIMELINE",
                "parameters": {"algorithm": "reverse-chronological", "limit": 100},
                "priority": "high",
                "rationale": f"Posts from accounts you follow ({label})"
            })
        
        elif source_type == 'feed':
            # Feed URIs are stored in config - handle both URL formats
            feed_input = config.get('feedUri') or config.get('url') or config.get('value')
            if feed_input:
                # Convert Bluesky URL to AT Protocol URI if needed
                feed_uri = convert_bluesky_url_to_at_uri(feed_input)
                actions.append({
                    "action_type": "AGGREGATE",
                    "parameters": {"feeds": [feed_uri]},
                    "priority": "high",
                    "rationale": f"Posts from feed: {label}"
                })
        
        elif source_type == 'accounts':
            # Account handles can be in 'handles' or 'accounts' field
            handles = config.get('handles') or config.get('accounts', [])
            if handles:
                # Clean up handles (remove invisible characters and @ symbols)
                clean_handles = []
                for handle in handles:
                    # Remove invisible characters and @ symbols
                    clean_handle = handle.replace('\u202c', '').replace('@', '').strip()
                    if clean_handle:
                        clean_handles.append(clean_handle)
                
                if clean_handles:
                    actions.append({
                        "action_type": "EXPLORE_ACCOUNTS",
                        "parameters": {"handles": clean_handles, "limit_per_account": 100},
                        "priority": "high",
                        "rationale": f"Posts from configured accounts: {', '.join(clean_handles[:3])}{'...' if len(clean_handles) > 3 else ''}"
                    })
        
        elif source_type == 'search':
            # Search queries can be in 'queries' array or 'value' string
            queries = config.get('queries', [])
            if not queries and config.get('value'):
                # Single search query in 'value' field
                queries = [config.get('value')]
            
            for query in queries:
                if query.strip():  # Only add non-empty queries
                    actions.append({
                        "action_type": "SEARCH",
                        "parameters": {"query": query.strip()},
                        "priority": "high",
                        "rationale": f"Posts matching search: {query.strip()}"
                    })
        
        elif source_type == 'hashtags':
            # Handle hashtag sources
            hashtags = config.get('hashtags', [])
            for hashtag in hashtags:
                if hashtag.strip():
                    # Ensure hashtag starts with #
                    hashtag_query = hashtag.strip() if hashtag.startswith('#') else f"#{hashtag.strip()}"
                    actions.append({
                        "action_type": "SEARCH",
                        "parameters": {"query": hashtag_query},
                        "priority": "high",
                        "rationale": f"Posts with hashtag: {hashtag_query}"
                    })
        
        elif source_type == 'starter-pack' or source_type == 'starter_packs':
            # Handle starter pack sources - get posts from starter pack members
            pack_url = config.get('url', '') or config.get('starter_pack_uri', '')
            pack_name = config.get('name', 'Starter Pack')
            if pack_url:
                # Convert Bluesky URL to AT Protocol URI if needed
                starter_pack_uri = convert_bluesky_url_to_at_uri(pack_url)
                actions.append({
                    "action_type": "EXPLORE_STARTER_PACK_FEED",
                    "parameters": {"starter_pack_uri": starter_pack_uri, "limit": 100},
                    "priority": "high",
                    "rationale": f"Posts from starter pack members: {pack_name}"
                })
        
        elif source_type == 'lists':
            # Handle list sources - get posts from list members
            list_url = config.get('url', '') or config.get('list_uri', '')
            list_name = config.get('name', 'List')
            if list_url:
                # Convert Bluesky list URL to AT Protocol URI if needed
                from server.explorer_agent import convert_list_url_to_at_uri
                list_uri = convert_list_url_to_at_uri(list_url)
                actions.append({
                    "action_type": "EXPLORE_LIST_FEED",
                    "parameters": {"list_uri": list_uri, "limit": 100},
                    "priority": "high",
                    "rationale": f"Posts from list members: {list_name}"
                })
    
    return actions


def create_ai_enhancement_actions(user_preferences, limit=2):
    """Create AI-driven enhancement actions based on user preferences"""
    try:
        # Apply rate limiting
        rate_limit()
        
        # Format user preferences for AI
        must_have = user_preferences.get('mustHaveContent', '')
        excluded = user_preferences.get('excludedContent', '')
        
        # Create enhancement context (no hardcoded feeds - use database content)
        context = f"""
USER PREFERENCES:
- Must-have content: {must_have if must_have else 'None specified'}
- Excluded content: {excluded if excluded else 'None specified'}

The user has already configured their main content sources. Please suggest up to {limit} ADDITIONAL discovery actions that would complement their existing sources:
- SEARCH actions for trending topics related to their interests
- AGGREGATE actions for relevant curated feeds that match their preferences
- Focus on discovery and serendipity, not duplicating their configured sources

IMPORTANT: Keep search queries focused - just 1-2 words or a single hashtag per query.
"""
        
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
        
        # Call OpenAI for enhancement suggestions
        response = client.chat.completions.create(
            model=config.MODEL_NAME,
            messages=[
                {"role": "system", "content": f"You are a feed enhancement assistant. {PLANNING_PROMPT} Respond in JSON format with an array of discovery actions."},
                {"role": "user", "content": context}
            ],
            temperature=0.8,  # Higher temperature for more creative discovery
            response_format={"type": "json_object"}
        )
        
        # Parse response
        result = response.choices[0].message.content.strip()
        plan_data = json.loads(result)
        actions = plan_data.get('actions', [])
        
        # Mark these as AI enhancement actions
        for action in actions:
            action['rationale'] = f"AI Discovery: {action.get('rationale', '')}"
            action['priority'] = 'medium'  # Lower priority than user sources
        
        return actions[:limit]
        
    except Exception as e:
        logger.error(f"Error creating AI enhancement actions: {str(e)}")
        return []


def create_ai_only_plan(user_preferences, limit=5):
    """Create AI-only plan (original behavior) when no sources are configured"""
    # Apply rate limiting
    rate_limit()
    
    # Format user preferences
    must_have = user_preferences.get('mustHaveContent', '')
    excluded = user_preferences.get('excludedContent', '')

    logger.info(f"Must-have content: {must_have}")
    logger.info(f"Excluded content: {excluded}")
    
    # Create the context string (no hardcoded feeds - focus on search and account discovery)
    context = f"""
USER PREFERENCES:
- Must-have content: {must_have if must_have else 'None specified'}
- Excluded content: {excluded if excluded else 'None specified'}

Please suggest up to {limit} actions to build a feed for this user.
Focus on SEARCH actions since we rely on database content for feeds.

IMPORTANT: 
- For any SEARCH actions, use a "query" parameter with a single string value.
- Keep each search query focused - just 1-2 words or a single hashtag per query.
- Instead of one search with multiple terms, create separate search actions.
- Examples: "query": "#AI", "query": "programming", "query": "web development"
"""
    
    logger.info(f"=== PLANNER: PROMPT ===")
    logger.info(f"{PLANNING_PROMPT}\n{context}")
    
    # Initialize OpenAI client (Azure or standard)
    if getattr(config, 'USE_AZURE', False):
        client = openai.AzureOpenAI(
            api_key=config.AZURE_OPENAI_KEY,
            api_version=config.OPENAI_API_VERSION,
            azure_endpoint=config.AZURE_OPENAI_ENDPOINT
        )
    else:
        client = openai.OpenAI(
            api_key=config.OPENAI_API_KEY,
            base_url=(config.OPENAI_BASE_URL or None)
        )
    
    # Call OpenAI
    response = client.chat.completions.create(
        model=config.MODEL_NAME,
        messages=[
            {"role": "system", "content": f"You are a feed planning assistant. {PLANNING_PROMPT} Respond in JSON format with an array of actions."},
            {"role": "user", "content": context}
        ],
        temperature=0.7,
        response_format={"type": "json_object"}
    )
    
    # Extract and parse the response
    result = response.choices[0].message.content.strip()
    logger.info(f"=== PLANNER: RAW RESPONSE ===")
    logger.info(f"{result}")
    
    # Parse JSON response
    plan_data = json.loads(result)
    actions = plan_data.get('actions', [])
    
    # Fix any actions that don't have the expected format
    fixed_actions = []
    for action in actions:
        if action.get('action_type') == 'SEARCH':
            parameters = action.get('parameters', {})
            
            # Check if the action has hashtags but no query
            if 'hashtags' in parameters and 'query' not in parameters:
                hashtags = parameters.get('hashtags', [])
                if isinstance(hashtags, list):
                    # Instead of joining all hashtags, create multiple search actions
                    for hashtag in hashtags[:3]:  # Limit to first 3 hashtags
                        # Create a new action for this hashtag
                        new_action = action.copy()
                        new_action['parameters'] = {'query': hashtag}
                        fixed_actions.append(new_action)
                    # Skip adding the original action
                    continue
                else:
                    # Single hashtag, use it directly
                    parameters['query'] = str(hashtags)
                
                # Remove the hashtags field to avoid confusion
                parameters.pop('hashtags', None)
                action['parameters'] = parameters
            
            # Ensure there's a query parameter
            elif 'query' not in parameters:
                # If no search parameters at all, create a default query from must-have content
                words = must_have.split()[:2] if must_have else ["trending"]
                parameters['query'] = " ".join(words)
                action['parameters'] = parameters
            
            # Check if query has too many words/hashtags
            elif 'query' in parameters:
                query = parameters['query']
                
                # Count hashtags and words
                hashtag_count = query.count('#')
                word_count = len(query.split())
                
                if hashtag_count > 1 or word_count > 2:
                    # Split into multiple search actions
                    if hashtag_count > 1:
                        # Extract hashtags
                        terms = [term for term in query.split() if term.startswith('#')]
                    else:
                        # Split normal text query
                        terms = query.split()[:3]  # Limit to first 3 words
                        
                    for term in terms:
                        new_action = action.copy()
                        new_action['parameters'] = {'query': term}
                        fixed_actions.append(new_action)
                    # Skip adding the original action
                    continue
        
        # Add the action to fixed actions
        fixed_actions.append(action)
    
    # Log the plan
    logger.info(f"=== PLANNER: OUTPUT ===")
    logger.info(f"Created feed plan with {len(fixed_actions)} actions")
    for i, action in enumerate(fixed_actions):
        logger.info(f"Action {i+1}: {action['action_type']} (Priority: {action.get('priority', 'unknown')})")
        logger.info(f"  Parameters: {json.dumps(action.get('parameters', {}))}")
        logger.info(f"  Rationale: {action.get('rationale', 'None provided')}")
    
    return fixed_actions 

def generate_search_terms_from_preferences(user_preferences, prioritize_first=False):
    """
    Stage 1: Ask LLM to generate intelligent search terms based on user preferences
    """
    try:
        import openai
        import os
        
        logger.info(f"=== SEARCH TERM GENERATION FROM PREFERENCES: START ===")
        
        # Format user preferences for AI
        preferences = user_preferences.get('preferences', [])
        exclusions = user_preferences.get('exclusions', [])
        
        logger.info(f"Input preferences count: {len(preferences)}")
        logger.info(f"Input exclusions count: {len(exclusions)}")
        
        # Format preferences for the prompt
        preferences_text = []
        for i, pref in enumerate(preferences):
            content = pref.get('content', '')
            importance = pref.get('importance', 'want')
            if content:
                importance_label = "STRONGLY WANT" if importance == "strongly_want" else "WANT"
                preferences_text.append(f"- {content} [{importance_label}]")
                logger.info(f"Preference {i+1}: {content} [{importance_label}]")
        
        # Format exclusions
        exclusions_text = []
        for i, excl in enumerate(exclusions):
            content = excl.get('content', '')
            importance = excl.get('importance', 'dont_want')
            if content:
                importance_label = "NEVER" if importance == "strongly_dont_want" else "AVOID"
                exclusions_text.append(f"- {content} [{importance_label}]")
                logger.info(f"Exclusion {i+1}: {content} [{importance_label}]")
        
        priority_instruction = ""
        if prioritize_first and preferences_text:
            logger.info(f"🔥 AI EXCLUSIVE FOCUS MODE ACTIVE")
            logger.info(f"   ONLY focusing on these newly added preferences: {len(preferences_text)} total")
            logger.info(f"   Instructing AI to generate ALL search terms from these preferences only")
            priority_instruction = f"""
CRITICAL: EXCLUSIVE FOCUS MODE - These are newly added preferences that should receive 100% focus:
- Generate ALL search terms from the preferences listed below
- The user just added these new interests and wants suggestions ONLY for these topics
- Ignore any broader discovery - focus completely on the specific preferences provided
- This is not about weighting or mixing - this is about exclusive focus on new interests
"""
        else:
            logger.info(f"📝 AI STANDARD MODE - no preference prioritization")

        context = f"""
USER CONTENT PREFERENCES:
{chr(10).join(preferences_text) if preferences_text else "No specific preferences provided"}

USER CONTENT TO AVOID:
{chr(10).join(exclusions_text) if exclusions_text else "No specific exclusions"}

{priority_instruction}

Based on these preferences, generate 5-8 SHORT SINGLE-WORD search terms that would help find relevant feeds, starter packs, and lists in a content discovery database.

CRITICAL: Always start with the most OBVIOUS, BASIC terms from their preferences:
- If they mention "dogs and cats" → include "dogs", "cats", "pets"
- If they mention "machine learning" → include "machine", "learning", "ai", "ml"
- If they mention "Love Island US" → include "love", "island", "reality"
- If they mention "cooking" → include "cooking", "recipes", "food"

Then add 2-3 related terms for broader discovery.

Return a JSON object with:
- "search_terms": array of 5-8 single words starting with the most obvious terms
- "reasoning": brief explanation of why these terms were chosen

Example for "I want posts about cute dogs and cats":
{{
  "search_terms": ["dogs", "cats", "pets", "animals", "cute", "adorable"],
  "reasoning": "Start with obvious terms dogs/cats/pets, then add related animal and emotion terms"
}}

IMPORTANT: 
- ALWAYS include the most obvious, basic words from their preferences FIRST
- Don't overcomplicate - use simple, direct terms
- Use only single words for better database matching
"""
        
        logger.info(f"=== AI PROMPT CONTEXT ===")
        logger.info(f"Preferences text: {preferences_text}")
        logger.info(f"Exclusions text: {exclusions_text}")
        logger.info(f"Sending request to AI for search term generation...")
        
        # Initialize OpenAI client (Azure or standard)
        if getattr(config, 'USE_AZURE', False):
            client = openai.AzureOpenAI(
                api_key=config.AZURE_OPENAI_KEY,
                api_version=config.OPENAI_API_VERSION,
                azure_endpoint=config.AZURE_OPENAI_ENDPOINT
            )
        else:
            client = openai.OpenAI(
                api_key=config.OPENAI_API_KEY,
                base_url=(config.OPENAI_BASE_URL or None)
            )
            
        response = client.chat.completions.create(
            model=config.MODEL_NAME,
            messages=[
                {"role": "system", "content": "You are a search term generator for content discovery. Always start with the most obvious, basic words from user preferences, then add related terms. Don't overcomplicate."},
                {"role": "user", "content": context}
            ],
            temperature=0.3,
            response_format={"type": "json_object"}
        )
        
        result = response.choices[0].message.content.strip()
        logger.info(f"AI response: {result}")
        
        search_data = json.loads(result)
        search_terms = search_data.get('search_terms', [])
        reasoning = search_data.get('reasoning', 'No reasoning provided')
        
        logger.info(f"=== SEARCH TERM GENERATION FROM PREFERENCES: SUCCESS ===")
        logger.info(f"🤖 AI Generated {len(search_terms)} search terms: {search_terms}")
        logger.info(f"🧠 AI Reasoning: {reasoning}")
        
        # Analyze if prioritization worked (if we were in prioritize mode)
        if prioritize_first and preferences_text:
            first_pref = preferences_text[0] if preferences_text else ""
            logger.info(f"🔍 PRIORITIZATION ANALYSIS:")
            logger.info(f"   Target preference: {first_pref}")
            
            # Check if reasoning mentions focusing on the first preference
            if any(word in reasoning.lower() for word in ['first', 'focus', 'priorit', 'new', 'weight']):
                logger.info(f"   ✅ AI reasoning indicates prioritization is active")
            else:
                logger.info(f"   ⚠️  AI reasoning doesn't clearly indicate prioritization")
                
            # Analyze if ALL search terms relate to priority preferences (exclusive focus)
            all_pref_words = set()
            for pref_text in preferences_text:
                words = set(word.lower().strip('.,!?()[]{}') for word in pref_text.split() if len(word) > 2)
                all_pref_words.update(words)
            
            matching_terms = [term for term in search_terms if any(pref_word in term.lower() for pref_word in all_pref_words)]
            non_matching_terms = [term for term in search_terms if not any(pref_word in term.lower() for pref_word in all_pref_words)]
            
            exclusive_focus_ratio = len(matching_terms) / len(search_terms) * 100 if search_terms else 0
            logger.info(f"   🎯 Search terms matching priority preferences: {matching_terms}")
            logger.info(f"   🚫 Search terms NOT matching (should be empty for exclusive focus): {non_matching_terms}")
            logger.info(f"   📊 EXCLUSIVE FOCUS SUCCESS: {len(matching_terms)}/{len(search_terms)} = {exclusive_focus_ratio:.1f}%")
            
            if exclusive_focus_ratio >= 80:
                logger.info(f"   ✅ EXCELLENT exclusive focus achieved")
            elif exclusive_focus_ratio >= 60:
                logger.info(f"   👍 GOOD exclusive focus achieved") 
            else:
                logger.info(f"   ⚠️  POOR exclusive focus - too many unrelated terms generated")
        
        final_terms = search_terms[:8]  # Limit to 8 terms max
        logger.info(f"✂️ Final search terms (limited to 8): {final_terms}")
        
        return final_terms
            
    except Exception as e:
        logger.error(f"=== SEARCH TERM GENERATION FROM PREFERENCES: ERROR ===")
        logger.error(f"Error generating search terms: {str(e)}")
        logger.info(f"Falling back to simple word extraction...")
        
        # Simple fallback: extract obvious words from preferences
        fallback_terms = []
        preferences = user_preferences.get('preferences', [])
        logger.info(f"Processing {len(preferences)} preferences for fallback terms...")
        
        for i, pref in enumerate(preferences):
            content = pref.get('content', '').lower()
            logger.info(f"Fallback processing preference {i+1}: {content}")
            
            # Extract simple keywords (basic approach)
            words = [word.strip('.,!?()[]{}') for word in content.split() 
                    if len(word) > 2 and word.isalpha()]
            
            # Take first 3 words from each preference
            pref_words = words[:3]
            fallback_terms.extend(pref_words)
            logger.info(f"Extracted words from preference {i+1}: {pref_words}")
        
        # Remove duplicates and return
        unique_terms = list(dict.fromkeys(fallback_terms))[:5]
        logger.info(f"=== SEARCH TERM GENERATION FROM PREFERENCES: FALLBACK SUCCESS ===")
        logger.info(f"Fallback search terms: {unique_terms}")
        logger.info(f"Total fallback terms: {len(unique_terms)}")
        
        return unique_terms


def query_real_content_from_database(search_terms, limit_per_term=10):
    """
    Stage 2: Query database for real feeds, starter packs, and lists
    """
    try:
        from scrape_blueskydirectory import DiscoveredContent
        
        logger.info(f"=== QUERY REAL CONTENT FROM DATABASE: START ===")
        logger.info(f"Search terms: {search_terms}")
        logger.info(f"Limit per term: {limit_per_term}")
        
        all_results = {
            'feeds': [],
            'starter_packs': [],
            'lists': []
        }
        
        # Search for each term
        for i, term in enumerate(search_terms):
            logger.info(f"=== SEARCHING FOR TERM {i+1}/{len(search_terms)}: '{term}' ===")
            
            try:
                # Search for feeds
                feeds = DiscoveredContent.select().where(
                    (DiscoveredContent.content_type == 'feed') &
                    ((DiscoveredContent.name.contains(term)) |
                     (DiscoveredContent.description.contains(term)))
                ).limit(limit_per_term)
                
                feeds_count = feeds.count()
                logger.info(f"Found {feeds_count} feeds for term '{term}'")
                
                for feed in feeds:
                    all_results['feeds'].append({
                        'name': feed.name,
                        'description': feed.description or '',
                        'bsky_url': feed.bsky_url,
                        'search_term': term
                    })
                
                # Search for starter packs
                starter_packs = DiscoveredContent.select().where(
                    (DiscoveredContent.content_type == 'starter_pack') &
                    ((DiscoveredContent.name.contains(term)) |
                     (DiscoveredContent.description.contains(term)))
                ).limit(limit_per_term)
                
                starter_packs_count = starter_packs.count()
                logger.info(f"Found {starter_packs_count} starter packs for term '{term}'")
                
                for pack in starter_packs:
                    all_results['starter_packs'].append({
                        'name': pack.name,
                        'description': pack.description or '',
                        'bsky_url': pack.bsky_url,
                        'uses_count': getattr(pack, 'uses_count', None),
                        'size': getattr(pack, 'size', None),
                        'search_term': term
                    })
                
                # Search for lists
                lists = DiscoveredContent.select().where(
                    (DiscoveredContent.content_type == 'list') &
                    ((DiscoveredContent.name.contains(term)) |
                     (DiscoveredContent.description.contains(term)))
                ).limit(limit_per_term)
                
                lists_count = lists.count()
                logger.info(f"Found {lists_count} lists for term '{term}'")
                
                for list_item in lists:
                    all_results['lists'].append({
                        'name': list_item.name,
                        'description': list_item.description or '',
                        'bsky_url': list_item.bsky_url,
                        'search_term': term
                    })
                
                logger.info(f"Term '{term}' totals: {feeds_count} feeds, {starter_packs_count} starter packs, {lists_count} lists")
                    
            except Exception as e:
                logger.warning(f"Error searching for term '{term}': {str(e)}")
                continue
        
        logger.info(f"=== SEARCH RESULTS BEFORE DEDUPLICATION ===")
        logger.info(f"Total feeds found: {len(all_results['feeds'])}")
        logger.info(f"Total starter packs found: {len(all_results['starter_packs'])}")
        logger.info(f"Total lists found: {len(all_results['lists'])}")
        
        # Remove duplicates based on bsky_url
        for content_type in all_results:
            seen_urls = set()
            unique_results = []
            for item in all_results[content_type]:
                if item['bsky_url'] not in seen_urls:
                    seen_urls.add(item['bsky_url'])
                    unique_results.append(item)
            all_results[content_type] = unique_results
        
        logger.info(f"=== SEARCH RESULTS AFTER DEDUPLICATION ===")
        logger.info(f"Unique feeds: {len(all_results['feeds'])}")
        logger.info(f"Unique starter packs: {len(all_results['starter_packs'])}")
        logger.info(f"Unique lists: {len(all_results['lists'])}")
        
        # Log sample results for debugging
        if all_results['feeds']:
            logger.info(f"Sample feeds: {[f['name'] for f in all_results['feeds'][:5]]}")
        if all_results['starter_packs']:
            logger.info(f"Sample starter packs: {[p['name'] for p in all_results['starter_packs'][:5]]}")
        if all_results['lists']:
            logger.info(f"Sample lists: {[l['name'] for l in all_results['lists'][:5]]}")
        
        # Check if we have enough content, if not, do broader search
        current_total = len(all_results['feeds']) + len(all_results['starter_packs']) + len(all_results['lists'])
        
        if current_total < 5:
            logger.info(f"=== INSUFFICIENT RESULTS ({current_total} < 5), DOING BROADER SEARCH ===")
            
            # Try broader search terms (prefixes/suffixes)
            broader_terms = []
            for term in search_terms:
                if len(term) > 4:
                    broader_terms.append(term[:4])  # Use first 4 characters
                if len(term) > 3:
                    broader_terms.append(term[:3])  # Use first 3 characters
            
            # Remove duplicates
            broader_terms = list(set(broader_terms))
            logger.info(f"Trying broader search terms: {broader_terms}")
            
            for term in broader_terms:
                if current_total >= 10:
                    break
                    
                logger.info(f"Broader search for term: '{term}'")
                
                try:
                    # Search for feeds with broader terms
                    feeds = DiscoveredContent.select().where(
                        (DiscoveredContent.content_type == 'feed') &
                        ((DiscoveredContent.name.contains(term)) |
                         (DiscoveredContent.description.contains(term)))
                    ).limit(5)
                    
                    for feed in feeds:
                        if feed.bsky_url not in [f['bsky_url'] for f in all_results['feeds']]:
                            all_results['feeds'].append({
                                'name': feed.name,
                                'description': feed.description or '',
                                'bsky_url': feed.bsky_url,
                                'search_term': f"{term} (broader)"
                            })
                    
                    # Search for starter packs with broader terms
                    starter_packs = DiscoveredContent.select().where(
                        (DiscoveredContent.content_type == 'starter_pack') &
                        ((DiscoveredContent.name.contains(term)) |
                         (DiscoveredContent.description.contains(term)))
                    ).limit(5)
                    
                    for pack in starter_packs:
                        if pack.bsky_url not in [p['bsky_url'] for p in all_results['starter_packs']]:
                            all_results['starter_packs'].append({
                                'name': pack.name,
                                'description': pack.description or '',
                                'bsky_url': pack.bsky_url,
                                'uses_count': getattr(pack, 'uses_count', None),
                                'size': getattr(pack, 'size', None),
                                'search_term': f"{term} (broader)"
                            })
                    
                    # Search for lists with broader terms
                    lists = DiscoveredContent.select().where(
                        (DiscoveredContent.content_type == 'list') &
                        ((DiscoveredContent.name.contains(term)) |
                         (DiscoveredContent.description.contains(term)))
                    ).limit(5)
                    
                    for list_item in lists:
                        if list_item.bsky_url not in [l['bsky_url'] for l in all_results['lists']]:
                            all_results['lists'].append({
                                'name': list_item.name,
                                'description': list_item.description or '',
                                'bsky_url': list_item.bsky_url,
                                'search_term': f"{term} (broader)"
                            })
                            
                    # Stop if we found enough content
                    current_total = len(all_results['feeds']) + len(all_results['starter_packs']) + len(all_results['lists'])
                    if current_total >= 10:
                        break
                        
                except Exception as e:
                    logger.warning(f"Error in broader search for term '{term}': {str(e)}")
                    continue
            
            logger.info(f"=== BROADER SEARCH COMPLETE ===")
            logger.info(f"Final totals: {len(all_results['feeds'])} feeds, {len(all_results['starter_packs'])} starter packs, {len(all_results['lists'])} lists")
        
        logger.info(f"=== QUERY REAL CONTENT FROM DATABASE: COMPLETE ===")
        logger.info(f"Returning {current_total} total database items")
        
        return all_results
        
    except Exception as e:
        logger.error(f"=== QUERY REAL CONTENT FROM DATABASE: ERROR ===")
        logger.error(f"Error querying database: {str(e)}")
        return {
            'feeds': [],
            'starter_packs': [],
            'lists': []
        }


def curate_content_with_llm(real_content, user_preferences, description="", limit=5):
    """
    Stage 3: Ask LLM to intelligently curate from real database results
    """
    try:
        import openai
        import os
        
        # Format user preferences
        preferences = user_preferences.get('preferences', [])
        exclusions = user_preferences.get('exclusions', [])
        
        preferences_text = []
        for pref in preferences:
            content = pref.get('content', '')
            importance = pref.get('importance', 'want')
            if content:
                importance_label = "STRONGLY WANT" if importance == "strongly_want" else "WANT"
                preferences_text.append(f"- {content} [{importance_label}]")
        
        exclusions_text = []
        for excl in exclusions:
            content = excl.get('content', '')
            importance = excl.get('importance', 'dont_want')
            if content:
                importance_label = "NEVER" if importance == "strongly_dont_want" else "AVOID"
                exclusions_text.append(f"- {content} [{importance_label}]")
        
        # Format the real content found in database
        feeds_list = []
        for i, feed in enumerate(real_content['feeds'][:20]):  # Limit to prevent token overflow
            feeds_list.append(f"{i+1}. {feed['name']} - {feed['description'][:100]}...")
        
        starter_packs_list = []
        for i, pack in enumerate(real_content['starter_packs'][:20]):
            uses_info = f" (Uses: {pack['uses_count']})" if pack.get('uses_count') else ""
            starter_packs_list.append(f"{i+1}. {pack['name']}{uses_info} - {pack['description'][:100]}...")
        
        lists_list = []
        for i, list_item in enumerate(real_content['lists'][:20]):
            lists_list.append(f"{i+1}. {list_item['name']} - {list_item['description'][:100]}...")
        
        context = f"""
USER ORIGINAL DESCRIPTION:
"{description}"

USER CONTENT PREFERENCES:
{chr(10).join(preferences_text) if preferences_text else "No specific preferences provided"}

USER CONTENT TO AVOID:
{chr(10).join(exclusions_text) if exclusions_text else "No specific exclusions"}

AVAILABLE REAL FEEDS FROM DATABASE:
{chr(10).join(feeds_list) if feeds_list else "No feeds found"}

AVAILABLE REAL STARTER PACKS FROM DATABASE:
{chr(10).join(starter_packs_list) if starter_packs_list else "No starter packs found"}

AVAILABLE REAL LISTS FROM DATABASE:
{chr(10).join(lists_list) if lists_list else "No lists found"}

CRITICAL CURATION GUIDELINES:

1. BUILT-IN vs EXTERNAL SOURCES:
   - If user mentions "people I follow", "my following", "accounts I follow" → they want the built-in "following" source, NOT external lists of people to follow
   - If user mentions "my timeline", "my feed" → they want built-in timeline functionality, NOT external feeds
   - Only suggest external feeds/lists/starter-packs when user is seeking NEW content discovery, not referring to existing functionality

2. AVOID MISMATCHED SUGGESTIONS:
   - DO NOT suggest "People to Follow", "Accounts to Follow", "Users to Follow" lists when user wants their existing following
   - DO NOT suggest "Timeline" or "Feed" content when user wants built-in timeline functionality
   - DO NOT suggest lists that are about finding new accounts when user is referring to their current follows

3. SEMANTIC UNDERSTANDING:
   - "Only posts from people I follow" = wants built-in following source (suggest NOTHING)
   - "Posts from the accounts I follow" = wants built-in following source (suggest NOTHING)
   - "Accounts I follow but focus on professional content" = wants built-in following source with filtering (suggest NOTHING)
   - "Find new people to follow in tech" = wants starter packs or follow lists (suggest relevant ones)
   - "Posts about dogs" = wants content feeds about dogs (suggest relevant feeds)

Please select up to {limit} items from the above real content that would best match the user's preferences while avoiding their exclusions.

For each selected item, provide:
- content_type: "feed", "starter-pack", or "list"
- item_number: The number from the list above (e.g., 1, 2, 3...)
- rationale: Why this specific item matches their preferences and would be valuable
- priority: "high", "medium", or "low"

Focus on:
1. Direct relevance to their stated preferences (not just keyword matching)
2. High quality and reputable sources
3. Diversity across different aspects of their interests
4. Avoiding anything that conflicts with their exclusions
5. NEVER suggesting external "follow" lists when user wants built-in following functionality

If the user's original description is primarily about using built-in functionality (like "people I follow", "accounts I follow", "posts from the accounts I follow", or "my timeline"), return an empty selections array as they don't need external content discovery.

Return a JSON object with:
- "selections": array of selected items with the above fields (can be empty if user wants built-in functionality)
"""
        
        # Initialize OpenAI client (Azure or standard)
        if getattr(config, 'USE_AZURE', False):
            client = openai.AzureOpenAI(
                api_key=config.AZURE_OPENAI_KEY,
                api_version=config.OPENAI_API_VERSION,
                azure_endpoint=config.AZURE_OPENAI_ENDPOINT
            )
        else:
            client = openai.OpenAI(
                api_key=config.OPENAI_API_KEY,
                base_url=(config.OPENAI_BASE_URL or None)
            )
        
        response = client.chat.completions.create(
            model=config.MODEL_NAME,
            messages=[
                {"role": "system", "content": "You are an intelligent content curator. Select the most relevant feeds, starter packs, and lists from real database results to match user preferences. CRITICAL: Distinguish between requests for built-in functionality (like 'people I follow' = built-in following source) vs requests for external content discovery (like 'find new people to follow' = suggest starter packs). Never suggest external 'follow' lists when users want their existing following."},
                {"role": "user", "content": context}
            ],
            temperature=0.3,
            response_format={"type": "json_object"}
        )
        
        result = response.choices[0].message.content.strip()
        curation_data = json.loads(result)
        selections = curation_data.get('selections', [])
        
        # Convert selections back to full content objects
        curated_suggestions = []
        content_arrays = {
            'feed': real_content['feeds'],
            'starter-pack': real_content['starter_packs'], 
            'list': real_content['lists']
        }
        
        for selection in selections:
            content_type = selection.get('content_type')
            item_number = selection.get('item_number', 1)
            rationale = selection.get('rationale', '')
            priority = selection.get('priority', 'medium')
            
            # Get the actual content item (item_number is 1-indexed)
            if content_type in content_arrays and 1 <= item_number <= len(content_arrays[content_type]):
                content_item = content_arrays[content_type][item_number - 1]
                
                # Format as source suggestion
                if content_type == 'feed':
                    suggestion = {
                        'type': 'feed',
                        'label': content_item['name'],
                        'config': {'type': 'feed', 'feedUri': content_item['bsky_url'], 'name': content_item['name'], 'description': content_item.get('description', '')},
                        'rationale': rationale,
                        'priority': priority
                    }
                elif content_type == 'starter-pack':
                    suggestion = {
                        'type': 'starter-pack',
                        'label': content_item['name'],
                        'config': {'type': 'starter-pack', 'url': content_item['bsky_url'], 'name': content_item['name'], 'description': content_item.get('description', '')},
                        'rationale': rationale,
                        'priority': priority
                    }
                elif content_type == 'list':
                    suggestion = {
                        'type': 'lists',
                        'label': content_item['name'],
                        'config': {'type': 'lists', 'url': content_item['bsky_url'], 'name': content_item['name'], 'description': content_item.get('description', '')},
                        'rationale': rationale,
                        'priority': priority
                    }
                
                curated_suggestions.append(suggestion)
        
        logger.info(f"=== LLM CURATION RESULTS ===")
        logger.info(f"Curated {len(curated_suggestions)} suggestions from {len(feeds_list) + len(starter_packs_list) + len(lists_list)} database results")
        for i, suggestion in enumerate(curated_suggestions):
            logger.info(f"Selection {i+1}: {suggestion['type']} - {suggestion['label']}")
            logger.info(f"  Rationale: {suggestion['rationale']}")
        
        return curated_suggestions
        
    except Exception as e:
        logger.error(f"Error in LLM curation: {str(e)}")
        return []


def create_source_suggestions(user_preferences, existing_sources=None, limit=5, description="", priority_preferences=None):
    """
    Create intelligent source suggestions using two-stage LLM approach:
    1. Generate search terms from user preferences
    2. Query database for real content
    3. LLM curates from real results
    
    Args:
        user_preferences: Dict containing 'preferences' and 'exclusions' lists
        existing_sources: List of existing source configurations
        limit: Maximum number of suggestions to return
        description: Optional description context
        priority_preferences: List of newly added/modified preferences to prioritize
    Returns: 
        List of suggested sources with rationale
    """
    try:
        # Apply rate limiting
        rate_limit()
        
        logger.info(f"=== INTELLIGENT SOURCE SUGGESTIONS: START ===")
        logger.info(f"User preferences: {len(user_preferences.get('preferences', []))}")
        logger.info(f"User exclusions: {len(user_preferences.get('exclusions', []))}")
        logger.info(f"Priority preferences: {len(priority_preferences) if priority_preferences else 0}")
        logger.info(f"Existing sources: {len(existing_sources) if existing_sources else 0}")
        
        # STAGE 1: Generate intelligent search terms prioritizing new preferences
        logger.info("Stage 1: Generating search terms from preferences...")
        if priority_preferences:
            # Create EXCLUSIVE focus on priority preferences only - ignore existing preferences
            logger.info(f"🎯 EXCLUSIVE FOCUS ON {len(priority_preferences)} newly added preferences:")
            for i, pref in enumerate(priority_preferences):
                logger.info(f"   Priority {i+1}: '{pref.get('content', 'N/A')}' [{pref.get('importance', 'N/A')}]")
            
            existing_prefs = [p for p in user_preferences.get('preferences', []) if p not in priority_preferences]
            logger.info(f"🚫 Completely IGNORING {len(existing_prefs)} existing preferences for this suggestion round:")
            for i, pref in enumerate(existing_prefs[:3]):  # Show first 3 to avoid log spam
                logger.info(f"   Ignored {i+1}: '{pref.get('content', 'N/A')}' [{pref.get('importance', 'N/A')}]")
            if len(existing_prefs) > 3:
                logger.info(f"   ... and {len(existing_prefs) - 3} more existing preferences (all ignored)")
            
            # Use ONLY priority preferences - completely exclude existing ones
            focused_preferences = {
                'preferences': priority_preferences,  # ONLY priority preferences
                'exclusions': user_preferences.get('exclusions', [])  # Still respect exclusions
            }
            logger.info(f"🔥 Generating search terms with EXCLUSIVE PRIORITY FOCUS enabled")
            search_terms = generate_search_terms_from_preferences(focused_preferences, prioritize_first=True)  # Use prioritize_first=True to trigger exclusive focus instruction
        else:
            logger.info(f"📝 No priority preferences - using standard preference processing")
            search_terms = generate_search_terms_from_preferences(user_preferences)
        
        # Log the generated search terms and their focus
        logger.info(f"🔤 Generated {len(search_terms)} search terms: {search_terms}")
        if priority_preferences:
            logger.info(f"🎯 Search terms should be EXCLUSIVELY focused on: {[p.get('content', '') for p in priority_preferences]}")
            logger.info(f"🚫 NO terms should come from existing preferences - 100% exclusive focus expected")
        
        if not search_terms:
            logger.warning("No search terms generated, falling back to basic suggestions")
            # Fallback to simple suggestions if search term generation fails
            return create_basic_source_suggestions(user_preferences, existing_sources, limit)
        
        # STAGE 2: Query database for real content using search terms
        logger.info("Stage 2: Querying database for real content...")
        real_content = query_real_content_from_database(search_terms, limit_per_term=8)
        
        # STAGE 3: LLM curates from real database results
        logger.info("Stage 3: LLM curation from real results...")
        curated_suggestions = curate_content_with_llm(real_content, user_preferences, description, limit=limit-2)
        
        # Add some traditional suggestions (search, hashtags, accounts) using existing logic
        logger.info("Adding traditional source suggestions...")
        traditional_suggestions = create_traditional_source_suggestions(user_preferences, existing_sources, limit=2)
        
        # Combine intelligent and traditional suggestions
        all_suggestions = curated_suggestions + traditional_suggestions
        
        # Remove duplicates within the same suggestion set
        if existing_sources:
            logger.info("Checking for duplicate suggestions...")
            deduplicated_suggestions = []
            removed_count = 0
            
            for suggestion in all_suggestions:
                is_duplicate = is_suggestion_duplicate(suggestion, existing_sources)
                if not is_duplicate:
                    deduplicated_suggestions.append(suggestion)
                else:
                    removed_count += 1
                    logger.info(f"Removing duplicate suggestion: {suggestion['label']}")
            
            if removed_count > 0:
                logger.info(f"Removed {removed_count} duplicate suggestions")
            all_suggestions = deduplicated_suggestions
        
        # Limit to requested number
        final_suggestions = all_suggestions[:limit]
        
        logger.info(f"=== INTELLIGENT SOURCE SUGGESTIONS: COMPLETE ===")
        logger.info(f"Generated {len(final_suggestions)} total suggestions:")
        logger.info(f"  - {len(curated_suggestions)} intelligent (from real database)")
        logger.info(f"  - {len(traditional_suggestions)} traditional (search/hashtags/accounts)")
        
        # Analyze if suggestions match priority preferences
        if priority_preferences and final_suggestions:
            logger.info(f"🎯 PRIORITIZATION SUCCESS ANALYSIS:")
            priority_keywords = set()
            for pref in priority_preferences:
                words = [word.lower().strip('.,!?()[]{}') for word in pref.get('content', '').split() if len(word) > 2]
                priority_keywords.update(words)
            
            relevant_suggestions = []
            for suggestion in final_suggestions:
                label = suggestion.get('label', '').lower()
                rationale = suggestion.get('rationale', '').lower()
                if any(keyword in label or keyword in rationale for keyword in priority_keywords):
                    relevant_suggestions.append(suggestion['label'])
            
            success_rate = len(relevant_suggestions) / len(final_suggestions) * 100
            logger.info(f"   🎯 Priority keywords: {list(priority_keywords)[:10]}")  # Show first 10 to avoid spam
            logger.info(f"   ✅ EXCLUSIVE FOCUS SUCCESS: {len(relevant_suggestions)}/{len(final_suggestions)} ({success_rate:.1f}%) match priority preferences")
            
            if success_rate >= 75:
                logger.info(f"   🔥 EXCELLENT EXCLUSIVE FOCUS: {relevant_suggestions}")
            elif success_rate >= 50:
                logger.info(f"   👍 GOOD EXCLUSIVE FOCUS: {relevant_suggestions}")
            elif relevant_suggestions:
                logger.info(f"   ⚠️  PARTIAL EXCLUSIVE FOCUS: {relevant_suggestions} - may need tuning")
            else:
                logger.info(f"   ❌ EXCLUSIVE FOCUS FAILED: No suggestions match priority preferences - system needs tuning")
        
        for i, suggestion in enumerate(final_suggestions):
            logger.info(f"Final {i+1}: {suggestion['type']} - {suggestion['label']}")
            logger.info(f"  Rationale: {suggestion['rationale']}")
            logger.info(f"  Priority: {suggestion['priority']}")
        
        return final_suggestions
        
    except Exception as e:
        logger.error(f"Error in intelligent source suggestions: {str(e)}")
        # Fallback to basic suggestions
        return create_basic_source_suggestions(user_preferences, existing_sources, limit)


def create_traditional_source_suggestions(user_preferences, existing_sources=None, limit=2):
    """
    Create traditional source suggestions (search, hashtags, accounts) using existing logic
    """
    try:
        import openai
        import os
        
        # Format user preferences for AI
        preferences = user_preferences.get('preferences', [])
        exclusions = user_preferences.get('exclusions', [])
        
        # Format preferences for the prompt
        preferences_formatted = []
        for pref in preferences:
            importance = pref.get('importance', 'want')
            content = pref.get('content', '')
            if content:
                importance_label = "STRONGLY WANT" if importance == "strongly_want" else "WANT"
                preferences_formatted.append(f"- {content} [{importance_label}]")
        
        # Format exclusions for the prompt  
        exclusions_formatted = []
        for excl in exclusions:
            importance = excl.get('importance', 'dont_want')
            content = excl.get('content', '')
            if content:
                importance_label = "NEVER" if importance == "strongly_dont_want" else "AVOID"
                exclusions_formatted.append(f"- {content} [{importance_label}]")
        
        # Format existing sources
        existing_sources_formatted = []
        if existing_sources:
            for source in existing_sources:
                source_type = source.get('type', 'unknown')
                source_label = source.get('label', 'Unlabeled')
                existing_sources_formatted.append(f"- {source_type.title()}: {source_label}")
        
        # Create the context
        context_parts = []
        
        if preferences_formatted:
            context_parts.append("USER WANTS TO SEE:\n" + "\n".join(preferences_formatted))
        
        if exclusions_formatted:
            context_parts.append("USER WANTS TO AVOID:\n" + "\n".join(exclusions_formatted))
        
        if existing_sources_formatted:
            context_parts.append("CURRENT SOURCES:\n" + "\n".join(existing_sources_formatted))
        else:
            context_parts.append("CURRENT SOURCES: None configured yet")
        
        prompt_text = f"""
Please suggest up to {limit} ADDITIONAL traditional sources that would complement the user's setup.

Focus ONLY on these source types:
- SEARCH: Specific search queries (1-2 words, focused keywords)
- HASHTAGS: Popular hashtags related to their interests  
- FOLLOWING: Enhanced following timeline (only if they don't have it)

For each suggestion, provide:
- source_type: "search", "hashtags", or "following"
- source_label: Human-readable description
- source_config: Configuration details
- rationale: Why this source helps based on their preferences
- priority: "high", "medium", or "low"

Keep search queries short and focused. Do not suggest specific account handles.
"""
        context_parts.append(prompt_text)
        
        context = "\n\n".join(context_parts)
        
        # Initialize OpenAI client (Azure or standard)
        if getattr(config, 'USE_AZURE', False):
            client = openai.AzureOpenAI(
                api_key=config.AZURE_OPENAI_KEY,
                api_version=config.OPENAI_API_VERSION,
                azure_endpoint=config.AZURE_OPENAI_ENDPOINT
            )
        else:
            client = openai.OpenAI(
                api_key=config.OPENAI_API_KEY,
                base_url=(config.OPENAI_BASE_URL or None)
            )
        
        # Call OpenAI for source suggestions
        response = client.chat.completions.create(
            model=config.MODEL_NAME,
            messages=[
                {"role": "system", "content": "You are a content discovery assistant that suggests traditional sources for personalized feeds. Respond in JSON format with an array of source suggestions."},
                {"role": "user", "content": context}
            ],
            temperature=0.7,
            response_format={"type": "json_object"}
        )
        
        # Parse response
        result = response.choices[0].message.content.strip()
        suggestions_data = json.loads(result)
        suggestions = suggestions_data.get('suggestions', [])
        
        # Process suggestions using existing logic
        processed_suggestions = []
        for suggestion in suggestions[:limit]:
            # Ensure required fields exist
            if not all(key in suggestion for key in ['source_type', 'source_label', 'rationale']):
                logger.warning(f"Skipping incomplete traditional suggestion: {suggestion}")
                continue
            
            # Process source_config based on type
            source_type = suggestion['source_type']
            source_config = suggestion.get('source_config', {})
            
            if source_type == 'search':
                # Handle search queries
                query = None
                if isinstance(source_config, str):
                    query = source_config
                elif isinstance(source_config, dict):
                    query = source_config.get('query') or source_config.get('value')
                else:
                    query = suggestion.get('query', '')
                
                if not query:
                    logger.warning(f"Search suggestion missing query: {suggestion}")
                    continue
                
                # Clean up hashtags - remove # if present
                if query.startswith('#'):
                    query = query[1:]
                    
                source_config = {'type': 'search', 'value': query}
            
            elif source_type == 'hashtags':
                # Handle hashtag suggestions
                hashtags = None
                if isinstance(source_config, str):
                    hashtag = source_config.replace('#', '').strip()
                    hashtags = [hashtag]
                elif isinstance(source_config, dict):
                    hashtags = source_config.get('hashtags') or [source_config.get('hashtag', '').replace('#', '').strip()]
                elif isinstance(source_config, list):
                    hashtags = [tag.replace('#', '').strip() for tag in source_config]
                
                if not hashtags or not any(tag for tag in hashtags if tag):
                    logger.warning(f"Hashtags suggestion missing valid hashtags: {suggestion}")
                    continue
                    
                # Clean up hashtags
                clean_hashtags = [tag for tag in hashtags if tag]
                source_config = {'type': 'hashtags', 'hashtags': clean_hashtags}
            
            elif source_type == 'following':
                source_config = {'type': 'following'}
            
            processed_suggestion = {
                'type': source_type,
                'label': suggestion['source_label'],
                'config': source_config,
                'rationale': suggestion['rationale'],
                'priority': suggestion.get('priority', 'medium')
            }
            
            processed_suggestions.append(processed_suggestion)
        
        return processed_suggestions
        
    except Exception as e:
        logger.error(f"Error creating traditional source suggestions: {str(e)}")
        return []


def create_basic_source_suggestions(user_preferences, existing_sources=None, limit=5):
    """
    Fallback function that creates basic suggestions using the old hardcoded approach
    """
    try:
        logger.info("Using fallback basic source suggestions")
        
        # Use the old hardcoded feed approach as fallback
        basic_suggestions = []
        
        # Add a search suggestion based on first preference
        preferences = user_preferences.get('preferences', [])
        if preferences:
            first_pref = preferences[0].get('content', '')
            if first_pref:
                # Extract first meaningful word
                words = first_pref.lower().split()
                search_term = next((word for word in words if len(word) > 3), words[0] if words else 'tech')
                
                basic_suggestions.append({
                    'type': 'search',
                    'label': f'Search: {search_term}',
                    'config': {'type': 'search', 'value': search_term},
                    'rationale': f'Search for content related to: {first_pref}',
                    'priority': 'high'
                })
        
        # Add following timeline if not already present
        has_following = any(source.get('type') == 'following' for source in (existing_sources or []))
        if not has_following:
            basic_suggestions.append({
                'type': 'following',
                'label': 'Your Timeline',
                'config': {'type': 'following'},
                'rationale': 'Posts from accounts you follow',
                'priority': 'high'
            })
        
        # Note: Removed hardcoded CURATED_FEEDS - rely on database content instead
        
        return basic_suggestions[:limit]
        
    except Exception as e:
        logger.error(f"Error creating basic source suggestions: {str(e)}")
        return []


def generate_feed_from_description(description: str, existing_sources: list = None) -> dict:
    """
    Generate a complete feed configuration from a user's description.
    Uses real database content where possible, falls back to AI generation.
    """
    try:
        logger.info(f"=== GENERATE FEED FROM DESCRIPTION: START ===")
        logger.info(f"User description: '{description}'")
        logger.info(f"Existing sources provided: {len(existing_sources) if existing_sources else 0}")
        
        # STAGE 1: Extract search terms from user description
        logger.info("=== STAGE 1: EXTRACTING SEARCH TERMS ===")
        search_terms = generate_search_terms_from_description(description)
        
        if not search_terms:
            logger.warning("No search terms extracted, falling back to simple approach")
            fallback_config = create_fallback_feed_config(description)
            fallback_config = deduplicate_sources(fallback_config, existing_sources)
            logger.info(f"Returning fallback config: {fallback_config.get('name', 'Unnamed Feed')}")
            return fallback_config
        
        logger.info(f"Stage 1 complete - extracted {len(search_terms)} search terms: {search_terms}")
        
        # STAGE 2: Query database for real content using search terms
        logger.info("=== STAGE 2: QUERYING DATABASE FOR REAL CONTENT ===")
        real_content = query_real_content_from_database(search_terms, limit_per_term=12)
        
        total_feeds = len(real_content.get('feeds', []))
        total_starter_packs = len(real_content.get('starter_packs', []))
        total_lists = len(real_content.get('lists', []))
        total_content = total_feeds + total_starter_packs + total_lists
        
        logger.info(f"Stage 2 complete - found {total_content} total items:")
        logger.info(f"  - Feeds: {total_feeds}")
        logger.info(f"  - Starter packs: {total_starter_packs}")
        logger.info(f"  - Lists: {total_lists}")
        
        # Log first few items of each type for debugging
        if real_content.get('feeds'):
            logger.info(f"Sample feeds found: {[f['name'] for f in real_content['feeds'][:3]]}")
        if real_content.get('starter_packs'):
            logger.info(f"Sample starter packs found: {[p['name'] for p in real_content['starter_packs'][:3]]}")
        if real_content.get('lists'):
            logger.info(f"Sample lists found: {[l['name'] for l in real_content['lists'][:3]]}")
       
        # STAGE 3: Generate complete feed config using real content + AI curation
        logger.info("=== STAGE 3: GENERATING FEED CONFIG WITH REAL SOURCES ===")
        feed_config = generate_feed_config_with_real_sources(description, real_content, search_terms, existing_sources)
        
        logger.info(f"=== GENERATE FEED FROM DESCRIPTION: COMPLETE ===")
        logger.info(f"Generated feed name: '{feed_config.get('name', 'Unnamed Feed')}'")
        logger.info(f"Generated {len(feed_config.get('sources', []))} sources")
        logger.info(f"Generated {len(feed_config.get('prioritize_preferences', []))} prioritize preferences")
        logger.info(f"Generated {len(feed_config.get('exclude_preferences', []))} exclude preferences")
        
        # Log source breakdown
        sources = feed_config.get('sources', [])
        source_types = {}
        for source in sources:
            source_type = source.get('type', 'unknown')
            source_types[source_type] = source_types.get(source_type, 0) + 1
        
        logger.info(f"Source breakdown: {source_types}")
        
        return feed_config
        
    except Exception as e:
        logger.error(f"=== GENERATE FEED FROM DESCRIPTION: ERROR ===")
        logger.error(f"Error generating feed from description: {str(e)}")
        logger.info(f"Creating fallback configuration...")
        
        fallback_config = create_fallback_feed_config(description)
        fallback_config = deduplicate_sources(fallback_config, existing_sources)
        logger.info(f"Returning fallback config: {fallback_config.get('name', 'Unnamed Feed')}")
        return fallback_config


def generate_search_terms_from_description(description: str) -> list:
    """
    Extract search terms from a user's feed description to find relevant database content.
    """
    try:
        import openai
        import os
        
        logger.info(f"=== SEARCH TERM GENERATION FROM DESCRIPTION: START ===")
        logger.info(f"Input description: '{description}'")
        logger.info(f"Description length: {len(description)} characters")
        
        context = f"""
USER DESCRIPTION:
"{description}"

Based on this description, generate 6-10 SHORT SINGLE-WORD search terms that would help find relevant feeds, starter packs, and lists in a content discovery database.

CRITICAL FILTERING RULES:

1. BUILT-IN FUNCTIONALITY DETECTION:
   - If user mentions "people I follow", "my following", "accounts I follow", "users I follow" → DO NOT include "follow" as a search term
   - If user mentions "posts from the accounts I follow", "the accounts I follow", "accounts that I follow" → DO NOT include "follow" as a search term
   - If user mentions "my timeline", "my feed" → DO NOT include "timeline" or "feed" as search terms
   - These phrases indicate they want built-in functionality, NOT external discovery

2. SEARCH TERM EXTRACTION:
   - If they mention "dogs and cats" → include "dogs", "cats", "pets"
   - If they mention "machine learning papers" → include "machine", "learning", "ai", "ml", "papers", "research"
   - If they mention "Love Island US" → include "love", "island", "reality", "dating"
   - If they mention "cooking recipes" → include "cooking", "recipes", "food", "chef"

3. AVOID BUILT-IN CONFLICTS:
   - Skip terms like "follow", "following", "timeline", "feed" when used in built-in context
   - Focus on CONTENT TOPICS rather than source mechanisms

Return a JSON object with:
- "search_terms": array of 6-10 single words focusing on content topics (empty array if only built-in functionality requested)
- "reasoning": brief explanation of the search strategy
- "is_builtin_only": boolean indicating if request is only about built-in functionality

Example for "I want posts about cute dogs and cats":
{{
  "search_terms": ["dogs", "cats", "pets", "animals", "cute", "adorable", "puppies", "kittens"],
  "reasoning": "Start with obvious terms dogs/cats/pets, add related animal terms, then emotion descriptors",
  "is_builtin_only": false
}}

Example for "Only posts from people I follow":
{{
  "search_terms": [],
  "reasoning": "User wants built-in following functionality, no external content discovery needed",
  "is_builtin_only": true
}}

Example for "Posts from the accounts I follow but focus on professional content":
{{
  "search_terms": [],
  "reasoning": "User wants built-in following functionality with content filtering, no external content discovery needed",
  "is_builtin_only": true
}}

IMPORTANT: 
- Focus on CONTENT TOPICS, not source mechanisms
- Don't include "follow", "timeline", "feed" when used in built-in context
- Use only single words for better database matching
- Return empty search_terms if request is purely about built-in functionality
"""
        
        logger.info(f"=== AI PROMPT CONTEXT ===")
        logger.info(f"Sending request to AI for search term generation...")
        
        # Initialize OpenAI client (Azure or standard)
        if getattr(config, 'USE_AZURE', False):
            client = openai.AzureOpenAI(
                api_key=config.AZURE_OPENAI_KEY,
                api_version=config.OPENAI_API_VERSION,
                azure_endpoint=config.AZURE_OPENAI_ENDPOINT
            )
        else:
            client = openai.OpenAI(
                api_key=config.OPENAI_API_KEY,
                base_url=(config.OPENAI_BASE_URL or None)
            )
        
        response = client.chat.completions.create(
            model=config.MODEL_NAME,
            messages=[
                {"role": "system", "content": "You are a search term generator for content discovery. Always start with the most obvious, basic words from user descriptions, then add related terms. Don't overcomplicate."},
                {"role": "user", "content": context}
            ],
            temperature=0.3,
            response_format={"type": "json_object"}
        )
        
        result = response.choices[0].message.content.strip()
        logger.info(f"AI response: {result}")
        
        search_data = json.loads(result)
        search_terms = search_data.get('search_terms', [])
        is_builtin_only = search_data.get('is_builtin_only', False)
        
        logger.info(f"=== SEARCH TERM GENERATION FROM DESCRIPTION: SUCCESS ===")
        logger.info(f"Generated search terms: {search_terms}")
        logger.info(f"Number of terms generated: {len(search_terms)}")
        logger.info(f"Is built-in only: {is_builtin_only}")
        logger.info(f"Reasoning: {search_data.get('reasoning', 'No reasoning provided')}")
        
        # If this is a built-in only request, return empty to skip database search
        if is_builtin_only:
            logger.info(f"Request is for built-in functionality only - returning empty search terms")
            return []
        
        final_terms = search_terms[:10]  # Limit to 10 terms max
        logger.info(f"Final search terms (limited to 10): {final_terms}")
        
        return final_terms
        
    except Exception as e:
        logger.error(f"=== SEARCH TERM GENERATION FROM DESCRIPTION: ERROR ===")
        logger.error(f"Error generating search terms: {str(e)}")
        logger.info(f"Falling back to simple word extraction...")
        
        # Simple fallback: extract obvious words from description
        logger.info(f"Processing description for fallback terms: '{description}'")
        
        # Check if this is a built-in only request in fallback
        description_lower = description.lower()
        builtin_phrases = [
            "people i follow", "my following", "accounts i follow", "users i follow",
            "my timeline", "my feed", "posts from people i follow",
            "posts from the accounts i follow", "the accounts i follow", 
            "accounts that i follow", "people that i follow"
        ]
        
        is_builtin_fallback = any(phrase in description_lower for phrase in builtin_phrases)
        
        if is_builtin_fallback:
            logger.info(f"Fallback detected built-in functionality request - returning empty terms")
            return []
        
        words = [word.lower().strip('.,!?()[]{}') for word in description.split() 
                if len(word) > 2 and word.isalpha()]
        
        # Filter out built-in related terms
        builtin_terms = {"follow", "following", "timeline", "feed", "people", "accounts", "users"}
        words = [word for word in words if word not in builtin_terms]
        
        logger.info(f"Extracted raw words (after filtering built-in terms): {words}")
        
        fallback_terms = list(dict.fromkeys(words))[:6]  # Remove duplicates, take first 6
        logger.info(f"=== SEARCH TERM GENERATION FROM DESCRIPTION: FALLBACK SUCCESS ===")
        logger.info(f"Fallback search terms: {fallback_terms}")
        logger.info(f"Total fallback terms: {len(fallback_terms)}")
        
        return fallback_terms


def generate_feed_config_with_real_sources(description: str, real_content: dict, search_terms: list, existing_sources: list = None) -> dict:
    """
    Generate complete feed configuration using real database content and AI curation.
    Avoids suggesting sources that the user already has.
    """
    try:
        import openai
        import os
        
        # Format the real content found in database
        feeds_list = []
        for i, feed in enumerate(real_content['feeds'][:25]):  # Increased from 15 to 25
            feeds_list.append(f"{i+1}. {feed['name']} - {feed['description'][:80]}...")
        
        starter_packs_list = []
        for i, pack in enumerate(real_content['starter_packs'][:25]):  # Increased from 15 to 25
            uses_info = f" (Uses: {pack['uses_count']})" if pack.get('uses_count') else ""
            starter_packs_list.append(f"{i+1}. {pack['name']}{uses_info} - {pack['description'][:80]}...")
        
        lists_list = []
        for i, list_item in enumerate(real_content['lists'][:25]):  # Increased from 15 to 25
            lists_list.append(f"{i+1}. {list_item['name']} - {list_item['description'][:80]}...")
        
        # Format existing sources for the prompt
        existing_sources_text = ""
        if existing_sources:
            existing_sources_text = f"""
USER'S EXISTING SOURCES (DO NOT SUGGEST THESE AGAIN):
{chr(10).join([f"- {source['type']}: {source['label']}" for source in existing_sources[:20]])}

CRITICAL: Do NOT suggest any sources that appear in the user's existing sources list above. Only suggest NEW sources they don't already have.
"""
        
        context = f"""
USER DESCRIPTION:
"{description}"

{existing_sources_text}

AVAILABLE REAL FEEDS FROM DATABASE:
{chr(10).join(feeds_list) if feeds_list else "No feeds found"}

AVAILABLE REAL STARTER PACKS FROM DATABASE:
{chr(10).join(starter_packs_list) if starter_packs_list else "No starter packs found"}

AVAILABLE REAL LISTS FROM DATABASE:
{chr(10).join(lists_list) if lists_list else "No lists found"}

SEARCH TERMS EXTRACTED: {', '.join(search_terms)}

Generate a complete feed configuration with:

1. A SHORT, CATCHY FEED NAME (2-4 words max, no "Feed" in the name)
2. SOURCES (4-8 total) using ONLY:
   - Real feeds/starter packs/lists from the database above (select by number)
   - "following": User's timeline
   - "search": Short focused search queries (1-2 words)
   - "hashtags": Popular hashtags (no # symbol)
   - NO specific account handles (to avoid hallucinations)
3. PRIORITIZE PREFERENCES (2-4 detailed content preferences to show more of)
4. EXCLUDE PREFERENCES (2-4 detailed content exclusions to filter out)

For database items, select by number (e.g., "feed_3" for the 3rd feed listed).

Return a JSON object with this exact structure:
{{
    "name": "Short Feed Name",
    "selected_feeds": [1, 3],  // Numbers from feeds list
    "selected_starter_packs": [2],  // Numbers from starter packs list  
    "selected_lists": [],  // Numbers from lists list
    "additional_sources": [
        {{
            "type": "following",
            "label": "Accounts you follow"
        }},
        {{
            "type": "search", 
            "label": "Search: topic",
            "value": "topic"
        }},
        {{
            "type": "hashtags",
            "label": "#hashtag1, #hashtag2", 
            "hashtags": ["hashtag1", "hashtag2"]
        }}
    ],
    "prioritize_preferences": [
        {{
            "content": "Educational content about machine learning research papers, technical deep dives, and academic discussions",
            "importance": "strongly_want"
        }},
        {{
            "content": "High-quality tutorials and detailed explanations of complex technical topics",
            "importance": "want"
        }},
        {{
            "content": "Industry insights and professional development content from experienced practitioners",
            "importance": "want"
        }}
    ],
    "exclude_preferences": [
        {{
            "content": "Basic beginner tutorials, introductory content, or '101' level explanations",
            "importance": "dont_want"
        }},
        {{
            "content": "Promotional posts, product advertisements, or sponsored content",
            "importance": "strongly_dont_want"
        }},
        {{
            "content": "Off-topic personal updates, lifestyle content, or social media drama",
            "importance": "dont_want"
        }}
    ]
}}

DETAILED GUIDELINES FOR PREFERENCES AND EXCLUSIONS:

CRITICAL: PARSE AND SEPARATE DISTINCT INTERESTS

1. STEP 1 - IDENTIFY DISTINCT TOPICS: First, parse the description to identify SEPARATE topics, content types, formats, or audiences mentioned
   - "machine learning papers and coding tutorials" = 2 distinct topics
   - "professional content from people I follow but no personal stuff" = filtering preference, not separate topics
   - "dogs, cats, and cooking recipes" = 3 distinct topics
   - "news analysis and funny memes about politics" = 2 distinct content formats for same topic

2. STEP 2 - CREATE SEPARATE PREFERENCES: Generate one preference per distinct topic/content type/format
   - MAXIMIZE DISTINCTIVENESS - each preference should cover a different aspect
   - AVOID OVERLAP - don't create preferences that cover the same content
   - FOCUS EACH PREFERENCE - each should be specific to one content type or format

3. STEP 3 - VARY BY DIFFERENT DIMENSIONS:
   - TOPIC: Different subject matters (ML vs cooking vs pets)
   - FORMAT: Different content types (research papers vs tutorials vs memes)
   - QUALITY: Different depth levels (advanced vs beginner)
   - AUDIENCE: Different target groups (professional vs casual)
   - PURPOSE: Different goals (educational vs entertainment)

PRIORITIZE PREFERENCES (what to show MORE of):
- Write 2-5 detailed, specific descriptions - ONE FOR EACH DISTINCT INTEREST
- Each preference should target a DIFFERENT topic, format, or content dimension
- Use "strongly_want" for their primary passion (1-2 items max)
- Use "want" for secondary or complementary interests
- Be specific about format, quality, and context
- Include qualitative descriptors like "high-quality", "in-depth", "professional", "educational"

EXAMPLES OF GOOD SEPARATION:

Example 1 - "I want ML research papers and beginner coding tutorials":
  ✅ GOOD (Distinct topics):
  * "Recent machine learning research papers with detailed methodology, experimental results, and technical implementation details"
  * "Beginner-friendly programming tutorials with step-by-step code examples, explanations, and practical exercises"
  
  ❌ BAD (Overlapping):
  * "Machine learning and programming educational content with research papers and tutorials"
  * "Technical programming content including ML research and coding instruction"

Example 2 - "I want serious political analysis and also funny political memes":
  ✅ GOOD (Different formats for same topic):
  * "In-depth political analysis with fact-based reporting, expert commentary, and policy implications"
  * "Humorous political memes, satirical content, and light-hearted takes on current events"
  
  ❌ BAD (Overlapping):
  * "Political content including serious analysis and entertaining commentary"
  * "Political posts with both serious discussion and humor"

Example 3 - "I want cute cat photos and dog training tips and also cooking recipes":
  ✅ GOOD (Three distinct topics):
  * "Cute cat photos and videos with heartwarming stories and feline behavior insights"
  * "Dog training tips, behavioral advice, and educational content about canine care and development"
  * "Cooking recipes with detailed instructions, ingredient tips, and culinary techniques"

EXCLUDE PREFERENCES (what to show LESS of):
- Write 2-4 detailed, specific descriptions of content types to avoid
- Each exclusion should clearly define what to filter out and why
- Use "strongly_dont_want" for content they absolutely never want (use sparingly)
- Use "dont_want" for content they'd prefer to avoid but isn't offensive
- Be specific about context to avoid over-filtering
- Include smart inferences (if they want advanced ML, exclude basic tutorials)

SOURCE SELECTION GUIDELINES:
- Always include "following" as one source unless they specifically don't want it
- PRIORITIZE selecting 3-6 database items (feeds, starter packs, lists) that match their interests
- MAXIMIZE variety by selecting different types of database sources when possible:
  * Choose 1-2 feeds for curated content streams
  * Choose 1-2 starter packs for community discovery
  * Choose 1-2 lists for specific account collections
- Only add 1-2 search queries if database items don't cover their interests
- Add relevant hashtags for discovery only if they complement database sources
- Database sources provide higher quality content than search queries - prefer them when available
- Review ALL available database options before defaulting to search queries
- If multiple database items seem relevant, choose the most specific ones that match their description

CONTENT QUALITY GUIDELINES:
- Generate preferences that are descriptive and actionable for content filtering
- Generate exclusions that are smart and contextual, not just generic
- Keep search queries short and focused (1-2 words each)
- Adapt the number of preferences/exclusions based on the richness of the description
- Ensure preferences and exclusions work together to create a focused, high-quality feed
- Database sources (feeds, starter packs, lists) should make up the majority of your source recommendations
"""
        
        # Initialize OpenAI client (Azure or standard)
        if getattr(config, 'USE_AZURE', False):
            client = openai.AzureOpenAI(
                api_key=config.AZURE_OPENAI_KEY,
                api_version=config.OPENAI_API_VERSION,
                azure_endpoint=config.AZURE_OPENAI_ENDPOINT
            )
        else:
            client = openai.OpenAI(
                api_key=config.OPENAI_API_KEY,
                base_url=(config.OPENAI_BASE_URL or None)
            )
        
        response = client.chat.completions.create(
            model=config.MODEL_NAME,
            messages=[
                {
                    "role": "system", 
                    "content": "You are a Bluesky feed configuration expert specializing in maximizing the use of real database content. PRIORITIZE selecting feeds, starter packs, and lists from the database over search queries. Database sources provide higher quality, curated content. Always respond with valid JSON in the exact format requested."
                },
                {
                    "role": "user", 
                    "content": context
                }
            ],
            temperature=0.7,
            response_format={"type": "json_object"}
        )
        
        # Parse the response
        result = response.choices[0].message.content.strip()
        logger.info(f"=== FEED CONFIG GENERATION ===")
        logger.info(f"AI Response: {result}")
        
        ai_config = json.loads(result)
        
        # Convert AI response to final feed configuration
        final_config = convert_ai_config_to_feed_config(ai_config, real_content)
        
        # Remove any duplicate sources within the same feed
        final_config = deduplicate_sources(final_config, existing_sources)
        
        return final_config
        
    except Exception as e:
        logger.error(f"Error generating feed config: {str(e)}")
        fallback_config = create_fallback_feed_config(description)
        fallback_config = deduplicate_sources(fallback_config, existing_sources)
        return fallback_config


def convert_ai_config_to_feed_config(ai_config: dict, real_content: dict) -> dict:
    """
    Convert AI response with database selections to final feed configuration.
    """
    try:
        # Start with basic structure
        feed_config = {
            "name": ai_config.get("name", "My Feed"),
            "sources": [],
            "prioritize_preferences": ai_config.get("prioritize_preferences", []),
            "exclude_preferences": ai_config.get("exclude_preferences", [])
        }
        
        # Add selected real feeds
        selected_feeds = ai_config.get("selected_feeds", [])
        for feed_num in selected_feeds:
            if isinstance(feed_num, int) and 1 <= feed_num <= len(real_content['feeds']):
                feed = real_content['feeds'][feed_num - 1]  # Convert to 0-indexed
                feed_config["sources"].append({
                    "type": "feed",
                    "label": feed['name'],
                    "config": {
                        "type": "feed", 
                        "value": feed['bsky_url'], 
                        "name": feed['name'],
                        "description": feed.get('description', '')
                    }
                })
        
        # Add selected starter packs
        selected_starter_packs = ai_config.get("selected_starter_packs", [])
        for pack_num in selected_starter_packs:
            if isinstance(pack_num, int) and 1 <= pack_num <= len(real_content['starter_packs']):
                pack = real_content['starter_packs'][pack_num - 1]  # Convert to 0-indexed
                feed_config["sources"].append({
                    "type": "starter-pack",
                    "label": pack['name'],
                    "config": {
                        "type": "starter-pack", 
                        "url": pack['bsky_url'], 
                        "name": pack['name'],
                        "description": pack.get('description', '')
                    }
                })
        
        # Add selected lists
        selected_lists = ai_config.get("selected_lists", [])
        for list_num in selected_lists:
            if isinstance(list_num, int) and 1 <= list_num <= len(real_content['lists']):
                list_item = real_content['lists'][list_num - 1]  # Convert to 0-indexed
                feed_config["sources"].append({
                    "type": "lists",
                    "label": list_item['name'],
                    "config": {
                        "type": "lists", 
                        "url": list_item['bsky_url'], 
                        "name": list_item['name'],
                        "description": list_item.get('description', '')
                    }
                })
        
        # Add additional sources (following, search, hashtags)
        additional_sources = ai_config.get("additional_sources", [])
        for source in additional_sources:
            source_type = source.get("type", "")
            
            if source_type == "following":
                feed_config["sources"].append({
                    "type": "following",
                    "label": "Accounts you follow",
                    "config": {"type": "following"}
                })
            elif source_type == "search":
                query = source.get("value", "")
                if query:
                    feed_config["sources"].append({
                        "type": "search",
                        "label": f"Search: {query}",
                        "config": {"type": "search", "value": query}
                    })
            elif source_type == "hashtags":
                hashtags = source.get("hashtags", [])
                if hashtags:
                    # Clean hashtags (remove # if present)
                    clean_hashtags = [tag.replace("#", "").strip() for tag in hashtags if tag]
                    if clean_hashtags:
                        label = ", ".join([f"#{tag}" for tag in clean_hashtags])
                        feed_config["sources"].append({
                            "type": "hashtags",
                            "label": label,
                            "config": {"type": "hashtags", "hashtags": clean_hashtags}
                        })
        
        # Ensure we have at least one source
        if not feed_config["sources"]:
            logger.warning("No valid sources generated, adding default following source")
            feed_config["sources"].append({
                "type": "following",
                "label": "Accounts you follow", 
                "config": {"type": "following"}
            })
        
        # Ensure feed name is reasonable length
        if len(feed_config["name"]) > 50:
            feed_config["name"] = feed_config["name"][:47] + "..."
        
        logger.info(f"=== FINAL FEED CONFIG ===")
        logger.info(f"Name: {feed_config['name']}")
        logger.info(f"Sources: {len(feed_config['sources'])}")
        for i, source in enumerate(feed_config["sources"]):
            logger.info(f"  {i+1}. {source['type']}: {source['label']}")
        
        return feed_config
        
    except Exception as e:
        logger.error(f"Error converting AI config: {str(e)}")
        return create_fallback_feed_config("")


def validate_and_clean_feed_config(config: dict) -> dict:
    """
    Validate and clean up the AI-generated feed configuration.
    Ensures all required fields are present and properly formatted.
    """
    try:
        # Ensure required top-level fields
        validated = {
            "name": config.get("name", "My Feed"),
            "sources": [],
            "prioritize_preferences": [],
            "exclude_preferences": []
        }
        
        # Validate and clean sources
        sources = config.get("sources", [])
        for source in sources:
            if not isinstance(source, dict):
                continue
                
            source_type = source.get("type", "")
            if source_type not in ["following", "search", "hashtags", "accounts", "feed"]:
                logger.warning(f"Invalid source type: {source_type}, skipping")
                continue
                
            # Ensure required fields
            cleaned_source = {
                "type": source_type,
                "label": source.get("label", f"{source_type.title()} Source"),
                "config": source.get("config", {})
            }
            
            # Validate config based on type
            if source_type == "search":
                query = cleaned_source["config"].get("value", "")
                if not query:
                    logger.warning("Search source missing query, skipping")
                    continue
                cleaned_source["config"] = {"type": "search", "value": str(query)}
                
            elif source_type == "hashtags":
                hashtags = cleaned_source["config"].get("hashtags", [])
                if not hashtags or not isinstance(hashtags, list):
                    logger.warning("Hashtags source missing hashtags array, skipping")
                    continue
                # Clean hashtags (remove # if present)
                clean_hashtags = [tag.replace("#", "").strip() for tag in hashtags if tag]
                if not clean_hashtags:
                    continue
                cleaned_source["config"] = {"type": "hashtags", "hashtags": clean_hashtags}
                
            elif source_type == "accounts":
                accounts = cleaned_source["config"].get("accounts", [])
                if not accounts or not isinstance(accounts, list):
                    logger.warning("Accounts source missing accounts array, skipping")
                    continue
                cleaned_source["config"] = {"type": "accounts", "accounts": accounts}
                
            elif source_type == "following":
                cleaned_source["config"] = {"type": "following"}
                
            elif source_type == "feed":
                feed_value = cleaned_source["config"].get("value") or cleaned_source["config"].get("url")
                if not feed_value:
                    logger.warning("Feed source missing URL, skipping")
                    continue
                cleaned_source["config"] = {"type": "feed", "value": feed_value}
            
            validated["sources"].append(cleaned_source)
        
        # Validate and clean preferences
        for pref_type in ["prioritize_preferences", "exclude_preferences"]:
            prefs = config.get(pref_type, [])
            for pref in prefs:
                if not isinstance(pref, dict):
                    continue
                    
                content = pref.get("content", "").strip()
                importance = pref.get("importance", "")
                
                if not content:
                    continue
                    
                # Validate importance levels
                valid_importance = {
                    "prioritize_preferences": ["want", "strongly_want"],
                    "exclude_preferences": ["dont_want", "strongly_dont_want"]
                }
                
                if importance not in valid_importance[pref_type]:
                    # Set default importance
                    importance = "want" if pref_type == "prioritize_preferences" else "dont_want"
                
                validated[pref_type].append({
                    "content": content,
                    "importance": importance
                })
        
        # Ensure we have at least one source
        if not validated["sources"]:
            logger.warning("No valid sources generated, adding default following source")
            validated["sources"].append({
                "type": "following",
                "label": "Accounts you follow", 
                "config": {"type": "following"}
            })
        
        # Ensure feed name is reasonable length
        if len(validated["name"]) > 50:
            validated["name"] = validated["name"][:47] + "..."
            
        return validated
        
    except Exception as e:
        logger.error(f"Error validating feed config: {str(e)}")
        return create_fallback_feed_config("")


def create_fallback_feed_config(description: str) -> dict:
    """
    Create a basic fallback feed configuration when AI generation fails.
    """
    logger.info("Creating fallback feed configuration")
    
    description_lower = description.lower() if description else ""
    
    # Check if this is a following-focused request
    is_following = any(phrase in description_lower for phrase in 
        ['people i follow', 'my following', 'accounts i follow', 'my timeline'])
    
    # Build preferences based on whether it's following-focused
    prioritize = []
    exclude = [{
        "content": "Spam, low-quality posts, or irrelevant content",
        "importance": "dont_want"
    }]
    
    if is_following:
        if 'professional' in description_lower or 'work' in description_lower:
            prioritize.append({
                "content": "Professional updates, work-related posts, and industry articles",
                "importance": "strongly_want"
            })
        else:
            prioritize.append({
                "content": "High-quality, informative updates from accounts you follow",
                "importance": "want"
            })
        
        exclude.extend([
            {
                "content": "Personal life updates or off-topic content",
                "importance": "dont_want"
            },
            {
                "content": "Drama, arguments, or call-out posts",
                "importance": "strongly_dont_want"
            }
        ])
    
    # Build sources
    sources = [{"type": "following", "label": "Accounts you follow", "config": {"type": "following"}}]
    
    # Add search if description has meaningful terms and isn't following-only
    if description and not is_following:
        words = [w.lower().strip('.,!?') for w in description.split() if len(w) > 3 and w.isalpha()]
        if words:
            sources.append({
                "type": "search",
                "label": f"Search: {words[0]}",
                "config": {"type": "search", "value": words[0]}
            })
    
    logger.info("Created fallback config with name: My Feed")
    return {
        "name": "My Feed",
        "sources": sources,
        "prioritize_preferences": prioritize,
        "exclude_preferences": exclude
    } 


def deduplicate_sources(config: dict, existing_sources: list) -> dict:
    """
    Remove duplicate sources within the same feed configuration.
    Cross-feed deduplication is not performed to allow reusing relevant sources
    across multiple custom feeds.
    """
    try:
        logger.info(f"=== DEDUPLICATION: STARTING ===")
        logger.info(f"Config has {len(config.get('sources', []))} sources")
        
        # Only remove exact duplicates within the same feed config
        sources = config.get('sources', [])
        unique_sources = []
        seen_sources = set()
        
        for source in sources:
            # Create a unique key for this source
            source_key = (
                source.get('type', ''),
                source.get('label', ''),
                str(source.get('config', {}))
            )
            
            if source_key not in seen_sources:
                seen_sources.add(source_key)
                unique_sources.append(source)
            else:
                logger.info(f"Removing duplicate source within feed: {source.get('label', 'Unknown')}")
        
        config['sources'] = unique_sources
        
        logger.info(f"=== DEDUPLICATION: COMPLETE ===")
        logger.info(f"Final config has {len(unique_sources)} unique sources")
        
        return config
        
    except Exception as e:
        logger.error(f"Error in deduplication: {str(e)}")
        return config


def is_suggestion_duplicate(suggestion: dict, existing_sources: list) -> bool:
    """
    Check if a suggestion duplicates an existing source in the current feed.
    
    Args:
        suggestion: Dict with 'type', 'label', 'config', etc.
        existing_sources: List of existing source dicts from current feed
        
    Returns:
        True if the suggestion is a duplicate, False otherwise
    """
    try:
        suggestion_type = suggestion.get('type', '')
        suggestion_config = suggestion.get('config', {})
        
        for existing in existing_sources:
            existing_type = existing.get('type', '')
            existing_config = existing.get('config', {})
            
            # Check if types match
            if suggestion_type != existing_type:
                continue
                
            # For different source types, check different fields
            if suggestion_type == 'feed':
                # Compare feed URIs/URLs
                sugg_uri = suggestion_config.get('value') or suggestion_config.get('url') or suggestion_config.get('feedUri')
                exist_uri = existing_config.get('value') or existing_config.get('url') or existing_config.get('feedUri')
                if sugg_uri and exist_uri and sugg_uri == exist_uri:
                    return True
                    
            elif suggestion_type == 'search':
                # Compare search queries
                if suggestion_config.get('value') == existing_config.get('value'):
                    return True
                    
            elif suggestion_type == 'hashtags':
                # Compare hashtag lists
                sugg_hashtags = set(suggestion_config.get('hashtags', []))
                exist_hashtags = set(existing_config.get('hashtags', []))
                if sugg_hashtags == exist_hashtags:
                    return True
                    
            elif suggestion_type == 'following':
                # All following sources are duplicates of each other
                return True
                
            elif suggestion_type in ['starter-pack', 'lists']:
                # Compare URLs
                sugg_url = suggestion_config.get('url')
                exist_url = existing_config.get('url')
                if sugg_url and exist_url and sugg_url == exist_url:
                    return True
        
        return False
        
    except Exception as e:
        logger.error(f"Error checking suggestion duplicate: {str(e)}")
        # When in doubt, don't filter out suggestions
        return False