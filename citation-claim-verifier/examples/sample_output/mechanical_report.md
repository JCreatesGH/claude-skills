# Mechanical citation check

Generated 2026-12-12T18:59:08Z by check_citations.py 1.0.0 from citations.json (2 document(s)). These checks are mechanical: they say whether each reference exists, matches what was typed, and carries a notice. They do not say whether the source supports the sentence that cites it; that is the claim check.

| Status | Sources |
| --- | --- |
| Error (fix before submission) | 3 |
| Warning (check by hand) | 2 |
| Not checkable here (web/grey literature) | 0 |
| OK | 4 |

Citing uses: 12 across 9 sources. Retracted or withdrawn sources: 1.

## Citation linkage problems (from extraction)

- **ERROR** sample_author_year.md: (Polack 2021) at Author-year example ¶2 has no matching entry in the reference list
- **WARN** sample_author_year.md: reference 3 is listed but never cited: Polack, F. P., Thomas, S. J., Kitchin, N., Absalon, J., Gurtman, A., Lockhart, S., Perez, J. L., Perez Marc, G., Moreira

## Errors

### S0002 Wakefield 1998 (sample_manuscript.md ref 2)

- Typed: Wakefield AJ, Murch SH, Anthony A, et al. Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children. Lancet. 1998;351(9103):637-641. PMID: 9500320
- Record (pubmed): Wakefield AJ, Murch SH, Anthony A et al. Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children. Lancet 1998. PMID 9500320, DOI 10.1016/s0140-6736(97)11096-0
- FAIL notice: RETRACTED: Lancet. 2004 Mar 6;363(9411):750. doi: 10.1016/S0140-6736(04)15715-2. [pubmed, crossref:retraction-watch]
- FAIL notice: RETRACTED: Lancet. 2010 Feb 6;375(9713):445. doi: 10.1016/S0140-6736(10)60175-4. [pubmed, crossref:retraction-watch]
- WARN notice: Expression of concern: Eur J Gastroenterol Hepatol. 2011 Nov;23(11):1082. doi: 10.1097/MEG.0b013e328349d184. [pubmed]
- Cited 1 time(s): sample_manuscript.md Introduction ¶1

### S0005 Hartwell 2019 (sample_manuscript.md ref 5)

- Typed: Hartwell JP, Okafor L. Intermittent fasting reverses hippocampal atrophy in older adults: a randomized trial. N Engl J Med. 2019;380(14):1321-1330. doi:10.1056/NEJMoa1899999
- FAIL resolves: DOI 10.1056/nejmoa1899999 does NOT exist (not in Crossref; doi.org does not know it)
- Cited 1 time(s): sample_manuscript.md Background ¶1

### S0006 Smith 2021 (sample_manuscript.md ref 6)

- Typed: Smith J, Lee K. Replication failures across the sciences. N Engl J Med. 2021;384(2):101-110. PMID: 33301246
- Record (pubmed): Polack FP, Thomas SJ, Kitchin N et al. Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine. N Engl J Med 2020. PMID 33301246, DOI 10.1056/nejmoa2034577, PMCID PMC7745181
- FAIL first_author: sample_manuscript.md ref 6: typed first author 'Smith' but record's first author is Polack
- WARN year: sample_manuscript.md ref 6: typed year 2021, record has 2020 (online-first vs issue year?)
- FAIL title: sample_manuscript.md ref 6: title similarity 0.29 (record: Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine.)
- Cited 1 time(s): sample_manuscript.md Background ¶1

## Warnings

### S0001 Ioannidis 2005 (sample_manuscript.md ref 1; sample_author_year.md ref 1)

- Typed: Ioannidis JPA. Why most published research findings are false. PLoS Med. 2005;2(8):e124. doi:10.1371/journal.pmed.0020124
- Record (pubmed): Ioannidis JP. Why most published research findings are false. PLoS Med 2005. PMID 16060722, DOI 10.1371/journal.pmed.0020124, PMCID PMC1182327
- WARN notice: Correction/erratum: PLoS Med. 2022 Aug 25;19(8):e1004085. doi: 10.1371/journal.pmed.1004085. [pubmed, crossref:publisher]
- Cited 3 time(s): sample_manuscript.md Introduction ¶1; sample_manuscript.md Background ¶1; sample_author_year.md Author-year example ¶2

### S0007 Begley 2012 (sample_manuscript.md ref 7)

- Typed: Begley CG, Ellis LM. Drug development: raise standards for preclinical cancer research. Nature. 2012;483(7391):531-533.
- Record (pubmed): Begley CG, Ellis LM. Drug development: Raise standards for preclinical cancer research. Nature 2012. PMID 22460880, DOI 10.1038/483531a
- WARN notice: Correction/erratum: doi:10.1038/485041e (Correction) [crossref:publisher]
- Cited 1 time(s): sample_manuscript.md Background ¶1

## OK

| Source | Record | Uses |
| --- | --- | --- |
| S0003 Polack 2020 (sample_manuscript.md ref 3; sample_author_year.md ref 3) | pmid:33301246 | 2 |
| S0004 Vaswani 2017 (sample_manuscript.md ref 4) | doi:10.48550/arxiv.1706.03762 | 1 |
| S0008 Open Science Collaboration 2015 (sample_author_year.md ref 2) | pmid:26315443 | 1 |
| S0010 BioNTech 2020 (sample_manuscript.md inline NCT04368728) | nct:NCT04368728 | 1 |

