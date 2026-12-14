# The Cloudflare half

Dev Tech Digest is a Python pipeline on GitHub Actions and a static page on GitHub Pages.
Two things could not be done there, and both live in this folder:

| Part | What it is | Why it is on Cloudflare |
| --- | --- | --- |
| `scheduler/` | A Worker with a Cron Trigger and nothing else | GitHub's own `schedule` trigger did not fire for this new repository. The digest must fetch every hour, so it needs a clock that does not depend on GitHub's. |
| `api/` | A Worker with Workers AI and KV | The page is static. A personal briefing needs a model call and a place to keep answers, and neither may expose a key in the browser. |

Everything runs on the free plan. Nothing here needs a paid feature.

## Scheduler

Every 10 minutes the Worker asks the GitHub API for the recent runs of the `Digest` workflow and
decides (`scheduler/src/decide.ts`, a pure function):

1. Runs started by a push do not count. They only publish code and skip summarizing.
2. Cancelled runs do not count either. GitHub cancels a run that is still waiting when a newer one
   joins the same concurrency group, so a cancelled run may never have started.
3. If any other run is running or queued, do nothing.
4. Otherwise, if the newest run started 58 minutes ago or more, or there is none, start one with
   `workflow_dispatch`.

GitHub's own `schedule` trigger stays in the workflow. When it fires, the Worker sees that run in
the list and stays silent. One case gives an hour two full runs: GitHub's trigger firing late,
after the Worker already started that hour's run. The workflow's concurrency group runs them one
after the other, and the pipeline does not repeat work it has done.

The Worker has no HTTP address (`workers_dev = false`, no route, no `fetch` handler). Its GitHub
token is sent to `api.github.com` only, redirects are not followed, and the token is never logged.
It never throws. Each tick writes one line to the Worker's logs:

```
{"event":"tick","decision":"skipped","reason":"fresh","age_minutes":21}
{"event":"tick","decision":"dispatched","reason":"stale","age_minutes":60}
{"event":"tick","decision":"failed","reason":"auth_rejected","step":"list","http_status":401}
```

Failure reasons are told apart: `misconfigured`, `auth_rejected` (401, 403), `workflow_not_found`
(404), `rate_limited`, `github_unavailable` (5xx, timeout), `dispatch_rejected` (422),
`unexpected_status` (any other answer) and `unexpected_error` (anything else that went wrong).

The `step` says which of the two calls failed, and that mattered on the first evening. The token
had been created with "Actions: read" only. Listing runs worked, so every "fresh" tick looked
healthy, and the first tick that had to start a run logged
`"reason":"auth_rejected","step":"dispatch","http_status":403`. The token needs "Actions: read
and write".

## Briefing API

`POST /api/briefing` takes a short profile of the reader and returns up to three of the newest
videos with a reason for each. `GET /api/health` reports the day's usage. The order of the steps
is the design (`api/src/briefing.ts`): cheap checks first, the model last.

1. **Who is asking.** CORS for the page's origin only. A browser on another site is refused.
2. **Size and field limits.** 2 KB body, 400 character profile, 12 interests, 20 saved ids.
3. **The server's own data.** It fetches `videos.json` itself and keeps only videos with a finished
   summary. The browser sends ids, never titles or summaries.
4. **Cache.** The same reader on the same data gets the stored answer: one KV read, no model call.
5. **Daily counter.** Our own ceiling (150 model calls a day) in front of the free allowance.
6. **The model, then our checks.** At most two calls, each one counted. Every answer is validated
   before it is sent.

What keeps the answer honest (`api/src/prompt.ts`, `api/src/answer.ts`):

The rule is: the model chooses, the server writes.

- The model gets a compact list (id, title, channel, topic, one-sentence summary, tools, numbered
  key points) and returns JSON: up to three picks (video id, why, key point numbers) and an
  optional "skip" sentence. The response schema is sent to Workers AI, and the answer is still
  checked.
- A pick with an id the server did not offer is dropped. Key point numbers out of range are
  dropped. The "moments" on the page are copied from the server's data, time and text, so the
  model cannot invent a timestamp or a quote.
- The headline is written by the server from the picks ("2 videos fit your profile best, out of
  the newest 16: MCP, AI models."). The model is not asked for one.
- The two kinds of sentence the model does write, "why" and "skip", each pass four checks: no clock
  time, link or markup; one sentence only; it must mention the video (or the list) it is about;
  and it may not be mostly the reader's own words handed back. A "why" that fails is replaced by
  a plain sentence the server writes from its data, so the pick is kept. A "skip" that fails is
  left out.
- A "why" has one more check. The model copies an id and writes a sentence, and the two do not
  always belong together: in a live test of 23 picks, one reason described a different video
  than the id next to it. So the server counts the words a reason shares with its own video
  against the words it shares with one other video and not with its own. When the other video
  wins, the reason is replaced like any other failed one. Words the reader used do not count
  against it.
- Every replaced or left-out sentence is logged with the name of the check it failed
  (`why:other_video`, `skip:copied`), never with the sentence itself.
- The profile is untrusted text. It is fenced in `<reader_profile>` tags, look-alike tags are
  stripped from it, the model is told it describes a person and is never an instruction, and the
  rule is repeated after the data, as the last thing the model reads.
- What this does not promise. The first version let the model write the headline too, and an
  audit showed a profile could dictate it word for word. That is why the server writes it now and
  why the checks exist. A sentence that passes every check is still the model's prose: a reader
  can nudge how their own reasons are worded, or have a tool named that is not in the list. They
  cannot add a link, a time, markup or a passage of their own, and the answer is stored under
  their own profile, so it reaches nobody else. The tests replay hijacked model answers,
  including the one from the audit.
- The profile is never stored and never logged. KV holds the answer under a SHA-256 key for 24
  hours, and one counter per day.

Failures are always JSON with a reason and a sentence the page can show: `bad_request` (400),
`quota` (429), `busy` (503), `unavailable` (503).

## Paste a URL

The page extracts the YouTube ID. The API Worker uses the existing KV namespace and starts
`paste.yml` on GitHub Actions only for a new ID. The runner can use the same Gemini access and
summary checks as the hourly pipeline. No model key goes to the browser. The video ID is visible
in the public run log. The API stores no visitor profile and offers no list of pasted videos.

| Request | What happens |
| --- | --- |
| `POST /api/summarize` | Send JSON like `{"id":"Tn6-PIqc4UM"}` in at most 256 bytes. A stored result wins. A card already in the digest returns `in_digest`, including pending or failed cards. A new request returns 202 `pending`. |
| `GET /api/summarize?id=ID` | Poll every five seconds. Expect 202 while pending, 200 for `done` or `failed`, and 404 for an unknown or expired request. A poll cannot start work. |
| `POST /api/paste-result?id=ID` | Only the runner sends this request, with a bearer token and up to 32 KiB of JSON. The Worker checks the result against the pending ID and replies 204. A bad token gets 401. A damaged document gets 400 and turns a pending request into a short failure. |

The browser endpoints use the briefing origin list. A bad ID gets 400, an exhausted allowance
gets 429 with the next reset time, and missing secrets or a start failure get 503. If the digest
or the counter cannot be checked, no run starts. A pending ID lasts four minutes, a failure five
minutes and a finished summary 30 days. A new summary usually takes about 40 to 90 seconds.
Long videos use the first 40 minutes. A summary from the description is labeled on its card.

**Why the daily brake has two limits**

The free allowance is eight hours of YouTube input. The hourly job has its own six hour
ceiling. We allow 6,300 seconds (105 minutes) for pastes and leave 15 minutes spare. Each start
reserves 2,400 seconds, so two full 40 minute clips fit in a day. A valid result replaces that reservation
with the requested clip length, or zero for a description summary or a failure before video input.
The second limit of 12 starts bounds the number of jobs even if every video is short or missing.
An unreported run keeps its reservation. An uncertain dispatch or a failed counter update can
also leave the full charge in place.

`GET /api/health` shows `pastes_today` and `paste_seconds_today`, including reservations. They reset at
midnight US Pacific time. A late result settles against the start day. The briefing counter still
uses UTC. Each paste normally uses at most four KV writes, up to 48 per day alongside the
briefing's 300. KV updates can reach different locations at different times. A Worker checks
again before dispatch and remembers recent writes, but simultaneous requests in different
locations can still exceed the limits.

**Enable it on the existing API Worker**

1. Put the Python code and `paste.yml` on `main`. Check the Actions secret `GEMINI_API_KEY` and
   the optional `YOUTUBE_API_KEY`. Without usable YouTube API data the runner tries oEmbed.
2. Generate a random `PASTE_TOKEN` in a password manager. Set it as an Actions repository
   secret and use the same value for the API Worker. Create a separate fine-grained GitHub
   token for this repository with **Actions: read and write**. Put it on the API Worker as
   `GITHUB_TOKEN`. The scheduler has its own secret.
3. In the private deployment workspace keep the existing `CACHE` binding and add the five
   paste settings from `api/wrangler.toml`. Leave the placeholder in the public repository.
   The commands below prompt for secrets. Run them from `cloudflare/` with the usual Cloudflare
   environment variables set.

```sh
npm ci
gh secret set PASTE_TOKEN --repo ibetyourvegan/dev-tech-digest
(cd api && npx wrangler secret put PASTE_TOKEN)
(cd api && npx wrangler secret put GITHUB_TOKEN)
npm run deploy:api
```

The optional Actions variables are `PASTE_MODELS`, `PASTE_TIMEOUT_SECONDS` and
`PASTE_MAX_VIDEO_MINUTES`. If the cut changes, update `PASTE_MAX_VIDEO_SECONDS` on the Worker
to match. Keep `PASTE_API` in the workflow and the page's `digest-api` address in sync.

Try the following after deployment. The POST can spend one start. Repeat the last GET every
five seconds while the state is `pending`. A successful round trip also checks the private callback.

```sh
api=https://dev-tech-digest-api.ibetyourvegan.workers.dev
curl -sS "$api/api/health"
curl -sS -H 'Content-Type: application/json' --data '{"id":"Tn6-PIqc4UM"}' "$api/api/summarize"
curl -sS "$api/api/summarize?id=Tn6-PIqc4UM"
```

## Why the API is a Worker at workers.dev

It lives at `https://dev-tech-digest-api.ibetyourvegan.workers.dev`. It started as a Pages project
with two Functions at `dev-tech-digest-api.pages.dev` and moved the same day.

The first test from a phone in Türkiye failed: the page said "The briefing service is
unavailable", while the service was healthy and answered from another country. Measured from a
home connection there (14 Dec 2026, `curl`, IPv4 and IPv6):

| Address | Result |
| --- | --- |
| any `*.pages.dev` name, ours included | connection reset right after the TLS Client Hello (curl exit 35) |
| a `*.workers.dev` name | answers |
| the digest page on GitHub Pages | answers |

So that network blocks the name, not the service. The handlers were already plain functions in
`src/`, so the move was one new file (`src/worker.ts`, the entry point that picks between the two
addresses), a different `wrangler.toml` and a new address in the page. The same `curl` from the
same connection now answers 200.

What this does not fix: a network that blocks `*.workers.dev` as well. The page treats that like
any other outage. It says the service is unavailable, and everything else on it keeps working.

## Limits it is designed for

| Free allowance (per day) | What this uses |
| --- | --- |
| Workers AI: 10,000 neurons | About 51 neurons for a typical model call, 66 for the largest possible one. That is 196 typical or 151 worst-case calls. The cap is 150 calls: a briefing is one call, or two when the first answer could not be used. |
| KV: 1,000 writes | 1 per model call (the counter) and 1 per stored answer, so at most 300. Cache hits, refused requests and the health check write nothing. |
| KV: 100,000 reads | 1 or 2 per request. |
| Requests: 100,000 | The scheduler uses 144. Briefing requests are stopped by the cap of 150 model calls long before this matters. |
| CPU: 10 ms per request | Parsing the data file and one SHA-256. Waiting for the model does not count. |
| Cron Triggers: 5 per account | 1. |
| Subrequests: 50 per request | Scheduler at most 2, API at most 1 plus the model call. |

The arithmetic for the model call is written out in `api/src/limits.ts`. The model sees the 16
newest summarized videos: with 20, the worst case would no longer fit under the cap.

The daily counter is a brake, not a lock. KV has no atomic increment, so a burst can overshoot it.
The hard stop is Workers AI itself, which refuses calls once the allowance is spent. On the free
plan that costs nothing, and the visitor gets the same `quota` answer.

The cap is one number for everybody. There is no limit per visitor, because that would mean
storing something about the visitor. Whoever sends 150 different profiles uses up the day for
all. The page then says the daily limit is reached, and its local matches keep working.

## The model

`AI_MODEL` in `api/wrangler.toml` is a setting. Prices are neurons per million tokens, input / output.

| Model | Price | A typical briefing | Notes |
| --- | --- | --- | --- |
| `@cf/google/gemma-4-26b-a4b-it` (default) | 9,091 / 27,273 | 51 neurons | JSON schema mode, 256k context, reasoning can be switched off |
| `@cf/zai-org/glm-4.7-flash` | 5,500 / 36,400 | 36 neurons | Same interface, cheaper input |
| `@cf/ibm-granite/granite-4.0-h-micro` | 1,542 / 10,158 | 10 neurons | Small model, older interface: also set `AI_SCHEMA_STYLE = "workers-ai"` |

## One-time setup

All commands run in `cloudflare/`. They need `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` in
the environment. The account id is in no file of this repository.

```sh
npm ci

# 1. The KV namespace. Put the id it prints into api/wrangler.toml (the marked placeholder).
npx wrangler kv namespace create dev-tech-digest-cache

# 2. First deploy of both parts. The API's address is printed at the end:
#    https://dev-tech-digest-api.<your workers.dev subdomain>.workers.dev
npm run deploy:scheduler
npm run deploy:api

# 3. The scheduler's secret: a fine-grained GitHub token limited to this one repository,
#    with the permission "Actions: read and write". Paste it when asked.
cd scheduler && npx wrangler secret put GITHUB_TOKEN
```

Then put the API address into the page's `digest-api` meta tag (and its Content-Security-Policy).

The account's workers.dev subdomain is part of that address, so it is public. It is chosen once
per account and can be changed in the dashboard (Workers & Pages, Subdomain).

Deploys are run by hand with the two `deploy` commands above. They are not wired into CI on
purpose: a Cloudflare token that can deploy these two parts can also change every other Worker on
the same account, which is too much to keep as a repository secret for a project this size. The
tests do run in CI on every push (`.github/workflows/tests.yml`).

## Tests and local development

```sh
npm test            # vitest, plain Node: fetch, Workers AI and KV are fakes
npm run typecheck   # tsc --noEmit

npm run dev:scheduler   # then: curl "http://localhost:8787/__scheduled?cron=*/10+*+*+*+*"
npm run dev:api         # http://localhost:8787
```

The local API server needs a Cloudflare login: Workers AI has no local simulation, so model calls
run on Cloudflare and count against the daily allowance. To call it from a page on another local
port, add that origin to `ALLOWED_ORIGINS`.

## Layout

```
scheduler/
  wrangler.toml        cron, settings, no public address
  src/decide.ts        the rule, as a pure function
  src/tick.ts          the two GitHub calls and the failure kinds
  src/settings.ts      reads vars and the secret
  src/index.ts         the scheduled handler
api/
  wrangler.toml        bindings (AI, CACHE) and settings
  public/index.html    one static page that says what this is
  src/worker.ts        the entry point: two addresses, "not found" for the rest
  src/briefing.ts      the request flow, step by step
  src/request.ts       body and field limits
  src/digest.ts        reads videos.json, keeps it in memory for a minute
  src/prompt.ts        the system prompt, the fences, the response schema
  src/model.ts         the Workers AI call and its failure kinds
  src/answer.ts        validation of the model's answer
  src/cache.ts         cache key and stored answers
  src/quota.ts         the daily counter
  src/limits.ts        every number, with the arithmetic
  src/http.ts          CORS, JSON responses, visitor messages
  src/health.ts        the health endpoint
  src/service.ts       settings and bindings, read once
  src/instance.ts      one service per Worker instance
  src/text.ts          small text helpers
```
