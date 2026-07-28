/** @type {import('next').NextConfig} */
const nextConfig = {
  allowedDevOrigins: ['127.0.0.1'],
  typescript: {
    ignoreBuildErrors: true,
  },
  images: {
    unoptimized: true,
  },
  async rewrites() {
    const apiTarget = process.env.API_URL || 'http://127.0.0.1:8090';
    return [
      {
        source: '/api/:path*',
        destination: `${apiTarget}/api/:path*`,
      },
      {
        source: '/xrpc/:path*',
        destination: `${apiTarget}/xrpc/:path*`,
      },
    ];
  },
}

export default nextConfig
