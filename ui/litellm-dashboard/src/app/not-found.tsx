// Comptech offline: branded 404 (e.g. /ui/settings, which is only a sidebar group, not a page)
// so a bad URL still shows the navbar logo and a way back instead of the bare Next.js 404.
import Link from "next/link";
import { COMPTECH_OFFLINE } from "@/lib/comptechOffline";
import { uiHref } from "@/utils/uiHref";
import comptechLogoDark from "../../public/assets/logos/comptech-navbar-logo-dark.svg";
import comptechLogoWhite from "../../public/assets/logos/comptech-navbar-logo-white.svg";

export default function NotFound() {
  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="flex h-14 items-center border-b border-border px-4">
        <Link href={uiHref("")} aria-label={COMPTECH_OFFLINE ? "Comptech AI Gateway home" : "Home"}>
          {COMPTECH_OFFLINE ? (
            <>
              <img src={comptechLogoDark.src} alt="Comptech AI Gateway" className="h-8 w-auto dark:hidden" />
              <img src={comptechLogoWhite.src} alt="" aria-hidden className="hidden h-8 w-auto dark:block" />
            </>
          ) : (
            "Home"
          )}
        </Link>
      </header>
      <main className="mx-auto flex max-w-md flex-col items-center gap-3 px-4 py-24 text-center">
        <h1 className="text-2xl font-semibold">Page not found</h1>
        <p className="text-sm text-muted-foreground">This page doesn&apos;t exist. Settings live under Router Settings, Logging &amp; Alerts, Admin Settings and UI Theme.</p>
        <div className="flex gap-2">
          <Link href={uiHref("")} className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground">Home</Link>
          <Link href={uiHref("router-settings")} className="rounded-md border border-border px-3 py-1.5 text-sm font-medium">Router Settings</Link>
        </div>
      </main>
    </div>
  );
}
