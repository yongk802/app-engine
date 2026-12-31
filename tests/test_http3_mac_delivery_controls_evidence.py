"""Independently recheck both control preflights and matched Mac series."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery"
SOURCE = "baf045383ab2cd96d788372dd75bb433c947c3d9"
PINS = {
    "mac-reference-4-probe/plan.json.gz": "300802385dbfa715ca888db47254797744c1f4e8d255979ab6d719a216fc8f64",
    "mac-reference-4-probe/block-01.json.gz": "8ac0a02b68a576ddbd5f721807d683e0d0aa70a0fd8887f4b0193562dd85c583",
    "mac-reference-4-probe/block-02.json.gz": "517fe8e4023be30bda1eacd7a82a0bbfdab1072642218a6e4990203f4ef1df50",
    "mac-reference-4-probe/summary.json.gz": "d33023c19e7ac9e8b938c449f078795de999a1bc15f9793c909fe01d93c53d40",
    "mac-reference-4/plan.json.gz": "32cecfb883d7075dc20620869668b1292d0931de264070e9b577b59d407b5883",
    "mac-reference-4/block-01.json.gz": "dd368e037d2e506bfd72f9df87c77880853ca86c7ca77f4857cab7e0ba619695",
    "mac-reference-4/block-02.json.gz": "88830c949057fcd77fe2b4f2ab3d3bf3372e94d8bab42cde17c2910840bb7285",
    "mac-reference-4/block-03.json.gz": "821dae34cc88f540cfe910f2e4960ba0f4a9ea61ac1a64acd48c3dc91235bd10",
    "mac-reference-4/block-04.json.gz": "a7a237c82366300755ad0e18977eaa18109e50500dd2ef0a38ae3654359352d4",
    "mac-reference-4/block-05.json.gz": "8fa93d0f25afc28742c732595c71f52116edc5c12b522636e363131810c1ff61",
    "mac-reference-4/block-06.json.gz": "ed233f72e88769a490557eb23604f03f219e918540186b520704c09e98fb4e8a",
    "mac-reference-4/block-07.json.gz": "60e70fc10662bf55358501ca9c8c8d01d4b74264e4be8d48854f3483040ac493",
    "mac-reference-4/block-08.json.gz": "0c6a9591b43a15c879cdc6d2f03611be015a1d17102439f1b283198171be8e89",
    "mac-reference-4/block-09.json.gz": "9f69a8aed80591a8235ec9ed03fd3addb94b797d54001166ca8d3e8d300b01ff",
    "mac-reference-4/block-10.json.gz": "4351ba58ad443e428b03f0e1b88c3e66954676501a000a66124d91106a71fa5a",
    "mac-reference-4/block-11.json.gz": "35a943b59efbd6b11438cc803845430042110ad347f65265d274c88ed2ee0e5d",
    "mac-reference-4/block-12.json.gz": "4265f5c3af7436a74125bd5cc195ef488b7ad67f4dbdcb429a31e739e9017acb",
    "mac-reference-4/block-13.json.gz": "2b37ecdabd5e85540c4a3a14b8519fb8cfbcc7b78c6a68c3d2d267ec17a4f5f5",
    "mac-reference-4/block-14.json.gz": "0c913d016b4482e4e607991582b6db41add3048fa2e0cc93c110c5f5c3568f14",
    "mac-reference-4/block-15.json.gz": "e42aef5469d136e3d63e184ff699998783c6e0c3c97ba769289bdb6e8dec8696",
    "mac-reference-4/block-16.json.gz": "05fde2951369c33a0aed6e019e565f5300f33160620273231bb453e490a51cd1",
    "mac-reference-4/block-17.json.gz": "4ddf8976f196153df17cb289dc63e154d2c418d9b5fbc608960ea2d5367f4269",
    "mac-reference-4/block-18.json.gz": "5036596e35c254617b71fa2625f72653e1f1436d530beccd89be1a0f7697d3e1",
    "mac-reference-4/block-19.json.gz": "3d0fd0d20c974c72bebdce237624ef76159096e46c0edf9d2ff913c86992728c",
    "mac-reference-4/block-20.json.gz": "de5905c2c3c610f86eed20ad4bbab6a7a308cfdab456eb70fffccbcfad058351",
    "mac-reference-4/summary.json.gz": "51cb1ea332bd0d2890cebd3887fa5d10af9f33e3725ff4f2ce751bc6e3cf3e2e",
    "mac-reference-4/load.json.gz": "87cc3dac5ce2bb37e0f8d4277a6a81e5158fe250bf0ac22bcc3aac9de2ecea66",
    "mac-reference-16-probe/plan.json.gz": "0dc878eb59a02290835e40413af0750370be6494dedeb809d8ac90e84d35263d",
    "mac-reference-16-probe/block-01.json.gz": "1f993ee5286021baea8ea38c6fa0c31c85785d477f9dbab16fff6e62b7fd974b",
    "mac-reference-16-probe/block-02.json.gz": "d7b3d74bb532d938f39fcb2374a4315b25a62b24be6f04109626d9da6cde546a",
    "mac-reference-16-probe/summary.json.gz": "e4a6bd1472dc28dec745f155bcde78baca994b1998dae963f6716aa163145a25",
    "mac-reference-16/plan.json.gz": "fde2fffa50aade29ed1f25506eb4284e07e91f9556589b172ee0255033881c46",
    "mac-reference-16/block-01.json.gz": "0c1f37bfe2ba049469a48d33ca6fc29fa89b7cbaa9b8882f0920f9c7c12ba78b",
    "mac-reference-16/block-02.json.gz": "0d453c8abb4225ce4ef0793b325d73bb5b8c7a1fb80a22e26260b8794d2c45d5",
    "mac-reference-16/block-03.json.gz": "137ecfd2fc8163c1deb165154d28c4bd415c4a1f6687966a2de84bc9800a88be",
    "mac-reference-16/block-04.json.gz": "177aa130b9a75125bee8e1c3802056349659f5fd439e34a483d579c6f1556923",
    "mac-reference-16/block-05.json.gz": "ba8a6f456dae0bfa2d23e61a85c64c46cac65b0e0978019ec13d615f1c69dd3a",
    "mac-reference-16/block-06.json.gz": "a2165a79ceda7aeb50498b763352ee17f3dff002272cd9632c362479bba013cd",
    "mac-reference-16/block-07.json.gz": "516254167d0a01276cebc05bdd29d8fc8e198e3f61b4b9020907404637faf49d",
    "mac-reference-16/block-08.json.gz": "ace9238bcd71c35f2b64a143e41b1778d85ea5fe4862ef15717d8904e92152ce",
    "mac-reference-16/block-09.json.gz": "51590d1f9ab92cba5b40b83880787ba684e1de4984e111693f023cf351dcaea3",
    "mac-reference-16/block-10.json.gz": "7582cfded1307b3720227b345723daada2cab2ce9033df9d4367acf8cc072ac0",
    "mac-reference-16/block-11.json.gz": "cdd2263f0ce44e4c6b8299cd4063580ed1003a5f3b8b770bd1dde6042358f2b5",
    "mac-reference-16/block-12.json.gz": "7cc988d06b967d988e4a641630b9036706bb8f6a634f673608ea38f132cb45b6",
    "mac-reference-16/block-13.json.gz": "bfdc9e8f24cf3f7f19a0bed006ca60e7186105949e98db99a68cedfd02ebdf87",
    "mac-reference-16/block-14.json.gz": "9bbcf949a8ca8f82bc221f3eef550b2359d5c10c681ec03cf467d74c31d370dd",
    "mac-reference-16/block-15.json.gz": "a23ba499095b50110cb77946fbe9d0f87c33f7ca0f07ecb3ccee359fc2d72e95",
    "mac-reference-16/block-16.json.gz": "6511b44a94e2e02f49d2d9b9bc19064cd546a32297f44783c3f568810cd0aab3",
    "mac-reference-16/block-17.json.gz": "87d14813ec15986b2cb9918025a4aba98a41617486b23fbe560fa028924ae9ef",
    "mac-reference-16/block-18.json.gz": "f44d38cea2743b51f9aed02d1b1fcc36701c08744efe5c3fbfd31a0ff090c1b6",
    "mac-reference-16/block-19.json.gz": "b5df9b2232e6d8d87ac3b0ebdd989d9df86050bbeba1a1e1601c9d032c45b994",
    "mac-reference-16/block-20.json.gz": "9680c8b80f02f0de1755cb5eebe79a694b9a6a29950fa8d6bcbf990f38920192",
    "mac-reference-16/summary.json.gz": "0fb0fa2cf7b7b7929e08e8a4b7845bd5ada58ed160b13fd4cf9c551c6171f094",
    "mac-reference-16/load.json.gz": "22f9029cab9aaba6f10c6178580c77bc07047d8108fe7ef6ce7604a20f63dfe2",
}


@pytest.fixture
def controls(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_mac_delivery_controls
    return http3_mac_delivery_controls


@pytest.mark.parametrize("workers,total,primes", [(4, 819200, 2400), (16, 430080, 6720)])
def test_controls_replay(controls, workers, total, primes):
    label = "mac-reference-" + str(workers)
    main = FOLDER / label
    pre = FOLDER / (label + "-probe")
    files = {p.relative_to(FOLDER).as_posix() for d in (pre, main) for p in d.glob("*.json.gz")}
    assert files == {f for f in PINS if f.startswith(label)}
    for path in files:
        assert hashlib.sha256((FOLDER / path).read_bytes()).hexdigest() == PINS[path]
    probe = controls.replay(pre)
    assert probe == controls.ref.load(pre / "summary.json.gz")
    assert probe["successes"] == (2560 if workers == 4 else 1344)
    assert probe["primes"] == (240 if workers == 4 else 672)
    plan = controls.ref.load(main / "plan.json.gz")
    assert plan["environment"]["source"] == SOURCE and plan["preflight"] == controls.ref.digest(probe)
    saved = controls.replay(main, pre)
    assert saved == controls.ref.load(main / "summary.json.gz")
    assert saved["complete"] and saved["release"] == "BLOCKED" and saved["go_default"] is False
    assert saved["successes"] == total and saved["primes"] == primes and len(saved["blocks"]) == 20
    assert len(saved["comparisons"]) == (14 if workers == 4 else 11)
    for contrast, cases in saved["comparisons"].items():
        assert len(cases) == (4 if workers == 4 else 3)
        a, b = contrast.split("/")
        label_a, proto_a = a.split(".")
        label_b, proto_b = b.split(".")
        for key, metrics in cases.items():
            protocol, _, rest = key.partition("-")
            assert protocol == proto_a and set(metrics) == set(controls.METRICS)
            for field, effect in metrics.items():
                expected = [r["arms"][label_a][key][field] / r["arms"][label_b][proto_b + "-" + rest][field]
                            for r in saved["blocks"]]
                assert effect["ratios"] == expected
    sample = controls.ref.load(main / "load.json.gz")
    assert sample["cores"] == 16 and sample["step_ns"] == 15_000_000_000
    values = sample["samples"]
    assert values and all(len(s) == 5 and min(s) >= 0 for s in values)
    assert all(a[0] < b[0] for a, b in zip(values, values[1:]))


def test_changed_preflight_protocol_or_work_never_earns_credit(controls):
    main = FOLDER / "mac-reference-16"
    plan = controls.ref.load(main / "plan.json.gz")
    block = controls.ref.load(main / "block-01.json.gz")
    spec = plan["schedule"][0]
    for label, fields, value in (
        ("caddy2", ("parallelism",), 16),
        ("caddy", ("udp_rebound",), False),
        ("nginx", ("tcp_released",), 1),
        ("two", ("workers", "fallback"), 0),
        ("auto", ("workers", "active"), 1),
        ("two", ("workers", "peak"), 7),
        ("two", ("parallelism", "final"), 16),
        ("auto", ("counters", "private_reads", "identity_hits"), 0),
        ("nginx", ("cells", 0, "successes"), 1023),
        ("caddy2", ("cells", 0, "alpn"), "h2"),
        ("two", ("cells", 0, "p99_ns"), 1),
        ("two", ("cells", 0, "cpu", "cpu_ns"), 1),
    ):
        data = copy.deepcopy(block)
        target = next(a for a in data["arms"] if a["label"] == label)
        for key in fields[:-1]:
            target = target[key]
        assert target[fields[-1]] != value
        target[fields[-1]] = value
        with pytest.raises(ValueError):
            controls.observation(data, spec, plan)
    for change in ({"release": "PASS"}, {"preflight": None}, {"caddy": plan["caddy"] | {"sha256": "0" * 64}}):
        with pytest.raises(ValueError):
            controls.check_plan(plan | change)
