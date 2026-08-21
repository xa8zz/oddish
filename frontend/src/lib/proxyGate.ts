/**
 * Origin-host gate for a proxied self-host deployment.
 *
 * When the public hostname is a reverse proxy (e.g. a Cloudflare Worker in
 * front of the Railway service domain), the origin hostname is still
 * reachable directly. The proxy attaches a shared secret header; any request
 * without it is redirected to the public origin so only one hostname ever
 * serves the app. Inert unless both env vars are set.
 */
export const PROXY_SECRET_HEADER = "x-oddish-proxy";

export type ProxyGateConfig = {
  secret: string | undefined;
  publicOrigin: string | undefined;
};

export function proxyGateConfigFromEnv(
  env: Record<string, string | undefined> = process.env
): ProxyGateConfig {
  return {
    secret: env.ODDISH_PROXY_SECRET || undefined,
    publicOrigin: env.NEXT_PUBLIC_APP_URL || undefined,
  };
}

/**
 * Returns the absolute public URL to redirect to, or null when the request
 * may be served (gate disabled, or the proxy secret matches).
 */
export function proxyGateRedirect(
  config: ProxyGateConfig,
  headerValue: string | null,
  pathAndQuery: string
): string | null {
  if (!config.secret || !config.publicOrigin) return null;
  if (headerValue === config.secret) return null;
  return new URL(pathAndQuery, config.publicOrigin).toString();
}

/**
 * Absolute URL for an app-issued redirect. Behind the proxy `request.url`
 * names the origin host (Next does not rewrite it from X-Forwarded-Host), so
 * when a public origin is configured every redirect is built from it.
 */
export function publicUrlFor(
  config: ProxyGateConfig,
  pathAndQuery: string,
  fallbackBase: string
): string {
  return new URL(pathAndQuery, config.publicOrigin || fallbackBase).toString();
}
