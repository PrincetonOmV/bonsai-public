"""
Feed ranking module for email digest using Weighted Borda Count.
"""
import logging
import math
import re
import traceback
import unicodedata
from typing import List, Dict, Any, Optional
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import pytz

logger = logging.getLogger(__name__)

def _is_english_post(post: Dict[str, Any], threshold: float = 0.5) -> bool:
    """True if at least `threshold` of alphabetic characters are Latin script."""
    text = (post.get('text', '') or '').strip()
    if not text:
        return True
    latin = 0
    non_latin = 0
    for ch in text:
        if ch.isalpha():
            cat = unicodedata.category(ch)
            try:
                name = unicodedata.name(ch, '')
                if name.startswith('LATIN'):
                    latin += 1
                else:
                    non_latin += 1
            except ValueError:
                non_latin += 1
    total = latin + non_latin
    if total == 0:
        return True
    return (latin / total) >= threshold


def rank_posts_by_recency(posts: List[Dict[str, Any]]) -> List[tuple]:
    """Rank posts by recency. Returns (post, rank) tuples where rank 1 = newest."""
    try:
        posts_with_time = []
        for post in posts:
            timestamp = post.get('created_at', '') or post.get('indexed_at', '')
            posts_with_time.append((post, timestamp))

        posts_with_time.sort(key=lambda x: x[1], reverse=True)

        ranked_posts = []
        for rank, (post, timestamp) in enumerate(posts_with_time, 1):
            ranked_posts.append((post, rank))
        
        return ranked_posts
    except Exception as e:
        return []


def rank_posts_by_engagement(posts: List[Dict[str, Any]], min_engagement: int = 0, normalize_by_followers: bool = True) -> List[tuple]:
    """Rank posts by engagement, optionally normalized by follower count"""
    try:
        engagement_posts = []

        for post in posts:
            likes = 0
            reposts = 0
            replies = 0

            stats = post.get('stats', {})
            if isinstance(stats, dict):
                likes = stats.get('likes', 0) or 0
                reposts = stats.get('reposts', 0) or 0
                replies = stats.get('replies', 0) or 0
            else:
                stats = {}

            # Fallback to top-level fields — check key existence, not value,
            # since a post can legitimately have 0 likes but still have reposts/replies
            if not isinstance(stats, dict) or 'likes' not in stats:
                likes = post.get('like_count', 0) or 0
            if not isinstance(stats, dict) or 'reposts' not in stats:
                reposts = post.get('repost_count', 0) or 0
            if not isinstance(stats, dict) or 'replies' not in stats:
                replies = post.get('reply_count', 0) or 0

            # Direct attribute access fallback (Bluesky API objects)
            if likes == 0 and hasattr(post, 'like_count'):
                attr_likes = getattr(post, 'like_count', 0) or 0
                if attr_likes > 0:
                    likes = attr_likes
            if reposts == 0 and hasattr(post, 'repost_count'):
                attr_reposts = getattr(post, 'repost_count', 0) or 0
                if attr_reposts > 0:
                    reposts = attr_reposts
            if replies == 0 and hasattr(post, 'reply_count'):
                attr_replies = getattr(post, 'reply_count', 0) or 0
                if attr_replies > 0:
                    replies = attr_replies

            likes = int(likes) if likes is not None else 0
            reposts = int(reposts) if reposts is not None else 0
            replies = int(replies) if replies is not None else 0

            raw_engagement_score = likes + (reposts * 3) + (replies * 2)

            # Normalize by log(followers + 100) to dampen large-account dominance
            engagement_score = raw_engagement_score
            if normalize_by_followers:
                author = post.get('author', {})
                followers_count = 0
                if isinstance(author, dict):
                    followers_count = author.get('followers_count', 0) or 0

                if followers_count > 0:
                    normalizer = math.log(followers_count + 100, 10)
                    engagement_score = raw_engagement_score / normalizer
                    logger.debug(f"Post normalized: raw={raw_engagement_score}, followers={followers_count}, normalized={engagement_score:.2f}")

            if raw_engagement_score >= min_engagement:
                engagement_posts.append((post, engagement_score, likes, reposts, replies, raw_engagement_score))

        engagement_posts.sort(key=lambda x: x[1], reverse=True)

        ranked_posts = []
        for rank, (post, score, likes, reposts, replies, raw_score) in enumerate(engagement_posts, 1):
            ranked_posts.append((post, rank, score))

        return ranked_posts
    except Exception as e:
        logger.error(traceback.format_exc())
        return []


def extract_topic_from_post(post: Dict[str, Any]) -> str:
    """Extract a short topic label from post text (hashtag or first few words)."""
    try:
        text = post.get('text', '') or ''
        if not text:
            return "General content"
        
        topic = text[:50].strip()
        if len(text) > 50:
            topic += "..."
        
        words = text.split()
        if len(words) > 0:
            hashtags = [w for w in words if w.startswith('#')]
            if hashtags:
                return hashtags[0].replace('#', '').title()

            if len(words) >= 3:
                return ' '.join(words[:3]).title()
            else:
                return ' '.join(words).title()
        
        return topic
    except Exception as e:
        logger.warning(f"Error extracting topic: {str(e)}")
        return "General content"


def _apply_source_diversity(borda_scores, limit, user_preferences=None):
    """Guarantee minimum representation from each source, then fill by Borda score."""
    if not borda_scores or limit is None or limit <= 0:
        return borda_scores

    # Extract excluded category keywords from user preference exclusion text
    excluded_cats = set()
    if user_preferences:
        for excl in user_preferences.get('exclusions', []):
            if not excl.get('enabled', True):
                continue
            content = (excl.get('content', '') or '').lower()
            _all_cats = [
                'Tech', 'AI', 'Science', 'Research', 'Space', 'Climate',
                'Art', 'Music', 'Film', 'Design', 'Photography',
                'Politics', 'News', 'Law', 'Activism', 'Social Justice',
                'Humor', 'Comedy', 'Culture', 'Media',
                'Sports', 'Nature', 'Health', 'Fitness',
                'Pets', 'Animals', 'Travel',
                'Gaming', 'Books', 'Education', 'History', 'Philosophy',
                'Finance', 'Career',
                'Food', 'DIY', 'Lifestyle',
                'Community', 'Parenting', 'Relationships',
            ]
            for cat in _all_cats:
                if cat.lower() in content:
                    excluded_cats.add(cat)
    if excluded_cats:
        logger.info(f"Excluded categories from preferences: {excluded_cats}")

    def _post_matches_exclusion(post):
        """True if all of the post's categories are excluded."""
        if not excluded_cats:
            return False
        cats = [c.strip() for c in (post.get('_category') or '').split(',') if c.strip()]
        if not cats:
            return False
        return all(c in excluded_cats for c in cats)

    def _is_low_quality(post):
        """True for very short posts with no media."""
        text = (post.get('text') or '').strip()
        words = text.split()
        if len(words) <= 2:
            has_media = post.get('images') or post.get('embed') or post.get('videos')
            if not has_media:
                return True
        return False

    source_buckets = defaultdict(list)
    for item in borda_scores:
        post = item[0]
        source = post.get('_source') or {}
        source_key = (source.get('type', 'unknown'), source.get('index', 0))
        source_buckets[source_key].append(item)

    num_sources = len(source_buckets)
    if num_sources <= 1:
        return borda_scores[:limit]

    min_per_source = max(1, limit // num_sources)
    selected = []
    used_uris = set()

    overall_cat_counts = Counter()
    for item in borda_scores:
        for cat in (item[0].get('_category') or '').split(','):
            cat = cat.strip()
            if cat:
                overall_cat_counts[cat] += 1
    total_posts = max(len(borda_scores), 1)

    # Find each source's "distinctive" categories — topics overrepresented
    # vs the overall pool. 
    source_distinctive_cats = {}
    for source_key, items in source_buckets.items():
        src_cat_counts = Counter()
        for item in items:
            for cat in (item[0].get('_category') or '').split(','):
                cat = cat.strip()
                if cat:
                    src_cat_counts[cat] += 1
        src_total = max(len(items), 1)
        # Distinctive if source share >= 2x overall share.
        # Require 2+ posts to avoid single-post statistical artifacts.
        distinctive = {}
        for cat, cnt in src_cat_counts.items():
            if cnt < 2:
                continue
            src_share = cnt / src_total
            overall_share = overall_cat_counts.get(cat, 0) / total_posts
            if overall_share > 0 and src_share >= 2 * overall_share:
                distinctive[cat] = src_share / overall_share
            elif overall_share == 0:
                distinctive[cat] = 100.0
        source_distinctive_cats[source_key] = distinctive

    for source_key, items in source_buckets.items():
        count = 0
        distinctive = source_distinctive_cats.get(source_key, {})

        if distinctive:
            # Sort by distinctiveness ratio so niche-topic posts win over off-topic viral ones from the same source
            def _max_distinctiveness(item):
                cats = [c.strip() for c in (item[0].get('_category') or '').split(',')]
                return max((distinctive.get(c, 0) for c in cats), default=0)

            distinctive_items = [
                item for item in items if _max_distinctiveness(item) > 0
            ]
            distinctive_items.sort(key=lambda item: -_max_distinctiveness(item))
            non_distinctive = [item for item in items if item not in distinctive_items]
            ordered = distinctive_items + non_distinctive
        else:
            ordered = items

        for item in ordered:
            uri = item[0].get('uri', '')
            if uri not in used_uris and count < min_per_source:
                if _post_matches_exclusion(item[0]) or _is_low_quality(item[0]):
                    continue
                selected.append(item)
                used_uris.add(uri)
                count += 1

    remaining = limit - len(selected)
    if remaining > 0:
        for item in borda_scores:
            uri = item[0].get('uri', '')
            if uri not in used_uris:
                if _post_matches_exclusion(item[0]) or _is_low_quality(item[0]):
                    continue
                selected.append(item)
                used_uris.add(uri)
                remaining -= 1
                if remaining <= 0:
                    break

    selected.sort(key=lambda x: x[1])

    source_counts = Counter()
    for item in selected:
        src = item[0].get('_source') or {}
        source_counts[src.get('label', 'unknown')[:50]] += 1
    for slabel, count in source_counts.most_common():
        logger.info(f" {slabel}: {count} posts")

    return selected[:limit]


def rank_posts_for_email(posts: List[Dict[str, Any]],
                        ranking_weights: Optional[Dict[str, float]] = None,
                        limit: Optional[int] = 15,
                        time_period_days: Optional[int] = None,
                        user_preferences: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Rank posts for email digest using Weighted Borda Count."""
    if not posts:
        return []

    # Stratified hourly sampling so the digest is evenly distributed across hours.
    MAX_POSTS_TO_RANK = 5000
    if len(posts) > MAX_POSTS_TO_RANK:
        now = datetime.now(pytz.UTC)
        hour_buckets = defaultdict(list)
        unparseable = []

        for post in posts:
            ts = post.get('created_at', '') or post.get('indexed_at', '')
            if not ts:
                unparseable.append(post)
                continue
            try:
                if isinstance(ts, str):
                    if 'T' in ts:
                        pt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
                    elif ts.replace('.', '').replace('-', '').isdigit():
                        pt = datetime.fromtimestamp(float(ts))
                    else:
                        pt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
                elif hasattr(ts, 'isoformat'):
                    pt = ts
                else:
                    unparseable.append(post)
                    continue
                if pt.tzinfo is None:
                    pt = pytz.UTC.localize(pt)
                hours_ago = int((now - pt).total_seconds() / 3600)
                hour_buckets[hours_ago].append(post)
            except Exception:
                unparseable.append(post)

        # Use configured window or actual data span to avoid under-sampling
        if time_period_days:
            total_hours = max(1, int(time_period_days * 24))
        elif hour_buckets:
            total_hours = max(1, max(hour_buckets.keys()) - min(hour_buckets.keys()) + 1)
        else:
            total_hours = 168
        posts_per_hour = max(1, MAX_POSTS_TO_RANK // total_hours)

        sampled = []
        for hour_key in sorted(hour_buckets.keys()):
            bucket = hour_buckets[hour_key]
            if len(bucket) <= posts_per_hour:
                sampled.extend(bucket)
            else:
                bucket.sort(
                    key=lambda p: (p.get('like_count', 0) or 0)
                    + 3 * (p.get('repost_count', 0) or 0)
                    + 2 * (p.get('reply_count', 0) or 0),
                    reverse=True,
                )
                sampled.extend(bucket[:posts_per_hour])

        remaining = MAX_POSTS_TO_RANK - len(sampled)
        if remaining > 0 and unparseable:
            sampled.extend(unparseable[:remaining])

        posts = sampled

    filtered_posts = posts
    if time_period_days is not None:
        now = datetime.now(pytz.UTC)
        cutoff_time = now - timedelta(days=time_period_days)
        filtered_posts = []
        excluded_dates = []

        for post in posts:
            created_at_str = post.get('created_at', '') or post.get('indexed_at', '')

            # Skip human-readable date strings like "January 15, 2024 at 03:45 PM EDT"
            if created_at_str and ('at' in created_at_str.lower() and ('am' in created_at_str.lower() or 'pm' in created_at_str.lower())):
                created_at_str = post.get('indexed_at', '')
            
            if created_at_str:
                try:
                    if isinstance(created_at_str, str):
                        if 'T' in created_at_str:
                            post_time = datetime.fromisoformat(created_at_str.replace('Z', '+00:00'))
                        elif created_at_str.replace('.', '').replace('-', '').isdigit():
                            post_time = datetime.fromtimestamp(float(created_at_str))
                        else:
                            post_time = datetime.fromisoformat(created_at_str.replace('Z', '+00:00'))
                    elif hasattr(created_at_str, 'isoformat'):
                        post_time = created_at_str
                    else:
                        raise ValueError(f"Unknown timestamp format: {type(created_at_str)}")
                    
                    if post_time.tzinfo is None:
                        post_time = pytz.UTC.localize(post_time)
                    
                    if post_time >= cutoff_time:
                        filtered_posts.append(post)
                    elif len(excluded_dates) < 5:
                        excluded_dates.append(post_time.strftime('%Y-%m-%d %H:%M'))
                except Exception:
                    pass

        if filtered_posts:
            if excluded_dates:
                logger.info(f"Sample excluded post dates (too old): {excluded_dates}")
        else:
            logger.warning(f"No posts found in the last {time_period_days} days! This may indicate:")
            logger.warning(f"- All posts are older than {time_period_days} days")
            logger.warning(f"- Feed generator hasn't run recently")
            logger.warning(f"- Timestamp parsing issues")
    
    if not filtered_posts:
        return []
    
    logger.info(f"Ranking {len(filtered_posts)} posts by engagement...")
    zero_engagement_count = 0
    for post in filtered_posts[:10]:
        likes = post.get('like_count', 0) or post.get('stats', {}).get('likes', 0) or 0
        reposts = post.get('repost_count', 0) or post.get('stats', {}).get('reposts', 0) or 0
        replies = post.get('reply_count', 0) or post.get('stats', {}).get('replies', 0) or 0
        score = likes + (reposts * 3) + (replies * 2)
        if score == 0:
            zero_engagement_count += 1
            uri = post.get('uri', 'unknown')[:50]
            created_at = post.get('created_at', 'no date')[:20]
            logger.warning(f"Zero engagement post: {uri} (created_at: {created_at})")
    
    if zero_engagement_count > 0:
        logger.warning(f"Found {zero_engagement_count} posts with zero engagement in sample of 10 (out of {len(filtered_posts)} total)")
    
    seen_uris = set()
    unique_posts = []
    for post in filtered_posts:
        uri = post.get('uri', '')
        if uri and uri not in seen_uris:
            seen_uris.add(uri)
            unique_posts.append(post)
    
    if len(unique_posts) < len(filtered_posts):
        logger.info(f"Deduplicated posts: {len(filtered_posts)} -> {len(unique_posts)} unique posts")
        filtered_posts = unique_posts

    english_posts = [p for p in filtered_posts if _is_english_post(p)]
    non_english_count = len(filtered_posts) - len(english_posts)
    if non_english_count > 0:
        logger.info(f"Language filter: removed {non_english_count} non-English posts ({len(english_posts)} remaining)")
        if len(english_posts) >= limit:
            filtered_posts = english_posts
        else:
            # Not enough English posts, keep some non-English to fill
            logger.info(f"Keeping all posts since only {len(english_posts)} are English (need {limit})")

    # Weighted Borda Count: posts carry _relevance_priority (1-10) from the
    # curator agent. Posts without it get a neutral score (5).
    weights = ranking_weights or {}
    rel_w = weights.get('relevance', 0.6)
    pop_w = weights.get('popularity', 0.3)
    rec_w = weights.get('recency', 0.1)

    # Separate high-relevance from low-relevance. Allow some low-relevance
    # high-engagement posts proportional to the popularity weight
    MIN_RELEVANCE_PRIORITY = 4
    MIN_ENGAGEMENT_SCORE = 3

    def _post_eng(p):
        return int(p.get('like_count', 0) or 0) + int(p.get('repost_count', 0) or 0) * 3 + int(p.get('reply_count', 0) or 0) * 2

    scored_posts = [p for p in filtered_posts if p.get('_relevance_priority') is not None]
    if scored_posts:
        relevant_posts = [p for p in scored_posts if p['_relevance_priority'] >= MIN_RELEVANCE_PRIORITY]
        low_rel_posts = [p for p in scored_posts if p['_relevance_priority'] < MIN_RELEVANCE_PRIORITY]
        if relevant_posts:
            # Pre-filter by engagement to break ties among equally-relevant posts
            relevant_with_eng = [p for p in relevant_posts if _post_eng(p) >= MIN_ENGAGEMENT_SCORE]
            candidate_pool_size = max(limit * 10, 150)
            if len(relevant_with_eng) >= limit:
                relevant_with_eng.sort(key=_post_eng, reverse=True)
                relevant_posts = relevant_with_eng[:candidate_pool_size]
                logger.info(f"Filtered relevant posts by engagement >= {MIN_ENGAGEMENT_SCORE}: {len(relevant_with_eng)} passed, keeping top {len(relevant_posts)} candidates")
            else:
                relevant_posts.sort(key=_post_eng, reverse=True)
                relevant_posts = relevant_posts[:candidate_pool_size]
                logger.info(f"Only {len(relevant_with_eng)} relevant posts meet engagement >= {MIN_ENGAGEMENT_SCORE}, using top {len(relevant_posts)} by engagement")

            # Niche sources have low engagement vs aggregate feeds, so backfill
            # underrepresented sources to give _apply_source_diversity enough candidates
            min_posts_per_source = max(3, limit // 3)
            candidate_uris = {p.get('uri') for p in relevant_posts}
            _src_pools = defaultdict(list)
            for p in scored_posts:
                src = p.get('_source') or {}
                sk = (src.get('type', 'unknown'), src.get('index', 0))
                _src_pools[sk].append(p)
            _src_in_pool = defaultdict(int)
            for p in relevant_posts:
                src = p.get('_source') or {}
                sk = (src.get('type', 'unknown'), src.get('index', 0))
                _src_in_pool[sk] += 1
            source_additions = 0
            for sk, items in _src_pools.items():
                deficit = min_posts_per_source - _src_in_pool.get(sk, 0)
                if deficit > 0:
                    items.sort(key=_post_eng, reverse=True)
                    for p in items:
                        if deficit <= 0:
                            break
                        if p.get('uri') not in candidate_uris:
                            relevant_posts.append(p)
                            candidate_uris.add(p.get('uri'))
                            source_additions += 1
                            deficit -= 1
            if source_additions:
                logger.info(f"Added {source_additions} posts from underrepresented sources to candidate pool (min {min_posts_per_source}/source)")

            max_low = max(1, int(limit * pop_w))
            if low_rel_posts:
                low_rel_posts.sort(key=_post_eng, reverse=True)
                low_rel_with_eng = [p for p in low_rel_posts if _post_eng(p) >= MIN_ENGAGEMENT_SCORE]
                top_low = (low_rel_with_eng or low_rel_posts)[:max_low]
                filtered_posts = relevant_posts + top_low
                logger.info(f"Using {len(relevant_posts)} relevant + {len(top_low)} variety posts (popularity_weight={pop_w:.0%}) from {len(scored_posts)} scored")
            else:
                filtered_posts = relevant_posts
                logger.info(f"Filtered to {len(relevant_posts)} relevant posts (priority >= {MIN_RELEVANCE_PRIORITY}) from {len(scored_posts)} scored posts")
        else:
            scored_posts.sort(key=lambda p: p['_relevance_priority'], reverse=True)
            filtered_posts = scored_posts
            logger.warning(f"No posts with priority >= {MIN_RELEVANCE_PRIORITY}, using {len(scored_posts)} scored posts sorted by priority")
    else:
        logger.info(f"No posts have relevance scores, keeping all {len(filtered_posts)} posts")
    logger.info(f"[BORDA] Weights: relevance={rel_w:.2f}, popularity={pop_w:.2f}, recency={rec_w:.2f}")

    engagement_ranking = rank_posts_by_engagement(filtered_posts, min_engagement=0)
    engagement_ranks = {}
    engagement_scores = {}
    for post, rank, score in engagement_ranking:
        uri = post.get('uri', '')
        if uri:
            engagement_ranks[uri] = rank
            engagement_scores[uri] = score

    recency_ranking = rank_posts_by_recency(filtered_posts)
    recency_ranks = {}
    for post, rank in recency_ranking:
        uri = post.get('uri', '')
        if uri:
            recency_ranks[uri] = rank

    # Relevance ranking — ties broken by engagement
    posts_with_relevance = []
    has_relevance_data = False
    for post in filtered_posts:
        priority = post.get('_relevance_priority', 5)
        if post.get('_relevance_priority') is not None:
            has_relevance_data = True
        uri = post.get('uri', '')
        eng = engagement_scores.get(uri, 0)
        posts_with_relevance.append((post, priority, eng))
    posts_with_relevance.sort(key=lambda x: (x[1], x[2]), reverse=True)
    relevance_ranks = {}
    for rank, (post, priority, eng) in enumerate(posts_with_relevance, 1):
        uri = post.get('uri', '')
        if uri:
            relevance_ranks[uri] = rank

    if has_relevance_data:
        logger.info(f"[BORDA] Using stored _relevance_priority from curator agent")
    else:
        logger.info(f"[BORDA] No _relevance_priority found on posts, using neutral relevance (all equal)")

    n = len(filtered_posts)
    logger.info(f"[BORDA] Ranking {n} posts with Weighted Borda Count")

    # Weighted Borda score (lower = better)
    borda_scores = []
    for post in filtered_posts:
        uri = post.get('uri', '')
        if not uri:
            continue
        r_rank = relevance_ranks.get(uri, n)
        e_rank = engagement_ranks.get(uri, n)
        f_rank = recency_ranks.get(uri, n)
        score = rel_w * r_rank + pop_w * e_rank + rec_w * f_rank
        borda_scores.append((post, score, r_rank, e_rank, f_rank))

    borda_scores.sort(key=lambda x: x[1])
    all_borda_scores = list(borda_scores)

    for i, (post, score, r, e, f) in enumerate(borda_scores[:5]):
        preview = (post.get('text', '') or '')[:50]
        uri = post.get('uri', '')
        eng = engagement_scores.get(uri, 0)
        likes = post.get('like_count', 0) or post.get('stats', {}).get('likes', 0) or 0
        reposts = post.get('repost_count', 0) or post.get('stats', {}).get('reposts', 0) or 0
        replies = post.get('reply_count', 0) or post.get('stats', {}).get('replies', 0) or 0
        rel_priority = post.get('_relevance_priority', '?')
        logger.info(f"[BORDA] #{i+1}: R{r} E{e} F{f} → {score:.2f} | rel={rel_priority} eng={eng:.1f} (L{likes}/R{reposts}/C{replies}) | {preview}...")

    # Ensure each user preference topic gets represented
    if limit is not None and user_preferences and borda_scores:
        preferences = user_preferences.get('preferences', [])
        if preferences and len(preferences) > 1:
            # Extract keywords from each preference description
            topic_keywords = []
            for pref in preferences:
                if not pref.get('enabled', True):
                    continue
                content = (pref.get('content', '') or '').lower()
                # Extract meaningful words 
                stop_words = {'the', 'and', 'for', 'with', 'that', 'this', 'from', 'are', 'was', 'has', 'have', 'about', 'including', 'focused', 'based', 'such', 'their', 'your', 'our'}
                words = set(re.findall(r'[a-z]{3,}', content)) - stop_words
                topic_keywords.append(words)

            if topic_keywords:
                topic_buckets = {i: [] for i in range(len(topic_keywords))}
                unmatched = []

                for item in borda_scores:
                    post = item[0]
                    text = (post.get('text', '') or '').lower()
                    author_handle = (post.get('author', {}).get('handle', '') or '').lower()
                    match_text = text + ' ' + author_handle

                    best_topic = -1
                    best_matches = 0
                    for i, keywords in enumerate(topic_keywords):
                        matches = sum(1 for kw in keywords if kw in match_text)
                        if matches > best_matches:
                            best_matches = matches
                            best_topic = i

                    if best_topic >= 0 and best_matches >= 1:
                        topic_buckets[best_topic].append(item)
                    else:
                        unmatched.append(item)

                active_topics = [i for i, bucket in topic_buckets.items() if bucket]
                if len(active_topics) > 1:
                    min_per_topic = max(2, limit // len(active_topics))
                    diversified = []
                    used_uris = set()

                    for topic_idx in active_topics:
                        count = 0
                        for item in topic_buckets[topic_idx]:
                            uri = item[0].get('uri', '')
                            if uri not in used_uris and count < min_per_topic:
                                diversified.append(item)
                                used_uris.add(uri)
                                count += 1

                    remaining = limit - len(diversified)
                    if remaining > 0:
                        for item in borda_scores:
                            uri = item[0].get('uri', '')
                            if uri not in used_uris:
                                diversified.append(item)
                                used_uris.add(uri)
                                remaining -= 1
                                if remaining <= 0:
                                    break

                    diversified.sort(key=lambda x: x[1])
                    borda_scores = diversified[:limit]

                    topic_names = [prefs.get('content', '')[:40] for prefs in preferences if prefs.get('enabled', True)]
                    for i in active_topics:
                        name = topic_names[i] if i < len(topic_names) else f"Topic {i}"
                        selected = sum(1 for item in borda_scores if item[0].get('uri', '') in {it[0].get('uri', '') for it in topic_buckets[i]})
                        logger.info(f"[DIVERSITY] Topic '{name}...': {len(topic_buckets[i])} candidates, {selected} selected")
                    logger.info(f"[DIVERSITY] Diversified selection: {len(borda_scores)} posts across {len(active_topics)} topics")
                else:
                    borda_scores = borda_scores[:limit]
                    logger.info(f"[DIVERSITY] Only {len(active_topics)} active topic(s), using standard ranking")
            else:
                borda_scores = borda_scores[:limit]
        else:
            borda_scores = borda_scores[:limit]
        logger.info(f"[BORDA] Returning {len(borda_scores)} posts (limit={limit})")
    elif limit is not None:
        borda_scores = borda_scores[:limit]
        logger.info(f"[BORDA] Returning top {len(borda_scores)} posts (limit={limit})")
    else:
        logger.info(f"[BORDA] Returning all {len(borda_scores)} ranked posts")

    # Source-level diversity uses the full ranked list so niche sources
    # that didn't make the initial top-N cut can still get representation
    if limit is not None and all_borda_scores and any(item[0].get('_source') for item in all_borda_scores):
        num_sources = len(set(
            (item[0].get('_source', {}).get('type', 'unknown'), item[0].get('_source', {}).get('index', 0))
            for item in all_borda_scores if item[0].get('_source')
        ))
        if num_sources > 1:
            borda_scores = _apply_source_diversity(all_borda_scores, limit, user_preferences=user_preferences)

    ranked_posts = []
    seen_final_uris = set()

    for final_rank, (post, borda_score, r_rank, e_rank, f_rank) in enumerate(borda_scores, 1):
        uri = post.get('uri', '')
        if uri and uri in seen_final_uris:
            continue
        seen_final_uris.add(uri)

        contributions = {
            'Relevant': rel_w * (n - r_rank + 1),
            'Popular': pop_w * (n - e_rank + 1),
            'Recent': rec_w * (n - f_rank + 1),
        }
        ranking_type = max(contributions, key=contributions.get)

        topic = extract_topic_from_post(post)
        eng_score = engagement_scores.get(uri, 0)

        post_with_metadata = post.copy()
        post_with_metadata['_ranking_score'] = borda_score
        post_with_metadata['_ranking_type'] = ranking_type
        post_with_metadata['_ranking_topic'] = topic
        post_with_metadata['_engagement_rank'] = e_rank
        post_with_metadata['_engagement_score'] = eng_score
        post_with_metadata['_relevance_rank'] = r_rank
        post_with_metadata['_recency_rank'] = f_rank

        ranked_posts.append(post_with_metadata)

    total_eng = sum(p.get('_engagement_score', 0) for p in ranked_posts)
    eng_values = [p.get('_engagement_score', 0) for p in ranked_posts]
    if eng_values:
        logger.info(f"[BORDA] Final {len(ranked_posts)} posts engagement: total={total_eng:.1f}, avg={total_eng/len(eng_values):.1f}, max={max(eng_values):.1f}, min={min(eng_values):.1f}")
    logger.info(f"Selected {len(ranked_posts)} posts for email digest via Weighted Borda Count")

    return ranked_posts

