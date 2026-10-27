"use client";

// Comptech offline build: a catch-all for upstream UI strings and links we don't patch one by one.
// - Hides any <a> whose href points to another origin (docs, GitHub, Slack, Discord, calendly, litellm.ai ...).
// - Blocks window.open() to other origins.
// - Rewrites the visible word "LiteLLM" (case-sensitive) in text and title/placeholder/aria-label/alt to
//   "Comptech AI Gateway". Code/pre/textarea/input values are left alone so API examples stay correct.
// API paths, env vars, cookies and other internal identifiers are untouched (they are never rendered as text).
import { useEffect } from "react";
import { COMPTECH_OFFLINE } from "@/lib/comptechOffline";

const BRAND = "Comptech AI Gateway";
const ATTRS = ["title", "placeholder", "aria-label", "alt"] as const;
const SKIP = new Set(["CODE", "PRE", "SCRIPT", "STYLE", "TEXTAREA", "INPUT"]);

export function isExternalHref(href: string | null, origin: string): boolean {
  if (!href) return false;
  try {
    const u = new URL(href, origin);
    return (u.protocol === "http:" || u.protocol === "https:") && u.origin !== origin;
  } catch {
    return false;
  }
}

export function sanitize(root: Node, origin: string): void {
  const el = root.nodeType === 1 ? (root as Element) : root.parentElement;
  if (!el) return;
  if (root.nodeType === 3) {
    if (!el.closest("code,pre") && root.nodeValue?.includes("LiteLLM")) root.nodeValue = root.nodeValue.replace(/LiteLLM/g, BRAND);
    return;
  }
  const all = [el, ...Array.from(el.querySelectorAll("*"))];
  for (const n of all) {
    if (n.tagName === "A" && isExternalHref(n.getAttribute("href"), origin)) (n as HTMLElement).style.display = "none";
    for (const a of ATTRS) {
      const v = n.getAttribute(a);
      if (v && v.includes("LiteLLM")) n.setAttribute(a, v.replace(/LiteLLM/g, BRAND));
    }
  }
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  for (let t = walker.nextNode(); t; t = walker.nextNode()) {
    const p = t.parentElement;
    if (!t.nodeValue?.includes("LiteLLM") || !p || SKIP.has(p.tagName) || p.closest("code,pre")) continue;
    t.nodeValue = t.nodeValue.replace(/LiteLLM/g, BRAND);
  }
}

export default function ComptechOfflineSanitizer() {
  useEffect(() => {
    if (!COMPTECH_OFFLINE) return;
    const origin = window.location.origin;
    const fix = () => {
      if (document.title.includes("LiteLLM")) document.title = document.title.replace(/LiteLLM/g, BRAND);
    };
    sanitize(document.body, origin);
    fix();
    const obs = new MutationObserver((muts) => {
      for (const m of muts) {
        if (m.type === "characterData") sanitize(m.target, origin);
        else if (m.type === "attributes") sanitize(m.target, origin);
        else m.addedNodes.forEach((n) => sanitize(n, origin));
      }
      fix();
    });
    obs.observe(document.documentElement, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
      attributeFilter: ["href", ...ATTRS],
    });
    const origOpen = window.open;
    window.open = (url?: string | URL, ...rest) =>
      url && isExternalHref(String(url), origin) ? null : origOpen.call(window, url, ...rest);
    return () => {
      obs.disconnect();
      window.open = origOpen;
    };
  }, []);
  return null;
}
