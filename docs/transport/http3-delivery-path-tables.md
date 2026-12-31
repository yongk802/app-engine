# Delivery results with 50 ms round-trip delay

[Decision, methodology and raw evidence](http3-delivery-path.md)

## Absolute medians

Each entry is the median of 16 measurements. Each measurement used
200 warm requests. CPU is process time in ms per verified response.
The server column adds the edge and engine before computing the
median. Latency is in ms from request start. First data is the first
response body read. File size is 1 MiB and metadata is 39 bytes.
Ratios of these columns do not recover the paired estimates below.

| Stack | Body | Responses/s | Server CPU | Edge CPU | Engine CPU | First p50 | First p95 | Completion p50 | Completion p95 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Candidate H3 | File | 3.275 | 34.636 | 28.456 | 6.318 | 53.599 | 59.702 | 1138.571 | 1657.804 |
| Candidate H3 | Metadata | 64.825 | 1.138 | 0.423 | 0.712 | 58.316 | 65.724 | 58.321 | 65.724 |
| Previous Go H3 | File | 3.140 | 39.339 | 30.241 | 9.055 | 56.131 | 61.840 | 1198.973 | 1718.303 |
| Previous Go H3 | Metadata | 65.375 | 3.452 | 1.475 | 1.985 | 57.903 | 64.002 | 57.904 | 64.003 |
| Caddy H3 | File | 3.292 | 36.108 | 29.962 | 5.979 | 53.601 | 58.406 | 1103.316 | 1643.136 |
| Caddy H3 | Metadata | 65.488 | 1.148 | 0.482 | 0.666 | 58.150 | 65.691 | 58.151 | 65.691 |
| nginx H2 | File | 2.145 | 10.290 | 3.685 | 6.611 | 58.218 | 80.125 | 1719.879 | 2567.969 |
| nginx H2 | Metadata | 58.672 | 0.852 | 0.143 | 0.708 | 59.236 | 67.243 | 59.243 | 67.714 |

## Paired ratios and pointwise 95% intervals

Divide the first stack by the second within each block, then take
the median of the ratios. Higher rate favors the first stack. Lower
CPU and latency favor the first stack. Each bracket is a bootstrap
interval for that metric alone. The decision uses unrounded values.

| Comparison | Body | Rate | Server CPU | Edge CPU | Engine CPU |
|---|---|---:|---:|---:|---:|
| Candidate H3 / nginx H2 | File | 1.522 [1.476, 1.564] | 3.386 [3.347, 3.449] | 7.673 [7.603, 7.980] | 0.957 [0.953, 0.965] |
| Candidate H3 / nginx H2 | Metadata | 1.113 [1.062, 1.153] | 1.326 [1.230, 1.468] | 2.861 [2.656, 3.346] | 1.001 [0.933, 1.092] |
| Candidate H3 / Caddy H3 | File | 0.976 [0.961, 1.012] | 0.968 [0.951, 0.976] | 0.946 [0.931, 0.963] | 1.060 [1.031, 1.074] |
| Candidate H3 / Caddy H3 | Metadata | 0.977 [0.964, 1.004] | 0.955 [0.916, 1.027] | 0.850 [0.785, 0.911] | 1.047 [0.998, 1.116] |
| Candidate H3 / Previous Go H3 | File | 1.041 [1.015, 1.066] | 0.882 [0.862, 0.893] | 0.939 [0.916, 0.953] | 0.694 [0.685, 0.701] |
| Candidate H3 / Previous Go H3 | Metadata | 0.981 [0.966, 1.008] | 0.322 [0.314, 0.351] | 0.283 [0.263, 0.297] | 0.355 [0.344, 0.370] |
| Previous Go H3 / nginx H2 | File | 1.473 [1.442, 1.489] | 3.818 [3.790, 3.903] | 8.219 [8.080, 8.422] | 1.374 [1.355, 1.406] |
| Previous Go H3 / nginx H2 | Metadata | 1.108 [1.091, 1.169] | 4.101 [3.950, 4.311] | 10.342 [10.046, 11.204] | 2.844 [2.677, 2.951] |
| Previous Go H3 / Caddy H3 | File | 0.946 [0.921, 0.969] | 1.088 [1.073, 1.124] | 1.001 [0.987, 1.032] | 1.521 [1.501, 1.540] |
| Previous Go H3 / Caddy H3 | Metadata | 1.002 [0.976, 1.023] | 3.036 [2.804, 3.184] | 3.041 [2.954, 3.195] | 2.971 [2.749, 3.135] |
| Caddy H3 / nginx H2 | File | 1.544 [1.502, 1.588] | 3.530 [3.446, 3.604] | 8.209 [7.955, 8.468] | 0.902 [0.892, 0.927] |
| Caddy H3 / nginx H2 | Metadata | 1.122 [1.076, 1.161] | 1.388 [1.322, 1.449] | 3.426 [3.284, 3.627] | 0.957 [0.920, 1.020] |

| Comparison | Body | First p50 | First p95 | Completion p50 | Completion p95 |
|---|---|---:|---:|---:|---:|
| Candidate H3 / nginx H2 | File | 0.920 [0.913, 0.930] | 0.740 [0.555, 0.860] | 0.656 [0.646, 0.680] | 0.641 [0.616, 0.655] |
| Candidate H3 / nginx H2 | Metadata | 0.981 [0.962, 0.999] | 0.986 [0.964, 1.001] | 0.981 [0.962, 0.998] | 0.983 [0.963, 1.007] |
| Candidate H3 / Caddy H3 | File | 1.000 [0.999, 1.002] | 1.019 [0.998, 1.034] | 1.012 [1.000, 1.039] | 1.024 [1.003, 1.040] |
| Candidate H3 / Caddy H3 | Metadata | 1.001 [0.977, 1.024] | 1.005 [0.978, 1.036] | 1.001 [0.977, 1.024] | 1.005 [0.978, 1.036] |
| Candidate H3 / Previous Go H3 | File | 0.955 [0.954, 0.956] | 0.965 [0.944, 0.997] | 0.950 [0.934, 0.965] | 0.980 [0.948, 0.999] |
| Candidate H3 / Previous Go H3 | Metadata | 1.003 [0.990, 1.010] | 1.038 [1.010, 1.057] | 1.003 [0.990, 1.010] | 1.038 [1.010, 1.057] |
| Previous Go H3 / nginx H2 | File | 0.965 [0.957, 0.973] | 0.783 [0.561, 0.916] | 0.696 [0.688, 0.702] | 0.656 [0.642, 0.677] |
| Previous Go H3 / nginx H2 | Metadata | 0.980 [0.967, 1.002] | 0.946 [0.934, 0.966] | 0.980 [0.965, 1.002] | 0.941 [0.931, 0.966] |
| Previous Go H3 / Caddy H3 | File | 1.048 [1.045, 1.049] | 1.055 [1.042, 1.069] | 1.072 [1.065, 1.092] | 1.060 [1.031, 1.098] |
| Previous Go H3 / Caddy H3 | Metadata | 1.001 [0.971, 1.022] | 0.973 [0.954, 0.996] | 1.001 [0.971, 1.022] | 0.973 [0.954, 0.996] |
| Caddy H3 / nginx H2 | File | 0.919 [0.912, 0.930] | 0.734 [0.544, 0.852] | 0.648 [0.636, 0.658] | 0.629 [0.597, 0.642] |
| Caddy H3 / nginx H2 | Metadata | 0.984 [0.960, 1.004] | 0.983 [0.965, 0.990] | 0.984 [0.958, 1.002] | 0.978 [0.965, 0.983] |

## Sensitivity to the two shaper seeds

Each row is the median of eight paired ratios. A seed selects the
pair of consecutive seeds for the two directions. The same seeds
can drop different application bytes in different protocols. In
particular, the file rate ratio against Caddy changes from 1.003 to
0.968. Both seeds favor the candidate for file throughput and CPU
against previous Go. Both show higher CPU costs against nginx.

| Comparison | Body | Seed | Rate | CPU | First p50 | First p95 | Completion p50 | Completion p95 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Candidate H3 / nginx H2 | File | 20261222 | 1.491 | 3.465 | 0.927 | 0.838 | 0.676 | 0.657 |
| Candidate H3 / nginx H2 | File | 20261224 | 1.544 | 3.345 | 0.916 | 0.576 | 0.648 | 0.614 |
| Candidate H3 / nginx H2 | Metadata | 20261222 | 1.113 | 1.469 | 0.966 | 0.969 | 0.966 | 0.968 |
| Candidate H3 / nginx H2 | Metadata | 20261224 | 1.107 | 1.244 | 0.994 | 0.993 | 0.993 | 0.988 |
| Candidate H3 / Caddy H3 | File | 20261222 | 1.003 | 0.969 | 0.999 | 1.015 | 1.001 | 1.019 |
| Candidate H3 / Caddy H3 | File | 20261224 | 0.968 | 0.965 | 1.001 | 1.038 | 1.012 | 1.040 |
| Candidate H3 / Caddy H3 | Metadata | 20261222 | 0.991 | 1.009 | 0.982 | 0.995 | 0.982 | 0.995 |
| Candidate H3 / Caddy H3 | Metadata | 20261224 | 0.977 | 0.926 | 1.004 | 1.012 | 1.004 | 1.012 |
| Candidate H3 / Previous Go H3 | File | 20261222 | 1.016 | 0.886 | 0.954 | 0.947 | 0.963 | 0.997 |
| Candidate H3 / Previous Go H3 | File | 20261224 | 1.066 | 0.870 | 0.955 | 0.980 | 0.945 | 0.955 |
| Candidate H3 / Previous Go H3 | Metadata | 20261222 | 0.996 | 0.352 | 0.993 | 1.037 | 0.993 | 1.037 |
| Candidate H3 / Previous Go H3 | Metadata | 20261224 | 0.965 | 0.311 | 1.007 | 1.046 | 1.007 | 1.050 |
| Previous Go H3 / nginx H2 | File | 20261222 | 1.457 | 3.897 | 0.970 | 0.902 | 0.704 | 0.671 |
| Previous Go H3 / nginx H2 | File | 20261224 | 1.480 | 3.801 | 0.959 | 0.581 | 0.688 | 0.654 |
| Previous Go H3 / nginx H2 | Metadata | 20261222 | 1.100 | 4.338 | 0.987 | 0.951 | 0.986 | 0.941 |
| Previous Go H3 / nginx H2 | Metadata | 20261224 | 1.133 | 4.046 | 0.975 | 0.943 | 0.975 | 0.941 |
| Previous Go H3 / Caddy H3 | File | 20261222 | 0.964 | 1.079 | 1.047 | 1.050 | 1.070 | 1.027 |
| Previous Go H3 / Caddy H3 | File | 20261224 | 0.913 | 1.122 | 1.048 | 1.061 | 1.089 | 1.098 |
| Previous Go H3 / Caddy H3 | Metadata | 20261222 | 0.980 | 2.863 | 1.018 | 0.977 | 1.018 | 0.977 |
| Previous Go H3 / Caddy H3 | Metadata | 20261224 | 1.005 | 3.061 | 0.994 | 0.964 | 0.994 | 0.964 |
| Caddy H3 / nginx H2 | File | 20261222 | 1.504 | 3.577 | 0.927 | 0.834 | 0.661 | 0.648 |
| Caddy H3 / nginx H2 | File | 20261224 | 1.594 | 3.429 | 0.917 | 0.558 | 0.634 | 0.595 |
| Caddy H3 / nginx H2 | Metadata | 20261222 | 1.122 | 1.427 | 0.968 | 0.979 | 0.968 | 0.975 |
| Caddy H3 / nginx H2 | Metadata | 20261224 | 1.124 | 1.315 | 0.990 | 0.986 | 0.990 | 0.982 |

## Lower bound on the remaining CPU problem

The first number is the median of the edge process CPU divided by
the full control's server CPU. The count is the number of blocks
where that one process exceeds the allowance for the entire server.
The last number is the median fraction of current edge CPU that
would have to disappear to reach the 1.10 allowance with engine CPU
unchanged. Compute it per pair as
`(candidate CPU − 1.10 × control CPU) / candidate edge CPU`.
These are conditional calculations. They do not predict what an
implementation could save or whether an interval would pass.

| Comparison | Body | Edge / full control | Blocks above 1.10 | Edge cut to 1.10 |
|---|---|---:|---:|---:|
| Candidate H3 / nginx H2 | File | 2.778 | 16 of 16 | 82.4% |
| Candidate H3 / nginx H2 | Metadata | 0.492 | 0 of 16 | 45.2% |
| Candidate H3 / Caddy H3 | File | 0.788 | 0 of 16 | None at median |
| Candidate H3 / Caddy H3 | Metadata | 0.361 | 0 of 16 | None at median |
| Candidate H3 / Previous Go H3 | File | 0.722 | 0 of 16 | None at median |
| Candidate H3 / Previous Go H3 | Metadata | 0.120 | 0 of 16 | None at median |

## Exploratory breakdown of file edge CPU

The guest recorded user and system ticks for each edge process.
Divide by 100 ticks per second and 200 timed requests, then take
the median over 16 blocks. User time includes application and
runtime work. System time covers kernel work charged to the process.
These numbers cannot isolate particular functions, schedulers or
system calls.

| Stack | User ms per file | System ms per file | User above allowance | System above allowance |
|---|---:|---:|---:|---:|
| Candidate H3 | 14.150 | 14.050 | 16 of 16 | 16 of 16 |
| Previous Go H3 | 15.850 | 14.450 | 16 of 16 | 16 of 16 |
| Caddy H3 | 14.750 | 15.275 | 16 of 16 | 16 of 16 |
| nginx H2 | 2.150 | 1.500 | 0 of 16 | 0 of 16 |

For each column separately, subtract two ticks and the CPU span
of both sampling reads before comparing with 110% of the matched
nginx **plus engine** CPU. The counts show how often that component
alone still exceeded the allowance. This conservative sensitivity
check was added after timing. It does not replace the calibrated
process clocks. Independently rounded tick medians need not sum
to the median of those higher-resolution measurements.
