"use client"

import { useEffect, useState } from "react"
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Switch } from "@/components/ui/switch"
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select"
import {
  getFeedDigest, subscribeFeedDigest, unsubscribeFeedDigest,
  sendFeedDigestNow, setAccountEmail,
  type DigestSettings,
} from "@/lib/api"

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
  feedId: string
  feedName: string
  userEmail?: string | null
}

const DEFAULT_SETTINGS: DigestSettings = {
  subscribed: false,
  frequency: "weekly",
  post_count: 15,
  delivery_time: "09:00",
}

export function DigestSettingsDialog({ open, onOpenChange, feedId, feedName, userEmail }: Props) {
  const [settings, setSettings] = useState<DigestSettings>(DEFAULT_SETTINGS)
  const [email, setEmail] = useState(userEmail || "")
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [status, setStatus] = useState<string | null>(null)

  const isValidEmail = (e: string) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(e.trim())

  useEffect(() => {
    if (!open) return
    let cancelled = false
    setLoading(true)
    getFeedDigest(feedId).then(r => {
      if (cancelled) return
      if (r.success && r.data) {
        setSettings({ ...DEFAULT_SETTINGS, ...r.data.digest })
        if (r.data.email) setEmail(r.data.email)
      }
      setLoading(false)
    })
    return () => { cancelled = true }
  }, [open, feedId])

  const save = async () => {
    setError(null); setStatus(null); setSaving(true)
    try {
      if (email && email !== userEmail) {
        const r = await setAccountEmail(email)
        if (!r.success) { setError(r.error || "Failed to save email"); setSaving(false); return }
      }
      if (settings.subscribed) {
        const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone
        const r = await subscribeFeedDigest(feedId, { ...settings, email, timezone })
        if (!r.success) { setError(r.error || "Failed to subscribe"); setSaving(false); return }
        if (r.data?.digest) setSettings((s: DigestSettings) => ({ ...s, ...r.data!.digest }))
      } else {
        await unsubscribeFeedDigest(feedId)
      }
      onOpenChange(false)
    } catch (e: any) {
      setError(String(e))
    }
    setSaving(false)
  }

  const sendNow = async () => {
    setStatus(null); setError(null)
    const r = await sendFeedDigestNow(feedId)
    if (r.success) setStatus("Digest sending - check your inbox in a few minutes.")
    else setError(r.error || "Failed to send digest")
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[560px] max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Email digest - {feedName}</DialogTitle>
          <DialogDescription>
            Receive this feed as an email digest. Settings are per-feed, so each of your feeds can have its own schedule and size.
          </DialogDescription>
        </DialogHeader>

        {loading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">Loading...</div>
        ) : (
          <div className="space-y-5">
            <div className="flex items-center justify-between rounded-lg border p-3">
              <div>
                <div className="text-sm font-medium">Send me this feed by email</div>
                <div className="text-xs text-muted-foreground">You can toggle individual feeds without unsubscribing from others.</div>
              </div>
              <Switch checked={settings.subscribed} onCheckedChange={v => setSettings(s => ({ ...s, subscribed: v }))} />
            </div>

            <div className={settings.subscribed ? "" : "opacity-50 pointer-events-none"}>
              <div className="space-y-5">
                <div className="space-y-2">
                  <Label htmlFor="email">Email address</Label>
                  <Input id="email" type="email" value={email} onChange={e => setEmail(e.target.value)} placeholder="you@example.com" disabled={!settings.subscribed} />
                  {settings.subscribed && email.trim() && !isValidEmail(email) && (
                    <p className="text-xs text-red-500">Please enter a valid email address.</p>
                  )}
                  <p className="text-xs text-muted-foreground">Used for every feed digest on this account.</p>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-2">
                    <Label>Frequency</Label>
                    <Select value={settings.frequency} onValueChange={(v: any) => setSettings(s => ({ ...s, frequency: v }))} disabled={!settings.subscribed}>
                      <SelectTrigger><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="daily">Daily</SelectItem>
                        <SelectItem value="weekly">Weekly</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="space-y-2">
                    <Label>Delivery time</Label>
                    <Input type="time" value={settings.delivery_time} onChange={e => setSettings(s => ({ ...s, delivery_time: e.target.value }))} disabled={!settings.subscribed} />
                  </div>
                </div>

                <div className="space-y-2">
                  <Label>Posts per digest <span className="text-xs text-muted-foreground">(max 15)</span></Label>
                  <Input
                    type="number" min={1} max={15}
                    value={settings.post_count}
                    onChange={e => setSettings((s: DigestSettings) => ({ ...s, post_count: Number(e.target.value) }))}
                    onBlur={e => setSettings((s: DigestSettings) => ({ ...s, post_count: Math.max(1, Math.min(15, Number(e.target.value) || 10)) }))}
                    disabled={!settings.subscribed}
                  />
                </div>

                {settings.next_send && (
                  <p className="text-xs text-muted-foreground">
                    Next digest: {new Date(settings.next_send).toLocaleString()}
                  </p>
                )}
              </div>
            </div>

            {error && <p className="text-sm text-red-600">{error}</p>}
            {status && <p className="text-sm text-emerald-600">{status}</p>}

            <div className="flex items-center justify-between gap-2">
              <Button variant="outline" onClick={sendNow} disabled={!settings.subscribed || !isValidEmail(email)}>
                Send me one now
              </Button>
              <div className="flex gap-2">
                <Button variant="ghost" onClick={() => onOpenChange(false)}>Close</Button>
                <Button onClick={save} disabled={saving || (settings.subscribed && !isValidEmail(email))}>
                  {saving ? "Saving..." : "Save"}
                </Button>
              </div>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
