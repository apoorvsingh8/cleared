# United fare class dictionary

This dictionary explains the United inventory codes shown in Cleared. It describes Cleared's local reference, verified on 2026-07-21, along with common community interpretations. It is not a statement of current airline rules. Inventory codes and counts never guarantee a seat, an upgrade or a price. Confirm eligibility and price while signed in with United.

New here? Start with the [United hub](README.md) or the [how-to](how-to.md).

## Where codes appear

- **Today** has the full United chart. Open it, then choose **Expert mode**. Clicking a fare code also opens the chart.
- **Search → Upgrades** has **View Raw Inventory**, which shows the codes for a result.

## Two families of codes

**Revenue classes** are single letters, such as `J` or `W`. They identify the type of paid fare.

**Hidden inventory classes** are two letters, such as `PZ` or `XN`. They describe upgrade or award space. Read both letters together as one code.

## Hidden inventory classes

Cleared lists these in priority order, not alphabetical order.

| Priority | Code | Meaning | Cabin | Kind | Audience in the reference |
|---|---|---|---|---|---|
| 1 | `PZ` | Business/first upgrade | Business or first | Upgrade | Premier Platinum, 1K |
| 2 | `IN` | Saver business award (elite) | Business or first | Saver award | Platinum, 1K, Global Services |
| 3 | `PN` | Global Services upgrade | Business or first | Upgrade | Global Services |
| 4 | `RN` | Premium Plus upgrade | Premium economy | Upgrade | Platinum, 1K |
| 5 | `XN` | Saver economy award (elite) | Economy | Saver award | All elites, most Chase cardholders |
| 6 | `ZN` | Everyday business award (non-elite) | Business or first | Standard award | General public, non-elite |

The reference also links `PZ` to Complimentary Premier Upgrades.

### Related codes not in the export

These codes are documented for context. Their absence from Cleared does not mean that space is unavailable.

| Code | Meaning in the reference |
|---|---|
| `I` | Standard saver business, used for partner redemptions |
| `X` | Standard saver economy, used for partner redemptions |
| `JN` | Everyday business award for Premier members and Chase co-brand holders |
| `YN` | Everyday economy award, elite |
| `HN` | Everyday economy award, non-elite |

## Revenue classes

Classes run from high to low within each cabin.

| Cabin | Classes in order |
|---|---|
| First (2-cabin domestic) | `F` `A` |
| Business / Polaris | `J` `C` `D` `Z` `P` |
| Premium Plus | `O` `A` `R` |
| Economy | `Y` `B` `M` `E` `U` `H` `Q` `V` `W` `S` `T` `L` `K` `G` `N` |

## PlusPoints costs in the July 2026 reference

| Paid class | Upgrade to | Inventory class | PlusPoints |
|---|---|---|---|
| `O` `A` `R` in Premium Plus | Polaris | `PZ` | 30 |
| `Y` `B` `M` `E` `U` `H` `Q` `V` `W` | Polaris | `PZ` | 40 |
| `S` `T` `L` `K` `G` | Polaris | `PZ` | 80 |
| `Y` `B` `M` `E` `U` `H` `Q` `V` `W` `S` `T` `L` `K` `G` | Premium Plus | `RN` | 20 |
| `N` (Basic Economy) | None | None | Listed as not eligible |

The reference lists no upgrade rules for paid first or business classes.

## Codes that are easy to confuse

### A has two meanings

`A` appears under both First and Premium Plus. The letter alone cannot tell you which applies, so check the cabin selected for that segment. The 30 PlusPoints entry applies only to `A` in Premium Plus.

### ZN is not Z, and it is not an upgrade

`Z` is a paid business class. `ZN` is an everyday business award class for non-elite members, and the reference describes its price as roughly double saver. Its elite counterpart is `JN`, which is not exported.

Open `ZN` can suggest that the cabin is not sold out. It does not show that an upgrade can be confirmed.

### P is not PZ

`P` is a paid business class, the lowest in the reference's business list. `PZ` is upgrade inventory. A string with `P4 PZ0` shows discounted business fares for sale but no `PZ` upgrade space. `PN` is a third, separate class for Global Services upgrades.

## Read a complex string

This invented example is for a flight with Polaris, Premium Plus and economy.

```text
J9 C9 D6 Z2 P0 PZ2 IN0 PN4 ZN9 O9 A5 R1 RN3 Y9 B9 W4 S0 N0 XN1
```

Each number follows its code. The community generally reads `9` as nine or more and `0` as none shown at that moment.

1. **Separate the codes.** `P0 PZ2` means zero in `P` and two in `PZ`.
2. **Check paid business.** `J9 C9 D6 Z2 P0` shows space in higher classes but none in the lowest.
3. **Check upgrades.** `PZ2` shows two in business upgrade inventory, `PN4` shows four for Global Services, and `RN3` shows three for Premium Plus.
4. **Check awards.** `IN0` shows no elite saver business space. `ZN9` shows everyday business space, and `XN1` shows one elite saver economy seat.
5. **Resolve A.** This `A5` sits between `O` and `R`, which suggests Premium Plus. Confirm with the selected cabin.
6. **Match your fare.** For a ticket in `W`, the reference lists 40 PlusPoints to Polaris through `PZ`, or 20 to Premium Plus through `RN`.

Do not add the counts together. Classes can draw on the same seats, so `J9` and `C9` do not mean 18 seats. Counts can also change between a search and a request.

## Acronyms

| Term | Meaning |
|---|---|
| RBD | Reservation Booking Designator, the letter code for a booking class |
| CPU | Complimentary Premier Upgrade |
| MUA | MileagePlus Upgrade Award, an upgrade requested with miles |
| GS | Global Services, United's invitation-based status |
| 1K | Premier 1K, a published Premier status level |
| PQP | Premier Qualifying Points, a spending-based measure for status |
| PQF | Premier Qualifying Flights, a flight-based measure for status |
| PP | Usually PlusPoints, though some people use it for Premium Plus |

PQP and PlusPoints are different. PQP count toward status, while PlusPoints are used to request upgrades.

## Sources and related guides

The raw dictionaries are the source for the class tables and PlusPoints costs on this page.

- [Hidden inventory classes](../../config/fare_classes.json)
- [Revenue classes and upgrade costs](../../config/fare_classes_revenue.json)

For more context, see these guides.

- [Expert mode guide](../../static/guide.md)
- [Inventory guide](../inventory-guide.md)
- [Flight search](../flight-search.md)
- [Travel workflow](../travel-workflow.md)
- [Cleared project overview](../../README.md)
