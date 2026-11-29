# Repeatability of a Training-Mean Baseline for Adélie Penguin Bill Length on a Fixed Subset of the palmerpenguins Data

[Author names and affiliations to be supplied]

## Methods

### Data source

The measurements analysed in this study were taken from the curated `penguins` dataset distributed in the palmerpenguins R package. Horst, Hill and Gorman (2022) describe the package. The publication and the data file are treated as separate sources in this study. The publication documents the dataset. The specific file and the values extracted from it were attested separately by the operator, as described below.

According to the package publication, the Adélie penguin observations were imported from the Environmental Data Initiative data portal as KNB-LTER Data Package 219.5. They are attributed to the Palmer Station Antarctica LTER program and Kristen Gorman (Horst et al., 2022, physical PDF page 2). The publication states that the same data are distributed within the package as comma-separated value files, including a file named `penguins.csv` (Horst et al., 2022, physical PDF page 3). The target variable was `bill_length_mm`, which the package authors define as the length of the dorsal ridge of the penguin bill in millimeters (Horst et al., 2022, physical PDF page 2).

The publication reports that the curated dataset contains a small number of missing values across its variables (Horst et al., 2022, physical PDF page 3). This study therefore defined its subset as records with a nonmissing bill length. This selection rule is a choice of the present study and is not prescribed by the publication.

### Subset definition and provenance

The analysed subset consisted of the first twelve records in public file order of `inst/extdata/penguins.csv` for which the species field equals `Adelie` exactly and `bill_length_mm` is nonmissing. The operator extracted these values independently from the author package file and reported a file SHA-256 checksum of `f204db2c753b0937caac3cb35258562c14f073e4bbc76be24b4c51ce22767a93`. The twelve ordered values, in millimeters, were 39.1, 39.5, 40.3, 36.7, 39.3, 38.9, 39.2, 34.1, 42, 37.8, 37.8 and 41.1. Physical PDF pages 1 to 6 of the publication, which were reviewed for this study, do not specify the row order of `penguins.csv`, a file checksum or these particular values. Neither the publication nor the analysis application verified the reported checksum or the extraction.

### Baseline model and evaluation protocol

The baseline predicted every held-out value with the arithmetic mean of the training values for the same seed. For each of the seeds 7, 11 and 19, the twelve zero-indexed input positions were shuffled with the Python `random.Random(seed).shuffle` generator. The cutoff was computed as max(1, min(n − 1, int(0.8 × n))), which yields nine training values and three held-out values when n equals 12. The first nine shuffled positions formed the training set and the remaining three formed the held-out set. The evaluation metric was the root mean square error on the held-out set (test RMSE) in millimeters. The summary statistic was the arithmetic mean of the three per-seed test RMSE values.

Two criteria were fixed before execution and were assessed separately. The repeatability criterion required two separately executed and completed runs of the same locked plan, with every same-seed test RMSE agreeing within an absolute tolerance of 1 × 10⁻¹². The threshold criterion required the mean test RMSE to be less than or equal to 8 mm in each run. The benchmark fixed this ceiling independently of any expected result. A failed or incomplete run, or any difference in inputs, seeds, split or plan between runs, would have meant that repeatability was not established.

### Execution environment

Both runs executed the same locked plan (plan identifier `a92481e6-76f2-4890-992f-0dccec54d67f`, plan hash `7930fcacbbf99611c937d316f4c49df59a01bd7e4d6b7eeb9352992753b193a4`). They used the same baseline code (SHA-256 `b21baa533d873aeae40824131ac17f768ee4ef0e7bd1afe331b011ca2aa53c29`) and the same input data hash (`fb532c593c36e0fbddf5d5c5f8db073295d08af86ddff227ca3648d690a3069e`). Both ran on a single host with Windows 10 build 10.0.19045, an AMD64 processor and Python 3.9.13.

## Results

Both runs completed. Run `da4ece5e-51ec-4ce0-85c7-6c9b7395291a` started at 2026-11-29T14:50:05.867233Z. The repeat run `1fab43b3-4985-4bfa-ab08-903b73baabee` started at 2026-11-29T14:50:06.342353Z. Table 1 reports the held-out RMSE for each seed and the mean.

**Table 1.** Held-out test RMSE (mm) of the training-mean baseline, with nine training values and three held-out values per seed.

| Seed | Run `da4ece5e-51ec-4ce0-85c7-6c9b7395291a` | Repeat run `1fab43b3-4985-4bfa-ab08-903b73baabee` |
|---|---|---|
| 7 | 1.0551461194229586 | 1.0551461194229586 |
| 11 | 3.5468295701936396 | 3.5468295701936396 |
| 19 | 2.065889937670419 | 2.065889937670419 |
| Mean | 2.222621875762339 | 2.222621875762339 |

**Repeatability.** Every same-seed test RMSE was identical across the two runs as recorded. The absolute difference was zero, which is within the predeclared tolerance of 1 × 10⁻¹². The plan, code and data hashes also matched. Repeatability was therefore established for this configuration on this host.

**Threshold attainment.** The mean test RMSE was 2.222621875762339 mm in both runs. This is below the fixed inclusive ceiling of 8 mm, and the application recorded the outcome as within threshold for each run. The ceiling applies to the mean only. Individual per-seed values ranged from 1.0551461194229586 mm to 3.5468295701936396 mm.

## Limitations

The repeatability result is limited to a single host. Both runs used the same operating system build, processor architecture and Python version, and they started less than one second apart. The result therefore demonstrates deterministic execution of the locked plan in this environment. It does not demonstrate reproduction on other platforms, other Python versions or other implementations of the pseudo-random generator.

The result does not indicate statistical stability. Each seed evaluates only three held-out values, and the per-seed RMSE varies considerably across seeds. Three seeds are too few to characterise the sampling distribution of the estimator. The values describe this subset only. They do not describe Adélie penguins in general or any other subset of the dataset.

The study does not reproduce any metric reported in the source publication. The publication does not report a training-mean baseline or a held-out RMSE for this subset in the pages reviewed. The analysis is a technical repeatability demonstration and makes no claim of academic novelty or superiority. No alternative method was compared.

The provenance of the inputs rests partly on the operator. The publication pages reviewed do not specify the row order of the CSV file. The file checksum and the extraction of the twelve values were reported by the operator and were not independently verified. A different package version or row order could yield a different subset and different results. The protocol does not state whether a difference of exactly 1 × 10⁻¹² counts as agreement. This ambiguity did not affect the present result because the observed difference was zero.

## References

Horst, A. M., Hill, A. P., & Gorman, K. B. (2022). Palmer Archipelago penguins data in the palmerpenguins R package ‑ An alternative to Anderson's irises. *The R Journal*, 14(1), 244–[end page to be confirmed]. https://doi.org/10.32614/rj-2022-020

Horst, A. M., Hill, A. P., & Gorman, K. B. (2020). *palmerpenguins: Palmer Archipelago (Antarctica) penguin data* [R package, version to be confirmed]. https://doi.org/10.32614/cran.package.palmerpenguins
