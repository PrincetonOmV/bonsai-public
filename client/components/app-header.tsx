"use client"

import { useEffect, useState } from "react"
import { useRouter } from "next/navigation"
import { LogOut, ChevronDown } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { logoutUser, ensureSession } from "@/lib/api"

interface AppHeaderProps {
  children: React.ReactNode
}

export function AppHeader({ children }: AppHeaderProps) {
  const router = useRouter()
  const [handle, setHandle] = useState<string | null>(null)
  const [ready, setReady] = useState(false)

  useEffect(() => {
    ensureSession().then((session) => {
      if (session) {
        setHandle(session.handle)
        setReady(true)
      } else {
        router.replace("/")
      }
    })
  }, [router])

  const handleSignOut = async () => {
    await logoutUser()
    localStorage.removeItem("myfeedbuilder_session")
    localStorage.removeItem("myfeedbuilder_new_user")
    router.push("/")
  }

  if (!ready) return null

  return (
    <div className="relative">
      <div className="absolute top-3 right-4 z-50">
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="sm"
              className="h-8 px-3 text-sm text-gray-500 hover:text-gray-700 hover:bg-gray-100 font-normal gap-1.5 rounded-md"
            >
              @{handle}
              <ChevronDown className="h-3.5 w-3.5" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-44">
            <DropdownMenuItem
              onClick={handleSignOut}
              className="text-red-600 focus:text-red-600 cursor-pointer"
            >
              <LogOut className="h-4 w-4 mr-2" />
              Sign out
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {children}
    </div>
  )
}
