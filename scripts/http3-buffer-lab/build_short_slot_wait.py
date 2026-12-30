"""Generate a separate short-slot-wait-v1 client from the pinned observer in new scratch."""
import argparse
import json
import os
from contextlib import redirect_stdout
from pathlib import Path

from build_overlay import EDGE, HERE, create_overlay, edit_function, insert_once

CLIENT = EDGE / "cmd/resource-client"


def client(source):
    source = insert_once(source, "type event struct {", """type event struct {
    ShortSlot *dispatchTrace `json:"short_slot_wait_v1_ns,omitempty"`""")
    source = insert_once(source, "r.epoch = dispatchEpoch(r.start)", """r.epoch = dispatchEpoch(r.start)
        if r.epoch == 0 { return errors.New("short slot wait requires dispatch timing") }""")
    source = insert_once(source, 'r.schedule(l, duration, 100*time.Millisecond, "short", 6)',
                         "r.scheduleShorts(l, duration)")
    source = edit_function(source, "func (r *run) emit(", [
        ("r.lock.Lock()", """if result.Dispatch != nil && !result.Dispatch.deadline.IsZero() {
            result.ShortSlot, result.Dispatch = result.Dispatch, nil
        }
        r.lock.Lock()"""),
    ])
    return edit_function(source, "func (r *run) perform(", [
        ("if result.Dispatch != nil { result.Dispatch.Send = stampNS() }", """if result.Dispatch != nil {
            stamp := stampNS()
            if !result.Dispatch.deadline.IsZero() && !result.Dispatch.beforeCutoff(stamp) {
                result.Dispatch.Timeout = stampNS()
                result.Start = time.Duration(result.Dispatch.Due - r.epoch).Seconds()
                result.Outcome = "schedule_miss"
                return
            }
            result.Dispatch.Send = stamp
        }"""),
    ])


def build(destination):
    root = destination.absolute()
    root.mkdir(mode=0o700)
    # Keep overlay.json and every existing replacement available for the control.
    with redirect_stdout(None):
        create_overlay(root, queues=True, joint=True, dispatch=True, changes=True)
    overlay = json.loads((root / "overlay.json").read_text())
    replace = overlay["Replace"]
    main = str(CLIENT / "main.go")
    dispatch = str(CLIENT / "lab_dispatch.go")
    if replace.get(main) != str(root / "client_main.go") or replace.get(dispatch) != str(root / "dispatch_client.go"):
        raise ValueError("unexpected client overlay")
    source = client(Path(replace[main]).read_text())
    trace = insert_once(Path(replace[dispatch]).read_text(), "type dispatchTrace struct {",
                        "type dispatchTrace struct {\n\tshortWindow")
    # Only the test binary substitutes a synthetic clock.
    trace = insert_once(trace, "func stampNS() int64 {",
                        "var stampNS = monotonicStampNS\nfunc monotonicStampNS() int64 {")
    for name, content in (("main.go", source), ("lab_dispatch.go", trace)):
        path = root / ("slot_" + name)
        path.write_text(content)
        replace[str(CLIENT / name)] = str(path)
    for name in ("short_slot_wait.go", "short_slot_wait_test.go"):
        if str(CLIENT / name) in replace or (CLIENT / name).exists():
            raise ValueError("client overlay collision")
        path = root / name
        path.write_text((HERE / (name + ".in")).read_text())
        replace[str(CLIENT / name)] = str(path)
    result = root / "short-slot-wait-v1.json"
    result.write_text(json.dumps(overlay, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    os.environ.update(GOPROXY="off", GOSUMDB="off", GOWORK="off", GOTOOLCHAIN="local")
    print(build(args.destination))
