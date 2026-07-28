import openai
from atproto import Client
from typing import List, Dict, Any, Optional
from server import config
from server.logger import logger
from server.bsky_client import get_authenticated_client
import json
from datetime import datetime, timezone

_DEFAULT_TOPICS = (
    {"name": "Technology", "percentage": 30, "color": "bg-blue-500"},
    {"name": "Science", "percentage": 25, "color": "bg-green-500"},
    {"name": "News", "percentage": 20, "color": "bg-amber-500"},
    {"name": "Entertainment", "percentage": 20, "color": "bg-purple-500"},
    {"name": "Discovery", "percentage": 5, "color": "bg-gray-500"},
)


def _default_topics() -> list:
    """Return a fresh copy of the default topic list."""
    return [dict(t) for t in _DEFAULT_TOPICS]


class EliciterAgent:
    """Agent that elicits content preferences from user follows."""
    
    def __init__(self):
        self.openai_client = None
        if config.AI_ENABLED:
            if getattr(config, 'USE_AZURE', False):
                self.openai_client = openai.AzureOpenAI(
                    api_key=config.AZURE_OPENAI_KEY,
                    api_version=config.OPENAI_API_VERSION,
                    azure_endpoint=config.AZURE_OPENAI_ENDPOINT
                )
                logger.info("EliciterAgent initialized with Azure OpenAI")
                logger.info(f"Using model: {config.MODEL_NAME}")
            else:
                self.openai_client = openai.OpenAI(
                    api_key=config.OPENAI_API_KEY,
                    base_url=(config.OPENAI_BASE_URL or None)
                )
                logger.info("EliciterAgent initialized with OpenAI")
                logger.info(f"Using model: {config.MODEL_NAME}")
        else:
            logger.warning("OpenAI not configured, EliciterAgent will return default preferences")
    
    def _get_account_details(self, follows: List[Dict[str, Any]], user_did: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Enrich follow data with account descriptions if available.
        Only processes a subset of accounts to avoid rate limiting.

        When *user_did* is provided and has an OAuth session, profile
        lookups use the user's own tokens (can see private profiles they
        follow). Falls back to the app-password SDK client otherwise.
        """
        if not follows:
            return []

        logger.info(f"Fetching account details for {len(follows)} follows")

        from server.bsky_client import pds_xrpc_get

        use_oauth = user_did is not None
        sdk_agent = None

        if not use_oauth:
            try:
                sdk_agent = get_authenticated_client()
            except Exception as e:
                logger.error(f"Failed to get Bluesky client: {e}")
                return follows

        sample_follows = follows[:10]
        enriched_follows = []

        for follow in sample_follows:
            handle = follow.get('handle', 'unknown')
            follow_did = follow.get('did', '')
            try:
                profile = None

                if use_oauth:
                    try:
                        resp = pds_xrpc_get(user_did, "app.bsky.actor.get_profile", {"actor": follow_did})
                        if resp:
                            profile = resp
                    except Exception as e:
                        logger.debug(f"OAuth profile fetch failed for {handle}: {e}")

                if profile is None and not use_oauth:
                    if sdk_agent is None:
                        try:
                            sdk_agent = get_authenticated_client()
                        except Exception:
                            pass
                    if sdk_agent is not None:
                        profile_response = sdk_agent.app.bsky.actor.get_profile({'actor': follow_did})
                        profile = profile_response.model_dump()

                if profile and profile.get('description'):
                    follow['description'] = profile['description']

                enriched_follows.append(follow)
            except Exception as e:
                logger.error(f"Failed to get profile for {handle}: {e}")
                enriched_follows.append(follow)
        
        logger.info(f"Enriched {len(enriched_follows)} follow profiles with descriptions")
        return enriched_follows
    
    def extract_preferences(self, follows: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Extract content preferences from user follows using OpenAI (Azure or standard).
        
        Args:
            follows: List of follows with did, handle, and displayName
            
        Returns:
            Dictionary containing preferences and metadata
        """
        logger.info(f"Starting preference extraction from {len(follows)} follows")
        
        if not self.openai_client:
            logger.warning("OpenAI client not configured, returning default preferences")
            default_prefs = [
                "Technology news and updates",
                "Science discoveries and research",
                "Current events and news"
            ]
            logger.info(f"Using default preferences: {default_prefs}")
            return {
                "preferences": default_prefs,
                "metadata": {}
            }
        
        try:
            # Enrich follow data with descriptions when available
            logger.info("Enriching follow data with account descriptions")
            enriched_follows = self._get_account_details(follows)
            
            # Prepare data for the prompt
            follow_data = ""
            follow_handles = []
            for follow in enriched_follows:
                handle = follow.get('handle', '')
                name = follow.get('displayName', '')
                description = follow.get('description', 'No description available')
                follow_data += f"Handle: {handle}, Name: {name}, Description: {description}\n"
                follow_handles.append(handle)
            
            # Create the prompt for OpenAI that asks for preferences with contributing accounts
            prompt = f"""
            I'll provide you with a list of Bluesky accounts that a user follows.
            Based on these accounts, identify 3-5 distinct content preferences 
            that represent what the user might want to see in their feed.
            
            For each preference, also identify which specific account handles 
            contributed to that preference.
            
            Here are the accounts:
            {follow_data}
            
            Return the result as a JSON object with this structure:
            {{
              "preferences": [
                {{
                  "content": "In-depth technology news and analysis about AI developments, machine learning research, and web development trends with detailed technical explanations",
                  "contributing_accounts": ["@techcrunch", "@wired", "@arstechnica"]
                }},
                {{
                  "content": "Breaking science discoveries and research breakthroughs with peer-reviewed studies and academic insights from leading research institutions", 
                  "contributing_accounts": ["@nature", "@sciencemag"]
                }}
              ]
            }}
            
            DETAILED GUIDELINES FOR PREFERENCES:
            
            CRITICAL: PARSE AND SEPARATE DISTINCT INTERESTS
            
            1. IDENTIFY DISTINCT TOPICS: Parse the user's following patterns to identify SEPARATE interests, content types, or formats
               - Look for different subject matters (tech vs art vs politics)
               - Look for different content formats (news vs tutorials vs discussions)
               - Look for different quality levels (academic vs casual)
               - Look for different purposes (learning vs entertainment vs professional)
            
            2. CREATE SEPARATE PREFERENCES: Generate one preference per distinct interest area
               - MAXIMIZE DISTINCTIVENESS - each preference should cover a different aspect
               - AVOID OVERLAP - don't create preferences that cover the same content
               - FOCUS EACH PREFERENCE - each should be specific to one content type or format
            
            3. VARY BY DIFFERENT DIMENSIONS:
               - TOPIC: Different subject matters (programming vs design vs climate science)
               - FORMAT: Different content types (research papers vs tutorials vs news)
               - QUALITY: Different depth levels (advanced vs beginner)
               - AUDIENCE: Different target groups (professional vs casual)
               - PURPOSE: Different goals (educational vs entertainment)
            
            PREFERENCE QUALITY:
            - Write detailed, specific descriptions - ONE FOR EACH DISTINCT INTEREST
            - Each preference should target a DIFFERENT topic, format, or content dimension
            - Be specific about format, depth, and context
            - Include qualitative descriptors like "high-quality", "in-depth", "professional", "educational"
            - Make preferences actionable for content filtering and curation
            
            EXAMPLES OF GOOD SEPARATION:
            
            Example - User follows tech news accounts, tutorial creators, and climate researchers:
            ✅ GOOD (Distinct interests):
            - "Breaking tech news and industry analysis with expert commentary and market implications"
            - "Educational programming tutorials with step-by-step code examples, best practices, and real-world applications"
            - "In-depth climate science research with peer-reviewed studies, data visualization, and expert analysis of environmental trends"
            
            ❌ BAD (Overlapping):
            - "Technology and programming content with news and educational material"
            - "Professional content including tech updates, coding instruction, and scientific research"
            
            EXAMPLES OF BAD PREFERENCES (too generic):
            - "Technology news" (not specific enough)
            - "Science content" (no context or quality indicators)
            - "Entertainment stuff" (vague and unhelpful)
            - "Posts about cats" (too simple, no depth)
            
            Each preference should be a clear, specific description of content 
            the user is interested in. The contributing_accounts should list the 
            handles (with @) that most influenced that preference.
            """
            
            logger.info("Prepared prompt for OpenAI API")
            logger.info(f"Prompt length: {len(prompt)} characters")
            logger.info(f"Sample of follows data: {follow_data[:200]}...")
            
            # Log the full API request
            messages = [
                {"role": "system", "content": "You are a helpful assistant that extracts content preferences from social media follows."},
                {"role": "user", "content": prompt}
            ]
            logger.info(f"OpenAI API Request - Model: {config.MODEL_NAME}")
            logger.info(f"OpenAI API Messages: {json.dumps(messages, indent=2)}")
            
            # Call OpenAI API
            logger.info("Calling OpenAI API...")
            response = self.openai_client.chat.completions.create(
                model=config.MODEL_NAME,
                messages=messages,
                temperature=0.5,
                max_tokens=800
            )
            
            # Log the full API response
            logger.info("Received response from OpenAI API")
            logger.info(f"Response object type: {type(response).__name__}")
            
            # Extract the response text
            response_text = response.choices[0].message.content.strip()
            logger.info(f"Raw response text: {response_text}")
            
            # Parse the response as JSON
            try:
                # Clean the response text - remove markdown code blocks if present
                cleaned_response = response_text
                
                # Remove ```json and ``` markers if present
                if cleaned_response.startswith('```json'):
                    cleaned_response = cleaned_response[7:]  # Remove ```json
                elif cleaned_response.startswith('```'):
                    cleaned_response = cleaned_response[3:]  # Remove ```
                
                if cleaned_response.endswith('```'):
                    cleaned_response = cleaned_response[:-3]  # Remove ending ```
                
                # Strip whitespace
                cleaned_response = cleaned_response.strip()
                
                logger.info(f"Cleaned response text: {cleaned_response}")
                
                parsed_response = json.loads(cleaned_response)
                if isinstance(parsed_response, dict) and "preferences" in parsed_response:
                    logger.info(f"Successfully parsed structured response with {len(parsed_response['preferences'])} preferences")
                    
                    # Prepare metadata mapping
                    metadata = {}
                    preferences_list = []
                    
                    for i, pref_data in enumerate(parsed_response["preferences"]):
                        pref_content = pref_data.get("content", "")
                        contributing_accounts = pref_data.get("contributing_accounts", [])
                        
                        preferences_list.append(pref_content)
                        
                        # Store metadata for this preference
                        pref_id = f"ai_pref_{i}"
                        metadata[pref_id] = {
                            "source": "ai_follows",
                            "accounts": contributing_accounts,
                            "generated_at": datetime.now(timezone.utc).isoformat()
                        }
                    
                    return {
                        "preferences": preferences_list,
                        "metadata": metadata
                    }
                else:
                    raise ValueError("Response does not have expected structure")
                    
            except (json.JSONDecodeError, ValueError) as e:
                logger.warning(f"Could not parse structured response: {e}")
                logger.info("Falling back to simple preference extraction")
                
                # Fallback: try to extract meaningful preferences
                import re
                
                # First, try to extract content values from the original structure
                content_matches = re.findall(r'"content":\s*"([^"]+)"', response_text)
                if content_matches:
                    logger.info(f"Extracted content preferences: {content_matches}")
                    return {
                        "preferences": content_matches,
                        "metadata": {}
                    }
                
                # Second fallback: look for quoted strings that are likely preferences (longer than 10 chars, contain spaces)
                all_quoted = re.findall(r'"([^"]+)"', response_text)
                likely_preferences = [
                    quote for quote in all_quoted 
                    if len(quote) > 10 and ' ' in quote and 
                    not quote.startswith('@') and  # Not a handle
                    'content' not in quote.lower() and  # Not a field name
                    'preferences' not in quote.lower() and  # Not a field name
                    'accounts' not in quote.lower()  # Not a field name
                ]
                
                if likely_preferences:
                    logger.info(f"Extracted likely preferences: {likely_preferences}")
                    return {
                        "preferences": likely_preferences[:5],  # Limit to 5 preferences
                        "metadata": {}
                    }
                
                # Final fallback: split by new lines or numbered list items
                lines = re.split(r'\n+|^\d+\.\s*', response_text)
                preferences = [line.strip().strip('"') for line in lines if line.strip() and len(line.strip()) > 10]
                logger.info(f"Final fallback parsing method resulted in: {preferences}")
                
                return {
                    "preferences": preferences[:5],  # Limit to 5 preferences
                    "metadata": {}
                }
            
        except Exception as e:
            logger.error(f"Error extracting preferences: {e}", exc_info=True)
            logger.error("Returning default preferences due to error")
            default_prefs = [
                "Technology news and updates",
                "Science discoveries and research",
                "Current events and news"
            ]
            logger.info(f"Using default preferences: {default_prefs}")
            return {
                "preferences": default_prefs,
                "metadata": {}
            }
    
    def suggest_content_topics(self, preferences: List[str], exclusions: List[str] = [], existing_topics: List[str] = []) -> List[Dict[str, Any]]:
        """
        Suggest content topics with proportions based on user preferences and exclusions.
        
        Args:
            preferences: List of content preference strings
            exclusions: List of content exclusion strings
            existing_topics: List of existing topic names to consider reusing for similar content
            
        Returns:
            List of content topic dictionaries with name, percentage, and color
        """
        logger.info(f"Starting content topic suggestion from {len(preferences)} preferences, {len(exclusions)} exclusions, and {len(existing_topics)} existing topics")
        
        if not self.openai_client:
            logger.warning("OpenAI client not configured, returning default topics")
            return _default_topics()
        
        try:
            # Convert preferences and exclusions to strings for prompt
            prefs_text = "\n".join([f"- {p}" for p in preferences])
            excls_text = "\n".join([f"- {e}" for e in exclusions]) if exclusions else "None"
            existing_topics_text = "\n".join([f"- {t}" for t in existing_topics]) if existing_topics else "None"
            
            # Create the prompt for OpenAI
            prompt = f"""
            I'll provide you with a user's content preferences and exclusions.
            Based on these, suggest specific content topics with percentage proportions for their feed.

            PREFERENCES:
            {prefs_text}

            EXCLUSIONS:
            {excls_text}

            EXISTING TOPICS FROM OTHER TIME PERIODS:
            {existing_topics_text}

            REQUIREMENTS:
            1. Suggest 2-6 specific content topics (e.g., "ML Papers" rather than just "Technology")
            2. Assign a percentage to each topic (must sum to 95%)
            3. Always include a "Discovery" category with 5% for content outside the specific categories (so total should be 100%)
            4. Exclude any topics mentioned in the exclusions (0%)
            5. Topics can be dominant but should be balanced when appropriate
            6. Make topics specific but not too specific, they should be around 2-3 words maximum
            7. If you find content that is very similar to an existing topic from the list above, use the exact same topic name for consistency

            Return the result as a JSON array of objects with name, percentage, and color fields.
            Each object should have this format: {{"name": "Topic Name", "percentage": 30}}
            Do not include any other text, just the JSON array.
            """
            
            logger.info("Prepared prompt for topic suggestion")
            logger.info(f"Prompt length: {len(prompt)} characters")
            
            # Log the full API request
            messages = [
                {"role": "system", "content": "You are a helpful assistant that suggests content topics based on user preferences."},
                {"role": "user", "content": prompt}
            ]
            logger.info(f"OpenAI API Request - Model: {config.MODEL_NAME}")
            
            # Call OpenAI API
            logger.info("Calling OpenAI API for topic suggestions...")
            response = self.openai_client.chat.completions.create(
                model=config.MODEL_NAME,
                messages=messages,
                temperature=0.7,
                max_tokens=500
            )
            
            # Extract the response text
            response_text = response.choices[0].message.content.strip()
            logger.info(f"Raw response text from topic suggestion: {response_text}")
            
            # Parse the response to extract the topics
            try:
                topics = json.loads(response_text)
                
                # Ensure topics is a list of dictionaries
                if not isinstance(topics, list):
                    logger.error("Response is not a list")
                    raise ValueError("Expected a list of topics")
                
                # Validate and format each topic
                available_colors = [
                    "bg-blue-500", "bg-green-500", "bg-purple-500", "bg-pink-500", 
                    "bg-amber-500", "bg-red-500", "bg-indigo-500", "bg-teal-500", 
                    "bg-orange-500", "bg-cyan-500", "bg-lime-500", "bg-emerald-500"
                ]
                
                # Add Discovery topic if not present
                has_discovery = any(topic.get("name", "").lower() == "discovery" for topic in topics)
                if not has_discovery:
                    topics.append({"name": "Discovery", "percentage": 5})
                
                # Normalize percentages to ensure they sum to 100%
                total_percentage = sum(topic.get("percentage", 0) for topic in topics)
                if total_percentage != 100:
                    logger.info(f"Normalizing percentages, current total: {total_percentage}")
                    scale_factor = 100 / total_percentage
                    for topic in topics:
                        topic["percentage"] = round(topic["percentage"] * scale_factor)
                    
                    # Check for rounding errors and adjust
                    new_total = sum(topic["percentage"] for topic in topics)
                    if new_total != 100:
                        diff = 100 - new_total
                        topics[0]["percentage"] += diff
                
                # Assign colors if not present
                for i, topic in enumerate(topics):
                    if "color" not in topic:
                        topic["color"] = available_colors[i % len(available_colors)]
                
                logger.info(f"Processed topics: {json.dumps(topics, indent=2)}")
                return topics
                
            except json.JSONDecodeError as e:
                logger.error(f"Failed to parse topics response as JSON: {e}")
                # Try to extract JSON from the text if it contains other content
                import re
                json_match = re.search(r'\[\s*{.+}\s*\]', response_text, re.DOTALL)
                if json_match:
                    try:
                        topics = json.loads(json_match.group(0))
                        logger.info(f"Extracted JSON using regex: {json.dumps(topics, indent=2)}")
                        return topics
                    except json.JSONDecodeError:
                        logger.error("Failed to parse extracted JSON")
            
            logger.error("Returning default topics due to parsing error")
            return _default_topics()
            
        except Exception as e:
            logger.error(f"Error suggesting topics: {e}", exc_info=True)
            return _default_topics()
    
    def generate_suggestions_from_likes(self, user, liked_posts, user_preferences=None):
        """
        Generate suggestions based on user likes and preferences.
        
        Args:
            user: User object
            liked_posts: List of liked posts
            user_preferences: User's existing preferences (optional)
            
        Returns:
            List of suggestion objects
        """
        logger.info(f"Generating suggestions for user {user.did} based on {len(liked_posts)} liked posts")
        
        # Extract existing preferences, exclusions, and topic names if available
        existing_preferences = []
        existing_exclusions = []
        existing_topic_names = []
        
        if user_preferences:
            for pref in user_preferences.get('preferences', []):
                existing_preferences.append(pref.get('content', ''))
                
            for excl in user_preferences.get('exclusions', []):
                existing_exclusions.append(excl.get('content', ''))
                
            for prop in user_preferences.get('proportions', []):
                if 'contentTypes' in prop:
                    for content_type in prop.get('contentTypes', []):
                        if 'name' in content_type and content_type['name'] not in existing_topic_names:
                            existing_topic_names.append(content_type['name'])
                elif 'name' in prop and prop['name'] not in existing_topic_names:
                    existing_topic_names.append(prop['name'])
                    
        # Concatenate liked posts text for analysis
        liked_content = ""
        for post in liked_posts:
            if 'text' in post:
                liked_content += post['text'] + "\n\n"
        
        # Determine if we have enough content to analyze
        if len(liked_content.strip()) < 50:
            logger.warning(f"Not enough content in liked posts to generate meaningful suggestions")
            return self._generate_generic_suggestions()
        
        try:
            if not self.openai_client:
                logger.warning("OpenAI client not configured, returning generic suggestions")
                return self._generate_generic_suggestions()
            
            # Create suggestions through OpenAI
            suggestions = []
            
            # 1. First suggestion: New content preference based on liked posts
            logger.info("Creating content preference suggestion from liked posts")
            
            pref_prompt = f"""
            I'll provide you with content a user has liked on social media.
            Based on this content, suggest ONE specific content preference 
            that would help curate similar content in their feed.
            This should be something the user is not already interested in 
            based on their existing preferences.
            
            CONTENT LIKED BY USER:
            {liked_content[:1000]}
            
            EXISTING PREFERENCES:
            {', '.join(existing_preferences) if existing_preferences else 'None'}
            
            DETAILED GUIDELINES FOR PREFERENCE GENERATION:
            
            PREFERENCE QUALITY:
            - Write a detailed, specific description of content types and quality levels
            - The preference should be a complete sentence explaining the type of content, context, and quality expected
            - Be specific about format, depth, and context (e.g., "research papers with detailed methodology" vs just "research")
            - Include qualitative descriptors like "high-quality", "in-depth", "professional", "educational", "detailed"
            - Specify the type of content format when relevant (news, tutorials, discussions, reviews, etc.)
            - Make the preference actionable for content filtering and curation
            
            EXAMPLES OF GOOD PREFERENCES:
            - "Educational programming tutorials with step-by-step code examples, best practices, and real-world applications"
            - "Professional design inspiration including detailed case studies, creative processes, and industry insights from experienced designers"
            - "High-quality pet photos and videos with heartwarming stories, care tips, and educational content about animal welfare"
            - "In-depth climate science research with peer-reviewed studies, data visualization, and expert analysis of environmental trends"
            - "Breaking news and political analysis with fact-based reporting, expert commentary, and comprehensive context"
            
            EXAMPLES OF BAD PREFERENCES (too generic):
            - "Technology news" (not specific enough)
            - "Science content" (no context or quality indicators)
            - "Entertainment stuff" (vague and unhelpful)
            - "Posts about cats" (too simple, no depth)
            
            Respond with a single specific content preference as a string.
            It should be a detailed sentence describing content the user might want to see.
            Don't include any formatting, just the text of the preference.
            """
            
            preference_response = self.openai_client.chat.completions.create(
                model=config.MODEL_NAME,
                messages=[
                    {"role": "system", "content": "You are a helpful assistant that suggests content preferences based on user activity."},
                    {"role": "user", "content": pref_prompt}
                ],
                temperature=0.7,
                max_tokens=100
            )
            
            suggested_preference = preference_response.choices[0].message.content.strip()
            logger.info(f"Suggested preference: {suggested_preference}")
            
            # Create the preference suggestion object
            if suggested_preference and len(suggested_preference) > 10:
                pref_suggestion = {
                    "id": f"suggestion_{hash(suggested_preference) % 10000}",
                    "type": "preference",
                    "data": {
                        "content": suggested_preference
                    }
                }
                suggestions.append(pref_suggestion)
            
            # 2. Second suggestion: Content exclusion based on patterns or outliers in liked content
            logger.info("Creating content exclusion suggestion")
            
            excl_prompt = f"""
            I'll provide you with content a user has liked on social media.
            Based on this content, suggest ONE type of content the user might want to EXCLUDE
            from their feed to improve their experience.
            This should be something disruptive or not aligned with their interests.
            
            CONTENT LIKED BY USER:
            {liked_content[:1000]}
            
            EXISTING EXCLUSIONS:
            {', '.join(existing_exclusions) if existing_exclusions else 'None'}
            
            DETAILED GUIDELINES FOR EXCLUSION GENERATION:
            
            EXCLUSION QUALITY:
            - Write a detailed, specific description of content types they want to avoid
            - Each exclusion should clearly define what to filter out and why
            - Be specific about context to avoid over-filtering (e.g., "political debates" vs "all political content")
            - Include smart inferences based on their interests to improve feed quality
            - Make exclusions actionable for content filtering without being too broad
            
            EXAMPLES OF GOOD EXCLUSIONS:
            - "Basic beginner tutorials, introductory content, or simplified explanations meant for newcomers to the field"
            - "Promotional posts, product advertisements, sponsored content, or marketing material"
            - "Off-topic personal updates, lifestyle content, or social media drama unrelated to their interests"
            - "Low-quality memes, spam posts, or content without educational or informational value"
            - "Negative news stories, doom-scrolling content, or overly pessimistic discussions that don't offer solutions"
            
            EXAMPLES OF BAD EXCLUSIONS (too broad or generic):
            - "Political content" (too broad, might exclude valuable analysis)
            - "Social media posts" (too general and unhelpful)
            - "News" (eliminates important information)
            - "Entertainment" (too vague and might exclude quality content)
            
            Respond with a single specific content exclusion as a string.
            It should be a detailed sentence describing content the user might want to avoid.
            Don't include any formatting, just the text of the exclusion.
            """
            
            exclusion_response = self.openai_client.chat.completions.create(
                model=config.MODEL_NAME,
                messages=[
                    {"role": "system", "content": "You are a helpful assistant that suggests content filtering options based on user activity."},
                    {"role": "user", "content": excl_prompt}
                ],
                temperature=0.7,
                max_tokens=100
            )
            
            suggested_exclusion = exclusion_response.choices[0].message.content.strip()
            logger.info(f"Suggested exclusion: {suggested_exclusion}")
            
            # Create the exclusion suggestion object
            if suggested_exclusion and len(suggested_exclusion) > 10:
                excl_suggestion = {
                    "id": f"suggestion_{hash(suggested_exclusion) % 10000}",
                    "type": "exclusion",
                    "data": {
                        "content": suggested_exclusion
                    }
                }
                suggestions.append(excl_suggestion)
            
            # 3. Third suggestion: Content proportion adjustment
            logger.info("Creating content proportion suggestion")
            
            # Get existing content types if available
            existing_content_types = []
            
            if user_preferences and 'proportions' in user_preferences and user_preferences['proportions']:
                proportion = user_preferences['proportions'][0]
                if 'contentTypes' in proportion:
                    existing_content_types = proportion['contentTypes']
                else:
                    existing_content_types = [proportion]
            
            # If no existing content types, we can't make a good suggestion
            if not existing_content_types:
                logger.info("No existing content types to adjust proportions for")
            else:
                # Find the content type that best matches the liked content 
                # and suggest increasing its proportion
                
                content_types_prompt = f"""
                I'll provide you with content a user has liked on social media
                and a list of content type categories with their current percentages.
                
                Based on the liked content, identify ONE category that should have its
                percentage INCREASED to better match the user's interests.
                
                CONTENT LIKED BY USER:
                {liked_content[:1000]}
                
                CURRENT CONTENT TYPE PROPORTIONS:
                {', '.join([f"{ct.get('name', 'Unknown')}: {ct.get('percentage', 0)}%" for ct in existing_content_types])}
                
                Respond with just the name of the content type that should be increased.
                Use the exact name from the list above. Don't add any explanation.
                """
                
                proportion_response = self.openai_client.chat.completions.create(
                    model=config.MODEL_NAME,
                    messages=[
                        {"role": "system", "content": "You are a helpful assistant that suggests content proportion adjustments based on user activity."},
                        {"role": "user", "content": content_types_prompt}
                    ],
                    temperature=0.3,
                    max_tokens=50
                )
                
                content_type_to_increase = proportion_response.choices[0].message.content.strip()
                logger.info(f"Suggested content type to increase: {content_type_to_increase}")
                
                # Find the content type in the existing list
                content_type_id = None
                current_percentage = 0
                
                for ct in existing_content_types:
                    if ct.get('name', '').lower() == content_type_to_increase.lower():
                        content_type_id = ct.get('id')
                        current_percentage = ct.get('percentage', 0)
                        break
                
                # If we found the content type, create a suggestion
                if content_type_id:
                    # Calculate new percentage (increase by 5-15% depending on current value)
                    increase_amount = min(15, max(5, int(current_percentage * 0.2)))
                    new_percentage = current_percentage + increase_amount
                    
                    logger.info(f"Suggesting increase of {content_type_to_increase} from {current_percentage}% to {new_percentage}%")
                    
                    proportion_suggestion = {
                        "id": f"suggestion_{hash(content_type_to_increase) % 10000}",
                        "type": "proportion",
                        "data": {
                            "contentTypeId": content_type_id,
                            "contentTypeName": content_type_to_increase,
                            "currentPercentage": current_percentage,
                            "newPercentage": new_percentage,
                            "action": "increase"
                        }
                    }
                    suggestions.append(proportion_suggestion)
            
            return suggestions
        
        except Exception as e:
            logger.error(f"Error generating suggestions from likes: {e}", exc_info=True)
            return self._generate_generic_suggestions()
    
    def _generate_generic_suggestions(self):
        """Generate generic suggestions when personalized ones can't be created."""
        logger.debug("Generating generic (non-personalised) suggestions")
        
        current_time = datetime.now(timezone.utc).isoformat()
        suggestions = [
            {
                "id": "generic_add_1",
                "action": "add",
                "content": "Technology news and updates about AI and innovation",
                "importance": 1,
                "createdAt": current_time,
                "source": "system",
                "description": "Add content to see: Technology news and updates about AI and innovation"
            },
            {
                "id": "generic_add_2",
                "action": "add",
                "content": "Photography and visual arts",
                "importance": 1,
                "createdAt": current_time,
                "source": "system",
                "description": "Add content to see: Photography and visual arts"
            },
            {
                "id": "generic_avoid_1",
                "action": "add",
                "content": "Explicit or violent content",
                "importance": -1,
                "createdAt": current_time,
                "source": "system",
                "description": "Add content to avoid: Explicit or violent content"
            }
        ]
        
        return suggestions
    
    def _generate_feedback_guidance(self, existing_preferences=None, existing_exclusions=None):
        """Generate guidance suggestions to teach users how to provide feedback via DMs."""
        logger.debug("Generating feedback guidance suggestions")
        
        current_time = datetime.now(timezone.utc).isoformat()
        suggestions = []
        
        # Always suggest a basic add example
        suggestions.append({
            "id": "guidance_add_1",
            "action": "add",
            "content": "Send me a message like: 'I want to see more tech news'",
            "importance": 1,
            "createdAt": current_time,
            "source": "system",
            "description": "How to request more content",
            "details": "You can DM our Bluesky account with specific content you'd like to see more of in your feed."
        })
        
        # Add an avoid example
        suggestions.append({
            "id": "guidance_avoid_1",
            "action": "add",
            "content": "Send me a message like: 'Please avoid showing me sports content'",
            "importance": -1,
            "createdAt": current_time,
            "source": "system",
            "description": "How to avoid content",
            "details": "You can tell us what content you'd prefer not to see in your feed."
        })
        
        # Only add modify/delete examples if there are existing preferences
        if existing_preferences and len(existing_preferences) > 0:
            # Find a preference to use as an example
            example_pref = existing_preferences[0]
            example_content = example_pref.get('content', 'your existing preference')
            
            suggestions.append({
                "id": "guidance_modify_1",
                "action": "modify",
                "content": f"Send me a message like: 'Change my preference for {example_content}'",
                "importance": 1,
                "createdAt": current_time,
                "source": "system",
                "targetId": example_pref.get('id', '1'),
                "originalContent": example_content,
                "originalImportance": 1,
                "description": "How to modify preferences",
                "details": "You can ask us to update your existing preferences."
            })
            
            suggestions.append({
                "id": "guidance_delete_1",
                "action": "delete",
                "content": f"Send me a message like: 'Remove my preference for {example_content}'",
                "importance": 0,
                "createdAt": current_time,
                "source": "system",
                "targetId": example_pref.get('id', '1'),
                "description": "How to remove preferences",
                "details": "You can ask us to delete preferences you no longer want."
            })
        
        return suggestions
    
    def fetch_user_likes(self, user_did, limit=10):
        """
        Fetch a user's liked posts from Bluesky.
        
        Args:
            user_did: The DID of the user
            limit: Maximum number of likes to fetch
            
        Returns:
            List of dictionaries containing post text and author
        """
        # Store the current user DID for use in _generate_generic_suggestions
        self.current_user_did = user_did
        
        logger.info(f"Fetching likes for user: {user_did}")
        logger.info(f"User DID format: {user_did[:10]}...{user_did[-10:] if len(user_did) > 20 else user_did}")
        
        try:
            from server.bsky_client import pds_xrpc_get

            # Try OAuth first (user's own tokens)
            oauth_resp = None
            try:
                oauth_resp = pds_xrpc_get(user_did, "app.bsky.feed.get_actor_likes", {"actor": user_did, "limit": str(limit)})
            except Exception as e:
                logger.warning(f"OAuth XRPC call failed for likes, falling back to SDK: {e}")

            if oauth_resp is not None:
                feed = oauth_resp.get("feed", [])
                if not feed:
                    logger.warning(f"No likes found for user {user_did}")
                    return []
                logger.info(f"Found {len(feed)} liked posts via OAuth for {user_did}")
                liked_posts = []
                for item in feed:
                    post = item.get("post", {})
                    record = post.get("record", {})
                    author = post.get("author", {})
                    liked_posts.append({
                        "text": record.get("text", ""),
                        "author": author.get("handle", "unknown"),
                    })
                return liked_posts

            # Fall back to SDK client (app password)
            try:
                client = get_authenticated_client()
            except Exception as e:
                logger.error(f"Failed to get Bluesky client: {e}")
                return []

            logger.info(f"Fetching likes via SDK client for actor: {user_did}")
            likes_response = client.app.bsky.feed.get_actor_likes(params={'actor': user_did, 'limit': limit})

            if not likes_response or not hasattr(likes_response, 'feed') or len(likes_response.feed) == 0:
                logger.warning(f"No likes found for user {user_did}")
                return []

            liked_posts = []
            for like_item in likes_response.feed:
                if hasattr(like_item, 'post') and hasattr(like_item.post, 'record'):
                    post_text = like_item.post.record.text if hasattr(like_item.post.record, 'text') else ""
                    author = like_item.post.author.handle if hasattr(like_item.post, 'author') else "unknown"
                    liked_posts.append({"text": post_text, "author": author})

            logger.info(f"Extracted {len(liked_posts)} post texts from likes")
            return liked_posts

        except Exception as e:
            logger.error(f"Error fetching user likes: {e}", exc_info=True)
            return []

    def fetch_conversations_with_user(self, user_did):
        """
        Fetch conversations between our account and a specific user.
        
        Args:
            user_did: The DID of the user to find conversations with
            
        Returns:
            List of messages from the conversation with that user
        """
        try:
            client = get_authenticated_client()
            dm_client = client.with_bsky_chat_proxy()
            convo_list = dm_client.chat.bsky.convo.list_convos()
            
            # Find the conversation with the target user
            target_convo = None
            if hasattr(convo_list, 'convos'):
                for convo in convo_list.convos:
                    for member in getattr(convo, 'members', []):
                        if member.did == user_did:
                            target_convo = convo
                            break
                    if target_convo:
                        break
            
            if not target_convo:
                logger.debug(f"No conversation found with user {user_did}")
                return []
            
            convo_id = getattr(target_convo, 'id', None)
            if not convo_id:
                logger.warning("Found conversation but it has no ID")
                return []
            
            messages_response = dm_client.chat.bsky.convo.get_messages(
                params={"convoId": convo_id, "limit": 50}
            )
            
            # Only include messages from the target user
            dm_messages = []
            for msg in getattr(messages_response, 'messages', []):
                msg_author_did = getattr(getattr(msg, 'sender', None), 'did', None)
                if msg_author_did == user_did:
                    dm_messages.append({
                        "text": getattr(msg, 'text', ''),
                        "sentAt": getattr(msg, 'sent_at', None),
                    })
            
            logger.info(f"Found {len(dm_messages)} DM messages from user {user_did}")
            return dm_messages
            
        except Exception as e:
            logger.error(f"Error fetching conversations with user {user_did}: {e}", exc_info=True)
            return []

    def generate_suggestions_from_dms(self, user, dm_messages, user_preferences=None):
        """
        Generate suggestions based on user's DMs.
        
        Args:
            user: User object
            dm_messages: List of DM messages
            user_preferences: User's existing preferences (optional)
            
        Returns:
            List of suggestion objects
        """
        logger.info(f"Generating DM-based suggestions for {user.did} from {len(dm_messages)} messages")
        
        # Extract existing preferences, exclusions, and topic names if available
        existing_preferences = []
        existing_exclusions = []
        
        if user_preferences:
            for pref in user_preferences.get('preferences', []):
                existing_preferences.append({
                    "id": pref.get('id', ''),
                    "content": pref.get('content', ''),
                    "importance": 1  # Default positive importance for preferences
                })
            
            for excl in user_preferences.get('exclusions', []):
                existing_exclusions.append({
                    "id": excl.get('id', ''),
                    "content": excl.get('content', ''),
                    "importance": -1  # Default negative importance for exclusions
                })
        
        logger.debug(f"User has {len(existing_preferences)} existing preferences, {len(existing_exclusions)} exclusions")
                
        # Concatenate DM messages text for analysis
        dm_content = ""
        for message in dm_messages:
            if 'text' in message:
                dm_content += message['text'] + "\n\n"
        
        if len(dm_content.strip()) < 50:
            logger.info(f"DM content too short ({len(dm_content.strip())} chars) — returning generic suggestions")
            return self._generate_generic_suggestions()
        
        try:
            if not self.openai_client:
                logger.warning("OpenAI client not configured, returning generic suggestions")
                return self._generate_generic_suggestions()
            
            # Create suggestions through OpenAI
            suggestions = []
            
            # Analyze DM messages for all suggestion types (add/modify/delete)
            
            # Format existing preferences for the prompt
            existing_prefs_formatted = []
            for pref in existing_preferences:
                importance = "like" if pref.get('importance', 0) > 0 else "avoid"
                existing_prefs_formatted.append(f"ID: {pref['id']}, Content: {pref['content']}, Type: {importance}")
            
            for excl in existing_exclusions:
                existing_prefs_formatted.append(f"ID: {excl['id']}, Content: {excl['content']}, Type: avoid")
            
            analysis_prompt = f"""
            I'll provide you with feedback a user has sent via direct messages.
            Based on this feedback, identify whether the user wants to:
            1. ADD new content preferences
            2. MODIFY existing preferences
            3. DELETE existing preferences
            
            For each intent, provide the details in the following formats:
            
            For ADD:
            - Content: [what content the user wants to see or avoid]
            - Importance: [number from -2 to 2, where:
              -2 = strongly avoid
              -1 = avoid
              1 = want to see
              2 = strongly want to see]
            
            For MODIFY:
            - Target ID: [ID of the preference to modify, from the list below]
            - New Content: [new content description]
            - New Importance: [number from -2 to 2, as above]
            
            For DELETE:
            - Target ID: [ID of the preference to delete, from the list below]
            
            INTERPRETATION GUIDELINES:
            - For ADD: Look for phrases like "I want to see", "show me", "interested in", "avoid", "don't show"
            - For MODIFY: Look for phrases like "change", "update", "instead of", referring to existing preferences
            - For DELETE: Look for phrases like "remove", "delete", "no longer interested in"
            - If the user mentions a preference but doesn't specify an importance level, use context to determine it
            - Consider the user's sentiment and tone when determining importance levels
            
            USER FEEDBACK:
            {dm_content[:1500]}
            
            EXISTING PREFERENCES:
            {chr(10).join(existing_prefs_formatted) if existing_prefs_formatted else "None"}
            
            Respond with a JSON object containing arrays of add, modify, and delete suggestions:
            ```json
            {{
              "add": [
                {{"content": "string", "importance": number}}
              ],
              "modify": [
                {{"targetId": "string", "newContent": "string", "newImportance": number}}
              ],
              "delete": [
                {{"targetId": "string"}}
              ]
            }}
            ```
            Only include non-empty arrays. If there are no suggestions of a particular type, omit that key.
            """
            
            logger.debug(f"DM analysis prompt length: {len(analysis_prompt)} chars")
            
            try:
                analysis_response = self.openai_client.chat.completions.create(
                    model=config.MODEL_NAME,
                    messages=[
                        {"role": "system", "content": "You are a helpful assistant that analyzes user feedback to generate content preference suggestions."},
                        {"role": "user", "content": analysis_prompt}
                    ],
                    temperature=0.5,
                    response_format={"type": "json_object"},
                    max_tokens=800
                )
                
                suggestion_json = analysis_response.choices[0].message.content.strip()
                logger.debug(f"DM analysis response: {suggestion_json[:200]}")
                
                # Parse the response
                try:
                    suggestions_data = json.loads(suggestion_json)
                    current_time = datetime.now(timezone.utc).isoformat()
                    
                    # Process ADD suggestions
                    if "add" in suggestions_data and suggestions_data["add"]:
                        for add_item in suggestions_data["add"]:
                            content = add_item.get("content", "")
                            importance = add_item.get("importance", 1)
                            
                            # Validate importance value
                            if importance not in [-2, -1, 1, 2]:
                                importance = 1 if importance > 0 else -1
                            
                            suggestion_id = f"suggestion_{hash(content) % 10000}"
                            
                            action_description = "Add content to "
                            if importance >= 1:
                                action_description += "see: "
                            else:
                                action_description += "avoid: "
                                
                            suggestion = {
                                "id": suggestion_id,
                                "action": "add",
                                "content": content,
                                "importance": importance,
                                "createdAt": current_time,
                                "source": "dm",
                                "description": action_description + content  # Keep description for backward compatibility
                            }
                            suggestions.append(suggestion)
                    
                    # Process MODIFY suggestions
                    if "modify" in suggestions_data and suggestions_data["modify"]:
                        for modify_item in suggestions_data["modify"]:
                            target_id = modify_item.get("targetId", "")
                            new_content = modify_item.get("newContent", "")
                            new_importance = modify_item.get("newImportance", 1)
                            
                            # Validate importance value
                            if new_importance not in [-2, -1, 1, 2]:
                                new_importance = 1 if new_importance > 0 else -1
                            
                            # Find original content
                            original_content = ""
                            original_importance = 0
                            for pref in existing_preferences + existing_exclusions:
                                if pref["id"] == target_id:
                                    original_content = pref["content"]
                                    original_importance = pref["importance"]
                                    break
                            
                            suggestion_id = f"suggestion_modify_{hash(new_content) % 10000}"
                            
                            suggestion = {
                                "id": suggestion_id,
                                "action": "modify",
                                "content": new_content,
                                "importance": new_importance,
                                "createdAt": current_time,
                                "source": "dm",
                                "targetId": target_id,
                                "originalContent": original_content,
                                "originalImportance": original_importance,
                                "description": f"Modify content: '{original_content}' to '{new_content}'"  # Keep description for backward compatibility
                            }
                            suggestions.append(suggestion)
                    
                    # Process DELETE suggestions
                    if "delete" in suggestions_data and suggestions_data["delete"]:
                        for delete_item in suggestions_data["delete"]:
                            target_id = delete_item.get("targetId", "")
                            
                            # Find content being deleted
                            content_to_delete = ""
                            for pref in existing_preferences + existing_exclusions:
                                if pref["id"] == target_id:
                                    content_to_delete = pref["content"]
                                    break
                            
                            suggestion_id = f"suggestion_delete_{hash(target_id) % 10000}"
                            
                            suggestion = {
                                "id": suggestion_id,
                                "action": "delete",
                                "content": content_to_delete,  # Store the content being deleted for reference
                                "importance": 0,  # Not relevant for deletion
                                "createdAt": current_time,
                                "source": "dm",
                                "targetId": target_id,
                                "description": f"Remove content: '{content_to_delete}'"  # Keep description for backward compatibility
                            }
                            suggestions.append(suggestion)
                            
                except json.JSONDecodeError as e:
                    logger.error(f"Failed to parse DM analysis response as JSON: {e}")
                    suggestions = self._generate_generic_suggestions()
            
            except Exception as e:
                logger.error(f"OpenAI DM suggestion generation error: {e}")
                suggestions = self._generate_generic_suggestions()
            
            if not suggestions:
                suggestions = self._generate_generic_suggestions()
                
            logger.info(f"Generated {len(suggestions)} DM-based suggestions")
            return suggestions
            
        except Exception as e:
            logger.error(f"Error in DM suggestion generation: {e}", exc_info=True)
            return self._generate_generic_suggestions()

# Create a singleton instance
eliciter = EliciterAgent()

def get_preferences(follows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Extract content preferences from user follows.
    
    Args:
        follows: List of follows with did, handle, and displayName
        
    Returns:
        Dictionary containing preferences and metadata
    """
    logger.info(f"get_preferences called with {len(follows)} follows")
    logger.info(f"Sample follows data: {json.dumps(follows[:2], indent=2) if follows else 'No follows provided'}")
    
    result = eliciter.extract_preferences(follows)
    
    logger.info(f"Extracted result: {json.dumps(result, indent=2)}")
    return result

def suggest_topics(preferences: List[str], exclusions: List[str] = [], existing_topics: List[str] = []) -> List[Dict[str, Any]]:
    """
    Suggest content topics with proportions based on preferences and exclusions.
    
    Args:
        preferences: List of content preference strings
        exclusions: List of content exclusion strings
        existing_topics: List of existing topic names to consider reusing for similar content
        
    Returns:
        List of content topic dictionaries with name, percentage, and color
    """
    logger.info(f"suggest_topics called with {len(preferences)} preferences, {len(exclusions)} exclusions, and {len(existing_topics)} existing topics")
    
    topics = eliciter.suggest_content_topics(preferences, exclusions, existing_topics)
    
    logger.info(f"Suggested topics: {json.dumps(topics, indent=2)}")
    return topics

def get_suggestions_from_likes(user_did):
    """
    Generate suggestions based on a user's direct messages.
    
    Args:
        user_did: The DID of the user
        
    Returns:
        List of suggestion dictionaries in the new format (action, content, importance)
    """
    logger.info(f"get_suggestions_from_likes called for user {user_did} (using DMs)")
    
    try:
        from server.database import User, UserPreferences, OAuthSession

        if not user_did.startswith('did:'):
            logger.warning(f"User DID may not be in correct format: {user_did}")
        
        user = User.get_or_none(User.did == user_did)
        if not user:
            logger.warning(f"User not found in database: {user_did}")
            return eliciter._generate_generic_suggestions()
        
        if not eliciter.openai_client:
            logger.warning("OpenAI client not configured — returning generic suggestions")
            return eliciter._generate_generic_suggestions()
        
        has_oauth = OAuthSession.get_or_none(OAuthSession.did == user_did) is not None
        has_app_pw = bool(config.USER_HANDLE and config.USER_PASSWORD)
        if not has_oauth and not has_app_pw:
            logger.warning("No Bluesky credentials available — returning generic suggestions")
            return eliciter._generate_generic_suggestions()
        
        dm_messages = eliciter.fetch_conversations_with_user(user_did)
        
        # Load existing preferences
        existing_preferences = []
        existing_exclusions = []
        user_prefs = None
        try:
            user_prefs_obj = UserPreferences.get_or_none(UserPreferences.user == user)
            if user_prefs_obj:
                user_prefs = user_prefs_obj.get_preferences()
                existing_preferences = user_prefs.get('preferences', [])
                existing_exclusions = user_prefs.get('exclusions', [])
        except Exception as e:
            logger.error(f"Error fetching user preferences: {e}")
        
        if not dm_messages:
            logger.info(f"No DM messages found for {user_did} — returning feedback guidance")
            return eliciter._generate_feedback_guidance(existing_preferences, existing_exclusions)
        
        logger.info(f"Fetched {len(dm_messages)} DM messages for {user_did}")
        suggestions = eliciter.generate_suggestions_from_dms(user, dm_messages, user_prefs)
        
        if not suggestions:
            return eliciter._generate_generic_suggestions()
        
        # Normalise to new format (action, content, importance)
        formatted_suggestions = []
        for suggestion in suggestions:
            if 'action' in suggestion and 'content' in suggestion and 'importance' in suggestion:
                formatted_suggestions.append(suggestion)
            elif 'type' in suggestion and 'data' in suggestion:
                # Legacy format conversion
                logger.debug("Converting legacy suggestion format")
                importance = 1 if suggestion['type'] == 'preference' else -1
                action_label = "see" if importance > 0 else "avoid"
                formatted_suggestions.append({
                    "id": suggestion.get('id', f"suggestion_{hash(suggestion['data']['content']) % 10000}"),
                    "action": "add",
                    "content": suggestion['data']['content'],
                    "importance": importance,
                    "createdAt": suggestion.get('createdAt', datetime.now(timezone.utc).isoformat()),
                    "source": "dm",
                    "description": f"Add content to {action_label}: {suggestion['data']['content']}"
                })
        
        logger.info(f"Returning {len(formatted_suggestions)} suggestions for {user_did}")
        return formatted_suggestions
        
    except Exception as e:
        logger.error(f"Error getting suggestions for {user_did}: {e}", exc_info=True)
        return eliciter._generate_generic_suggestions() 