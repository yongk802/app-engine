# Conventional performance by workload

**P01 FAIL · P03 FAIL**. See the [reference series](http3-reference-series.md)
for inputs, versions, repetition checks and gaps. All results use the
standalone Apple Silicon lab on loopback. HTTP/3 traffic is outside
these tables. The last two groups have UDP enabled with no advertisement.
The [instrument stop](../superpowers/specs/2026-12-31-http3-static-interruption.md)
before any work in attempt 12 leaves 20 complete blocks in 21 attempts.
Eleven blocks ran in forward order and nine in reverse. No order correction
or change to the registered statistical method was applied.

Two nginx HTTP/2 warm-up responses returned 502 in block 17 before
the 16-client, 1 MiB JSON run. The control could not start its 1,024
measurements. Both Go comparisons share that control. Each of their
three affected metrics fails with 19 pairs and no interval. All
six decisions trace to one control failure.

## Counts of decisions

Each entry lists **pass / blocked / fail** counts for 18 matched cells.
The [frozen gates](acceptance-gates.md) apply to each cell individually.

| Candidate and client | Throughput | p99 latency | CPU per response |
| --- | ---: | ---: | ---: |
| Conventional direct HTTP/1.1 | 1 / 17 / 0 | 0 / 18 / 0 | 8 / 10 / 0 |
| Go TCP only, HTTPS/1.1 | 0 / 6 / 12 | 0 / 10 / 8 | 0 / 0 / 18 |
| Go TCP only, HTTP/2 | 0 / 5 / 13 | 0 / 9 / 9 | 0 / 0 / 18 |
| Go with unadvertised UDP, HTTPS/1.1 | 0 / 6 / 12 | 1 / 9 / 8 | 0 / 0 / 18 |
| Go with unadvertised UDP, HTTP/2 | 0 / 5 / 13 | 1 / 8 / 9 | 0 / 0 / 18 |

## Reading the cells

The first line of each metric gives the decision, median paired ratio
and 95% bootstrap interval. The second shows the two unpaired medians
in natural units, incumbent → candidate. They need not divide to the
paired estimate. Decisions use unrounded values. The throughput lower
bound must reach 0.95. The p99 and CPU upper bounds must be at most
1.10. A bound crossing its threshold leaves the cell blocked unless
a failure independently decides it. P99.9 is unavailable for 1,024
requests per arm per block. CPU covers the full serving stack.

Plain HTTP compares direct Uvicorn builds. Secured rows compare
nginx and the incumbent with the Go edge and candidate engine.
Warm connections are reused. Fresh connections include establishment
and the full TLS handshake when applicable.

### Conventional direct HTTP/1.1

| Connection | Workload | Clients | Responses/s | p99 ms | CPU µs |
| --- | --- | ---: | ---: | ---: | ---: |
| Warm | Engine JSON | 1 | **BLOCKED** 0.982 [0.925, 1.139]<br>2,763 → 2,911 | **BLOCKED** 0.866 [0.721, 1.336]<br>0.696 → 0.657 | **PASS** 1.006 [0.904, 1.074]<br>294.653 → 278.234 |
| Warm | Engine JSON | 4 | **PASS** 1.026 [0.959, 1.066]<br>4,664 → 4,608 | **BLOCKED** 0.950 [0.798, 1.271]<br>1.568 → 1.579 | **PASS** 1.001 [0.969, 1.053]<br>205.950 → 211.503 |
| Warm | Engine JSON | 16 | **BLOCKED** 0.951 [0.829, 1.069]<br>5,222 → 4,684 | **BLOCKED** 0.969 [0.715, 2.222]<br>4.987 → 7.494 | **BLOCKED** 1.032 [0.949, 1.171]<br>190.570 → 207.957 |
| Warm | 1 MiB JSON | 1 | **BLOCKED** 0.964 [0.862, 1.064]<br>211 → 212 | **BLOCKED** 1.118 [0.765, 1.472]<br>13.967 → 12.249 | **BLOCKED** 1.007 [0.966, 1.126]<br>3,444.556 → 3,642.863 |
| Warm | 1 MiB JSON | 4 | **BLOCKED** 0.971 [0.897, 1.093]<br>323 → 316 | **BLOCKED** 1.057 [0.926, 1.477]<br>25.623 → 25.091 | **PASS** 0.987 [0.896, 1.047]<br>3,399.601 → 3,332.664 |
| Warm | 1 MiB JSON | 16 | **BLOCKED** 0.964 [0.827, 1.070]<br>404 → 374 | **BLOCKED** 0.942 [0.788, 1.146]<br>90.333 → 63.466 | **BLOCKED** 1.030 [0.935, 1.130]<br>2,979.412 → 3,071.366 |
| Warm | 1 MiB file | 1 | **BLOCKED** 0.968 [0.904, 1.054]<br>246 → 253 | **BLOCKED** 1.028 [0.781, 1.682]<br>8.616 → 8.840 | **PASS** 1.034 [0.970, 1.100]<br>3,186.303 → 3,118.986 |
| Warm | 1 MiB file | 4 | **BLOCKED** 1.000 [0.850, 1.125]<br>344 → 310 | **BLOCKED** 1.026 [0.967, 1.243]<br>25.360 → 27.225 | **BLOCKED** 1.010 [0.910, 1.132]<br>3,318.228 → 3,331.611 |
| Warm | 1 MiB file | 16 | **BLOCKED** 0.972 [0.901, 1.027]<br>396 → 369 | **BLOCKED** 0.880 [0.657, 1.210]<br>84.578 → 76.463 | **PASS** 1.034 [0.975, 1.094]<br>2,981.036 → 3,149.385 |
| Fresh | Engine JSON | 1 | **BLOCKED** 0.880 [0.736, 1.121]<br>1,951 → 1,799 | **BLOCKED** 1.434 [0.991, 1.946]<br>0.800 → 1.077 | **BLOCKED** 1.126 [0.912, 1.233]<br>410.509 → 444.747 |
| Fresh | Engine JSON | 4 | **BLOCKED** 1.024 [0.944, 1.087]<br>3,142 → 3,054 | **BLOCKED** 0.994 [0.717, 1.544]<br>3.051 → 3.712 | **PASS** 1.016 [0.954, 1.066]<br>296.169 → 310.425 |
| Fresh | Engine JSON | 16 | **BLOCKED** 0.922 [0.906, 1.018]<br>3,823 → 3,793 | **BLOCKED** 1.166 [0.834, 1.447]<br>8.702 → 8.738 | **PASS** 1.053 [0.966, 1.085]<br>246.502 → 250.515 |
| Fresh | 1 MiB JSON | 1 | **BLOCKED** 0.977 [0.805, 1.102]<br>225 → 214 | **BLOCKED** 1.055 [0.916, 1.473]<br>8.998 → 10.833 | **BLOCKED** 1.019 [0.963, 1.114]<br>3,515.351 → 3,658.918 |
| Fresh | 1 MiB JSON | 4 | **BLOCKED** 0.955 [0.868, 1.054]<br>389 → 333 | **BLOCKED** 1.036 [0.926, 1.181]<br>23.265 → 27.029 | **BLOCKED** 1.032 [0.966, 1.124]<br>2,867.167 → 3,159.560 |
| Fresh | 1 MiB JSON | 16 | **BLOCKED** 0.948 [0.913, 1.079]<br>385 → 360 | **BLOCKED** 1.058 [0.796, 1.260]<br>81.272 → 95.157 | **PASS** 1.053 [0.980, 1.078]<br>3,094.280 → 3,152.997 |
| Fresh | 1 MiB file | 1 | **BLOCKED** 1.017 [0.850, 1.123]<br>232 → 212 | **BLOCKED** 0.989 [0.663, 1.260]<br>10.726 → 10.044 | **BLOCKED** 1.019 [0.878, 1.148]<br>3,325.786 → 3,649.301 |
| Fresh | 1 MiB file | 4 | **BLOCKED** 0.900 [0.802, 1.045]<br>341 → 308 | **BLOCKED** 1.376 [0.942, 1.533]<br>27.000 → 28.633 | **BLOCKED** 1.102 [0.919, 1.134]<br>3,287.750 → 3,372.462 |
| Fresh | 1 MiB file | 16 | **BLOCKED** 0.970 [0.793, 1.033]<br>387 → 351 | **BLOCKED** 0.992 [0.683, 1.256]<br>78.463 → 81.189 | **BLOCKED** 1.011 [0.967, 1.145]<br>3,068.073 → 3,334.407 |

### Go TCP only, HTTPS/1.1

| Connection | Workload | Clients | Responses/s | p99 ms | CPU µs |
| --- | --- | ---: | ---: | ---: | ---: |
| Warm | Engine JSON | 1 | **BLOCKED** 0.925 [0.799, 1.274]<br>2,247 → 1,954 | **BLOCKED** 0.966 [0.549, 1.336]<br>0.975 → 0.942 | **FAIL** 1.349 [1.119, 1.587]<br>404.344 → 576.681 |
| Warm | Engine JSON | 4 | **BLOCKED** 0.962 [0.825, 1.080]<br>4,273 → 4,111 | **BLOCKED** 1.003 [0.911, 1.354]<br>1.515 → 1.487 | **FAIL** 1.536 [1.418, 1.666]<br>292.862 → 426.861 |
| Warm | Engine JSON | 16 | **BLOCKED** 0.956 [0.873, 1.028]<br>4,305 → 4,006 | **BLOCKED** 0.924 [0.515, 1.148]<br>9.773 → 6.599 | **FAIL** 1.505 [1.400, 1.602]<br>286.905 → 428.462 |
| Warm | 1 MiB JSON | 1 | **FAIL** 0.659 [0.584, 0.738]<br>216 → 149 | **FAIL** 1.571 [1.277, 2.040]<br>10.453 → 18.799 | **FAIL** 1.797 [1.584, 1.977]<br>4,719.391 → 8,099.206 |
| Warm | 1 MiB JSON | 4 | **FAIL** 0.669 [0.610, 0.806]<br>306 → 227 | **BLOCKED** 1.194 [0.967, 1.836]<br>27.355 → 34.263 | **FAIL** 1.768 [1.573, 1.858]<br>4,477.537 → 7,379.958 |
| Warm | 1 MiB JSON | 16 | **FAIL** 0.649 [0.599, 0.753]<br>346 → 245 | **FAIL** 1.448 [1.193, 1.558]<br>75.623 → 117.340 | **FAIL** 1.809 [1.580, 1.880]<br>4,221.330 → 7,302.041 |
| Warm | 1 MiB file | 1 | **FAIL** 0.648 [0.574, 0.747]<br>199 → 132 | **FAIL** 1.609 [1.182, 2.304]<br>15.709 → 21.266 | **FAIL** 1.724 [1.608, 2.024]<br>4,954.969 → 8,410.446 |
| Warm | 1 MiB file | 4 | **FAIL** 0.728 [0.677, 0.808]<br>303 → 219 | **BLOCKED** 1.248 [1.038, 1.672]<br>28.186 → 38.180 | **FAIL** 1.696 [1.530, 1.721]<br>4,509.656 → 7,232.424 |
| Warm | 1 MiB file | 16 | **FAIL** 0.670 [0.617, 0.773]<br>354 → 248 | **FAIL** 1.363 [1.155, 1.862]<br>82.612 → 129.345 | **FAIL** 1.703 [1.602, 1.864]<br>4,227.920 → 6,921.009 |
| Fresh | Engine JSON | 1 | **BLOCKED** 0.886 [0.801, 1.055]<br>768 → 729 | **BLOCKED** 0.889 [0.611, 1.294]<br>3.724 → 2.547 | **FAIL** 1.508 [1.339, 1.679]<br>749.672 → 1,095.695 |
| Fresh | Engine JSON | 4 | **BLOCKED** 0.901 [0.752, 1.042]<br>2,335 → 2,078 | **BLOCKED** 1.016 [0.859, 1.940]<br>3.503 → 4.597 | **FAIL** 1.651 [1.571, 1.749]<br>626.042 → 1,020.150 |
| Fresh | Engine JSON | 16 | **BLOCKED** 0.873 [0.668, 0.965]<br>3,946 → 3,138 | **BLOCKED** 1.249 [1.036, 2.322]<br>10.009 → 14.465 | **FAIL** 1.886 [1.799, 2.072]<br>484.671 → 915.615 |
| Fresh | 1 MiB JSON | 1 | **FAIL** 0.700 [0.633, 0.792]<br>175 → 120 | **FAIL** 1.610 [1.204, 2.167]<br>17.705 → 23.315 | **FAIL** 1.670 [1.495, 1.826]<br>5,315.176 → 8,743.289 |
| Fresh | 1 MiB JSON | 4 | **FAIL** 0.703 [0.600, 0.822]<br>277 → 202 | **FAIL** 1.254 [1.104, 1.942]<br>29.183 → 35.860 | **FAIL** 1.744 [1.564, 1.788]<br>4,875.667 → 8,578.693 |
| Fresh | 1 MiB JSON | 16 | **FAIL** 0.764 [0.724, 0.868]<br>324 → 262 | **BLOCKED** 1.166 [0.826, 1.426]<br>115.387 → 94.810 | **FAIL** 1.616 [1.526, 1.690]<br>4,619.001 → 7,586.275 |
| Fresh | 1 MiB file | 1 | **FAIL** 0.686 [0.591, 0.840]<br>166 → 127 | **FAIL** 1.308 [1.112, 2.194]<br>18.067 → 22.971 | **FAIL** 1.735 [1.500, 1.910]<br>5,292.025 → 8,952.069 |
| Fresh | 1 MiB file | 4 | **FAIL** 0.673 [0.583, 0.735]<br>297 → 210 | **FAIL** 1.260 [1.171, 1.607]<br>27.476 → 40.121 | **FAIL** 1.742 [1.638, 1.853]<br>4,883.232 → 8,129.923 |
| Fresh | 1 MiB file | 16 | **FAIL** 0.772 [0.690, 0.837]<br>336 → 266 | **BLOCKED** 1.181 [1.011, 1.611]<br>89.837 → 118.356 | **FAIL** 1.641 [1.499, 1.729]<br>4,532.577 → 7,179.493 |

### Go TCP only, HTTP/2

| Connection | Workload | Clients | Responses/s | p99 ms | CPU µs |
| --- | --- | ---: | ---: | ---: | ---: |
| Warm | Engine JSON | 1 | **FAIL** 0.758 [0.653, 0.897]<br>2,273 → 1,713 | **BLOCKED** 1.307 [1.008, 2.151]<br>0.772 → 1.284 | **FAIL** 1.663 [1.617, 1.810]<br>384.002 → 670.994 |
| Warm | Engine JSON | 4 | **BLOCKED** 0.877 [0.773, 1.038]<br>4,184 → 3,697 | **BLOCKED** 1.127 [0.807, 1.290]<br>1.840 → 1.997 | **FAIL** 1.639 [1.565, 1.795]<br>293.114 → 510.715 |
| Warm | Engine JSON | 16 | **BLOCKED** 0.949 [0.912, 1.007]<br>4,358 → 4,159 | **BLOCKED** 0.920 [0.681, 1.348]<br>7.725 → 7.459 | **FAIL** 1.632 [1.557, 1.742]<br>289.555 → 464.642 |
| Warm | 1 MiB JSON | 1 | **FAIL** 0.671 [0.593, 0.736]<br>200 → 129 | **FAIL** 1.813 [1.288, 2.196]<br>11.247 → 20.160 | **FAIL** 2.209 [2.075, 2.319]<br>5,339.519 → 11,916.932 |
| Warm | 1 MiB JSON | 4 | **FAIL** 0.731 [0.654, 0.812]<br>274 → 203 | **BLOCKED** 1.220 [1.050, 1.435]<br>29.371 → 33.897 | **FAIL** 1.966 [1.890, 2.118]<br>5,135.973 → 9,993.292 |
| Warm | 1 MiB JSON | 16 | **FAIL** / unavailable (19 pairs) | **FAIL** / unavailable (19 pairs) | **FAIL** / unavailable (19 pairs) |
| Warm | 1 MiB file | 1 | **FAIL** 0.677 [0.587, 0.708]<br>194 → 134 | **FAIL** 1.644 [1.159, 2.551]<br>18.545 → 20.152 | **FAIL** 2.170 [2.092, 2.264]<br>5,348.261 → 11,741.090 |
| Warm | 1 MiB file | 4 | **FAIL** 0.698 [0.642, 0.747]<br>281 → 194 | **FAIL** 1.347 [1.201, 1.485]<br>28.316 → 39.678 | **FAIL** 2.025 [1.925, 2.134]<br>4,977.806 → 10,522.667 |
| Warm | 1 MiB file | 16 | **FAIL** 0.697 [0.619, 0.759]<br>335 → 246 | **BLOCKED** 1.283 [1.092, 1.555]<br>70.908 → 104.837 | **FAIL** 2.006 [1.915, 2.077]<br>4,763.007 → 9,315.975 |
| Fresh | Engine JSON | 1 | **BLOCKED** 0.871 [0.853, 0.984]<br>761 → 694 | **BLOCKED** 0.849 [0.593, 1.345]<br>3.184 → 2.499 | **FAIL** 1.739 [1.602, 1.893]<br>758.199 → 1,400.099 |
| Fresh | Engine JSON | 4 | **BLOCKED** 0.844 [0.707, 0.975]<br>2,254 → 1,811 | **BLOCKED** 1.106 [0.745, 1.909]<br>3.729 → 4.765 | **FAIL** 2.039 [1.924, 2.278]<br>644.777 → 1,379.237 |
| Fresh | Engine JSON | 16 | **BLOCKED** 0.917 [0.746, 0.981]<br>3,696 → 3,242 | **BLOCKED** 1.277 [0.892, 1.983]<br>9.394 → 10.786 | **FAIL** 2.153 [2.018, 2.249]<br>506.815 → 1,066.697 |
| Fresh | 1 MiB JSON | 1 | **FAIL** 0.698 [0.656, 0.750]<br>167 → 125 | **FAIL** 1.288 [1.162, 1.522]<br>18.466 → 21.437 | **FAIL** 2.102 [1.983, 2.288]<br>6,012.613 → 12,455.528 |
| Fresh | 1 MiB JSON | 4 | **FAIL** 0.711 [0.682, 0.766]<br>296 → 200 | **FAIL** 1.260 [1.158, 1.628]<br>29.228 → 38.438 | **FAIL** 2.038 [1.950, 2.089]<br>5,298.091 → 10,981.340 |
| Fresh | 1 MiB JSON | 16 | **FAIL** 0.732 [0.675, 0.794]<br>338 → 245 | **BLOCKED** 1.226 [0.947, 1.706]<br>107.316 → 123.410 | **FAIL** 1.924 [1.854, 2.033]<br>4,875.985 → 9,552.804 |
| Fresh | 1 MiB file | 1 | **FAIL** 0.689 [0.603, 0.769]<br>162 → 113 | **FAIL** 1.565 [1.101, 2.186]<br>16.519 → 21.685 | **FAIL** 2.134 [1.956, 2.309]<br>5,933.792 → 12,650.255 |
| Fresh | 1 MiB file | 4 | **FAIL** 0.703 [0.640, 0.731]<br>280 → 208 | **FAIL** 1.288 [1.201, 1.704]<br>28.098 → 40.844 | **FAIL** 2.120 [2.028, 2.219]<br>5,277.096 → 10,982.707 |
| Fresh | 1 MiB file | 16 | **FAIL** 0.682 [0.612, 0.742]<br>355 → 238 | **FAIL** 1.623 [1.284, 2.430]<br>86.055 → 139.140 | **FAIL** 2.050 [1.947, 2.135]<br>4,686.610 → 9,786.322 |

### Go with unadvertised UDP, HTTPS/1.1

| Connection | Workload | Clients | Responses/s | p99 ms | CPU µs |
| --- | --- | ---: | ---: | ---: | ---: |
| Warm | Engine JSON | 1 | **BLOCKED** 0.954 [0.818, 1.034]<br>2,247 → 1,844 | **BLOCKED** 1.049 [0.684, 1.653]<br>0.975 → 1.068 | **FAIL** 1.414 [1.271, 1.595]<br>404.344 → 573.775 |
| Warm | Engine JSON | 4 | **BLOCKED** 0.938 [0.856, 0.993]<br>4,273 → 3,808 | **BLOCKED** 1.091 [0.950, 1.556]<br>1.515 → 1.747 | **FAIL** 1.546 [1.430, 1.592]<br>292.862 → 453.492 |
| Warm | Engine JSON | 16 | **BLOCKED** 0.990 [0.937, 1.041]<br>4,305 → 4,291 | **BLOCKED** 1.071 [0.630, 1.213]<br>9.773 → 8.934 | **FAIL** 1.484 [1.406, 1.575]<br>286.905 → 403.750 |
| Warm | 1 MiB JSON | 1 | **FAIL** 0.633 [0.554, 0.719]<br>216 → 151 | **FAIL** 2.171 [1.798, 2.716]<br>10.453 → 19.771 | **FAIL** 1.804 [1.653, 1.991]<br>4,719.391 → 7,859.248 |
| Warm | 1 MiB JSON | 4 | **FAIL** 0.698 [0.657, 0.756]<br>306 → 227 | **FAIL** 1.192 [1.152, 1.437]<br>27.355 → 33.283 | **FAIL** 1.676 [1.620, 1.751]<br>4,477.537 → 7,547.568 |
| Warm | 1 MiB JSON | 16 | **FAIL** 0.710 [0.660, 0.784]<br>346 → 250 | **FAIL** 1.460 [1.118, 2.046]<br>75.623 → 128.017 | **FAIL** 1.647 [1.575, 1.737]<br>4,221.330 → 7,160.573 |
| Warm | 1 MiB file | 1 | **FAIL** 0.664 [0.611, 0.768]<br>199 → 144 | **FAIL** 1.475 [1.245, 1.696]<br>15.709 → 21.837 | **FAIL** 1.768 [1.561, 1.905]<br>4,954.969 → 8,310.107 |
| Warm | 1 MiB file | 4 | **FAIL** 0.710 [0.667, 0.770]<br>303 → 212 | **FAIL** 1.302 [1.120, 1.625]<br>28.186 → 36.168 | **FAIL** 1.648 [1.560, 1.737]<br>4,509.656 → 7,541.666 |
| Warm | 1 MiB file | 16 | **FAIL** 0.709 [0.693, 0.836]<br>354 → 260 | **BLOCKED** 1.264 [0.998, 1.724]<br>82.612 → 121.409 | **FAIL** 1.654 [1.540, 1.740]<br>4,227.920 → 6,838.213 |
| Fresh | Engine JSON | 1 | **BLOCKED** 0.842 [0.766, 0.968]<br>768 → 698 | **BLOCKED** 0.895 [0.506, 1.576]<br>3.724 → 2.265 | **FAIL** 1.553 [1.391, 1.692]<br>749.672 → 1,142.309 |
| Fresh | Engine JSON | 4 | **BLOCKED** 0.932 [0.905, 1.088]<br>2,335 → 2,314 | **PASS** 0.964 [0.782, 1.074]<br>3.503 → 2.855 | **FAIL** 1.696 [1.466, 1.752]<br>626.042 → 1,043.403 |
| Fresh | Engine JSON | 16 | **BLOCKED** 0.928 [0.766, 1.025]<br>3,946 → 3,532 | **BLOCKED** 1.212 [0.962, 1.696]<br>10.009 → 12.614 | **FAIL** 1.942 [1.829, 2.044]<br>484.671 → 903.490 |
| Fresh | 1 MiB JSON | 1 | **FAIL** 0.756 [0.677, 0.811]<br>175 → 135 | **FAIL** 1.279 [1.126, 1.519]<br>17.705 → 21.542 | **FAIL** 1.572 [1.522, 1.751]<br>5,315.176 → 8,488.630 |
| Fresh | 1 MiB JSON | 4 | **FAIL** 0.714 [0.666, 0.778]<br>277 → 217 | **BLOCKED** 1.226 [1.090, 1.814]<br>29.183 → 40.778 | **FAIL** 1.706 [1.619, 1.724]<br>4,875.667 → 7,950.036 |
| Fresh | 1 MiB JSON | 16 | **FAIL** 0.815 [0.739, 0.876]<br>324 → 270 | **BLOCKED** 1.073 [0.788, 1.262]<br>115.387 → 89.099 | **FAIL** 1.594 [1.537, 1.640]<br>4,619.001 → 7,233.873 |
| Fresh | 1 MiB file | 1 | **FAIL** 0.715 [0.662, 0.813]<br>166 → 130 | **FAIL** 1.488 [1.284, 1.955]<br>18.067 → 20.201 | **FAIL** 1.646 [1.483, 1.806]<br>5,292.025 → 8,681.124 |
| Fresh | 1 MiB file | 4 | **FAIL** 0.722 [0.667, 0.777]<br>297 → 217 | **FAIL** 1.286 [1.130, 1.503]<br>27.476 → 35.173 | **FAIL** 1.680 [1.623, 1.767]<br>4,883.232 → 8,333.541 |
| Fresh | 1 MiB file | 16 | **FAIL** 0.722 [0.679, 0.836]<br>336 → 257 | **BLOCKED** 1.217 [0.963, 1.486]<br>89.837 → 95.835 | **FAIL** 1.683 [1.536, 1.769]<br>4,532.577 → 7,413.742 |

### Go with unadvertised UDP, HTTP/2

| Connection | Workload | Clients | Responses/s | p99 ms | CPU µs |
| --- | --- | ---: | ---: | ---: | ---: |
| Warm | Engine JSON | 1 | **FAIL** 0.809 [0.680, 0.897]<br>2,273 → 1,867 | **BLOCKED** 1.254 [0.842, 1.813]<br>0.772 → 0.967 | **FAIL** 1.715 [1.506, 1.752]<br>384.002 → 644.871 |
| Warm | Engine JSON | 4 | **BLOCKED** 0.977 [0.896, 1.000]<br>4,184 → 4,010 | **BLOCKED** 0.903 [0.683, 1.123]<br>1.840 → 1.821 | **FAIL** 1.655 [1.505, 1.714]<br>293.114 → 486.284 |
| Warm | Engine JSON | 16 | **BLOCKED** 0.989 [0.934, 1.025]<br>4,358 → 4,274 | **PASS** 0.638 [0.570, 0.889]<br>7.725 → 4.861 | **FAIL** 1.618 [1.564, 1.701]<br>289.555 → 461.139 |
| Warm | 1 MiB JSON | 1 | **FAIL** 0.693 [0.660, 0.738]<br>200 → 137 | **FAIL** 1.682 [1.161, 2.193]<br>11.247 → 20.872 | **FAIL** 2.168 [2.056, 2.217]<br>5,339.519 → 11,352.825 |
| Warm | 1 MiB JSON | 4 | **FAIL** 0.769 [0.717, 0.789]<br>274 → 214 | **FAIL** 1.164 [1.122, 1.288]<br>29.371 → 35.853 | **FAIL** 1.977 [1.876, 2.063]<br>5,135.973 → 10,120.256 |
| Warm | 1 MiB JSON | 16 | **FAIL** / unavailable (19 pairs) | **FAIL** / unavailable (19 pairs) | **FAIL** / unavailable (19 pairs) |
| Warm | 1 MiB file | 1 | **FAIL** 0.690 [0.632, 0.749]<br>194 → 137 | **BLOCKED** 1.172 [1.079, 1.653]<br>18.545 → 19.866 | **FAIL** 2.147 [2.078, 2.267]<br>5,348.261 → 11,517.809 |
| Warm | 1 MiB file | 4 | **FAIL** 0.756 [0.688, 0.811]<br>281 → 208 | **BLOCKED** 1.211 [1.055, 1.371]<br>28.316 → 38.626 | **FAIL** 1.944 [1.902, 2.098]<br>4,977.806 → 10,076.311 |
| Warm | 1 MiB file | 16 | **FAIL** 0.713 [0.643, 0.805]<br>335 → 240 | **FAIL** 1.586 [1.120, 2.341]<br>70.908 → 136.389 | **FAIL** 1.949 [1.906, 2.028]<br>4,763.007 → 9,219.719 |
| Fresh | Engine JSON | 1 | **BLOCKED** 0.895 [0.832, 0.959]<br>761 → 664 | **BLOCKED** 0.948 [0.741, 1.226]<br>3.184 → 2.315 | **FAIL** 1.799 [1.688, 1.946]<br>758.199 → 1,395.036 |
| Fresh | Engine JSON | 4 | **BLOCKED** 0.937 [0.783, 1.016]<br>2,254 → 1,965 | **BLOCKED** 0.991 [0.728, 1.325]<br>3.729 → 4.251 | **FAIL** 2.067 [1.863, 2.134]<br>644.777 → 1,363.803 |
| Fresh | Engine JSON | 16 | **BLOCKED** 0.865 [0.818, 1.006]<br>3,696 → 3,256 | **BLOCKED** 1.300 [0.865, 1.507]<br>9.394 → 11.007 | **FAIL** 2.094 [1.887, 2.242]<br>506.815 → 1,045.132 |
| Fresh | 1 MiB JSON | 1 | **FAIL** 0.693 [0.644, 0.753]<br>167 → 106 | **FAIL** 1.323 [1.141, 1.863]<br>18.466 → 23.365 | **FAIL** 2.204 [1.994, 2.262]<br>6,012.613 → 12,866.572 |
| Fresh | 1 MiB JSON | 4 | **FAIL** 0.722 [0.633, 0.781]<br>296 → 207 | **FAIL** 1.308 [1.134, 1.451]<br>29.228 → 35.656 | **FAIL** 2.036 [1.929, 2.128]<br>5,298.091 → 10,727.489 |
| Fresh | 1 MiB JSON | 16 | **FAIL** 0.763 [0.655, 0.808]<br>338 → 251 | **BLOCKED** 1.283 [0.861, 1.573]<br>107.316 → 124.580 | **FAIL** 1.944 [1.858, 1.997]<br>4,875.985 → 9,567.838 |
| Fresh | 1 MiB file | 1 | **FAIL** 0.732 [0.680, 0.788]<br>162 → 120 | **FAIL** 1.411 [1.221, 1.855]<br>16.519 → 22.458 | **FAIL** 2.082 [1.994, 2.148]<br>5,933.792 → 12,510.627 |
| Fresh | 1 MiB file | 4 | **FAIL** 0.744 [0.660, 0.795]<br>280 → 208 | **FAIL** 1.201 [1.121, 1.618]<br>28.098 → 35.611 | **FAIL** 2.018 [1.973, 2.098]<br>5,277.096 → 10,935.628 |
| Fresh | 1 MiB file | 16 | **FAIL** 0.705 [0.678, 0.798]<br>355 → 237 | **FAIL** 1.371 [1.156, 1.542]<br>86.055 → 122.492 | **FAIL** 2.004 [1.900, 2.091]<br>4,686.610 → 9,612.438 |

## Sensitivity to collection order

Each entry shows **incumbent first / candidate first**. Within each
workload cell, split paired candidate-to-incumbent ratios into the
11 forward and nine reverse blocks. Take the median of the available
cell medians in each order. Parentheses give the count of cells with
all 20 matched observations. The two HTTP/2 rows omit the cell with
failed priming in both halves of this descriptive table only. Its
failures remain in the grade. This describes order sensitivity and drift
on a shared host. It cannot separate their effects, reweight the run,
or replace the confidence interval for an individual cell.

| Candidate and client | Throughput | p99 latency | CPU per response |
| --- | ---: | ---: | ---: |
| Conventional direct HTTP/1.1 | 0.964 (18/18) / 0.981 (18/18) | 0.991 (18/18) / 1.032 (18/18) | 1.037 (18/18) / 0.998 (18/18) |
| Go TCP only, HTTPS/1.1 | 0.766 (18/18) / 0.684 (18/18) | 1.232 (18/18) / 1.210 (18/18) | 1.614 (18/18) / 1.766 (18/18) |
| Go TCP only, HTTP/2 | 0.727 (17/18) / 0.705 (17/18) | 1.232 (17/18) / 1.328 (17/18) | 1.980 (17/18) / 2.073 (17/18) |
| Go with unadvertised UDP, HTTPS/1.1 | 0.745 (18/18) / 0.731 (18/18) | 1.238 (18/18) / 1.230 (18/18) | 1.629 (18/18) / 1.663 (18/18) |
| Go with unadvertised UDP, HTTP/2 | 0.780 (17/18) / 0.731 (17/18) | 1.133 (17/18) / 1.290 (17/18) | 1.938 (17/18) / 2.035 (17/18) |

## Setup, delivery, CPU and resident memory at four clients

The middle concurrency gives context for the full set of decisions above.
Each time is in milliseconds. Take a median in each of the 20 blocks,
then a median across blocks. Completion p50 and p95 instead use the
registered nearest-rank percentile per block before the second step.
The [client](../../scripts/http3-edge/cmd/cell-client/sample.go) reports
its first read of body data, which includes initial body bytes and
response checks. TCP and TLS use the client trace intervals. Zero
for either setup phase means no such work on that exchange.

Other is time to first data less those two intervals on the same
request. It can include request construction, scheduling, forwarding,
private TLS, app work and verification. Finish is the remaining time
including body verification and close. The separate medians need not
add to the total. None of these durations isolates the private handshake.

Engine and edge columns give CPU microseconds per successful response.
Divide each calibrated stack total in proportion to process user plus
system ticks within each block before taking medians. The dash means
there was no edge. These columns locate process costs. They cannot
isolate algorithms or attribute costs to a particular handshake.

RSS is the largest summed serving-process snapshot in MiB among the
40 start and end observations per row. Pages may be shared. The samples
can miss peaks and reflect earlier workloads on the same processes.
They cannot quantify memory per connection or qualify sustained memory.

### Four clients, Engine JSON

| Path | Mode | TCP | TLS | First data | Other | Finish | p50 | p95 | RSS | Engine | Edge |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Uvicorn incumbent | warm | 0.000 | 0.000 | 0.780 | 0.780 | 0.000 | 0.780 | 1.127 | 94.5 | 205.95 | — |
| Uvicorn incumbent | fresh | 0.067 | 0.000 | 1.135 | 1.064 | 0.000 | 1.135 | 1.642 | 94.9 | 296.17 | — |
| Uvicorn candidate | warm | 0.000 | 0.000 | 0.808 | 0.808 | 0.000 | 0.808 | 1.140 | 95.2 | 211.50 | — |
| Uvicorn candidate | fresh | 0.065 | 0.000 | 1.175 | 1.087 | 0.000 | 1.175 | 1.593 | 95.9 | 310.42 | — |
| nginx H1 | warm | 0.000 | 0.000 | 0.875 | 0.875 | 0.000 | 0.875 | 1.269 | 106.5 | 228.97 | 62.93 |
| nginx H1 | fresh | 0.078 | 0.658 | 1.556 | 0.797 | 0.000 | 1.556 | 2.263 | 105.9 | 332.28 | 293.76 |
| Go H1 | warm | 0.000 | 0.000 | 0.926 | 0.926 | 0.000 | 0.926 | 1.258 | 153.7 | 241.93 | 188.01 |
| Go H1 | fresh | 0.088 | 0.723 | 1.754 | 0.886 | 0.000 | 1.754 | 2.816 | 153.1 | 363.35 | 646.29 |
| Go H1, UDP on | warm | 0.000 | 0.000 | 0.929 | 0.929 | 0.000 | 0.929 | 1.443 | 156.2 | 250.67 | 202.89 |
| Go H1, UDP on | fresh | 0.080 | 0.670 | 1.632 | 0.818 | 0.000 | 1.632 | 2.237 | 156.2 | 348.94 | 684.72 |
| nginx H2 | warm | 0.000 | 0.000 | 0.893 | 0.893 | 0.002 | 0.897 | 1.262 | 106.8 | 232.64 | 61.52 |
| nginx H2 | fresh | 0.080 | 0.676 | 1.614 | 0.821 | 0.002 | 1.617 | 2.423 | 106.4 | 334.65 | 310.12 |
| Go H2 | warm | 0.000 | 0.000 | 0.963 | 0.963 | 0.002 | 0.972 | 1.508 | 163.9 | 262.97 | 245.32 |
| Go H2 | fresh | 0.092 | 0.788 | 1.921 | 1.019 | 0.003 | 1.942 | 3.125 | 156.3 | 384.50 | 973.54 |
| Go H2, UDP on | warm | 0.000 | 0.000 | 0.922 | 0.922 | 0.002 | 0.929 | 1.439 | 158.3 | 246.10 | 237.98 |
| Go H2, UDP on | fresh | 0.087 | 0.736 | 1.832 | 0.941 | 0.003 | 1.846 | 2.640 | 158.7 | 370.66 | 969.19 |

### Four clients, 1 MiB JSON

| Path | Mode | TCP | TLS | First data | Other | Finish | p50 | p95 | RSS | Engine | Edge |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Uvicorn incumbent | warm | 0.000 | 0.000 | 3.808 | 3.808 | 7.937 | 11.651 | 15.645 | 94.5 | 3399.60 | — |
| Uvicorn incumbent | fresh | 0.090 | 0.000 | 4.379 | 4.300 | 5.914 | 9.670 | 14.021 | 94.1 | 2867.17 | — |
| Uvicorn candidate | warm | 0.000 | 0.000 | 3.854 | 3.854 | 7.722 | 11.354 | 16.116 | 95.9 | 3332.66 | — |
| Uvicorn candidate | fresh | 0.100 | 0.000 | 4.577 | 4.469 | 6.525 | 10.620 | 16.076 | 96.4 | 3159.56 | — |
| nginx H1 | warm | 0.000 | 0.000 | 3.922 | 3.922 | 8.333 | 12.267 | 16.867 | 106.5 | 3482.30 | 996.34 |
| nginx H1 | fresh | 0.115 | 0.865 | 5.871 | 4.844 | 6.803 | 12.858 | 19.257 | 104.8 | 3568.74 | 1310.51 |
| Go H1 | warm | 0.000 | 0.000 | 7.775 | 7.775 | 8.769 | 16.385 | 21.471 | 154.3 | 4629.82 | 2771.33 |
| Go H1 | fresh | 0.123 | 0.887 | 9.159 | 8.105 | 8.459 | 17.776 | 26.980 | 153.9 | 5053.04 | 3501.77 |
| Go H1, UDP on | warm | 0.000 | 0.000 | 7.739 | 7.739 | 8.771 | 16.749 | 24.028 | 156.0 | 4727.19 | 2806.66 |
| Go H1, UDP on | fresh | 0.113 | 0.846 | 8.648 | 7.653 | 7.785 | 16.492 | 25.263 | 152.5 | 4566.13 | 3368.65 |
| nginx H2 | warm | 0.000 | 0.000 | 4.215 | 4.215 | 9.464 | 13.649 | 19.627 | 106.2 | 3731.53 | 1389.35 |
| nginx H2 | fresh | 0.115 | 0.852 | 5.974 | 4.944 | 7.038 | 13.079 | 19.724 | 106.3 | 3690.59 | 1632.29 |
| Go H2 | warm | 0.000 | 0.000 | 8.111 | 8.111 | 10.318 | 18.517 | 26.356 | 162.8 | 4943.29 | 5095.82 |
| Go H2 | fresh | 0.124 | 0.893 | 9.294 | 8.233 | 9.540 | 18.968 | 27.899 | 161.8 | 4999.66 | 5887.24 |
| Go H2, UDP on | warm | 0.000 | 0.000 | 7.967 | 7.967 | 9.544 | 17.638 | 27.881 | 158.3 | 4891.20 | 5178.86 |
| Go H2, UDP on | fresh | 0.119 | 0.824 | 8.978 | 7.909 | 9.129 | 18.240 | 25.812 | 158.5 | 4848.63 | 5818.69 |

### Four clients, 1 MiB file

| Path | Mode | TCP | TLS | First data | Other | Finish | p50 | p95 | RSS | Engine | Edge |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Uvicorn incumbent | warm | 0.000 | 0.000 | 3.558 | 3.558 | 7.551 | 11.282 | 14.835 | 94.9 | 3318.23 | — |
| Uvicorn incumbent | fresh | 0.099 | 0.000 | 4.484 | 4.381 | 6.867 | 11.158 | 16.125 | 95.2 | 3287.75 | — |
| Uvicorn candidate | warm | 0.000 | 0.000 | 3.946 | 3.946 | 7.934 | 11.631 | 16.963 | 96.0 | 3331.61 | — |
| Uvicorn candidate | fresh | 0.103 | 0.000 | 4.574 | 4.475 | 7.237 | 11.749 | 16.940 | 95.9 | 3372.46 | — |
| nginx H1 | warm | 0.000 | 0.000 | 4.093 | 4.093 | 8.468 | 12.610 | 17.149 | 106.5 | 3497.51 | 1003.17 |
| nginx H1 | fresh | 0.111 | 0.837 | 5.826 | 4.858 | 6.532 | 12.413 | 17.416 | 106.5 | 3584.06 | 1299.17 |
| Go H1 | warm | 0.000 | 0.000 | 7.825 | 7.825 | 9.014 | 17.096 | 26.353 | 153.8 | 4527.98 | 2727.33 |
| Go H1 | fresh | 0.116 | 0.840 | 8.834 | 7.853 | 7.923 | 16.754 | 24.822 | 153.9 | 4760.41 | 3369.52 |
| Go H1, UDP on | warm | 0.000 | 0.000 | 7.908 | 7.908 | 9.151 | 16.921 | 28.955 | 156.0 | 4676.67 | 2814.19 |
| Go H1, UDP on | fresh | 0.116 | 0.877 | 8.961 | 7.896 | 8.205 | 17.249 | 26.609 | 155.9 | 4834.84 | 3448.15 |
| nginx H2 | warm | 0.000 | 0.000 | 4.270 | 4.270 | 9.099 | 13.055 | 19.313 | 106.2 | 3659.36 | 1340.08 |
| nginx H2 | fresh | 0.112 | 0.842 | 5.924 | 4.921 | 7.343 | 13.408 | 18.627 | 106.4 | 3626.81 | 1645.20 |
| Go H2 | warm | 0.000 | 0.000 | 8.353 | 8.353 | 10.476 | 18.434 | 29.061 | 163.1 | 5022.76 | 5224.66 |
| Go H2 | fresh | 0.120 | 0.864 | 9.030 | 8.003 | 9.259 | 18.237 | 27.209 | 158.8 | 4933.33 | 5981.44 |
| Go H2, UDP on | warm | 0.000 | 0.000 | 8.050 | 8.050 | 10.123 | 17.567 | 27.197 | 158.2 | 4879.56 | 5161.80 |
| Go H2, UDP on | fresh | 0.116 | 0.831 | 8.987 | 7.987 | 8.844 | 17.973 | 24.810 | 158.5 | 4885.77 | 5964.76 |
