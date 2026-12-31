# Scheduling with 50 ms round-trip delay

[Study and decision](http3-delivery-link-scheduling.md)

One H3 is the native edge at one logical Go processor. Auto H3
is the same candidate with its automatic limit of two. Caddy 1 H3
is the matched single-processor control. The nginx H2 reference
is unchanged.

## Absolute medians

Medians over 16 paired blocks. CPU is process time in ms per
successful response. First body data and completion are in ms.
Engine and edge columns have separate medians. Server CPU adds
the process measurements before taking the median. The paired estimates
below are computed before summarizing the blocks.

| Stack | Body | Responses/s | Server CPU | Edge CPU | Engine CPU | First p50 | First p95 | Completion p50 | Completion p95 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| One H3 | File | 3.296 | 27.659 | 21.323 | 6.328 | 53.515 | 58.848 | 1124.960 | 1687.499 |
| One H3 | Metadata | 65.268 | 1.120 | 0.360 | 0.748 | 57.681 | 66.598 | 57.681 | 66.598 |
| Auto H3 | File | 3.258 | 35.058 | 28.731 | 6.350 | 53.584 | 60.430 | 1118.400 | 1684.483 |
| Auto H3 | Metadata | 64.826 | 1.177 | 0.430 | 0.742 | 58.186 | 66.275 | 58.186 | 66.276 |
| Caddy 1 H3 | File | 3.339 | 27.708 | 21.772 | 5.962 | 53.579 | 58.566 | 1092.577 | 1622.192 |
| Caddy 1 H3 | Metadata | 65.640 | 1.029 | 0.367 | 0.660 | 59.083 | 66.406 | 59.083 | 66.406 |
| nginx H2 | File | 2.150 | 10.336 | 3.662 | 6.641 | 58.385 | 82.897 | 1694.902 | 2603.829 |
| nginx H2 | Metadata | 59.110 | 0.815 | 0.133 | 0.685 | 59.322 | 67.720 | 59.346 | 67.896 |

## Paired ratios and pointwise 95% intervals

Each comparison divides the first stack by the second within
the same block. Higher rate, lower CPU and lower latency favor
the first. The brackets give percentile bootstrap intervals for
each metric. Decisions use unrounded results.

| Comparison | Body | Rate | Server CPU | Edge CPU | Engine CPU |
|---|---|---:|---:|---:|---:|
| One H3 / nginx H2 | File | 1.534 [1.489, 1.553] | 2.692 [2.663, 2.743] | 5.839 [5.769, 5.912] | 0.958 [0.947, 0.977] |
| One H3 / nginx H2 | Metadata | 1.090 [1.078, 1.120] | 1.346 [1.252, 1.402] | 2.638 [2.423, 2.852] | 1.098 [1.014, 1.139] |
| One H3 / Caddy 1 H3 | File | 0.971 [0.957, 1.014] | 1.000 [0.982, 1.017] | 0.986 [0.959, 1.002] | 1.057 [1.029, 1.085] |
| One H3 / Caddy 1 H3 | Metadata | 0.986 [0.964, 1.020] | 1.067 [1.002, 1.116] | 0.960 [0.836, 1.026] | 1.153 [1.090, 1.173] |
| One H3 / Auto H3 | File | 1.013 [0.995, 1.045] | 0.794 [0.781, 0.806] | 0.747 [0.737, 0.761] | 0.995 [0.988, 1.013] |
| One H3 / Auto H3 | Metadata | 1.012 [0.964, 1.023] | 0.936 [0.866, 0.982] | 0.826 [0.753, 0.881] | 1.005 [0.935, 1.065] |
| Auto H3 / nginx H2 | File | 1.505 [1.455, 1.556] | 3.416 [3.360, 3.472] | 7.783 [7.699, 8.018] | 0.954 [0.943, 0.975] |
| Auto H3 / nginx H2 | Metadata | 1.098 [1.076, 1.136] | 1.448 [1.332, 1.526] | 3.201 [2.983, 3.454] | 1.084 [1.016, 1.149] |
| Auto H3 / Caddy 1 H3 | File | 0.966 [0.936, 0.998] | 1.249 [1.228, 1.291] | 1.307 [1.272, 1.350] | 1.054 [1.037, 1.076] |
| Auto H3 / Caddy 1 H3 | Metadata | 1.001 [0.979, 1.016] | 1.189 [1.072, 1.213] | 1.208 [1.082, 1.264] | 1.171 [1.059, 1.210] |
| Caddy 1 H3 / nginx H2 | File | 1.573 [1.515, 1.591] | 2.674 [2.661, 2.764] | 5.995 [5.893, 6.028] | 0.910 [0.877, 0.928] |
| Caddy 1 H3 / nginx H2 | Metadata | 1.123 [1.083, 1.145] | 1.239 [1.190, 1.322] | 2.711 [2.561, 3.049] | 0.952 [0.920, 1.007] |

| Comparison | Body | First p50 | First p95 | Completion p50 | Completion p95 |
|---|---|---:|---:|---:|---:|
| One H3 / nginx H2 | File | 0.918 [0.914, 0.929] | 0.708 [0.619, 0.861] | 0.667 [0.654, 0.680] | 0.633 [0.610, 0.651] |
| One H3 / nginx H2 | Metadata | 0.985 [0.958, 0.995] | 0.987 [0.962, 1.000] | 0.984 [0.958, 0.994] | 0.983 [0.961, 0.994] |
| One H3 / Caddy 1 H3 | File | 0.999 [0.998, 1.001] | 1.007 [0.996, 1.024] | 1.025 [1.013, 1.041] | 1.016 [0.995, 1.034] |
| One H3 / Caddy 1 H3 | Metadata | 0.990 [0.951, 1.007] | 1.007 [0.988, 1.019] | 0.990 [0.951, 1.007] | 1.007 [0.988, 1.019] |
| One H3 / Auto H3 | File | 0.998 [0.997, 1.000] | 0.980 [0.959, 0.992] | 1.000 [0.978, 1.020] | 1.005 [0.981, 1.022] |
| One H3 / Auto H3 | Metadata | 1.006 [0.977, 1.024] | 0.998 [0.994, 1.029] | 1.004 [0.977, 1.024] | 0.998 [0.994, 1.029] |
| Auto H3 / nginx H2 | File | 0.922 [0.915, 0.931] | 0.739 [0.619, 0.893] | 0.667 [0.655, 0.680] | 0.625 [0.612, 0.650] |
| Auto H3 / nginx H2 | Metadata | 0.973 [0.957, 0.994] | 0.972 [0.964, 0.995] | 0.972 [0.957, 0.993] | 0.967 [0.962, 0.983] |
| Auto H3 / Caddy 1 H3 | File | 1.000 [0.999, 1.002] | 1.022 [1.012, 1.064] | 1.022 [1.015, 1.039] | 1.026 [1.006, 1.040] |
| Auto H3 / Caddy 1 H3 | Metadata | 0.974 [0.960, 0.999] | 1.000 [0.979, 1.015] | 0.974 [0.961, 0.999] | 1.000 [0.979, 1.015] |
| Caddy 1 H3 / nginx H2 | File | 0.921 [0.915, 0.932] | 0.695 [0.612, 0.863] | 0.653 [0.640, 0.660] | 0.619 [0.605, 0.639] |
| Caddy 1 H3 / nginx H2 | Metadata | 0.995 [0.968, 1.012] | 0.989 [0.963, 0.999] | 0.995 [0.967, 1.012] | 0.986 [0.963, 0.993] |

## Sensitivity to the two seed pairs

These are median paired ratios in the eight blocks with each
starting seed. The return path uses the next seed. Automatic Go
lost to the single-processor variant on CPU in both workloads at
both seeds. Metadata rate changes sign. Do not interpret the
seeds as independent samples of mobile networks.

| Comparison | Body | Seed | Rate | CPU | First p50 | First p95 | Completion p50 | Completion p95 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| One H3 / nginx H2 | File | 20261222 | 1.524 | 2.703 | 0.918 | 0.649 | 0.669 | 0.643 |
| One H3 / nginx H2 | File | 20261224 | 1.542 | 2.692 | 0.922 | 0.859 | 0.659 | 0.625 |
| One H3 / nginx H2 | Metadata | 20261222 | 1.090 | 1.343 | 0.987 | 0.990 | 0.987 | 0.989 |
| One H3 / nginx H2 | Metadata | 20261224 | 1.098 | 1.352 | 0.966 | 0.983 | 0.966 | 0.980 |
| One H3 / Caddy 1 H3 | File | 20261222 | 0.971 | 1.000 | 0.999 | 0.999 | 1.014 | 1.012 |
| One H3 / Caddy 1 H3 | File | 20261224 | 0.967 | 1.001 | 0.999 | 1.010 | 1.028 | 1.021 |
| One H3 / Caddy 1 H3 | Metadata | 20261222 | 0.966 | 1.067 | 0.980 | 1.011 | 0.980 | 1.011 |
| One H3 / Caddy 1 H3 | Metadata | 20261224 | 1.026 | 1.059 | 0.990 | 1.001 | 0.990 | 1.001 |
| One H3 / Auto H3 | File | 20261222 | 1.022 | 0.786 | 0.998 | 0.988 | 0.997 | 1.018 |
| One H3 / Auto H3 | File | 20261224 | 1.001 | 0.799 | 0.999 | 0.961 | 1.003 | 0.998 |
| One H3 / Auto H3 | Metadata | 20261222 | 0.985 | 0.925 | 1.008 | 0.998 | 1.007 | 0.998 |
| One H3 / Auto H3 | Metadata | 20261224 | 1.014 | 0.959 | 0.994 | 1.002 | 0.994 | 1.002 |
| Auto H3 / nginx H2 | File | 20261222 | 1.489 | 3.453 | 0.916 | 0.699 | 0.671 | 0.637 |
| Auto H3 / nginx H2 | File | 20261224 | 1.533 | 3.360 | 0.928 | 0.896 | 0.665 | 0.619 |
| Auto H3 / nginx H2 | Metadata | 20261222 | 1.091 | 1.493 | 0.970 | 0.969 | 0.968 | 0.967 |
| Auto H3 / nginx H2 | Metadata | 20261224 | 1.114 | 1.339 | 0.973 | 0.976 | 0.973 | 0.970 |
| Auto H3 / Caddy 1 H3 | File | 20261222 | 0.966 | 1.267 | 1.001 | 1.016 | 1.022 | 1.026 |
| Auto H3 / Caddy 1 H3 | File | 20261224 | 0.966 | 1.228 | 0.999 | 1.047 | 1.025 | 1.023 |
| Auto H3 / Caddy 1 H3 | Metadata | 20261222 | 0.979 | 1.212 | 0.970 | 1.013 | 0.970 | 1.013 |
| Auto H3 / Caddy 1 H3 | Metadata | 20261224 | 1.019 | 1.113 | 0.982 | 0.995 | 0.982 | 0.995 |
| Caddy 1 H3 / nginx H2 | File | 20261222 | 1.511 | 2.669 | 0.916 | 0.660 | 0.657 | 0.635 |
| Caddy 1 H3 / nginx H2 | File | 20261224 | 1.583 | 2.694 | 0.929 | 0.861 | 0.646 | 0.602 |
| Caddy 1 H3 / nginx H2 | Metadata | 20261222 | 1.125 | 1.259 | 0.992 | 0.987 | 0.992 | 0.984 |
| Caddy 1 H3 / nginx H2 | Metadata | 20261224 | 1.081 | 1.224 | 0.996 | 0.994 | 0.995 | 0.987 |

## Remaining cost

Each calculation uses the paired observations, with current
engine CPU held fixed for the last column. The remaining edge
cut is the median of
`(server CPU − 1.10 × control CPU) / edge CPU`. These figures
show the scale of the cost difference. They cannot predict how
a different runtime would perform or guarantee a passing interval.

| Comparison | Body | Edge / full control | Blocks above 1.10 | Edge cut to 1.10 |
|---|---|---:|---:|---:|
| One H3 / nginx H2 | File | 2.081 | 16 of 16 | 76.5% |
| One H3 / nginx H2 | Metadata | 0.436 | 0 of 16 | 57.6% |
| One H3 / Caddy 1 H3 | File | 0.772 | 0 of 16 | None at median |
| One H3 / Caddy 1 H3 | Metadata | 0.342 | 0 of 16 | None at median |
| One H3 / Auto H3 | File | 0.611 | 0 of 16 | None at median |
| One H3 / Auto H3 | Metadata | 0.302 | 0 of 16 | None at median |

The [same tick sensitivity calculation](http3-delivery-path-tables.md#exploratory-breakdown-of-file-edge-cpu)
splits file edge CPU between user and system time. The medians
use 100 Hz counters over 200 requests per block. For the counts
subtract two ticks plus sampling spans separately from each
component and compare against 110% of the corresponding full
nginx stack CPU. The calibrated process clocks govern all
performance estimates above.

| Stack | User ms per file | System ms per file | User above allowance | System above allowance |
|---|---:|---:|---:|---:|
| One H3 | 12.175 | 9.300 | 16 of 16 | 0 of 16 |
| Auto H3 | 14.450 | 14.250 | 16 of 16 | 16 of 16 |
| Caddy 1 H3 | 12.300 | 9.475 | 15 of 16 | 1 of 16 |
| nginx H2 | 2.100 | 1.600 | 0 of 16 | 0 of 16 |
