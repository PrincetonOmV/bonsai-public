// API helper for making calls to our server

// In development, Next.js rewrites proxy /api/* to Flask.
// Use empty string for same-origin requests (cookies work without CORS).
// Set NEXT_PUBLIC_API_URL only if the Flask server is on a different domain in production.
export const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || '';

export const BLUESKY_FEED_URL =
  process.env.NEXT_PUBLIC_BLUESKY_FEED_URL ||
  'https://bsky.app/profile/bonsai-feeds.bsky.social/feed/bonsai-feed-generator';

export interface UserSession {
  did: string;
  handle: string;
  accessJwt: string;
  refreshJwt: string;
  appPassword?: string;
  follows: Array<{
    did: string;
    handle: string;
    displayName?: string;
  }>;
}

export interface ApiResponse<T> {
  success: boolean;
  message?: string;
  error?: string;
  data?: T;
  status_code?: number;
  content?: any;
}

export interface UserData {
  did: string;
  handle: string;
}

const JSON_HEADERS: Record<string, string> = { 'Content-Type': 'application/json' };

// Register a user with our server after Bluesky authentication
export async function registerUser(session: UserSession): Promise<ApiResponse<UserData>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/auth/register`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify({
        did: session.did,
        handle: session.handle,
        accessJwt: session.accessJwt,
        password: session.appPassword,
      }),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Registration failed' };
    }

    return { success: true, message: data.message, data: data.user };
  } catch (error) {
    console.error('API registration error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Login a user with our server after Bluesky authentication
export async function loginUser(session: UserSession): Promise<ApiResponse<UserData>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/auth/login`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify({
        did: session.did,
        accessJwt: session.accessJwt,
        password: session.appPassword,
      }),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Login failed' };
    }

    return { success: true, message: data.message, data: data.user };
  } catch (error) {
    console.error('API login error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Get research consent status
export async function getResearchConsent(): Promise<ApiResponse<{ research_consent: boolean | null; research_consent_date: string | null }>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/research-consent`, {
      method: 'GET',
      headers: JSON_HEADERS,
      credentials: 'include',
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to get consent status' };
    }

    return { success: true, data: { research_consent: data.research_consent, research_consent_date: data.research_consent_date } };
  } catch (error) {
    console.error('API get research consent error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Update research consent
export async function updateResearchConsent(consent: boolean): Promise<ApiResponse<void>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/research-consent`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify({ consent }),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to update consent' };
    }

    return { success: true, message: data.message };
  } catch (error) {
    console.error('API update research consent error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Start OAuth login flow — returns a redirect URL to the user's PDS
export async function startOAuthLogin(handle: string): Promise<ApiResponse<{ redirect_url: string }>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/oauth/authorize`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify({ handle }),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to start OAuth login' };
    }

    return { success: true, data: { redirect_url: data.redirect_url } };
  } catch (error) {
    console.error('OAuth login error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

/**
 * Ensure a session exists in localStorage. If missing, tries the
 * server-side session cookie via /api/auth/me. Returns the session
 * object ({ did, handle }) or null if unauthenticated.
 */
export async function ensureSession(): Promise<{ did: string; handle: string } | null> {
  try {
    const raw = localStorage.getItem("myfeedbuilder_session")
    if (raw) {
      const session = JSON.parse(raw)
      if (session.did && session.handle) return session
    }
  } catch {}

  try {
    const r = await fetch(`${API_BASE_URL}/api/auth/me`, { credentials: "include" })
    if (r.ok) {
      const data = await r.json()
      if (data?.did && data?.handle) {
        const session = { did: data.did, handle: data.handle }
        localStorage.setItem("myfeedbuilder_session", JSON.stringify(session))
        return session
      }
    }
  } catch {}

  return null
}

export async function getUserFollows(userDid: string): Promise<ApiResponse<{
  follows: Array<{ did: string; handle: string; displayName?: string }>
}>> {
  try {
    const follows: Array<{ did: string; handle: string; displayName?: string }> = []
    let cursor: string | undefined
    let pageCount = 0

    while (pageCount < 3) {
      const params = new URLSearchParams({
        actor: userDid,
        limit: "100",
      })
      if (cursor) {
        params.set("cursor", cursor)
      }

      const response = await fetch(
        `https://public.api.bsky.app/xrpc/app.bsky.graph.getFollows?${params.toString()}`,
        {
          method: "GET",
          headers: JSON_HEADERS,
        },
      )

      const data = await response.json()

      if (!response.ok) {
        return { success: false, error: data.error || "Failed to fetch follows" }
      }

      const pageFollows = Array.isArray(data?.follows) ? data.follows : []
      follows.push(
        ...pageFollows.map((follow: { did: string; handle: string; displayName?: string }) => ({
          did: follow.did,
          handle: follow.handle,
          displayName: follow.displayName,
        })),
      )

      cursor = data?.cursor
      pageCount += 1

      if (!cursor || pageFollows.length === 0) {
        break
      }
    }

    return { success: true, data: { follows } }
  } catch (error) {
    console.error("API get follows error:", error)
    return { success: false, error: "Server connection failed" }
  }
}

// Logout (clears the HttpOnly session cookie)
export async function logoutUser(): Promise<void> {
  try {
    await fetch(`${API_BASE_URL}/api/auth/logout`, {
      method: 'POST',
      credentials: 'include',
    });
  } catch {
    // Best-effort
  }
}

// Elicit preferences from follows
export async function elicitPreferences(follows: Array<{did: string; handle: string; displayName?: string}>): Promise<ApiResponse<{preferences: string[], metadata: any}>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/elicit_preferences`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify({ follows }),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to elicit preferences' };
    }

    return {
      success: true,
      data: { preferences: data.preferences || [], metadata: data.metadata || {} },
    };
  } catch (error) {
    console.error('API elicit preferences error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Generate a specific feed by feed ID
export async function generateSpecificFeed(did: string, feedId: string, rankingWeights?: {
  relevance: number,
  popularity: number,
  recency: number
}): Promise<ApiResponse<{jobId: string, feedId: string}>> {
  try {
    const requestBody: any = { userDid: did, feedId };
    if (rankingWeights) {
      requestBody.ranking_weights = rankingWeights;
    }

    const response = await fetch(`${API_BASE_URL}/api/feed/generate`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify(requestBody),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to generate feed' };
    }

    return { success: true, data: { jobId: data.jobId, feedId: data.feedId } };
  } catch (error) {
    console.error('API feed generation error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Get feed schedule for a specific feed
export async function getFeedSchedule(feedId: string): Promise<ApiResponse<any>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/feeds/${feedId}/schedule`, {
      method: 'GET',
      headers: JSON_HEADERS,
      credentials: 'include',
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to get feed schedule' };
    }

    return { success: true, data: data.schedule };
  } catch (error) {
    console.error('API get feed schedule error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Update feed schedule for a specific feed
export async function updateFeedSchedule(feedId: string, scheduleData: {
  enabled: boolean;
  regenerationTime: string;
  daysOfWeek: string;
  timezone?: string;
}): Promise<ApiResponse<void>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/feeds/${feedId}/schedule`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify({
        enabled: scheduleData.enabled,
        regenerationTime: scheduleData.regenerationTime,
        daysOfWeek: scheduleData.daysOfWeek,
        timezone: scheduleData.timezone
      }),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to update feed schedule' };
    }

    return { success: true, message: data.message };
  } catch (error) {
    console.error('API update feed schedule error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Get all feeds for a user
export async function getUserFeeds(): Promise<ApiResponse<{feeds: any[]}>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/feeds`, {
      method: 'GET',
      headers: JSON_HEADERS,
      credentials: 'include',
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to get feeds' };
    }

    return { success: true, data: { feeds: data.feeds || [] } };
  } catch (error) {
    console.error('API get feeds error:', error);
    return { success: false, error: error instanceof Error ? error.message : 'Server connection failed' };
  }
}

// Create a new feed
export async function createUserFeed(feedData: {
  name: string;
  sources?: any[];
  preferences?: any;
  schedule?: any;
  timezone?: string;
}): Promise<ApiResponse<{feed_id: string}>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/feeds`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify(feedData),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to create feed' };
    }

    return { success: true, data: { feed_id: data.feed_id }, message: data.message };
  } catch (error) {
    console.error('API create feed error:', error);
    return { success: false, error: error instanceof Error ? error.message : 'Server connection failed' };
  }
}

// Update an existing feed
export async function updateUserFeed(feedId: string, feedData: {
  name?: string;
  is_active?: boolean;
  sources?: any[];
  preferences?: any;
  schedule?: any;
}): Promise<ApiResponse<void>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/feeds/${feedId}`, {
      method: 'PUT',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify(feedData),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to update feed' };
    }

    return { success: true, message: data.message };
  } catch (error) {
    console.error('API update feed error:', error);
    return { success: false, error: error instanceof Error ? error.message : 'Server connection failed' };
  }
}

// Delete a feed
export async function deleteUserFeed(feedId: string): Promise<ApiResponse<void>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/feeds/${feedId}`, {
      method: 'DELETE',
      headers: JSON_HEADERS,
      credentials: 'include',
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to delete feed' };
    }

    return { success: true, message: data.message };
  } catch (error) {
    console.error('API delete feed error:', error);
    return { success: false, error: error instanceof Error ? error.message : 'Server connection failed' };
  }
}

// Get source suggestions for a feed
export async function getFeedSourceSuggestions(
  feedId: string,
  limit: number = 4,
  priorityPreferences?: Array<{content: string, importance: string}>
): Promise<ApiResponse<{
  suggestions: Array<{ type: string; label: string; config: any; rationale: string; priority: string; }>;
  current_sources_count: number;
  preferences_count: number;
  exclusions_count: number;
}>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/feeds/${feedId}/suggest-sources`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify({ limit, priority_preferences: priorityPreferences || [] }),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to get source suggestions' };
    }

    return { success: true, data };
  } catch (error) {
    console.error('API source suggestions error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Search for Bluesky accounts
export async function searchAccounts(query: string): Promise<ApiResponse<{
  actors: Array<{ did: string; handle: string; displayName?: string; description?: string; avatar?: string; }>;
}>> {
  try {
    if (!query || query.length < 2) {
      return { success: true, data: { actors: [] } };
    }

    const response = await fetch(`https://public.api.bsky.app/xrpc/app.bsky.actor.searchActors?q=${encodeURIComponent(query)}&limit=10`, {
      method: 'GET',
      headers: JSON_HEADERS,
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to search accounts' };
    }

    return { success: true, data: { actors: data.actors || [] } };
  } catch (error) {
    console.error('API search accounts error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Search for discovered content (feeds, lists, and starter packs)
export async function searchDiscoveredContent(query: string, contentType?: 'feed' | 'list' | 'starter-pack' | 'all'): Promise<ApiResponse<{
  results: Array<{ id: number; name: string; description?: string; bsky_url: string; content_type: 'feed' | 'list' | 'starter-pack'; icon_url?: string; source: string; uses_count?: number; size?: number; }>;
}>> {
  try {
    if (!query || query.length < 2) {
      return { success: true, data: { results: [] } };
    }

    const params = new URLSearchParams({ q: query, limit: '50' });
    if (contentType && contentType !== 'all') {
      params.append('type', contentType);
    }

    const response = await fetch(`${API_BASE_URL}/api/search/discovered-content?${params}`, {
      method: 'GET',
      headers: JSON_HEADERS,
      credentials: 'include',
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to search discovered content' };
    }

    return { success: true, data: { results: data.data?.results || [] } };
  } catch (error) {
    console.error('API search discovered content error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Toggle enabled state of a source, preference, or exclusion
export async function toggleFeedItem(feedId: string, itemType: 'source' | 'preference' | 'exclusion', itemId: string): Promise<ApiResponse<{
  enabled: boolean;
  message: string;
}>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/feeds/${feedId}/toggle`, {
      method: 'PUT',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify({ item_type: itemType, item_id: itemId }),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to toggle item' };
    }

    return { success: true, data };
  } catch (error) {
    console.error('API toggle item error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}

// Email digest (per-feed) 

export interface DigestSettings {
  subscribed: boolean;
  frequency: 'daily' | 'weekly';
  post_count: number;
  delivery_time: string;
  last_sent?: string | null;
  next_send?: string | null;
}

export async function setAccountEmail(email: string): Promise<ApiResponse<{ email: string }>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/email`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify({ email }),
    });
    const data = await response.json();
    if (!response.ok) return { success: false, error: data.error || 'Failed to set email' };
    return { success: true, data };
  } catch {
    return { success: false, error: 'Server connection failed' };
  }
}

export async function getFeedDigest(feedId: string): Promise<ApiResponse<{ digest: DigestSettings; email?: string }>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/feeds/${feedId}/digest`, { credentials: 'include' });
    const data = await response.json();
    if (!response.ok) return { success: false, error: data.error || 'Failed to fetch digest' };
    return { success: true, data };
  } catch {
    return { success: false, error: 'Server connection failed' };
  }
}

export async function subscribeFeedDigest(feedId: string, settings: Partial<DigestSettings> & { email?: string; timezone?: string }): Promise<ApiResponse<{ digest: DigestSettings }>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/feeds/${feedId}/digest/subscribe`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify(settings),
    });
    const data = await response.json();
    if (!response.ok) return { success: false, error: data.error || 'Failed to subscribe' };
    return { success: true, data };
  } catch {
    return { success: false, error: 'Server connection failed' };
  }
}

export async function unsubscribeFeedDigest(feedId: string): Promise<ApiResponse<{}>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/feeds/${feedId}/digest/unsubscribe`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
    });
    const data = await response.json();
    if (!response.ok) return { success: false, error: data.error || 'Failed to unsubscribe' };
    return { success: true, data };
  } catch {
    return { success: false, error: 'Server connection failed' };
  }
}

export async function sendFeedDigestNow(feedId: string): Promise<ApiResponse<{}>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/user/feeds/${feedId}/digest/send-now`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
    });
    const data = await response.json();
    if (!response.ok) return { success: false, error: data.error || 'Failed to send' };
    return { success: true, data };
  } catch {
    return { success: false, error: 'Server connection failed' };
  }
}

export async function getDigestSession(token: string): Promise<ApiResponse<any>> {
  try {
    const response = await fetch(`${API_BASE_URL}/digest/${token}`);
    const data = await response.json();
    if (!response.ok) return { success: false, error: data.error || 'Not found' };
    return { success: true, data };
  } catch {
    return { success: false, error: 'Server connection failed' };
  }
}

// Generate feed configuration from description
export async function generateFeedFromDescription(description: string): Promise<ApiResponse<{
  feed_config: {
    name: string;
    sources: Array<{ type: string; label: string; config: any; }>;
    prioritize_preferences: Array<{ content: string; importance: string; }>;
    exclude_preferences: Array<{ content: string; importance: string; }>;
  };
  stats: { sources_count: number; preferences_count: number; exclusions_count: number; };
}>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/generate-feed-from-description`, {
      method: 'POST',
      headers: JSON_HEADERS,
      credentials: 'include',
      body: JSON.stringify({ description: description.trim() }),
    });

    const data = await response.json();

    if (!response.ok) {
      return { success: false, error: data.error || 'Failed to generate feed configuration' };
    }

    return { success: true, data };
  } catch (error) {
    console.error('API generate feed from description error:', error);
    return { success: false, error: 'Server connection failed' };
  }
}
