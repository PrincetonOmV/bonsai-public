"use client"

import type React from "react"

import { useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { ArrowLeft, ArrowRight, Loader2, Shield, KeyRound } from "lucide-react"
import { AtpAgent } from "@atproto/api"
import { registerUser, loginUser, startOAuthLogin, UserSession, getUserFeeds } from "@/lib/api"
import { trackAuthStart } from "@/lib/analytics"

const INPUT_CLASS = "h-11 rounded-xl border-[#002D15]/15 bg-white focus-visible:ring-[#002D15]/20 placeholder:text-[#002D15]/25"
const BTN_PRIMARY = "h-11 rounded-xl bg-[#002D15] hover:bg-[#002D15]/85 text-white"
const BTN_OUTLINE = "h-11 rounded-xl border-[#002D15]/15 text-[#002D15]/70 hover:bg-[#002D15]/5"

function ErrorBanner({ message }: { message: string | null }) {
  if (!message) return null
  return (
    <div className="rounded-2xl bg-red-50 border border-red-200/60 px-4 py-3">
      <p className="text-sm text-red-700">{message}</p>
    </div>
  )
}

function HandleInput({ id, value, onChange, disabled }: {
  id: string
  value: string
  onChange: (v: string) => void
  disabled: boolean
}) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium text-[#002D15]/80">
        Bluesky Handle
      </label>
      <div className="relative">
        <Input
          id={id}
          placeholder="your-handle"
          value={value}
          onChange={(e) => onChange(e.target.value.replace(/\s/g, ""))}
          disabled={disabled}
          className={`${INPUT_CLASS} pr-[120px]`}
          spellCheck={false}
          autoComplete="username"
          autoCapitalize="none"
          name="handle"
          required
        />
        {!value.includes(".") && (
          <span className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-sm text-[#002D15]/30 select-none">
            .bsky.social
          </span>
        )}
      </div>
    </div>
  )
}

interface LoginPageProps {
  onNext: (follows: Array<{did: string, handle: string, displayName?: string}>, did: string) => void
  onBack?: () => void
  isProcessing?: boolean
  processingMessage?: string
  showWelcome?: boolean
}

export default function LoginPage({ onNext, onBack, isProcessing = false, processingMessage = "", showWelcome = false }: LoginPageProps) {
  const [username, setUsername] = useState("")
  const [password, setPassword] = useState("")
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [step, setStep] = useState<"bluesky" | "server">("bluesky")
  const [sessionData, setSessionData] = useState<UserSession | null>(null)
  const [useAppPassword, setUseAppPassword] = useState(false)
  const [oauthHandle, setOauthHandle] = useState("")

  const normalizeHandle = (raw: string) => {
    const h = raw.trim().replace(/^@/, "")
    if (!h) return h
    return h.includes(".") ? h : `${h}.bsky.social`
  }

  const [needs2FA, setNeeds2FA] = useState(false)
  const [verificationCode, setVerificationCode] = useState("")
  const [authSession, setAuthSession] = useState<any>(null)

  const handle2FASubmit = async (e: React.FormEvent) => {
    e.preventDefault()

    if (!verificationCode || verificationCode.trim().length === 0) {
      setError("Please enter the verification code")
      return
    }

    setError(null)
    setIsLoading(true)

    try {
      const agent = new AtpAgent({
        service: "https://bsky.social",
        persistSession: () => {},
      })

      let authData;
      try {
        if (authSession.confirmEmail) {
          const result = await authSession.confirmEmail({ token: verificationCode })
          authData = result.success ? result.data : result
        } else if (authSession.agent) {
          const result = await authSession.agent.com.atproto.server.confirmEmail({
            token: verificationCode,
            email: authSession.email || `${username}@bsky.social`
          })
          authData = result.success ? result.data : result
        } else {
          const result = await agent.login({
            identifier: username,
            password: password,
            authFactorToken: verificationCode
          })
          authData = result.success ? result.data : result
        }
      } catch (apiError: any) {
        if (apiError?.message?.includes('invalid') || apiError?.message?.includes('expired')) {
          throw new Error("Invalid or expired verification code. Please try again.")
        }
        throw apiError
      }

      if (!authData) {
        throw new Error("Verification failed. Please try again.")
      }

      setNeeds2FA(false)
      setVerificationCode("")
      setAuthSession(null)
      await proceedWithAuthentication(authData)
    } catch (err) {
      console.error("2FA verification error:", err)
      setError(typeof err === 'object' && err !== null && 'message' in err
        ? (err as Error).message
        : "Invalid verification code. Please try again.")
    } finally {
      setIsLoading(false)
    }
  }

  const proceedWithAuthentication = async (authData: any) => {
    const did = authData.did

    let agent = new AtpAgent({
      service: "https://bsky.social",
      persistSession: () => {},
    })

    if (authData.accessJwt && agent.resumeSession) {
      try {
        await agent.resumeSession(authData)
      } catch (error) {
        console.warn("Could not resume session, continuing without it:", error)
      }
    }

    const { data: followsData } = await agent.getFollows({ actor: did })

    const session: UserSession = {
      did,
      handle: authData.handle,
      accessJwt: authData.accessJwt,
      refreshJwt: authData.refreshJwt,
      appPassword: password,
      follows: followsData.follows.map(follow => ({
        did: follow.did,
        handle: follow.handle,
        displayName: follow.displayName
      }))
    }

    setSessionData(session)
    setStep("server")

    const safeSession = { did: session.did, handle: session.handle }

    const loginResult = await loginUser(session);

    if (loginResult.success) {
      const feedsResponse = await getUserFeeds()
      if (feedsResponse.success && feedsResponse.data?.feeds && feedsResponse.data.feeds.length > 0) {
        localStorage.setItem('myfeedbuilder_session', JSON.stringify(safeSession))
        setPassword("")
        onNext(session.follows, did)
      } else {
        localStorage.setItem('myfeedbuilder_session', JSON.stringify(safeSession))
        localStorage.setItem('myfeedbuilder_new_user', 'true')
        setPassword("")
        window.location.href = '/feeds?newuser=true'
      }
    } else if (loginResult.error?.includes('User not registered')) {
      const registerResult = await registerUser(session);
      if (registerResult.success) {
        localStorage.setItem('myfeedbuilder_session', JSON.stringify(safeSession))
        localStorage.setItem('myfeedbuilder_new_user', 'true')
        localStorage.setItem('myfeedbuilder_pending_signup_method', 'app_password')
        setPassword("")
        window.location.href = '/feeds?newuser=true'
      } else {
        throw new Error(registerResult.error || "Registration failed")
      }
    } else {
      throw new Error(loginResult.error || "Server authentication failed")
    }
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()

    if (!username || !password) {
      setError("Please enter both username and password")
      return
    }

    setError(null)
    setIsLoading(true)

    const normalizedUsername = normalizeHandle(username)
    trackAuthStart("app_password")

    try {
      const agent = new AtpAgent({
        service: "https://bsky.social",
        persistSession: () => {},
      })

      const { success, data } = await agent.login({
        identifier: normalizedUsername,
        password: password,
      })

      if (!success) {
        throw new Error("Authentication failed")
      }

      await proceedWithAuthentication(data)

    } catch (err: any) {
      console.error("Login error:", err)

      if (err?.error === 'AuthFactorTokenRequired' ||
          err?.message?.includes('email') ||
          err?.message?.includes('verification') ||
          err?.message?.includes('token')) {
        setAuthSession(err.session || err)
        setNeeds2FA(true)
        setError("Please enter the 6-digit verification code sent to your email")
      } else {
        setError(typeof err === 'object' && err !== null && 'message' in err
          ? (err as Error).message
          : "Login failed. Please check your username and password.")
        setStep("bluesky")
      }
    } finally {
      setIsLoading(false)
    }
  }

  const handleOAuthLogin = async (e: React.FormEvent) => {
    e.preventDefault()

    const handle = normalizeHandle(oauthHandle)
    if (!handle) {
      setError("Please enter your Bluesky handle")
      return
    }

    setError(null)
    setIsLoading(true)
    trackAuthStart("oauth")

    try {
      const result = await startOAuthLogin(handle)
      if (result.success && result.data?.redirect_url) {
        window.location.href = result.data.redirect_url
      } else {
        setError(result.error || "Failed to start login")
        setIsLoading(false)
      }
    } catch (err) {
      console.error("OAuth login error:", err)
      setError("Failed to connect to server")
      setIsLoading(false)
    }
  }

  const getLoadingMessage = () => {
    if (isProcessing && processingMessage) return processingMessage;
    if (step === "bluesky") return "Connecting to Bluesky...";
    return "Setting up your account...";
  }

  const isFormDisabled = isLoading || isProcessing;

  // --- 2FA view ---
  if (needs2FA) {
    return (
      <div className="space-y-5">
        <ErrorBanner message={error} />

        <form onSubmit={handle2FASubmit} className="space-y-5">
          <div className="text-center space-y-1.5">
            <p className="font-display text-lg text-[#002D15]">
              Email Verification
            </p>
            <p className="text-sm text-[#002D15]/60">
              Enter the code sent to your email address
            </p>
          </div>

          <Input
            id="verification-code"
            placeholder="000000"
            value={verificationCode}
            onChange={(e) => setVerificationCode(e.target.value)}
            disabled={isFormDisabled}
            className="h-12 text-center font-mono text-xl tracking-[0.3em] rounded-xl border-[#002D15]/15 bg-white focus-visible:ring-[#002D15]/20"
            autoComplete="one-time-code"
            required
          />

          <div className="flex gap-3">
            <Button
              type="button"
              variant="outline"
              onClick={() => {
                setNeeds2FA(false)
                setVerificationCode("")
                setAuthSession(null)
                setError(null)
              }}
              className={`flex-1 ${BTN_OUTLINE}`}
              disabled={isFormDisabled}
            >
              <ArrowLeft className="mr-2 h-4 w-4" /> Back
            </Button>
            <Button
              type="submit"
              className={`flex-1 ${BTN_PRIMARY}`}
              disabled={isFormDisabled || !verificationCode.trim()}
            >
              {isFormDisabled ? (
                <><Loader2 className="mr-2 h-4 w-4 animate-spin" /> Verifying</>
              ) : (
                <>Verify Code <ArrowRight className="ml-2 h-4 w-4" /></>
              )}
            </Button>
          </div>
        </form>
      </div>
    )
  }

  // --- App password view ---
  if (useAppPassword) {
    return (
      <div className="space-y-5">
        <ErrorBanner message={error} />

        <form onSubmit={handleSubmit} className="space-y-4">
          <HandleInput id="username" value={username} onChange={setUsername} disabled={isFormDisabled} />

          <div className="space-y-1.5">
            <label htmlFor="password" className="block text-sm font-medium text-[#002D15]/80">
              App Password
            </label>
            <Input
              id="password"
              type="password"
              placeholder="xxxx-xxxx-xxxx-xxxx"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              disabled={isFormDisabled}
              className={INPUT_CLASS}
              required
            />
            <p className="text-xs text-[#002D15]/50 leading-relaxed">
              Create one at{" "}
              <a
                href="https://bsky.app/settings/app-passwords"
                target="_blank"
                rel="noopener noreferrer"
                className="underline underline-offset-2 hover:text-[#002D15]/70 transition-colors"
              >
                bsky.app/settings/app-passwords
              </a>
            </p>
          </div>

          <div className="flex gap-3 pt-1">
            <Button
              type="button"
              variant="outline"
              onClick={() => { setUseAppPassword(false); setError(null) }}
              className={`flex-1 ${BTN_OUTLINE}`}
              disabled={isFormDisabled}
            >
              <ArrowLeft className="mr-2 h-4 w-4" /> Back
            </Button>
            <Button
              type="submit"
              className={`flex-1 ${BTN_PRIMARY}`}
              disabled={isFormDisabled}
            >
              {isFormDisabled ? (
                <><Loader2 className="mr-2 h-4 w-4 animate-spin" /> {getLoadingMessage()}</>
              ) : (
                <>Sign in <ArrowRight className="ml-2 h-4 w-4" /></>
              )}
            </Button>
          </div>
        </form>
      </div>
    )
  }

  // --- Default OAuth view ---
  return (
    <div className="space-y-5">
      {showWelcome && (
        <div className="text-center space-y-3 mb-2">
          <h1 className="font-display text-2xl text-[#002D15]">
            Connect your Bluesky account
          </h1>
          <p className="text-sm text-[#002D15]/60 max-w-sm mx-auto leading-relaxed">
            Build personalized feeds by choosing sources, setting content preferences, and controlling what you see.
          </p>
        </div>
      )}

      <ErrorBanner message={error} />

      <form onSubmit={handleOAuthLogin} className="space-y-4">
        <HandleInput id="oauth-handle" value={oauthHandle} onChange={setOauthHandle} disabled={isFormDisabled} />

        <div className="flex gap-3 pt-1">
          {onBack && (
            <Button
              type="button"
              variant="outline"
              onClick={onBack}
              className={`flex-1 ${BTN_OUTLINE}`}
              disabled={isFormDisabled}
            >
              <ArrowLeft className="mr-2 h-4 w-4" /> Back
            </Button>
          )}
          <Button
            type="submit"
            className={`${onBack ? 'flex-1' : 'w-full'} h-12 rounded-full bg-[#002D15] hover:bg-[#002D15]/85 text-white shadow-lg shadow-[#1a3a2a]/16 transition-all`}
            disabled={isFormDisabled || !oauthHandle.trim()}
          >
            {isFormDisabled ? (
              <><Loader2 className="mr-2 h-4 w-4 animate-spin" /> Redirecting to Bluesky...</>
            ) : (
              <><Shield className="mr-2 h-4 w-4" /> Continue with Bluesky</>
            )}
          </Button>
        </div>

        <div className="flex items-center gap-2 justify-center pt-1">
          <Shield className="h-3 w-3 text-[#002D15]/30" />
          <p className="text-xs text-[#002D15]/40">
            You'll authorize on Bluesky's site.
          </p>
        </div>
      </form>

      <div className="relative py-1">
        <div className="absolute inset-0 flex items-center">
          <div className="w-full border-t border-[#002D15]/10" />
        </div>
        <div className="relative flex justify-center">
          <span className="bg-white px-3 text-xs text-[#002D15]/35 uppercase tracking-wider">or</span>
        </div>
      </div>

      <button
        type="button"
        className="w-full flex items-center justify-center gap-2 py-2.5 text-sm text-[#002D15]/50 hover:text-[#002D15]/70 transition-colors"
        onClick={() => { setUseAppPassword(true); setError(null) }}
        disabled={isFormDisabled}
      >
        <KeyRound className="h-3.5 w-3.5" />
        Use app password instead
      </button>
    </div>
  )
}
