"use client"

import React, { useState, useEffect, useRef, useCallback } from 'react'
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group"
import { Switch } from "@/components/ui/switch"
import { Checkbox } from "@/components/ui/checkbox"
import { Badge } from "@/components/ui/badge"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Textarea } from "@/components/ui/textarea"

import { Separator } from '@/components/ui/separator'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { Plus, X, Link, Users, UserPlus, Search, Hash, ChevronRight, Pencil, Eye, Check, MoreHorizontal, Clock, Play, ArrowLeft, HelpCircle, Save, RefreshCw, Loader2, ExternalLink, List, User, BarChart3, TrendingUp } from "lucide-react"
import { getUserFeeds, createUserFeed, updateUserFeed, deleteUserFeed, generateSpecificFeed, elicitPreferences, updateFeedSchedule, getFeedSchedule, getFeedSourceSuggestions, searchAccounts, searchDiscoveredContent, toggleFeedItem, API_BASE_URL, BLUESKY_FEED_URL } from "@/lib/api"
import { AppHeader } from "@/components/app-header"
import { toast } from "sonner"
import { useRouter, useSearchParams } from "next/navigation"
import { Select, SelectTrigger, SelectValue, SelectItem, SelectContent } from "@/components/ui/select"
import { trackFeedCreated, trackFeedContentGenerateClick, trackFeedContentGenerated } from "@/lib/analytics"
import { DigestSettingsDialog } from "@/components/digest-settings-dialog"


interface Source {
  id: string
  type: "feed" | "following" | "accounts" | "search" | "hashtags" | "starter-pack" | "lists"
  label: string
  config?: any
  order_index?: number
  is_enabled?: boolean
}

interface Preference {
  id: string
  content: string
  importance: "strongly_want" | "want" | "strongly_dont_want" | "dont_want"
  enabled?: boolean
  metadata?: {
    source?: "ai_follows" | "example" | "manual"
    accounts?: string[]
    generated_at?: string
  }
}

interface ContentFeed {
  id: string
  name: string
  is_active: boolean
  sources: Source[]
  preferences: {
    preferences: Preference[]
    exclusions: Preference[]
    include_replies?: boolean
    engagement_influence?: number
    relevance_weight?: number
    popularity_weight?: number
    recency_weight?: number
    feed_style?: string
  }
  schedule: {
    enabled: boolean
    type: string
    time?: string
    timezone: string
  }
  created_at: string
  updated_at: string
  last_generated_at?: string | null
}

// Feed generation progress state
interface GenerationProgress {
  isGenerating: boolean
  jobId: string | null
  progress: number
  currentAction: string
  currentStep: string
  stepName: string
  error: string | null
}

// Tutorial state interface
interface TutorialState {
  isActive: boolean
  currentStep: number
}

// Debounce utility
function debounce<T extends (...args: any[]) => any>(func: T, wait: number): (...args: Parameters<T>) => void {
  let timeout: NodeJS.Timeout
  return (...args: Parameters<T>) => {
    clearTimeout(timeout)
    timeout = setTimeout(() => func(...args), wait)
  }
}

export default function ManageFeedPage() {
  // AUTO-HOURLY MODE: Hide scheduling UI when auto-hourly updates are enabled
  const isAutoHourlyEnabled = process.env.NEXT_PUBLIC_ENABLE_AUTO_HOURLY !== 'false' // Default to true
  // Disable tutorial completely
  const isTutorialEnabled = false

  const [feeds, setFeeds] = useState<ContentFeed[]>([])
  const [currentFeed, setCurrentFeed] = useState<ContentFeed | null>(null)
  const [sources, setSources] = useState<Source[]>([])
  const [prioritizePrefs, setPrioritizePrefs] = useState<Preference[]>([])
  const [hidePrefs, setHidePrefs] = useState<Preference[]>([])
  const [newlyAddedPreferences, setNewlyAddedPreferences] = useState<Set<string>>(new Set())
  const [includeReplies, setIncludeReplies] = useState(true)
  const [engagementInfluence, setEngagementInfluence] = useState(0.3)
  const [feedStyle, setFeedStyle] = useState<"focused" | "fresh" | "balanced" | "trending">("balanced")
  const [relevancePoints, setRelevancePoints] = useState(40)
  const [popularityPoints, setPopularityPoints] = useState(30)
  const [recencyPoints, setRecencyPoints] = useState(30)
  // const [advancedRankingOpen, setAdvancedRankingOpen] = useState(false) - REMOVED

  // Tutorial dialog state
  const [tutorialState, setTutorialState] = useState<{
    open: boolean
    step: number
  }>({ open: false, step: 0 })

  // Define ranking preset configurations
  const rankingPresets = {
    focused: { relevance: 60, popularity: 25, recency: 15 },
    fresh: { relevance: 20, popularity: 20, recency: 60 },
    balanced: { relevance: 40, popularity: 30, recency: 30 },
    trending: { relevance: 20, popularity: 60, recency: 20 }
  }

  // Helper to calculate remaining points
  const totalBudget = 100
  const spentPoints = relevancePoints + popularityPoints + recencyPoints
  const remainingPoints = totalBudget - spentPoints

  // Function to mark preferences as newly added and auto-clear after time
  const markPreferenceAsNew = (preferenceContent: string) => {
    console.log(`🆕 MARKING PREFERENCE AS NEW: "${preferenceContent}"`)
    console.log(`   This preference will be prioritized in next source suggestions`)
    console.log(`   Auto-clear timeout: 5 minutes`)
    setNewlyAddedPreferences(prev => new Set([...prev, preferenceContent]))
    // Clear the "new" status after 5 minutes or when suggestions are used
    setTimeout(() => {
      setNewlyAddedPreferences(prev => {
        const newSet = new Set(prev)
        newSet.delete(preferenceContent)
        console.log(`⏰ AUTO-CLEARED priority status for: "${preferenceContent}"`)
        return newSet
      })
    }, 300000) // 5 minutes
  }

  // Helper function to convert points to normalized weights for backend
  const pointsToWeights = (rel: number, pop: number, rec: number) => {
    const total = rel + pop + rec
    if (total === 0) {
      return { relevance: 1/3, popularity: 1/3, recency: 1/3 }
    }
    return {
      relevance: rel / total,
      popularity: pop / total,
      recency: rec / total
    }
  }

  // Helper function to convert weights back to points for display
  const weightsToPoints = (rel: number, pop: number, rec: number) => {
    const total = rel + pop + rec
    if (total === 0) {
      return { relevance: 33, popularity: 33, recency: 34 }
    }
    // Normalize to 100 points
    const points = {
      relevance: Math.round((rel / total) * 100),
      popularity: Math.round((pop / total) * 100),
      recency: Math.round((rec / total) * 100)
    }
    // Ensure they add up to exactly 100
    const pointsTotal = points.relevance + points.popularity + points.recency
    if (pointsTotal !== 100) {
      points.relevance += (100 - pointsTotal)
    }
    return points
  }

  // Function to detect which preset matches current points (defaults to balanced if no match)
  const detectPreset = (rel: number, pop: number, rec: number): "focused" | "fresh" | "balanced" | "trending" => {
    const presets = Object.entries(rankingPresets)
    for (const [key, preset] of presets) {
      if (preset.relevance === rel && preset.popularity === pop && preset.recency === rec) {
        return key as "focused" | "fresh" | "balanced" | "trending"
      }
    }
    // If no exact match, return balanced as default
    return "balanced"
  }

  const [sourceDialogOpen, setSourceDialogOpen] = useState(false)
  const [prioritizeDialogOpen, setPrioritizeDialogOpen] = useState(false)
  const [hideDialogOpen, setHideDialogOpen] = useState(false)
  const [viewAllSourcesOpen, setViewAllSourcesOpen] = useState(false)
  const [viewAllPrioritizeOpen, setViewAllPrioritizeOpen] = useState(false)
  const [viewAllHideOpen, setViewAllHideOpen] = useState(false)
  const [selectedSourceType, setSelectedSourceType] = useState<string>("")
  const [feedUrl, setFeedUrl] = useState("")
  const [searchQuery, setSearchQuery] = useState("")
  const [accountHandle, setAccountHandle] = useState("")
  const [selectedAccounts, setSelectedAccounts] = useState<string[]>([])
  const [prefDescription, setPrefDescription] = useState("")
  const [prefIntensity, setPrefIntensity] = useState("")
  const [editingSourceId, setEditingSourceId] = useState<string | null>(null)
  const [editingPrioritizePrefId, setEditingPrioritizePrefId] = useState<string | null>(null)
  const [editingHidePrefId, setEditingHidePrefId] = useState<string | null>(null)
  const [expandedDescriptions, setExpandedDescriptions] = useState<Record<string, boolean>>({})
  const [isLoading, setIsLoading] = useState(true)
  const [scheduleDialogOpen, setScheduleDialogOpen] = useState(false)
  const [schedulingEnabled, setSchedulingEnabled] = useState(true)
  const [scheduleTime, setScheduleTime] = useState("01:00")
  const [selectedTimezone, setSelectedTimezone] = useState("UTC")
  const [renamingFeed, setRenamingFeed] = useState(false)
  const [renameFeedName, setRenameFeedName] = useState("")
  const [hasUnsavedChanges, setHasUnsavedChanges] = useState(false)

  const [hashtagList, setHashtagList] = useState<string[]>([])
  const [starterPackUrl, setStarterPackUrl] = useState("")
  const [listUrl, setListUrl] = useState("")
  
  // Store selected names from suggestions (for proper display)
  const [selectedFeedName, setSelectedFeedName] = useState("")
  const [selectedListName, setSelectedListName] = useState("")
  const [selectedStarterPackName, setSelectedStarterPackName] = useState("")
  
  // Store selected descriptions from suggestions (for tooltips)
  const [selectedFeedDescription, setSelectedFeedDescription] = useState("")
  const [selectedListDescription, setSelectedListDescription] = useState("")
  const [selectedStarterPackDescription, setSelectedStarterPackDescription] = useState("")

  // Feed generation progress state
  const [generationProgress, setGenerationProgress] = useState<GenerationProgress>({
    isGenerating: false,
    jobId: null,
    progress: 0,
    currentAction: "",
    currentStep: "",
    stepName: "",
    error: null
  })
  const pollingRef = useRef<ReturnType<typeof setInterval> | null>(null)

  const [blueskyRedirectCountdown, setBlueskyRedirectCountdown] = useState<number | null>(null)
  const blueskyRedirectRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const [digestPromptFeedId, setDigestPromptFeedId] = useState<string | null>(null)
  const handledNewFeedRef = useRef<Set<string>>(new Set())
  const contentGenerationIsRegenerationRef = useRef(false)

  const clearBlueskyTimer = () => {
    if (blueskyRedirectRef.current) {
      clearInterval(blueskyRedirectRef.current)
      blueskyRedirectRef.current = null
    }
  }

  const dismissBlueskyCountdown = () => {
    clearBlueskyTimer()
    setBlueskyRedirectCountdown(null)
  }

  const cancelAndGoToFeeds = () => {
    dismissBlueskyCountdown()
    router.push('/feeds')
  }

  // Activate feed confirmation state


  // Source suggestions state
  const [sourceSuggestionsDialogOpen, setSourceSuggestionsDialogOpen] = useState(false)
  const [sourceSuggestions, setSourceSuggestions] = useState<Array<{
    type: string;
    label: string;
    config: any;
    rationale: string;
    priority: string;
  }>>([])
  const [selectedSuggestions, setSelectedSuggestions] = useState<Set<number>>(new Set())
  const [loadingSuggestions, setLoadingSuggestions] = useState(false)
  const [gettingSuggestions, setGettingSuggestions] = useState(false)

  // Track original values to detect actual changes
  const [originalFeedData, setOriginalFeedData] = useState<{
    sources: Source[]
    prioritizePrefs: Preference[]
    hidePrefs: Preference[]
    includeReplies: boolean
    engagementInfluence: number
    relevanceWeight: number
    popularityWeight: number
    recencyWeight: number
    schedulingEnabled: boolean
    scheduleTime: string
    feedName: string
    selectedTimezone: string
    feedStyle: string
  } | null>(null)

  const router = useRouter()

  // Handler for preset selection
  const handlePresetChange = (preset: string) => {
    if (preset) {
      const weights = rankingPresets[preset as keyof typeof rankingPresets]
      setRelevancePoints(weights.relevance)
      setPopularityPoints(weights.popularity)
      setRecencyPoints(weights.recency)
      setFeedStyle(preset as any)
      setHasUnsavedChanges(true)
    }
  }

  // Handler for stepper changes
  const handlePointsChange = (type: 'relevance' | 'popularity' | 'recency', delta: number) => {
    const currentValues = {
      relevance: relevancePoints,
      popularity: popularityPoints,
      recency: recencyPoints
    }
    
    const newValue = Math.max(0, currentValues[type] + delta)
    const maxAllowed = currentValues[type] + remainingPoints
    const finalValue = Math.min(newValue, maxAllowed)
    
    if (type === 'relevance') {
      setRelevancePoints(finalValue)
    } else if (type === 'popularity') {
      setPopularityPoints(finalValue)
    } else {
      setRecencyPoints(finalValue)
    }
    
    // Auto-detect preset using the new values
    const newRelevance = type === 'relevance' ? finalValue : relevancePoints
    const newPopularity = type === 'popularity' ? finalValue : popularityPoints
    const newRecency = type === 'recency' ? finalValue : recencyPoints
    
    setFeedStyle(detectPreset(newRelevance, newPopularity, newRecency))
    setHasUnsavedChanges(true)
  }

  // Component for preset slider preview in tooltips
  const PresetSliderPreview: React.FC<{
    label: string
    value: number
    color: string
    icon: React.ReactNode
  }> = ({ label, value, color, icon }) => {
    return (
      <div className="flex items-center gap-2">
        <div className="flex items-center gap-1 min-w-0 flex-1">
          {icon}
          <span className="text-xs font-medium truncate">{label}</span>
        </div>
        <div className="flex items-center gap-1 min-w-0">
          <div className="w-16 h-1.5 bg-gray-200 rounded-full overflow-hidden">
            <div 
              className={`h-full ${color} rounded-full transition-all duration-300`}
              style={{ width: `${value}%` }}
            />
          </div>
          <span className="text-xs text-gray-500 min-w-0">
            {value}pts
          </span>
        </div>
      </div>
    )
  }

  // Load feeds using new API
  useEffect(() => {
    const loadFeeds = async () => {
      try {
        const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
        const userDid = session.did

        // Initialize user's timezone
        const detectedTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone
        setSelectedTimezone(detectedTimezone)

        if (userDid) {
          console.log("Loading feeds for user:", userDid)
          const response = await getUserFeeds()
          
          if (response.success && response.data?.feeds) {
            const feedList = response.data.feeds.map(feed => ({
              id: feed.id,
              name: feed.name,
              is_active: feed.is_active,
              sources: feed.sources || [],
              preferences: {
                preferences: feed.preferences?.preferences || [],
                exclusions: feed.preferences?.exclusions || [],
                include_replies: feed.preferences?.include_replies ?? true
              },
              schedule: feed.schedule || { enabled: false, type: "manual" },
              created_at: feed.created_at || new Date().toISOString(),
              updated_at: feed.updated_at || new Date().toISOString(),
              last_generated_at: feed.last_generated_at
            }))
            console.log("Loaded feeds:", feedList)
            
            setFeeds(feedList)
            
            // Check for feed ID in URL parameters
            const urlParams = new URLSearchParams(window.location.search)
            const feedId = urlParams.get('feed')
            const isNewFeed = urlParams.get('new') === 'true'
            
            let targetFeed: ContentFeed | undefined
            if (feedId) {
              // Load specific feed from URL parameter
              targetFeed = feedList.find(f => f.id === feedId)
            }
            
            // Fall back to active feed or first feed
            if (!targetFeed) {
              targetFeed = feedList.find(f => f.is_active) || feedList[0]
            }
            
            if (targetFeed) {
              setCurrentFeed(targetFeed)
              setSources(targetFeed.sources)
              setPrioritizePrefs(targetFeed.preferences.preferences)
              setHidePrefs(targetFeed.preferences.exclusions)
              setIncludeReplies(targetFeed.preferences.include_replies ?? true)
              const alpha = targetFeed.preferences.engagement_influence ?? 0.3
              setEngagementInfluence(alpha)
              
              // Load ranking weights
                              const relevance = targetFeed.preferences.relevance_weight ?? 0.4
                const popularity = targetFeed.preferences.popularity_weight ?? 0.3
                const recency = targetFeed.preferences.recency_weight ?? 0.3
                const points = weightsToPoints(relevance, popularity, recency)
                setRelevancePoints(points.relevance)
                setPopularityPoints(points.popularity)
                setRecencyPoints(points.recency)
                
                // Load saved feed style, or detect from weights if not saved
                const savedFeedStyle = targetFeed.preferences.feed_style
                if (savedFeedStyle && ['focused', 'fresh', 'balanced', 'trending'].includes(savedFeedStyle)) {
                  setFeedStyle(savedFeedStyle as 'focused' | 'fresh' | 'balanced' | 'trending')
                } else {
                  setFeedStyle(detectPreset(points.relevance, points.popularity, points.recency))
                }
              
              setSchedulingEnabled(targetFeed.schedule.enabled)
              setScheduleTime(targetFeed.schedule.time || "01:00")
              setSelectedTimezone(targetFeed.schedule.timezone || detectedTimezone)
              
              // Store original values for change detection
              setOriginalFeedData({
                sources: targetFeed.sources,
                prioritizePrefs: targetFeed.preferences.preferences,
                hidePrefs: targetFeed.preferences.exclusions,
                includeReplies: targetFeed.preferences.include_replies ?? true,
                engagementInfluence: targetFeed.preferences.engagement_influence ?? 0.3,
                relevanceWeight: targetFeed.preferences.relevance_weight ?? 0.4,
                popularityWeight: targetFeed.preferences.popularity_weight ?? 0.3,
                recencyWeight: targetFeed.preferences.recency_weight ?? 0.3,
                feedStyle: targetFeed.preferences.feed_style ?? 'balanced',
                schedulingEnabled: targetFeed.schedule.enabled,
                scheduleTime: targetFeed.schedule.time || "01:00",
                feedName: targetFeed.name,
                selectedTimezone: targetFeed.schedule.timezone || detectedTimezone
              })

            }
          } else if (response.error) {
            console.error("Failed to load feeds:", response.error)
            // If no feeds exist, redirect to feeds page to create first feed
            router.push('/feeds?newuser=true')
          }
        }
      } catch (error) {
        console.error("Error loading feeds:", error)
        toast.error("Failed to load feeds")
      } finally {
        setIsLoading(false)
      }
    }

    loadFeeds()
  }, [])

  // Track changes to mark as unsaved - only when values differ from original
  useEffect(() => {
    if (currentFeed && !isLoading && originalFeedData) {
      const currentFeedName = renameFeedName || currentFeed.name
      const hasChanges = 
        JSON.stringify(sources) !== JSON.stringify(originalFeedData.sources) ||
        JSON.stringify(prioritizePrefs) !== JSON.stringify(originalFeedData.prioritizePrefs) ||
        JSON.stringify(hidePrefs) !== JSON.stringify(originalFeedData.hidePrefs) ||
        includeReplies !== originalFeedData.includeReplies ||
        engagementInfluence !== originalFeedData.engagementInfluence ||
        schedulingEnabled !== originalFeedData.schedulingEnabled ||
        scheduleTime !== originalFeedData.scheduleTime ||
        selectedTimezone !== originalFeedData.selectedTimezone ||
        currentFeedName !== originalFeedData.feedName
      
      setHasUnsavedChanges(hasChanges)
    }
  }, [sources, prioritizePrefs, hidePrefs, includeReplies, engagementInfluence, feedStyle, schedulingEnabled, scheduleTime, selectedTimezone, renameFeedName, currentFeed, isLoading, originalFeedData])

  // Reset unsaved changes when switching feeds
  useEffect(() => {
    if (currentFeed) {
      setHasUnsavedChanges(false)
      // Update original values when switching feeds
      setOriginalFeedData({
        sources: currentFeed.sources,
        prioritizePrefs: currentFeed.preferences.preferences,
        hidePrefs: currentFeed.preferences.exclusions,
        includeReplies: currentFeed.preferences.include_replies ?? true,
        engagementInfluence: currentFeed.preferences.engagement_influence ?? 0.3,
        relevanceWeight: currentFeed.preferences.relevance_weight ?? 0.4,
        popularityWeight: currentFeed.preferences.popularity_weight ?? 0.3,
        recencyWeight: currentFeed.preferences.recency_weight ?? 0.3,
        feedStyle: currentFeed.preferences.feed_style ?? 'balanced',
        schedulingEnabled: currentFeed.schedule.enabled,
        scheduleTime: currentFeed.schedule.time || "01:00",
        feedName: currentFeed.name,
        selectedTimezone: currentFeed.schedule.timezone || "UTC"
      })
    }
  }, [currentFeed?.id])

  // Warn before leaving with unsaved changes
  useEffect(() => {
    const handleBeforeUnload = (e: BeforeUnloadEvent) => {
      if (hasUnsavedChanges) {
        e.preventDefault()
        e.returnValue = ''
      }
    }

    window.addEventListener('beforeunload', handleBeforeUnload)
    return () => window.removeEventListener('beforeunload', handleBeforeUnload)
  }, [hasUnsavedChanges])

  // Polling cleanup
  useEffect(() => {
    return () => {
      if (pollingRef.current) {
        clearInterval(pollingRef.current)
        pollingRef.current = null
      }
    }
  }, [])

  const startBlueskyRedirectForNewFeed = async (feedId: string) => {
    try {
      const alreadyActive = feeds.some(f => f.id === feedId && f.is_active)
      if (!alreadyActive) {
        const activation = await updateUserFeed(feedId, { is_active: true })
        if (!activation.success) {
          toast.error("Couldn't activate the new feed: " + activation.error)
          return
        }
        setFeeds(prev => prev.map(f => {
          const next = f.id === feedId
          return f.is_active === next ? f : { ...f, is_active: next }
        }))
        setCurrentFeed(prev => prev && prev.id === feedId ? { ...prev, is_active: true } : prev)
      }
    } catch (err) {
      console.error("Failed to activate new feed before redirect:", err)
      toast.error("Couldn't activate the new feed")
      return
    }

    handledNewFeedRef.current.add(feedId)

    const params = new URLSearchParams(window.location.search)
    if (params.has("new")) {
      params.delete("new")
      const next = window.location.pathname + (params.toString() ? "?" + params.toString() : "")
      window.history.replaceState({}, "", next)
    }

    setDigestPromptFeedId(feedId)
  }

  const startBlueskyCountdown = () => {
    clearBlueskyTimer()
    setBlueskyRedirectCountdown(5)
    blueskyRedirectRef.current = setInterval(() => {
      setBlueskyRedirectCountdown(prev => {
        if (prev === null) return prev
        if (prev > 1) return prev - 1
        clearBlueskyTimer()
        window.location.href = BLUESKY_FEED_URL
        return 0
      })
    }, 1000)
  }

  useEffect(() => clearBlueskyTimer, [])

  const deriveStep = (progress: number, status: string): { step: string; stepName: string } => {
    if (status === 'completed') return { step: 'completed', stepName: 'Completed' }
    if (status === 'failed') return { step: 'failed', stepName: 'Failed' }
    if (progress < 40) return { step: 'collection', stepName: 'Sources' }
    if (progress <= 55) return { step: 'preferences', stepName: 'Preferences' }
    if (progress < 85) return { step: 'exclusions', stepName: 'Exclusions' }
    if (progress < 100) return { step: 'completion', stepName: 'Completion' }
    return { step: 'completed', stepName: 'Completed' }
  }

  const startPolling = (jobId: string) => {
    if (pollingRef.current) {
      clearInterval(pollingRef.current)
    }

    console.log(`Starting progress polling for job ${jobId}`)
    let errorCount = 0

    const poll = async () => {
      try {
        const res = await fetch(`${API_BASE_URL}/api/feed/job-status/${jobId}`, { credentials: 'include' })
        if (!res.ok) {
          errorCount++
          if (errorCount >= 5) {
            clearInterval(pollingRef.current!)
            pollingRef.current = null
            setGenerationProgress(prev => ({ ...prev, isGenerating: false, jobId: null, error: "Connection error" }))
          }
          return
        }
        errorCount = 0
        const data = await res.json()
        const { step, stepName } = deriveStep(data.progress, data.status)

        setGenerationProgress(prev => ({
          ...prev,
          progress: data.progress || 0,
          currentAction: data.action || "",
          currentStep: step,
          stepName: stepName,
          error: data.error ? (data.errorMessage || "Unknown error") : null
        }))

        if (data.complete) {
          clearInterval(pollingRef.current!)
          pollingRef.current = null

          if (data.error) {
            console.log("Feed generation failed (polling)")
            setGenerationProgress(prev => ({ ...prev, isGenerating: false, jobId: null }))
          } else {
            console.log("Feed generation completed (polling)")
            trackFeedContentGenerated(contentGenerationIsRegenerationRef.current)
            setTimeout(() => {
              setGenerationProgress(prev => ({ ...prev, isGenerating: false, jobId: null }))

              const urlParams = new URLSearchParams(window.location.search)
              const isNewFeedFlow = urlParams.get('new') === 'true'
              const feedId = urlParams.get('feed')

              if (isNewFeedFlow && feedId && !handledNewFeedRef.current.has(feedId)) {
                startBlueskyRedirectForNewFeed(feedId)
              } else {
                router.push('/feeds')
              }
            }, 2000)
          }
        }
      } catch (err) {
        console.error('Polling error:', err)
        errorCount++
        if (errorCount >= 5) {
          clearInterval(pollingRef.current!)
          pollingRef.current = null
          setGenerationProgress(prev => ({ ...prev, isGenerating: false, jobId: null, error: "Connection error" }))
        }
      }
    }

    poll()
    pollingRef.current = setInterval(poll, 1500)
  }

  const createMainFeed = async (userDid: string) => {
    try {
      console.log("Creating main feed for new user")
      const response = await createUserFeed({
        name: "Main",
        sources: [{
          type: "following",
          label: "Your following timeline",
          config: { type: "following" },
          order_index: 0
        }],
        preferences: {
          preferences: [],
          exclusions: [
            {
              id: `default_nudity_${Date.now()}`,
              content: "Nudity, sexual content, or NSFW material",
              importance: "strongly_dont_want"
            },
            {
              id: `default_politics_${Date.now() + 1}`,
              content: "Political discussions, partisan content, or political debates",
              importance: "dont_want"
            }
          ],
          exclude_replies: false
        }
      })

      if (response.success) {
        trackFeedCreated("main")

        // Automatically activate the first feed
        const feedId = response.data?.feed_id
        if (feedId) {
          await updateUserFeed(feedId, { is_active: true })
          
          // Create default schedule for the new feed
          const defaultSchedule = {
            enabled: true,
            regenerationTime: "01:00",
            daysOfWeek: "mon,tue,wed,thu,fri,sat,sun",
            timezone: selectedTimezone
          }
          
          const scheduleResponse = await updateFeedSchedule(feedId, defaultSchedule)
          if (!scheduleResponse.success) {
            console.error("Failed to create schedule for new feed:", scheduleResponse.error)
          }
        }
        
        // Reload feeds after creating main feed
        const feedsResponse = await getUserFeeds()
        if (feedsResponse.success && feedsResponse.data?.feeds) {
          const feedList = feedsResponse.data.feeds.map(feed => ({
            id: feed.id,
            name: feed.name,
            is_active: feed.is_active,
            sources: feed.sources || [],
            preferences: {
              preferences: feed.preferences?.preferences || [],
              exclusions: feed.preferences?.exclusions || [],
              include_replies: feed.preferences?.include_replies ?? true,
              engagement_influence: feed.preferences?.engagement_influence ?? 0.3,
              relevance_weight: feed.preferences?.relevance_weight ?? 0.4,
              popularity_weight: feed.preferences?.popularity_weight ?? 0.3,
              recency_weight: feed.preferences?.recency_weight ?? 0.3,
              feed_style: feed.preferences?.feed_style ?? 'balanced'
            },
            schedule: feed.schedule || { enabled: false, type: "manual" },
            created_at: feed.created_at || new Date().toISOString(),
            updated_at: feed.updated_at || new Date().toISOString(),
            last_generated_at: feed.last_generated_at
          }))
          setFeeds(feedList)
          const mainFeed = feedList.find(f => f.name === "Main") || feedList[0]
          if (mainFeed) {
            setCurrentFeed(mainFeed)
            setSources(mainFeed.sources)
            setPrioritizePrefs(mainFeed.preferences.preferences)
            setHidePrefs(mainFeed.preferences.exclusions)
            setIncludeReplies(mainFeed.preferences.include_replies ?? true)
            const alpha = mainFeed.preferences.engagement_influence ?? 0.3
            setEngagementInfluence(alpha)
            
            // Load ranking weights
                          const relevance = mainFeed.preferences.relevance_weight ?? 0.4
              const popularity = mainFeed.preferences.popularity_weight ?? 0.3
              const recency = mainFeed.preferences.recency_weight ?? 0.3
              const points = weightsToPoints(relevance, popularity, recency)
              setRelevancePoints(points.relevance)
              setPopularityPoints(points.popularity)
              setRecencyPoints(points.recency)
              
              // Load saved feed style, or detect from weights if not saved
              const savedFeedStyle = mainFeed.preferences.feed_style
              if (savedFeedStyle && ['focused', 'fresh', 'balanced', 'trending'].includes(savedFeedStyle)) {
                setFeedStyle(savedFeedStyle as 'focused' | 'fresh' | 'balanced' | 'trending')
              } else {
                setFeedStyle(detectPreset(points.relevance, points.popularity, points.recency))
              }
            
            setSchedulingEnabled(mainFeed.schedule.enabled)
            setScheduleTime(mainFeed.schedule.time || "01:00")
            setSelectedTimezone(mainFeed.schedule.timezone || selectedTimezone)

            // Auto-trigger tutorial for first-time users
            setTimeout(() => {
              startTutorial()
            }, 1000) // Longer delay for first-time setup
          }
        }
        toast.success("Created main feed with daily generation at 1:00 AM")
      } else {
        toast.error("Failed to create main feed: " + response.error)
      }
    } catch (error) {
      console.error("Error creating main feed:", error)
      toast.error("Error creating main feed")
    }
  }

  const saveCurrentFeedData = async (): Promise<boolean> => {
    return await saveCurrentFeedDataWithSources(sources)
  }

  const saveCurrentFeedDataWithSources = async (sourcesToSave: Source[]): Promise<boolean> => {
    if (!currentFeed) return false

    try {
      const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
      const userDid = session.did

      if (userDid) {
        // Save feed data (without schedule)
        const weights = pointsToWeights(relevancePoints, popularityPoints, recencyPoints)
        const feedData = {
          name: currentFeed.name,
          sources: sourcesToSave,
          preferences: {
            preferences: prioritizePrefs,
            exclusions: hidePrefs,
            include_replies: includeReplies,
            engagement_influence: engagementInfluence,
            relevance_weight: weights.relevance,
            popularity_weight: weights.popularity,
            recency_weight: weights.recency,
            feed_style: feedStyle
          }
        }

        console.log("Saving feed data:", feedData)
        const feedResponse = await updateUserFeed(currentFeed.id, feedData)

        if (!feedResponse.success) {
          console.error("Failed to save feed:", feedResponse.error)
          toast.error("Failed to save feed changes")
          return false
        }

        // Save schedule data separately using the new per-feed API
        const scheduleData = {
          enabled: schedulingEnabled,
          regenerationTime: scheduleTime,
          daysOfWeek: "mon,tue,wed,thu,fri,sat,sun",
          timezone: selectedTimezone
        }

        console.log("Saving schedule data:", scheduleData)
        const scheduleResponse = await updateFeedSchedule(currentFeed.id, scheduleData)

        if (!scheduleResponse.success) {
          console.error("Failed to save schedule:", scheduleResponse.error)
          toast.error("Failed to save schedule changes")
          return false
        }

        console.log("Feed and schedule saved successfully")
        setHasUnsavedChanges(false)
        
        // Update the originalFeedData to reflect the saved state
        setOriginalFeedData({
          sources: sourcesToSave,
          prioritizePrefs: prioritizePrefs,
          hidePrefs: hidePrefs,
          includeReplies: includeReplies,
          engagementInfluence: engagementInfluence,
          relevanceWeight: relevancePoints,
          popularityWeight: popularityPoints,
          recencyWeight: recencyPoints,
          schedulingEnabled: schedulingEnabled,
          scheduleTime: scheduleTime,
          selectedTimezone: selectedTimezone,
          feedName: currentFeed.name,
          feedStyle: feedStyle
        })
        
        // Update the currentFeed state to reflect the saved data
        setCurrentFeed(prev => prev ? {
          ...prev,
          sources: sourcesToSave,
          preferences: {
            preferences: prioritizePrefs,
            exclusions: hidePrefs,
            include_replies: includeReplies,
            engagement_influence: engagementInfluence,
            relevance_weight: weights.relevance,
            popularity_weight: weights.popularity,
            recency_weight: weights.recency,
            feed_style: feedStyle
          },
          schedule: {
            enabled: schedulingEnabled,
            type: "daily",
            time: scheduleTime,
            timezone: selectedTimezone
          }
        } : null)
        
        return true
      }
    } catch (error) {
      console.error("Error saving feed:", error)
      toast.error("Failed to save feed changes")
      return false
    }
    
    return false
  }

  const addSource = () => {
    if (!selectedSourceType) return

    const newSource: Source = {
      id: editingSourceId || Date.now().toString(),
      type: selectedSourceType as any,
      label: "",
      is_enabled: true,
    }

    switch (selectedSourceType) {
      case "feed":
        if (!feedUrl) return
        newSource.label = feedUrl // Store the full URL, display will be formatted
        // Use real name from suggestion if available, otherwise extract from URL
        const feedDisplayName = selectedFeedName || extractFeedName(feedUrl)
        newSource.config = { type: "feed", value: feedUrl, name: feedDisplayName, description: selectedFeedDescription || "" }
        break
      case "following":
        newSource.label = "Accounts you follow"
        newSource.config = { type: "following" }
        break
      case "accounts":
        if (selectedAccounts.length === 0) return
        newSource.label = selectedAccounts.join(", ") // Store the accounts, display will be formatted
        newSource.config = { type: "accounts", accounts: selectedAccounts }
        break
      case "search":
        if (!searchQuery) return
        newSource.label = searchQuery // Store the query, display will be formatted
        newSource.config = { type: "search", value: searchQuery }
        break
      case "hashtags":
        if (hashtagList.length === 0) return
        newSource.label = hashtagList.map(tag => `#${tag}`).join(", ")
        newSource.config = { type: "hashtags", hashtags: hashtagList }
        break
      case "starter-pack":
        if (!starterPackUrl) return
        // Use real name from suggestion if available, otherwise extract from URL
        const starterPackDisplayName = selectedStarterPackName || extractStarterPackName(starterPackUrl)
        newSource.label = starterPackDisplayName
        newSource.config = { type: "starter-pack", url: starterPackUrl, name: starterPackDisplayName, description: selectedStarterPackDescription || "" }
        break
      case "lists":
        if (!listUrl) return
        // Use real name from suggestion if available, otherwise extract from URL
        const listDisplayName = selectedListName || extractListName(listUrl)
        newSource.label = listDisplayName
        newSource.config = { type: "lists", url: listUrl, name: listDisplayName, description: selectedListDescription || "" }
        break
    }

    if (editingSourceId) {
      setSources(sources.map((source) => (source.id === editingSourceId ? { ...newSource, is_enabled: source.is_enabled } : source)))
      setEditingSourceId(null)
    } else {
      setSources([...sources, newSource])
    }

    setSourceDialogOpen(false)
    resetSourceForm()
  }

  const editSource = (id: string) => {
    const sourceToEdit = sources.find((source) => source.id === id)
    if (!sourceToEdit) return

    setEditingSourceId(id)
    setSelectedSourceType(sourceToEdit.type)

    switch (sourceToEdit.type) {
      case "feed":
        setFeedUrl(sourceToEdit.config?.value || "")
        setSelectedFeedName(sourceToEdit.config?.name || "") // Preserve real name
        setSelectedFeedDescription(sourceToEdit.config?.description || "") // Preserve description
        break
      case "following":
        // Nothing to set
        break
      case "accounts":
        setSelectedAccounts(sourceToEdit.config?.accounts || [])
        break
      case "search":
        setSearchQuery(sourceToEdit.config?.value || "")
        break
      case "hashtags":
        setHashtagList(sourceToEdit.config?.hashtags || [])
        break
      case "starter-pack":
        setStarterPackUrl(sourceToEdit.config?.url || "")
        setSelectedStarterPackName(sourceToEdit.config?.name || "") // Preserve real name
        break
      case "lists":
        setListUrl(sourceToEdit.config?.url || "")
        setSelectedListName(sourceToEdit.config?.name || "") // Preserve real name
        break
    }

    setSourceDialogOpen(true)
  }

  const addPreference = (type: "prioritize" | "hide") => {
    if (!prefDescription || !prefIntensity) return

    const newPref: Preference = {
      id: Date.now().toString(),
      content: prefDescription,
      importance: prefIntensity as any,
      enabled: true,
    }

    if (type === "prioritize") {
      if (editingPrioritizePrefId) {
        setPrioritizePrefs(
          prioritizePrefs.map((pref) => (pref.id === editingPrioritizePrefId ? { ...newPref, id: pref.id, enabled: pref.enabled } : pref)),
        )
        setEditingPrioritizePrefId(null)
      } else {
        setPrioritizePrefs([...prioritizePrefs, newPref])
        // Mark as newly added for prioritized suggestions
        markPreferenceAsNew(newPref.content)
      }
      setPrioritizeDialogOpen(false)
    } else {
      if (editingHidePrefId) {
        setHidePrefs(hidePrefs.map((pref) => (pref.id === editingHidePrefId ? { ...newPref, id: pref.id, enabled: pref.enabled } : pref)))
        setEditingHidePrefId(null)
      } else {
        setHidePrefs([...hidePrefs, newPref])
        // Mark as newly added for prioritized suggestions
        markPreferenceAsNew(newPref.content)
      }
      setHideDialogOpen(false)
    }

    setPrefDescription("")
    setPrefIntensity("")
  }

  const editPreference = (id: string, type: "prioritize" | "hide") => {
    let prefToEdit: Preference | undefined

    if (type === "prioritize") {
      prefToEdit = prioritizePrefs.find((pref) => pref.id === id)
      if (prefToEdit) {
        setEditingPrioritizePrefId(id)
        setPrefDescription(prefToEdit.content)
        setPrefIntensity(prefToEdit.importance)
        setPrioritizeDialogOpen(true)
      }
    } else {
      prefToEdit = hidePrefs.find((pref) => pref.id === id)
      if (prefToEdit) {
        setEditingHidePrefId(id)
        setPrefDescription(prefToEdit.content)
        setPrefIntensity(prefToEdit.importance)
        setHideDialogOpen(true)
      }
    }
  }

  const resetSourceForm = () => {
    setSelectedSourceType("")
    setFeedUrl("")
    setSearchQuery("")
    setAccountHandle("")
    setSelectedAccounts([])
    setHashtagList([])
    setStarterPackUrl("")
    setListUrl("")
    setEditingSourceId(null)
    // Clear selected names from suggestions
    setSelectedFeedName("")
    setSelectedListName("")
    setSelectedStarterPackName("")
    // Clear selected descriptions from suggestions
    setSelectedFeedDescription("")
    setSelectedListDescription("")
    setSelectedStarterPackDescription("")
  }

  const handleSourceDialogOpenChange = (open: boolean) => {
    if (!open) {
      resetSourceForm()
    }
    setSourceDialogOpen(open)
  }

  const handlePrioritizeDialogOpenChange = (open: boolean) => {
    if (!open) {
      setPrefDescription("")
      setPrefIntensity("")
      setEditingPrioritizePrefId(null)
    }
    setPrioritizeDialogOpen(open)
  }

  const handleHideDialogOpenChange = (open: boolean) => {
    if (!open) {
      setPrefDescription("")
      setPrefIntensity("")
      setEditingHidePrefId(null)
    }
    setHideDialogOpen(open)
  }

  const removeSource = (id: string) => {
    setSources(sources.filter((s) => s.id !== id))
  }

  const removePreference = (id: string, type: "prioritize" | "hide") => {
    if (type === "prioritize") {
      setPrioritizePrefs(prioritizePrefs.filter((p) => p.id !== id))
    } else {
      setHidePrefs(hidePrefs.filter((p) => p.id !== id))
    }
  }

  const addAccount = () => {
    if (accountHandle && !selectedAccounts.includes(accountHandle)) {
      setSelectedAccounts([...selectedAccounts, accountHandle])
      setAccountHandle("")
    }
  }

  const removeAccount = (handle: string) => {
    setSelectedAccounts(selectedAccounts.filter((a) => a !== handle))
  }

  // Helper functions for new source types
  const extractFeedName = (url: string) => {
    if (!url) return "Unknown Feed";
    
    // Handle Bluesky URLs: https://bsky.app/profile/handle/feed/feedname
    if (url.includes('bsky.app/profile/')) {
      const parts = url.split('/');
      const feedIndex = parts.indexOf('feed');
      if (feedIndex !== -1 && parts[feedIndex + 1]) {
        const feedName = parts[feedIndex + 1].replace(/[?#].*$/, ''); // Remove query params
        return feedName || "Custom Feed";
      }
      // Fallback: return the handle if no feed name found
      const profileIndex = parts.indexOf('profile');
      if (profileIndex !== -1 && parts[profileIndex + 1]) {
        const handle = parts[profileIndex + 1].replace(/[?#].*$/, '');
        return `${handle}'s Feed`;
      }
    }
    
    // Handle AT Protocol URIs: at://did:plc:xyz/app.bsky.feed.generator/feedname
    if (url.includes('at://') && url.includes('app.bsky.feed.generator/')) {
      const feedName = url.split('/').pop()?.replace(/[?#].*$/, '') || "Custom Feed";
      return feedName;
    }
    
    // Handle direct feed names or other formats
    const cleanUrl = url.replace(/[?#].*$/, ''); // Remove query params
    const lastSegment = cleanUrl.split('/').pop() || url;
    return lastSegment || "Custom Feed";
  }

  const extractStarterPackName = (url: string) => {
    if (!url) return "Unknown Starter Pack";
    
    // Handle Bluesky URLs: https://bsky.app/starter-pack/handle/packname
    if (url.includes('bsky.app/starter-pack/')) {
      const parts = url.split('/starter-pack/');
      if (parts[1]) {
        const pathParts = parts[1].replace(/[?#].*$/, '').split('/'); // Remove query params
        if (pathParts[1]) {
          return pathParts[1] || "Starter Pack"; // Return the pack name
        }
        return `${pathParts[0]}'s Starter Pack`; // Return the handle with context
      }
    }
    
    // Handle blueskydirectory.com URLs (legacy support)
    if (url.includes('blueskydirectory.com/starter-packs/')) {
      const packName = url.split('/starter-packs/').pop()?.replace(/[?#].*$/, '') || 'Starter Pack';
      return packName;
    }
    
    // Handle AT Protocol URIs: at://did:plc:xyz/app.bsky.graph.starterpack/packname
    if (url.includes('at://') && url.includes('app.bsky.graph.starterpack/')) {
      const packName = url.split('/').pop()?.replace(/[?#].*$/, '') || 'Starter Pack';
      return packName;
    }
    
    // Fallback for any other format
    const cleanUrl = url.replace(/[?#].*$/, '');
    const lastSegment = cleanUrl.split('/').pop() || url;
    return lastSegment || "Starter Pack";
  }

  const extractListName = (url: string) => {
    if (!url) return "Unknown List";
    
    // Handle Bluesky URLs: https://bsky.app/profile/handle/lists/listname
    if (url.includes('bsky.app/profile/') && url.includes('/lists/')) {
      const parts = url.split('/lists/');
      if (parts[1]) {
        const listName = parts[1].split('/')[0].replace(/[?#].*$/, ''); // Remove query params and trailing parts
        return listName || "List";
      }
    }
    
    // Handle blueskydirectory.com URLs (legacy support)
    if (url.includes('blueskydirectory.com/lists/')) {
      const listName = url.split('/lists/').pop()?.replace(/[?#].*$/, '') || 'List';
      return listName;
    }
    
    // Handle AT Protocol URIs: at://did:plc:xyz/app.bsky.graph.list/listname
    if (url.includes('at://') && url.includes('app.bsky.graph.list/')) {
      const listName = url.split('/').pop()?.replace(/[?#].*$/, '') || 'List';
      return listName;
    }
    
    // Fallback for any other format
    const cleanUrl = url.replace(/[?#].*$/, '');
    const lastSegment = cleanUrl.split('/').pop() || url;
    return lastSegment || "List";
  }

  const addHashtag = () => {
    if (searchQuery && !hashtagList.includes(searchQuery.replace('#', ''))) {
      setHashtagList([...hashtagList, searchQuery.replace('#', '')])
      setSearchQuery("")
    }
  }

  const removeHashtag = (hashtag: string) => {
    setHashtagList(hashtagList.filter(tag => tag !== hashtag))
  }

  const formatSourceLabel = (source: Source) => {
    switch (source.type) {
      case "search":
        const searchValue = source.config?.value || "";
        return `Search "${searchValue}"`;
      case "feed":
        const feedValue = source.config?.value || "";
        // Prioritize stored name over extraction
        const feedName = source.config?.name || extractFeedName(feedValue);
        return `Custom Feed "${feedName}"`;
      case "accounts":
        const accounts = source.config?.accounts || [];
        const cleanAccounts = accounts.map((acc: string) => acc.replace(/^@/, '')).join(', ');
        return `Accounts "${cleanAccounts}"`;
      case "following":
        return "Accounts you follow";
      case "hashtags":
        const hashtags = source.config?.hashtags || [];
        return `Hashtags ${hashtags.map((tag: string) => `#${tag}`).join(', ')}`;
      case "starter-pack":
        // Prioritize stored name over extraction
        const packName = source.config?.name || extractStarterPackName(source.config?.url || "");
        return `Starter Pack "${packName}"`;
      case "lists":
        // Prioritize stored name over extraction  
        const listName = source.config?.name || extractListName(source.config?.url || "");
        return `List "${listName}"`;
      default:
        return source.label;
    }
  }

  const getSourceDescription = (source: Source) => {
    switch (source.type) {
      case "feed":
        return source.config?.description || "A custom Bluesky feed";
      case "starter-pack":
        return source.config?.description || "A Bluesky starter pack with curated accounts to follow";
      case "lists":
        return source.config?.description || "A curated list of Bluesky accounts";
      case "search":
        const searchValue = source.config?.value || "";
        return `Posts containing: "${searchValue}"`;
      case "accounts":
        const accounts = source.config?.accounts || [];
        return `Posts from ${accounts.length} specific account${accounts.length !== 1 ? 's' : ''}`;
      case "following":
        return "Posts from accounts you follow";
      case "hashtags":
        const hashtags = source.config?.hashtags || [];
        return `Posts containing hashtags: ${hashtags.map((tag: string) => `#${tag}`).join(', ')}`;
      default:
        return "A post source for your feed";
    }
  }

  const shouldShowTooltip = (source: Source) => {
    // Show tooltips for sources that might have descriptions or benefit from additional context
    return ['feed', 'starter-pack', 'lists', 'search', 'accounts', 'hashtags'].includes(source.type);
  }

  const getIntensityColor = (intensity: string) => {
    switch (intensity) {
      case "strongly_want":
        return "bg-indigo-600 text-white"
      case "want":
        return "bg-indigo-400 text-white"
      case "strongly_dont_want":
        return "bg-rose-500 text-white"
      case "dont_want":
        return "bg-rose-300 text-white"
      default:
        return "bg-gray-200"
    }
  }

  const getIntensityLabel = (intensity: string) => {
    switch (intensity) {
      case "strongly_want":
        return "Strongly prefer"
      case "want":
        return "Prefer"
      case "strongly_dont_want":
        return "Never show"
      case "dont_want":
        return "Show less often"
      default:
        return ""
    }
  }



  const getMetadataBadge = (metadata: any, inModal = false) => {
    if (!metadata) return null
    
    if (metadata.source === "ai_follows" && metadata.accounts) {
      const accountsList = metadata.accounts.join(", @")
      return (
        <TooltipProvider>
          <Tooltip delayDuration={300}>
            <TooltipTrigger asChild>
              <div className="bg-blue-50 text-blue-700 text-xs px-2.5 py-1 rounded-full flex items-center gap-1.5 border border-blue-200 hover:bg-blue-100 transition-colors cursor-help flex-shrink-0">
                <div className="w-1.5 h-1.5 rounded-full bg-blue-500"></div>
                <span className="font-medium">AI Generated</span>
              </div>
            </TooltipTrigger>
            <TooltipContent 
              side={inModal ? "left" : "top"}
              className="max-w-sm z-[60]"
              sideOffset={8}
              avoidCollisions={true}
            >
              <div className="space-y-3">
                <div>
                  <h4 className="font-semibold text-sm mb-1">AI-Generated Preference</h4>
                  <p className="text-gray-600 text-xs">Based on your following patterns</p>
                </div>
                
                <div>
                  <p className="text-gray-700 text-sm font-medium mb-2">Contributing accounts:</p>
                  <div className="bg-gray-50 rounded p-2 border">
                    <p className="text-blue-600 text-sm font-mono">
                      @{accountsList}
                    </p>
                  </div>
                </div>
                
                {metadata.generated_at && (
                  <div className="text-gray-500 text-xs pt-2 border-t">
                    Generated {new Date(metadata.generated_at).toLocaleDateString('en-US', { 
                      month: 'short', 
                      day: 'numeric'
                    })}
                  </div>
                )}
              </div>
            </TooltipContent>
          </Tooltip>
        </TooltipProvider>
      )
    }
    
    if (metadata.source === "example") {
      return (
        <TooltipProvider>
          <Tooltip delayDuration={300}>
            <TooltipTrigger asChild>
              <div className="bg-amber-50 text-amber-700 text-xs px-2.5 py-1 rounded-full flex items-center gap-1.5 border border-amber-200 hover:bg-amber-100 transition-colors cursor-help flex-shrink-0">
                <span className="text-xs">💡</span>
                <span className="font-medium">Example</span>
              </div>
            </TooltipTrigger>
            <TooltipContent 
              side={inModal ? "left" : "top"}
              className="max-w-sm z-[60]"
              sideOffset={8}
              avoidCollisions={true}
            >
              <div className="space-y-3">
                <div>
                  <h4 className="font-semibold text-sm mb-1">Example Preference</h4>
                  <p className="text-gray-600 text-xs">Default suggestion to get you started</p>
                </div>
                
                <div className="bg-amber-50 rounded p-3 border border-amber-200">
                  <p className="text-gray-700 text-sm">
                    This is a suggested preference. You can modify or remove it at any time to match your interests.
                  </p>
                </div>
                
                {metadata.generated_at && (
                  <div className="text-gray-500 text-xs pt-2 border-t">
                    Added {new Date(metadata.generated_at).toLocaleDateString('en-US', { 
                      month: 'short', 
                      day: 'numeric' 
                    })}
                  </div>
                )}
              </div>
            </TooltipContent>
          </Tooltip>
        </TooltipProvider>
      )
    }
    
    return null
  }

  const toggleExpandDescription = (id: string) => {
    setExpandedDescriptions((prev) => ({
      ...prev,
      [id]: !prev[id],
    }))
  }

  // Check if text would overflow a single line or has line breaks
  const hasMoreContent = (text: string) => {
    // Check for line breaks
    if (text.includes("\n")) return true

    // Rough estimation: assume ~8-10 characters per "ch" unit
    // For mobile (max-w-md), we have roughly 50-60 characters that fit comfortably
    return text.length > 60
  }

  const formatDescription = (text: string) => {
    // Safety check for undefined or null text
    if (!text) {
      return <span className="block text-gray-400 italic">No description</span>
    }
    
    return text.split("\n").map((line, i) => (
      <span key={i} className="block">
        {line || "\u00A0"}
      </span>
    ))
  }

  const handleSaveFeed = async () => {
    try {
      const success = await saveCurrentFeedData()
      if (success) {
        toast.success("Content feed saved successfully!")
      }
    } catch (error) {
      console.error("Error saving content feed:", error)
      toast.error("An unexpected error occurred while saving")
    }
  }

  const handleSaveAndGenerate = async () => {
    contentGenerationIsRegenerationRef.current = !!currentFeed?.last_generated_at
    trackFeedContentGenerateClick(contentGenerationIsRegenerationRef.current)

    try {
      // First save the feed
      const success = await saveCurrentFeedData()
      if (success && currentFeed) {
        const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
        const userDid = session.did

        if (!userDid) {
          toast.error("You need to be logged in")
          return
        }

        // Always show source suggestions to help users discover more content
        setGettingSuggestions(true)
        toast.success("Finding sources that match your preferences...")
        try {
          await getSourceSuggestions()
          return // Will continue generation from the suggestions dialog
        } finally {
          setGettingSuggestions(false)
        }
      }
    } catch (error) {
      console.error("Error in save and generate:", error)
      toast.error("Failed to save and generate feed")
    }
  }

  const getSourceSuggestions = async () => {
    if (!currentFeed) return

    const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
    const userDid = session.did

    if (!userDid) {
      toast.error("You need to be logged in")
      return
    }

    // Collect newly added preferences for prioritization
    const allPreferences = [...prioritizePrefs, ...hidePrefs]
    const priorityPrefs = allPreferences.filter(pref => 
      newlyAddedPreferences.has(pref.content)
    ).map(pref => ({
      content: pref.content,
      importance: pref.importance
    }))

    console.log(`🎯 PRIORITY PREFERENCE DETECTION:`)
    console.log(`   Found ${priorityPrefs.length} newly added preferences for suggestion prioritization:`)
    priorityPrefs.forEach((pref, i) => {
      console.log(`   Priority ${i+1}: "${pref.content}" [${pref.importance}]`)
    })
    if (priorityPrefs.length === 0) {
      console.log(`   📝 No priority preferences detected - using standard suggestion mode`)
    } else {
      console.log(`   🔥 Sending priority preferences to backend for focused suggestions`)
    }

    setLoadingSuggestions(true)
    try {
      const response = await getFeedSourceSuggestions(currentFeed.id, 4, priorityPrefs)
      
      if (response.success && response.data?.suggestions) {
        setSourceSuggestions(response.data.suggestions)
        setSelectedSuggestions(new Set()) // Clear previous selections
        setSourceSuggestionsDialogOpen(true)
        
        // Clear the "newly added" status for all preferences after getting suggestions
        if (priorityPrefs.length > 0) {
          console.log(`✅ CLEARING PRIORITY STATUS for ${priorityPrefs.length} preferences after successful suggestions`)
          priorityPrefs.forEach(pref => {
            console.log(`   Cleared: "${pref.content}"`)
          })
        }
        setNewlyAddedPreferences(new Set())
      } else {
        toast.error("Failed to get source suggestions")
        // Proceed with generation anyway
        await startFeedGeneration(userDid, currentFeed.id)
      }
    } catch (error) {
      console.error("Error getting source suggestions:", error)
      toast.error("Error getting source suggestions")
      // Proceed with generation anyway
      await startFeedGeneration(userDid, currentFeed.id)
    } finally {
      setLoadingSuggestions(false)
    }
  }

  const startFeedGeneration = async (userDid: string, feedId: string) => {
    try {
      console.log("Starting feed generation for feed:", feedId)
      
              // Prepare ranking weights (convert points to normalized weights)
        const weights = pointsToWeights(relevancePoints, popularityPoints, recencyPoints)
        const rankingWeights = {
          relevance: weights.relevance,
          popularity: weights.popularity,
          recency: weights.recency
        }
      
      console.log("Using ranking weights:", rankingWeights)
      const generateResponse = await generateSpecificFeed(userDid, feedId, rankingWeights)
      
      if (generateResponse.success && generateResponse.data?.jobId) {
        // Set generation state
        setGenerationProgress({
          isGenerating: true,
          jobId: generateResponse.data.jobId,
          progress: 0,
          currentAction: "Starting Borda Count feed generation...",
          currentStep: "collection", 
          stepName: "Sources",
          error: null
        })
        
        // Start polling for progress updates
        startPolling(generateResponse.data.jobId)
        
        toast.success("Feed generation started with your ranking preferences!")
        console.log("Feed generation started successfully:", generateResponse.data)
      } else {
        toast.error("Generation failed: " + generateResponse.error)
      }
    } catch (error) {
      console.error("Error starting feed generation:", error)
      toast.error("Failed to start feed generation")
    }
  }

  const addSelectedSuggestions = async () => {
    const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
    const userDid = session.did

    if (!userDid || !currentFeed) {
      toast.error("You need to be logged in")
      return
    }

    try {
      // Add selected suggestions to sources
      const newSources: Source[] = []
      selectedSuggestions.forEach(index => {
        const suggestion = sourceSuggestions[index]
        if (suggestion) {
          const newSource: Source = {
            id: `suggestion_${Date.now()}_${index}`,
            type: suggestion.type as any,
            label: suggestion.label,
            config: suggestion.config
          }
          newSources.push(newSource)
        }
      })

      // Calculate the updated sources array
      const updatedSources = [...sources, ...newSources]
      
      // Update sources state
      setSources(updatedSources)
      
      // Close the suggestions dialog
      setSourceSuggestionsDialogOpen(false)
      
      // Save the updated feed with the complete sources array
      const success = await saveCurrentFeedDataWithSources(updatedSources)
      if (success) {
        toast.success(`Added ${newSources.length} new source${newSources.length !== 1 ? 's' : ''}!`)
        // Now start generation
        await startFeedGeneration(userDid, currentFeed.id)
      }
    } catch (error) {
      console.error("Error adding suggestions:", error)
      toast.error("Failed to add suggestions")
    }
  }

  const generateWithoutSuggestions = async () => {
    const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
    const userDid = session.did

    if (!userDid || !currentFeed) {
      toast.error("You need to be logged in")
      return
    }

    setSourceSuggestionsDialogOpen(false)
    await startFeedGeneration(userDid, currentFeed.id)
  }

  const startRenameFeed = () => {
    if (currentFeed) {
      setRenamingFeed(true)
      setRenameFeedName(currentFeed.name)
    }
  }

  const saveRenameFeed = async () => {
    if (!currentFeed || !renameFeedName.trim()) {
      setRenamingFeed(false)
      return
    }

    try {
      const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
      const userDid = session.did

      if (!userDid) {
        toast.error("You need to be logged in")
        setRenamingFeed(false)
        return
      }

      const response = await updateUserFeed(currentFeed.id, {
        name: renameFeedName.trim()
      })

      if (response.success) {
        const updatedFeed = { ...currentFeed, name: renameFeedName.trim() }
        const updatedFeeds = feeds.map(f => f.id === currentFeed.id ? updatedFeed : f)
        
        setFeeds(updatedFeeds)
        setCurrentFeed(updatedFeed)
        toast.success("Feed renamed successfully")
      } else {
        toast.error("Failed to rename feed: " + response.error)
      }
    } catch (error) {
      console.error("Error renaming feed:", error)
      toast.error("Error renaming feed")
    }

    setRenamingFeed(false)
    setRenameFeedName("")
  }

  const cancelRenameFeed = () => {
    setRenamingFeed(false)
    setRenameFeedName("")
  }

  const getScheduleButtonText = () => {
    if (schedulingEnabled && scheduleTime) {
      const timezoneName = new Intl.DateTimeFormat('en', { 
        timeZoneName: 'short',
        timeZone: selectedTimezone
      }).formatToParts(new Date()).find(part => part.type === 'timeZoneName')?.value || selectedTimezone
      return `Daily at ${scheduleTime} ${timezoneName}`
    }
    return "Schedule"
  }



  // Add functions for importance level toggle
  const setImportanceLevel = (prefId: string, type: "prioritize" | "hide", newImportance: string) => {
    try {
      if (type === "prioritize") {
        const updatedPrefs = prioritizePrefs.map(pref => 
          pref.id === prefId ? { ...pref, importance: newImportance as Preference['importance'] } : pref
        )
        setPrioritizePrefs(updatedPrefs)
      } else {
        const updatedPrefs = hidePrefs.map(pref => 
          pref.id === prefId ? { ...pref, importance: newImportance as Preference['importance'] } : pref
        )
        setHidePrefs(updatedPrefs)
      }
      
      setHasUnsavedChanges(true)
      toast.success("Importance level updated!")
    } catch (error) {
      console.error("Error updating importance level:", error)
      toast.error("Failed to update importance level")
    }
  }

  const toggleImportanceLevel = (prefId: string, type: "prioritize" | "hide", currentImportance: string) => {
    try {
      let newImportance: Preference['importance']
      
      if (type === "prioritize") {
        // Toggle between "strongly_want" and "want"
        newImportance = currentImportance === "strongly_want" ? "want" : "strongly_want"
        
        const updatedPrefs = prioritizePrefs.map(pref => 
          pref.id === prefId ? { ...pref, importance: newImportance } : pref
        )
        setPrioritizePrefs(updatedPrefs)
      } else {
        // Toggle between "strongly_dont_want" and "dont_want"
        newImportance = currentImportance === "strongly_dont_want" ? "dont_want" : "strongly_dont_want"
        
        const updatedPrefs = hidePrefs.map(pref => 
          pref.id === prefId ? { ...pref, importance: newImportance } : pref
        )
        setHidePrefs(updatedPrefs)
      }
      
      setHasUnsavedChanges(true)
      toast.success("Importance level updated!")
    } catch (error) {
      console.error("Error updating importance level:", error)
      toast.error("Failed to update importance level")
    }
  }

  // Helper function to get step highlighting styles
  const getStepStyles = (step: string) => {
    const isActive = generationProgress.isGenerating && generationProgress.currentStep === step
    const isCompleted = generationProgress.isGenerating && 
                       ((step === 'collection' && ['preferences', 'exclusions', 'completed'].includes(generationProgress.currentStep)) ||
                        (step === 'preferences' && ['exclusions', 'completed'].includes(generationProgress.currentStep)) ||
                        (step === 'exclusions' && generationProgress.currentStep === 'completed'))
    
    // Dimming logic: during generation, dim everything except the current step
    const isDimmed = generationProgress.isGenerating && generationProgress.currentStep !== step && generationProgress.currentStep !== 'completed'
    
    if (isActive) {
      return {
        border: "border-blue-400 border-2 bg-blue-50",
        pulse: "animate-pulse",
        badge: "bg-blue-500 text-white",
        title: "text-blue-700",
        opacity: "opacity-100"
      }
    } else if (isCompleted) {
      return {
        border: "border-green-400 border-2 bg-green-50", 
        pulse: "",
        badge: "bg-green-500 text-white",
        title: "text-green-700",
        opacity: isDimmed ? "opacity-30" : "opacity-100"
      }
    } else {
      // Default styles
      return {
        border: step === 'collection' ? "border-sky-200 border-2" : 
                step === 'preferences' ? "border-indigo-200 border-2" : 
                "border-purple-200 border-2",
        pulse: "",
        badge: step === 'collection' ? "bg-sky-500 text-white" :
               step === 'preferences' ? "bg-indigo-500 text-white" :
               "bg-purple-500 text-white", 
        title: "",
        opacity: isDimmed ? "opacity-30" : "opacity-100"
      }
    }
  }

  // Tutorial functions
  const startTutorial = () => {
    if (!isTutorialEnabled) return
    setTutorialState({
      open: true,
      step: 0
    })
  }

  const nextTutorialStep = () => {
    setTutorialState(prev => ({
      ...prev,
      step: prev.step + 1
    }))
  }

  const skipTutorial = () => {
    setTutorialState({
      open: false,
      step: 0
    })
  }

  const restartTutorial = () => {
    setTutorialState({
      open: true,
      step: 0
    })
  }



  // Tutorial steps configuration
  const tutorialSteps = [
    {
      target: "sources-section",
      title: "Step 1: Add Content Sources",
      content: "Start by adding sources where we'll look for content. You can add feeds, your following timeline, specific accounts, or search queries.",
      position: "bottom"
    },
    {
      target: "prioritize-section", 
      title: "Step 2: Prioritize Content",
      content: "Tell us what type of content you want to see more of. Add preferences to help us understand your interests.",
      position: "bottom"
    },
    {
      target: "hide-section",
      title: "Step 3: Hide Unwanted Content", 
      content: "Specify what content you'd prefer to see less of. This helps us filter out unwanted posts.",
      position: "bottom"
    },
    {
      target: "generation-section",
      title: "Generation & Scheduling",
      content: "Set up when your feed should be generated. You can generate manually or schedule automatic updates.",
      position: "top"
    },
    {
      target: "generate-button",
      title: "Ready to Generate!",
      content: "Once you've configured your sources and preferences, click 'Generate Now' to create your personalized feed. You can always come back and edit these settings later.",
      position: "top"
    }
  ]

  const [accountSuggestions, setAccountSuggestions] = useState<Array<{
    did: string;
    handle: string;
    displayName?: string;
    description?: string;
    avatar?: string;
  }>>([])
  const [showAccountSuggestions, setShowAccountSuggestions] = useState(false)
  const [loadingAccountSuggestions, setLoadingAccountSuggestions] = useState(false)

  // Feed and list suggestions state
  const [feedSuggestions, setFeedSuggestions] = useState<Array<{
    id: number;
    name: string;
    description?: string;
    bsky_url: string;
    content_type: 'feed' | 'list' | 'starter-pack';
    icon_url?: string;
    source: string;
    uses_count?: number;
    size?: number;
  }>>([])
  const [showFeedSuggestions, setShowFeedSuggestions] = useState(false)
  const [loadingFeedSuggestions, setLoadingFeedSuggestions] = useState(false)
  
  const [listSuggestions, setListSuggestions] = useState<Array<{
    id: number;
    name: string;
    description?: string;
    bsky_url: string;
    content_type: 'feed' | 'list' | 'starter-pack';
    icon_url?: string;
    source: string;
    uses_count?: number;
    size?: number;
  }>>([])
  const [showListSuggestions, setShowListSuggestions] = useState(false)
  const [loadingListSuggestions, setLoadingListSuggestions] = useState(false)

  const [starterPackSuggestions, setStarterPackSuggestions] = useState<Array<{
    id: number;
    name: string;
    description?: string;
    bsky_url: string;
    content_type: 'feed' | 'list' | 'starter-pack';
    icon_url?: string;
    source: string;
    uses_count?: number;
    size?: number;
  }>>([])
  const [showStarterPackSuggestions, setShowStarterPackSuggestions] = useState(false)  
  const [loadingStarterPackSuggestions, setLoadingStarterPackSuggestions] = useState(false)

  // Debounced account search
  const searchAccountsDebounced = useCallback(
    debounce(async (query: string) => {
      if (!query || query.length < 2) {
        setAccountSuggestions([])
        setShowAccountSuggestions(false)
        return
      }

      setLoadingAccountSuggestions(true)
      try {
        const response = await searchAccounts(query)
        if (response.success && response.data?.actors) {
          setAccountSuggestions(response.data.actors)
          setShowAccountSuggestions(true)
        } else {
          setAccountSuggestions([])
          setShowAccountSuggestions(false)
        }
      } catch (error) {
        console.error('Error searching accounts:', error)
        setAccountSuggestions([])
        setShowAccountSuggestions(false)
      } finally {
        setLoadingAccountSuggestions(false)
      }
    }, 300),
    []
  )

  const handleAccountInputChange = (value: string) => {
    setAccountHandle(value)
    searchAccountsDebounced(value)
  }

  const selectAccountSuggestion = (suggestion: { handle: string; displayName?: string }) => {
    setAccountHandle(suggestion.handle)
    setAccountSuggestions([])
  }

  // Debounced feed search
  const searchFeedsDebounced = useCallback(
    debounce(async (query: string) => {
      if (!query || query.length < 2) {
        setFeedSuggestions([])
        setShowFeedSuggestions(false)
        return
      }

      setLoadingFeedSuggestions(true)
      try {
        const response = await searchDiscoveredContent(query, 'feed')
        if (response.success && response.data?.results) {
          setFeedSuggestions(response.data.results)
          setShowFeedSuggestions(true)
        } else {
          setFeedSuggestions([])
          setShowFeedSuggestions(false)
        }
      } catch (error) {
        console.error('Error searching feeds:', error)
        setFeedSuggestions([])
        setShowFeedSuggestions(false)
      } finally {
        setLoadingFeedSuggestions(false)
      }
    }, 300),
    []
  )

  const handleFeedInputChange = (value: string) => {
    setFeedUrl(value)
    setSelectedFeedName("") // Clear selected name when typing manually
    searchFeedsDebounced(value)
  }

  const selectFeedSuggestion = (suggestion: { name: string; bsky_url: string; description?: string }) => {
    setFeedUrl(suggestion.bsky_url)
    setSelectedFeedName(suggestion.name) // Store the real display name
    setSelectedFeedDescription(suggestion.description || "") // Store the description
    setFeedSuggestions([])
    setShowFeedSuggestions(false)
  }

  // Debounced list search
  const searchListsDebounced = useCallback(
    debounce(async (query: string) => {
      if (!query || query.length < 2) {
        setListSuggestions([])
        setShowListSuggestions(false)
        return
      }

      setLoadingListSuggestions(true)
      try {
        const response = await searchDiscoveredContent(query, 'list')
        if (response.success && response.data?.results) {
          setListSuggestions(response.data.results)
          setShowListSuggestions(true)
        } else {
          setListSuggestions([])
          setShowListSuggestions(false)
        }
      } catch (error) {
        console.error('Error searching lists:', error)
        setListSuggestions([])
        setShowListSuggestions(false)
      } finally {
        setLoadingListSuggestions(false)
      }
    }, 300),
    []
  )

  const handleListInputChange = (value: string) => {
    setListUrl(value)
    setSelectedListName("") // Clear selected name when typing manually
    searchListsDebounced(value)
  }

  const selectListSuggestion = (suggestion: { name: string; bsky_url: string; description?: string }) => {
    setListUrl(suggestion.bsky_url)
    setSelectedListName(suggestion.name) // Store the real display name
    setSelectedListDescription(suggestion.description || "") // Store the description
    setListSuggestions([])
    setShowListSuggestions(false)
  }

  // Debounced starter pack search
  const searchStarterPacksDebounced = useCallback(
    debounce(async (query: string) => {
      if (!query || query.length < 2) {
        setStarterPackSuggestions([])
        setShowStarterPackSuggestions(false)
        return
      }

      setLoadingStarterPackSuggestions(true)
      try {
        const response = await searchDiscoveredContent(query, 'starter-pack')
        if (response.success && response.data?.results) {
          setStarterPackSuggestions(response.data.results)
          setShowStarterPackSuggestions(true)
        } else {
          setStarterPackSuggestions([])
          setShowStarterPackSuggestions(false)
        }
      } catch (error) {
        console.error('Error searching starter packs:', error)
        setStarterPackSuggestions([])
        setShowStarterPackSuggestions(false)
      } finally {
        setLoadingStarterPackSuggestions(false)
      }
    }, 300),
    []
  )

  const handleStarterPackInputChange = (value: string) => {
    setStarterPackUrl(value)
    setSelectedStarterPackName("") // Clear selected name when typing manually
    searchStarterPacksDebounced(value)
  }

  const selectStarterPackSuggestion = (suggestion: { name: string; bsky_url: string; description?: string }) => {
    setStarterPackUrl(suggestion.bsky_url)
    setSelectedStarterPackName(suggestion.name) // Store the real display name
    setSelectedStarterPackDescription(suggestion.description || "") // Store the description
    setStarterPackSuggestions([])
    setShowStarterPackSuggestions(false)
  }

  // Toggle handlers for enabled/disabled states
  const toggleSourceEnabled = async (sourceId: string) => {
    if (!currentFeed) return

    const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
    const userDid = session.did

    if (!userDid) {
      toast.error("You need to be logged in")
      return
    }

    try {
      const response = await toggleFeedItem(currentFeed.id, 'source', sourceId)
      
      if (response.success && response.data) {
        // Update local state
        setSources(sources.map(source => 
          source.id === sourceId 
            ? { ...source, is_enabled: response.data!.enabled }
            : source
        ))
        
        toast.success(response.data.message)
        setHasUnsavedChanges(true)
      } else {
        toast.error(response.error || "Failed to toggle source")
      }
    } catch (error) {
      console.error("Error toggling source:", error)
      toast.error("Error toggling source")
    }
  }

  const togglePreferenceEnabled = async (prefId: string, type: "prioritize" | "hide") => {
    if (!currentFeed) return

    const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
    const userDid = session.did

    if (!userDid) {
      toast.error("You need to be logged in")
      return
    }

    const itemType = type === "prioritize" ? "preference" : "exclusion"

    try {
      const response = await toggleFeedItem(currentFeed.id, itemType, prefId)
      
      if (response.success && response.data) {
        // Update local state
        if (type === "prioritize") {
          setPrioritizePrefs(prioritizePrefs.map(pref => 
            pref.id === prefId 
              ? { ...pref, enabled: response.data!.enabled }
              : pref
          ))
        } else {
          setHidePrefs(hidePrefs.map(pref => 
            pref.id === prefId 
              ? { ...pref, enabled: response.data!.enabled }
              : pref
          ))
        }
        
        toast.success(response.data.message)
        setHasUnsavedChanges(true)
      } else {
        toast.error(response.error || `Failed to toggle ${itemType}`)
      }
    } catch (error) {
      console.error(`Error toggling ${itemType}:`, error)
      toast.error(`Error toggling ${itemType}`)
    }
  }

  return (
    <AppHeader>
    <TooltipProvider>
      <div className="min-h-screen bg-gray-50 p-4 flex items-center justify-center">
      {digestPromptFeedId && (
        <DigestSettingsDialog
          open={!!digestPromptFeedId}
          onOpenChange={(open) => {
            if (!open) {
              setDigestPromptFeedId(null)
              startBlueskyCountdown()
            }
          }}
          feedId={digestPromptFeedId}
          feedName={feeds.find(f => f.id === digestPromptFeedId)?.name ?? currentFeed?.name ?? "your feed"}
        />
      )}

      {blueskyRedirectCountdown !== null && (
        <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
          <div className="bg-white rounded-lg shadow-xl max-w-sm w-full p-6 text-center">
            <h3 className="text-lg font-semibold text-gray-900 mb-2">
              Your new feed is now active
            </h3>
            <p className="text-gray-600 mb-4">
              Redirecting to Bluesky feed in {blueskyRedirectCountdown}…
            </p>
            <div className="flex gap-2 justify-center">
              <Button variant="outline" onClick={cancelAndGoToFeeds}>
                Go to feeds
              </Button>
              <Button
                onClick={() => {
                  dismissBlueskyCountdown()
                  window.location.href = BLUESKY_FEED_URL
                }}
              >
                Open now
              </Button>
            </div>
          </div>
        </div>
      )}
      {/* Tutorial Overlay */}
      {isTutorialEnabled && tutorialState.open && (
        <div className="fixed inset-0 z-40 pointer-events-none">          
          {/* Tutorial content positioned based on step */}
          <div className={`absolute left-1/2 transform -translate-x-1/2 pointer-events-auto ${
            tutorialState.step <= 1 
              ? 'bottom-4' // Steps 1-2: position at bottom
              : 'top-4'    // Steps 3-5: position at top
          }`}>
            <div className="bg-white rounded-lg shadow-xl max-w-md w-full p-6 mx-4 border-2 border-blue-500">
              <div className="mb-4">
                <div className="flex items-center justify-between mb-2">
                  <h3 className="text-lg font-semibold text-gray-900">
                    {tutorialSteps[tutorialState.step]?.title}
                  </h3>
                  <div className="text-sm text-gray-500">
                    {tutorialState.step + 1} of {tutorialSteps.length}
                  </div>
                </div>
                <div className="w-full bg-gray-200 rounded-full h-2">
                  <div 
                    className="bg-blue-600 h-2 rounded-full transition-all duration-300" 
                    style={{ width: `${((tutorialState.step + 1) / tutorialSteps.length) * 100}%` }}
                  />
                </div>
              </div>
              
              <p className="text-gray-600 mb-6">
                {tutorialSteps[tutorialState.step]?.content}
              </p>
              
              <div className="flex gap-2">
                <Button
                  variant="outline"
                  onClick={skipTutorial}
                  className="flex-1"
                >
                  Skip Tutorial
                </Button>
                <Button
                  onClick={() => {
                    if (tutorialState.step < tutorialSteps.length - 1) {
                      nextTutorialStep()
                    } else {
                      skipTutorial()
                    }
                  }}
                  className="flex-1"
                >
                  {tutorialState.step < tutorialSteps.length - 1 ? 'Next' : 'Finish'}
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}

      <div className="max-w-md mx-auto space-y-4 w-full">
        <div className="text-center py-3">
          <h1 className="text-2xl font-bold text-gray-900">Create your feed</h1>
          <p className="text-gray-600 mt-2">Customize your feed sources and content preferences</p>
        </div>

        {/* Feed Header */}
        <div className="mb-6">
          <div className="flex items-center justify-between">
            <Button 
              variant="ghost" 
              size="sm"
              onClick={() => router.push('/feeds')}
              className="h-8 w-8 p-0 text-gray-500 hover:text-gray-700"
            >
              <ArrowLeft className="h-4 w-4" />
            </Button>
            <div className="flex items-center">
              {renamingFeed ? (
                <Input
                  value={renameFeedName}
                  onChange={(e) => setRenameFeedName(e.target.value)}
                  onKeyPress={(e) => {
                    if (e.key === 'Enter') saveRenameFeed()
                    if (e.key === 'Escape') cancelRenameFeed()
                  }}
                  onBlur={saveRenameFeed}
                  className="text-lg font-semibold text-center"
                  autoFocus
                />
              ) : (
                <div className="flex items-center gap-2 group">
                  <h2 
                    className="text-lg font-semibold text-gray-900 cursor-pointer hover:text-blue-600 transition-colors"
                    onClick={startRenameFeed}
                    title="Click to rename feed"
                  >
                    {currentFeed?.name || 'Feed'}
                  </h2>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={startRenameFeed}
                    className="h-6 w-6 p-0 text-gray-400 hover:text-blue-600 transition-colors"
                    title="Rename feed"
                  >
                    <Pencil className="h-3.5 w-3.5" />
                  </Button>
                </div>
              )}
            </div>
            <div className="flex items-center gap-2">
              {/* Tutorial Help Button */}
              {isTutorialEnabled && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={startTutorial}
                  className="h-8 w-8 p-0 text-gray-500 hover:text-blue-600 transition-colors"
                  title="Start tutorial"
                >
                  <HelpCircle className="h-4 w-4" />
                </Button>
              )}
              <Button 
                variant={hasUnsavedChanges ? "default" : "outline"}
                size="sm"
                onClick={handleSaveFeed}
                className={`h-8 ${hasUnsavedChanges ? "bg-blue-600 hover:bg-blue-700 text-white" : ""}`}
              >
                {hasUnsavedChanges ? "Save Changes" : "Saved"}
              </Button>
            </div>
          </div>
        </div>

        {/* Schedule Generation Dialog */}
        {!isAutoHourlyEnabled && (
          <Dialog open={scheduleDialogOpen} onOpenChange={setScheduleDialogOpen}>
            <DialogContent className="max-w-sm">
              <DialogHeader>
                <DialogTitle>Schedule Generation</DialogTitle>
              </DialogHeader>
              <div className="space-y-4">
                <div className="flex items-center justify-between">
                  <Label className="text-base font-medium">Daily Generation</Label>
                  <input
                    type="checkbox"
                    checked={schedulingEnabled}
                    onChange={(e) => setSchedulingEnabled(e.target.checked)}
                    className="h-4 w-4 text-sky-600 focus:ring-sky-500 border-gray-300 rounded"
                  />
                </div>
                
                {schedulingEnabled && (
                  <div className="space-y-3">
                    <div className="space-y-2">
                      <Label htmlFor="schedule-time" className="text-sm font-medium text-gray-700">
                        Time
                      </Label>
                      <Input
                        id="schedule-time"
                        type="time"
                        value={scheduleTime}
                        onChange={(e) => setScheduleTime(e.target.value)}
                        className="w-full"
                      />
                    </div>
                    
                    <div className="space-y-2">
                      <Label htmlFor="timezone" className="text-sm font-medium text-gray-700">
                        Timezone
                      </Label>
                      <Select value={selectedTimezone} onValueChange={setSelectedTimezone}>
                        <SelectTrigger>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent className="max-h-48">
                          <SelectItem value="UTC">UTC</SelectItem>
                          <SelectItem value="America/New_York">Eastern Time</SelectItem>
                          <SelectItem value="America/Chicago">Central Time</SelectItem>
                          <SelectItem value="America/Denver">Mountain Time</SelectItem>
                          <SelectItem value="America/Los_Angeles">Pacific Time</SelectItem>
                          <SelectItem value="Europe/London">London</SelectItem>
                          <SelectItem value="Europe/Paris">Paris</SelectItem>
                          <SelectItem value="Europe/Berlin">Berlin</SelectItem>
                          <SelectItem value="Asia/Tokyo">Tokyo</SelectItem>
                          <SelectItem value="Asia/Shanghai">Shanghai</SelectItem>
                          <SelectItem value="Asia/Kolkata">India</SelectItem>
                          <SelectItem value="Australia/Sydney">Sydney</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                  </div>
                )}
                
                <div className="flex gap-2">
                  <Button 
                    variant="outline" 
                    onClick={() => setScheduleDialogOpen(false)}
                    className="flex-1"
                  >
                    Cancel
                  </Button>
                  <Button 
                    onClick={() => {
                      setScheduleDialogOpen(false)
                      if (schedulingEnabled) {
                        const timezoneName = new Intl.DateTimeFormat('en', { 
                          timeZoneName: 'short',
                          timeZone: selectedTimezone
                        }).formatToParts(new Date()).find(part => part.type === 'timeZoneName')?.value || selectedTimezone
                        toast.success(`Daily generation scheduled for ${scheduleTime} ${timezoneName}`)
                      } else {
                        toast.success("Scheduled generation disabled")
                      }
                    }}
                    className="flex-1"
                  >
                    Save
                  </Button>
                </div>
              </div>
            </DialogContent>
          </Dialog>
        )}

        {isLoading ? (
          <div className="text-center py-8">
            <div className="text-gray-600">Loading your content feed...</div>
          </div>
        ) : (
          <>
            {/* Step 1: Get posts from */}
            <Card 
              id="sources-section"
              className={`transition-all duration-300 ${
                tutorialState.open && tutorialState.step === 0 
                  ? 'ring-2 ring-blue-500 ring-offset-2 relative z-40 bg-white' 
                  : ''
              }`}
            >
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between">
                  <CardTitle className={`text-lg flex items-center gap-2 ${getStepStyles('collection').title}`}>
                    <span className={`rounded-full w-6 h-6 flex items-center justify-center text-sm ${getStepStyles('collection').badge}`}>
                      {generationProgress.isGenerating && generationProgress.currentStep === 'collection' ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : generationProgress.isGenerating && ['preferences', 'exclusions', 'completed'].includes(generationProgress.currentStep) ? (
                        <Check className="h-4 w-4" />
                      ) : (
                        "1"
                      )}
                    </span>
                    Get posts from
                  </CardTitle>
                  <div className="flex items-center gap-2">
                    <Dialog open={viewAllSourcesOpen} onOpenChange={setViewAllSourcesOpen}>
                      <DialogTrigger asChild>
                        <Button variant="outline" size="sm" className="text-sky-600 hover:bg-sky-50">
                          <Eye className="h-4 w-4 mr-1" />
                          View all ({sources.length})
                        </Button>
                      </DialogTrigger>
                      <DialogContent className="max-w-sm md:max-w-2xl max-h-[80vh] overflow-y-auto">
                        <DialogHeader>
                          <DialogTitle>All Post Sources ({sources.length})</DialogTitle>
                        </DialogHeader>
                        <div className="space-y-3 mt-4">
                          {sources.map((source) => (
                            <div key={source.id} className={`flex items-center justify-between p-4 rounded-lg ${source.is_enabled !== false ? 'bg-sky-50' : 'bg-gray-50 opacity-60'}`}>
                              <span className={`text-sm ${source.is_enabled !== false ? 'text-gray-700' : 'text-gray-500'} flex-1 flex items-center gap-2`}>
                                <span>
                                  {formatSourceLabel(source)}
                                  {source.is_enabled === false && <span className="ml-2 text-xs text-red-500">(Disabled)</span>}
                                </span>
                                {shouldShowTooltip(source) && (
                                  <TooltipProvider>
                                    <Tooltip>
                                      <TooltipTrigger asChild>
                                        <HelpCircle className="h-3.5 w-3.5 text-gray-400 hover:text-gray-600 cursor-help flex-shrink-0" />
                                      </TooltipTrigger>
                                      <TooltipContent side="top" className="max-w-xs">
                                        <p>{getSourceDescription(source)}</p>
                                      </TooltipContent>
                                    </Tooltip>
                                  </TooltipProvider>
                                )}
                              </span>
                              <div className="flex items-center gap-2">
                                {/* <Checkbox
                                  checked={source.is_enabled !== false}
                                  onCheckedChange={() => toggleSourceEnabled(source.id)}
                                  className="h-4 w-4"
                                /> */}
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={() => {
                                    editSource(source.id)
                                    setViewAllSourcesOpen(false)
                                  }}
                                  className="h-8 w-8 p-0 text-gray-500 hover:text-sky-500"
                                >
                                  <Pencil className="h-4 w-4" />
                                </Button>
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={() => removeSource(source.id)}
                                  className="h-8 w-8 p-0 text-gray-500 hover:text-red-500"
                                >
                                  <X className="h-4 w-4" />
                                </Button>
                              </div>
                            </div>
                          ))}
                          {sources.length === 0 && (
                            <div className="text-center text-gray-500 py-8">
                              No sources added yet
                            </div>
                          )}
                        </div>
                      </DialogContent>
                    </Dialog>
                    <Dialog open={sourceDialogOpen} onOpenChange={handleSourceDialogOpenChange}>
                      <DialogTrigger asChild>
                        <Button variant="outline" size="sm" className="border-dashed border-sky-300 text-sky-600 hover:bg-sky-50">
                          <Plus className="h-4 w-4" />
                        </Button>
                      </DialogTrigger>
                      <DialogContent className="max-w-sm">
                        <DialogHeader>
                          <DialogTitle>Get posts from</DialogTitle>
                        </DialogHeader>
                        <div className="space-y-4">
                          <div className="space-y-3">
                            <Button
                              variant={selectedSourceType === "following" ? "default" : "outline"}
                              className="w-full justify-start"
                              onClick={() => setSelectedSourceType("following")}
                            >
                              <Users className="h-4 w-4 mr-2" />
                              Accounts you follow
                              <ChevronRight className="h-4 w-4 ml-auto" />
                            </Button>

                            <Button
                              variant={selectedSourceType === "feed" ? "default" : "outline"}
                              className="w-full justify-start"
                              onClick={() => setSelectedSourceType("feed")}
                            >
                              <Link className="h-4 w-4 mr-2" />
                              Feeds
                              <ChevronRight className="h-4 w-4 ml-auto" />
                            </Button>

                            <Button
                              variant={selectedSourceType === "starter-pack" ? "default" : "outline"}
                              className="w-full justify-start"
                              onClick={() => setSelectedSourceType("starter-pack")}
                            >
                              <Users className="h-4 w-4 mr-2" />
                              Starter Packs
                              <ChevronRight className="h-4 w-4 ml-auto" />
                            </Button>

                            <Button
                              variant={selectedSourceType === "lists" ? "default" : "outline"}
                              className="w-full justify-start"
                              onClick={() => setSelectedSourceType("lists")}
                            >
                              <List className="h-4 w-4 mr-2" />
                              Lists
                              <ChevronRight className="h-4 w-4 ml-auto" />
                            </Button>

                            <Button
                              variant={selectedSourceType === "accounts" ? "default" : "outline"}
                              className="w-full justify-start"
                              onClick={() => setSelectedSourceType("accounts")}
                            >
                              <UserPlus className="h-4 w-4 mr-2" />
                              Specific accounts
                              <ChevronRight className="h-4 w-4 ml-auto" />
                            </Button>

                            <Button
                              variant={selectedSourceType === "hashtags" ? "default" : "outline"}
                              className="w-full justify-start"
                              onClick={() => setSelectedSourceType("hashtags")}
                            >
                              <Hash className="h-4 w-4 mr-2" />
                              Hashtags
                              <ChevronRight className="h-4 w-4 ml-auto" />
                            </Button>

                            <Button
                              variant={selectedSourceType === "search" ? "default" : "outline"}
                              className="w-full justify-start"
                              onClick={() => setSelectedSourceType("search")}
                            >
                              <Search className="h-4 w-4 mr-2" />
                              Custom search queries
                              <ChevronRight className="h-4 w-4 ml-auto" />
                            </Button>
                          </div>

                          {selectedSourceType === "feed" && (
                            <div className="space-y-2">
                              <Label htmlFor="feed-url">Feed name or URL</Label>
                              <div className="relative">
                                <Input
                                  id="feed-url"
                                  placeholder="Search feeds or paste URL..."
                                  value={feedUrl}
                                  onChange={(e) => handleFeedInputChange(e.target.value)}
                                  onFocus={() => feedUrl.length >= 2 && setShowFeedSuggestions(true)}
                                  onBlur={() => {
                                    // Delay hiding suggestions to allow click selection
                                    setTimeout(() => setShowFeedSuggestions(false), 200)
                                  }}
                                />
                                {loadingFeedSuggestions && (
                                  <div className="absolute right-3 top-1/2 transform -translate-y-1/2">
                                    <Loader2 className="h-4 w-4 animate-spin text-gray-400" />
                                  </div>
                                )}
                                
                                {/* Feed Suggestions Dropdown */}
                                {showFeedSuggestions && feedSuggestions.length > 0 && (
                                  <div className="absolute z-50 w-full mt-1 bg-white border border-gray-200 rounded-md shadow-lg max-h-60 overflow-y-auto">
                                    {feedSuggestions.map((suggestion) => (
                                      <div
                                        key={suggestion.id}
                                        className="px-3 py-2 hover:bg-gray-50 cursor-pointer border-b border-gray-100 last:border-b-0"
                                        onClick={() => selectFeedSuggestion(suggestion)}
                                      >
                                        <div className="flex items-center gap-3">
                                          {suggestion.icon_url && (
                                            <img 
                                              src={suggestion.icon_url} 
                                              alt={suggestion.name}
                                              className="w-8 h-8 rounded-full"
                                              onError={(e) => {
                                                const target = e.target as HTMLImageElement;
                                                target.style.display = 'none';
                                              }}
                                            />
                                          )}
                                          <div className="flex-1 min-w-0">
                                            <div className="font-medium text-sm text-gray-900 truncate">
                                              {suggestion.name}
                                            </div>
                                            <div className="text-xs text-gray-500 truncate">
                                              {suggestion.source}
                                            </div>
                                            {suggestion.description && (
                                              <div className="text-xs text-gray-400 truncate mt-1">
                                                {suggestion.description}
                                              </div>
                                            )}
                                          </div>
                                        </div>
                                      </div>
                                    ))}
                                  </div>
                                )}
                              </div>
                              <p className="text-xs text-gray-500">
                                Search from our curated feed collection or paste a feed URL directly.
                              </p>
                            </div>
                          )}

                          {selectedSourceType === "accounts" && (
                            <div className="space-y-2">
                              <Label htmlFor="account-handle">Account handle</Label>
                              <div className="relative">
                                <div className="flex gap-2">
                                  <div className="flex-1 relative">
                                    <Input
                                      id="account-handle"
                                      placeholder="@username.bsky.social"
                                      value={accountHandle}
                                      onChange={(e) => handleAccountInputChange(e.target.value)}
                                      onFocus={() => accountHandle.length >= 2 && setShowAccountSuggestions(true)}
                                      onBlur={() => {
                                        // Delay hiding suggestions to allow click selection
                                        setTimeout(() => setShowAccountSuggestions(false), 200)
                                      }}
                                    />
                                    {loadingAccountSuggestions && (
                                      <div className="absolute right-3 top-1/2 transform -translate-y-1/2">
                                        <Loader2 className="h-4 w-4 animate-spin text-gray-400" />
                                      </div>
                                    )}
                                  </div>
                                  <Button onClick={addAccount} size="sm">
                                    Add
                                  </Button>
                                </div>
                                
                                {/* Account Suggestions Dropdown */}
                                {showAccountSuggestions && accountSuggestions.length > 0 && (
                                  <div className="absolute z-50 w-full mt-1 bg-white border border-gray-200 rounded-md shadow-lg max-h-60 overflow-y-auto">
                                    {accountSuggestions.map((suggestion) => (
                                      <div
                                        key={suggestion.did}
                                        className="px-3 py-2 hover:bg-gray-50 cursor-pointer border-b border-gray-100 last:border-b-0"
                                        onClick={() => selectAccountSuggestion(suggestion)}
                                      >
                                        <div className="flex items-center gap-3">
                                          {suggestion.avatar && (
                                            <img 
                                              src={suggestion.avatar} 
                                              alt={suggestion.displayName || suggestion.handle}
                                              className="w-8 h-8 rounded-full"
                                            />
                                          )}
                                          <div className="flex-1 min-w-0">
                                            <div className="font-medium text-sm text-gray-900 truncate">
                                              {suggestion.displayName || suggestion.handle}
                                            </div>
                                            <div className="text-xs text-gray-500 truncate">
                                              @{suggestion.handle}
                                            </div>
                                            {suggestion.description && (
                                              <div className="text-xs text-gray-400 truncate mt-1">
                                                {suggestion.description}
                                              </div>
                                            )}
                                          </div>
                                        </div>
                                      </div>
                                    ))}
                                  </div>
                                )}
                              </div>
                              
                              {selectedAccounts.length > 0 && (
                                <div className="flex flex-wrap gap-1 mt-2">
                                  {selectedAccounts.map((account) => (
                                    <Badge key={account} variant="secondary" className="text-xs">
                                      {account}
                                      <Button
                                        variant="ghost"
                                        size="sm"
                                        onClick={() => removeAccount(account)}
                                        className="h-4 w-4 p-0 ml-1"
                                      >
                                        <X className="h-3 w-3" />
                                      </Button>
                                    </Badge>
                                  ))}
                                </div>
                              )}
                            </div>
                          )}

                          {selectedSourceType === "hashtags" && (
                            <div className="space-y-2">
                              <Label htmlFor="hashtag-input">Add hashtags</Label>
                              <div className="flex gap-2">
                                <Input
                                  id="hashtag-input"
                                  placeholder="#example"
                                  value={searchQuery}
                                  onChange={(e) => setSearchQuery(e.target.value)}
                                  onKeyPress={(e) => e.key === 'Enter' && addHashtag()}
                                />
                                <Button onClick={addHashtag} size="sm" disabled={!searchQuery}>
                                  Add
                                </Button>
                              </div>
                              {hashtagList.length > 0 && (
                                <div className="flex flex-wrap gap-1 mt-2">
                                  {hashtagList.map((hashtag) => (
                                    <Badge key={hashtag} variant="secondary" className="text-xs">
                                      #{hashtag}
                                      <Button
                                        variant="ghost"
                                        size="sm"
                                        onClick={() => removeHashtag(hashtag)}
                                        className="h-4 w-4 p-0 ml-1"
                                      >
                                        <X className="h-3 w-3" />
                                      </Button>
                                    </Badge>
                                  ))}
                                </div>
                              )}
                            </div>
                          )}

                          {selectedSourceType === "starter-pack" && (
                            <div className="space-y-2">
                              <Label htmlFor="starter-pack-url">Starter pack name or URL</Label>
                              <div className="relative">
                                <Input
                                  id="starter-pack-url"
                                  placeholder="Search starter packs or paste URL..."
                                  value={starterPackUrl}
                                  onChange={(e) => handleStarterPackInputChange(e.target.value)}
                                  onFocus={() => starterPackUrl.length >= 2 && setShowStarterPackSuggestions(true)}
                                  onBlur={() => {
                                    // Delay hiding suggestions to allow click selection
                                    setTimeout(() => setShowStarterPackSuggestions(false), 200)
                                  }}
                                />
                                {loadingStarterPackSuggestions && (
                                  <div className="absolute right-3 top-1/2 transform -translate-y-1/2">
                                    <Loader2 className="h-4 w-4 animate-spin text-gray-400" />
                                  </div>
                                )}
                                
                                {/* Starter Pack Suggestions Dropdown */}
                                {showStarterPackSuggestions && starterPackSuggestions.length > 0 && (
                                  <div className="absolute z-50 w-full mt-1 bg-white border border-gray-200 rounded-md shadow-lg max-h-60 overflow-y-auto">
                                    {starterPackSuggestions.map((suggestion) => (
                                      <div
                                        key={suggestion.id}
                                        className="px-3 py-2 hover:bg-gray-50 cursor-pointer border-b border-gray-100 last:border-b-0"
                                        onClick={() => selectStarterPackSuggestion(suggestion)}
                                      >
                                        <div className="flex items-center gap-3">
                                          {suggestion.icon_url && (
                                            <img 
                                              src={suggestion.icon_url} 
                                              alt={suggestion.name}
                                              className="w-8 h-8 rounded-full"
                                              onError={(e) => {
                                                const target = e.target as HTMLImageElement;
                                                target.style.display = 'none';
                                              }}
                                            />
                                          )}
                                          <div className="flex-1 min-w-0">
                                            <div className="font-medium text-sm text-gray-900 truncate">
                                              {suggestion.name}
                                            </div>
                                            <div className="text-xs text-gray-500 truncate">
                                              {suggestion.source}
                                              {suggestion.uses_count && (
                                                <span className="ml-1">• {suggestion.uses_count.toLocaleString()} uses</span>
                                              )}
                                              {suggestion.size && (
                                                <span className="ml-1">• {suggestion.size} accounts</span>
                                              )}
                                            </div>
                                            {suggestion.description && (
                                              <div className="text-xs text-gray-400 truncate mt-1">
                                                {suggestion.description}
                                              </div>
                                            )}
                                          </div>
                                        </div>
                                      </div>
                                    ))}
                                  </div>
                                )}
                              </div>
                              <p className="text-xs text-gray-500">
                                Search from our curated starter pack collection or paste a URL directly.
                              </p>
                            </div>
                          )}

                          {selectedSourceType === "lists" && (
                            <div className="space-y-2">
                              <Label htmlFor="list-url">List name or URL</Label>
                              <div className="relative">
                                <Input
                                  id="list-url"
                                  placeholder="Search lists or paste URL..."
                                  value={listUrl}
                                  onChange={(e) => handleListInputChange(e.target.value)}
                                  onFocus={() => listUrl.length >= 2 && setShowListSuggestions(true)}
                                  onBlur={() => {
                                    // Delay hiding suggestions to allow click selection
                                    setTimeout(() => setShowListSuggestions(false), 200)
                                  }}
                                />
                                {loadingListSuggestions && (
                                  <div className="absolute right-3 top-1/2 transform -translate-y-1/2">
                                    <Loader2 className="h-4 w-4 animate-spin text-gray-400" />
                                  </div>
                                )}
                                
                                {/* List Suggestions Dropdown */}
                                {showListSuggestions && listSuggestions.length > 0 && (
                                  <div className="absolute z-50 w-full mt-1 bg-white border border-gray-200 rounded-md shadow-lg max-h-60 overflow-y-auto">
                                    {listSuggestions.map((suggestion) => (
                                      <div
                                        key={suggestion.id}
                                        className="px-3 py-2 hover:bg-gray-50 cursor-pointer border-b border-gray-100 last:border-b-0"
                                        onClick={() => selectListSuggestion(suggestion)}
                                      >
                                        <div className="flex items-center gap-3">
                                          {suggestion.icon_url && (
                                            <img 
                                              src={suggestion.icon_url} 
                                              alt={suggestion.name}
                                              className="w-8 h-8 rounded-full"
                                              onError={(e) => {
                                                const target = e.target as HTMLImageElement;
                                                target.style.display = 'none';
                                              }}
                                            />
                                          )}
                                          <div className="flex-1 min-w-0">
                                            <div className="font-medium text-sm text-gray-900 truncate">
                                              {suggestion.name}
                                            </div>
                                            <div className="text-xs text-gray-500 truncate">
                                              {suggestion.source}
                                            </div>
                                            {suggestion.description && (
                                              <div className="text-xs text-gray-400 truncate mt-1">
                                                {suggestion.description}
                                              </div>
                                            )}
                                          </div>
                                        </div>
                                      </div>
                                    ))}
                                  </div>
                                )}
                              </div>
                              <p className="text-xs text-gray-500">
                                Search from our curated list collection or paste a list URL directly.
                              </p>
                            </div>
                          )}

                          {selectedSourceType === "search" && (
                            <div className="space-y-2">
                              <Label htmlFor="search-query">Search query</Label>
                              <Input
                                id="search-query"
                                placeholder="Enter search terms..."
                                value={searchQuery}
                                onChange={(e) => setSearchQuery(e.target.value)}
                              />
                            </div>
                          )}

                          <Button 
                            onClick={addSource} 
                            className="w-full" 
                            disabled={
                              !selectedSourceType ||
                              (selectedSourceType === "feed" && !feedUrl) ||
                              (selectedSourceType === "accounts" && selectedAccounts.length === 0) ||
                              (selectedSourceType === "search" && !searchQuery) ||
                              (selectedSourceType === "hashtags" && hashtagList.length === 0) ||
                              (selectedSourceType === "starter-pack" && !starterPackUrl) ||
                              (selectedSourceType === "lists" && !listUrl)
                            }
                          >
                            {editingSourceId ? "Update Source" : "Add Source"}
                          </Button>
                        </div>
                      </DialogContent>
                    </Dialog>
                  </div>
                </div>
              </CardHeader>
              <CardContent className="space-y-3">
                {sources.map((source) => (
                  <div key={source.id} className={`flex items-center justify-between p-3 rounded-lg ${source.is_enabled !== false ? 'bg-sky-50' : 'bg-gray-50 opacity-60'}`}>
                    <span className={`text-sm ${source.is_enabled !== false ? 'text-gray-700' : 'text-gray-500'} flex items-center gap-2`}>
                      <span>
                        {formatSourceLabel(source)}
                        {source.is_enabled === false && <span className="ml-2 text-xs text-red-500">(Disabled)</span>}
                      </span>
                      {shouldShowTooltip(source) && (
                        <TooltipProvider>
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <HelpCircle className="h-3.5 w-3.5 text-gray-400 hover:text-gray-600 cursor-help flex-shrink-0" />
                            </TooltipTrigger>
                            <TooltipContent side="top" className="max-w-xs">
                              <p>{getSourceDescription(source)}</p>
                            </TooltipContent>
                          </Tooltip>
                        </TooltipProvider>
                      )}
                    </span>
                    <div className="flex items-center">
                      {/* <Checkbox
                        checked={source.is_enabled !== false}
                        onCheckedChange={() => toggleSourceEnabled(source.id)}
                        className="h-3.5 w-3.5 mr-2"
                      /> */}
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => editSource(source.id)}
                        className="h-6 w-6 p-0 text-gray-500 hover:text-sky-500 mr-1"
                      >
                        <Pencil className="h-3.5 w-3.5" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => removeSource(source.id)}
                        className="h-6 w-6 p-0 text-gray-500 hover:text-red-500"
                      >
                        <X className="h-4 w-4" />
                      </Button>
                    </div>
                  </div>
                ))}
              </CardContent>
            </Card>

            {/* Step 2: Prioritize posts */}
            {sources.length > 0 && (
              <Card 
                id="prioritize-section"
                className={`transition-all duration-300 ${
                  tutorialState.open && tutorialState.step === 1 
                    ? 'ring-2 ring-blue-500 ring-offset-2 relative z-40 bg-white' 
                    : ''
                }`}
              >
                <CardHeader className="pb-3">
                  <div className="flex items-center justify-between">
                    <CardTitle className={`text-lg flex items-center gap-2 ${getStepStyles('preferences').title}`}>
                      <span className={`rounded-full w-6 h-6 flex items-center justify-center text-sm ${getStepStyles('preferences').badge}`}>
                        {generationProgress.isGenerating && generationProgress.currentStep === 'preferences' ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : generationProgress.isGenerating && ['exclusions', 'completed'].includes(generationProgress.currentStep) ? (
                          <Check className="h-4 w-4" />
                        ) : (
                          "2"
                        )}
                      </span>
                      Include posts about
                    </CardTitle>
                    <div className="flex items-center gap-2">
                      <Dialog open={viewAllPrioritizeOpen} onOpenChange={setViewAllPrioritizeOpen}>
                        <DialogTrigger asChild>
                          <Button variant="outline" size="sm" className="text-indigo-600 hover:bg-indigo-50">
                            <Eye className="h-4 w-4 mr-1" />
                            View all ({prioritizePrefs.length})
                          </Button>
                        </DialogTrigger>
                        <DialogContent className="max-w-sm md:max-w-3xl max-h-[80vh] overflow-y-auto">
                          <DialogHeader>
                            <DialogTitle>All Content Preferences ({prioritizePrefs.length})</DialogTitle>
                          </DialogHeader>
                          <div className="space-y-4 mt-4">
                            {prioritizePrefs.map((pref) => (
                              <div key={pref.id} className={`p-4 rounded-lg ${pref.enabled !== false ? 'bg-indigo-50' : 'bg-gray-50 opacity-60'}`}>
                                <div className="flex items-start justify-between">
                                  <div className="flex-1 pr-2">
                                    <div className="flex items-start gap-2 mb-2">
                                      <div className={`flex-1 text-sm leading-relaxed ${pref.enabled !== false ? 'text-gray-700' : 'text-gray-500'}`}>
                                        {expandedDescriptions[pref.id] ? (
                                          <div className="whitespace-pre-line">{formatDescription(pref.content)}</div>
                                        ) : (
                                          <div className="line-clamp-1">
                                            {pref.content}
                                            {pref.enabled === false && <span className="ml-2 text-xs text-red-500">(Disabled)</span>}
                                          </div>
                                        )}
                                        {hasMoreContent(pref.content) && (
                                          <button
                                            onClick={() => toggleExpandDescription(pref.id)}
                                            className="text-indigo-600 hover:text-indigo-800 text-xs font-medium mt-1 block"
                                          >
                                            {expandedDescriptions[pref.id] ? "Show less" : "Show more"}
                                          </button>
                                        )}
                                      </div>
                                      {getMetadataBadge(pref.metadata, true)}
                                    </div>
                                    <div className="flex gap-2">
                                      <button
                                        onClick={() => setImportanceLevel(pref.id, "prioritize", "strongly_want")}
                                        className={`px-3 py-1 text-xs rounded-full transition-all ${
                                          pref.importance === "strongly_want"
                                            ? "bg-indigo-600 text-white"
                                            : "bg-indigo-100 text-indigo-600 hover:bg-indigo-200"
                                        }`}
                            >
                              Strongly prefer
                                      </button>
                                      <button
                                        onClick={() => setImportanceLevel(pref.id, "prioritize", "want")}
                                        className={`px-3 py-1 text-xs rounded-full transition-all ${
                                          pref.importance === "want"
                                            ? "bg-indigo-400 text-white"
                                            : "bg-indigo-100 text-indigo-600 hover:bg-indigo-200"
                                        }`}
                            >
                              Prefer
                                      </button>
                                    </div>
                                  </div>
                                  <div className="flex items-center">
                                    {/* <Checkbox
                                      checked={pref.enabled !== false}
                                      onCheckedChange={() => togglePreferenceEnabled(pref.id, "prioritize")}
                                      className="h-4 w-4 mr-2"
                                    /> */}
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      onClick={() => editPreference(pref.id, "prioritize")}
                                      className="h-6 w-6 p-0 text-gray-500 hover:text-indigo-500 mr-1"
                                    >
                                      <Pencil className="h-3.5 w-3.5" />
                                    </Button>
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      onClick={() => removePreference(pref.id, "prioritize")}
                                      className="h-6 w-6 p-0 text-gray-500 hover:text-red-500 flex-shrink-0"
                                    >
                                      <X className="h-4 w-4" />
                                    </Button>
                                  </div>
                                </div>
                              </div>
                            ))}
                            {prioritizePrefs.length === 0 && (
                              <div className="text-center text-gray-500 py-8">
                                No content preferences added yet
                              </div>
                            )}
                          </div>
                        </DialogContent>
                      </Dialog>

                      <Dialog open={prioritizeDialogOpen} onOpenChange={handlePrioritizeDialogOpenChange}>
                        <DialogTrigger asChild>
                          <Button
                            variant="outline"
                            size="sm"
                            className="border-dashed border-indigo-300 text-indigo-600 hover:bg-indigo-50"
                          >
                            <Plus className="h-4 w-4" />
                          </Button>
                        </DialogTrigger>
                        <DialogContent className="max-w-lg">
                          <DialogHeader>
                            <DialogTitle>Include posts about</DialogTitle>
                          </DialogHeader>
                          <div className="space-y-6">
                            <div className="space-y-3">
                              <Label htmlFor="pref-description" className="text-base font-medium">
                                Content description
                              </Label>
                              <Textarea
                                id="pref-description"
                                placeholder="Describe the type of content you want to see more of..."
                                value={prefDescription}
                                onChange={(e) => setPrefDescription(e.target.value)}
                                className="min-h-[100px] text-base"
                              />
                              <p className="text-xs text-gray-500">
                                Be specific about topics, themes, or types of posts you're interested in
                              </p>
                            </div>

                            <div className="space-y-4">
                              <Label className="text-base font-medium">Preference strength</Label>
                              <RadioGroup value={prefIntensity} onValueChange={setPrefIntensity} className="space-y-4">
                                <div className="flex items-start space-x-3 p-3 rounded-lg border border-indigo-100 hover:bg-indigo-50">
                                  <RadioGroupItem value="strongly_want" id="strongly_want" className="mt-1" />
                                  <Label htmlFor="strongly_want" className="flex-1 cursor-pointer">
                                    <div className="font-medium text-indigo-700 mb-1">Strongly prefer</div>
                                    <div className="text-sm text-gray-600">Boost these posts to the top when relevant</div>
                                  </Label>
                                </div>
                                <div className="flex items-start space-x-3 p-3 rounded-lg border border-indigo-100 hover:bg-indigo-50">
                                  <RadioGroupItem value="want" id="want" className="mt-1" />
                                  <Label htmlFor="want" className="flex-1 cursor-pointer">
                                    <div className="font-medium text-indigo-500 mb-1">Prefer</div>
                                    <div className="text-sm text-gray-600">Boost these posts</div>
                                  </Label>
                                </div>
                              </RadioGroup>
                            </div>

                            <Button
                              onClick={() => addPreference("prioritize")}
                              className="w-full h-11"
                              disabled={!prefDescription || !prefIntensity}
                            >
                              {editingPrioritizePrefId ? "Update" : "Add"}
                            </Button>
                          </div>
                        </DialogContent>
                      </Dialog>
                    </div>
                  </div>
                </CardHeader>
                <CardContent className="space-y-3">
                  {prioritizePrefs.map((pref) => (
                    <div key={pref.id} className={`p-4 rounded-lg ${pref.enabled !== false ? 'bg-indigo-50' : 'bg-gray-50 opacity-60'}`}>
                      <div className="flex items-start justify-between">
                        <div className="flex-1 pr-2">
                          <div className="flex items-start gap-2 mb-2">
                            <div className={`flex-1 text-sm leading-relaxed ${pref.enabled !== false ? 'text-gray-700' : 'text-gray-500'}`}>
                              {expandedDescriptions[pref.id] ? (
                                <div className="whitespace-pre-line">{formatDescription(pref.content)}</div>
                              ) : (
                                <div className="line-clamp-1">
                                  {pref.content}
                                  {pref.enabled === false && <span className="ml-2 text-xs text-red-500">(Disabled)</span>}
                                </div>
                              )}
                              {hasMoreContent(pref.content) && (
                                <button
                                  onClick={() => toggleExpandDescription(pref.id)}
                                  className="text-indigo-600 hover:text-indigo-800 text-xs font-medium mt-1 block"
                                >
                                  {expandedDescriptions[pref.id] ? "Show less" : "Show more"}
                                </button>
                              )}
                            </div>
                            {getMetadataBadge(pref.metadata)}
                          </div>
                          <div className="flex gap-2">
                            <button
                              onClick={() => setImportanceLevel(pref.id, "prioritize", "strongly_want")}
                              className={`px-3 py-1 text-xs rounded-full transition-all ${
                                pref.importance === "strongly_want"
                                  ? "bg-indigo-600 text-white"
                                  : "bg-indigo-100 text-indigo-600 hover:bg-indigo-200"
                              }`}
                            >
                              Strongly prefer
                            </button>
                            <button
                              onClick={() => setImportanceLevel(pref.id, "prioritize", "want")}
                              className={`px-3 py-1 text-xs rounded-full transition-all ${
                                pref.importance === "want"
                                  ? "bg-indigo-400 text-white"
                                  : "bg-indigo-100 text-indigo-600 hover:bg-indigo-200"
                              }`}
                            >
                              Prefer
                            </button>
                          </div>
                        </div>
                        <div className="flex items-center">
                          {/* <Checkbox
                            checked={pref.enabled !== false}
                            onCheckedChange={() => togglePreferenceEnabled(pref.id, "prioritize")}
                            className="h-3.5 w-3.5 mr-2"
                          /> */}
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => editPreference(pref.id, "prioritize")}
                            className="h-6 w-6 p-0 text-gray-500 hover:text-indigo-500 mr-1"
                          >
                            <Pencil className="h-3.5 w-3.5" />
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => removePreference(pref.id, "prioritize")}
                            className="h-6 w-6 p-0 text-gray-500 hover:text-red-500 flex-shrink-0"
                          >
                            <X className="h-4 w-4" />
                          </Button>
                        </div>
                      </div>
                    </div>
                  ))}

                </CardContent>
              </Card>
            )}

            {/* Step 3: Hide posts */}
            {sources.length > 0 && (
              <Card 
                id="hide-section"
                className={`transition-all duration-300 ${
                  tutorialState.open && tutorialState.step === 2 
                    ? 'ring-2 ring-blue-500 ring-offset-2 relative z-40 bg-white' 
                    : ''
                }`}
              >
                <CardHeader className="pb-3">
                  <div className="flex items-center justify-between">
                    <CardTitle className={`text-lg flex items-center gap-2 ${getStepStyles('exclusions').title}`}>
                      <span className={`rounded-full w-6 h-6 flex items-center justify-center text-sm ${getStepStyles('exclusions').badge}`}>
                        {generationProgress.isGenerating && generationProgress.currentStep === 'exclusions' ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : generationProgress.isGenerating && generationProgress.currentStep === 'completed' ? (
                          <Check className="h-4 w-4" />
                        ) : (
                          "3"
                        )}
                      </span>
                      Limit posts about
                    </CardTitle>
                    <div className="flex items-center gap-2">
                      <Dialog open={viewAllHideOpen} onOpenChange={setViewAllHideOpen}>
                        <DialogTrigger asChild>
                          <Button variant="outline" size="sm" className="text-rose-500 hover:bg-rose-50">
                            <Eye className="h-4 w-4 mr-1" />
                            View all ({hidePrefs.length})
                          </Button>
                        </DialogTrigger>
                        <DialogContent className="max-w-sm md:max-w-3xl max-h-[80vh] overflow-y-auto">
                          <DialogHeader>
                            <DialogTitle>All Content Exclusions ({hidePrefs.length})</DialogTitle>
                          </DialogHeader>
                          <div className="space-y-4 mt-4">
                            {hidePrefs.map((pref) => (
                              <div key={pref.id} className="bg-rose-50 p-4 rounded-lg">
                                <div className="flex items-start justify-between">
                                  <div className="flex-1 pr-4">
                                    <div className="flex items-start gap-2 mb-3">
                                      <div className="flex-1 text-sm text-gray-700 leading-relaxed whitespace-pre-line">
                                        {formatDescription(pref.content)}
                                      </div>
                                      {getMetadataBadge(pref.metadata, true)}
                                    </div>
                                    <div className="flex gap-2">
                                      <button
                                        onClick={() => setImportanceLevel(pref.id, "hide", "strongly_dont_want")}
                                        className={`px-3 py-1 text-xs rounded-full transition-all ${
                                          pref.importance === "strongly_dont_want"
                                            ? "bg-rose-500 text-white"
                                            : "bg-rose-100 text-rose-600 hover:bg-rose-200"
                                        }`}
                                      >
                                        Never show
                                      </button>
                                      <button
                                        onClick={() => setImportanceLevel(pref.id, "hide", "dont_want")}
                                        className={`px-3 py-1 text-xs rounded-full transition-all ${
                                          pref.importance === "dont_want"
                                            ? "bg-rose-300 text-white"
                                            : "bg-rose-100 text-rose-600 hover:bg-rose-200"
                                        }`}
                                      >
                                        Show less often
                                      </button>
                                    </div>
                                  </div>
                                  <div className="flex items-center gap-2">
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      onClick={() => {
                                        editPreference(pref.id, "hide")
                                        setViewAllHideOpen(false)
                                      }}
                                      className="h-8 w-8 p-0 text-gray-500 hover:text-rose-500"
                                    >
                                      <Pencil className="h-4 w-4" />
                                    </Button>
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      onClick={() => removePreference(pref.id, "hide")}
                                      className="h-8 w-8 p-0 text-gray-500 hover:text-red-500"
                                    >
                                      <X className="h-4 w-4" />
                                    </Button>
                                  </div>
                                </div>
                              </div>
                            ))}
                            {hidePrefs.length === 0 && (
                              <div className="text-center text-gray-500 py-8">
                                No content exclusions added yet
                              </div>
                            )}
                          </div>
                        </DialogContent>
                      </Dialog>
                      <Dialog open={hideDialogOpen} onOpenChange={handleHideDialogOpenChange}>
                        <DialogTrigger asChild>
                          <Button
                            variant="outline"
                            size="sm"
                            className="border-dashed border-rose-300 text-rose-500 hover:bg-rose-50"
                          >
                            <Plus className="h-4 w-4" />
                          </Button>
                        </DialogTrigger>
                        <DialogContent className="max-w-lg">
                          <DialogHeader>
                            <DialogTitle>Limit posts about</DialogTitle>
                          </DialogHeader>
                          <div className="space-y-6">
                            <div className="space-y-3">
                              <Label htmlFor="hide-description" className="text-base font-medium">
                                Content description
                              </Label>
                              <Textarea
                                id="hide-description"
                                placeholder="Describe the type of content you want to see less of..."
                                value={prefDescription}
                                onChange={(e) => setPrefDescription(e.target.value)}
                                className="min-h-[100px] text-base"
                              />
                              <p className="text-xs text-gray-500">
                                Be specific about topics, themes, or types of posts you want to avoid
                              </p>
                            </div>

                            <div className="space-y-4">
                              <Label className="text-base font-medium">Exclusion strength</Label>
                              <RadioGroup value={prefIntensity} onValueChange={setPrefIntensity} className="space-y-4">
                                <div className="flex items-start space-x-3 p-3 rounded-lg border border-rose-100 hover:bg-rose-50">
                                  <RadioGroupItem value="strongly_dont_want" id="strongly_dont_want" className="mt-1" />
                                  <Label htmlFor="strongly_dont_want" className="flex-1 cursor-pointer">
                                    <div className="font-medium text-rose-600 mb-1">Never show</div>
                                    <div className="text-sm text-gray-600">Completely block these posts from your feed</div>
                                  </Label>
                                </div>
                                <div className="flex items-start space-x-3 p-3 rounded-lg border border-rose-100 hover:bg-rose-50">
                                  <RadioGroupItem value="dont_want" id="dont_want" className="mt-1" />
                                  <Label htmlFor="dont_want" className="flex-1 cursor-pointer">
                                    <div className="font-medium text-rose-400 mb-1">Show less often</div>
                                    <div className="text-sm text-gray-600">Reduce the frequency of these posts</div>
                                  </Label>
                                </div>
                              </RadioGroup>
                            </div>

                            <Button
                              onClick={() => addPreference("hide")}
                              className="w-full h-11"
                              disabled={!prefDescription || !prefIntensity}
                            >
                              {editingHidePrefId ? "Update" : "Add"}
                            </Button>
                          </div>
                        </DialogContent>
                      </Dialog>
                    </div>
                  </div>
                </CardHeader>
                <CardContent className="space-y-3">
                  {hidePrefs.map((pref) => (
                    <div key={pref.id} className={`p-4 rounded-lg ${pref.enabled !== false ? 'bg-rose-50' : 'bg-gray-50 opacity-60'}`}>
                      <div className="flex items-start justify-between">
                        <div className="flex-1 pr-2">
                          <div className="flex items-start gap-2 mb-2">
                            <div className={`flex-1 text-sm leading-relaxed ${pref.enabled !== false ? 'text-gray-700' : 'text-gray-500'}`}>
                              {expandedDescriptions[pref.id] ? (
                                <div className="whitespace-pre-line">{formatDescription(pref.content)}</div>
                              ) : (
                                <div className="line-clamp-1">
                                  {pref.content}
                                  {pref.enabled === false && <span className="ml-2 text-xs text-red-500">(Disabled)</span>}
                                </div>
                              )}
                              {hasMoreContent(pref.content) && (
                                <button
                                  onClick={() => toggleExpandDescription(pref.id)}
                                  className="text-rose-600 hover:text-rose-800 text-xs font-medium mt-1 block"
                                >
                                  {expandedDescriptions[pref.id] ? "Show less" : "Show more"}
                                </button>
                              )}
                            </div>
                            {getMetadataBadge(pref.metadata)}
                          </div>
                          <div className="flex gap-2">
                            <button
                              onClick={() => setImportanceLevel(pref.id, "hide", "strongly_dont_want")}
                              className={`px-3 py-1 text-xs rounded-full transition-all ${
                                pref.importance === "strongly_dont_want"
                                  ? "bg-rose-500 text-white"
                                  : "bg-rose-100 text-rose-600 hover:bg-rose-200"
                              }`}
                            >
                              Never show
                            </button>
                            <button
                              onClick={() => setImportanceLevel(pref.id, "hide", "dont_want")}
                              className={`px-3 py-1 text-xs rounded-full transition-all ${
                                pref.importance === "dont_want"
                                  ? "bg-rose-300 text-white"
                                  : "bg-rose-100 text-rose-600 hover:bg-rose-200"
                              }`}
                            >
                              Show less often
                            </button>
                          </div>
                        </div>
                        <div className="flex items-center">
                          {/* <Checkbox
                            checked={pref.enabled !== false}
                            onCheckedChange={() => togglePreferenceEnabled(pref.id, "hide")}
                            className="h-3.5 w-3.5 mr-2"
                          /> */}
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => editPreference(pref.id, "hide")}
                            className="h-6 w-6 p-0 text-gray-500 hover:text-rose-500 mr-1"
                          >
                            <Pencil className="h-3.5 w-3.5" />
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => removePreference(pref.id, "hide")}
                            className="h-6 w-6 p-0 text-gray-500 hover:text-red-500 flex-shrink-0"
                          >
                            <X className="h-4 w-4" />
                          </Button>
                        </div>
                      </div>
                    </div>
                  ))}
                </CardContent>
              </Card>
            )}

            {/* Generation Section */}
            {sources.length > 0 && (
              <div 
                id="generation-section"
                className={`pt-4 space-y-3 transition-all duration-300 ${
                  tutorialState.open && tutorialState.step === 3 
                    ? 'ring-2 ring-blue-500 ring-offset-2 rounded-lg p-4 relative z-40 bg-white' 
                    : ''
                }`}
              >
                {/* Include Replies Checkbox */}
                <div className="flex items-center space-x-2 mb-3">
                  <Checkbox
                    id="include-replies"
                    checked={includeReplies}
                    onCheckedChange={(checked) => setIncludeReplies(checked === true)}
                  />
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Label htmlFor="include-replies" className="text-sm font-medium cursor-pointer">
                        Include reply posts
                      </Label>
                    </TooltipTrigger>
                    <TooltipContent>
                      <p className="max-w-xs text-sm">
                        Reply posts are responses to other posts. Uncheck this to only see original posts and exclude all replies.
                      </p>
                    </TooltipContent>
                  </Tooltip>
                </div>

                {/* Feed Ranking Style Control */}
                <div className="mb-3">
                  <div className="flex items-center justify-between mb-2">
                    <Label className="text-sm font-medium">
                      Feed Ranking Style
                    </Label>
                  </div>
                  <p className="text-xs text-gray-500 mb-3">
                    Hover over each style to see details
                  </p>
                  
                  <ToggleGroup 
                    type="single" 
                    value={feedStyle} 
                    onValueChange={handlePresetChange}
                    className="grid w-full grid-cols-4 gap-3"
                  >
                    {/* Focused Option */}
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <ToggleGroupItem 
                          value="focused" 
                          className={`text-sm flex flex-col items-center gap-1.5 py-6 px-4 rounded-md transition-all border-2 ${
                            feedStyle === "focused" 
                              ? "border-black bg-gray-50" 
                              : "border-transparent"
                          }`}
                        >
                          <User className="w-5 h-5" />
                          Focused
                        </ToggleGroupItem>
                      </TooltipTrigger>
                      <TooltipContent side="top" className="p-4 max-w-xs">
                        <div className="space-y-3">
                          <p className="font-medium text-sm">Focused Feed</p>
                          <div className="space-y-2">
                            <PresetSliderPreview 
                              label="Relevance" 
                              value={60} 
                              color="bg-blue-500" 
                              icon={<User className="w-3 h-3" />}
                            />
                            <PresetSliderPreview 
                              label="Popularity" 
                              value={25} 
                              color="bg-green-500" 
                              icon={<TrendingUp className="w-3 h-3" />}
                            />
                            <PresetSliderPreview 
                              label="Recency" 
                              value={15} 
                              color="bg-orange-500" 
                              icon={<Clock className="w-3 h-3" />}
                            />
                          </div>
                          <p className="text-xs text-gray-500">
                            Prioritizes content perfectly matched to your interests
                          </p>
                        </div>
                      </TooltipContent>
                    </Tooltip>

                    {/* Fresh Option */}
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <ToggleGroupItem 
                          value="fresh" 
                          className={`text-sm flex flex-col items-center gap-1.5 py-6 px-4 rounded-md transition-all border-2 ${
                            feedStyle === "fresh" 
                              ? "border-black bg-gray-50" 
                              : "border-transparent"
                          }`}
                        >
                          <Clock className="w-5 h-5" />
                          Fresh
                        </ToggleGroupItem>
                      </TooltipTrigger>
                      <TooltipContent side="top" className="p-4 max-w-xs">
                        <div className="space-y-3">
                          <p className="font-medium text-sm">Fresh Feed</p>
                          <div className="space-y-2">
                            <PresetSliderPreview 
                              label="Relevance" 
                              value={20} 
                              color="bg-blue-500" 
                              icon={<User className="w-3 h-3" />}
                            />
                            <PresetSliderPreview 
                              label="Popularity" 
                              value={20} 
                              color="bg-green-500" 
                              icon={<TrendingUp className="w-3 h-3" />}
                            />
                            <PresetSliderPreview 
                              label="Recency" 
                              value={60} 
                              color="bg-orange-500" 
                              icon={<Clock className="w-3 h-3" />}
                            />
                          </div>
                          <p className="text-xs text-gray-500">
                            Emphasizes recent posts about your interests
                          </p>
                        </div>
                      </TooltipContent>
                    </Tooltip>

                    {/* Balanced Option */}
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <ToggleGroupItem 
                          value="balanced" 
                          className={`text-sm flex flex-col items-center gap-1.5 py-6 px-4 rounded-md transition-all border-2 ${
                            feedStyle === "balanced" 
                              ? "border-black bg-gray-50" 
                              : "border-transparent"
                          }`}
                        >
                          <BarChart3 className="w-5 h-5" />
                          Balanced
                        </ToggleGroupItem>
                      </TooltipTrigger>
                      <TooltipContent side="top" className="p-4 max-w-xs">
                        <div className="space-y-3">
                          <p className="font-medium text-sm">Balanced Feed</p>
                          <div className="space-y-2">
                            <PresetSliderPreview 
                              label="Relevance" 
                              value={40} 
                              color="bg-blue-500" 
                              icon={<User className="w-3 h-3" />}
                            />
                            <PresetSliderPreview 
                              label="Popularity" 
                              value={30} 
                              color="bg-green-500" 
                              icon={<TrendingUp className="w-3 h-3" />}
                            />
                            <PresetSliderPreview 
                              label="Recency" 
                              value={30} 
                              color="bg-orange-500" 
                              icon={<Clock className="w-3 h-3" />}
                            />
                          </div>
                          <p className="text-xs text-gray-500">
                            Even mix of relevant, popular, and recent content
                          </p>
                        </div>
                      </TooltipContent>
                    </Tooltip>

                    {/* Trending Option */}
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <ToggleGroupItem 
                          value="trending" 
                          className={`text-sm flex flex-col items-center gap-1.5 py-6 px-4 rounded-md transition-all border-2 ${
                            feedStyle === "trending" 
                              ? "border-black bg-gray-50" 
                              : "border-transparent"
                          }`}
                        >
                          <TrendingUp className="w-5 h-5" />
                          Trending
                        </ToggleGroupItem>
                      </TooltipTrigger>
                      <TooltipContent side="top" className="p-4 max-w-xs">
                        <div className="space-y-3">
                          <p className="font-medium text-sm">Trending Feed</p>
                          <div className="space-y-2">
                            <PresetSliderPreview 
                              label="Relevance" 
                              value={20} 
                              color="bg-blue-500" 
                              icon={<User className="w-3 h-3" />}
                            />
                            <PresetSliderPreview 
                              label="Popularity" 
                              value={60} 
                              color="bg-green-500" 
                              icon={<TrendingUp className="w-3 h-3" />}
                            />
                            <PresetSliderPreview 
                              label="Recency" 
                              value={20} 
                              color="bg-orange-500" 
                              icon={<Clock className="w-3 h-3" />}
                            />
                          </div>
                          <p className="text-xs text-gray-500">
                            Highlights popular content that relates to your interests
                          </p>
                        </div>
                      </TooltipContent>
                    </Tooltip>


                  </ToggleGroup>
                  
                  {/* Removed: Hover instruction and Advanced button */}
                </div>

                {/* Primary Actions */}
                <div className="flex gap-2">
                  <Button
                    id="generate-button"
                    className={`flex-1 bg-sky-600 hover:bg-sky-700 text-white transition-all duration-300 ${
                      tutorialState.open && tutorialState.step === 4 
                        ? 'ring-2 ring-blue-500 ring-offset-2 relative z-40' 
                        : ''
                    }`}
                    onClick={handleSaveAndGenerate}
                    disabled={generationProgress.isGenerating || gettingSuggestions}
                  >
                    {generationProgress.isGenerating ? (
                      <>
                        <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                        {generationProgress.progress}%
                      </>
                    ) : gettingSuggestions ? (
                      <>
                        <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                        Getting suggestions...
                      </>
                    ) : (
                      <>
                        <Play className="h-4 w-4 mr-1" />
                        {currentFeed?.last_generated_at ? "Re-generate Now" : "Generate Now"}
                      </>
                    )}
                  </Button>
                  {!isAutoHourlyEnabled && (
                    <Button
                      variant="outline"
                      className="flex-1"
                      onClick={() => setScheduleDialogOpen(true)}
                    >
                      <Clock className="h-4 w-4 mr-1" />
                      {getScheduleButtonText()}
                    </Button>
                  )}
                </div>
                

                
                {/* Progress Bar and Status */}
                {generationProgress.isGenerating && (
                  <div className="space-y-2">
                    <div className="w-full bg-gray-200 rounded-full h-2">
                      <div 
                        className="bg-blue-600 h-2 rounded-full transition-all duration-300"
                        style={{ width: `${generationProgress.progress}%` }}
                      />
                    </div>
                    <div className="text-sm text-gray-600 text-center">
                      {generationProgress.currentAction}
                    </div>
                  </div>
                )}

                {/* Getting Suggestions Status */}
                {gettingSuggestions && (
                  <div className="space-y-2">
                    <div className="w-full bg-gray-200 rounded-full h-2">
                      <div 
                        className="bg-sky-600 h-2 rounded-full animate-pulse"
                        style={{ width: '60%' }}
                      />
                    </div>
                    <div className="text-sm text-gray-600 text-center">
                      Analyzing your preferences to suggest more sources...
                    </div>
                  </div>
                )}

                {/* Error Display */}
                {generationProgress.error && (
                  <div className="bg-red-50 border border-red-200 rounded-lg p-3">
                    <div className="text-sm text-red-700">
                      <strong>Generation Error:</strong> {generationProgress.error}
                    </div>
                  </div>
                )}

                {/* Secondary Actions */}
                <div className="text-center text-xs text-gray-500 pt-2">
                  <p>"{currentFeed?.name || 'Feed'}" ready to generate</p>
                  <p>Last generated: {currentFeed?.last_generated_at ? new Date(currentFeed.last_generated_at).toLocaleString() : 'Never'}</p>
                </div>
              </div>
            )}
          </>
        )}



        {/* Source Suggestions Dialog */}
        <Dialog open={sourceSuggestionsDialogOpen} onOpenChange={setSourceSuggestionsDialogOpen}>
          <DialogContent className="max-w-md">
            <DialogHeader>
              <DialogTitle>Add More Sources?</DialogTitle>
            </DialogHeader>
            <div className="space-y-4">
              <p className="text-sm text-gray-600">
                We found some sources that might help you discover more content:
              </p>

              {loadingSuggestions ? (
                <div className="flex items-center justify-center py-8">
                  <Loader2 className="h-6 w-6 animate-spin text-sky-600" />
                  <span className="ml-2 text-gray-600">Getting suggestions...</span>
                </div>
              ) : (
                <div className="space-y-2 max-h-64 overflow-y-auto">
                  {sourceSuggestions.map((suggestion, index) => {
                    // Format the source display based on type
                    let sourceDisplay = '';
                    let sourceValue = '';
                    
                    if (suggestion.type === 'search') {
                      sourceDisplay = 'Search';
                      sourceValue = typeof suggestion.config === 'string' ? suggestion.config : suggestion.config?.value || suggestion.config?.query || '';
                      // Clean up search query
                      sourceValue = sourceValue.replace(/^#/, ''); // Remove leading hashtag
                    } else if (suggestion.type === 'feed') {
                      sourceDisplay = 'Feed';
                      sourceValue = suggestion.label || suggestion.config?.name || '';
                    } else if (suggestion.type === 'accounts') {
                      sourceDisplay = 'Accounts';
                      const accounts = Array.isArray(suggestion.config) ? suggestion.config : 
                                     suggestion.config?.accounts || [suggestion.config];
                      sourceValue = accounts.map((acc: string) => acc.replace(/^@/, '')).join(', ');
                    } else if (suggestion.type === 'following') {
                      sourceDisplay = 'Following Timeline';
                      sourceValue = '';
                    } else if (suggestion.type === 'hashtags') {
                      sourceDisplay = 'Hashtags';
                      const hashtags = suggestion.config?.hashtags || [];
                      sourceValue = hashtags.map((tag: string) => `#${tag}`).join(', ');
                    } else if (suggestion.type === 'starter-pack') {
                      sourceDisplay = 'Starter Pack';
                      sourceValue = suggestion.config?.name || suggestion.config?.url || '';
                    } else if (suggestion.type === 'lists') {
                      sourceDisplay = 'List';
                      sourceValue = suggestion.config?.name || suggestion.config?.url || '';
                    } else {
                      // Fallback for any unknown types
                      sourceDisplay = suggestion.type.charAt(0).toUpperCase() + suggestion.type.slice(1);
                      sourceValue = suggestion.label || '';
                    }

                    return (
                      <div key={index} className={`p-3 rounded-lg border cursor-pointer transition-colors ${
                        selectedSuggestions.has(index) 
                          ? 'bg-sky-50 border-sky-200' 
                          : 'bg-gray-50 border-gray-200 hover:bg-gray-100'
                      }`}
                      onClick={() => {
                        const newSelected = new Set(selectedSuggestions)
                        if (selectedSuggestions.has(index)) {
                          newSelected.delete(index)
                        } else {
                          newSelected.add(index)
                        }
                        setSelectedSuggestions(newSelected)
                      }}>
                        <div className="flex items-start space-x-3">
                          <Checkbox
                            checked={selectedSuggestions.has(index)}
                            onChange={() => {}} // Handled by parent div click
                            className="mt-0.5"
                          />
                          <div className="flex-1 min-w-0">
                            <div className="text-sm text-gray-700">
                              <span className="font-medium">{sourceDisplay}</span>
                              {sourceValue && <span className="ml-1">"{sourceValue}"</span>}
                            </div>
                            <div className="text-xs text-gray-500 mt-1">
                              {suggestion.rationale}
                            </div>
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              {sourceSuggestions.length === 0 && !loadingSuggestions && (
                <div className="text-center py-6 text-gray-500">
                  <p>No additional sources to suggest right now.</p>
                  <p className="text-xs mt-1">Your current setup looks good!</p>
                </div>
              )}

              <div className="flex gap-2 pt-4">
                <Button 
                  variant="outline" 
                  onClick={generateWithoutSuggestions}
                  className="flex-1"
                >
                  Generate Without Changes
                </Button>
                <Button 
                  onClick={addSelectedSuggestions}
                  disabled={selectedSuggestions.size === 0}
                  className="flex-1 bg-sky-600 hover:bg-sky-700 text-white"
                >
                  Add {selectedSuggestions.size > 0 ? `${selectedSuggestions.size} ` : ''}& Generate
                </Button>
              </div>
            </div>
          </DialogContent>
        </Dialog>

      </div>
    </div>
    </TooltipProvider>
    </AppHeader>
  )
}
