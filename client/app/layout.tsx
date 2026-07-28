import type { Metadata } from 'next'
import { Geist, Inter, Prociono, Rethink_Sans } from 'next/font/google'
import Script from 'next/script'
import './globals.css'

const geistSans = Geist({
  subsets: ['latin'],
  variable: '--font-geist-sans',
})

const inter = Inter({
  subsets: ['latin'],
  variable: '--font-inter',
})

const prociono = Prociono({
  weight: '400',
  subsets: ['latin'],
  variable: '--font-prociono',
})

const rethinkSans = Rethink_Sans({
  subsets: ['latin'],
  variable: '--font-rethink-sans',
})

const GOOGLE_TAG_ID = process.env.NEXT_PUBLIC_GOOGLE_TAG_ID?.trim()

export const metadata: Metadata = {
  title: 'Bonsai',
  description:
    'Bonsai is a research system that replaces black-box engagement models with intentional, natural language-based curation.',
  icons: {
    icon: '/landing/favicon.svg',
    shortcut: '/landing/favicon.svg',
  },
}

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode
}>) {
  return (
    <html
      lang="en"
      className={`${geistSans.variable} ${inter.variable} ${prociono.variable} ${rethinkSans.variable}`}
    >
      <body className="min-h-screen font-sans antialiased">
        {children}
        {GOOGLE_TAG_ID ? (
          <Script
            src={`https://www.googletagmanager.com/gtag/js?id=${GOOGLE_TAG_ID}`}
            strategy="beforeInteractive"
          />
        ) : null}
        {GOOGLE_TAG_ID ? (
          <Script id="google-tag" strategy="beforeInteractive">
            {`window.dataLayer = window.dataLayer || [];
function gtag(){dataLayer.push(arguments);}
gtag('js', new Date());

gtag('config', '${GOOGLE_TAG_ID}');`}
          </Script>
        ) : null}
      </body>
    </html>
  )
}
