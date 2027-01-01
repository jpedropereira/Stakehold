# agent: Pedro's tools, loop policy and reach

PD-4 decided what's here: which tools Pedro has and why they follow the user's questions, the
preloaded holdings, result shaping and size caps, untrusted fields, the loop's budgets, the
pre-tool guard, and what the running process can reach. It was split out of
[`architecture.md`](architecture.md) to keep that file under the repo's 64 KB limit
(`.claude/rules/context-management.md`). That document's "Internal layering" says how
`AgentRunner` implements the loop policy and the guard. Section names cited elsewhere as
"`architecture.md`, ..." for these sections now live here.

## Tools (v1)

**Status: built.** Slice 1 (PD-14): `get_holdings`, `get_performance`, `get_risk` (ex-post).
Slice 2 (PD-31): ex-ante in `get_risk`, `get_concentration`, `get_backtest`. All in
`src/agent/tools/`.

### Few tools, one per question the user asks

Pedro's tools follow the questions a user asks about a portfolio, not `portfolio`'s routes. One
tool can call several routes and return their results as sections of one result.

Overlapping tools are the main cause of wrong tool choice, more than the number of tools. Two
pairs of routes answer the same question in different ways: the value series and the TWR both
answer "how has it done?", and ex-post and ex-ante risk both answer "how risky is it?". As separate
tools, Pedro would first have to know how money-weighted and time-weighted returns differ to pick
one. So each pair is one tool. Tools that answer different questions stay separate.

Rejected alternatives:

- *One tool per route* (seven tools). This is the most precise, but it keeps both overlapping
  pairs. Each tool also needs its own eval cases (`.claude/rules/evals-required.md`).
- *One router tool with a `view` argument* (`get_portfolio_data(view=...)`). This doesn't remove
  the choice. It moves the choice from the tool's name into an enum and makes things worse in three
  ways:
  - some arguments are valid only for some views, which models fill less reliably and the guard
    can't reject cleanly;
  - one description has to explain every view;
  - the allowlist, budgets and graders can no longer name a capability, only "the tool with this
    argument".

The cost of merging is that a merged tool always makes every call it covers, even when Pedro needs
only one section. Traces will show whether that matters. If it does, the fix is a `sections`
argument, not a split.

### The tools

| Tool | Answers | `portfolio` calls | Arguments | Slice |
|---|---|---|---|---|
| `get_holdings` (preloaded, not offered to the model) | what do I own? | `GET /holdings` | none | 1 |
| `get_performance` | how has it done? | `GET /returns/portfolio`, `GET /returns/portfolio/twr` | optional `start`, `end` | 1 |
| `get_risk` | how risky is it? | `GET /risk/ex-post`, and `GET /holdings/mix` then `POST /risk/ex-ante` | optional `window` (ex-ante only) | 1 (ex-post), 2 (ex-ante) |
| `get_concentration` | what am I really exposed to? | `GET /holdings/mix` then `POST /risk/look-through` | none | 2 |
| `get_backtest` | how would this mix have done? | `POST /labs/backtest` for the page's mix, else `GET /holdings/mix` first | none | 2 |

The mix-based routes are POSTs because the mix is a structured body. They store nothing, and
`portfolio` serves them to a delegated token as reads (its `delegated_read_router`). An empty
holdings mix (nothing priced) isn't sent, since the routes refuse an empty one: the result says
`measured: false` with the code `no_priced_holdings`. A mix `portfolio` could measure none of is
`measured: false` with `nothing_measurable`. Both are results, not failures.

No argument names a user, an account owner or a token (`.claude/rules/tools.md`). `get_holdings`
has no account filter, since `GET /holdings` has none: it returns every account, and each holding
shows how it splits across accounts.

### Holdings are preloaded, not chosen

The model never calls `get_holdings`. The runner calls it at the start of every turn, before the
first model call, and the context assembler puts its result with the user's message when it
changed (see [`architecture.md`](architecture.md), "Context assembly"). The model is offered only the other tools.

Why:

- **Almost every portfolio question needs the holdings.** "How risky is it?", "what should I look
  at?" and "why did it drop?" all start from what's held. As a tool, most turns would spend their
  first model call only on asking for them: a round trip, its latency and its tokens, every time.
- **Pedro can't skip it.** A model that answers without calling the tool falls back on memory or
  guesses, which the persona forbids.
- **One less choice for the model,** for the same reason the tools follow questions.

The cost is input tokens on turns that don't need holdings: concept questions ("what is a Sharpe
ratio?"), follow-ups on a figure already in the conversation, small talk and refusals. Two things
keep it small:

- It's sent again only when it changed. The holdings change about once a trading day (new prices)
  or when the user records a transaction. A turn whose holdings match the newest copy in the
  history sends none, and that copy is part of the history the provider's prompt cache holds,
  billed at a fraction of normal input.
- So a long conversation carries one copy per change, not one per turn (see
  [`architecture.md`](architecture.md), "A changed preload").

It also means the portfolio goes to the provider on every turn under `cloud_allowed`, needed or
not. The user has consented to that, so the extra exposure is small, but it is a step away from
sending only what's needed.

**It's still a tool result.** `get_holdings` stays a registered read tool, and the runner runs it
through the same path a model's call takes: the guard, the span, the size cap and the list of
untrusted fields. The assembler labels the block as `get_holdings`' result. Pedro's prompt
("every figure about the user's portfolio must come from a tool result") and the numeric-grounding
grader then cover the holdings with no special case. A persona declares preloaded tools in its
`AgentSpec`, next to the tools it offers.

**If it fails,** the turn still runs. The block says the holdings couldn't be loaded, and Pedro
says so, as for any failed tool.

Rejected: *keeping `get_holdings` as a tool the model may also call.* It would overlap the preload,
the kind of overlap the tools are built to avoid.

**Why two slices.** Slice 1 used only user-scoped `GET` routes. The mix-based routes (ex-ante,
look-through, backtest) take a ticker-to-weight mix and no `user_id`, and then only `web` built
the user's mix. Slice 1 needed no new `portfolio` route, so it could be built end to end first.
With the preloaded holdings, it answered most of what the persona covers: what's held, how it has
done and how volatile it has been. Slice 2 waited on `portfolio` serving the holdings mix
(`GET /holdings/mix`, PD-30; see [`architecture.md`](architecture.md), "Cross-service work").

**Where a mix comes from.** It never comes from tool arguments.

- *The holdings mix* comes from `portfolio`'s holdings-mix route (`GET /holdings/mix`). Keeping the weighting
  rule in one place means the chat and the page can't disagree about the mix. A copy in `agent`
  would drift from `web`'s, and a mix the model wrote itself could get the weights wrong.
- *The page's mix* is used by `get_backtest` when the user is on `/labs` with a mix in the URL. It
  comes from page context, which is schema-validated (tickers, positive weights, at most 50 assets).
  A tampered mix only changes a calculation over market data. It holds no user data and reaches no
  other user. `web` sends the mix Labs backtests, so the answer is about what the page shows:
  the edit when it passes Labs' checks; otherwise the mix the table kept showing; otherwise an
  empty mix, when Labs shows no backtest (every row cleared, or an edit with errors and no
  earlier mix). On the default view there's no mix, and `get_backtest` reads the holdings mix,
  which is the same one the page shows. `web` checks the edit's tickers against the tracked list,
  as Labs does, and the schema takes every symbol `data-store` can track (`^GSPC`, `EURUSD=X`).
  If the list can't be loaded, any ticker passes on both, and `portfolio` reports an untracked
  one as `not_tracked`. `get_risk` and
  `get_concentration` always use the holdings mix: the risk pages send no mix.

**Arguments.** These are validated against each tool's pydantic model, with `extra="forbid"`:

- `start` and `end` are dates, with `end` not before `start` and neither in the future. The
  future starts after today in the timezone furthest ahead of UTC (UTC+14), so a user ahead of
  UTC can ask for their own today just after their midnight. "Now" comes from a clock the tool is
  built with, the real UTC clock unless a driver passes one (`portfolio_read_tools(now=...)`).
  The eval harness fixes it per case, so a case can say what today is; the check stays in the
  input model, so the guard still refuses a future date as invalid arguments;
- `window` is `portfolio`'s standard-window enum (1Y, 3Y, 5Y, 10Y, Max), 3Y by default as on the
  page. It sets ex-ante's window only: ex-post always returns every standard window.

`get_risk` uses `portfolio`'s default benchmark in v1. A benchmark argument would let the model
send any ticker for no gain Pedro needs yet.

### Result shaping and size caps

Each tool returns only what Pedro needs to describe a figure, not the page's full payload. Figures
keep the precision and period `portfolio` returned them with, since the persona gives figures "as
the tool returned them" (`persona.md`). The numeric-grounding grader also matches against these
values.

**Percentages, not fractions (PD-41).** `portfolio` sends weights, shares, coverage, returns and
risk figures as fractions (0.6748). The tools send them in percent (`"67.48"`), through
`shaping.percent`, and every result's `units` note says which fields are in percent and which are
plain ratios (Sharpe, Sortino, Calmar, beta, the correlations, the information and diversification
ratios, the Herfindahl index, effective N, the TWR growth factor). Why in the tools and not only
in the prompt:

- Converting is arithmetic, and the model got it wrong: on Haiku it gave a name sent as 0.0024
  as "about 2.4%". A wrong figure is worse than an awkward one, and a tool can't misplace a decimal
  point.
- Fractions also leaked into answers as they were ("TECHA, 0.6748 of market value", "volatility:
  0.3127"), next to percentages from the same reply. With no fraction in the result, there's none
  to quote, and the grounding grader now fails one, since no source holds it.
- The old note's key, `returns_and_risk`, didn't cover weights, `pcr`, coverage or bucket weights,
  which were fractions too.

The conversion moves the decimal point and doesn't round: a Decimal keeps its digits (`0.0500` is
`"5.00"`), and a float goes through its shortest repr, so `0.0123456789` gives `1.23456789`, not
float multiplication's `1.2345678900000001`. A percent figure's `standard_error` is scaled with
it. `ToolResult.data`, the structured copy for graders, keeps `portfolio`'s fractions. Which
field is which is listed per tool (`risk._PERCENT_FIGURES`, `holdings._PERCENT`), so a field
`portfolio` adds later arrives as sent until it's classified.

- `get_holdings`: holdings ordered by market value (unpriced ones last), up to 50, plus the
  totals. The count of any left out is stated. Each holding is compact, so that 50 fit under the
  cap with room for long labels: about 270 bytes, against 420 with every field `portfolio` sends,
  plus about 67 for its label's provenance. Fifty realistic holdings come to about 17.8 KB
  labelled. Fields another one implies are left out (`priced`: a null
  market value; `mixed_currency`: a null native currency; `unrealized_return_pct`), a holding's
  `price_date` is given only when it isn't the totals' (so as null on an unpriced holding, which
  would otherwise read as priced on the totals' date), and a holding in one account carries that
  account's label rather than an `accounts` list.
- `get_performance`: the value series reduced to month-end points plus the first and last, up to
  60 points; the TWR summary with its reduced points, gap count and excluded holdings. Both are
  sent as columns and rows rather than one object per point, which halves their size. `start`
  and `end` crop the value series only: `GET /returns/portfolio/twr` takes no dates, so the TWR
  covers the whole history, and the result says so. Cropping or rebasing it in `agent` would be
  computing a return, which `agent` never does. Past 60 points, the oldest are dropped. If either
  call fails, the tool fails: half the answer would read as the whole one.
- `get_risk`: two sections. `ex_post` has each standard window's figures with their `reason`,
  `flags` and observation counts. `ex_ante` has the window measured, the mix's volatility,
  diversification ratio and effective N, its constant-weight figures, and a per-holding table
  (weight, volatility, mcr, pcr, correlation with the portfolio) as columns and rows, heaviest
  first. The rolling series, regime view, correlation matrix and FX split are left out, since
  they're charts. Past the cap, the lightest holdings' rows go. The two sections are read
  concurrently and stand alone, unlike `get_performance`'s two calls: a section whose calls fail
  carries the failure's `error` code and `message` in place of its figures, and the other is
  kept, so Pedro answers from what loaded and says what didn't (the prompt's "A tool fails").
  The section names what failed, so the answer can't read as the whole one. If both fail, the
  tool fails. A stalled section fails too, with the code `timeout`: each has its own 15 s
  deadline. Without one, a stalled request (up to 25 s, `AGENT_HTTP_TIMEOUT_SECONDS`) would run
  into the runner's 20 s tool timeout, which cancels the whole tool, so the section that had
  loaded would be lost. The deadline is fixed, not read from the run, so the tool protocol stays
  as it is. A turn already short of its wall-clock budget can still cancel the whole tool. An error other than `PortfolioError` is re-raised as itself, not as the task
  group's `ExceptionGroup`, so the runner's `tool_error` log names it.
- `get_concentration`: the denominator, each holding sorted by whether it's in it, coverage,
  the 10 heaviest buckets per dimension plus an "other" total (count and summed weight), the 25
  heaviest names, and the concentration figures.
  - *The denominator.* Every weight is a share of the market value of the holdings the
    look-through included, rescaled to 100% over them. A holding can be outside the figures in
    three ways, and an answer has to be able to say which. So `holdings` lists them apart
    rather than as one list of statuses:
    - `left_out_of_mix`: never sent (no price, a non-positive value, past the 50-asset cap);
    - `left_out_by_look_through`: sent, but left out (not tracked, or its lookup failed), with
      the others rescaled without it;
    - `included_unmapped`: in the denominator, but not broken down. It's one `unmapped:` bucket
      in every dimension except trading currency, and not among the names. Trading currency is
      the holding's own listing currency, which `portfolio` knows without a holdings file, so
      it counts there (as `unknown` if it isn't known).
    The `denominator` sentence is fixed text, so the model reads the rule rather than inferring
    it from the coverage keys.
  - *Names.* Each name's `sources` are the held tickers it comes through: the stock itself when
    held directly, and each fund holding it. `portfolio` doesn't split the weight between them,
    so the description says no split is given, and Pedro can't invent one.
  - *Snapshot dates* are sent as `scraped_on`. data-store stores the day it downloaded the
    holdings file as the snapshot's date, not the fund's own as-of date (data-store's
    `docs/schema.md`), so calling it an as-of date would claim more than is known. `fund_key` is
    dropped: it names a config entry, which Pedro has no use for.
  - Dimensions are a list with a `key`, not a mapping, so one untrusted path reaches every
    dimension's labels: a path can't range over a mapping's keys. A bucket's `kind` is stated
    only when it isn't a provider's own label (`known`), which is nearly every bucket.
  - Past the cap, the lightest names go. Fifty assets with realistic labels came to about
    18.4 KB labelled. Splitting `holdings` made the result no larger: in a 50-fund worst case it
    keeps 23 of the 25 names, against 20 before, because an included holding no longer repeats
    its status.
- `get_backtest`: the period-return table for the mix and each asset as columns and rows, each
  period's dates and what doesn't cover it, and every asset's status. The growth series and the
  risk table are left out. The request asks for the shortest period (`1M`): every period's
  return comes back whatever `period` asks, and it only sizes the growth series, which is
  dropped. On `/labs` the rebalancing is the page's (`?rebalance=`), whichever mix Labs shows,
  as the page applies it to both; elsewhere, none. An empty page mix isn't sent: the result
  says `measured: false` with the code `empty_page_mix`, since Labs shows no backtest either.
  Past the cap, asset rows go from the end; the mix row stays.

**Hard cap: 20 KB of serialized result per tool call,** measured with its untrusted fields
labelled, since that's what the model is shown. It's a backstop behind the shaping. It was 16 KB
measured raw. Measuring labelled put 50 holdings at about 17.8 KB, so the cap rather than the limit
of 50 would have decided how many a user sees; 20 KB keeps the limit deciding, with headroom for
longer labels, at about 1k more tokens for a worst-case result.
Past it, rows are dropped from the end, and the result says so (`truncated`, with what was dropped).
Pedro then can't present a partial list as complete.

### Untrusted fields

Some result fields come from outside the app: broker imports, users' labels, providers'
metadata. Each `ToolResult` lists their paths, so the context assembler can wrap each value with
its provenance (`.claude/rules/prompt-injection.md`, and [`architecture.md`](architecture.md),
"Context assembly").

A path is keys joined by dots, where `[]` after a key means each element of that list:
`account_label`, `holdings[].account_label`, `excluded[].reason`, `tags[]`. `ToolResult` refuses a
malformed path when it's built, since a typo would otherwise label nothing. A path that reaches
nothing in a given result (an empty list, a missing key, a null) is fine. A path that meets a value
of another shape (a mapping where it expects a list, a string where it expects an object) labels
that whole value instead.

| Tool | Untrusted fields |
|---|---|
| `get_holdings` | `holdings[].account_label`, `holdings[].accounts[].account_label` (typed by the user) |
| `get_performance` | none |
| `get_risk` | none |
| `get_concentration` | `names.top[].issuer`, `names.top[].location`, `dimensions[].buckets[].label` (from the providers' holdings files), each also held to the per-field allowlist |
| `get_backtest` | none |

Tickers are app-validated identifiers, not free text. Figures are numbers. Neither is listed.

**Codes, not text, for what `portfolio` writes from a fixed set** (PD-12, PD-14, PD-31). `excluded[]`
used to be listed here by its `reason`. That text is `portfolio`'s own wording of `status`, one
of `not_tracked`, `no_history`, `no_fx_rate` or `failed`. The tools send `excluded[].code`, from
`agent`'s closed `ExclusionCode` enum (`tools/shaping.py`), and drop `reason`. A status outside
the set becomes `other` instead of passing through. The tool descriptions say what each code
means. A code carries no text, so it carries no instruction and needs no label. Figure `reason`s
and the benchmark's are `portfolio`'s own wording with dates in it, not a fixed set, and stay
text; nothing outside the app writes them. PD-31 applied the same rule to every fixed set its
routes add (`tools/shaping.py`): an asset's status in a mix (`AssetStatusCode`), why the holdings
mix left a holding out (`MixExclusionCode`), look-through's asset and bucket kinds, and its
`note`, a fixed sentence `portfolio` writes, sent as a `LookThroughNoteCode`. A concentration's
`reason` (why it has no Herfindahl index) is a fixed sentence too, sent as a
`ConcentrationReasonCode`. So `get_backtest`'s `statuses[].reason`, once planned as untrusted, is
dropped, and neither `note` nor `reason` needs a label.

**Provider text is held to an allowlist as well as labelled** (PD-31). Issuer names, locations
and bucket labels come from outside the app. Each passes `allowlisted()` first, which turns a value
outside the character set or over 80 characters into a fixed marker, and is then labelled like any
other untrusted field. Why both, and the data the character set was checked on: see
[`architecture.md`](architecture.md), "Imitation".

**Deferred:**

- *what-if and ranking.* Choosing a candidate to add is close to a trade suggestion, which the
  persona doesn't make. Ranking scores every tracked ticker and is the costliest call `portfolio`
  has. Revisit with stage 2's proposals.
- *transactions and accounts.* Imported descriptions are the freest text in the system, so the
  largest injection surface. Holdings already carry the account labels.

## Loop policy

These are defaults in the persona's model policy (`AgentSpec`), config rather than code. Confidence
is medium: they're starting points, to be tuned against the first eval baseline (PD-17) and real
traces.

- **Steps.** At most 8 model calls and 12 tool calls per turn. The preloaded holdings call doesn't
  count toward the 12 tool calls, but it does count against the wall clock. The last allowed model
  call is made with no tools offered, so a turn that runs out of steps still ends with Pedro
  answering from what he has. It doesn't end with nothing. A turn that hits the cap is still
  recorded as `budget_exceeded` (steps), so traces show it.
- **Parallel tool calls.** Allowed, up to 4 in one step, when the model's capabilities include
  them. They run concurrently, which is safe because every tool only reads. Their results go back
  in the order the model made the calls.
- **Repeated calls.** A call with the same tool and arguments as an earlier one in the same turn
  gets that call's result again. `portfolio` wouldn't answer differently within a turn, and
  repeating the call spends budget for nothing. The repeat still counts as a tool call.
  "The same arguments" means the same once parsed by the input model, so `{}` and an explicit
  default match. **Only a successful result is reused.** A failure (a timeout, `portfolio`
  down) may not happen again, and the tool budget already bounds retries. A partial result
  (`ToolResult.partial`: one section of `get_risk` failed, the other loaded) isn't reused either,
  for the same reason. It's a success to the model, so without the flag a retry would get the
  stored error back. Identical calls in the same step run once.
- **Stop conditions.**
  - The model ends with no tool calls: `run_completed`.
  - A budget trips: `budget_exceeded`, naming the budget.
  - The model stops on its output-length limit: `run_completed`, with the message marked
    incomplete.
  - A provider error that survives the adapter's retries: `run_failed`.
- **Per-turn budgets.**
  - Input tokens: about 150k, summed over the turn's model calls. This counts all input, cache
    reads and writes included, since it bounds how much context a turn pushes through, not what
    it costs. The cost budget prices each kind separately.
  - Output tokens: about 8k, summed the same way.
  - Wall clock: 120 s. The delegated token lives about 5 minutes and is minted per request, which
    leaves room for adapter retries before it expires mid-turn.
  - Per tool call: a 20 s timeout. A timeout is a tool failure shown to the model, not a run
    failure.
  - Estimated cost: about $0.25. It's checked before each model call, from the input size and the
    catalogue's pricing, and against actual usage after it. The estimate is the serialized
    request's length over 4, priced as uncached input. That's rough on purpose (medium
    confidence): it overstates a request whose prefix is cached, which errs toward stopping, and
    real usage is checked after every call. If it trips turns it shouldn't, a provider
    token-count call is the fix.

These defaults live in `LoopPolicy` (`personas/spec.py`, built). Pedro's spec (`personas/pedro.py`,
PD-15) uses them unchanged.

## Pre-tool guard

Every tool call passes a guard in `runtime/` before it runs. The checks, in order:

1. The tool's name is in the persona's offered toolset (for a model's call) or its preload list
   (for the runner's preload call). Otherwise: `unknown_tool`. A model's call to a preloaded tool
   is refused too, since it's not offered.
2. The tool's registry kind is `read`. Otherwise: `not_read_only`. v1 has no proposal tools.
3. The arguments validate against the tool's input model, with `extra="forbid"`. Otherwise:
   `invalid_arguments`, with the validation errors but not the raw input echoed back.
4. The turn's tool-call budget isn't spent. Otherwise: `tool_budget`.

A refused call goes back to the model as a tool result saying it was refused and why, so the model
can correct its arguments or answer without the tool. It emits `tool_finished` with status
`refused`, gets a span and a log line, and counts toward the turn's tool calls.

**Hook points** (built, PD-11; nothing registers one yet). After the guard approves a call,
each `PreToolHook` sees it, with the parsed arguments, and may refuse it with its own short
code. That refusal is shown to the model the same way. Each `PostToolHook` sees the outcome
before the model does and may return a changed one. The guard isn't a hook, because it's the one
check that produces the parsed arguments, and every hook after it relies on them.

**The guard isn't the boundary.** It catches mistakes early and makes them visible. The limits
hold without it:

- `PortfolioClient` has no method for a write route;
- the token's scope is `portfolio:read`;
- `portfolio` refuses delegated tokens on its write routes (PD-10).

## Pedro's reach

What the running `agent` process can touch, so a prompt injection that takes over the model can
reach no further.

- **Code paths.** A tool reaches the outside only through `PortfolioClient`. There is no URL fetch,
  no filesystem access, no shell and no code execution, as a tool or otherwise. Every base URL comes
  from settings and none from model output, so no argument can aim a request elsewhere (SSRF).
- **Secrets held.**
  - The provider API key(s).
  - `AGENT_INTERNAL_SECRET`, which proves `web` is the caller.
  - `AGENT_DATABASE_URL`, whose role reaches only schema `agent`.
  - The delegated token, for one request only, in `ToolContext`.
  - The Phoenix API key, in `OTEL_EXPORTER_OTLP_HEADERS`, used only by the span exporter. It can
    read Phoenix's traces as well as send them, so a takeover could read past traces. Production
    traces carry no content (see [`architecture.md`](architecture.md), "Observability"), so that exposes run structure, token counts and
    tool names, not portfolio figures.

  None of these ever enter model context, logs or traces.
- **Secrets not held.** `portfolio`'s internal secret, `auth`'s signing key, and any other
  service's database credentials. Taking over `agent` gives no way to read data as anyone other
  than the user whose token it holds, for the minutes that token lives.
- **Network.**
  - On `stakehold-net`: `portfolio-api`, `auth`'s JWKS endpoint, and `phoenix`'s OTLP endpoint
    (spans only, sent by the SDK's exporter, not reachable from a tool). Never `data-store` and
    never `web`.
  - Out to the internet: only the configured model provider's API.
- **Known limitation.** Docker networking alone can't limit outbound traffic to a list of hosts.
  Today the network limit holds in code: there is no HTTP client a tool or the model can aim. A
  bug that adds one wouldn't be stopped by the network. The intended fix is an egress proxy that
  allows only the provider's host (see [`architecture.md`](architecture.md), "Open questions").
- **Container isolation is out of v1.** The egress proxy and container hardening (non-root user,
  `read_only: true` with a tmpfs, `cap_drop: [ALL]`) are deferred (see [`architecture.md`](architecture.md), "Open questions"). v1's
  limits are the code-level ones above, plus the credentials `agent` doesn't hold.
