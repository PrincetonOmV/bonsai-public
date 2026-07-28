type AnalyticsEventParams = Record<string, string | number | boolean | null | undefined>

export type AuthMethod = "oauth" | "app_password"
export type FeedCreationType = "initial" | "scratch" | "copy" | "analyze" | "description" | "duplicate" | "main"

declare global {
  interface Window {
    gtag?: (
      command: "event",
      eventName: string,
      params?: Record<string, string | number | boolean | (() => void)>
    ) => void
  }
}

const isGaDebugEnabled = process.env.NEXT_PUBLIC_GA_DEBUG === "true"

function compactParams(params: AnalyticsEventParams) {
  return Object.fromEntries(
    Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== "")
  ) as Record<string, string | number | boolean>
}

function trackAnalyticsEvent(eventName: string, params: AnalyticsEventParams = {}) {
  if (typeof window === "undefined" || typeof window.gtag !== "function") return

  window.gtag("event", eventName, {
    ...compactParams(params),
    ...(isGaDebugEnabled ? { debug_mode: true } : {}),
  })
}

export function trackLandingCtaClick() {
  trackAnalyticsEvent("landing_cta_click", {
    cta_name: "curate_bluesky_feed",
  })
}

export function trackAuthStart(method: AuthMethod) {
  trackAnalyticsEvent("auth_start", { method })
}

export function trackSignUp(method: AuthMethod) {
  trackAnalyticsEvent("sign_up", { method })
}

export function trackFeedCreated(creationType: FeedCreationType) {
  trackAnalyticsEvent("feed_created", {
    creation_type: creationType,
  })
}

export function trackFeedGenerateClick(source: "description_dialog" = "description_dialog") {
  trackAnalyticsEvent("feed_generate_click", { source })
}

export function trackFeedContentGenerateClick(isRegeneration: boolean) {
  trackAnalyticsEvent("feed_content_generate_click", {
    is_regeneration: isRegeneration,
  })
}

export function trackFeedContentGenerated(isRegeneration: boolean) {
  trackAnalyticsEvent("feed_content_generated", {
    is_regeneration: isRegeneration,
  })
}
