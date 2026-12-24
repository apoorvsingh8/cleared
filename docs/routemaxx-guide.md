# RouteMaxx advanced guide

[Back to the Cleared README](../README.md)

RouteMaxx searches multiple airlines and programs, then joins separate one-way tickets through departure hubs, arrival hubs, or both. The PRO label in the app does not mean a paywall.

For a trip from San Francisco to Zurich, you might find a business award to Frankfurt for 80,000 points plus $200 in fees. Add a $150 cash flight to Zurich and the journey costs **80,000 points plus $350**. Compare the total with a single ticket to Zurich.

- **Quota.** More hubs, cabins and payment types can mean more provider requests. Start with one hub.
- **Connections.** If a delay causes you to miss a separately ticketed flight, you may have to buy a replacement. Allow time to collect bags, recheck and clear any border controls.

Live cash needs SerpApi and live awards need Seats.aero, so connect both in [Settings](settings.md) for mixed journeys. For a simpler comparison, use [Route search](flight-search.md).

Prices, points and times in this walkthrough are examples.

![RouteMaxx departure and arrival hub settings](routemaxx.png)

## Choose a journey shape

| Result label | Example | Tickets to join | Hub stops |
|---|---|---|---|
| **★ Direct** | SFO → ZRH | 1 | 0 |
| **Departure hub** | SFO → LAX → ZRH | 2 | 1 |
| **Arrival hub** | SFO → FRA → ZRH | 2 | 1 |
| **Both ends** | SFO → LAX → FRA → ZRH | 3 | 2 |

The longest leg by distance is the long-haul, wherever it sits. The shorter hops are connectors. In SFO → FRA → ZRH, SFO → FRA is the long-haul and FRA → ZRH is the connector.

## Set up the SFO to Zurich search

1. **Enter the endpoints.** Type `SFO` and `ZRH`, or pick each from the suggestions. Typed text counts only if it is exactly three letters or a known multi-airport code. For a city name such as "Zurich", pick a suggestion.
2. **Set the date.** A new search starts 45 days ahead, so change it to your real departure date.
3. **Review the hubs.** Departure and arrival hubs are separate lists. Select only places you would accept connecting through. Unchecked hubs are never queried.
4. **Set each leg role.** The long-haul starts with cash and award enabled in business and first. Connectors start with cash and award enabled in economy.
5. **Set the stop limit.** It starts at 2.
6. **Run the search** from the bar below the three numbered sections. Results appear under **Journeys**.

**Decision point:** if you would not take a self-made connection, deselect every hub and compare direct options only.

## Count total stops

Count every intermediate landing, not just the hubs:

> Total stops = stops inside each ticket + joins between tickets

- SFO → FRA nonstop, then FRA → ZRH nonstop: 0 + 0 + 1 join = **1 stop**
- SFO → FRA with one stop, then FRA → ZRH nonstop: 1 + 0 + 1 join = **2 stops**
- Three nonstop tickets through LAX and FRA: 0 + 0 + 0 + 2 joins = **2 stops**

At a limit of 2, a **Both ends** journey has no room for a stop inside any ticket.

## Compare price and value

| Payment label | Meaning |
|---|---|
| **All award** | Every leg uses points |
| **Blended** | The journey mixes cash and award legs |
| **All cash** | Every leg is paid in cash |

Award legs can still carry taxes and fees. Suppose you find:

- SFO → FRA award: 80,000 points + $200
- FRA → ZRH cash: $150
- A comparable all-cash journey: $2,750

The blended journey costs **80,000 points + $350**. Its value is:

> ($2,750 − $350) ÷ 80,000 × 100 = **3.0 cents per point**

Use a cash fare you would actually pay. If your realistic alternative costs $1,150, the same points return only 1.0 cent each.

**Decision point:** choose the award when its value beats your own minimum and you hold points in the right program. Otherwise, keep the points.

## Narrow the results

You can search within results, sort the table, and filter by payment type, hub shape and stops. Click a row to open its details.

1. Turn off **All cash** to focus on points.
2. Compare **★ Direct** with **Arrival hub** to see what the extra connection saves.
3. Lower the stop filter if the savings do not justify the added travel.

Filters change what you see from the completed search. To add a hub, cabin or date, change the setup and search again.

## Protect your search quota

Each added hub creates more airport pairs. With D departure hubs and A arrival hubs, all four shapes cover up to:

> 1 + 2D + 2A + (D × A) airport pairs

Two hubs at each end produce 13 pairs. Five at each end produce 46. This measures search breadth, not an exact count of quota calls.

RouteMaxx runs an award quota preflight and records the award outcome:

| Status | How to read it |
|---|---|
| Searched | Award search ran |
| Partial | Only some award coverage completed |
| Skipped | Award search did not run |
| Failed | Award search hit an error |

**Skipped, partial and failed do not mean "no award space".** Reduce the hubs and search again, or wait for the quota to reset.

## Check arrival dates

Flights from San Francisco to Europe often land the next day. For example:

- Leave SFO on 12 May at 15:00
- Arrive at FRA on 13 May at 10:45
- Take a FRA → ZRH connector on **13 May**, not 12 May

Confirm that every onward ticket departs after the previous one arrives, using local airport times. Book your Zurich hotel from the arrival date.

## Manage joined-ticket risk

Separate tickets may not protect you if a delay breaks the connection. Before booking, check:

- **Bags:** you may need to collect and recheck them.
- **Entry rules:** collecting bags may require entering the hub country.
- **Airports:** confirm that you arrive at and depart from the same one.
- **Time:** allow for delays, terminal changes, security and check-in.
- **Fallback:** know the price of the next workable flight.

Recheck every leg with its airline or program before paying or transferring points. Transfers are often irreversible, and availability can change between bookings.

**Decision point:** if missing the connector would cost more than the journey saves, choose a direct flight or a single through ticket.

## Reuse past searches

The **History** tab reopens past searches without using API quota. Results appear as they were stored, including their original award status, so treat old prices and seats as a record rather than a current offer.

Repeating an identical search on the same quota day also returns the stored result. The quota day resets at a fixed UTC time, which may not match your local midnight.

## Troubleshooting

| Problem | What to do |
|---|---|
| Hubs do not load | Pick both endpoints from the suggestions, or enter valid three-letter codes |
| No journeys appear | Restore the filters, then try a higher stop limit, another hub or another date |
| No award options appear | Check the award status before concluding there is no space |
| A repeat search looks unchanged | It may be the stored same-day result, so verify it with the airline |
| Too many weak options | Remove hubs you would not use, then filter by stops |
