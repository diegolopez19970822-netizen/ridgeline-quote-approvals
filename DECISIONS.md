# Decisions on unclear approval rules

`approval_rules.md` leaves 14 questions open. This file records the choice made for each one and the reason. Decision numbers are separate from the policy's own rule numbers, which are written as "policy rule N".

**Status:** *Build* means it is part of the first version. *Stub* means the choice is made, but the first version only marks the place for it and does not implement the behavior.

| # | Question | Choice | Reason | Status |
|---|---|---|---|---|
| 1 | In what order do the specialist and the manager or VP approve? | Specialist review, then manager or VP approval, then specialist final sign-off. If no manager or VP is needed, the review and the sign-off are one action. | It fits both policy statements: approval comes "after specialist review", and the specialist gives "final approval". | Build |
| 2 | Can the person who prepared a quote approve it? | No. A different specialist must approve it. That specialist can do both the review and the final sign-off. This is a setting. | A second person catches mistakes the preparer missed. | Build |
| 3 | Does an expired contract price stop routing? | Yes. The line uses list price and is held until a specialist checks it. | The customer may be expecting the old contract price. | Build |
| 4 | What if total stock is enough, but no single warehouse can fill the line? | Show a warning only. It is kept out of `specialist_review_flags` and does not hold the quote. | The order can still be filled from several warehouses, so there is no policy exception to review. | Build |
| 5 | What if there is some stock, but less than the quantity ordered? | Treat it like an out-of-stock line: a specialist decides before routing. | The order cannot be filled as written, so someone must choose to backorder, substitute or remove. | Build |
| 6 | What happens if a quote is edited after approval? | Lock the quote once it is approved. Later, allow edits and restart approval only if price, quantity or parts change. | The lock guarantees that what was approved is what gets sent. | Lock: Build. Editing: **Stub** |
| 7 | How is old data "confirmed"? | Either a specialist confirms it with a note, or a fresh reading replaces it. | Work can continue when fresh data is not available, and the audit trail shows who confirmed it. | Build |
| 8 | What if the stock API is still down after retries? | Add "stock unavailable after retries" to `specialist_review_flags` and still calculate the price and approver. The specialist must add a note saying they checked the stock before approving. | An outage should not stop the calculation, but a person must still confirm the stock. | Build |
| 9 | What if the backup approver is also away, or there is no backup? | Follow the backup chain. If nobody is available, hold the quote and send an alert. | A quote should never wait unnoticed or go out without its required approval. | Build |
| 10 | Who approves if the discount is over 25% and the total is $25,000 or more? | The VP of Sales only. | The highest approval level covers the lower one. | Build |
| 11 | What if the same RFQ arrives with different lines or a different discount? | Same RFQ and same lines within 24 hours is a duplicate, even if the discount changed. Link it to the original. Different lines make a new quote. | It follows policy rule 11 exactly, and the link means nothing is lost. | Build |
| 12 | What happens when an approver rejects a quote? | Return it to the specialist with a required reason. | The specialist can fix the problem without starting over. | Build |
| 13 | What if prices or contracts change while a quote is waiting? | Before the final sign-off, confirm that each contract price used is still valid. If one isn't, stop the quote and flag it. Full repricing comes later. | A quote should not go out on a contract price that has expired. | Check: Build. Repricing: **Stub** |
| 14 | When is money rounded? | Round only the quote total, to the cent. Compare discounts unrounded. | Early rounding can move a quote into the wrong approval level: DQ-24107 is 15.376%, not 15%. | Build |

## Details

### Decision 1: approval order

Policy rule 1 says:

> **A person signs off on every quote before it is sent.** A quote specialist gives final approval on every quote, even when no manager approval is needed.

| Quote needs | Steps | `approver_id` |
|---|---|---|
| Specialist only | One action: specialist review and sign-off | `null` |
| Manager or VP | 1. Specialist review. 2. Manager or VP approval. 3. Specialist final sign-off | The manager or VP, or their backup |

- The final sign-off is a config setting, **on by default**.
- `approver_id` never holds the specialist, even while the quote waits for the final sign-off.

### Decision 6: lock

- The lock starts when the manager or VP approves. For specialist-only quotes, it starts when the specialist approves.
- Parts, quantities, prices and the discount cannot change after that. The final sign-off can still be recorded.

### Decision 8: stock API down

- The specialist's stock note is required to complete the specialist review, so it is in place before the quote goes to a manager or VP.
- If the check shows a part is out of stock or not found, policy rule 9 applies: the specialist chooses to backorder, substitute or remove it.

### Decision 11: duplicates

- A duplicate is saved and linked to the original draft, but it does not create a second approval request.
- If its discount differs from the original, the difference is recorded so a specialist can see it. The original's discount does not change.

### Decision 13: contract price check

- The check runs just before the final sign-off. For specialist-only quotes, that is just before the single review and sign-off action. If the final sign-off is turned off, it runs before the last approval.
- It covers only lines priced from a contract. A stopped quote cannot be approved or sent.

## Known limits of the first version

- **Decision 6:** an approved quote cannot be edited. A correction needs a new draft.
- **Decision 13:** a stopped quote is not repriced automatically. Changes to list prices, and contracts that start while a quote is waiting, are not detected.
- **Decisions 6, 11 and 13 together:** a new draft with the same RFQ and the same lines counts as a duplicate for 24 hours. During that time, it cannot replace a locked or stopped quote.

## Questions for Ridgeline

1. **Decision 10:** if a quote is over 25% discount and also $25,000 or more, is the VP's approval enough, or must the regional manager approve too? Until answered, only the VP approves.
2. **Decisions 6, 11 and 13:** if the original quote was stopped or needs a correction, can a new draft with the same lines replace it within 24 hours? Until answered, the new draft counts as a duplicate.

## Remaining conflicts with `approval_rules.md`

| Decision | Policy rule | Conflict | When it matters |
|---|---|---|---|
| 10 | "Who must approve" table | A quote over 25% and at $25,000 or more matches both the manager row and the VP row. Sending it only to the VP skips the manager. | Only if Ridgeline expects both approvals. None of the 10 sample drafts are affected. |
| 1 | Policy rule 1: the specialist gives "final approval" | None with the default setting. If the final sign-off is turned off, the manager or VP approves last. | Only if the setting is turned off. |

The other decisions do not conflict. Decisions 2, 3 and 5 are stricter than the policy requires.
