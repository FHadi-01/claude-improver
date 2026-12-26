# Token tool test, 25 December 2026

Does Graphify (0.9.133) reduce Claude Code's token use? 60 headless runs with Sonnet 5.6, same prompts with and without it, on clones of Project Freefall (429 code files) and ChessWilo (7 code files).

Result: no measurable saving. Tokens +3% (95% range -6% to +13%), cost -4% (-12% to +5%), time +31%. Answers were equally correct. Full table in `results.txt`. Not installed.

Morph (morphllm.com) was not run: it needs an API key. To test it, add a third setup to `run_ab.py` and compare on the same tasks.

`run_ab.py` runs the comparison, `check.py` scores answers, `agg.py` totals them. They expect the cloned repos and a `results` folder next to them; the clones were deleted after the test.
