# Track United status and PlusPoints in Cleared

Use this guide to compare MileagePlus requalification paths and spend PlusPoints before they expire. Start at the [United hub](README.md) for related guides, or see the [travel workflow](../travel-workflow.md) for the wider process.

Cleared calculates from the targets and balances you save. It does not confirm United's rules, so check current requirements, deadlines and posted balances in your MileagePlus account first.

![Wallet](../wallet.png)

## Set your target

1. Open **Settings → Status target**.
2. Enter both thresholds under **Path A · PQP + PQF** in the form `10000 + 30`, without thousands separators.
3. Enter the points-only threshold under **Path B · PQP**.
4. Copy your posted totals into **Current PQP** and **Current PQF**.
5. Check the **Year**, then select **Save target**.
6. Review **Requalification pace**, and open the **Requalification** panel to compare Path A, Path B, Current and Projection.

If no end date is saved, Cleared uses December 31 of the qualification year.

## Check the arithmetic

These numbers are hypothetical and are not United requirements. Assume 92 days remain, with 7,000 PQP and 24 PQF posted.

| Path | Hypothetical target | PQP gap | PQF gap |
|---|---|---|---|
| A | 10,000 PQP and 30 PQF | 10,000 - 7,000 = 3,000 | 30 - 24 = 6 |
| B | 14,000 PQP | 14,000 - 7,000 = 7,000 | None |

Cleared divides days by 30.44 to estimate months.

```text
Months    92 / 30.44   = 3.02
A, PQP    3,000 / 3.02 = about 993 per month
A, PQF    6 / 3.02     = about 1.99 per month
B, PQP    7,000 / 3.02 = about 2,316 per month
```

The monthly results use the unrounded month value.

## Understand which path appears

Cleared shows Path A when the required flights per month fall within its built-in limit, 8 PQF per month (`MAX_PQF_PER_MONTH`). Otherwise it shows Path B, if you saved a Path B target. It does not choose the cheaper or easier path, so compare both yourself.

## Separate projected from posted

**Projection** shows estimated PQP from booked travel. Suppose the hypothetical Path A traveler has 1,800 PQP booked.

```text
Projected PQP gap = 3,000 - 1,800 = 1,200
```

The posted gap is still 3,000. The projection also leaves the six-flight gap unchanged. Do not treat projected PQP as earned, because cancellations, fare changes and crediting differences can alter the result. After each trip posts, update your current totals and check that the same trip is not still counted as booked.

## Manage PlusPoints expiry

1. In your United account, note each PlusPoints amount and its expiry date.
2. In Wallet, select **Add balance** and choose `pluspoints`.
3. Create a separate entry for each expiry date, then select **Add balance** to save it.
4. After points are used, returned or expired, select **Adjust balance**, enter the **New balance**, choose a **Reason** and select **Record**.

The Today tile adds all PlusPoints entries together but uses only the earliest expiry date. For example, hypothetical batches of 40 expiring in March and 80 expiring in August total 120. Only 40 are at risk in March.

Before requesting an upgrade, compare **Cost** with the balance you hold. Then confirm with United which points will be used, whether travel must occur before expiry, and what happens if the upgrade does not clear.

## Know what the heuristic misses

- Path A reachability tests flight pace, not whether the PQP pace is realistic.
- Path B counts as reachable whenever time remains, however large the gap.
- Even pacing ignores your schedule, budget and seasonal travel.
- The calculation shown has no separate check for other airline conditions, such as minimum flights or earning exclusions.
- Outdated or incorrect entries produce misleading gaps.
- The PlusPoints total does not show how much expires on the earliest date.

Review your entries monthly, after each trip posts, and before buying travel for status. Make the final decision from your United account, not the projection.
