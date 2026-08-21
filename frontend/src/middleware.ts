import { clerkMiddleware, createRouteMatcher } from "@clerk/nextjs/server";
import { trace } from "@opentelemetry/api";
import { NextResponse } from "next/server";
import type { NextFetchEvent, NextRequest } from "next/server";

import {
  PROXY_SECRET_HEADER,
  proxyGateConfigFromEnv,
  proxyGateRedirect,
  publicUrlFor,
} from "@/lib/proxyGate";

const isPublicRoute = createRouteMatcher([
  "/",
  "/sign-in(.*)",
  "/sign-up(.*)",
  "/share(.*)",
  "/datasets(.*)",
  // Public so link-unfurl bots (Slack, Twitter) can read OG/Twitter meta;
  // real unauthed users are redirected by the (app) layout and no data is
  // fetched until authed. Do not gate this without preserving unfurls.
  "/experiments(.*)",
  "/api/public(.*)",
  "/api/client-traces(.*)",
]);

function attachTraceparent(response: NextResponse): NextResponse {
  const span = trace.getActiveSpan();
  if (!span) return response;
  const ctx = span.spanContext();
  if (!ctx.traceId || !ctx.spanId || /^0+$/.test(ctx.traceId)) {
    return response;
  }
  const flags = (ctx.traceFlags & 0xff).toString(16).padStart(2, "0");
  const traceparent = `00-${ctx.traceId}-${ctx.spanId}-${flags}`;
  const entry = `traceparent;desc="${traceparent}"`;
  const existing = response.headers.get("Server-Timing");
  response.headers.set(
    "Server-Timing",
    existing ? `${existing}, ${entry}` : entry
  );
  return response;
}

// Self-host origin gate (see lib/proxyGate): when ODDISH_PROXY_SECRET and
// NEXT_PUBLIC_APP_URL are set, only requests carrying the proxy's secret
// header are served; everything else is sent to the public origin. Runs
// before Clerk so a direct hit on the origin host never starts a session.
// App-issued redirects are built from the public origin too: behind the
// proxy `request.url` still names the origin host.
const proxyGate = proxyGateConfigFromEnv();

const withClerk = clerkMiddleware(async (auth, request) => {
  if (!isPublicRoute(request)) {
    await auth.protect();
  }
  if (request.nextUrl.pathname === "/" && (await auth()).userId) {
    return NextResponse.redirect(
      publicUrlFor(proxyGate, "/dashboard", request.url)
    );
  }
  return attachTraceparent(NextResponse.next());
});

export default function middleware(
  request: NextRequest,
  event: NextFetchEvent
) {
  const target = proxyGateRedirect(
    proxyGate,
    request.headers.get(PROXY_SECRET_HEADER),
    request.nextUrl.pathname + request.nextUrl.search
  );
  if (target) return NextResponse.redirect(target, 308);
  return withClerk(request, event);
}

export const config = {
  matcher: [
    "/((?!_next|[^?]*\\.(?:html?|css|js(?!on)|jpe?g|webp|png|gif|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)",
    "/(api|trpc)(.*)",
  ],
};
