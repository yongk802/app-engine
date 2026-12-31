# Keep one verified descriptor per overflow response

The [completion experiment](2026-12-31-http3-overflow-completion.md)
reduced the scheduling delay but did not restore H2 completion p95.
Test the cost of repeating two opens and two closes per file chunk.

Retain the selected read-only descriptor only within this response.
At initial open preserve the directory-relative, non-following and
nonblocking checks. Before later pulls verify the direct directory
and the regular file with non-following stats. Check the expected
device, inode, size, mtime and ctime. Read only from the pinned
descriptor and recheck it before returning each chunk. Close it
on EOF before dispatching the final bytes, or after a failed read.
After abandonment or cancellation, wait for outstanding I/O, close
once and keep admission occupied through close. Test a stalled close,
a rejected pool operation and a directory replaced by a link.

Retain at most one file per active overflow response, including a
detached read or close. That is at most 56 in addition to the eight
dedicated slots, plus temporary directory descriptors at open. The
ordinary reader also holds a descriptor between pulls. This adds
idle descriptor time versus the per-pull experiment and saves
filesystem work. Keep the original queue, 64 KiB pull ceiling, no
read-ahead and no file sharing between requests. Keep the feature
off and the previous experiment available as a control.

Use the [three-arm design](2026-12-31-http3-queued-overflow.md)
unaltered with the ordinary, reopen-per-chunk
(`5548a4aeae6cc8841cd0958ff0c41c45b08f9e40`) and retained
descriptor variants. All 55,296 timed responses, 3,456 primes,
576 preflight responses and 288 preflight primes must verify.
Use the original intervals and limits. Require a completion p95
upper bound below 1 on both large H2 transfers against reopening.
Check non-regression against ordinary with lower rate bound 0.95
and upper CPU and p95 bounds 1.10. Report every miss and uncertain
result separately. Do not credit a faster outcome with failed checks.
