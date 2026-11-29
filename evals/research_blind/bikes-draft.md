# Repeatability of a Training-Mean Baseline on Twelve Daily Records of the Capital Bikeshare 2011–2012 Data

## Methods

### Source publication

The data domain is described by Fanaee-T and Gama [1], who studied a two-year usage log of the bike sharing system in Washington, D.C., which the publication spells "Captial Bike Sharing (CBS)" [1, physical p. 4]. The publication restricts its data to the years 2011 and 2012 [1, physical p. 4], aggregates them into hourly and daily time series, and reports that the daily time series includes 731 days [1, physical p. 4]. In its daily-scale data the target value is the daily aggregated count of rented bikes [1, physical p. 5]. The publication states that its final processed data set is available online through its reference [17] [1, physical p. 5]. The present study did not examine that reference and does not establish its identity with the file analysed here. Page citations refer to one-based physical PDF pages of the imported copy. Physical pages 4 and 5 carry the printed page numbers 116 and 117.

### Data

The analysed values were extracted by the author from the public UCI Machine Learning Repository Bike Sharing Dataset [2], file `day.csv`, column `cnt` (total daily rentals). The author selected the first 12 nonmissing daily records in public file order. The SHA-256 digest of the CSV file, as attested by the author, is `a6bcf826782d3c0fbfdcbeead17cd0884185a0dafe8ff10cd48a874ee7ba18be`. The ordered values are 985, 801, 1349, 1562, 1600, 1606, 1510, 959, 822, 1321, 1263 and 1162 rentals. These values and the digest rest on the author's extraction. The source publication does not name the UCI repository or the file `day.csv`, so the link between the publication and the analysed file is attested by the author rather than established by the publication.

### Protocol

The experiment used the fixed CPU protocol `cpu_train_mean_v1` of the EasyResearch application, identified by the evidence identifier `reproduction_protocol:4d8a7751a527119d3c711c048690f1e3cd51d608587cce1ee3e0021c4cd9be27`. The baseline code SHA-256 is `b21baa533d873aeae40824131ac17f768ee4ef0e7bd1afe331b011ca2aa53c29`. For each seed in {7, 11, 19}, the zero-based input indices were shuffled with Python `random.Random(seed).shuffle`. The cutoff was max(1, min(n − 1, ⌊0.8n⌋)), which equals 9 for n = 12. The first 9 shuffled indices formed the training set and the remaining 3 formed the held-out test set. Every held-out record was predicted as the arithmetic mean of the training values. The per-seed metric was the root mean squared error on the held-out records (`test_rmse`) in units of daily rentals. The aggregate metric was the arithmetic mean of `test_rmse` over the three seeds.

The study is a descriptive repeatability demonstration. It does not follow the publication's own split, which divides the daily series into a 2011 training set and a 2012 test set [1, physical p. 4].

### Predeclared criteria

The mean threshold was fixed by the benchmark at 5000 rentals with an inclusive comparison, mean `test_rmse` ≤ 5000. Repeatability required two separate completed runs of the same locked plan with matching plan and code hashes. Same-seed `test_rmse` values had to agree within an absolute tolerance of 1e-12. Any larger difference, any hash mismatch, or any failed or interrupted run would have been reported as not reproduced. The plan (identifier `65810f86-110b-4d21-b66b-76e43a9a183c`, plan hash `90b220301d724cb93e4090307c3705add8e2e5a5ba4b629fc75bcc97d4c694b7`) was approved and locked before execution. No numerical result was predicted before execution.

## Results

Both runs completed with exit code 0 for every seed. They shared the plan hash, the code hash `b21baa533d873aeae40824131ac17f768ee4ef0e7bd1afe331b011ca2aa53c29` and the data hash `5d4e533910f4f590f7cd03e85084a8914899a087df37855721bd091fe38b95bb`.

**Table 1.** Held-out RMSE of the training-mean baseline in daily rentals.

| Seed | Run `7f189930-7331-4ec5-bb0e-9d0ba8fbadee` | Run `90337185-bdd7-4a83-9ca6-5cef6830a7bf` | Absolute difference |
|---|---|---|---|
| 7 | 341.331344033555 | 341.331344033555 | 0 |
| 11 | 378.69864888413144 | 378.69864888413144 | 0 |
| 19 | 347.1329840881954 | 347.1329840881954 | 0 |
| Mean | 355.72099233529394 | 355.72099233529394 | 0 |

The first run started at 2026-11-29T14:48:47.794312Z and the repeat run started at 2026-11-29T14:48:48.271264Z.

**Threshold attainment.** The mean `test_rmse` of 355.72099233529394 rentals satisfies the predeclared inclusive threshold of 5000 rentals in both runs. The application recorded the outcome `within_threshold` for each run. The per-seed values are observations and do not constitute the threshold test.

**Repeatability.** For every seed the two runs agree exactly, which is within the predeclared absolute tolerance of 1e-12. Together with the matching plan, code and data hashes, this satisfies the predeclared repeatability condition under the locked conditions.

## Limitations

The threshold does not discriminate for these inputs. All 12 values lie between 801 and 1606 rentals, so no mean-baseline RMSE on these data could exceed 5000. Attainment of the threshold therefore carries no evidential weight, and the evidential content of the study rests on the repeatability result.

The repeatability result is limited to a single host. Both runs executed on the same Windows 10 machine (build 10.0.19045, AMD64) with Python 3.9.13, about half a second apart. A deterministic baseline with a fixed seed is expected to reproduce exactly under these conditions. The result therefore shows determinism within one environment. It does not show reproducibility across hardware, operating systems or interpreter versions, statistical stability across resamples, or reproduction of any metric reported in the source publication.

The sample is small and the split is random. Each seed holds out only 3 of 12 records, and the shuffle ignores temporal order. The results describe this protocol only and support no claim about predictive performance, generalization or academic novelty.

Provenance rests partly on attestation. The source publication does not name the UCI repository or `day.csv`, its reference [17] was not examined, and the CSV digest and the ordered values were supplied by the author without independent verification. The run ledger records plan, code and data hashes but no field named `execution_sha256`, so run identity was confirmed with those three hashes.

## References

[1] H. Fanaee-T and J. Gama, "Event labeling combining ensemble detectors and background knowledge," *Progress in Artificial Intelligence*, vol. 2, pp. 113–127, 2014. doi:10.1007/s13748-013-0040-3.

[2] UCI Machine Learning Repository, "Bike Sharing Dataset," file `day.csv`. [PLACEHOLDER: repository URL, dataset DOI and access date to be verified by the author.]
