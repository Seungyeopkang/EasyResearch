# Repeatability of a Training-Mean Baseline for Red Vinho Verde Alcohol Content

*Draft manuscript. Methods, Results, Limitations and References only. Generated from EasyResearch reproduction cycle `7fd54d0e-e3b1-48c4-83eb-07336cfe5e4c`.*

## Methods

### Source publication

The dataset description follows Cortez et al. [1], published in *Decision Support Systems* with the publisher DOI 10.1016/j.dss.2009.05.016. The DOI is printed on physical PDF page 1 of the locally imported copy, local paper ID `7497531c-1e21-41d7-9805-10c08af1aee2`. All page references below are physical PDF pages of that copy, not printed journal page labels.

The publication states that two datasets were built, with 1599 red and 4898 white examples (c1, physical PDF page 2, normalized quote match). It states that the data were collected from May 2004 to February 2007 (c4, physical PDF page 2, exact quote match). The same page describes these as protected designation of origin samples tested at the official certification entity. Table 1 reports alcohol in percent by volume, with a red-wine minimum of 8.4, a maximum of 14.9 and a mean of 10.4 (c2, physical PDF page 3, exact quote match). The column alignment of that table was inferred from the extracted header order and has not been verified against the page layout. A footnote gives the authors' web page, http://www3.dsi.uminho.pt/pcortez/wine/, as the data location (c3, physical PDF page 2, exact quote match). The quoted footnote does not mention the UCI repository.

### Data

The analysed values come from a public CSV file that is identified separately from the publication. The operator stated that the file is `winequality-red.csv` from the UCI Machine Learning Repository Wine Quality archive [2] and reported a file SHA-256 of `4a402cf041b025d4566d954c3b9ba8635a3a8a01e039005d97d6a710278cf05e`. The operator extracted the `alcohol` column from the first 12 nonmissing red-wine records in public file order. The 12 values, in percent by volume and in input order, are 9.4, 9.8, 9.8, 9.8, 9.4, 9.4, 9.4, 10, 9.5, 10.5, 9.2 and 10.5. The execution ledger records a data hash of `4737d7c8c270ad2901dabc69123f6dd902e993ba59bac5ba731840d2302d6f82` for these input values. That hash covers the values supplied to the executor and is distinct from the hash of the CSV file. The publication does not attest to the UCI file, its row order or these 12 values.

### Baseline and evaluation protocol

The baseline predicts every held-out value with the arithmetic mean of the training values. The managed protocol `reproduction_protocol:e7515c133a8ca9257800868152469bb8e056182e1a0ed6abc667bc5cf01f6987` defines the evaluation. For each seed, the protocol shuffles the zero-based input indices with Python `random.Random(seed).shuffle`. The cutoff is max(1, min(n − 1, int(0.8 n))), which gives 9 training values and 3 held-out values for n = 12. The seeds were 7, 11 and 19. The metric is held-out root mean squared error (`test_rmse`) in percent by volume. The aggregate is the arithmetic mean of `test_rmse` across the three seeds. The specific held-out indices for each seed were not recorded in the ledger. [Placeholder for per-seed split indices if they are to be reported.]

Two separate judgements were declared before execution. Threshold attainment compares the mean `test_rmse` against a fixed inclusive ceiling of 2.5 percent by volume. The benchmark fixed this ceiling independently of any expected result. Repeatability requires two separate completed runs of the same locked plan whose same-seed `test_rmse` values differ by no more than an absolute tolerance of 1e-12. A failed or interrupted attempt does not count toward repeatability. Two independent protocol reviews passed the candidate on dataset provenance, protocol fidelity and repeatability criteria before the plan was locked.

### Execution

Both runs executed the locked plan `59a8ff71-67b4-4179-b6f0-92cafda51c41`, which has plan hash `9d4f6774568bd9fd72a6b96bea8f342a2940a38796135fe8aee72c83391f0785` and baseline code hash `b21baa533d873aeae40824131ac17f768ee4ef0e7bd1afe331b011ca2aa53c29`. Execution took place on a CPU under Windows 10 (10.0.19045) on an AMD64 processor with Python 3.9.13.

## Results

Both runs completed, and every seed exited with code 0. The first run, `32c00ef1-41aa-4c78-9a75-34318b2aef6a`, started at 2026-11-29T14:50:04.195215Z. The repeat run, `e0c46b9f-9834-4d24-8235-2bc16fa3b954`, started at 2026-11-29T14:50:04.679812Z.

**Table 1.** Held-out RMSE of the training-mean baseline in percent by volume.

| Seed | Run `32c00ef1-41aa-4c78-9a75-34318b2aef6a` | Repeat run `e0c46b9f-9834-4d24-8235-2bc16fa3b954` | Absolute difference |
|---|---|---|---|
| 7 | 0.317591242843477 | 0.317591242843477 | 0 |
| 11 | 0.5487359211051446 | 0.5487359211051446 | 0 |
| 19 | 0.4937885787397539 | 0.4937885787397539 | 0 |
| Mean | 0.45337191422945855 | 0.45337191422945855 | 0 |

**Threshold attainment.** The mean held-out RMSE of 0.45337191422945855 percent by volume is at or below the inclusive ceiling of 2.5 percent by volume in both runs, and the ledger records the outcome `within_threshold` for each run. The ceiling applies to the mean. The per-seed values are reported as observations and are not judged individually against the ceiling.

**Repeatability.** The two runs used identical plan, code and input-data hashes. Their same-seed RMSE values differ by 0 for all three seeds, which is within the declared tolerance of 1e-12. Repeatability is therefore established for this plan under the recorded execution conditions. This judgement is separate from threshold attainment. Neither judgement implies the other.

## Limitations

Both runs executed on the same host, in the same operating system and Python 3.9.13 environment, and they started about 0.5 seconds apart. The result therefore shows same-host, same-environment repeatability only. It does not test agreement across platforms, processors or Python versions, and the shuffle-based split depends on the Python random number generator. Agreement between two runs is also not evidence of statistical stability, because the baseline is deterministic given the seed and the inputs.

The data provenance rests on the operator's extraction. The publication gives the authors' web page as its data location (c3, physical PDF page 2). The quoted footnote does not mention the UCI repository, and the publication does not attest to the UCI file, its hash, its row order or the 12 values used here.

The analysis covers 12 records, with 3 held-out values per seed. This is a very small subset of the 1599 red-wine samples described in the publication (c1, physical PDF page 2). The results say nothing about predictive quality or generalization to the full dataset.

This study does not reproduce any metric reported in the publication. The publication models wine preference grades under a regression approach (physical PDF page 2, approved page text without a quote-check receipt). It describes alcohol as one of the relevant input factors (physical PDF page 5, approved page text without a quote-check receipt). It evaluated models over 20 runs of 5-fold cross-validation, using mean absolute deviation, accuracy within tolerances and Kappa (physical PDF page 4, approved page text without a quote-check receipt). Physical PDF pages 1 to 6 were read, and no RMSE for a training-mean alcohol baseline appears in them. Pages beyond page 6 were not read.

The extracted text carries parser warnings that reading order and tables have not been verified, and pages 1 and 3 to 6 may include an optical character recognition layer. The alignment of the alcohol row in Table 1 of the publication (c2, physical PDF page 3) is therefore only partially verified. No comparison with other models was run, and the study makes no claim of superiority or academic novelty. It is a descriptive technical repeatability demonstration.

## References

[1] P. Cortez, A. Cerdeira, F. Almeida, T. Matos, and J. Reis, "Modeling wine preferences by data mining from physicochemical properties," *Decision Support Systems*, vol. 47, 2009, pp. 547–[end page to be verified]. DOI 10.1016/j.dss.2009.05.016. OpenAlex W2103459159. Repository handle https://hdl.handle.net/1822/10029.

[2] UCI Machine Learning Repository, "Wine Quality," file `winequality-red.csv`, https://archive.ics.uci.edu/dataset/186/wine+quality, accessed [access date to be supplied]. File SHA-256 `4a402cf041b025d4566d954c3b9ba8635a3a8a01e039005d97d6a710278cf05e` as reported by the operator.
