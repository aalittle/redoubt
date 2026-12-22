# ADR 0015: The web server has one guard, and packs offer screens as data

Status: proposed (#80)

## Context

Design section 7a lists what must stop a website from driving the harness through the person's own browser: a Host allowlist, an Origin check, a CSRF token, binding to 127.0.0.1, plain-text rendering, and a Content Security Policy. It leaves open where those checks live, how a statically exported Next.js page runs under a strict policy, and how the harness can show category suggestions when it may not know what a category is (rule 1).

## Decision

1. **One guard, outside everything.** `api/guard.py` is a plain ASGI class around the whole app, and `create_app` returns the guard, so there is no unguarded app to serve by mistake. A new endpoint is covered without anyone remembering to. A test walks the real routes to check.
2. **An exact Host with the port.** Starlette's `TrustedHostMiddleware`, which section 7a named, ignores the port, so the guard compares the whole header.
3. **Framing is forbidden**, by `frame-ancestors 'none'` and `X-Frame-Options`. Section 7a missed this. A page that frames ours could trick a person into clicking Approve, and that click would carry a valid Origin and token.
4. **No `unsafe-inline`.** Next.js puts small scripts inside the page. The server hashes them at startup and names each hash in the policy. The built files are read into memory at startup and served from a fixed table, so no URL can reach the disk.
5. **The cookie holds a member id, never a role.** It is signed with its own derived key. The role comes from the database on every request. A CSRF token is an HMAC of the cookie, so switching profile ends the old token.
6. **Packs offer data, not markup.** A pack may supply a `PackSurface`: a review queue, simple forms, and a file importer (`src/redoubt/surface.py`). A form can only produce a draft proposal. The harness draws them all the same way.
7. **Node comes from the Python environment.** `pyright[nodejs]` already brings a pinned Node and npm, so building the page needs no separate install.

## Consequences

- Another program running on this Mac can do everything the browser can. It can also read the database password from `.env`, so this adds nothing for it (ADR 0004).
- The CLI does not record who asked a question (#76). In the browser, an owner sees CLI runs and a viewer does not.
- Refused requests and profile switches go in one trace per server start, whose id is printed at startup. Refusals are kept up to 200 for each reason, so a hostile page can't fill the disk, and one kind of junk can't hide another. A page can still use up its own reason. Requests that failed because of the database go there too, up to 20 a day for each endpoint and reason (#95).
- Browsers share cookies between all ports on localhost. The server reads only its own cookie, ignores the rest however odd, and skips any under its name that it did not sign.
- The first import creates the household, so until then the import endpoint works without a chosen member. The importer checks again under its lock, so two at once can't both count as the first.
- One pack may offer screens. A second would need a way to choose between them.
