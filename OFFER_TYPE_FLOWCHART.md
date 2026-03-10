# Offer Type Decision Flowchart

```mermaid
flowchart TD
    A[What is your goal?] --> B{Acquire net-new subscribers?}
    B -->|Yes| C[Use Introductory Offer]
    B -->|No| D{Target existing or lapsed users?}
    D -->|Yes| E{Need automated lapsed-user eligibility by Apple?}
    E -->|Yes| F[Use Win-Back Offer]
    E -->|No| G{Campaign-based distribution needed?}
    G -->|Yes| H[Use Offer Codes]
    G -->|No| I[Use Promotional Offer]
    D -->|No| J{Need influencer/partner redemption?}
    J -->|Yes| H
    J -->|No| K[No offer or standard pricing]

    C --> C1[Rules: one intro per user per subscription group lifetime]
    I --> I1[Rules: max 10 active offers per subscription]
    H --> H1[Rules: max 1M codes per app per quarter]
    F --> F1[Rules: iOS 18+ and lapsed-only]
```

## Quick reference

- `Introductory`: acquisition only, strict eligibility, group lifetime limit.
- `Promotional`: retention/reactivation/upgrades for current or churned users.
- `Offer Codes`: campaign distribution (custom strings or Apple one-time codes).
- `Win-Back`: Apple-managed churn reactivation surfaces.
