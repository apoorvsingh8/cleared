# Using Cleared: Today, Watching, Trips and Wallet

[← Back to the README](../README.md)

Cleared runs on your computer for one user and keeps its records in a local SQLite database. This guide covers what happens around a search, from an idea to a completed trip and your points position. To find flights, start with [multi-airline search](flight-search.md) or [RouteMaxx](routemaxx-guide.md). Cleared does not book the trip.

## Choose the right page

| Your situation | Go to |
|---|---|
| You want a starting point for this session | **Today** |
| You like a route or fare but have not committed | **Watching** |
| You are going and need to decide how to book | **Trips**, **Planning** tab |
| You have booked and have not travelled yet | **Trips**, **Upcoming** tab |
| The journey is complete | **Trips**, **Past** tab |
| You want to know what your points are worth | **Wallet** |

The key question is commitment. If you might not go, watch it. If you are going and only the booking method is open, make it a trip.

![Today dashboard with balances, upcoming flight and price changes](today.png)

## 1. Start with Today

Open **Today** at the start of a session, then move to the page that matches your next decision:

- **A fare needs a closer look:** open **Watching**.
- **A trip needs booking or checking:** open **Trips**.
- **You are considering points:** check **Wallet** before you commit them.

## 2. Monitor a fare in Watching

**Watching** holds routes and fares that re-price nightly and can alert you. The list is on the left, and the selected watch's full detail, including its history, is on the right.

### Review a watch

1. Open **Watching** and select an item in the list.
2. Read its current details and compare them with the history table.
3. Choose an action:

| Action | Use it when |
|---|---|
| **Refresh** | You need a newer price for this watch |
| **Search other currency** | You want to compare cash with points, or the reverse |
| **Open in Search** | You want to explore the route further |
| **Alerts** | You want to review alerts for this watch |
| **Stop** | You no longer want to monitor it |
| **Promote to trip** | You have decided to go |

To update everything at once, select **↻ Re-price all**. The button reads **Re-pricing…** while it works, then Cleared announces how many watches were re-priced.

### Worked example: watch or commit?

You are watching a New York to London fare at $640. Your limit is $550, and your dates are flexible.

1. Leave it in **Watching**, because neither the price nor the trip is settled.
2. When the price changes, select the watch and check its history.
3. If it falls to $530, select **Refresh** to check that the price is current.
4. Select **Search other currency** to see whether points offer a better deal.
5. If you are now going, select **Promote to trip**.

If your dates become fixed while the fare is still $640, promote it anyway. You have committed to the journey, so the remaining question is how to book.

## 3. Plan and track a journey in Trips

### Create a trip

If the journey is not already a watch:

1. Open **Trips**.
2. Select **＋ New trip**.
3. Complete the form that opens, checking dates and airports carefully.
4. Save it, then find the trip under the tab that matches its state.

### Compare options in Planning

A planning trip can hold one or more live options. Each keeps its own history and can be refreshed or checked in the other currency.

1. Open the **Planning** tab and find your trip.
2. Refresh the options you are seriously considering.
3. Compare total cost, schedule and flexibility.
4. Make the booking with the airline or travel provider.
5. Confirm the matching option in Cleared.

**Before you confirm:** confirming promotes one option and archives the rest. Finish comparing first. Treat confirmation as a record of your choice, and rely on the provider's confirmation as proof of the booking.

### Worked example: cash or points?

You have two options for the same flight:

- **Cash:** $480
- **Points:** 30,000 points plus $30 in taxes

Subtract the taxes from the cash fare, then divide by the points:

($480 − $30) ÷ 30,000 = $0.015, or **1.5 cents per point**

If you value those points at 1.2 cents each, the points option is the better deal. If you value them at 1.8 cents, pay cash. Also compare cancellation terms and check whether the points are close to expiring.

### Track Upcoming and review Past

Confirmed future journeys appear in **Upcoming**, which provides upgrade tracking and an award fallback. Check important changes with the airline before cancelling or rebooking anything.

Completed journeys move to **Past**. This section is collapsed, so expand it to see older trips.

## 4. Decide whether to paste a confirmation

Pasting a confirmation can save typing, but the text leaves your computer. With your consent, Cleared sends it to Anthropic for processing. This uses the Anthropic API and may incur charges on the API account you configured. It is optional.

1. Copy only the itinerary details you need.
2. Remove payment details, passport numbers and anything else the trip does not require.
3. Read the consent request and continue only if you agree.
4. Compare the result with the original, especially dates, times, airports, flight numbers and booking reference.
5. Correct any errors before saving.

**Prefer not to send it?** Decline consent and enter the details yourself through **＋ New trip**. This avoids both the transfer and the API charge for processing the confirmation.

## 5. Check your position in Wallet

![Wallet valuation and expiring balances](wallet.png)

**Wallet** shows where you stand across your loyalty programs.

1. Open **Wallet** and add your balances.
2. Read **Net position · total value** for the combined estimate in US dollars.
3. Use the allocation bar to see how that value is divided.
4. Read the legend for each program's code, value and valuation basis.
5. Look for an amount **at risk inside 90 days**. It appears only when there is value at risk.
6. Check the balance cards for expiry details.

### Worked example: which points should you use?

Your net position is $2,000: $1,200 in Program A, $600 in Program B and $200 in Program C. That is a 60%, 30% and 10% split. Wallet also shows $200 at risk inside 90 days, and the expiry details point to Program C.

Check whether Program C can cover a trip you already plan to take. If it cannot, confirm the expiry rules with the program before spending points just to save them. The dollar values are estimates, not cash you can withdraw.

## Troubleshooting

| What you see | What to do |
|---|---|
| **Watching failed to load** | Read the message after the colon, check that Cleared is still running, then reload the page. |
| **↻ Re-price all** returns with an error | Read the error on the page before retrying. Refresh one watch to see whether the problem affects them all. |
| An option is missing after confirmation | Confirming one option archives the others. |
| A completed trip seems to be missing | Open **Past** and expand the collapsed section. |
| Wallet says **Add balances below to see total value, allocation, and what's at risk.** | Add a balance. If balances are already listed, reload the page, because the valuation summary may be unavailable. |
| Details from a pasted confirmation are wrong | Correct them against the original, or enter the trip manually. |
