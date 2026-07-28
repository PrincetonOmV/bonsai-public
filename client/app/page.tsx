"use client"

import { useState } from "react"
import Link from "next/link"
import styles from "./landing.module.css"
import LoginPage from "@/components/onboarding/login-page"
import { useRouter } from "next/navigation"
import { getUserFeeds, createUserFeed, updateUserFeed } from "@/lib/api"
import { trackFeedCreated, trackLandingCtaClick } from "@/lib/analytics"
import { toast } from "sonner"

const cards = [
  {
    image: "/landing/card-img-1.svg",
    title: "Shape your feed",
    text: "Describe what you want to see - in your own words.",
  },
  {
    image: "/landing/card-img-2.svg",
    title: "Bonsai finds the content",
    text: "Bonsai gathers relevant posts from your network.",
  },
  {
    image: "/landing/card-img-3.svg",
    title: "Adjust your preferences",
    text: "Prioritize what matters. Filter out what does not.",
  },
  {
    image: "/landing/card-img-4.svg",
    title: "Fine-tune the ranking",
    text: "Choose how to order posts based on engagement, time, or relevance.",
  },
]

type Follow = {
  did: string
  handle: string
  displayName?: string
}

interface ContentExclusion {
  id: string
  content: string
  importance: "dont_want" | "strongly_dont_want"
  metadata?: any
}

const defaultExclusions: ContentExclusion[] = [
  {
    id: "1",
    content: "Nudity, sexual content, or NSFW material",
    importance: "strongly_dont_want",
    metadata: {
      source: "example",
      generated_at: new Date().toISOString(),
    },
  },
  {
    id: "2",
    content: "Political discussions, partisan content, or political debates",
    importance: "dont_want",
    metadata: {
      source: "example",
      generated_at: new Date().toISOString(),
    },
  },
]

export default function LandingPage() {
  const router = useRouter()
  const [showLogin, setShowLogin] = useState(false)
  const [isProcessing, setIsProcessing] = useState(false)
  const [processingMessage, setProcessingMessage] = useState("")

  const createInitialFeedAndRedirect = async (did: string) => {
    try {
      setProcessingMessage("Creating your feed...")
      const userTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone

      const feedResponse = await createUserFeed({
        name: "My Feed",
        sources: [
          {
            type: "following",
            label: "Your following timeline",
            config: { type: "following" },
            order_index: 0,
          },
        ],
        preferences: {
          preferences: [],
          exclusions: defaultExclusions,
        },
        schedule: {
          enabled: true,
          type: "daily",
          time: "01:00",
        },
        timezone: userTimezone,
      })

      if (feedResponse.success) {
        trackFeedCreated("initial")

        const updateResponse = await updateUserFeed(feedResponse.data?.feed_id!, {
          is_active: true,
        })

        if (!updateResponse.success) {
          console.warn("Failed to activate feed, but continuing:", updateResponse.error)
        }

        toast.success("Your feed is ready!")
        router.push(`/manage-feed?feed=${feedResponse.data?.feed_id}&new=true`)
      } else {
        throw new Error(feedResponse.error || "Failed to create feed")
      }
    } catch (error) {
      console.error("Error creating initial feed:", error)
      toast.error("Failed to create your feed. Please try again.")
      setIsProcessing(false)
    }
  }

  const handleLoginComplete = async (_follows: Follow[], did: string) => {
    try {
      setIsProcessing(true)
      setProcessingMessage("Analyzing your account...")
      const existingFeeds = await getUserFeeds()

      if (existingFeeds.success && existingFeeds.data?.feeds && existingFeeds.data.feeds.length > 0) {
        toast.success("Welcome back!")
        router.push("/feeds")
      } else {
        await createInitialFeedAndRedirect(did)
      }
    } catch (error) {
      console.error("Error completing login:", error)
      toast.error("Something went wrong. Please try again.")
      setIsProcessing(false)
    }
  }

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div className={`${styles.container} ${styles.headerInner}`}>
          <Link href="/" className={styles.logo}>
            <img src="/landing/favicon.svg" alt="Bonsai logo" className={styles.logoIcon} />
            <span className={styles.logoText}>Bonsai</span>
          </Link>
          <a
            href="https://arxiv.org/abs/2509.10776"
            target="_blank"
            rel="noreferrer"
            className={styles.readLink}
          >
            Read the Paper
          </a>
        </div>
      </header>

      <main className={styles.main}>
        <div className={styles.container}>
          <div className={styles.subtitle}>
            <span className={styles.subtitleDot} />
            A Peer-reviewed Study to be Presented at CHI 2026
          </div>
          <h1 className={styles.title}>Take control of your timeline. Build your own algorithm.</h1>
          <p className={styles.description}>
            Bonsai is a research system that replaces "black-box" engagement models with intentional,
            natural language-based curation.
          </p>
          <button
            type="button"
            className={styles.cta}
            onClick={() => {
              setShowLogin((prev) => {
                if (!prev) trackLandingCtaClick()
                return !prev
              })
            }}
            aria-expanded={showLogin}
            aria-controls="login-block"
          >
            Curate your Bluesky Feed
          </button>

          <div id="login-block" className={`${styles.formBlock} ${showLogin ? styles.formBlockActive : ""}`}>
            <div className={styles.formTitle}>Connect your Bluesky account</div>
            <div className={styles.formInner}>
              <LoginPage
                onNext={handleLoginComplete}
                isProcessing={isProcessing}
                processingMessage={processingMessage}
                showWelcome={false}
              />
            </div>
          </div>

          <section className={styles.cards}>
            {cards.map((card) => (
              <article key={card.title} className={styles.card}>
                <div className={styles.cardImageWrap}>
                  <img src={card.image} alt={card.title} className={styles.cardImage} />
                </div>
                <h2 className={styles.cardTitle}>{card.title}</h2>
                <p className={styles.cardText}>{card.text}</p>
              </article>
            ))}
          </section>
        </div>
      </main>

      <footer className={styles.footer}>
        <div className={styles.container}>
          <div className={styles.footerTop}>
            <Link href="/" className={styles.logo}>
              <img src="/landing/favicon.svg" alt="Bonsai logo" className={styles.logoIcon} />
              <span className={styles.logoText}>Bonsai</span>
            </Link>
            <div className={styles.footerLogos}>
              <img src="/landing/f-logo-1.webp" alt="Partner logo 1" className={styles.footerLogo} />
              <img src="/landing/f-logo-2.webp" alt="Partner logo 2" className={styles.footerLogo} />
              <img src="/landing/f-logo-3.webp" alt="Partner logo 3" className={styles.footerLogo} />
            </div>
          </div>

          <ul className={styles.footerLinks}>
            <li>
              <a className={styles.footerLink} href="https://arxiv.org/abs/2509.10776">
                Read the Paper
              </a>
            </li>
            <li>
              <a className={styles.footerLink} href="https://princeton.edu">
                Princeton University
              </a>
            </li>
            <li>
              <a className={styles.footerLink} href="https://citp.princeton.edu">
                CITP
              </a>
            </li>
            <li>
              <a className={styles.footerLink} href="https://hci.princeton.edu">
                Princeton HCI
              </a>
            </li>
            <li>
              <a className={styles.footerLink} href="https://github.com/princeton-hci">
                GitHub
              </a>
            </li>
          </ul>

          <p className={styles.footerCopy}>Bonsai is a research project from Princeton University.</p>
        </div>
      </footer>
    </div>
  )
}
