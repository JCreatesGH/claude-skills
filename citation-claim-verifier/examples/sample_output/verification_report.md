# Citation verification report: sample documents

Generated 2026-12-12T18:59:35Z. Mechanical checks by check_citations.py; claim checks by independent AI reviewer agents following references/evidence-rules.md, with a second independent reviewer for every claim the first did not find fully supported. Treat the verdicts as a reviewer's findings to act on, not as a guarantee.

## Summary

- Sources: 9 (mechanical errors 3, warnings 2, not checkable here 0, OK 4). Retracted or withdrawn: 1.
- Citing uses: 12; eligible for a claim check: 10.
  - Skipped 1: source not resolved: fix the reference first (see mechanical_report.md)
  - Skipped 1: reference metadata does not match its identifier: fix the reference first (see mechanical_report.md)
- Citing uses of a retracted or withdrawn source: 1 (listed first under Claims that need changes).
- Second review: 3 claims re-checked; verdict changed for 1 (contradicted -> partially_supported: 1).

| Verdict | First pass | Final |
| --- | --- | --- |
| Supported | 7 | 7 |
| Partly supported | 1 | 2 |
| Contradicted | 1 | 0 |
| Cannot verify without full text | 1 | 1 |
| Skipped |  | 2 |

## Fix first: references that fail mechanical checks

Claims citing a reference that does not resolve, or whose typed details contradict its identifier, were not claim-checked: correct the reference first. Claims citing a retracted source were checked, but the source still has to be replaced.

- **S0002** Wakefield AJ, Murch SH, Anthony A, et al. Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children. Lancet. 1998;351(9103):637-641. PMID: 9500320
  - notice: RETRACTED: Lancet. 2004 Mar 6;363(9411):750. doi: 10.1016/S0140-6736(04)15715-2. [pubmed, crossref:retraction-watch]
  - notice: RETRACTED: Lancet. 2010 Feb 6;375(9713):445. doi: 10.1016/S0140-6736(10)60175-4. [pubmed, crossref:retraction-watch]
  - cited at sample_manuscript.md Introduction ¶1: A 1998 case series of 12 children described intestinal abnormalities together with developmental regression [2]
- **S0005** Hartwell JP, Okafor L. Intermittent fasting reverses hippocampal atrophy in older adults: a randomized trial. N Engl J Med. 2019;380(14):1321-1330. doi:10.1056/NEJMoa1899999
  - resolves: DOI 10.1056/nejmoa1899999 does NOT exist (not in Crossref; doi.org does not know it)
  - cited at sample_manuscript.md Background ¶1: Intermittent fasting reverses hippocampal atrophy in older adults [5]
- **S0006** Smith J, Lee K. Replication failures across the sciences. N Engl J Med. 2021;384(2):101-110. PMID: 33301246
  - first_author: sample_manuscript.md ref 6: typed first author 'Smith' but record's first author is Polack
  - title: sample_manuscript.md ref 6: title similarity 0.29 (record: Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine.)
  - cited at sample_manuscript.md Background ¶1: Most published findings in every scientific field are false [1,6]

## Mechanical warnings to review

- **S0001** Ioannidis JP. Why most published research findings are false. PLoS Med. 2005;2(8):e124. doi:10.1371/journal.pmed.0020124
  - notice: Correction/erratum: PLoS Med. 2022 Aug 25;19(8):e1004085. doi: 10.1371/journal.pmed.1004085. [pubmed, crossref:publisher]
- **S0007** Begley CG, Ellis LM. Drug development: Raise standards for preclinical cancer research. Nature. 2012;483(7391):531-533. doi:10.1038/483531a
  - notice: Correction/erratum: doi:10.1038/485041e (Correction) [crossref:publisher]

## Claims that need changes

Claims citing a retracted or withdrawn source come first, whatever their verdict: the source has to be replaced.

| Where | Claim (clause) | Source | Verdict | Problem | Evidence | Suggested fix | Decided by |
| --- | --- | --- | --- | --- | --- | --- | --- |
| sample_manuscript.md Introduction ¶1 | A 1998 case series of 12 children described intestinal abnormalities together with developmental regression [2] | pmid:9500320 | Supported; source RETRACTED | Source is retracted: replace it. The description matches the abstract, but a retracted paper should not be cited as evidence. | All 12 children had intestinal abnormalities (abstract, Findings) | remove the citation, or cite the retraction notice if the history is the point | verify |
| sample_manuscript.md Introduction ¶1 | and the vaccine eliminated severe disease in every age group [3] | pmid:33301246 | Partly supported | The gist (strong protection against severe disease) is right, but 'eliminated' and 'every age group' overstate it: one severe case occurred in the vaccine group and severe cases are not broken down by age in the abstract. Scope-word overstatement, so partially supported rather than contradicted. | 9 occurred in placebo recipients and 1 in a BNT162b2 recipient (abstract, Results) | and 9 of the 10 severe cases after the first dose occurred in the placebo group [3]. | challenge |
| sample_manuscript.md Background ¶1 | Most published findings in every scientific field are false [1,6] | pmid:16060722 | Partly supported | Scope and certainty overstated: the source says most designs and most fields, as a modelling argument, not every field as a fact. | Most Research Findings Are False for Most Research Designs and for Most Fields (full text, section heading) | Modelling suggests that most published findings may be false for most research designs and most fields [1]. | challenge |

## Retrieval list: claims that need the full text

- **S0007** Begley CG, Ellis LM. Drug development: Raise standards for preclinical cancer research. Nature. 2012;483(7391):531-533. doi:10.1038/483531a https://pubmed.ncbi.nlm.nih.gov/22460880/ (no open-access copy found)
  - sample_manuscript.md Background ¶1: In one company's attempt to confirm landmark preclinical cancer studies, only 6 of 53 findings were confirmed [7]. Needs: No abstract in PubMed and no open-access full text in Europe PMC; the 6 of 53 figure needs the article itself.

## How this was checked

1. Every citation and the sentence citing it was extracted from the documents (extract_citations.py).
2. Each source was resolved against PubMed, Crossref, Europe PMC, DataCite or ClinicalTrials.gov. The typed first author, year, title and journal were compared with the record, DOI and PMID were checked against each other, and retraction, expression-of-concern and correction notices were collected from PubMed and Crossref (including Retraction Watch data) (check_citations.py).
3. An AI reviewer read each source's record and, where needed and openly available, its full text, and judged whether it supports each citing clause, quoting the evidence. A second, independent reviewer re-checked every claim not judged fully supported; its verdict is final.
4. 'Cannot verify' means the abstract does not settle the claim and no open-access full text was available. These are listed for retrieval.

