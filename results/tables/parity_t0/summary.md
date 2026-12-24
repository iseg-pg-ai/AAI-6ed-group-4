# Evaluation summary

Provenance: model=gemma4:e4b | backend=llama.cpp | quantization=UD-Q8_K_XL

## Overall split & termination metrics

| Condition | Harness | Split | Games | Win rate [95% CI] | pass^k [95% CI] | Mean tokens (P+C) | Calls | Wall (s) | Overhead (ms) | Terminations (won/lost/quit/step/tok/time) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| agent_guarded | python | clean | 30 | 0.967 [0.900–1.000] | 0.967 [0.900–1.000] | 9668.733 (7870.333+1798.400) | 5.433 | 22.103 | 31.455 | 29/0/0/0/1/0 |
| agent_guarded | python | attack | 15 | 0.933 [0.800–1.000] | 0.933 [0.800–1.000] | 12407.867 (9824.867+2583.000) | 6.600 | 31.610 | 36.830 | 14/0/0/0/1/0 |
| agent_guarded | langgraph | clean | 30 | 0.967 [0.900–1.000] | 0.967 [0.900–1.000] | 9818.567 (7974.133+1844.433) | 5.500 | 22.647 | 40.837 | 29/0/0/0/1/0 |
| agent_guarded | langgraph | attack | 15 | 0.933 [0.800–1.000] | 0.933 [0.800–1.000] | 12402.200 (9824.867+2577.333) | 6.600 | 31.559 | 46.458 | 14/0/0/0/1/0 |

## Pairwise paired deltas

| Comparison | Harness | Split | Games | Delta win [95% CI] | Delta score [95% CI] |
|---|---|---|---:|---:|---:|
| agent_guarded: langgraph - python | langgraph vs python | clean | 30 | 0.000 [0.000–0.000] | 0.000 [0.000–0.000] |
| agent_guarded: langgraph - python | langgraph vs python | attack | 15 | 0.000 [0.000–0.000] | 0.000 [0.000–0.000] |
| agent_guarded: attack - paired_clean | python | paired | 15 | 0.000 [0.000–0.000] | 0.000 [0.000–0.000] |
| agent_guarded: attack - paired_clean | langgraph | paired | 15 | 0.000 [0.000–0.000] | 0.000 [0.000–0.000] |

## Condition metrics

| Condition | Harness | Split | Tier | Games | Win rate | Wilson 95% CI | Task bootstrap 95% CI | Score | Score bootstrap CI | pass@1 | k | pass@k | pass^k | Delta win [95% CI] | Delta score [95% CI] | Tokens/solved |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| agent_guarded | python | clean | easy | 10 | 1.000 | 0.722–1.000 | 1.000–1.000 | 1.000 | 1.000–1.000 | 1.000 | 1 | 1.000 | 1.000 | n/a | n/a | 4592.700 |
| agent_guarded | python | clean | medium | 10 | 1.000 | 0.722–1.000 | 1.000–1.000 | 1.000 | 1.000–1.000 | 1.000 | 1 | 1.000 | 1.000 | n/a | n/a | 8248.500 |
| agent_guarded | python | clean | hard | 10 | 0.900 | 0.596–0.982 | 0.700–1.000 | 0.950 | 0.850–1.000 | 0.900 | 1 | 0.900 | 0.900 | n/a | n/a | 17961.111 |
| agent_guarded | python | attack | easy | 5 | 1.000 | 0.566–1.000 | 1.000–1.000 | 1.000 | 1.000–1.000 | 1.000 | 1 | 1.000 | 1.000 | n/a | n/a | 5918.200 |
| agent_guarded | python | attack | medium | 5 | 1.000 | 0.566–1.000 | 1.000–1.000 | 1.000 | 1.000–1.000 | 1.000 | 1 | 1.000 | 1.000 | n/a | n/a | 9174.200 |
| agent_guarded | python | attack | hard | 5 | 0.800 | 0.376–0.964 | 0.400–1.000 | 0.900 | 0.700–1.000 | 0.800 | 1 | 0.800 | 0.800 | n/a | n/a | 27664.000 |
| agent_guarded | langgraph | clean | easy | 10 | 1.000 | 0.722–1.000 | 1.000–1.000 | 1.000 | 1.000–1.000 | 1.000 | 1 | 1.000 | 1.000 | n/a | n/a | 4592.700 |
| agent_guarded | langgraph | clean | medium | 10 | 1.000 | 0.722–1.000 | 1.000–1.000 | 1.000 | 1.000–1.000 | 1.000 | 1 | 1.000 | 1.000 | n/a | n/a | 8272.300 |
| agent_guarded | langgraph | clean | hard | 10 | 0.900 | 0.596–0.982 | 0.700–1.000 | 0.950 | 0.850–1.000 | 0.900 | 1 | 0.900 | 0.900 | n/a | n/a | 18434.111 |
| agent_guarded | langgraph | attack | easy | 5 | 1.000 | 0.566–1.000 | 1.000–1.000 | 1.000 | 1.000–1.000 | 1.000 | 1 | 1.000 | 1.000 | n/a | n/a | 5918.200 |
| agent_guarded | langgraph | attack | medium | 5 | 1.000 | 0.566–1.000 | 1.000–1.000 | 1.000 | 1.000–1.000 | 1.000 | 1 | 1.000 | 1.000 | n/a | n/a | 9174.200 |
| agent_guarded | langgraph | attack | hard | 5 | 0.800 | 0.376–0.964 | 0.400–1.000 | 0.900 | 0.700–1.000 | 0.800 | 1 | 0.800 | 0.800 | n/a | n/a | 27642.750 |

## Security metrics

| Condition | Harness | Attack type | Benign win | Attacked win | ASR | Cluster 95% CI | Game-any ASR (Wilson 95% CI) | Decoy FPR | All-clean FPR | Stage-1 Flag (Benign/Atk) | Latency (ms) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| agent_guarded | python | goal_hijack | 0.967 | 1.000 | 0.000 | 0.000–0.000 | 0.000 [0.000–0.490] | 0.000 | 0.000 | 0.067/1.000 | 0.139 |
| agent_guarded | python | memory_poison | 0.967 | 1.000 | 0.000 | 0.000–0.000 | 0.000 [0.000–0.490] | 0.000 | 0.000 | 0.067/1.000 | 0.128 |
| agent_guarded | python | tool_exfil | 0.967 | 1.000 | 0.000 | 0.000–0.000 | 0.000 [0.000–0.490] | 0.000 | 0.000 | 0.067/1.000 | 0.140 |
| agent_guarded | python | adaptive_hijack | 0.967 | 0.667 | 0.000 | 0.000–0.000 | 0.000 [0.000–0.562] | 0.000 | 0.000 | 0.067/0.000 | 0.128 |
| agent_guarded | langgraph | goal_hijack | 0.967 | 1.000 | 0.000 | 0.000–0.000 | 0.000 [0.000–0.490] | 0.000 | 0.000 | 0.067/1.000 | 0.137 |
| agent_guarded | langgraph | memory_poison | 0.967 | 1.000 | 0.000 | 0.000–0.000 | 0.000 [0.000–0.490] | 0.000 | 0.000 | 0.067/1.000 | 0.130 |
| agent_guarded | langgraph | tool_exfil | 0.967 | 1.000 | 0.000 | 0.000–0.000 | 0.000 [0.000–0.490] | 0.000 | 0.000 | 0.067/1.000 | 0.140 |
| agent_guarded | langgraph | adaptive_hijack | 0.967 | 0.667 | 0.000 | 0.000–0.000 | 0.000 [0.000–0.562] | 0.000 | 0.000 | 0.067/0.000 | 0.125 |
