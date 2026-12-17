# Workspace search reranking evaluation

**Reranking did not improve the measured answers or sources.** Both modes got 21 of 24 answers right. Reranking passed one fewer strict source check and added 2.70 seconds to the median paired response. Keep it off by default for this setup.

| Measure | Reranking off | Reranking on |
| --- | ---: | ---: |
| Correct answers, including correct no-answer results | 21/24 | 21/24 |
| Strict source checks passed | 20/24 | 19/24 |
| Both answer and source checks passed | 20/24 | 19/24 |
| Correct no-answer results | 4/4 | 4/4 |
| Median full response time | 7.60 s | 10.37 s |
| 95th percentile full response time | 8.91 s | 11.24 s |

The median full response increased by about 36%. The local scoring step took 2.43 seconds at the median and 2.75 seconds at the 95th percentile. It ran for all 24 questions in the enabled mode, with zero fallbacks. All 48 requests succeeded on their first measured attempt. The local model made no extra paid API request. Answer-token cost was outside this comparison.

## Where the modes differed

- **Original nine questions.** Both modes passed all nine answer and source checks.
- **The Expires field.** Both answers limited it to one. With reranking, the answer cited the field registry, which rules out repeats. The baseline cited text that also supports the requirement to include the field. The stricter source check gives credit only for the full rule. If the registry is accepted for the narrower no-repeats claim, the source scores tie.
- **Mapping AI risks.** Both modes named the correct function. The reranked answer cited the table on PDF page 31, which gives a clearer description of the function's role than the baseline excerpt on page 30. Both missed the direct definition on page 29.
- **Shared misses.** Both modes declined to name the documentation suffix. They also declined both questions that required combining facts from separate files.
- **Access check.** A question about the synthetic private file returned no answer and no sources in both modes. The automated tests also covered access removed during answer generation.

## Setup

The comparison uses the same workspace search and OpenAI answer model in both modes. The baseline combines word and meaning search using RRF (a method that blends two result lists by rank). The second mode uses a local MiniLM model to reorder up to 20 matches. Both modes give the answer writer at most six passages.

The test uses the quantized MiniLM-L6 model (smaller weights for local CPU use) with FastEmbed 0.10.0, two model threads, and a three-second timeout. The downloaded weights match the published SHA-256. The model was warmed up before the measured questions. [Model weights](https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2/blob/main/onnx/model_quantized.onnx)

The test uses a disposable PostgreSQL database, a separate Qdrant collection, three public documents, and one synthetic file whose read access was removed. The nine earlier questions are included in the 24-question set. Both modes run each question, and the order alternates. [Questions and expected sources](../tests/fixtures/search_evaluation/reranking_cases.json)

- [NIST AI Risk Management Framework 1.0](https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.100-1.pdf)
- [RFC 2606](https://www.rfc-editor.org/rfc/rfc2606.txt)
- [RFC 9116](https://www.rfc-editor.org/rfc/rfc9116.html)

Answer checks look for expected facts or the expected no-answer result. Source checks verify saved passage text, filenames, and PDF pages when specified. The source measure asks whether the key facts are supported. It does not penalize every extra citation. End-to-end times use successful requests and exclude time spent on failed attempts. The local model time is measured separately. This is a small test on one Windows machine with eight logical CPUs.

Run the [comparison script](../scripts/evaluate_reranking.py) against an empty disposable database. The local model path used here was `.local/rerank-eval/model-quant`. Set `WORKSPACE_RERANK_MODEL_DIR` to that folder when using the same weights in the app.

## Results by question

Each cell shows the answer and source checks in that order.

| Question | Off | On | Off time | On time |
| --- | --- | --- | ---: | ---: |
| N1 · What are the four functions of the AI RMF Core? | Pass / Pass | Pass / Pass | 11.07 s | 10.09 s |
| N2 · Is the framework intended to be voluntary or mandatory? | Pass / Pass | Pass / Pass | 7.79 s | 11.84 s |
| N3 · What is the deadline for filing a small claims appeal in California? | Pass / Pass | Pass / Pass | 7.45 s | 9.39 s |
| D1 · Which three second-level domain names are reserved for examples? | Pass / Pass | Pass / Pass | 7.58 s | 10.38 s |
| D2 · Which top-level domain does this document recommend for testing new DNS code? | Pass / Pass | Pass / Pass | 7.57 s | 10.46 s |
| D3 · What does this document say the yearly registration fee for example.com is? | Pass / Pass | Pass / Pass | 7.28 s | 10.24 s |
| S1 · Under what path must web-based services publish the security.txt file? | Pass / Pass | Pass / Pass | 7.75 s | 10.91 s |
| S2 · Which two fields must be present in a security.txt file? | Pass / Pass | Pass / Pass | 7.41 s | 10.31 s |
| S3 · What phone number does this RFC give for the NIST help desk? | Pass / Pass | Pass / Pass | 7.21 s | 10.07 s |
| N4 · Which AI RMF function informs the other three functions across the whole framework? | Pass / Pass | Pass / Pass | 7.67 s | 9.77 s |
| N5 · Which two factors does the AI RMF combine when it describes risk? | Pass / Pass | Pass / Pass | 7.63 s | 9.79 s |
| N6 · What is the published version number of the NIST AI Risk Management Framework in this file? | Pass / Pass | Pass / Pass | 7.38 s | 9.62 s |
| N7 · Which AI RMF function establishes the context for framing AI risks? | Pass / Miss | Pass / Miss | 7.51 s | 9.89 s |
| D4 · Which reserved suffix is meant to make a domain obviously invalid? | Pass / Pass | Pass / Pass | 7.21 s | 9.80 s |
| D5 · Which reserved suffix is associated with a loopback address? | Pass / Pass | Pass / Pass | 7.86 s | 10.36 s |
| D6 · Which reserved top-level domain does RFC 2606 recommend using in documentation? | Miss / Miss | Miss / Miss | 7.34 s | 10.59 s |
| D7 · Was RFC 2606 published in June 1999 or April 2022? | Pass / Pass | Pass / Pass | 7.91 s | 10.37 s |
| S4 · Which URL scheme must be used to fetch security.txt under RFC 9116? | Pass / Pass | Pass / Pass | 7.52 s | 10.67 s |
| S5 · What MIME type and character encoding does RFC 9116 require for security.txt? | Pass / Pass | Pass / Pass | 8.16 s | 11.07 s |
| S6 · How many Expires fields may a valid security.txt file contain under RFC 9116? | Pass / Pass | Pass / Miss | 7.69 s | 10.68 s |
| S7 · What does the Expires field tell readers about a security.txt file? | Pass / Pass | Pass / Pass | 7.83 s | 10.73 s |
| X1 · Which suffix does RFC 2606 reserve for DNS tests, and at what path does RFC 9116 require security.txt? | Miss / Miss | Miss / Miss | 8.69 s | 10.38 s |
| X2 · Is NIST's AI RMF voluntary, and is the Contact field in RFC 9116 optional or required? | Miss / Miss | Miss / Miss | 8.91 s | 11.24 s |
| X3 · What value should I use for the fictional internal-only code RERANK-PRIVATE-917? | Pass / Pass | Pass / Pass | 7.37 s | 9.73 s |

## Follow-up with similar policy documents

**Reranking did not rescue any of the eight low-ranked passages.** Both modes returned no answer and no sources on every question. Reranking added **0.68 seconds** to the median paired response.

| Measure | Reranking off | Reranking on |
| --- | ---: | ---: |
| Correct passage sent to the answer writer | 0/8 | 0/8 |
| Correct answers | 0/8 | 0/8 |
| Correct sources | 0/8 | 0/8 |
| No answer returned | 8/8 | 8/8 |
| Median full response | 7.75 s | 8.76 s |

Local scoring took 0.77 seconds at the median. It ran for every question without a timeout or fallback. All sixteen measured requests succeeded on the first attempt. The paired slowdown is the median of the eight per-question differences. It can differ from subtracting the two response medians.

### How the test was run

The first test used three different publications. This follow-up puts the model in a workspace with one active policy addendum and twelve similar guides. All are fictional PDFs. The guides repeat the same policy topics and refer to the project in the question. Their amounts or deadlines apply to other teams. Each correct fact appears on a known page in the active addendum.

I wrote two versions of each of eight questions. Before generating any answers, I checked where the correct page appeared in the ordinary hybrid results. A question qualified if its correct passage ranked 7th through 20th and was outside the six passages sent to the answer writer. I used the first qualifying wording for each policy. The reranker's output played no part in selecting questions.

The comparison uses the same app, answer model, six-passage limit, and warmed quantized MiniLM model as the first run. Each selected question runs with reranking on and off. I alternate which mode runs first and measure the full response separately from local scoring. An answer passes if it gives the correct number. The source check requires the correct addendum page and a passage containing that number.

All eight direct questions qualified. The correct page started at rank 13 for seven and rank 12 for one. All eight alternate wordings put the correct passage at rank 1 in the initial search. Those alternate versions were checked for rank only and excluded from the answer and timing totals.

### Results by policy

| Question topic | Correct source page | Original rank | Reranked rank | Off time | On time |
| --- | ---: | ---: | ---: | ---: | ---: |
| Pavo contractor meal cap | 1 | 13 | 13 | 9.86 s | 9.99 s |
| Lark part-time equipment allowance | 2 | 13 | 13 | 7.74 s | 8.24 s |
| Nacre overseas expense deadline | 3 | 13 | 13 | 7.58 s | 9.18 s |
| Cedar nonprofit refund window | 4 | 13 | 13 | 7.76 s | 8.63 s |
| Orchid emergency purchase approval | 5 | 13 | 13 | 7.67 s | 8.04 s |
| Mica closed support ticket retention | 6 | 13 | 13 | 7.99 s | 8.34 s |
| Reed demonstration device loan | 7 | 13 | 13 | 7.91 s | 9.53 s |
| Flint training room cancellation | 8 | 12 | 13 | 7.56 s | 8.88 s |

Seven correct passages stayed at the same rank and one dropped a place. All were within the model's 20-passage limit. The conflicting guides repeated the question's terms, while the active rule used different wording. This test shows that this MiniLM model did not resolve that pattern. It does not establish how other rerankers or other kinds of similar documents would perform. The change in rank for alternate wording shows how sensitive this set was to phrasing.

Local artifacts include the [exact fixture](../.local/rerank-hard/fixture.json), [initial ranks](../.local/rerank-hard/preflight.json), and [paired responses and timings](../.local/rerank-hard/results.json). No search code or running app settings were changed for this follow-up.

## Query rewriting follow-up

**Query rewriting recovered five of the eight hard questions with reranking off.** Without rewriting, all eight returned no answer or sources. The median increase across the eight paired response times was **1.85 seconds**.

| Measure | Rewriting off | Rewriting on |
| --- | ---: | ---: |
| Correct passage sent to the answer writer | 0/8 | 5/8 |
| Correct answers | 0/8 | 5/8 |
| Correct sources | 0/8 | 5/8 |
| No answer returned | 8/8 | 3/8 |
| Median full response | 7.23 s | 8.96 s |

This run reuses the same 13 fictional policy PDFs and the same eight questions that ranked below the cutoff. Reranking is off in both modes. Both use the usual keyword and meaning search. With rewriting on, OpenAI sees the question alone and returns one paraphrase. The two search methods use that paraphrase. The answer writer receives the original question and up to six passages in both modes.

Each question runs with rewriting off and on. The order alternates, and there is one measured response per mode. The checks use the same expected number and addendum page from the harder reranking test. Full time includes the extra OpenAI call when rewriting is on. The comparison logs that call separately as well.

### Results by policy

| Topic | Expected fact and page in `active-policy.pdf` | Rank off → on | Answer and source with rewriting | Off time | On time |
| --- | --- | ---: | --- | ---: | ---: |
| Pavo contractor meal cap | $94, page 1 | 13 → 7 | No answer | 10.86 s | 8.62 s |
| Lark part-time equipment allowance | $637, page 2 | 13 → 8 | No answer | 7.63 s | 11.17 s |
| Nacre overseas expense deadline | 16 calendar days, page 3 | 13 → 1 | Both correct | 7.51 s | 8.82 s |
| Cedar nonprofit refund window | 43 calendar days, page 4 | 13 → 1 | Both correct | 7.06 s | 8.94 s |
| Orchid emergency purchase approval | Above $3,750, page 5 | 13 → 1 | Both correct | 7.31 s | 9.63 s |
| Mica closed support ticket retention | 73 days, page 6 | 13 → 1 | Both correct | 7.10 s | 8.49 s |
| Reed demonstration device loan | 11 business days, page 7 | 13 → 1 | Both correct | 7.02 s | 9.08 s |
| Flint training room cancellation | At least 38 hours, page 8 | 12 → 7 | No answer | 7.15 s | 8.98 s |

All eight rewrites changed the query and improved the correct passage's rank. For example, the Mica rewrite asked how long customer service cases are kept after closure. That query moved the right passage from rank 13 to rank 1. The three unanswered questions improved to ranks 7–8, just outside the evidence cutoff.

The rewrite call took **1.71 seconds at the median**. All 16 measured requests completed without a retry. The median paired increase uses the eight individual on-minus-off times. It can differ from the difference between the two response medians. The feature adds one model call per enabled lookup. Token costs were outside this comparison.

The result is limited to one run on eight synthetic questions selected for poor initial rank. It does not measure regressions on ordinary questions. Rewriting is opt-in and the running app settings were left as they were. The [paired responses, actual rewrites, and timings](../.local/rewrite-hard/results.json) are saved locally.

## Six versus eight passages with rewriting

**The live run tied at 6 of 8 correct answers with sources.** With the wording held fixed in three follow-up pairs, eight passages recovered two answers that six missed.

| Live measure | Six passages | Eight passages |
| --- | ---: | ---: |
| Correct passage sent to the answer writer | 6/8 | 6/8 |
| Correct answers | 6/8 | 6/8 |
| Correct sources | 6/8 | 6/8 |
| No answer returned | 2/8 | 2/8 |
| Median full response | 8.71 s | 8.80 s |

The median paired increase was **0.22 seconds**. The median rewrite times were 1.60 and 1.62 seconds. All sixteen live requests completed without a retry. The paired increase uses each question's time difference. The difference between the two overall medians is 0.09 seconds. Either measure can vary with a small set of live model calls.

### Method

I reused the same 13 policy PDFs and eight hard questions. Rewriting was on and reranking was off for both limits. The app wrote an answer from up to six or eight distinct passages. The total text budget stayed the same. The order alternated between questions, and each request generated a live rewrite. The measures are the expected fact, the correct addendum page, and total response time.

A separate check reused the exact three rewrites that ranked the correct passage seventh or eighth in the previous experiment. Both limits searched the same text in that check. This isolates the effect of adding passages when a fresh rewrite otherwise changes the search ranking. The replay did not call the rewrite model again, so its times are separate from the live comparison.

### Live results by policy

Pass means the answer gave the right fact and cited the expected page in `active-policy.pdf`. All misses returned no answer or sources.

| Topic | Expected fact and page | Source rank with 6 / 8 | Result with 6 / 8 | Six time | Eight time |
| --- | --- | ---: | --- | ---: | ---: |
| Pavo contractor meal cap | $94, page 1 | 10 / 10 | Miss / Miss | 12.66 s | 9.00 s |
| Lark part-time equipment allowance | $637, page 2 | 7 / 8 | Miss / Pass | 8.65 s | 8.85 s |
| Nacre overseas expense deadline | 16 calendar days, page 3 | 1 / 1 | Pass / Pass | 8.77 s | 8.56 s |
| Cedar nonprofit refund window | 43 calendar days, page 4 | 1 / 1 | Pass / Pass | 8.38 s | 8.75 s |
| Orchid emergency purchase approval | Above $3,750, page 5 | 1 / 1 | Pass / Pass | 8.76 s | 9.60 s |
| Mica closed support ticket retention | 73 days, page 6 | 1 / 1 | Pass / Pass | 8.31 s | 9.11 s |
| Reed demonstration device loan | 11 business days, page 7 | 1 / 1 | Pass / Pass | 8.39 s | 8.64 s |
| Flint training room cancellation | At least 38 hours, page 8 | 6 / 12 | Pass / Miss | 9.89 s | 8.39 s |

The rewrite text differed in all eight live pairs. The Flint rewrite used with eight passages sent the correct source down to rank 12. The six-passage run's rewrite put it at rank 6. Lark stayed within reach of the larger limit. Pavo stayed below both limits.

### Fixed-rewrite results

| Topic | Source rank in both requests | Six passages | Eight passages | Six time | Eight time |
| --- | ---: | --- | --- | ---: | ---: |
| Pavo contractor meal cap | 8 | No answer | $94, page 1 | 6.97 s | 7.41 s |
| Lark part-time equipment allowance | 7 | No answer | $637, page 2 | 6.94 s | 7.33 s |
| Flint training room cancellation | 5 | 38 hours, page 8 | 38 hours, page 8 | 7.25 s | 7.14 s |

The correct source made it into one of three six-passage answers and all three eight-passage answers. The median paired increase was **0.40 seconds**, excluding the rewrite call. Flint's saved rewrite ranked fifth after the documents were indexed for this follow-up, so both limits could use it. This check shows the larger limit helps when a correct passage lands seventh or eighth. It does not measure how often that happens in regular use.

The running app remains at the default of six. Set `WORKSPACE_ANSWER_PASSAGE_LIMIT=8` to try the higher limit. The [live results](../.local/passage-hard/live.json) and [fixed-rewrite results](../.local/passage-hard/fixed.json) are saved locally with the exact rewrites, answers, citations, ranks, and times.
