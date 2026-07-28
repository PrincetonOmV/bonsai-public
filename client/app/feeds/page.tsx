"use client"

import { useState, useEffect } from "react"
import { Plus, Check, Pencil, X, Trash2, Copy, Users, Star, Clock, MessageSquare, Loader2, Mail } from "lucide-react"
import { useRouter } from "next/navigation"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { toast } from "sonner"
import { getUserFeeds, createUserFeed, updateUserFeed, deleteUserFeed, elicitPreferences, getUserFollows, updateFeedSchedule, generateFeedFromDescription, getResearchConsent, ensureSession, BLUESKY_FEED_URL } from "@/lib/api"
import { trackFeedCreated, trackFeedGenerateClick, trackSignUp } from "@/lib/analytics"
import type { AuthMethod } from "@/lib/analytics"
import { AppHeader } from "@/components/app-header"
import { ResearchConsentDialog } from "@/components/research-consent-dialog"
import { DigestSettingsDialog } from "@/components/digest-settings-dialog"

interface ContentFeed {
  id: string
  name: string
  is_active: boolean
  sources: any[]
  preferences: {
    preferences: any[]
    exclusions: any[]
  }
  schedule: {
    enabled: boolean
    type: string
    time?: string
    timezone?: string
  }
  digest?: {
    subscribed: boolean
    frequency: 'daily' | 'weekly'
    post_count: number
    delivery_time: string
    last_sent?: string | null
    next_send?: string | null
  }
  created_at: string
  updated_at: string
  last_generated_at?: string | null
}

export default function FeedsPage() {
  // AUTO-HOURLY MODE: Hide scheduling UI when auto-hourly updates are enabled
  const isAutoHourlyEnabled = process.env.NEXT_PUBLIC_ENABLE_AUTO_HOURLY !== 'false' // Default to true
  
  const [feeds, setFeeds] = useState<ContentFeed[]>([])
  const [digestDialogFeed, setDigestDialogFeed] = useState<ContentFeed | null>(null)
  const [createFeedDialogOpen, setCreateFeedDialogOpen] = useState(false)
  const [selectedCreateType, setSelectedCreateType] = useState<'scratch' | 'copy' | 'analyze' | 'description'>('description')
  const [showCreateTypeSelection, setShowCreateTypeSelection] = useState(false)
  const [newFeedName, setNewFeedName] = useState("")
  const [selectedFeedToCopy, setSelectedFeedToCopy] = useState("")
  const [isAnalyzingFollows, setIsAnalyzingFollows] = useState(false)
  const [feedDescription, setFeedDescription] = useState("")
  const [isGeneratingFromDescription, setIsGeneratingFromDescription] = useState(false)
  const [switchFeedDialogOpen, setSwitchFeedDialogOpen] = useState(false)
  const [feedToSwitchTo, setFeedToSwitchTo] = useState<ContentFeed | null>(null)
  const [renamingFeedId, setRenamingFeedId] = useState<string | null>(null)
  const [renameFeedName, setRenameFeedName] = useState("")
  const [deleteFeedDialogOpen, setDeleteFeedDialogOpen] = useState(false)
  const [feedToDelete, setFeedToDelete] = useState<ContentFeed | null>(null)
  const [duplicatingFeedId, setDuplicatingFeedId] = useState<string | null>(null)
  const [showConsentDialog, setShowConsentDialog] = useState(false)
  const [isNewUserFlag, setIsNewUserFlag] = useState(false)

  // Schedule editing state
  const [scheduleDialogOpen, setScheduleDialogOpen] = useState(false)
  const [feedToEditSchedule, setFeedToEditSchedule] = useState<ContentFeed | null>(null)
  const [schedulingEnabled, setSchedulingEnabled] = useState(true)
  const [scheduleTime, setScheduleTime] = useState("01:00")
  const [selectedTimezone, setSelectedTimezone] = useState("UTC")

  const router = useRouter()

  useEffect(() => {
    const init = async () => {
      const urlParams = new URLSearchParams(window.location.search)

      // Clean OAuth param from URL (session is handled by AppHeader)
      if (urlParams.has('oauth')) {
        urlParams.delete('oauth')
        const cleanUrl = window.location.pathname + (urlParams.toString() ? '?' + urlParams.toString() : '')
        window.history.replaceState({}, '', cleanUrl)
      }

      await loadFeeds()
      setSelectedTimezone(Intl.DateTimeFormat().resolvedOptions().timeZone)

      // Check if this is a new user
      const isNewUser = urlParams.get('newuser') === 'true' || localStorage.getItem('myfeedbuilder_new_user') === 'true'
      if (isNewUser) setIsNewUserFlag(true)

      const pendingSignupMethod = localStorage.getItem('myfeedbuilder_pending_signup_method') as AuthMethod | null
      const signupMethod = urlParams.get('signup') === 'true'
        ? (urlParams.get('oauth') === 'success' ? 'oauth' : 'app_password')
        : pendingSignupMethod

      if (signupMethod === 'oauth' || signupMethod === 'app_password') {
        trackSignUp(signupMethod)
        localStorage.removeItem('myfeedbuilder_pending_signup_method')
      }

      // Clean up new-user flags from URL and localStorage
      if (isNewUser) {
        localStorage.removeItem('myfeedbuilder_new_user')
        if (urlParams.has('newuser') || urlParams.has('signup')) {
          urlParams.delete('newuser')
          urlParams.delete('signup')
          const cleanUrl = window.location.pathname + (urlParams.toString() ? '?' + urlParams.toString() : '')
          window.history.replaceState({}, '', cleanUrl)
        }
      }

      // Check consent status for all users (existing + new)
      const openNewUserDialog = () => {
        setCreateFeedDialogOpen(true)
        setSelectedCreateType('description')
        setShowCreateTypeSelection(false)
      }

      try {
        const res = await getResearchConsent()
        if (res.success && res.data?.research_consent === null) {
          setShowConsentDialog(true)
        } else if (isNewUser) {
          openNewUserDialog()
        }
      } catch {
        if (isNewUser) {
          openNewUserDialog()
        }
      }
    }
    init()
  }, [])

  const loadFeeds = async () => {
    try {
      const session = await ensureSession()
      const userDid = session?.did

      if (!userDid) {
        toast.error("You need to be logged in")
        return
      }

      const response = await getUserFeeds()
      if (response.success) {
        setFeeds(response.data?.feeds || [])
      } else {
        toast.error("Failed to load feeds: " + response.error)
      }
    } catch (error) {
      console.error("Error loading feeds:", error)
      toast.error("Error loading feeds")
    }
  }

  const createExampleSources = () => {
    const now = new Date().toISOString()
    
    return [
      // Keep the following source (no example tag)
      {
        type: "following",
        label: "Accounts you follow",
        config: { type: "following" },
        order_index: 0
      },
      // Add example sources with metadata
      {
        type: "lists",
        label: "Tech Professionals",
        config: { 
          type: "lists", 
          url: "https://bsky.app/profile/alice.bsky.social/lists/tech-professionals",
          name: "Tech Professionals"
        },
        order_index: 1,
        metadata: {
          source: "example",
          generated_at: now
        }
      },
      {
        type: "starter-pack",
        label: "AI & Machine Learning",
        config: { 
          type: "starter-pack", 
          url: "https://bsky.app/starter-pack/did:plc:example123/ai-ml-pack",
          name: "AI & Machine Learning"
        },
        order_index: 2,
        metadata: {
          source: "example",
          generated_at: now
        }
      },
      {
        type: "search",
        label: "programming tips",
        config: { 
          type: "search", 
          value: "programming tips"
        },
        order_index: 3,
        metadata: {
          source: "example",
          generated_at: now
        }
      },
      {
        type: "hashtags",
        label: "#webdev, #javascript",
        config: { 
          type: "hashtags", 
          hashtags: ["webdev", "javascript"]
        },
        order_index: 4,
        metadata: {
          source: "example",
          generated_at: now
        }
      }
    ]
  }

  const createNewFeed = async () => {
    if (!newFeedName.trim()) return
    
    try {
      const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
      const userDid = session.did

      if (!userDid) {
        toast.error("You need to be logged in")
        return
      }

      // Get user's timezone
      const userTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone

      let feedData: any = {
        name: newFeedName.trim(),
        sources: [],
        preferences: {
          preferences: [],
          exclusions: []
        },
        schedule: {
          enabled: true,
          type: "daily",
          time: "01:00"
        },
        timezone: userTimezone
      }

      if (selectedCreateType === 'scratch') {
        // Use example sources instead of just following
        feedData.sources = createExampleSources()
      } else if (selectedCreateType === 'copy') {
        // Copy from existing feed
        const feedToCopy = feeds.find(f => f.id === selectedFeedToCopy)
        if (feedToCopy) {
          feedData.sources = feedToCopy.sources.map((source: any) => ({
            ...source,
            id: undefined // Let the server assign new IDs
          }))
          feedData.preferences = {
            preferences: [...feedToCopy.preferences.preferences],
            exclusions: [...feedToCopy.preferences.exclusions]
          }
          // Keep default 1 AM scheduling for new feeds
        }
      } else if (selectedCreateType === 'analyze') {
        // Analyze follows to create preferences
        setIsAnalyzingFollows(true)
        try {
          const followsResponse = await getUserFollows(userDid)
          if (!followsResponse.success) {
            throw new Error(followsResponse.error || "Failed to load follows")
          }

          const follows = followsResponse.data?.follows || []
          if (follows.length > 0) {
            const preferencesResponse = await elicitPreferences(follows)
            if (preferencesResponse.success && preferencesResponse.data) {
              const preferences = preferencesResponse.data.preferences
              const metadata = preferencesResponse.data.metadata
              
              feedData.preferences.preferences = preferences.map((pref: string, index: number) => {
                const pref_id = `ai_pref_${index}`
                const prefMetadata = metadata[pref_id]
                
                return {
                  id: `pref_${Date.now()}_${index}`,
                  content: pref,
                  importance: "want",
                  ...(prefMetadata && { metadata: prefMetadata })
                }
              })
              toast.success("Analyzed your follows and created preferences!")
            }
          } else {
            toast.error("We couldn't find any follows to analyze, so we'll create a basic feed instead.")
          }
          
          // Add default exclusions for nudity and politics
          feedData.preferences.exclusions = [
            {
              id: `default_nudity_${Date.now()}`,
              content: "Nudity, sexual content, or NSFW material",
              importance: "strongly_dont_want",
              metadata: {
                source: "example",
                generated_at: new Date().toISOString()
              }
            },
            {
              id: `default_politics_${Date.now() + 1}`,
              content: "Political discussions, partisan content, or political debates",
              importance: "dont_want",
              metadata: {
                source: "example", 
                generated_at: new Date().toISOString()
              }
            }
          ]
          
          feedData.sources = [{
            type: "following",
            label: "Your following timeline",
            config: { type: "following" },
            order_index: 0
          }]
        } catch (error) {
          console.error("Error analyzing follows:", error)
          toast.error("Failed to analyze follows, creating basic feed instead")
          feedData.sources = [{
            type: "following",
            label: "Your following timeline",
            config: { type: "following" },
            order_index: 0
          }]
        } finally {
          setIsAnalyzingFollows(false)
        }
      }

      const response = await createUserFeed(feedData)

      if (response.success) {
        trackFeedCreated(selectedCreateType)
        toast.success("Feed created successfully with daily generation at 1:00 AM")
        resetCreateFeedDialog()
        await loadFeeds()
        
        // Navigate to the new feed
        router.push(`/manage-feed?feed=${response.data?.feed_id}&new=true`)
      } else {
        toast.error("Failed to create feed: " + response.error)
      }
    } catch (error) {
      console.error("Error creating feed:", error)
      toast.error("Error creating feed")
    }
  }

  const createFeedFromDescription = async () => {
    if (!feedDescription.trim()) {
      toast.error("Please enter a description for your feed")
      return
    }

    if (feedDescription.trim().length < 10) {
      toast.error("Description must be at least 10 characters long")
      return
    }

    if (feedDescription.trim().length > 1000) {
      toast.error("Description must be less than 1000 characters")
      return
    }

    trackFeedGenerateClick()

    try {
      setIsGeneratingFromDescription(true)
      const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
      const userDid = session.did

      if (!userDid) {
        toast.error("You need to be logged in")
        return
      }

      // Call the API to generate feed configuration
      const result = await generateFeedFromDescription(feedDescription.trim())
      
      if (result.success && result.data) {
        const { feed_config, stats } = result.data
        
        // Convert API response to our feed structure
        const sources = feed_config.sources.map((source: any, index: number) => ({
          type: source.type,
          label: source.label,
          config: source.config,
          order_index: index
        }))

        const preferences = {
          preferences: feed_config.prioritize_preferences.map((pref: any) => ({
            id: Date.now() + Math.random(), // Generate unique ID
            content: pref.content,
            importance: pref.importance,
            enabled: true
          })),
          exclusions: feed_config.exclude_preferences.map((excl: any) => ({
            id: Date.now() + Math.random(), // Generate unique ID  
            content: excl.content,
            importance: excl.importance,
            enabled: true
          }))
        }

        // Get user's timezone
        const userTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone

        const feedData = {
          name: feed_config.name,
          sources: sources,
          preferences: preferences,
          schedule: {
            enabled: true,
            type: "daily",
            time: "01:00"
          },
          timezone: userTimezone
        }

        // Create the feed
        const createResult = await createUserFeed(feedData)
        
        if (createResult.success) {
          trackFeedCreated("description")
          toast.success(`Feed "${feed_config.name}" created successfully! Generated ${stats.sources_count} sources, ${stats.preferences_count} preferences, and ${stats.exclusions_count} exclusions.`)
          setCreateFeedDialogOpen(false)
          resetCreateFeedDialog()
          await loadFeeds()
          
          // Navigate to the manage page for the new feed
          if (createResult.data?.feed_id) {
            router.push(`/manage-feed?feed=${createResult.data.feed_id}&new=true`)
          }
        } else {
          toast.error("Failed to create feed: " + createResult.error)
        }
      } else {
        toast.error("Failed to generate feed configuration: " + result.error)
      }
    } catch (error) {
      console.error("Error creating feed from description:", error)
      toast.error("Error creating feed from description")
    } finally {
      setIsGeneratingFromDescription(false)
    }
  }

  const resetCreateFeedDialog = () => {
    setCreateFeedDialogOpen(false)
    setSelectedCreateType('description')
    setShowCreateTypeSelection(false)
    setNewFeedName("")
    setSelectedFeedToCopy("")
    setFeedDescription("")
    setIsAnalyzingFollows(false)
    setIsGeneratingFromDescription(false)
  }

  const handleCreateFeedDialogOpenChange = (open: boolean) => {
    if (!open) {
      resetCreateFeedDialog()
    } else {
      setCreateFeedDialogOpen(open)
    }
  }

  const proceedToConfiguration = () => {
    if (selectedCreateType === 'description') {
      // For description type, go directly to description input
      setShowCreateTypeSelection(false)
    } else {
      // For other types, go to name configuration
      setShowCreateTypeSelection(false)
    }
  }



  const switchToFeed = async (feed: ContentFeed) => {
    try {
      const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
      const userDid = session.did

      if (!userDid) {
        toast.error("You need to be logged in")
        return
      }

      // Activate the selected feed
      const response = await updateUserFeed(feed.id, { is_active: true })
      
      if (response.success) {
        // Update local state
        const updatedFeeds = feeds.map(f => ({
          ...f,
          is_active: f.id === feed.id
        }))
        setFeeds(updatedFeeds)
        
        toast.success(`Switched to "${feed.name}"`)
      } else {
        toast.error("Failed to switch feed: " + response.error)
      }
    } catch (error) {
      console.error("Error switching feed:", error)
      toast.error("Error switching feed")
    }
  }

  const handleFeedSwitch = (feed: ContentFeed) => {
    setFeedToSwitchTo(feed)
    setSwitchFeedDialogOpen(true)
  }

  const confirmFeedSwitch = async () => {
    if (feedToSwitchTo) {
      await switchToFeed(feedToSwitchTo)
      setFeedToSwitchTo(null)
    }
    setSwitchFeedDialogOpen(false)
  }

  const startRenameFeed = (feed: ContentFeed) => {
    setRenamingFeedId(feed.id)
    setRenameFeedName(feed.name)
  }

  const saveRenameFeed = async () => {
    if (!renamingFeedId || !renameFeedName.trim()) return

    try {
      const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
      const userDid = session.did

      if (!userDid) {
        toast.error("You need to be logged in")
        return
      }

      const response = await updateUserFeed(renamingFeedId, {
        name: renameFeedName.trim()
      })

      if (response.success) {
        const updatedFeeds = feeds.map(f => 
          f.id === renamingFeedId ? { ...f, name: renameFeedName.trim() } : f
        )
        setFeeds(updatedFeeds)
        
        toast.success("Feed renamed successfully")
      } else {
        toast.error("Failed to rename feed: " + response.error)
      }
    } catch (error) {
      console.error("Error renaming feed:", error)
      toast.error("Error renaming feed")
    }

    setRenamingFeedId(null)
    setRenameFeedName("")
  }

  const deleteFeed = async (feedId: string) => {
    if (feeds.length <= 1) {
      toast.error("Cannot delete the last feed")
      return
    }

    const feedToDelete = feeds.find(f => f.id === feedId)
    if (!feedToDelete) return

    try {
      const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
      const userDid = session.did

      if (!userDid) {
        toast.error("You need to be logged in")
        return
      }

      const response = await deleteUserFeed(feedId)

      if (response.success) {
        const remainingFeeds = feeds.filter(f => f.id !== feedId)
        setFeeds(remainingFeeds)

        // If deleting the active feed, switch to another one
        if (feedToDelete.is_active) {
          const otherFeed = remainingFeeds[0]
          if (otherFeed) {
            await switchToFeed(otherFeed)
          }
        }

        toast.success("Feed deleted successfully")
      } else {
        toast.error("Failed to delete feed: " + response.error)
      }
    } catch (error) {
      console.error("Error deleting feed:", error)
      toast.error("Error deleting feed")
    }
  }

  const handleDeleteFeed = (feed: ContentFeed) => {
    setFeedToDelete(feed)
    setDeleteFeedDialogOpen(true)
  }

  const confirmDeleteFeed = async () => {
    if (feedToDelete) {
      await deleteFeed(feedToDelete.id)
      setFeedToDelete(null)
    }
    setDeleteFeedDialogOpen(false)
  }

  const duplicateFeed = async (originalFeed: ContentFeed) => {
    try {
      setDuplicatingFeedId(originalFeed.id)
      
      const session = JSON.parse(localStorage.getItem('myfeedbuilder_session') || '{}')
      const userDid = session.did

      if (!userDid) {
        toast.error("You need to be logged in")
        return
      }

      // Get user's timezone
      const userTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone

      // Create duplicate feed data
      const duplicateFeedData = {
        name: `Copy of ${originalFeed.name}`,
        sources: originalFeed.sources.map((source: any) => ({
          ...source,
          id: undefined // Let the server assign new IDs
        })),
        preferences: {
          preferences: [...originalFeed.preferences.preferences],
          exclusions: [...originalFeed.preferences.exclusions]
        },
        schedule: {
          ...originalFeed.schedule
        },
        timezone: userTimezone
      }

      const response = await createUserFeed(duplicateFeedData)

      if (response.success) {
        trackFeedCreated("duplicate")
        await loadFeeds() // Refresh the feeds list
        toast.success("Feed duplicated successfully")
      } else {
        toast.error("Failed to duplicate feed: " + response.error)
      }
    } catch (error) {
      console.error("Error duplicating feed:", error)
      toast.error("Error duplicating feed")
    } finally {
      setDuplicatingFeedId(null)
    }
  }

  

  const handleScheduleEdit = (feed: ContentFeed) => {
    setFeedToEditSchedule(feed)
    setSchedulingEnabled(feed.schedule?.enabled || false)
    setScheduleTime(feed.schedule?.time || "01:00")
    setSelectedTimezone(feed.schedule?.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone)
    setScheduleDialogOpen(true)
  }



  const saveSchedule = async () => {
    if (!feedToEditSchedule) return

    try {
      // Update feed schedule via the new per-feed schedule API
      const result = await updateFeedSchedule(feedToEditSchedule.id, {
        enabled: schedulingEnabled,
        regenerationTime: scheduleTime,
        daysOfWeek: "mon,tue,wed,thu,fri,sat,sun",
        timezone: selectedTimezone
      })

      if (result.success) {
        // Update the feed locally
        const updatedFeeds = feeds.map(f => 
          f.id === feedToEditSchedule.id 
            ? { 
                ...f, 
                schedule: { 
                  enabled: schedulingEnabled, 
                  type: "daily", 
                  time: scheduleTime,
                  timezone: selectedTimezone
                } 
              }
            : f
        )
        setFeeds(updatedFeeds)
        setScheduleDialogOpen(false)
        toast.success("Schedule updated successfully")
      } else {
        toast.error("Failed to update schedule: " + result.error)
      }
    } catch (error) {
      console.error("Error updating schedule:", error)
      toast.error("Error updating schedule")
    }
  }

  return (
    <AppHeader>
    <div className="min-h-screen bg-gray-50 p-4 flex items-center justify-center">
      <div className="max-w-md mx-auto space-y-4 w-full">
        <div className="text-center py-3">
          <h1 className="text-2xl font-bold text-gray-900">Manage Feeds</h1>
          <p className="text-gray-600 mt-2">Create, organize, and switch between your content feeds</p>
        </div>

        {/* New Feed Button */}
        <div className="mb-6">
          <Dialog open={createFeedDialogOpen} onOpenChange={handleCreateFeedDialogOpenChange}>
            <DialogTrigger asChild>
              <Button variant="outline" className="w-full border-dashed">
                <Plus className="h-4 w-4 mr-2" />
                New feed
              </Button>
            </DialogTrigger>
            <DialogContent className="max-w-sm">
              <DialogHeader>
                <DialogTitle>
                  {showCreateTypeSelection ? 'Create New Feed' : 'Describe Your Feed'}
                </DialogTitle>
              </DialogHeader>
              
              {showCreateTypeSelection && (
                <div className="space-y-4">
                  <p className="text-sm text-gray-600">Choose how you'd like to start your new feed:</p>
                  
                  <RadioGroup 
                    value={selectedCreateType} 
                    onValueChange={(value: 'scratch' | 'copy' | 'analyze' | 'description') => setSelectedCreateType(value)}
                    className="space-y-3"
                  >
                    <div className="flex items-center space-x-3 p-3 border rounded-lg hover:bg-gray-50 border-orange-200 bg-orange-50">
                      <RadioGroupItem value="description" id="description" />
                      <div className="flex items-center space-x-2 flex-1">
                        <MessageSquare className="h-4 w-4 text-orange-500" />
                        <Label htmlFor="description" className="font-medium cursor-pointer flex-1">
                          Describe your feed
                          <p className="text-xs text-orange-600 font-normal">AI will create sources and preferences based on your description</p>
                        </Label>
                      </div>
                    </div>
                    
                    <div className="flex items-center space-x-3 p-3 border rounded-lg hover:bg-gray-50">
                      <RadioGroupItem value="scratch" id="scratch" />
                      <div className="flex items-center space-x-2 flex-1">
                        <Star className="h-4 w-4 text-blue-500" />
                        <Label htmlFor="scratch" className="font-medium cursor-pointer flex-1">
                          From scratch
                          <p className="text-xs text-gray-500 font-normal">Start with a blank feed</p>
                        </Label>
                      </div>
                    </div>
                    
                    <div className="flex items-center space-x-3 p-3 border rounded-lg hover:bg-gray-50">
                      <RadioGroupItem value="copy" id="copy" />
                      <div className="flex items-center space-x-2 flex-1">
                        <Copy className="h-4 w-4 text-green-500" />
                        <Label htmlFor="copy" className="font-medium cursor-pointer flex-1">
                          Copy existing feed
                          <p className="text-xs text-gray-500 font-normal">Duplicate an existing feed</p>
                        </Label>
                      </div>
                    </div>
                    
                    <div className="flex items-center space-x-3 p-3 border rounded-lg hover:bg-gray-50">
                      <RadioGroupItem value="analyze" id="analyze" />
                      <div className="flex items-center space-x-2 flex-1">
                        <Users className="h-4 w-4 text-purple-500" />
                        <Label htmlFor="analyze" className="font-medium cursor-pointer flex-1">
                          Generate with AI
                          <p className="text-xs text-gray-500 font-normal">Create preferences based on your accounts and likes</p>
                        </Label>
                      </div>
                    </div>
                  </RadioGroup>
                  
                  <Button 
                    onClick={proceedToConfiguration} 
                    className="w-full"
                  >
                    Continue
                  </Button>
                </div>
              )}
              
              {!showCreateTypeSelection && (
                <div className="space-y-4">
                  {selectedCreateType === 'description' ? (
                    <>
                      <div className="space-y-2">
                        <Label htmlFor="feed-description">Describe your ideal feed</Label>
                        <Textarea
                          id="feed-description"
                          placeholder="e.g., I want to see tech news, AI developments, and programming tutorials. No politics or celebrity gossip."
                          value={feedDescription}
                          onChange={(e) => setFeedDescription(e.target.value)}
                          className="min-h-[100px] resize-none"
                          maxLength={1000}
                        />
                        <div className="flex justify-between items-center text-xs text-gray-500">
                          <span>Explain what content you want to see and what you don't want to see</span>
                          <span>{feedDescription.length}/1000</span>
                        </div>
                      </div>
                      
                      <div className="space-y-2">
                        <Label className="text-sm font-medium text-gray-700">Try these examples:</Label>
                        <div className="grid grid-cols-1 gap-2">
                          <button
                            type="button"
                            onClick={() => setFeedDescription("I want to see adorable pictures of pets, especially cats and dogs. Include pet care tips, funny pet videos, and heartwarming pet stories. No sad or distressing animal content.")}
                            className="p-3 text-left text-sm bg-gray-50 hover:bg-gray-100 border border-gray-200 rounded-lg transition-colors"
                          >
                            <span className="font-medium text-gray-900">Pets & Animals</span>
                            <p className="text-gray-600 mt-1">Adorable pictures of pets, especially cats and dogs. Pet care tips, funny videos, and heartwarming stories. No sad animal content.</p>
                          </button>
                          <button
                            type="button"
                            onClick={() => setFeedDescription("I'm interested in machine learning research papers, AI discussions, and technical deep dives. Show me new research publications, paper summaries, and academic discussions. Avoid basic tutorials or beginner content.")}
                            className="p-3 text-left text-sm bg-gray-50 hover:bg-gray-100 border border-gray-200 rounded-lg transition-colors"
                          >
                            <span className="font-medium text-gray-900">ML Research & Papers</span>
                            <p className="text-gray-600 mt-1">Machine learning research papers, AI discussions, and technical deep dives. New publications and academic discussions. No basic tutorials.</p>
                          </button>
                          <button
                            type="button"
                            onClick={() => setFeedDescription("I want to see posts from the accounts I follow, but focus on their professional content, interesting articles, and thoughtful discussions. Exclude personal life updates, drama, arguments, and casual day-to-day posts.")}
                            className="p-3 text-left text-sm bg-gray-50 hover:bg-gray-100 border border-gray-200 rounded-lg transition-colors"
                          >
                            <span className="font-medium text-gray-900">Following (Professional Only)</span>
                            <p className="text-gray-600 mt-1">Posts from accounts you follow, but focus on professional content and thoughtful discussions. Exclude personal updates and drama.</p>
                          </button>
                        </div>
                      </div>
                      
                      <Button 
                        onClick={createFeedFromDescription} 
                        className="w-full" 
                        disabled={!feedDescription.trim() || feedDescription.trim().length < 10 || isGeneratingFromDescription}
                      >
                        {isGeneratingFromDescription ? (
                          <>
                            <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                            Generating...
                          </>
                        ) : (
                          "Generate Feed"
                        )}
                      </Button>
                    </>
                  ) : (
                    <>
                      <div className="space-y-2">
                        <Label htmlFor="feed-name">Feed Name</Label>
                        <Input
                          id="feed-name"
                          placeholder="e.g., Work Focus, Weekend Vibes"
                          value={newFeedName}
                          onChange={(e) => setNewFeedName(e.target.value)}
                          onKeyPress={(e) => e.key === 'Enter' && createNewFeed()}
                        />
                      </div>
                      
                      {selectedCreateType === 'copy' && (
                        <div className="space-y-2">
                          <Label htmlFor="feed-to-copy">Copy from feed</Label>
                          <Select value={selectedFeedToCopy} onValueChange={setSelectedFeedToCopy}>
                            <SelectTrigger>
                              <SelectValue placeholder="Select a feed to copy" />
                            </SelectTrigger>
                            <SelectContent>
                              {feeds.map((feed) => (
                                <SelectItem key={feed.id} value={feed.id}>
                                  {feed.name}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        </div>
                      )}
                      
                      {selectedCreateType === 'analyze' && (
                        <div className="p-3 bg-purple-50 border border-purple-200 rounded-lg">
                          <p className="text-sm text-purple-700">
                            We'll analyze your account activity and likes to automatically create content preferences for your feed.
                          </p>
                        </div>
                      )}
                      
                      <div className="flex gap-2">
                                              <Button 
                        variant="outline"
                        onClick={() => setShowCreateTypeSelection(true)}
                        className="flex-1"
                      >
                        Back
                      </Button>
                        <Button 
                          onClick={createNewFeed} 
                          className="flex-1" 
                          disabled={!newFeedName.trim() || (selectedCreateType === 'copy' && !selectedFeedToCopy) || isAnalyzingFollows}
                        >
                          {isAnalyzingFollows ? "Analyzing..." : "Create Feed"}
                        </Button>
                      </div>
                    </>
                  )}
                </div>
              )}
            </DialogContent>
          </Dialog>
          

        </div>

        {/* Feeds Grid */}
        <div className="space-y-4">
          <Label className="text-lg font-semibold text-gray-900">Your feeds</Label>
          {feeds.map((feed) => (
            <div key={feed.id} className={`flex flex-col p-4 rounded-lg border-2 transition-all ${feed.is_active ? 'border-blue-300 bg-blue-50' : 'border-gray-200 bg-white hover:border-gray-300'}`}>
              <div className="flex items-center gap-3 flex-1 mb-3">
                {renamingFeedId === feed.id ? (
                  <Input
                    value={renameFeedName}
                    onChange={(e) => setRenameFeedName(e.target.value)}
                    onKeyPress={(e) => {
                      if (e.key === 'Enter') saveRenameFeed()
                      if (e.key === 'Escape') {
                        setRenamingFeedId(null)
                        setRenameFeedName("")
                      }
                    }}
                    onBlur={saveRenameFeed}
                    className="text-lg font-medium"
                    autoFocus
                  />
                ) : (
                  <>
                      <div className="flex-1">
                        <h3 className="text-lg font-medium text-gray-900">{feed.name}</h3>
                        <div className="text-xs text-red-500 mt-1 space-y-1">
                        </div>
                        {feed.is_active && feed.last_generated_at && (
                        <button
                          onClick={() => {
                            window.open(BLUESKY_FEED_URL, '_blank')
                          }}
                          className="text-sm text-blue-600 hover:text-blue-800 hover:underline mt-1"
                        >
                          View on Bluesky
                        </button>
                      )}
                    </div>
                    {feed.is_active && (
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-medium text-green-700">Active</span>
                        <Check className="h-4 w-4 text-green-600" />
                      </div>
                    )}
                  </>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => router.push(`/manage-feed?feed=${feed.id}`)}
                  className="flex-1 text-blue-600 border-blue-200 hover:bg-blue-50"
                >
                  Edit
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => duplicateFeed(feed)}
                  disabled={duplicatingFeedId === feed.id}
                  className="text-gray-600 border-gray-200 hover:bg-gray-50"
                >
                  {duplicatingFeedId === feed.id ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Copy className="h-4 w-4" />
                  )}
                </Button>
                {!isAutoHourlyEnabled && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => handleScheduleEdit(feed)}
                    className="text-gray-600 border-gray-200 hover:bg-gray-50"
                  >
                    <Clock className="h-4 w-4" />
                  </Button>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setDigestDialogFeed(feed)}
                  className={`border-gray-200 hover:bg-gray-50 ${feed.digest?.subscribed ? 'text-emerald-600' : 'text-gray-600'}`}
                  title={feed.digest?.subscribed ? `Email digest on - ${feed.digest.frequency}` : 'Configure email digest'}
                >
                  <Mail className="h-4 w-4" />
                </Button>
                {!feed.is_active && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => handleFeedSwitch(feed)}
                    className="flex-1 text-blue-600 hover:bg-blue-100"
                  >
                    Activate
                  </Button>
                )}
                {feeds.length > 1 && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => handleDeleteFeed(feed)}
                    className="text-gray-500 hover:text-red-500"
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                )}
              </div>
            </div>
          ))}
        </div>

        {/* Feed Activation Confirmation Dialog */}
        <Dialog open={switchFeedDialogOpen} onOpenChange={setSwitchFeedDialogOpen}>
          <DialogContent className="max-w-sm">
            <DialogHeader>
              <DialogTitle>Activate Feed?</DialogTitle>
            </DialogHeader>
            <div className="space-y-4">
              <p className="text-sm text-gray-600">
                Activate "{feedToSwitchTo?.name}"? This will make it your active feed.
              </p>
              <div className="flex gap-2">
                <Button 
                  variant="outline" 
                  onClick={() => setSwitchFeedDialogOpen(false)}
                  className="flex-1"
                >
                  Cancel
                </Button>
                <Button 
                  onClick={confirmFeedSwitch}
                  className="flex-1"
                >
                  Activate
                </Button>
              </div>
            </div>
          </DialogContent>
        </Dialog>

        {/* Feed Delete Confirmation Dialog */}
        <Dialog open={deleteFeedDialogOpen} onOpenChange={setDeleteFeedDialogOpen}>
          <DialogContent className="max-w-sm">
            <DialogHeader>
              <DialogTitle>Delete Feed?</DialogTitle>
            </DialogHeader>
            <div className="space-y-4">
              <p className="text-sm text-gray-600">
                Are you sure you want to delete "{feedToDelete?.name}"? This action cannot be undone.
              </p>
              <div className="flex gap-2">
                <Button 
                  variant="outline" 
                  onClick={() => setDeleteFeedDialogOpen(false)}
                  className="flex-1"
                >
                  Cancel
                </Button>
                <Button 
                  variant="destructive"
                  onClick={confirmDeleteFeed}
                  className="flex-1"
                >
                  Delete
                </Button>
              </div>
            </div>
          </DialogContent>
        </Dialog>

        {/* Schedule Edit Dialog */}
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

                <div className="flex gap-2 pt-2">
                  <Button 
                    variant="outline" 
                    onClick={() => setScheduleDialogOpen(false)}
                    className="flex-1"
                  >
                    Cancel
                  </Button>
                  <Button 
                    onClick={saveSchedule}
                    className="flex-1"
                  >
                    Save
                  </Button>
                </div>
              </div>
            </DialogContent>
          </Dialog>
        )}


      </div>

      <ResearchConsentDialog
        open={showConsentDialog}
        onComplete={() => {
          setShowConsentDialog(false)
          if (isNewUserFlag) {
            setCreateFeedDialogOpen(true)
            setSelectedCreateType('description')
            setShowCreateTypeSelection(false)
          }
        }}
      />

      {digestDialogFeed && (
        <DigestSettingsDialog
          open={!!digestDialogFeed}
          onOpenChange={(open) => {
            if (!open) {
              setDigestDialogFeed(null)
              loadFeeds()
            }
          }}
          feedId={digestDialogFeed.id}
          feedName={digestDialogFeed.name}
        />
      )}
    </div>
    </AppHeader>
  )
}
