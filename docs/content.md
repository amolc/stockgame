# QuantBots.co — Public Site Content Plan

> Living document. Defines the public-facing information architecture and the
> pages required to re-brand quantbots.co as a content-first, proof-driven
> quant trading site.
> Last updated: 2026-12-27

## Purpose

This is the source of truth for **what pages exist on the public site, what
each is for, and how they connect**. It sits alongside:

- `docs/funnel.md` — how content converts and monetizes (stages, CTAs, revenue)
- SEO strategy (see `docs/funnel.md` and the keyword clusters discussed)

Decision carried forward: **single domain, no subdomain split.** All public
content lives on `quantbots.co`; the interactive tool lives on the same domain
under app routes.

Positioning:

> QuantBots.co is the place traders go to see **proof** — real, backtested,
> live-tracked quant strategies — not promises.

---

## 1. Brand & voice

- **Name:** QuantBots.co
- **Tagline options:** "Proof, not promises." / "Backtested. Live-tracked. Transparent."
- **Voice:** data-first, transparent, no hype, no guaranteed-returns language.
  Show the backtest, show the drawdown, show the risk.
- **Visual direction:** dark, terminal-like UI with an orange accent (consistent
  with the current dashboard branding).
- **Trust rule:** every performance claim links to methodology and carries a
  risk disclaimer.

---

## 2. Sitemap

```
quantbots.co
├── /                              Home (positioning + live stats + proof)
├── /strategies/                   Strategy hub
│   └── /strategies/<slug>/        Strategy detail (stddev, renko, multitime, ...)
├── /articles/                     Insights hub
│   └── /articles/<slug>/          Article (backtest teardowns, market notes, guides)
├── /learn/                        Learn hub (top-of-funnel)
│   └── /learn/<slug>/             Glossary / beginner guide
├── /alternatives/                 Comparison hub
│   └── /alternatives/<competitor>/  "QuantConnect vs", "Freqtrade vs", etc.
├── /pricing/                      Plans and feature gates
├── /binance-setup/                How to connect Binance (affiliate + SEO)
├── /methodology/                  How backtests are run (E-E-A-T)
├── /about/                        About, team, authors
├── /contact/                      Contact
├── /legal/
│   ├── /legal/terms/
│   ├── /legal/privacy/
│   └── /legal/risk-disclaimer/
├── /login/                        Sign in
├── /signup/                       Create free account
├── /sitemap.xml
├── /robots.txt
└── /rss.xml

App (tool — noindex, behind auth where appropriate)
├── /accounts/
├── /accounts/<id>/
├── /accounts/compare/
├── /bots/<id>/trades-chart/
├── /bots/<id>/simulate/
├── /bots/<id>/compare/
├── /compare/<symbol>/<account_a>/<account_b>/
└── /api/...
```

Notes:
- Public competitor comparisons use `/alternatives/` to avoid colliding with the
  app's `/compare/<symbol>/...` route.
- The existing `/strategy/<slug>/` route is repurposed to `/strategies/<slug>/`
  (301 redirect the old path).
- App routes are `noindex`; only public content pages are indexable.

### Strategy vs Account model

Two different things that are currently conflated (1 account = 1 strategy):

- **Strategy** (public): the algorithm — stddev, renko, multitime. Indexable,
  SEO/proof asset. Lives at `/strategies/` and `/strategies/<slug>/`.
- **Account** (private): a trading account — exchange connection, capital,
  environment, leverage. App tool at `/accounts/`, `noindex`, behind auth.

Today the 3 demo accounts map 1:1 to the 3 strategies, so `/accounts/` doubles
as the strategy list. In the rebrand:

- The **public showcase** on `/accounts/` (3 strategies + live stats) moves to
  `/strategies/`. That is the SEO/proof surface.
- The **`/accounts/` route stays** as the authenticated "my accounts" tool.
- The 3 demo accounts become the **data source** behind the public strategy
  pages; their public face is `/strategies/<slug>/`, not `/accounts/`.
- Decouple the model: a strategy can run across multiple accounts, and an
  account can run multiple strategies (bots). Public strategy pages aggregate
  stats across accounts running that strategy.

Do not keep two public lists of the same 3 strategies — that is duplicate/thin
content and splits authority.

---

## 3. Page specs

| Page | URL | Purpose | Funnel stage | Primary CTA | Target keyword | Index |
|---|---|---|---|---|---|---|
| Home | `/` | Positioning + live proof + entry points | Awareness | Start free / See strategies | quant trading platform | Yes |
| Strategy hub | `/strategies/` | List all strategies with live stats | Consideration | Open a strategy | algo trading strategies | Yes |
| Strategy detail | `/strategies/<slug>/` | Spec + backtest + live results + risks | Consideration/Activation | Run this strategy | renko trading strategy | Yes |
| Insights hub | `/articles/` | All articles, filterable | Awareness | Subscribe | quant trading insights | Yes |
| Article | `/articles/<slug>/` | Deep dives, teardowns, market notes | Awareness/Interest | Get the backtest | (long-tail) | Yes |
| Learn hub | `/learn/` | Glossary + beginner guides | Awareness | Start free | what is sharpe ratio | Yes |
| Learn detail | `/learn/<slug>/` | Single concept explained | Awareness | Start free | (long-tail) | Yes |
| Alternatives hub | `/alternatives/` | Competitor comparisons | Consideration | Try QuantBots | quantconnect alternative | Yes |
| Alternative detail | `/alternatives/<competitor>/` | Head-to-head comparison | Consideration | Try QuantBots | freqtrade vs | Yes |
| Pricing | `/pricing/` | Plans, feature gates | Monetization | Choose plan | quant trading bot pricing | Yes |
| Binance setup | `/binance-setup/` | Connect Binance guide | Activation | Open Binance (affiliate) | binance trading bot setup | Yes |
| Methodology | `/methodology/` | How backtests are run, costs, assumptions | Trust | See strategies | backtesting methodology | Yes |
| About | `/about/` | Team, authors, credibility | Trust | Start free | - | Yes |
| Contact | `/contact/` | Support / inquiries | Retention | - | - | Yes |
| Legal | `/legal/*` | Terms, privacy, risk disclaimer | Trust | - | - | Yes |
| Login | `/login/` | Auth | Activation | - | - | No |
| Signup | `/signup/` | Account creation | Activation | - | - | No |

---

## 4. Navigation

**Header:** Logo | Strategies | Articles | Learn | Pricing | Sign in | Start free

**Footer:**
- Product: Strategies, Pricing, Binance setup
- Learn: Articles, Learn, Methodology
- Company: About, Contact, Alternatives
- Legal: Terms, Privacy, Risk disclaimer
- Feed: RSS, social links

---

## 5. Content types & templates

| Content type | Template | Notes |
|---|---|---|
| Home | `home.html` | New — marketing + live stats snapshot |
| Strategy hub | `strategies.html` | New — grid of strategy cards with live stats |
| Strategy detail | `strategy_detail.html` | Repurpose existing — add spec, backtest, risks, disclaimer |
| Article hub | `articles.html` | New — list + category filter |
| Article detail | `article.html` | New — Markdown-rendered, JSON-LD Article |
| Learn hub/detail | `learn.html`, `learn_detail.html` | New — glossary/guide |
| Alternatives hub/detail | `alternatives.html`, `alternative_detail.html` | New — comparison pages |
| Pricing | `pricing.html` | New |
| Methodology | `methodology.html` | New — E-E-A-T |
| About / Contact | `about.html`, `contact.html` | New |
| Legal | `legal_*.html` | New |
| 404 | `404.html` | New — helpful, links to strategies/articles |

Existing app templates (`accounts.html`, `account_detail.html`,
`account_compare.html`, `compare_symbol.html`, `bot_simulate.html`,
`bot_trades_chart.html`, `bot_compare.html`, `login.html`) stay as the tool.

---

## 6. URL & redirect rules

- `/strategy/<slug>/` -> `/strategies/<slug>/` (301)
- Keep `/binance-setup/` as-is (already public and SEO-relevant)
- App routes: add `noindex` meta / `X-Robots-Tag`
- Canonical URLs on every public page
- Trailing-slash consistency (Django `APPEND_SLASH`)

---

## 7. Technical SEO requirements (per page)

- Unique `<title>` and meta description
- Canonical link
- Open Graph + Twitter card
- JSON-LD: `Article` (articles), `FAQPage` (learn), `SoftwareApplication`
  (strategy pages), `Organization` (home)
- `sitemap.xml` includes all indexable public URLs
- `robots.txt` allows public, disallows `/api/`, `/admin/`, app routes
- RSS feed at `/rss.xml`
- Core Web Vitals green; images optimized

---

## 8. Re-branding: current -> new

| Current | New |
|---|---|
| Dashboard at `/` (raw tool) | Marketing home + live stats snapshot; tool moves to `/accounts/` |
| Public showcase of 3 demo accounts at `/accounts/` | `/strategies/` (public); `/accounts/` becomes the authenticated "my accounts" tool |
| `/strategy/<slug>/` | `/strategies/<slug>/` (public, richer) |
| No content sections | `/articles/`, `/learn/`, `/alternatives/`, `/methodology/` |
| No pricing | `/pricing/` |
| No legal | `/legal/*` incl. risk disclaimer |
| No sitemap/robots/RSS | `/sitemap.xml`, `/robots.txt`, `/rss.xml` |

---

## 9. Open questions / next steps

- [ ] Finalize tagline and brand voice guide
- [ ] Decide which strategies get public pages first (stddev, renko, multitime)
- [x] Choose Markdown storage for articles (files under `content/` rendered by `trading/content.py`)
- [ ] Define pricing tiers and feature gates
- [ ] Draft risk disclaimer wording (finance YMYL)
- [x] Build `home.html` and `strategies.html` first

---

## Changelog

| Date | Change |
|---|---|
| 2026-12-27 | Initial public site content plan and sitemap documented |
| 2026-12-28 | Implemented all public pages/templates through section 6: home, strategies, articles, learn, alternatives, pricing, methodology, about, contact, legal, signup, 404, sitemap.xml, robots.txt, rss.xml, app noindex headers |
| 2026-12-28 | Technical SEO pass: unique titles/meta, canonicals, OG/Twitter cards + social image, JSON-LD per page type, sitemap/robots/RSS, app noindex headers, preconnect/font optimisations |
