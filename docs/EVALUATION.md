# Backstop — Evaluation Methodology & Statistical Framework

## 1. Experimental Setup & Synthetic Prior Disclosure

> **Integrity Notice:** All evaluation data is synthetically generated using a seeded pseudo-random number generator (`seed = 20260901`) across 1,000 cases. We state our latent recovery probabilities and uplift multipliers explicitly as assumptions.

### Cause Mix Priors:
- Insufficient funds: 22%
- Authentication failed: 14%
- Payment timed out: 11%
- Gateway technical error: 9%
- Payment cancelled by user: 9%
- Bank unavailable: 7%
- Card expired / invalid: 10%
- Other (Risk check, International, Validation): 18%

---

## 2. Statistical Methodology

### Deterministic Arm Allocation:
$$h = \text{SHA256}(\text{payment\_id}) \pmod{100}$$
- $h < 20 \implies \text{Control Arm (20\%)}$
- $h \ge 20 \implies \text{Treatment Arm (80\%)}$

### Hypothesis Testing (Two-Proportion Z-Test):
$$\hat{p}_1 = \frac{X_{\text{treatment}}}{N_{\text{treatment}}}, \quad \hat{p}_2 = \frac{X_{\text{control}}}{N_{\text{control}}}$$
$$\hat{p}_{\text{pooled}} = \frac{X_{\text{treatment}} + X_{\text{control}}}{N_{\text{treatment}} + N_{\text{control}}}$$
$$\text{SE}_{\text{pooled}} = \sqrt{\hat{p}_{\text{pooled}}(1 - \hat{p}_{\text{pooled}})\left(\frac{1}{N_{\text{treatment}}} + \frac{1}{N_{\text{control}}}\right)}$$
$$Z = \frac{\hat{p}_1 - \hat{p}_2}{\text{SE}_{\text{pooled}}}$$

### 95% Confidence Interval:
$$\text{CI}_{95} = (\hat{p}_1 - \hat{p}_2) \pm 1.96 \cdot \sqrt{\frac{\hat{p}_1(1-\hat{p}_1)}{N_{\text{treatment}}} + \frac{\hat{p}_2(1-\hat{p}_2)}{N_{\text{control}}}}$$

---

### Same-Case Comparison:
Every strategy sees the same cases with the same random draws, so the simulation also gives the exact difference from doing nothing. This is the headline lift, because the 190-case holdout is noisy.

---

## 3. Results Summary (N=1,000)

```
BACKSTOP REVENUE RECOVERY EVALUATION
Seeded synthetic benchmark (N=1,000, seed=20260901), rule-based planner unless GEMINI_API_KEY is set
Recovery rates and uplifts are assumptions (backstop/eval/generator.py), not measurements of real payments.

| Metric                               | Do nothing               | Retry-all x3             | Backstop                 |
|--------------------------------------|--------------------------|--------------------------|--------------------------|
| Cases (treated / holdout)            | 810 / 190                | 810 / 190                | 810 / 190                |
| Recovery rate, all cases             | 15.8%                    | 17.5%                    | 27.6%                    |
| Recovery rate, treated cases         | 16.7%                    | 18.8%                    | 31.2%                    |
| Lift over doing nothing, same cases  | -                        | +2.1 pp                  | +14.6 pp                 |
| Lift over the holdout (95% CI)       | -                        | +6.7 pp [+1.3, +12.0]    | +19.1 pp [+13.5, +24.8]  |
| Gross recovered                      | ₹1,172,870.00            | ₹1,295,854.00            | ₹1,938,767.00            |
| Incremental over doing nothing       | -                        | ₹122,984.00              | ₹765,897.00              |
| Customer messages sent               | 0                        | 1,620                    | 235                      |
| Messages per ₹1,000 recovered        | 0.00                     | 1.25                     | 0.12                     |
| Policy violations                    | 0                        | 554                      | 0                        |
| Hard-stop cases auto-actioned        | 0                        | 36                       | 0                        |
| Median time to recovery              | 52.4h                    | 28.1h                    | 20.9h                    |

HOW MUCH DEPENDS ON THE ASSUMED UPLIFT (recovery rate, treated cases)
| Uplift assumed                       | Do nothing               | Retry-all x3             | Retry-all, no penalty*   | Backstop  | Ceiling** |
| 100%                                 | 16.7%                    | 18.8%                    | 23.1%                    | 31.2%     | 34.0%     |
| 50%                                  | 16.7%                    | 15.9%                    | 20.2%                    | 24.3%     | 25.8%     |
| 25%                                  | 16.7%                    | 14.3%                    | 18.6%                    | 21.0%     | 21.6%     |
| 0%                                   | 16.7%                    | 11.7%                    | 16.0%                    | 16.7%     | 16.7%     |
*  The main run assumes a rule-breaking retry works 40% as often as doing nothing. This column removes that.
** Any action that would have worked for that case, ignoring every rule. No planner can beat it.

READING THE RESULT
1. Backstop gets 84% of the gain that was possible over doing nothing.
2. The holdout has only 190 cases and recovered less (12.1%) than the treated cases would have
   untouched (16.7%), so the holdout lift is optimistic. The same-case lift is the fairer number.
3. Backstop sent 235 messages against 1,620, 85.5% fewer.
4. If the actions had no real uplift, Backstop would only match doing nothing. A live A/B test has to settle that.
```

## 4. Limits

1. `BASE_RECOVERY` and `UPLIFT` (`backstop/eval/generator.py`) are assumptions, not measured values.
2. The policy engine and the simulator use the same cause-to-action table, so the benchmark cannot show that the table is right about real customers.
3. A rule-breaking action is assumed to work 40% as often as doing nothing, and an allowed but unsuitable one 80% as often.
4. Retry-all's three retries are one outcome draw.
5. Messages and violations are counted for treated cases only; the holdout is left alone in every strategy.
