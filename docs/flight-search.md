# Search, Discover and Upgrades guide

Use **Route** to compare cash fares and awards across airlines and loyalty programs for one route. Use [RouteMaxx](routemaxx-guide.md) when a hub connection on separate tickets might beat a direct option. The Upgrades section is an optional United feature.

Live cash needs SerpApi and live awards need Seats.aero. Connect them in [Settings](settings.md). For setup and general information, see the [README](../README.md).

![Search results for San Francisco to Frankfurt](search.png)

## Choose where to start

![Route search with both payment methods selected](search-form.png)

Search has three tabs.

| Your question | Tab |
|---|---|
| What are my options on this route and date? | **Route** |
| Where can I go cheaply from my airport? | **Discover** |
| Does a United flight show upgrade inventory? | **Upgrades** |

For raw fare-class data, use the **⌥ View Raw Inventory** link in Search.

## Search a route

1. Open **Route**.
2. Choose **Cash**, **Award** or **Both**.
3. Enter the origin, destination, date and cabin. A new search starts in Award mode, in business, 30 days from today, so check these values first.
4. Set any program or basic-fare restriction before you search, because these change what is fetched.
5. Run the search, then check the **Results** heading for the route, date and age of the data.

### What each mode calls

| Mode | Live cash search | Live award search | What you see |
|---|---|---|---|
| **Cash** | Yes | No | All cash options found. Award badges come from local data. |
| **Award** | No | Yes | Award space, with cash figures for comparison where available. The route best-cash reference is cached. |
| **Both** | Yes | Yes | Cash and award results together. |

**Which mode should you pick?**

- Paying cash regardless: **Cash**.
- Looking for award space first: **Award**.
- Deciding between cash and points today: **Both**, because it requests both sides in the same search.

A Cash-mode badge is a lead, not a live availability check. A missing badge does not prove that no award space exists.

## Filter results

Filters fall into two groups.

| Group | Examples | Effect |
|---|---|---|
| Query filters | Programs, excluding basic fares | Apply to the next search. Search again after changing them. |
| Result filters | Text, sort, time window, airline, aircraft, **Max fees / taxes** | Apply instantly to loaded results, with no new calls. |

The text box accepts an airline, flight or aircraft. Time windows include **Morning (05–12)**, **Afternoon (12–18)** and **Evening / red-eye**.

The headline answer above the controls covers the full result set, before result filters. It can therefore show an option that your filters have hidden from the list.

## Compare cash and points

### Find an equivalent fare

A comparison is only as good as its cash price. Match these details:

- Same flight, date and cabin
- Same number of travelers and same direction of travel
- Same currency
- Similar baggage, change and refund terms

The route best-cash reference may belong to a different flight. Use it to judge the market, not as the price of the award flight beside it. A basic fare is also a weak match for an award with more flexible terms.

### Calculate cents per point

Cents per point (cpp) measures the cash value you get from each point:

`cpp = (cash fare − award taxes and fees) ÷ points × 100`

Suppose a flight costs $2,400 in cash, or 80,000 points plus $50:

1. Subtract the taxes: $2,400 − $50 = $2,350.
2. Divide by the points: $2,350 ÷ 80,000 = $0.029375.
3. Multiply by 100: **about 2.94 cpp**.

Use the full cash fare, including its taxes. Subtract only the cash you would still pay on the award.

### Calculate the award's cash equivalent

Choose what a point is worth to you, then convert the award into dollars:

`cash equivalent = points × your cpp value ÷ 100 + taxes and fees`

At a personal value of 1.5 cpp:

- 80,000 × 1.5 ÷ 100 = $1,200
- $1,200 + $50 = **$1,250**

The award beats the $2,400 fare by $1,150 at that valuation. If a comparable fare were $1,100, cash would be the better choice.

**High cpp does not always mean a good deal.** If you would never pay $2,400, compare the award with the fare you would actually buy.

### Watch the taxes

With the same cash fare and points but $650 in fees, the result falls to ($2,400 − $650) ÷ 80,000 × 100 = **about 2.19 cpp**. Use **Max fees / taxes** to hide high-fee awards.

## Discover destinations

1. Open **Discover**.
2. In **From**, enter one airport or several separated by commas, such as `SFO,OAK,SJC`.
3. Set **Trip** to **one-way** or **round trip**.
4. Select **Star Alliance only** if needed.
5. Press **Discover**.
6. Use **Sort** to order results **by discount**, **by price**, **by cpp** or **award available first**.

Each origin uses one deals call, so the example above uses three. Re-sorting loaded results does not fetch them again.

Cards pair a cash deal with award information from local data. Select a card to open its live drilldown before relying on that award information. A large discount is not necessarily a low price, so check both sorts.

## Check United upgrades

The **Upgrades** tab covers United only and focuses on three fare classes:

| Code | General meaning |
|---|---|
| **PZ** | Upgrade space into the business or first cabin |
| **PN** | A separate upgrade class with narrower eligibility. Confirm the current rules with United. |
| **RN** | Upgrade space into Premium Plus |

These codes describe inventory, not your entitlement. Before buying a ticket to upgrade, confirm with United:

- Your fare and status are eligible
- The miles or PlusPoints required, plus any cash co-pay
- Space for every traveler on every segment
- Whether the upgrade confirms immediately or is waitlisted

## Read missing evidence

| What you see | What it means | What to do |
|---|---|---|
| **—** in an award cell | No value is available. It is not zero. | Check for a notice above the results. |
| **Award search was interrupted** | Results may be incomplete. | Search again before ruling out awards. |
| **Award side not checked** | The award search did not run or the provider was unavailable. | Read the stated reason, then retry or check the program directly. |
| No cash comparison | There is no basis for cpp. | Run **Both**, or find a matching fare yourself. |

## Verify an offer before you act

1. Check the fetched age in **Results** and search again if it is old.
2. Open the airline or loyalty program's own site.
3. Match the flight number, date, cabin and traveler count.
4. Check each segment for mixed cabins.
5. Continue to the final price and note the points, taxes and fare terms.
6. Recalculate cpp using those final numbers.
7. Transfer points only after confirming space, since transfers are often irreversible.

If the figures disagree, use the booking site's final price.

## Troubleshooting

- **Too few flights:** Clear the result filters, then review the program and basic-fare restrictions and search again.
- **A changed query filter did nothing:** Run a new search.
- **Award mode shows an unexpected cash price:** The reference is cached. Use **Both** for a fresh comparison.
- **A Discover award has disappeared:** The card used local data. Trust the drilldown, then confirm with the program.
- **No upgrade data appears:** Confirm that the flight is on United. Missing data does not prove that upgrades are unavailable.
