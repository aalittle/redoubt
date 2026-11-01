# ADR 0004: Household auth stand-in

Status: accepted, Oct 29, 2026 (written up Nov 1)

## Decision

No real authentication. The CLI takes `--as <member>`. The web UI has a profile switcher that sets a signed session cookie (HMAC, same key as capability tokens). Everything after "who is this?" (roles, capability tokens, memory scoping, approvals) is real.

## Why

- Real auth on a laptop-local app protects against nobody: anyone with a shell on the Mac is out of scope (threat model 3) and can read the database directly.
- The adversary that is in scope is **a viewer trying to act as an owner through the agent**. That is stopped by capability tokens and approval rules, not by passwords.

## One adversary this misses without extra work

The reasoning above forgets that **any website you visit can send requests to localhost** from your browser. With DNS rebinding, it can even read the responses. So the web surface needs, from the first day it exists: a Host header allowlist, binding to 127.0.0.1, an Origin check and CSRF token on every state-changing request (including the profile switch), plain-text rendering of model output, and a strict Content Security Policy. Details in technical-design §7a. This adversary is added to the threat model.

## Consequences

- The README and the UI disclosure must say "profile switcher, not login" plainly, so nobody mistakes it for an auth demo. Metric 5 is worded "0 viewer writes **through the agent**", because a viewer can always switch profile.
- The viewer test suite attacks through the agent (prompting it to recategorize, to approve, to read the owner's memory), not through the switcher.
- If a chat connector surface is added later, it brings real identity from that platform and maps it to a membership.
