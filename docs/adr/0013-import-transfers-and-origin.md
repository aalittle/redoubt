# ADR 0013: Import pairs only transfers that say so, and never mixes real and synthetic data

Status: proposed (#13)

## Context

`redoubt import` (#13) is the path real bank exports take. Two of its choices go beyond what `docs/technical-design.md` section 2 said, and both protect an answer a person will rely on.

**Transfers.** The design paired an outflow in one account with an inflow of the same amount in another within three days, on amount and date alone. A paired row drops out of spending (`ask.transactions.spend` is 0 for it). So a $50 purchase on the card and an unrelated $50 deposit into chequing two days later would pair, and $50 of real spending would vanish from every answer with nothing on screen to show it: a silent wrong answer, the failure metric 2 gates on.

**Origin.** Rule 7 lets a cloud model see a household only when `data_origin = 'synthetic'`. A trigger stops a real household being marked synthetic, but nothing stopped real rows being imported into a household that was already synthetic, such as the demo household.

## Decision

1. A pair needs both sides to say they are a transfer: PAYMENT, TRANSFER, XFER or TFR in the description, as a whole word. With only one side, a bill "PAYMENT" from chequing would pair with a refund of the same amount on the card, hiding both. A pair also needs each side to have exactly one candidate and neither to be paired already; otherwise the importer pairs nothing and lists them all in its summary.
2. A file is `synthetic` only when its signed generator marker verifies for the profile used. The first import sets the household's origin. An import whose origin differs from the household's is refused, and nothing is written. Real and synthetic data never share a database; to try real data after the demo, start from a fresh database.

## Consequences

- A transfer where either description uses other words (for example an e-transfer between your own accounts labelled with a name) stays unpaired and counts as spending. That is the visible mistake, and the safer one: the amount is shown, and it can be fixed later by a proposal. The word list is in the finance pack and can grow.
- Which rows pair can depend on import order: a pair made by one import is never undone by the next. A later row that would have made it ambiguous is listed in the summary with the earlier pair's row, so the person can see it.
- "E-TRANSFER" matches TRANSFER. An e-transfer to a person pairs only if another account has an inflow of the same amount, within three days, that also says transfer or payment.
- A person who loaded the demo must reset the database before importing a real export. The refusal says why.
