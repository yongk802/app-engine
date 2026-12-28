"""Connect the two pinned Go meters and the credit observer to the guest table."""
import json
from pathlib import Path

import queue_changes
from build_overlay import insert_once

HERE = Path(__file__).resolve().parent


def meter(text):
    return insert_once(text, "labBuffers.version++", """labBuffers.version++
    if labChange != nil {
        largest := bytes
        // A nonzero update with one live owner is itself the maximum.
        if !labFast || bytes == 0 || len(gauge.owners) > 1 {
            for _, live := range gauge.owners { largest = max(largest, live) }
        }
        labChange(name, previous, bytes, gauge.Live, largest, labBuffers.version)
    }""") + """
var labChange func(string, int, int, int, int, uint64)
var labFast bool
func AppEngineLabQueueWatch(notify func(string, int, int, int, int, uint64), fast bool) {
    labBuffers.Lock()
    defer labBuffers.Unlock()
    labChange, labFast = notify, fast
}
"""


def edge(text):
    text = insert_once(text, "type labSlot struct {", "type labSlot struct {\n\tposition int")
    text = insert_once(text, "delete(liveCredits.slots, x)",
                       "slot := liveCredits.slots[x]\n\tdelete(liveCredits.slots, x)")
    for anchor, owner, active in (
        ("data: [3]int{protocol}}", "liveCredits.slots[x]", "true"),
        ("delete(liveCredits.slots, x)", "slot", "false"),
        ("slot.data[column] = n", "slot", "true"),
    ):
        tabs = "\n\t\t" if anchor.endswith("= n") else "\n\t"
        end = anchor + tabs + "liveCredits.version++"
        text = insert_once(text, end, end + tabs +
                           f"if edgeChanges != nil {{ edgeChanges.slot({owner}, {active}, liveCredits.version) }}")
    return text


def extend(root, tls, quic, overlay, dest, add):
    def patch(src, edit):
        target = Path(overlay[str(src)])
        if target.parent != dest:
            raise ValueError("unexpected overlay path")
        target.write_text(edit(target.read_text()))

    for provider in (tls, quic):
        patch(provider/"app_engine_lab_meter.go", meter)
    patch(root/"app_engine_joint.go", edge)
    anchor = "backend, err := newBackendTransports(cfg, target)"
    patch(root/"main.go", lambda text: insert_once(text, anchor, "defer startQueueChanges(cfg.CreditDir)()\n\t"+anchor))
    lines = ["var changeNames = map[string][2]int{"]
    for word, role in ((4, "tls"), (5, "quic")):
        lines.extend(f"{json.dumps(name)}: {{{queue_changes.INDEX[name]}, {word}}},"
                     for name in queue_changes.DOMAINS[role])
    lines.append("}")
    add(root/"lab_changes.go", (HERE/"changes.go.in").read_text()+"\n".join(lines)+"\n", "changes.go")
    add(root/"lab_changes_test.go", (HERE/"changes_test.go.in").read_text(), "changes_test.go")
