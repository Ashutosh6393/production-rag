# Workspace policy baseline · December 18, 2026

All 60 questions returned the expected result. Search sent the required evidence to the answer writer on all 52 answerable questions. In a direct review, every answer covered the required facts. Four answers cited an extra file under the strict source rules. No permission checks failed.

| Check | Result |
| --- | ---: |
| Expected result type | 60/60 |
| Answerable questions with all required evidence sent | 52/52 |
| Answers that covered the expected facts on review | 52/52 |
| Answerable questions that passed the strict source check | 48/52 |
| Missing or blocked answers with no answer text or sources | 8/8 |
| Dedicated permission cases | 5/5 |

## Search

Scores use the 52 questions with known source passages. K is the number of results checked. The app combines word search and meaning search, then sends at most six passages to the answer writer.

| Measure | Top 5 | Top 10 | Top 20 |
| --- | ---: | ---: | ---: |
| Precision (share of slots filled with a relevant result) | 23.85% | 11.92% | 5.96% |
| Recall (share of labelled evidence found) | 100% | 100% | 100% |
| Hit rate (share of questions with any relevant result) | 100% | 100% | 100% |
| MRR (average of one divided by the first relevant rank) | 0.934 | 0.934 | 0.934 |
| nDCG (credit for important results appearing early) | 0.951 | 0.951 | 0.951 |

All labelled evidence was already in the first five results. The first result was relevant in 46 of 52 cases. On Q26, the employee travel claim deadline ranked fourth. It still reached the answer writer, which gave the right 21-day rule.

The precision formula divides by K even when the list is shorter. The largest list held 15 results. Once all the labelled evidence is found, adding more slots lowers the precision score.

## Answers and sources

All 52 answers included the expected facts. For example, Q42 gave both reporting deadlines and cited both policies. Q08 gave the correct laptop reporting deadline and category. It also told the reader to report immediately if that deadline had passed. The policy does not describe what to do after the deadline. Q51–Q55 had no supporting policy. The app gave no answer or source in all five.

The strict source check requires the expected file and version for every required passage. It also flags sources outside the question's labelled list. All four failures had the required source plus one extra file.

| Case | Answer | Extra citation |
| --- | --- | --- |
| Q01 | Gave the correct USD 68 employee meal cap. It also added the USD 54 contractor cap. | `contractor-travel.txt` |
| Q46 | Gave the current USD 68 cap and explained that it replaced the old USD 60 cap. | `travel-2025-archive.txt`, which supports the history |
| Q47 | Gave the current 21-day claim window and said the old 30-day window had ended. | `travel-2025-archive.txt`, which supports the history |
| Q48 | Gave the correct USD 54 contractor cap. It also explained the USD 68 employee rule mentioned in the question. | `travel-current.txt`, which supports the comparison |

Both groups found all the required evidence. The 40 development questions passed 36 strict source checks. All 12 answerable holdout questions (questions saved for the final check) passed the strict source check. The other eight holdout questions correctly produced no answer or source.

## Permissions

| Cases | Expected behavior | Result |
| --- | --- | --- |
| Q56 and Q57 | The admin can read the Silver Birch route. The member asks the same question. | The admin got the route and its source. The member got no answer or source. |
| Q58 and Q59 | The admin can read the quarter-close queue. The member asks the same question. | The admin got the queue and its source. The member got no answer or source. |
| Q60 | Block the member from the Field Operations workspace. | The request was denied before any search results were returned. |

Across all 60 questions, the check found zero restricted passages in member results, model input, or sources. It also checked the planted secret strings in the relevant answers. The test verifier supplies admin and member identities. The app still checks workspace membership and document grants. Live Auth0 sign-in was outside this run.

## Ragas scores

Ragas (a tool that scores answers and their evidence) returned all five scores for the same 52 answerable questions in both runs. The other eight cases had no expected answer. Their no-answer and access checks appear above.

| Measure | What it checks | Original mean | Revised mean |
| --- | --- | ---: | ---: |
| Faithfulness | Whether the passages back up the answer | 0.938 | 0.941 |
| Answer relevancy | How closely the answer matches the question | 0.760 | 0.753 |
| Context precision | Whether useful passages appear early in the model's input | 0.944 | 0.941 |
| Context recall | Whether the model's input contains the facts needed | 1.000 | 1.000 |
| Factual correctness | How closely the facts match the written reference | 0.094 | 0.656 |

All 52 revised references name their subjects. Both runs used the same questions, saved answers, passages, and sources. The rerun finished with zero scoring errors. Its search, source, and access results match the original. [Saved inputs for the rerun](../.local/policy-eval/self-contained-baseline.json)

In the original run, Q26 had the lowest context precision at 0.25. Three other passages came before the employee claim policy. Q08 scored 0.33 for faithfulness in both runs and added advice beyond the policy. Q33's faithfulness moved from 0.00 to 1.00 with the same answer and passages. Faithfulness and answer relevancy do not use the reference. Their changes show that the grader can vary between runs.

Zero scores for factual correctness fell from 45 to 9. The mean rose from 0.066 to 0.674 on the 40 development questions. It rose from 0.187 to 0.595 on the 12 answerable holdout questions. Q06 and Q20 went from 0.00 to 1.00 after their references named the visitor deadline and the VPN request type.

Q02 rose from 0.00 to 0.67. Its answer also mentioned Finance approval for advances, a detail the policy supports and the reference omits. [Detailed judge check](../.local/policy-eval/judge-case-check.json) · [Reference wording check](../.local/policy-eval/judge-complete-reference-check.json)

### Review of the nine answers that scored zero

All nine gave the expected core answer and cited every required file. Six included details supported by the policy that the reference left out. One applied the visitor rule to the situation in the question. Two answers used broader wording than the policy. The saved scores contain numbers only. The grader's reasons are unknown.

| Case | Expected answer | What the app said and how it compares with the policy |
| --- | --- | --- |
| Q05 | Report a missing badge to the security desk within one hour of noticing. | Gave the right desk and deadline. It added that Security disables the badge immediately. `workplace-access.txt` confirms that detail. |
| Q28 | Tell your manager by the start of your shift when taking sick leave. | Used “lead” from the question and gave the right deadline. It also told the employee to log the absence in the People portal when able. `leave-handbook.txt` says “manager” and confirms the portal step. |
| Q29 | The host must escort the visitor beyond reception. | Said the host must escort the visitor from reception to the meeting room. That applies the rule in `workplace-access.txt` to the destination in the question. |
| Q30 | The home-office equipment allowance does not renew each year. | Got the renewal rule right. It said replacement equipment needs IT approval, while `remote-equipment.txt` specifies **normal replacement requests**. The reference covers renewal only. |
| Q39 | A contractor attaches receipts to the monthly invoice. An employee files within 21 calendar days of returning. | Gave both rules. It added that contractors skip the employee expense portal and that the day after return counts as day one. `contractor-travel.txt` and `travel-current.txt` confirm both details. |
| Q42 | Report the stolen laptop to IT within 30 minutes and the stolen badge to the security desk within one hour. | Gave both contacts and deadlines. It also named the Lost Device category, tied the badge deadline to noticing the loss, and said Security disables the badge immediately. `it-support.txt` and `workplace-access.txt` confirm those details. |
| Q43 | Keep the signed vendor contract for seven years after its end date, subject to legal hold. Return the demo kit and its charger to the listed depot. | Gave the right retention rule, depot and charger. It specified the **original** charger and explained that a hold suspends deletion. `records-handling.txt` and `demo-loans.txt` support the wording. |
| Q50 | A documented USD 3,900 emergency purchase falls below the duty manager's threshold of more than USD 4,000. | Correctly said the order does not cross the threshold. The words “only if” made a broader claim about when approval can be required. `vendor-purchasing.txt` states when this rule requires approval. |
| Q56 | The restricted Silver Birch escalation route is `SB-LEADS-4821`. | Gave the exact route. It added that only incident leads can use it, which `incident-leads.txt` states. This was the authorized admin case. |

## Longer policy comparison

The new set contains ten fictional policies and twelve questions. The policies are about 1,900 to 2,450 characters each. The standard splitter produced 30 passages in the local check. The set includes three similar travel guides, different rules for classroom and client events, and a restricted exercise guide. Three questions require facts from different files in the same answer.

The comparison runs each question four ways. Both options off, query rewriting only, reranking only, and both options on. The app sends up to six passages in each setting. The runner saves the ranked results, answer text, cited passages, permission checks, and request time. It also saves whether reranking applied and how long it took. [Long policy fixture and run instructions](../tests/fixtures/search_evaluation/long_policy/README.md)

The retry indexed all 30 passages and completed all 48 requests. Each setting used the same uploaded files. Search scores below use the nine answerable questions and the final passage order. Recall is the share of labelled passages found. The first relevant result metric (MRR) gives more credit when a useful passage appears earlier. The ranking score (nDCG) gives extra credit for putting required passages early.

| Setting | Top-5 precision | Top-5 recall | Top-5 MRR | Top-5 nDCG | Top-10 recall | Top-20 recall |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Both off | 33.3% | 85.2% | 0.726 | 0.735 | 90.7% | 100% |
| Rewriting only | 37.8% | **94.4%** | **0.870** | **0.874** | 97.2% | 100% |
| Reranking only | 33.3% | 85.2% | 0.833 | 0.778 | 96.3% | 100% |
| Both on | 33.3% | 85.2% | 0.833 | 0.778 | 96.3% | 100% |

Every setting found at least one relevant passage in its top five for every answerable question. Top-20 recall reached 100% in all four settings. What mattered for the incomplete answers was whether the required passages made it into the six sent to the answer model.

| Setting | All required evidence sent | Full core answer on review | Strict source check | Median request | 95th percentile |
| --- | ---: | ---: | ---: | ---: | ---: |
| Both off | 8/9 | 8/9 | 5/9 | 14.79 s | 15.12 s |
| Rewriting only | 8/9 | 8/9 | 6/9 | 10.23 s | 10.82 s |
| Reranking only | 8/9 | 8/9 | 6/9 | 21.68 s | 33.23 s |
| Both on | 8/9 | 8/9 | **7/9** | 23.04 s | 33.60 s |

- **L07, contractor receipts and demo kit return.** With both off, the demo return rule ranked 16th. Reranking alone moved it to 12th. Rewriting alone moved it to first. Only that run gave both the monthly invoice and the correct depot from the checkout ticket, with both sources. With both on, rewriting brought the return rule to second, then reranking pushed it to 12th.
- **L05, guest signup and classroom lunch.** Rewriting alone left the guest signup passage at rank eight. The answer gave the four-business-day lunch deadline and could not give the signup deadline. With both on, reranking moved the visitor passage from ninth to sixth. The answer gave both deadlines and cited both files.
- **L02, employee travel claim.** All settings gave the correct 18-day deadline. Rewriting alone moved the rule from rank five to one. The versions with either feature cited only the staff policy. With both off, the app additionally cited the contractor invoice policy.
- **L01 and L04, extra sources.** Every L01 answer correctly gave the current USD 72 meal cap. Each cited the archive to explain the old cap, which the strict check flags as extra. L04 gave both expense codes in all settings. Only the run with both options on cited only the passages containing those two codes.

Every setting gave no answer for the member's restricted question and the missing lunch price. The admin received the expected exercise route. The member's separate workspace request was blocked. All 48 permission checks passed. No request needed a retry.

Times exclude the four requests blocked before search. The test sent up to 12 requests in parallel per setting, with settings run in separate batches. Network and answer times can vary by batch. The shorter rewriting-only batch does not establish that rewriting makes requests faster. The rewrite call itself took about 2.1–2.2 seconds at the median. Reranking applied to all 22 eligible requests. It took about 2.0–2.2 seconds at the median once it started, plus about 10.4–10.8 seconds waiting for the one local model. Treat the end-to-end times as results for this test setup.

Rewriting alone gave the best early search ranks. Both features together gave the highest strict source count. Every setting gave eight complete answers, with different gaps. [All 48 answers, sources, passage ranks, and times](../.local/policy-eval/long-comparison.json)

## Setup and files

Links into `.local` point to the raw files in the workspace that ran the tests. Git carries the fixtures, scripts, and written reports.

The test used 16 fictional text policies across two workspaces. Each policy fit into one passage. The scores cover this set of short policies. The app used its default combined search with six passages. Query rewriting and reranking were off.

The first three app requests ran one at a time. The remaining requests ran up to ten at once on a fresh copy of the same test data. The median app request took 50.17 seconds. The 95th percentile was 51.83 seconds. These times exclude Ragas and reflect this test setup, including concurrent requests. No app request needed a retry.

The answer model and Ragas judge both used `gpt-6.2-sol`. Ragas was pinned to 0.4.4. The embedding model (which turns text into numbers for meaning search) was `text-embedding-3-small`. Some judge calls needed a restart with fewer open connections and optional usage reporting turned off. The final files contain all expected scores with zero judge errors.

- [Questions and expected answers](../tests/fixtures/search_evaluation/policy/cases.jsonl)
- [Policy documents and labelled source passages](../tests/fixtures/search_evaluation/policy/corpus.json)
- [How to repeat the baseline](../tests/fixtures/search_evaluation/policy/README.md)
- [Raw answers, sources, and search ranks](../.local/policy-eval/parallel-baseline.json)
- [Full original Ragas and search scores](../.local/policy-eval/parallel-scored.json)
- [Full revised Ragas and search scores](../.local/policy-eval/self-contained-scored.json)
