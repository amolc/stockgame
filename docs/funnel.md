# QuantBots.co — Content Funnel & Monetization

> Living document. Update when assumptions, pricing, or channel mix change.
> Last updated: 2026-12-27
>
> Related: [`docs/content.md`](content.md) — public sitemap, pages, and
> re-branding plan.

## Purpose

Define how content moves a stranger to a paying, activated user on
**quantbots.co**, and how that content makes money. This is the source of
truth for funnel stages, conversion assumptions, and revenue models.

Positioning that everything below depends on:

> QuantBots.co is the place traders go to see **proof** — real, backtested,
> live-tracked quant strategies — not promises.

The moat is transparent, data-backed strategy content (real backtests, live
P/L, Sharpe/Sortino, drawdown). Competitors can copy copy; they cannot copy
data.

---

## North-star metric

**Activated traders** = user has connected an exchange (demo or live) AND has
a bot running.

Traffic, email, and signups are leading indicators only. If a change does not
move activation, it is not working.

---

## 1. Funnel stages

| Stage | Content asset they see | Primary CTA | Metric |
|---|---|---|---|
| Awareness | SEO articles, strategy pages, "what our bots did" | Free tool / newsletter | Sessions, impressions |
| Interest | Lead magnet: backtest report, Sharpe calculator, strategy template | Email signup | Email capture rate |
| Consideration | Strategy page with live proof, comparison pages, free paper account | Create free account | Signup rate |
| Activation | Connect Binance (demo), run a bot in paper mode, run a backtest | First bot running | **Activated users** |
| Monetization | Upgrade prompt: live trading, more bots, premium strategies | Paid plan | Free-to-paid conversion |
| Retention | Community, new strategies, monthly reports | Annual plan / higher tier | Churn, LTV |
| Referral | Share results, referral program, affiliate | Invite | K-factor |

### Conversion benchmarks to instrument

These are starting assumptions to measure against, not guarantees.

| Transition | Benchmark |
|---|---|
| Article -> email | 1-3% |
| Email -> free account | 5-10% |
| Free account -> activated | 20-30% |
| Activated -> paid | 5-15% |
| Exchange-link CTR | 2-5% |

---

## 2. Monetization menu (ranked by fit)

| # | Model | How it works | Fit | When | Risk |
|---|---|---|---|---|---|
| 1 | Binance affiliate | Referral commission (~up to 40-50% of referred trading fees) on "open a Binance account" links | Very high — audience must have Binance; futures = high fee volume | Now | Low (disclose) |
| 2 | SaaS subscription | Free paper -> paid live trading, more bots, AI-optimize, premium strategies | Very high — it is the product; content feeds it | Now to 6mo | Low |
| 3 | Premium research / paid newsletter | $20-50/mo for monthly backtest reports + strategy configs | High — real backtests make it credible | 3-6mo | Low |
| 4 | Courses / education | "Build & backtest your first crypto bot" ($99-299) | High — content-native, high margin | 3-6mo | Low |
| 5 | Strategy marketplace | Users publish strategies; platform takes rev share | Medium — needs multi-user platform | 6-12mo | Medium |
| 6 | Paid community | Discord/Telegram $20-30/mo | Medium — moderation load, high churn | 6mo+ | Medium |
| 7 | API / backtest-as-a-service | Programmatic access to backtest engine | Medium — dev audience | 9-12mo | Low |
| 8 | White-label platform | License bot platform to prop firms/influencers | Medium — high value | 12mo+ | Medium |
| 9 | Sponsorships | Newsletter/podcast sponsors | Low-medium — needs audience first | 6-12mo | Medium (trust) |
| 10 | Consulting / done-for-you | Set up bots for clients ($500-2k) | Low-medium — early cash, not scalable | Now | Low |
| - | Display ads (AdSense) | Banner ads | Avoid — low RPM, erodes trust in finance | - | High (trust) |
| - | Selling signals / performance fees | Charge on returns | Avoid — regulatory + contradicts "proof not promises" | - | High (legal) |

---

## 3. Recommended sequencing

### Phase 1 (now) — monetize content directly, low effort
- Binance affiliate links on every strategy/setup page + a "how to open Binance" guide
- Email capture with a lead magnet (free backtest report)
- Optional: 1-2 done-for-you consulting gigs for early cash

### Phase 2 (months 3-6) — product + research
- SaaS tiers: free paper -> paid live
- Premium research subscription (leverages existing backtests)
- First course

### Phase 3 (months 6-12) — ecosystem
- Strategy marketplace, paid community, API, white-label

---

## 4. Target revenue mix (12-month view)

| Stream | Share |
|---|---|
| SaaS subscriptions | 50-60% |
| Affiliate (Binance) | 20-30% |
| Research / courses | 10-15% |
| Everything else | <5% |

The dual path is the point: affiliate captures value from people who never
subscribe; SaaS captures the ones who do. This is why a content-first start
works before the product is fully polished.

---

## 5. Guardrails

- Disclose affiliate links (required, and protects trust).
- No performance promises, no signal-selling (regulatory exposure; destroys
  the "proof" positioning).
- Do not run display ads (wrong economics for finance).
- Monetize after activation, not before — do not gate the proof.
- Keep all content on the apex domain (no subdomain split yet).

---

## 6. Open questions / next steps

- [ ] Model funnel math: traffic -> email -> activation -> paid -> revenue
- [ ] Design lead magnet and its placement in the strategy-page template
- [ ] Choose SaaS tier pricing and feature gates
- [ ] Instrument GA4 events for each funnel transition
- [ ] Confirm affiliate disclosure wording and placement

---

## Changelog

| Date | Change |
|---|---|
| 2026-12-27 | Initial funnel and monetization strategy documented |
