"use client"

import { useEffect, useState } from "react"
import { useParams } from "next/navigation"
import { getDigestSession } from "@/lib/api"

/**
 * Web view of a sent email digest. Rendered when users click the "view in
 * browser" link in an email.
 */
export default function DigestWebViewPage() {
  const { token } = useParams<{ token: string }>()
  const [data, setData] = useState<any>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!token) return
    getDigestSession(String(token)).then(r => {
      if (r.success) setData(r.data)
      else setErr(r.error || "Not found")
    })
  }, [token])

  if (err) return <div className="p-10 text-center text-red-600">{err}</div>
  if (!data) return <div className="p-10 text-center text-muted-foreground">Loading...</div>

  const posts: any[] = data.posts || []
  const categories: string[] = data.categories || []
  const grouped: Record<string, any[]> = {}

  if (categories.length > 0) {
    categories.forEach(category => { grouped[category] = [] })
    posts.forEach(post => {
      const category = (post._category || "General").split(",")[0].trim()
      const bucket = categories.find(item => item === category) || "More"
      if (!grouped[bucket]) grouped[bucket] = []
      grouped[bucket].push(post)
    })
  } else {
    grouped[""] = posts
  }

  return (
    <div className="max-w-2xl mx-auto px-5 py-8">
      <h1 className="text-2xl font-bold">{data.feed_name || "Your feed digest"}</h1>
      <p className="text-sm text-muted-foreground">
        Sent {new Date(data.sent_at).toLocaleString()}
      </p>

      {Object.entries(grouped).map(([section, items]) => (
        <section key={section} className="mt-8">
          {section && <h2 className="text-sm font-semibold uppercase tracking-wide text-muted-foreground mb-3">{section}</h2>}
          <div className="space-y-4">
            {items.map((p: any, i: number) => (
              <article key={p.uri || i} className="rounded-xl bg-white dark:bg-zinc-900 border p-4">
                <header className="flex items-center gap-3 mb-2">
                  {p.author?.avatar && <img src={p.author.avatar} alt="" className="w-9 h-9 rounded-full" />}
                  <div>
                    <div className="text-sm font-semibold">{p.author?.display_name || p.author?.handle || "Unknown"}</div>
                    <div className="text-xs text-muted-foreground">@{p.author?.handle}</div>
                  </div>
                </header>
                <p className="whitespace-pre-wrap text-sm">{p.text}</p>
                {p.images?.length > 0 && (
                  <div className="mt-3 grid grid-cols-2 gap-2">
                    {p.images.slice(0, 4).map((url: string, idx: number) => (
                      <img key={idx} src={url} alt="" className="rounded-lg w-full object-cover max-h-60" />
                    ))}
                  </div>
                )}
                <footer className="mt-3 flex gap-4 text-xs text-muted-foreground">
                  <span>Likes {p.stats?.likes ?? 0}</span>
                  <span>Reposts {p.stats?.reposts ?? 0}</span>
                  <span>Replies {p.stats?.replies ?? 0}</span>
                  {p.url && <a href={p.url} className="ml-auto underline">View</a>}
                </footer>
                {p._why_signals && (
                  <details className="mt-2 text-xs text-muted-foreground">
                    <summary className="cursor-pointer">Why am I seeing this?</summary>
                    <pre className="whitespace-pre-wrap mt-1">{JSON.stringify(p._why_signals, null, 2)}</pre>
                  </details>
                )}
              </article>
            ))}
          </div>
        </section>
      ))}
    </div>
  )
}
