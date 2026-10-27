import { describe, expect, it } from "vitest";
import { isExternalHref, sanitize } from "./ComptechOfflineSanitizer";

describe("ComptechOfflineSanitizer", () => {
  const origin = "https://gw.local";
  it("detects external hrefs", () => {
    expect(isExternalHref("https://docs.litellm.ai/docs", origin)).toBe(true);
    expect(isExternalHref("/ui/keys", origin)).toBe(false);
    expect(isExternalHref("mailto:x@y", origin)).toBe(false);
  });
  it("rewrites LiteLLM text and hides external links, but not code", () => {
    document.body.innerHTML =
      '<div title="LiteLLM tip">Welcome to LiteLLM <a id="x" href="https://github.com/BerriAI/litellm">gh</a><a id="i" href="/ui">in</a><code>LiteLLM</code></div>';
    sanitize(document.body, origin);
    expect(document.body.textContent).toContain("Welcome to Comptech AI Gateway");
    expect(document.querySelector("code")!.textContent).toBe("LiteLLM");
    expect(document.querySelector("div")!.getAttribute("title")).toBe("Comptech AI Gateway tip");
    expect((document.getElementById("x") as HTMLElement).style.display).toBe("none");
    expect((document.getElementById("i") as HTMLElement).style.display).toBe("");
  });
});
