# Paperbrief: sample paper candidates (Phase 0)

Nadeem picks **one medical-adjacent** and **one psychology** paper from the lists below. The third sample is "Attention Is All You Need", which has a licence problem (section C).

Licences below were read from Europe PMC's licence field for each article (checked 13 Dec 2026) and, for the first one, from the PLOS article page text. Where a licence is CC BY or CC0, the paper may be redistributed and adapted (including bundled in the repo and shown in the app) with attribution for CC BY. **Page counts and exact reading difficulty were not measured in Phase 0.** Phase 1 should download the PDF, run the extractor and confirm it is not scanned before the pick is final.

Attribution plan for CC BY papers: show title, authors, year, licence name and link on the paper page, and in a `SAMPLES.md` in the repo.

## A. Medical-adjacent, general audience can follow

| # | Title | Authors | Year | Licence | Link | Why it fits |
|---|---|---|---|---|---|---|
| A1 | Placebos without deception: a randomized controlled trial in irritable bowel syndrome | Kaptchuk TJ, Friedlander E, Kelley JM, Sanchez MN, Kokkotou E, Singer JP, and others | 2010 | **CC0** (public domain dedication), PLOS ONE | https://doi.org/10.1371/journal.pone.0015591 (PMC3008733) | Easiest story arc of the three: "can a placebo work if the patient knows it is a placebo?". Plain-language question, a simple two-group trial, a result that surprises people. Strongest licence (CC0, no attribution burden). **Recommended.** |
| A2 | Why most published research findings are false | Ioannidis JPA | 2005 | **CC BY**, PLOS Medicine (copyright line "(c) 2005 John P. A. Ioannidis") | https://doi.org/10.1371/journal.pmed.0020124 (PMC1182327) | Famous, about 5,000 citations, short, argued in words with one small formula. Medical-research-adjacent and a good fit for "problem, before, idea, technique" slides. The more abstract of the two, and a correction was published in 2022 (PLOS Med 19(8): e1004085), so use the original and mention the correction. |
| A3 | Sleep-disordered breathing and mortality: a prospective cohort study | Punjabi NM, Caffo BS, Goodwin JL, Gottlieb DJ, and others | 2009 | **CC BY**, PLOS Medicine | https://doi.org/10.1371/journal.pmed.1000132 (PMC2722083) | Real clinical study on something many people know (snoring, sleep apnoea). Good for the quiz bank (cohort design, hazard ratios). Statistics-heavy, so the hardest to explain simply. |

**Recommendation:** A1 for the sample set (best fit for "easy but not childish", CC0). A2 is the alternative if Nadeem prefers something famous.

## B. Human psychology

| # | Title | Authors | Year | Licence | Link | Why it fits |
|---|---|---|---|---|---|---|
| B1 | Facebook use predicts declines in subjective well-being in young adults | Kross E, Verduyn P, Demiralp E, Park J, Lee DS, Lin N, Shablack H, Jonides J, Ybarra O | 2013 | **CC BY**, PLOS ONE | https://doi.org/10.1371/journal.pone.0069841 (PMC3743827) | Everyone relates to the topic. Clear method (text-message sampling over two weeks), clear finding, easy to turn into a story and into interview-style questions on study design. **Recommended.** |
| B2 | Happier people live more active lives: using smartphones to link happiness and physical activity | Lathia N, Sandstrom GM, Mascolo C, Rentfrow PJ | 2017 | **CC BY**, PLOS ONE | https://doi.org/10.1371/journal.pone.0160589 (PMC5213770) | Friendly topic, modern method (phone sensors and in-the-moment surveys). Good second option, slightly more technical than B1. |
| B3 | Publication bias and the limited strength model of self-control: has the evidence for ego depletion been overestimated? | Carter EC, McCullough ME | 2014 | **CC BY**, Frontiers in Psychology | https://doi.org/10.3389/fpsyg.2014.00823 (PMC4115664) | A great story (a famous idea that may not hold up) and it pairs well with A2 in theme. Needs meta-analysis ideas (funnel plots, publication bias), so harder for a general audience. |

**Recommendation:** B1.

## C. "Attention Is All You Need": licence check (needs Nadeem's decision)

- Paper: Vaswani et al., 2017, arXiv:1706.03762 (also in NeurIPS 2017 proceedings).
- **arXiv licence on the abstract page: "arXiv.org perpetual, non-exclusive licence to distribute"** (link `arxiv.org/licenses/nonexclusive-distrib/1.0/`). It is **not** a Creative Commons or other open licence. It lets arXiv distribute the paper. It does not give the public the right to redistribute the PDF or text.
- The paper's own header says Google grants permission to reproduce the **tables and figures** for journalistic or scholarly works with attribution. That does not cover the whole text.
- So bundling the PDF or extracted text in a public MIT repo, or storing it in the app as a shared sample, is **not clearly allowed**.

Options for Nadeem:
1. **Ask for permission** (authors or Google) to use the paper as a sample, and keep the answer in the repo. Slowest, keeps the plan as written.
2. **Do not bundle it.** The sample entry links to arXiv and the app downloads the PDF from arXiv when a new account is created (or on first open), then stores generated content. The grey area is the stored extracted text and generated slides, quiz and cards, which are derived from the paper. This is a judgement call, not legal advice.
3. **Swap in an openly licensed ML paper** as the third sample, for example one released under CC BY. Phase 0 did not check candidates for this. If Nadeem wants this option, Phase 1 can check licences first.

Recommendation: option 3 if you want the repo to be clean and public, option 1 if "Attention Is All You Need" is important for the demo. Either way, code and the CLI work with any PDF the user supplies themselves, so this only affects bundled samples.
