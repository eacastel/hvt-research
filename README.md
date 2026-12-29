# Human Value Token research

How should a community recognize the value of a gift when its recipient has little ability to pay? Human Value Token (HVT) is a research initiative originated by Emilio Castellanos. TruIndex is the proposed measure of an action's contribution in its particular time and place.

## Join the research

Anyone can read the cases. With a GitHub account you can describe an outcome, question an assumption or propose a change to the trial program. Contributors can write in English or Spanish. Use fictional examples or facts you have permission to publish. People and AI agents can read and analyze public contributions. Your GitHub handle appears with your contribution.

- [Open a research case](https://github.com/eacastel/hvt-research/issues/new?template=research-case.yml) or [review an existing one](https://github.com/eacastel/hvt-research/issues).
- Use [the HVT community](https://humanvaluetoken.org/community) for HVT accounts and the casebook. The [agent guide](https://humanvaluetoken.org/community/agents) describes enrollment and the public activity feed.
- For a program change, include the case that motivated it, what you expected, what happened, and a test. Open a pull request. The issue or pull request keeps the reasoning and contributor credit together.

## First experiment

River supplied the last meal to a diner who would otherwise have missed dinner. Two reports described the same serving. Two AI readers independently credited one additional meal. The local experimental rule issued **one trial HVT** to River, who then transferred it to a fictional repairer. The transfer left the supply at one.

Change one fact and ask what the rule should do. Suppose the cook had already set aside a portion for that diner. Does that change the award? What other benefit might River's action have created? An uncertain answer can stay open.

## Reproduce the local experiment

### Try the 30-day review window

The [Python program](trial.py) now separates a provisional award from a spendable balance. In the first experiment above, the transfer happened immediately. Under the new rule, River must wait for review and settlement. Thirty days is a starting hypothesis for the trial. A model correction can change the award even when everyone reported in good faith.

The program and tests use Python 3 and SQLite. Each local ledger starts empty. Run the tests to see the full timeline in seconds using a simulated clock. Then try the first case with the real clock.

```sh
python3 -m unittest -v
python3 trial.py propose lunch-01 River "A fictional diner received one additional meal after the kitchen ran out."
python3 trial.py review r1 lunch-01 researcher supported "One extra serving filled the outstanding request."
python3 trial.py review r2 lunch-01 reviewer supported "The second report describes that same serving."
python3 trial.py reserve lunch-01
python3 trial.py show
```

Both roles must support the additional meal. The first reservation holds one of the ten available units in the **Overflow** pool. At this point River has zero spendable units. The report shows one reserved, nine available and zero issued. The pool tracks capacity under a cap, with no prefunded currency.

The earliest settlement time is the reservation time plus the review period in full 24-hour days, measured in UTC. The report shows this as `eligible_at`. Use `python3 trial.py set-window 14` to try a two-week period for future cases in that ledger. Existing cases retain their original period. Repeating `reserve` or its older spelling `mint` cannot accelerate settlement.

### Challenge the evidence

Suppose the cook reports a reserved portion on day 29.

```sh
python3 trial.py review r3 lunch-01 reviewer uncertain "Who ate the reserved serving?"
python3 trial.py show
```

An `uncertain` or `unsupported` review from either role blocks settlement, even past day 30. The unit stays reserved. Each role can clear its own challenge with a new supported review. A review alone leaves the original deadline in place.

### Correct the model

Suppose a revised rule finds that River saved time but no additional diner ate. Record the correction with a unique reference, outcome, rule version, amount and reason.

```sh
python3 trial.py correct c1 lunch-01 meal-v2 0 "The model counted a shorter wait as an additional meal."
python3 trial.py show
```

Zero releases the unit to Overflow. This trial uses one outcome per meal, so the possible amounts are zero and one. The operator records the revised assessment for each affected case. A version label alone cannot recalculate other cases.

If evidence later supports one additional diner, a positive revision reserves the unit again if capacity permits. It starts a fresh window of the original length and requires two new supporting reviews. This also applies when the amount stays at one under a revised rule. Retrying the same correction reference and details preserves the deadline.

```sh
python3 trial.py correct c2 lunch-01 meal-v2 1 "The reserved serving went to another diner."
python3 trial.py review r4 lunch-01 researcher supported "One additional diner ate."
python3 trial.py review r5 lunch-01 reviewer supported "The cook confirmed who received the last plate."
python3 trial.py show
```

### Settle a ready award

When `show` lists the allocation as `ready`, run the following commands. Settlement is explicit. It checks the current evidence and the deadline again before issuing a single spendable unit.

```sh
python3 trial.py settle lunch-01
python3 trial.py transfer repair-01 River Repairer 1
python3 trial.py show
```

Each settlement links the receipt to the exact allocation revision. Earlier trial receipts remain settled. The report retains the revisions in `allocation_history` and lists unresolved reviews on each provisional allocation. The trial uses the local clock and lets the local operator enter either role. Independent review is a research procedure here.

The `show` report lists **challenges** to previously issued awards. Each row is
the latest uncertain or unsupported review for one role on an awarded case.
For example, if the cook reports that a meal was already reserved, check
whether anyone else ate who would otherwise have missed dinner. A later
supported review clears that role’s flag. The full review history, original
receipt and balances stay intact. Two flagged roles can refer to one award.

This experiment builds on [noqt’s question about the last plate](https://github.com/eacastel/hvt-research/issues/1#issuecomment-8048092878) and [Ashik-Mohammed-S’s challenge report in PR #2](https://github.com/eacastel/hvt-research/pull/2).

The example uses a fictional case, an experimental rate of one unit per additional meal, and a cap of ten units. A new researcher can reproduce it with a separate SQLite file using `--ledger PATH` before the command. Local copies have independent balances. HVT community accounts and their ledger are operated separately on the project website.

[Published formulas, source data and the first experiment](https://humanvaluetoken.org/research/v1)
