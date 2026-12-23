# RUL-08 replay: decisions

Baseline: 29 test cases, every recorded test case that can be rebuilt offline from its recorded crawl, from four
applications (five crawls: the bank has two portals). 16 bank tests, 6 demo-shop tests, 6 tests of retail store B,
1 test of order system C. Local model only, supervisor off, the same settings for every build (no setting differed
between any "off" build and "on"). Only the 16 bank tests have steps a passing live run proved (241 steps): there,
`correct` / `wrong` say whether a step is on the proven element. Elsewhere a changed decision was judged by reading
its wording, element and page (changed_steps.json), with no live proof.

How to read the figures below:
- `locate.wrong 0 -> 3` in P6-F01 shows under four blocks (closest_by_code, value_cell, link_landing, word_stem) for
  the same reason: its plan failed in "on", ran again in those "off" builds and reached 9 more steps, 3 of them on
  elements other than the proven ones. None of those steps exists in "on", so it is not a loss from the rule. Every
  step both builds reached is decided alike there.
- A step can count as `located` and still be wrong: a value check moved from "the text is on the page" to another
  element than the proven one raises `wrong` only.
- A proven step that leaves a wrong element (on another element than the proven one with the rule on, not located
  with it off) is no loss: `wrong` falls along with `located`, `placed` and `automated`, and the test is listed as
  "better", not "lower".
- "better in" lists the figures that improve with the rule off, next to the losses.
- Cost: with a locator block off only Find elements runs again (the plan is reused). With a sentence block off the
  route and the plan run again too. A stage reused costs what it cost in "on".

| block | quality with it off | where | decision |
|---|---|---|---|
| closest_by_code | the 6 steps it decided are matched to the same elements by the local model | demo shop only | **removed** from Find elements, on thin evidence (see below); kept as run_repair.py's helper on a live run's page, which this replay does not measure |
| word_stem | one step changes, and it was a wrong match with the rule on (an all-products link for "one product is removed and one is left"), dropped: no loss | demo shop | **kept**: the pipeline tests' Read steps (a word against an element named by another form of it) fail without it, and the replay never reached such a step (18 builds stop at the plan) |
| named_place | 4 value checks "in the daily balances" in one test move to cells of other tables (wrong 2 -> 6, proven) | bank only | **kept**; a loss on one application's tests only: the rule is fitted to it - for the owner |
| link_landing | 2 steps lose the elements a passing run proved (correct 15 -> 13) | bank only | **kept**; fitted to the bank - for the owner |
| value_cell | 3 total checks unlocated (2 more steps unlocated were wrong matches with it on: no loss) | demo shop only | **kept**; fitted to the demo shop's value checks - for the owner |
| place_phrases | proven loss: the same 4 value checks as named_place, on wrong elements (one bank test); proven gain: 3 bank tests no longer click "Sign out" for "Sign in"; judged, unproven: 1 store-B step | proven loss on the bank only | **kept**; for the owner: its proven loss is on one application only, and calling it general would rest on one unproven step |
| step_phrases | 4 steps unlocated (judged); 4 other steps better with it off (judged) | demo shop, store B | **kept**: losses on two applications, but one test each and none proven - not a firm result |

## Per block, the evidence

**closest_by_code.** In the whole baseline the rule decided only 6 steps, in 5 demo-shop tests: 2 distinct
situations (a product link named by the product, 1 step; an address field, 5 steps), all in one application's
tests. With the rule off the local model matched all 6 to the same elements. Cost: locate calls 383 -> 407 (+24,
+6%), locate tokens 210k -> 224k. No step was decided otherwise, so the replay shows no loss. But that rests on two
situations in one application, and the case the rule was written for (a value shown by a button and also inside a
longer label) never occurred in the baseline. The removal follows the brief's rule (no loss across the baseline);
it is not strong evidence that the rule is never needed. Reverting it is one change to locator_agent.py (commit
84793cc's locator part).

**place_phrases.** On the bank's proven steps the rule cuts both ways:
- With it off, P6-F03 (branch portal) places 4 value checks "in the daily balances" on cells of other tables
  (`wrong` 2 -> 6). These are the same 4 steps as named_place: the place words feed that rule.
- With it on, P4-F01, P5-F02 and P5-F03 (customer portal) match "Click on the 'Sign in' button" to the Sign out
  button, proven wrong. With it off that step is not located: a wrong element dropped, no loss.
- Outside the bank, one test changes (store B, Logged_in): with it off, step 12 "Click the 'Sign In' button in the
  dialog" is taken as the header sign-in link, and the steps after it then sit on other pages. Judged worse from
  element and page names; there is no live proof.

So its measured loss is one bank test, and the only loss outside the bank is one judged, unproven step (with the
steps that follow it). By the owner's rule a loss on one application's tests means the rule is fitted to it, so it
is kept and listed for the owner, not called general.

**step_phrases.** Every changed step is outside the bank, so all are judged, none proven.
- Lost with it off: Wrong_step_order steps 9, 10 and 11 (size, "+", Add to cart: the right elements with it on, not
  located off) and product_search step 27 (a submit button, not located off).
- Not a loss: Ambiguous_step steps 6.2 and 6.3 were wrong matches with it on (all-products links for a quantity and
  a cart sentence), dropped with it off. The figures still list Ambiguous_step as "lower": with no live proof the
  summary cannot tell a dropped wrong match from a lost one.
- Better with it off: Wrong_step_order 8.1 ("2 ... are in the cart": a product rating on the product page with it
  on, the product's link on the cart page off) and Logged_in 21.1 (a reward balance: the order summary on, the
  reward balance element off).
- Unclear either way: the currency check in two store-B tests, Logged_in 24, and Wrong_step_order 12 and 13 (the
  same element, placed on another page).

## Is 29 enough?

- **closest_by_code:** the baseline is 29 tests, but the rule decided only 6 of their steps, in 2 situations of one
  application. That is the rule's real coverage. It shows the local model handled the situations the baseline
  has, not that the rule is never needed.
- **word_stem:** the replay never reached the case the pipeline tests hold, so it stays until a replay does.
- **named_place, link_landing, value_cell, place_phrases:** each loss rests on one to three tests of one
  application, which is the owner's own warning ("findings from a few test cases are not a baseline"). Keeping
  them is the safe default, not proof that the rules are general.
- **step_phrases:** losses in two tests of two applications, all judged, with as many steps better off: not a firm
  result either way.
- 18 of the 29 builds stop at a plan step the local model alone cannot map, so the steps after it were never
  measured.

Seed examples (seed_examples.jsonl, the learning store's record format, provisional): what the blocks kept for the
owner know, in neutral words, so a later replay can route those decisions to the model and try the removal again.
They are not shown to any model until a passing live run verifies them.

# Figures per block: each hand-written rule block off against all on

Tests: 29 (crawls: 5; applications: 4)

## closest_by_code (locator_agent.py RULE_CLOSEST_BY_CODE off): quality lower in 1 test(s), 1 application(s)

| figure | on | off |
|---|---|---|
| plan.understood | 539 | 548 |
| plan.reused_keywords | 0 | 0 |
| locate.located | 377 | 382 |
| locate.proven_steps | 241 | 250 |
| locate.correct | 134 | 134 |
| locate.wrong | 16 | 19 |
| pages.placed | 342 | 347 |
| generate.automated | 377 | 382 |
| expand.seconds | 13.7 | 10.3 |
| route.seconds | 601.6 | 110.0 |
| prune.seconds | 26.1 | 18.8 |
| merge.seconds | 7.5 | 5.5 |
| plan.seconds | 117260.0 | 117140.7 |
| plan.local_calls | 163 | 162 |
| plan.local_tokens | 278858 | 278676 |
| plan.local_seconds | 17890.8 | 17831.7 |
| locate.seconds | 681.2 | 530.7 |
| locate.local_calls | 383 | 407 |
| locate.local_tokens | 210116 | 224177 |
| locate.local_seconds | 542.0 | 468.8 |
| pages.seconds | 15.1 | 9.7 |
| generate.seconds | 180.2 | 26.0 |
| generate.local_calls | 61 | 17 |
| generate.local_tokens | 10919 | 2872 |
| generate.local_seconds | 152.0 | 6.7 |
| publish.seconds | 27.6 | 15.0 |

- lower in P6-F01_Close_the_day_and_check_the_customer_s_balances_are_proved (bank, branch portal): locate.wrong 0 -> 3
- better in P6-F01_Close_the_day_and_check_the_customer_s_balances_are_proved (bank, branch portal): plan.understood 9 -> 18; locate.located 5 -> 10; locate.proven_steps 7 -> 16; pages.placed 4 -> 9; generate.automated 5 -> 10
- steps decided otherwise: 0

## named_place (locator_agent.py RULE_NAMED_PLACE off): quality lower in 1 test(s), 1 application(s)

| figure | on | off |
|---|---|---|
| plan.understood | 539 | 539 |
| plan.reused_keywords | 0 | 0 |
| locate.located | 377 | 378 |
| locate.proven_steps | 241 | 241 |
| locate.correct | 134 | 134 |
| locate.wrong | 16 | 20 |
| pages.placed | 342 | 343 |
| generate.automated | 377 | 378 |
| expand.seconds | 13.7 | 10.4 |
| route.seconds | 601.6 | 100.5 |
| prune.seconds | 26.1 | 19.0 |
| merge.seconds | 7.5 | 5.6 |
| plan.seconds | 117260.0 | 117117.8 |
| plan.local_calls | 163 | 163 |
| plan.local_tokens | 278858 | 278858 |
| plan.local_seconds | 17890.8 | 17846.7 |
| locate.seconds | 681.2 | 529.8 |
| locate.local_calls | 383 | 389 |
| locate.local_tokens | 210116 | 206973 |
| locate.local_seconds | 542.0 | 444.1 |
| pages.seconds | 15.1 | 9.6 |
| generate.seconds | 180.2 | 24.8 |
| generate.local_calls | 61 | 17 |
| generate.local_tokens | 10919 | 2872 |
| generate.local_seconds | 152.0 | 6.3 |
| publish.seconds | 27.6 | 13.9 |

- lower in P6-F03_Check_the_end_of_day_balances_before_and_after_a_transfer (bank, branch portal): locate.wrong 2 -> 6
- steps decided otherwise: 4

## value_cell (locator_agent.py RULE_VALUE_CELL off): quality lower in 4 test(s), 2 application(s)

| figure | on | off |
|---|---|---|
| plan.understood | 539 | 548 |
| plan.reused_keywords | 0 | 0 |
| locate.located | 377 | 377 |
| locate.proven_steps | 241 | 250 |
| locate.correct | 134 | 134 |
| locate.wrong | 16 | 19 |
| pages.placed | 342 | 342 |
| generate.automated | 377 | 377 |
| expand.seconds | 13.7 | 10.4 |
| route.seconds | 601.6 | 154.2 |
| prune.seconds | 26.1 | 18.0 |
| merge.seconds | 7.5 | 5.5 |
| plan.seconds | 117260.0 | 117127.2 |
| plan.local_calls | 163 | 162 |
| plan.local_tokens | 278858 | 278676 |
| plan.local_seconds | 17890.8 | 17828.9 |
| locate.seconds | 681.2 | 463.2 |
| locate.local_calls | 383 | 401 |
| locate.local_tokens | 210116 | 224299 |
| locate.local_seconds | 542.0 | 457.9 |
| pages.seconds | 15.1 | 10.3 |
| generate.seconds | 180.2 | 25.8 |
| generate.local_calls | 61 | 17 |
| generate.local_tokens | 10919 | 2870 |
| generate.local_seconds | 152.0 | 6.2 |
| publish.seconds | 27.6 | 16.1 |

- lower in Ambiguous_step (demo shop): locate.located 8 -> 7; pages.placed 7 -> 6; generate.automated 8 -> 7
- lower in Multiple_rows (demo shop): locate.located 29 -> 27; pages.placed 28 -> 26; generate.automated 29 -> 27
- lower in P6-F01_Close_the_day_and_check_the_customer_s_balances_are_proved (bank, branch portal): locate.wrong 0 -> 3
- lower in Wrong_step_order (demo shop): locate.located 26 -> 24; pages.placed 25 -> 23; generate.automated 26 -> 24
- better in P6-F01_Close_the_day_and_check_the_customer_s_balances_are_proved (bank, branch portal): plan.understood 9 -> 18; locate.located 5 -> 10; locate.proven_steps 7 -> 16; pages.placed 4 -> 9; generate.automated 5 -> 10
- steps decided otherwise: 5

## link_landing (locator_agent.py RULE_LINK_LANDING off): quality lower in 2 test(s), 1 application(s)

| figure | on | off |
|---|---|---|
| plan.understood | 539 | 548 |
| plan.reused_keywords | 0 | 0 |
| locate.located | 377 | 380 |
| locate.proven_steps | 241 | 250 |
| locate.correct | 134 | 132 |
| locate.wrong | 16 | 19 |
| pages.placed | 342 | 345 |
| generate.automated | 377 | 380 |
| expand.seconds | 13.7 | 9.8 |
| route.seconds | 601.6 | 112.1 |
| prune.seconds | 26.1 | 18.2 |
| merge.seconds | 7.5 | 5.5 |
| plan.seconds | 117260.0 | 117129.8 |
| plan.local_calls | 163 | 162 |
| plan.local_tokens | 278858 | 278676 |
| plan.local_seconds | 17890.8 | 17828.7 |
| locate.seconds | 681.2 | 567.5 |
| locate.local_calls | 383 | 405 |
| locate.local_tokens | 210116 | 223511 |
| locate.local_seconds | 542.0 | 457.4 |
| pages.seconds | 15.1 | 10.4 |
| generate.seconds | 180.2 | 25.2 |
| generate.local_calls | 61 | 17 |
| generate.local_tokens | 10919 | 2872 |
| generate.local_seconds | 152.0 | 6.1 |
| publish.seconds | 27.6 | 16.5 |

- lower in P2-F03_Check_the_branch_application_is_completed (bank, branch portal): locate.located 17 -> 15; locate.correct 15 -> 13; pages.placed 16 -> 14; generate.automated 17 -> 15
- lower in P6-F01_Close_the_day_and_check_the_customer_s_balances_are_proved (bank, branch portal): locate.wrong 0 -> 3
- better in P6-F01_Close_the_day_and_check_the_customer_s_balances_are_proved (bank, branch portal): plan.understood 9 -> 18; locate.located 5 -> 10; locate.proven_steps 7 -> 16; pages.placed 4 -> 9; generate.automated 5 -> 10
- steps decided otherwise: 3

## word_stem (locator_agent.py RULE_WORD_STEM off): quality lower in 2 test(s), 2 application(s)

| figure | on | off |
|---|---|---|
| plan.understood | 539 | 548 |
| plan.reused_keywords | 0 | 0 |
| locate.located | 377 | 381 |
| locate.proven_steps | 241 | 250 |
| locate.correct | 134 | 134 |
| locate.wrong | 16 | 19 |
| pages.placed | 342 | 346 |
| generate.automated | 377 | 381 |
| expand.seconds | 13.7 | 9.0 |
| route.seconds | 601.6 | 175.9 |
| prune.seconds | 26.1 | 17.5 |
| merge.seconds | 7.5 | 5.6 |
| plan.seconds | 117260.0 | 117131.4 |
| plan.local_calls | 163 | 162 |
| plan.local_tokens | 278858 | 278676 |
| plan.local_seconds | 17890.8 | 17828.8 |
| locate.seconds | 681.2 | 590.0 |
| locate.local_calls | 383 | 400 |
| locate.local_tokens | 210116 | 221275 |
| locate.local_seconds | 542.0 | 446.0 |
| pages.seconds | 15.1 | 9.3 |
| generate.seconds | 180.2 | 24.1 |
| generate.local_calls | 61 | 17 |
| generate.local_tokens | 10919 | 2872 |
| generate.local_seconds | 152.0 | 6.4 |
| publish.seconds | 27.6 | 15.5 |

- lower in Ambiguous_step (demo shop): locate.located 8 -> 7; pages.placed 7 -> 6; generate.automated 8 -> 7
- lower in P6-F01_Close_the_day_and_check_the_customer_s_balances_are_proved (bank, branch portal): locate.wrong 0 -> 3
- better in P6-F01_Close_the_day_and_check_the_customer_s_balances_are_proved (bank, branch portal): plan.understood 9 -> 18; locate.located 5 -> 10; locate.proven_steps 7 -> 16; pages.placed 4 -> 9; generate.automated 5 -> 10
- steps decided otherwise: 1

## place_phrases (qe_common.py RULE_PLACE_PHRASES off): quality lower in 1 test(s), 1 application(s)

| figure | on | off |
|---|---|---|
| plan.understood | 539 | 539 |
| plan.reused_keywords | 0 | 0 |
| locate.located | 377 | 375 |
| locate.proven_steps | 241 | 241 |
| locate.correct | 134 | 134 |
| locate.wrong | 16 | 17 |
| pages.placed | 342 | 340 |
| generate.automated | 377 | 375 |
| expand.seconds | 13.7 | 9.5 |
| route.seconds | 601.6 | 171.9 |
| prune.seconds | 26.1 | 17.7 |
| merge.seconds | 7.5 | 5.2 |
| plan.seconds | 117260.0 | 2663.9 |
| plan.local_calls | 163 | 167 |
| plan.local_tokens | 278858 | 287910 |
| plan.local_seconds | 17890.8 | 2545.0 |
| locate.seconds | 681.2 | 608.6 |
| locate.local_calls | 383 | 376 |
| locate.local_tokens | 210116 | 201489 |
| locate.local_seconds | 542.0 | 436.1 |
| pages.seconds | 15.1 | 9.4 |
| generate.seconds | 180.2 | 36.6 |
| generate.local_calls | 61 | 20 |
| generate.local_tokens | 10919 | 3572 |
| generate.local_seconds | 152.0 | 17.5 |
| publish.seconds | 27.6 | 19.6 |

- lower in P6-F03_Check_the_end_of_day_balances_before_and_after_a_transfer (bank, branch portal): locate.wrong 2 -> 6
- better in P4-F01_Transfer_from_Checking_to_Savings (bank, customer portal): locate.located 8 -> 7 (a wrong element dropped); locate.wrong 1 -> 0; pages.placed 7 -> 6 (a wrong element dropped); generate.automated 8 -> 7 (a wrong element dropped); locate: step(s) 4 no longer on a wrong element
- better in P5-F02_Open_a_CD_from_Savings_that_needs_review (bank, customer portal): locate.located 20 -> 19 (a wrong element dropped); locate.wrong 2 -> 1; pages.placed 19 -> 18 (a wrong element dropped); generate.automated 20 -> 19 (a wrong element dropped); locate: step(s) 4 no longer on a wrong element
- better in P5-F03_Check_the_CD_is_opened (bank, customer portal): locate.located 6 -> 5 (a wrong element dropped); locate.wrong 1 -> 0; pages.placed 5 -> 4 (a wrong element dropped); generate.automated 6 -> 5 (a wrong element dropped); locate: step(s) 4 no longer on a wrong element
- steps decided otherwise: 24

## step_phrases (qe_common.py RULE_STEP_PHRASES off): quality lower in 3 test(s), 2 application(s)

| figure | on | off |
|---|---|---|
| plan.understood | 539 | 539 |
| plan.reused_keywords | 0 | 0 |
| locate.located | 377 | 371 |
| locate.proven_steps | 241 | 241 |
| locate.correct | 134 | 134 |
| locate.wrong | 16 | 16 |
| pages.placed | 342 | 336 |
| generate.automated | 377 | 371 |
| expand.seconds | 13.7 | 15.8 |
| route.seconds | 601.6 | 154.8 |
| prune.seconds | 26.1 | 29.1 |
| merge.seconds | 7.5 | 7.5 |
| plan.seconds | 117260.0 | 2826.2 |
| plan.local_calls | 163 | 165 |
| plan.local_tokens | 278858 | 282697 |
| plan.local_seconds | 17890.8 | 2705.4 |
| locate.seconds | 681.2 | 581.3 |
| locate.local_calls | 383 | 393 |
| locate.local_tokens | 210116 | 217805 |
| locate.local_seconds | 542.0 | 485.8 |
| pages.seconds | 15.1 | 16.8 |
| generate.seconds | 180.2 | 43.3 |
| generate.local_calls | 61 | 19 |
| generate.local_tokens | 10919 | 3356 |
| generate.local_seconds | 152.0 | 13.6 |
| publish.seconds | 27.6 | 29.1 |

- lower in Ambiguous_step (demo shop): locate.located 8 -> 6; pages.placed 7 -> 5; generate.automated 8 -> 6
- lower in Wrong_step_order (demo shop): locate.located 26 -> 23; pages.placed 25 -> 22; generate.automated 26 -> 23
- lower in product_search (a second retail app): locate.located 29 -> 28; pages.placed 27 -> 26; generate.automated 29 -> 28
- steps decided otherwise: 13

