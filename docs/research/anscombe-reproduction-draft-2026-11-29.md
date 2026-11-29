# Anscombe y1 CPU reproduction

## Methods

**Data source.** The response series is the first response variable, y1, of the quartet published by Anscombe (1973). The values were taken from the table on physical PDF page 4 of the archival copy held in the local library, record 62ccfe20-1be8-4971-8104-ec89187b9e1d. The page carries the printed page number 19. The header lines of that table assign the second numeric column after the observation number to the response of data set 1. In observation order the eleven values are 8.04, 6.95, 7.58, 8.81, 8.33, 9.96, 7.24, 4.26, 10.84, 4.82 and 5.68 [Anscombe 1973, physical PDF p. 4, citations A1, A2, A3 and R1 to R11]. The trial operator visually compared the rendered page with these citations. The operator reported that section 3 of the paper explicitly describes the four data sets as fictitious, and that the data set 1 y column matches all eleven cited values in order.

The same ordered values were supplied from the public Rdatasets copy of the R `datasets::anscombe` table (Rdatasets Anscombe CSV, R Core Team documentation). The trial operator independently refetched this file on 2026-11-29. The operator reported that its SHA-256 checksum, 02a87e7348a05d2fc235e79e6bd89a9e279110d9398e98e32975d82323eb535c, and its y1 values match the values used here.

**Baseline and metric.** The baseline predicts every held-out value with the arithmetic mean of the training values. Performance is measured as the root mean squared error on the held-out values, `test_rmse`. The baseline implementation is identified by its code checksum b21baa533d873aeae40824131ac17f768ee4ef0e7bd1afe331b011ca2aa53c29.

**Split procedure.** For each seed the zero-based indices of the eleven values, in source order, were shuffled with Python `random.Random(seed).shuffle`. The first max(1, min(n − 1, ⌊0.8n⌋)) shuffled indices formed the training set and the remaining indices formed the held-out set. For n = 11 this gives 8 training values and 3 held-out values per seed. The split therefore depends on the seed, the shuffle generator, the cutoff rule and the input order together, and the seed alone does not define it. The fixed seeds were 7, 11 and 19.

**Decision rules.** Two criteria were declared before execution. The first was an inclusive limit requiring the arithmetic mean of the three per-seed held-out RMSE values to be at most 3.0. Individual seed values are reported but do not determine this decision. The second was a repeatability criterion requiring two separate completed executions of the same locked plan, with every same-seed RMSE agreeing within an absolute difference of 1e-12. Repeatability would not be established if either run failed or was interrupted, if the runs differed in data, seeds or method, or if any same-seed difference exceeded the tolerance.

**Execution.** The plan was locked as plan ad82d5cb-b705-4d67-a9fb-f5910a340628 with plan checksum 4e899decbe0c6defdaa38d682f98be9ac7b639f44d62074204484cf302810ec2. It was executed twice on the same CPU host running Windows 10 build 19045 and Python 3.9.13. The two runs are 3917b385-274f-45b3-b91c-e3ddd6e5d4fa and 0ec33366-fa90-4aed-b59c-15ad834631a1.

## Results

Both executions completed without a recorded failure. They share the same plan, code and data checksums, and the data checksum is 596fe452d8fccaeba800f43470839dcfc601ac5cd697e88bfd04b166764f2d85.

**Table 1.** Held-out RMSE of the training-mean baseline on Anscombe y1, with 8 training and 3 held-out values per seed.

| Seed | Run 3917b385-274f-45b3-b91c-e3ddd6e5d4fa | Run 0ec33366-fa90-4aed-b59c-15ad834631a1 | Absolute difference |
|---|---|---|---|
| 7 | 1.5980240076940868 | 1.5980240076940868 | 0 |
| 11 | 2.9354041281965477 | 2.9354041281965477 | 0 |
| 19 | 2.31029162571164 | 2.31029162571164 | 0 |
| Mean | 2.2812399205340914 | 2.2812399205340914 | 0 |
| Predeclared mean limit | ≤ 3.0 | ≤ 3.0 | |

**Mean limit.** The recorded three-seed mean RMSE of 2.2812399205340914 satisfies the predeclared inclusive limit of 3.0 in both runs. The application recorded the outcome as within the threshold. The per-seed values range from 1.598 for seed 7 to 2.935 for seed 11. Seed 11 lies about 0.065 below the limit, but this per-seed margin is descriptive and is not part of the decision rule.

**Repeatability.** Every same-seed RMSE and the mean agree exactly between the two executions. The absolute difference of 0 lies within the predeclared tolerance of 1e-12. Deterministic repeatability is therefore established for this locked plan on this host and interpreter.

## Limitations

The data are a small fictitious illustration set and are not empirical measurements. Each seed holds out only three values, so each per-seed RMSE depends strongly on which observations enter the held-out set. Three seeds do not characterize the distribution of the error across splits, and the results establish no statistical stability or generalization. The repeatability result shows identical output from two executions in one software and hardware environment. It does not show agreement across operating systems, Python versions or random number generator implementations.

Anscombe (1973) reports summary and regression statistics and no predictive error metric. This study therefore reproduces no metric from the source publication. It demonstrates a deterministic computation on the published values. No alternative model was evaluated, so the study supports no claim of superiority or academic novelty.

The automated source evidence consists of exact quote matches against an OCR text layer whose table reading order was not verified by the extraction tool. The match between the rendered page and the extracted table, the description of the data sets as fictitious, the printed page number and the contents and checksum of the Rdatasets file rest on manual checks reported by the trial operator. These checks were not repeated by the automated research workflow.

## References

Anscombe, F. J. (1973). Graphs in Statistical Analysis. *The American Statistician*, 27(1), 17–21. [DOI 10.2307/2682899](https://doi.org/10.2307/2682899)

R Core Team. Anscombe's Quartet of 'Identical' Simple Linear Regressions. R `datasets` package documentation. [R dataset documentation](https://stat.ethz.ch/R-manual/R-patched/library/datasets/html/anscombe.html)

Rdatasets. `datasets/anscombe` CSV. [Rdatasets CSV](https://vincentarelbundock.github.io/Rdatasets/csv/datasets/anscombe.csv). Accessed 2026-11-29.
