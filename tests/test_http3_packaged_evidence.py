"""Replay standalone artifact evidence. Compiling for a target does not qualify it."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
PINS = {
    "redaction-643ceed-replay-run.json": "d2c8458d660ce0f9eab0ea7bc393a5cfc4301a8311328e2ad380e188eab2dd32",
    "redaction-643ceed-replay-pins.json": "cf7eff068ec2e9a17516754aa4dd6dfb491bde364c3b3bdd0cd68d5c56d0bddf",
    "installed-643ceed-failed.json": "339ba6ab263326dea56e84793c338fe839dfe8575f4bfdd01847a1372bfebedb",
    "legacy-643ceed.json": "99d28afeaa34dded41b1df74d64a3a659e718e2e2aafcfe2631ba8cab225ad7f",
    "switch-643ceed.json": "aaeeefd83ff808a041ecbdf3b58d4e172308fc667a0c9e908baa774d74fa7458",
    "linux-switch-643ceed.json": "61fab8b470cff547951af67aa9dc83323c0f95ec5054094f58109a7b62fd985e",
    "installed-643ceed-check-1.json": "2048f62e3f9ade46dab8e48051f4b75aeb9eb7d20a0d34c3f0179827e7eecf1d",
    "installed-643ceed-check-2.json": "f5ac25b40635c2fa994c44f8fe0029a4e305e57c2117598b8d1758611017d329",
    "installed-643ceed-check-3.json": "e0f78545a71eee89f97c955864d781814a18d1b73cf0bdab8456ac78c0994790",
    "launcher-origin-original.json": "488cb61e608a8edeb59558d72eb7c8832735cf0fe7dcf4a43cffb8874e2b0e35",
    "launcher-origin-reference.json": "81e16ee72f53fba20b4b6b4fd9f6e0bf29d088db4d05045eaae4e9b4b8e214b4",
    "launcher-origin-fixed.json": "f9f31cee6351c97b96f781c9c149439afac6de0b4475049df3abc1fb2dc14583",
    "launcher-origin-current.json": "9ac42b0ea3ca58c254429a2c82bfd0f7ec22102eb022ebe814234fbaa0057d65",
    "launcher-origin-offline-65339ad.json": "96bc90fa445c99c9020692d300146f6cef0ead9617205395c5599b5f4be381f6",
    "launcher-development-643ceed.json": "33e6eafe1b013ba1bdacebe607d86dd01e247884f5d2cddab28280cbe977981b",
    "package-643ceed.json": "e84f165ee3e060dc262a23fbc193942708d9b78e988fb759a98f506ade329425",
    "launcher-643ceed.json": "41f3b3d49658f3e35b5ae8db31dbc132cc5d3361fe0ce35511b74269706aeb02",
    "public-browser-643ceed-replay-run.json": "df73d5d84ddf7eb2556df2f30129f681072c1345dbb6f0587b7abd304edd1d25",
    "public-browser-643ceed-replay-observations.json": "47bb4574d0bb3cfa7cdfce0b956217a082b63a323787b0ea916661b360e68a94",
    "launcher-ci-direct-643ceed.json": "f24510dbd774579aa338a787da4416082073b8eed60b99fbd842ec4bdcc0c6ad",
    "launcher-ci-adapter-643ceed.json": "b873ba6080b1b07a9cd17fbcca4ea9e6c24526b29b8be065dea2e5ffef73b089",
    "launcher-ci-direct-e9502dd.json": "2913621f9b1b26bacc229d5268d6cf98da58e897e17642cdd3aa0048f0fa95f2",
    "launcher-ci-adapter-e9502dd.json": "85f8be481a18c046962a57333af907f7336a16f8db54fbf4ab5a13f2b2fd3748",
    "launcher-e9502dd-timeout.json": "af517ebfac4d07c09c5079eb3a434d15ad96cd4dc2c0f53687be1d627003bfba",
    "launcher-e9502dd-signout.json": "60305e79bc217e19b2d2f49b28e3c8ce7bde9bb3048ba3f2ef8ef581fe5720c7",
    "public-browser-e9502dd-replay-run.json": "82d684635dc3cdcb7b6756fd27b8ce8a005a8730e4fc71677df34e0af063d5bb",
    "public-browser-e9502dd-replay-observations.json": "512f074b0fd8c78d5eac4a68c53edfdf13cfe5001026c8902f59d9bef978b8fc",
    "public-browser-24c4f0b-replay-run.json": "0c874b5248f20ccb8a3af24c0efa3652c012d95017fce02077042f336aa04bfa",
    "public-browser-24c4f0b-replay-observations.json": "8b00170b3567ef1fee1e311ad47e0d23ba6f444c86c29b78c963ae3eac62f579",
    "public-browser-e9502dd.json": "80f3791c0e6bd846fd1cdf4c134e8bacb7668858af33fccc1f628c89d77108b3",
    "public-browser-24c4f0b.json": "2b8368ad255a3575bbfc1bbf4cc5112e5a66a11c9ef9ae82fc98afc684cde215",
    "installed-24c4f0b.json": "dbe737208e4da927dff487500d2cf204b0029ef559047a78c14f72ea41365c04",
    "switch-24c4f0b.json": "1f8a67590aafae7bd573aba1d04923a4773e492b638468427e5996a85f81150c",
    "linux-switch-24c4f0b.json": "9349aa8f528dbdf332839d35824d16770bdf4bb337343fec2df961e091e667b7",
    "package-24c4f0b.json": "ac0cf5b0a25bd139527c0193cdad3bbc939ef9a32d868a80936716342499523d",
    "emulated-wheel-e9502dd.json": "4dfa85ce0ff8f5155510fb59364225e94acd397ce9efef6b96a68587f7a9ce34",
    "linux-wheel-emulated-tests-d3c9748.json": "858674c19b2f0a652e49edc826fb6d9f351e79639045084d7f1f3b4e879e4973",
    "asgi-package-e9502dd.json": "db70a17ebfaa9e8ab7252becda804a9d22a1388117f6d552c7b28742bc9e52fd",
    "amd-provider-preflight-dd7cccc.json": "0f9e1be65ffcfa9d2941f591290a9ee5417fa1b5a243685e2e7f6fcf759a46de",
    "amd-provider-e9502dd.json": "81170cbcc9c0691d0e88f6a6c407da4898a363dd7d71b5cd0ee0e5721b783dae",
    "amd-provider-tests-1b882c0.json": "1c365fafd93ca2611c5156f2aef4718edd13548ef0532e1a967245d6e8d1a1f5",
    "linux-wheel-tests-dcf1f54.json": "1945e70058e1112c80aff31763bffb6b174b5bb6b91726ac7cf79f7764b8fff6",
    "linux-wheel-e9502dd.json": "cd1b69f6819c6574cad5d79a4d94b0a80c1242d4fb0a840245deec5f82a2ead2",
    "consumer-7b41342.json": "412929ce94df3a8dd331b0f7f09a51470c75b01cddce3895dd981dda0312ea76",
    "package-inventory-e9502dd.json": "c22d9e3c024a82d97e5448aa1d0e3326070d09a6dc8dfcdf801fc6885df510cf",
    "python-advisories-e9502dd.json": "2f4c6d4d0b0ba2fdced38507af53ae13e302deb67f12f3c69528a7c4e599b433",
    "replay-tests-a139dae.json": "2482f09f4a960f6f82791b901e6a3e2dc38fa9f85f2f9daabed61dab215f07c9",
    "linux-policy-e9502dd.json": "d9cf189c5bdbad6b5abe49651c4a3deee37b2897b339e52785e7b1f2dd845a0d",
    "linux-provider-e9502dd.json": "aa1545733077523cc02ac14c910f4ae14da480f01edde175a1d31d71f3b89cd4",
    "policy-e9502dd.json": "c562d5c486d48860a211f1cd0186a7255d997cb5cbb1b6995cedd17a28bde947",
    "legacy-e9502dd.json": "9a97091f75a56af7bff9912048851f987b12d268636a754b92ebb3c31b1b0a6a",
    "provider-e9502dd.json": "52556783bcb22faa191c5b0e19605b1a6bc811a4c9f1382617e8cecba37c3ed8",
    "package-de585eb.json": "e6f19d8b73cae8368761e6735f5cab32350748b92719cc4174ca6812b43b6312",
    "package-e9502dd.json": "c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc",
    "terminal-tests-de585eb.json": "4b8952277e8d676bef2881463d7358a1d2e6732ac7f116fddb3d736110a621b8",
    "compiler-tests-e9502dd.json": "215522b7c4a5a346671ae60aa1777d7392d523de1a0af40ad44bd8a881b25310",
    "package-tests-afb1578.json": "fb97bb81305af30da5e5c2667c5e4b176a015372d06e53191f10e7b3171bba0e",
    "linux-switch-de585eb.json": "5f940fa3018a5b2455c899e61fb99ef8a1cbc05d7f2a0b1fae99c0769f333561",
    "installed-de585eb.json": "20559bbb4c16619c1c3c83fc7e89ae6e268ecab0f2d75eb53d87b73818e2ae4d",
    "switch-de585eb.json": "3d860ad2d244b0b8c4c2b9f7177b1150cf7eb661e439567929c81fb98e893557",
    "linux-switch-e9502dd.json": "47fe519a975995378a0a900a3e6c81a5f565ac59021872d32737ce94def9de27",
    "installed-e9502dd.json": "f33137cc4292cc4aa0e226d30efb58692174812f0bfd2283fe3c1f7f40777d0b",
    "switch-e9502dd.json": "7bdcc04d98d753ffdaa152f0cccaf40e5307af92d6d541e0e60752afcddd432c",
    "package-04606fe.json": "2b91dfdb868ef82b1ab9614ad45311e87a781ca5225715ee831b57a01e5a8635",
    "installed-04606fe.json": "ae80355da58307dde436747897d7e8731533d1a0bf9b7f5a05b33d7459772159",
    "switch-04606fe-failed.json": "42206b42e9968f724514a682f7d045ab6d5307a89a37b5ecb7afdf3ff9128ec5",
    "switch-04606fe-diagnostic-1.json": "00a16d9f7039dc135633b2a0de0d7b04e6f588ab86e59d3f9703978b32046c3c",
    "switch-04606fe-diagnostic-2.json": "ddca55d8f02e175ceec4296be06c305b9b925f4147e123fa5fb996772b67b459",
    "switch-04606fe-diagnostic-3.json": "fe210efe7f594032609d0d5ecf67f9fc20f6eb387b4f95b010e0f8eb1dd91a1a",
    "package-773840f.json": "2731d122e00d8e37577e4c9248a52f7ecba6ecfee324d950049ec90d52856984",
    "installed-773840f.json": "2242e96173787011d8eec313814f4bf0e4310cd2af5e8f1876762ac035c594db",
    "switch-773840f.json": "262f84b75cd367d7d0074df0c6a1dd7e1d6bb383e0ec23004777b0c2da2c749c",
    "package-e691a0d.json": "3ad301f5f747c339d2070b2bf7a35c0ebf4c417a48b03c5f3f2dd40062e62165",
    "installed-e691a0d.json": "53ad21781d7f9239e7779259d161183762f1fbd68319fe099056127d5ade377e",
    "switch-e691a0d.json": "c1920a0b36202499acb4fc70c09bb9cf9e1053875e993c482e74c9c18c23b268",
    "go-tests-e691a0d.json": "652fe5947218cae4c20756067670a2600933d93cf992a3af730f169efbd99429",
    "linux-switch-e691a0d-failed.json": "cd2aa5e983b4d92cf7867bc052472638466a0605f38febc454cf6a290cace9b6",
    "linux-switch-e691a0d-diagnostic-1.json": "4c261515a8c083156042e6747bd03a1c3f958d28089eb48c4f926137eab194cf",
    "linux-switch-e691a0d-diagnostic-2.json": "571ef3ad93156c590532f93e4f6eab9ae5c6d4c5fdd23340add95bd615c86019",
    "switch-tests-04606fe.json": "1fb6ac941ab50ba6b4880a04451d7180c664e4e6f7580794ff05e1eb2eff77c5",
    "switch-tests-773840f.json": "8e7f851b6277b6a7589404d1c8928d0f277402ec5e4356f839849e96539a5d14",
    "linux-switch-tests-e2ce496.json": "5dedf2fb662f7273520638394eb8bca0adfa399b306162893ff7052e2fbb3c03",
    "compiler-tests-e691a0d.json": "50093e125167f2d7138e40719c540297fa974b1d29de4040f5ffc992ebe4f10e",
}
REVISIONS = {
    "643ceed": "643ceed115afacfc06f439b9bdfb86cd14c851b2",
    "24c4f0b": "24c4f0bd7e05464ef115c05f4d069c0867787ed3",
    "de585eb": "de585eb7850bffe7df05377e622f976b7cd9e316",
    "e9502dd": "e9502dd0d6167bb3336f3373a328b7415c17e69c",
    "04606fe": "04606feb86fdadd36f1cb1fac4a96c8fc8ac883b",
    "773840f": "773840f522f6a544bf656d7c4949e0f4f186aa88",
    "e691a0d": "e691a0dc7061a79ac579325860f3573322e479e2",
}
ARMS = {"darwin-arm64", "linux-amd64", "linux-arm64", "windows-amd64"}


def read(key):
    name = key + ".json"
    path = RESULTS / name
    assert not path.is_symlink()
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == PINS[name]
    return json.loads(data)


def passing(data):
    assert data["status"] == "PASS"
    assert data["go_default"] is False and data["release"] == "BLOCKED"


def inputs(stage):
    return dict(os="darwin", arch="arm64", openssl=[4, 1, 0, 0, 0], python="3.15.2", source=stage["source"],
                files_checked=stage["file_count"], manifest_sha256=stage["manifest_sha256"],
                edge_sha256=stage["edges"]["darwin-arm64"]["sha256"], curl_sha256=stage["curl_sha256"],
                nginx_sha256=stage["nginx_sha256"], curl="8.23.0", nginx="1.31.7")


def test_redaction_rebuild_is_a_separate_artifact():
    previous = read("package-e9502dd")
    corrected = read("package-24c4f0b")
    passing(corrected)
    assert corrected["source"] == "24c4f0bd7e05464ef115c05f4d069c0867787ed3"
    assert corrected["tools"] == previous["tools"] and corrected["tools"]["go"] == "go1.27.5"
    assert corrected["pins"] == previous["pins"]
    assert corrected["wheel"]["identical_builds"] == 2
    assert corrected["wheel"]["sha256"] != previous["wheel"]["sha256"]
    assert corrected["manifest_sha256"] != previous["manifest_sha256"]
    assert corrected["install"]["installed_files_verified"] == 107
    assert set(corrected["edges"]) == ARMS
    for target, binary in corrected["edges"].items():
        assert binary["status"] == "BUILT"
        assert binary["sha256"] != previous["edges"][target]["sha256"]


@pytest.mark.parametrize("rev", [r for r in REVISIONS if r != "643ceed"])
def test_offline_build_and_installed_launchers(rev):
    check_installed(rev, read("installed-" + rev))


def check_installed(rev, live):
    stage = read("package-" + rev)
    for data in (stage, live):
        passing(data)
        assert data["platform"] == ["Darwin", "arm64"] and data["stage"] == "complete"
    assert stage["source"] == REVISIONS[rev]
    assert stage["tools"]["go"] == ("go1.27.2" if rev in ("04606fe", "773840f") else "go1.27.5")
    assert stage["wheel"]["identical_builds"] == 2
    assert stage["install"]["installed_files_verified"] == 107
    assert len(stage["install"]["distributions"]) == 21
    assert set(stage["edges"]) == ARMS and all(edge["status"] == "BUILT" for edge in stage["edges"].values())
    assert live["inputs"] == {
        "artifact_report_sha256": PINS["package-" + rev + ".json"],
        **{key: inputs(stage)[key] for key in ("source", "manifest_sha256", "curl_sha256", "edge_sha256")},
    }
    assert set(live["modes"]) == {"console_default", "console_strict", "module_default", "module_strict"}
    for name, mode in live["modes"].items():
        strict = name.endswith("_strict")
        assert mode["stage"] == "complete" and mode["runtime_active"] == 0
        assert 0 < mode["exit_ns"] <= mode["cleanup_ns"] <= 10_000_000_000
        assert mode["udp_rebound"] and mode["tcp_refused"] == 1 + strict
        if strict:
            assert mode["edge_observed"] == {"http/1.1": 3, "h2": 3, "h3": 3}
        else:
            assert mode["default_udp_unused"] and "edge_observed" not in mode
        assert set(mode["responses"]) == ({"1.1", "2", "3"} if strict else {"1.1"})
        for proto, row in mode["responses"].items():
            assert row["identity"] and row["launcher"] and row["payload_bytes"] == 1 << 20
            assert row["payload_sha256"] == "07db94279f373ed4ba3dd75f963c557424d204c35d405bbbf63b1a7eb1d6da52"
            if strict:
                handshake = row["handshake"]
                assert handshake["tls"] == "TLSv1.3" and handshake["group"] == "X25519MLKEM768"
                assert handshake["key"] == "id-ecPublicKey"
                if proto != "3":
                    assert handshake["alpn"] == {"1.1": "http/1.1", "2": "h2"}[proto]
            else:
                assert "handshake" not in row


@pytest.mark.parametrize("rev", ["773840f", "e691a0d", "de585eb", "e9502dd", "24c4f0b", "643ceed"])
def test_six_mode_switch_from_independent_pins(rev, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import transport_switch_records as records

    records.require_match(read("switch-" + rev), inputs(read("package-" + rev)))


def test_go_patch_builds():
    old, new = read("package-773840f"), read("package-e691a0d")
    tests = read("go-tests-e691a0d")
    passing(tests)
    assert tests["source"] == new["source"] and tests["compiler"] == "go1.27.5"
    assert tests["compiler_archive_sha256"] == "fc3e42ad253316ca380b8c79650e5949a2070035240bcba14020400eef19d2b0"
    assert new["wheel"] == old["wheel"]
    assert new["pins"]["scripts/http3-edge/go.sum"] == old["pins"]["scripts/http3-edge/go.sum"]
    assert all(new["edges"][arm]["sha256"] != old["edges"][arm]["sha256"] for arm in ARMS)
    counts = {"scripts/http3-edge": 73, "scripts/http3-candidates/go": 4, "scripts/http3-candidates/alt-client": 3}
    assert set(tests["arms"]) == set(counts)
    for path, record in tests["arms"].items():
        assert record["verify"]["exit"] == 0
        unit = record["tests"]
        assert unit["exit"] == unit["failed"] == unit["skipped"] == 0
        assert unit["passed"] == counts[path]
        assert record["go_sum"] == new["pins"]["scripts/http3-edge/go.sum"]
    assert tests["arms"]["scripts/http3-edge"]["go_mod"] == new["pins"]["scripts/http3-edge/go.mod"]


@pytest.mark.parametrize("rev", ["de585eb", "e9502dd", "24c4f0b", "643ceed"])
def test_six_mode_linux_switch_matches_staged_proof(rev, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    monkeypatch.syspath_prepend(str(ROOT / "scripts/transport-guest"))
    import run_switch

    name = f"linux-switch-{rev}.json"
    pins = run_switch.load_control(RESULTS / name, PINS[name], read("package-" + rev), PINS[f"package-{rev}.json"])
    assert pins["runner"] == pins["source"] == REVISIONS[rev]


@pytest.mark.parametrize("mode", ["provider", "policy"])
def test_pinned_provider_on_both_hosts(mode):
    from scripts import run_linux_provider as linux

    stage = read("package-e9502dd")
    container = read(f"linux-{mode}-e9502dd")
    mac = read(mode + "-e9502dd")
    passing(container)
    assert container["source"] == stage["source"] and container["mode"] == mode
    assert container["images"] == linux.IMAGES and container["exit"] == 0 and container["stage"] == "complete"
    assert container["compiler_archive_sha256"] == "6646f0fca41f88090aef3ebbfc2b93a80b33c329f16f8a140302809eea0ebbdb"
    deb = container["evidence"]
    assert deb["source_sha256"] == mac["source_sha256"]
    linux.equivalent(deb["results"], mac["results"])
    if mode == "policy":
        linux.verify_private(deb, stage["source"], container["binaries"], compiler="1.27.5")
    else:
        linux.verify_provider(deb, compiler="1.27.5")
    for data, host, target in ((mac, ["Darwin", "arm64"], "darwin-arm64"),
                               (deb, ["Linux", "aarch64"], "linux-arm64")):
        linux.schema(data, mode)
        assert data["release"] == "BLOCKED" and data["go_default"] is False
        if mode == "provider":
            assert data["host"] == host and data["go"] == "1.27.5" and data["quic_go"] == "v0.67.0"
            assert data["results"]["scope"]["effects"] == 1 and data["results"]["idle"]["reconnect"] == 200
            for version in ("quic_v1", "quic_v2"):
                early = data["results"]["simulated_early_data"][version]
                assert early["sent_packets"] > 0 and early["processed_packets"] == 0
            continue
        versions = data["versions"]
        assert versions["host"] == host and versions["go"] == "1.27.5" and versions["quic_go"] == "0.67.0"
        assert versions["edge"]["revision"] == versions["h3_probe"]["revision"] == REVISIONS["e9502dd"]
        assert versions["edge"]["sha256"] == stage["edges"][target]["sha256"]
        strict = data["results"]["hybrid_required"]
        for lane in ("h2", "h3"):
            row = strict[lane]
            assert row["http"] == lane[1] and row["status"] == 200 and row["verified"]
            assert row["front"]["group"] == row["private"]["group"] == "X25519MLKEM768"
            assert row["front"]["tls"] == row["private"]["tls"] == "TLSv1.3"
            assert row["private"]["mtls"] and row["private"]["role"] == "edge"
        assert strict["go_h3"]["front"]["alpn"] == "h3" and not strict["go_h3"]["front"]["early_data"]
        assert strict["x25519_front"]["dispatches"] == strict["x25519_h3"]["dispatches"] == 0
        for role in ("edge", "gateway"):
            assert strict["socket_pair_controls"][role]["X25519"] == {"rejected": "NO_SUITABLE_KEY_SHARE"}
        gateway = strict["listing"]
        assert gateway["machine"]["group"] == "X25519" and gateway["machine"]["client_cert_presented"]
        assert gateway["private"]["mtls"] and gateway["private"]["group"] == "X25519MLKEM768"
        assert gateway["private"]["role"] == "gateway" and gateway["private"]["status"] == 200


@pytest.mark.parametrize("rev", ["e9502dd", "643ceed"])
def test_conventional_and_go_sessions_release_all_listeners(rev):
    live = read("legacy-" + rev)
    passing(live)
    assert live["inputs"]["source"] == REVISIONS[rev] and live["removed"] and live["websocket_refusal"] == 400
    assert live["inputs"]["edge_sha256"] == read("package-" + rev)["edges"]["darwin-arm64"]["sha256"]
    assert live["approval"] == {"unapproved_open": 409, "owner": 204, "player": 404}
    modes = {"conventional": "http/1.1", "go_h1": "http/1.1", "go_h2": "h2", "go_h3": "h3"}
    assert set(live["cases"]) == set(modes)
    for name, alpn in modes.items():
        row = live["cases"][name]
        go = name.startswith("go")
        assert row["status"] == "PASS" and row["frontend_alpn"] == alpn and row["tls"] == "1.3"
        assert row["verified_uploads"] == row["isolated_saves"] == row["launcher_roles"] == 2
        assert row["origin_denied"] == row["save_capability_denied"] == 403 and row["principal_denied"] == 404
        assert row["managed_child_released"] and row["ports_released"] and row["udp_release"] == "rebound"
        assert row["tcp_release"] == ["refused"] * (3 + go)
        assert row["requests"] == (32 if go else 39) and row["private_readiness"] == int(go)
        assert row["engine_completed"] == row["requests"] + int(go)
        if go:
            assert row["private_alpn"] == {"http/1.1": 0, "missing": 32}
            assert row["paired_strict_exchanges"] == 32 and row["stale_after_restart"] == 404


def test_retained_failures_and_diagnostic_attempts():
    for attempt in ("failed", "diagnostic-1", "diagnostic-2", "diagnostic-3"):
        run = read("switch-04606fe-" + attempt)
        assert run["inputs"] == inputs(read("package-04606fe"))
        assert run["status"] == "FAIL" and run["stage"] == "rollback"
        assert run["modes"]["rollback"]["checkpoint"] == "applications"
    failure = read("linux-switch-e691a0d-failed")
    assert failure["proof_sha256"] == PINS["package-e691a0d.json"] and failure["status"] == "FAIL"
    assert failure["disposition"] == {"stage": "default", "checkpoint": "release"}
    for attempt in (1, 2):
        trace = read(f"linux-switch-e691a0d-diagnostic-{attempt}")
        assert trace["exit"] == 1 and trace["source"] == failure["source"] == REVISIONS["e691a0d"]
        assert trace["observation"] == failure["disposition"] and trace["release"] == "BLOCKED"
        assert "at verify_transport_diagnostics.py 103" in trace["markers"]


def test_focused_checks():
    for key, count in (("switch-tests-04606fe", 50), ("switch-tests-773840f", 118),
                       ("linux-switch-tests-e2ce496", 54), ("compiler-tests-e691a0d", 96),
                       ("terminal-tests-de585eb", 103), ("package-tests-afb1578", 260),
                       ("compiler-tests-e9502dd", 271), ("replay-tests-a139dae", 305)):
        suite = read(key)
        assert suite["source"].startswith(key[-7:]) and suite["unchanged_source"]
        assert suite["result"].startswith(f"{count} passed") and suite["python"] == "3.15.2"


@pytest.mark.parametrize("emulated", [False, True])
def test_linux_install_and_independent_consumer_match_the_same_wheel(emulated):
    package = read("package-e9502dd")
    check = read("emulated-wheel-e9502dd" if emulated else "linux-wheel-e9502dd")
    helper = read("asgi-package-e9502dd")
    for row in check, helper:
        passing(row)
        assert row["proof_sha256"] == PINS["package-e9502dd.json"]
    tests = "linux-wheel-emulated-tests-d3c9748" if emulated else "linux-wheel-tests-dcf1f54"
    assert check["runner"] == read(tests)["source"]
    assert check["teardown"] == "absent" and check["exit"] == 0 and check["stage"] == "complete"
    assert check["source"] == helper["package_source"] == package["source"]
    evidence = check["evidence"]
    assert evidence["wheel_sha256"] == package["wheel"]["sha256"] == helper["wheel_sha256"]
    if emulated:
        assert check["scope"] == "linux-amd64-emulated-container-wheel"
        assert not check["native_credit"] and not check["performance_credit"] and not check["browser_credit"]
        assert evidence["client"] == {"platform": ["Linux", "aarch64"], "nghttp3": "1.13.1", "ngtcp2": "1.22.1"}
        assert check["images"]["client"] == read("linux-wheel-e9502dd")["images"]["client"]
    assert evidence["platform"] == ["Linux", "x86_64" if emulated else "aarch64"]
    assert evidence["edge_sha256"] == package["edges"]["linux-amd64" if emulated else "linux-arm64"]["sha256"]
    assert evidence["install"]["installed_sha256"] == check["tools"]["installed_sha256"]
    assert evidence["install"]["files"] == package["install"]["installed_files_verified"] == 107
    assert len(evidence["install"]["distributions"]) == 21
    for launch in ("console", "module"):
        default, strict = [evidence["modes"][launch + "_" + m] for m in ("default", "strict")]
        for mode in (default, strict):
            assert mode["stage"] == "complete" and mode["runtime_active"] == 0
            assert mode["udp_rebound"] and mode["cleanup_ns"] <= 10_000_000_000
        assert default["default_udp_unused"] and set(default["responses"]) == {"1.1"}
        assert strict["edge_observed"] == {"http/1.1": 3, "h2": 3, "h3": 3}
        assert set(strict["responses"]) == {"1.1", "2", "3"}
        for obs in strict["responses"].values():
            assert obs["identity"] and obs["launcher"] and obs["payload_bytes"] == 1048576
            assert obs["handshake"]["group"] == "X25519MLKEM768"
            assert obs["handshake"]["tls"] == "TLSv1.3" and obs["handshake"]["key"] == "id-ecPublicKey"
    sample = read("consumer-7b41342")
    assert sample["source"] == helper["consumer_source"]
    assert sample["build"]["artifact_sha256"] == helper["consumer_archive_sha256"]
    assert sample["build"]["transport_sha256"] == helper["module_sha256"]


def test_emulated_x86_provider_credit_is_explicitly_limited():
    preflight = read("amd-provider-preflight-dd7cccc")
    assert preflight["status"] == "BLOCKED" and preflight["stage"] == "daemon"
    row = read("amd-provider-e9502dd")
    passing(row)
    assert row["runner"] == read("amd-provider-tests-1b882c0")["source"]
    assert row["scope"] == "linux-amd64-emulated-providers-only"
    assert row["exit"] == 0 and row["teardown"] == "absent" and row["stage"] == "complete"
    assert row["native_credit"] is row["browser_credit"] is row["h3_application_credit"] is False
    assert row["proof_sha256"] == PINS["package-e9502dd.json"]
    edge = read("package-e9502dd")["edges"]["linux-amd64"]
    assert row["evidence"]["edge_sha256"] == edge["sha256"]
    strict = row["evidence"]["lanes"]["hybrid-required"]
    assert strict["openssl"]["quic"]["verified"] and strict["openssl"]["quic"]["group"] == "X25519MLKEM768"
    assert strict["openssl"]["quic"]["tls"] == "QUICv1"
    assert not strict["openssl"]["x25519_only"]["verified"]
    assert strict["private_mcp"]["X25519MLKEM768"]["verified"] and not strict["private_mcp"]["X25519"]["verified"]
    assert strict["debian_curl"] == ["200 1.1", "200 2"]
    assert strict["stock_strict"]["refused_before_binding"]


def test_package_version_screening(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import verify_transport_package_inventory as inventory

    report = read("package-inventory-e9502dd")
    stage = read("package-e9502dd")
    assert report["status"] == "MEASURED" and report["release"] == "BLOCKED" and report["go_default"] is False
    assert report["source"] == stage["source"]
    assert report["sha256"] == {
        "proof": PINS["package-e9502dd.json"], "audit": PINS["python-advisories-e9502dd.json"],
        "db": "bba6ff411070a204c4c4a999f34194c578c0678013d44191c4225173ae52692c",
        "modules": "f642f3ab40aa590da6a2013f0e97766ae62e7d6b7fcf54db515817e91fb4cb2b",
    }
    assert report["targets"] == {target: data["sha256"] for target, data in stage["edges"].items()}
    assert report["index_modified"] == "2026-12-16T21:59:06Z"
    versions = {name: inventory.linux.modules()[name][0] for name in inventory.LINKED}
    versions.update(stdlib="1.27.5", toolchain="1.27.5")
    assert {k: row["version"] for k, row in report["go"].items()} == versions
    assert sum(row["entries"] for row in report["go"].values()) == 328
    assert report["go"]["stdlib"]["advisories"] == 188
    assert report["go"]["github.com/quic-go/qpack"]["entries"] == 0
    assert not any(row["review"] for row in report["go"].values())
    python = inventory.python_audit(stage["install"]["distributions"], read("python-advisories-e9502dd"))
    assert python == report["python"] == {"dependencies": 20, "review": []}

@pytest.mark.parametrize("rev", ["e9502dd", "24c4f0b"])
def test_two_default_browsers_use_the_staged_edge_with_a_public_chain(rev):
    data = read("public-browser-" + rev)
    package = read("package-" + rev)
    passing(data)
    assert data["source"] == package["source"] == REVISIONS[rev]
    assert data["package_receipt_sha256"] == PINS[f"package-{rev}.json"]
    assert data["edge_sha256"] == package["edges"]["linux-arm64"]["sha256"]
    assert data["default_browser_trust"] and data["public_certificate_preflight"]
    assert data["removed"] and data["exit"] == 0
    assert data["architecture"] == "aarch64" and data["network"] == "loopback only"
    assert data["go"] == "1.27.5" and data["image"] == "sha256:4da625807bec5fe28978962a107789ed36ae17e6f5baf65171a361c227f35dff"
    assert set(data["lanes"]) == {"conventional", "compatibility", "hybrid-required"}
    for mode, profiles in data["lanes"].items():
        assert profiles["error"] is None and profiles["fallback_200"]
        conventional = mode == "conventional"
        for key, version in (("chromium", "156.0.8078.159"), ("firefox_esr", "153.9.0")):
            observation = profiles[key]
            assert observation["errors"] == [] and observation["error_type"] is None
            assert observation["version"] == version
            assert observation["http3_status"] == ("NOT EXPECTED" if conventional else "PASS")
            path = observation["path"]
            assert [n["http"] for n in path] == (["h2"] if conventional else ["h2", "h3"])
            assert all(n["status"] == 200 for n in path)
            if key == "chromium":
                assert path[0]["tls"] == "TLS 1.3"
                assert all(n["group"] == "X25519MLKEM768" for n in path)
                if not conventional:
                    assert path[1]["tls"] == "QUIC"
            else:
                assert all(set(n) == {"http", "status"} for n in path)


@pytest.mark.parametrize("rev", ["e9502dd", "24c4f0b"])
def test_stricter_exporter_preserves_every_lane_in_the_fresh_replay(rev):
    prior = read("public-browser-" + rev)
    checks = read("public-browser-" + rev + "-replay-run")
    export = read("public-browser-" + rev + "-replay-observations")
    passing(checks)
    passing(export)
    assert checks["elapsed_ns"] > 0 and checks["exit"] == 0 and checks["removed"]
    assert checks == {**prior, "elapsed_ns": checks["elapsed_ns"]}
    assert export["schema"] == "app-engine.public-browser.v2"
    assert set(export["lanes"]) == {"conventional", "compatibility", "hybrid-required"}
    assert all(checks[k] == value for k, value in export.items() if k != "schema")
    assert "browser_certificate" not in export and "hostname" not in json.dumps(export)


@pytest.mark.parametrize("mode", ["direct", "adapter"])
def test_staged_conventional_launcher_workflow_is_measured_separately(mode):
    row = read(f"launcher-ci-{mode}-e9502dd")
    stage = read("package-e9502dd")
    passing(row)
    assert row["source"] == stage["source"] and row["clean_unchanged"]
    assert row["exit"] == 0 and row["summary"] == {"passed": 7} and row["captures"] == 9
    assert row["lock_sha256"] == stage["pins"]["uv.lock"]
    assert row["adapter"] == (mode == "adapter")
    assert row["target"] == "loopback" and row["mode"] == "conventional"
    assert row["dependencies"]["python"] == "3.12.15" and row["dependencies"]["playwright"] == "1.63.0"
    assert row["browser_revision"] == 1243 and row["platform"].startswith("macOS-26.5.1-arm64")
    assert row["suite"] == "9868cc52c2b1b0cf4b327fcd702ee2caa7d4805a"


def test_public_owner_sign_out_failed_on_authenticated_conventional_h2():
    for kind, driver in (("timeout", "49e670336cdc5379f1ac7a80d3f440d4c46c6efc"), ("signout", "28fd7363f67f948cf3635aa603d30be3c0b03a2a")):
        row = read(f"launcher-e9502dd-{kind}")
        assert row["exit"] == 1 and row["go_default"] is False and row["release"] == "BLOCKED"
        assert row["teardown"] and not row["forced_cleanup"] and row["network"] == "none"
        assert row["driver"] == driver and row["source"] == REVISIONS["e9502dd"]
        assert row["package_receipt_sha256"] == PINS["package-e9502dd.json"]
        assert row["edge_sha256"] == read("package-e9502dd")["edges"]["linux-arm64"]["sha256"]
        run = row["launcher"]
        assert run["status"] == "BLOCKED" and run["stage"] == "sign_out" and run["chain_verified"]
        check, = run["checks"]
        assert check["role"] == "owner" and check["mode"] == "conventional" and check["visible_apps"] == 2
        assert check["secure_cookie"]
        nav, = check["navigations"]
        assert all(value["protocol"] == "h2" and value["status"] == 200 for value in nav.values())
        if kind == "signout":
            assert check["sign_out_navigation"] == [["submit", 403]]
            assert check["cookie_retained"] and not check["login_page"]


SIGN_OUT = REVISIONS["643ceed"]


def test_rebuilt_launcher_and_both_real_browser_implementations():
    package = read("package-643ceed")
    previous = read("package-24c4f0b")
    browser = read("public-browser-643ceed-replay-run")
    export = read("public-browser-643ceed-replay-observations")
    for data in (package, browser, export):
        passing(data)
        assert data["source"] == SIGN_OUT
    assert package["tools"] == previous["tools"] and package["pins"] == previous["pins"]
    assert package["tools"]["go"] == "go1.27.5" and package["wheel"]["identical_builds"] == 2
    assert package["wheel"]["sha256"] != previous["wheel"]["sha256"]
    assert package["install"]["installed_files_verified"] == 107 and set(package["edges"]) == ARMS
    assert all(b["status"] == "BUILT" for b in package["edges"].values())
    assert browser["package_receipt_sha256"] == PINS["package-643ceed.json"]
    assert browser["removed"] and browser["exit"] == 0 and browser["default_browser_trust"]
    assert browser["edge_sha256"] == package["edges"]["linux-arm64"]["sha256"]
    assert browser["lanes"] == read("public-browser-e9502dd")["lanes"]
    assert export["schema"] == "app-engine.public-browser.v2"
    assert all(browser[k] == v for k, v in export.items() if k != "schema")


@pytest.mark.parametrize("mode", ["direct", "adapter"])
def test_owner_and_player_sign_out_on_local_conventional_paths(mode):
    new = read(f"launcher-ci-{mode}-643ceed")
    prior = read(f"launcher-ci-{mode}-e9502dd")
    passing(new)
    assert new["source"] == SIGN_OUT and new["clean_unchanged"]
    assert new["exit"] == 0 and new["summary"] == {"passed": 9} and new["captures"] == 11
    assert new["suite"] == "11b966b68c3dba6cb47bc459a175c8c4c0ba6189"
    for name in ("dependencies", "lock_sha256", "platform", "shell_sha256", "adapter", "mode", "target"):
        assert new[name] == prior[name]


def test_authorized_launcher_and_catalog_used_h3_and_existing_sessions_returned_to_tcp():
    row = read("launcher-643ceed")
    assert row["driver"] == "231e5638dd03d4e871ffb891928edf12610b0140"
    assert row["driver_sha256"] == "99d9c1f02b852e5625dd848e9c7bedb63a180377f660acb1b73558da9fe637e9"
    assert row["source"] == SIGN_OUT and row["package_receipt_sha256"] == PINS["package-643ceed.json"]
    assert row["image"] == read("public-browser-643ceed-replay-run")["image"]
    assert row["edge_sha256"] == read("package-643ceed")["edges"]["linux-arm64"]["sha256"]
    assert row["read_only"] and row["teardown"] and not row["forced_cleanup"] and row["network"] == "none"
    assert row["exit"] == 0 and row["go_default"] is False and row["release"] == "BLOCKED"
    record = row["launcher"]
    passing(record)
    assert record["browser"] == "156.0.8078.159" and record["chain_verified"] and record["udp_free"]
    order = [(mode, role) for mode in ("conventional", "advertised", "tcp_only") for role in ("owner", "player")]
    assert [(c["mode"], c["role"]) for c in record["checks"]] == order
    for check in record["checks"]:
        advertised = check["mode"] == "advertised"
        assert check["reused"] is (check["mode"] == "tcp_only")
        assert check["visible_apps"] == (2 if check["role"] == "owner" else 1)
        if not check["reused"]:
            assert check["secure_cookie"]
        if advertised:
            assert len(check["capture_sha256"]) == 64 and "after_sign_out" not in check
        else:
            assert check["sign_out_navigation"] == [["submit", 303], ["login", 200]]
            assert check["login_page"] and not check["cookie_retained"] and check["after_sign_out"] == 401
        nav, = check["navigations"]
        assert nav["catalog"] == nav["document"] == {
            "advertised": advertised, "status": 200, "protocol": "h3" if advertised else "h2",
            "tls": "QUIC" if advertised else "TLS 1.3", "group": "X25519MLKEM768",
        }


def test_diagnosis_keeps_the_origin_failure_and_separates_conflicting_test_loops():
    row = read("launcher-development-643ceed")
    assert row["development_only"] and not row["go_default"] and row["release"] == "BLOCKED"
    assert row["base"] == REVISIONS["24c4f0b"] and row["result"] == SIGN_OUT
    runs = {r["phase"]: r for r in row["runs"]}
    assert runs["red1"]["null_origin"] == runs["red1"]["summary"]["failed"] == 2
    assert runs["green2"]["nested_loop"] == runs["green2"]["summary"]["failed"] == 1
    assert runs["green2"]["summary"]["passed"] == 123
    for name in ("green1", "green3", "green4"):
        assert runs[name]["summary"] == {"passed": 2} and not runs[name]["null_origin"]
    assert runs["security1"]["summary"] == {"passed": 122, "warning": 1}


def test_direct_browser_reproduces_the_same_sign_out_failure_on_the_incumbent_and_reference():
    rows = [read("launcher-origin-" + label) for label in ("original", "reference", "fixed", "current")]
    assert [r["source"] for r in rows] == [
        "1d0b1a9e606b6025f9ea930b3b681e81ec1ea445",
        "e9502dd0d6167bb3336f3373a328b7415c17e69c",
        SIGN_OUT, "65339adc268110b669457c0d67e3e892a56e042d",
    ]
    assert rows[0]["launcher_sha256"] == rows[1]["launcher_sha256"] != rows[2]["launcher_sha256"]
    assert rows[2]["launcher_sha256"] == rows[3]["launcher_sha256"]
    for key in ("fixture_sha256", "test_sha256", "lock_sha256", "harness", "python",
                "playwright", "pytest", "platform"):
        assert len({row[key] for row in rows}) == 1
    for i, row in enumerate(rows):
        assert row["subject_matched"] is True and row["schema"] == "launcher-origin.v1"
        assert row["harness"] == "6e117902b7e9f263681f398713b098799eba37d5"
        assert row["go_default"] is False and row["release"] == "BLOCKED" and row["trace_count"] == 0
        assert row["selector"] == ("all three" if i == 3 else "owner and player")
        if i < 2:
            assert row["status"] == "FAIL" and row["exit"] == 1
            assert row["failed_roles"] == ["owner", "player"] and row["null_origin"] == 2
            assert row["summary"]["failed"] == 2
        else:
            assert row["status"] == "PASS" and row["exit"] == 0
            assert row["failed_roles"] == [] and row["null_origin"] == 0
            assert row["summary"]["passed"] == (3 if i == 3 else 2)
    replay = read("launcher-origin-offline-65339ad")
    assert replay["source"] == rows[-1]["source"] and replay["unchanged_source"]
    assert replay["result"].startswith("57 passed")



def test_corrected_launcher_package_scans_all_log_sinks_in_the_fixture():
    stage = read("package-643ceed")
    preflight = read("redaction-643ceed-replay-pins")
    result = read("redaction-643ceed-replay-run")
    assert preflight["go_default"] is False and preflight["release"] == "BLOCKED"
    assert preflight["source"] == preflight["inputs"]["source"] == stage["source"] == SIGN_OUT
    assert preflight["postflight"] and preflight["engine_sha256"] == (
        "81220fe897cda1cba06f20ad7707dfb73cfa7482933bff0328ec0c69c7418e43"
    )
    assert preflight["fixture"] == "b7d1761f04cecdb2d4a5aed4380f4981327a569e"
    assert preflight["fixture_sha256"] == "1adafe3fa92d4ee1585e38ef6c9c410199c173b6481facee036f1851754dbde6"
    assert preflight["receipt_sha256"] == PINS["redaction-643ceed-replay-run.json"]
    assert preflight["inputs"] == result["inputs"]
    assert result["inputs"]["edge_sha256"] == stage["edges"]["darwin-arm64"]["sha256"]
    assert result["inputs"]["curl_sha256"] == stage["curl_sha256"]
    assert result["inputs"]["go"] == "1.27.5"
    passing(result)
    assert result["canary_hits"] == 0 and result["log_files"] == 6
    assert 0 < result["log_bytes"] == sum(sum(p["files"].values()) for p in result["profiles"].values())
    assert set(result["profiles"]) == {"direct", "asgi", "edge", "gateway"}
    for role, expected in {
        "direct": (6, 3, 1, 0, 1, 0), "asgi": (6, 3, 1, 0, 1, 0),
        "edge": (6, 3, 3, 6, 2, 1), "gateway": (9, 4, 3, 1, 4, 1),
    }.items():
        profile = result["profiles"][role]
        assert profile["write_events"] == 3
        assert tuple(profile[k] for k in (
            "canaries", "mcp_200", "mcp_401", "joined_edge", "tcp_released", "udp_rebound",
        )) == expected
        for wire in profile["edge_tls"]:
            for leg in ("frontend", "backhaul"):
                assert wire[leg]["group"] == "X25519MLKEM768" and wire[leg]["version"] == "TLS1.3"


def test_console_shutdown_failure_remains_part_of_the_launcher_package_history():
    failed = read("installed-643ceed-failed")
    package = read("package-643ceed")
    assert failed["inputs"] == {
        "artifact_report_sha256": PINS["package-643ceed.json"],
        **{k: inputs(package)[k] for k in ("source", "manifest_sha256", "curl_sha256", "edge_sha256")},
    }
    assert failed["status"] == "FAIL" and failed["error"] == "CheckFailed"
    assert failed["go_default"] is False and failed["release"] == "BLOCKED"
    assert failed["stage"] == "console_strict" and "shutdown_check" not in failed
    assert set(failed["modes"]) == {"console_default", "module_default", "console_strict"}
    for name in ("console_default", "module_default"):
        complete = failed["modes"][name]
        assert complete["stage"] == "complete" and complete["default_udp_unused"]
    partial = failed["modes"]["console_strict"]
    assert partial["stage"] == "shutdown" and partial["exit_ns"] == 359_173_791
    assert all(partial[k] for k in ("group_gone", "owner_reaped", "ports_known", "ports_released"))
    assert "edge_observed" not in partial and "runtime_active" not in partial
    assert set(partial["responses"]) == {"1.1", "2", "3"}
    for result in partial["responses"].values():
        assert result["identity"] and result["launcher"] and result["payload_bytes"] == 1 << 20
        assert result["payload_sha256"] == "07db94279f373ed4ba3dd75f963c557424d204c35d405bbbf63b1a7eb1d6da52"
        assert result["handshake"]["tls"] == "TLSv1.3" and result["handshake"]["group"] == "X25519MLKEM768"


@pytest.mark.parametrize("attempt", [1, 2, 3])
def test_launcher_package_diagnostics_do_not_replace_the_first_failure(attempt):
    wrapper = read(f"installed-643ceed-check-{attempt}")
    assert wrapper["check_observations"] == {}
    check_installed("643ceed", wrapper["report"])
    assert wrapper["report"]["inputs"] == read("installed-643ceed-failed")["inputs"]
